"""Unit tests for the progress watcher (interject_watch.py) and its CLI status line.

Run from the repo root:
    python -m unittest discover -s adapters/workbuddy/tests -v
Every test uses a throw-away INTERJECT_HOME; the real user data dir is never touched.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
WB = HERE.parent  # adapters/workbuddy/
sys.path.insert(0, str(WB))
sys.path.insert(0, str(WB / "bin"))

import core  # noqa: E402
import interject_watch as watch  # noqa: E402

WATCH = WB / "bin" / "interject_watch.py"
HOOK = WB / "hooks" / "interject_hook.py"
CLI = WB / "bin" / "interject.py"
PY = sys.executable


class TempHome(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="interject-watch-"))
        (self.home / "inbox.jsonl").write_text("", encoding="utf-8")
        (self.home / "cursor.json").write_text('{"version":1,"voided":[],"sessions":{}}', encoding="utf-8")
        (self.home / "config.json").write_text('{"hotkey":"ctrl+alt+i"}', encoding="utf-8")
        (self.home / "events.log").write_text("", encoding="utf-8")
        self.env = dict(os.environ, INTERJECT_HOME=str(self.home), PYTHONIOENCODING="utf-8")
        self._old_home = os.environ.get("INTERJECT_HOME")
        os.environ["INTERJECT_HOME"] = str(self.home)

    def tearDown(self):
        if self._old_home is None:
            os.environ.pop("INTERJECT_HOME", None)
        else:
            os.environ["INTERJECT_HOME"] = self._old_home
        shutil.rmtree(self.home, ignore_errors=True)

    # helpers -------------------------------------------------------------
    def append_event(self, rec: dict) -> None:
        p = self.home / "events.log"
        with open(p, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def run_hook(self, payload: dict) -> str:
        r = subprocess.run([PY, str(HOOK)], input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                           capture_output=True, env=self.env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.decode("utf-8", errors="replace")

    def start_watcher(self, *args: str) -> subprocess.Popen:
        return subprocess.Popen(
            [PY, str(WATCH), *args],
            env=self.env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
        )

    @staticmethod
    def pump(stream, q: "queue.Queue[str | None]") -> None:
        try:
            for line in stream:
                q.put(line)
        except Exception:
            pass
        finally:
            q.put(None)

    def reader(self, proc: subprocess.Popen) -> "queue.Queue[str | None]":
        q: "queue.Queue[str | None]" = queue.Queue()
        threading.Thread(target=self.pump, args=(proc.stdout, q), daemon=True).start()
        return q

    def wait_line(self, q, pred, timeout: float = 20.0) -> tuple[str, list[str]]:
        seen: list[str] = []
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            try:
                line = q.get(timeout=left)
            except queue.Empty:
                break
            if line is None:
                break
            seen.append(line)
            if pred(line):
                return line, seen
        self.fail(f"watcher 没有输出符合条件的行；已见: {seen!r}")

    def drain(self, q, timeout: float = 15.0) -> list[str]:
        out: list[str] = []
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            try:
                line = q.get(timeout=left)
            except queue.Empty:
                break
            if line is None:
                break
            out.append(line)
        return out


class TestView(TempHome):
    def test_first_time_without_cursor_counts_all_non_voided(self):
        core.add_interjection("第一句")
        core.add_interjection("第二句")
        v = watch.build_view("sess-A", core.load_state(), core.load_inbox())
        self.assertEqual((v["pending"], v["consumed"], v["voided"]), (2, 0, 0))
        self.assertEqual(v["last_id"], "")
        line = watch.format_status(v)
        self.assertIn("[interject]", line)
        self.assertIn("待消费 2", line)
        self.assertIn("本会话已消费 0", line)
        self.assertIn("已作废 0", line)
        self.assertIn("最近投递 -", line)

    def test_counts_pending_consumed_voided(self):
        st = core.default_state()
        st["voided"] = ["a2"]
        st["sessions"]["sess-A"] = {"consumed": ["a1"], "updated": 1.0}
        inbox = [
            {"id": "a1", "ts": 1.0, "text": "旧指令", "source": "cli"},
            {"id": "a2", "ts": 2.0, "text": "过期", "source": "cli"},
            {"id": "a3", "ts": 3.0, "text": "新指令", "source": "cli"},
        ]
        v = watch.build_view("sess-A", st, inbox, {"id": "a1", "ts": 1798781146.0})
        self.assertEqual((v["pending"], v["consumed"], v["voided"]), (1, 1, 1))
        self.assertEqual((v["last_id"], v["last_text"]), ("a1", "旧指令"))
        line = watch.format_status(v)
        self.assertIn("待消费 1", line)
        self.assertIn("本会话已消费 1", line)
        self.assertIn("已作废 1", line)
        self.assertIn("id=a1", line)
        self.assertIn("「旧指令」", line)

    def test_snippet_is_single_line_and_20_chars(self):
        text = "第一行\n  第二行 " + "甲" * 30
        s = watch.snippet(text)
        self.assertNotIn("\n", s)
        self.assertTrue(s.endswith("…"))
        self.assertEqual(len(s), watch.SUMMARY_CHARS + 1)
        self.assertEqual(watch.snippet("短句"), "短句")

    def test_delivery_summary_truncated_to_20_chars(self):
        long_text = "别改测试文件只改源码然后先跑一遍单元测试再继续"
        core.add_interjection(long_text)
        entry = core.load_inbox()[-1]
        st = core.load_state()
        st["sessions"]["sess-A"] = {"consumed": [entry["id"]], "updated": 1.0}
        v = watch.build_view("sess-A", st, core.load_inbox(), {"id": entry["id"], "ts": 1798781146.0})
        self.assertEqual(v["last_text"], long_text[:20] + "…")
        line = watch.format_status(v)
        self.assertIn(f"id={entry['id'][:8]}", line)
        self.assertIn(f"「{long_text[:20]}…」", line)
        self.assertRegex(line, r"最近投递 \d\d:\d\d:\d\d id=")


class TestEvents(TempHome):
    def test_latest_session_follows_newest_real_session(self):
        events = [
            {"event": "hook.fired", "session_id": "s1"},
            {"event": "hook.fired", "session_id": "unknown"},
            {"event": "hook.fired", "session_id": "s2"},
            {"event": "hook.fired", "session_id": ""},
        ]
        self.assertEqual(watch.latest_session(events), "s2")
        self.assertEqual(watch.latest_session([]), "")

    def test_delivery_record_only_for_consuming_outcomes(self):
        base = {"event": "hook.fired", "session_id": "s1", "ts_epoch": 10.0}
        self.assertEqual(watch.delivery_record(dict(base, outcome="deny", ids=["x1", "x2"])),
                         {"sid": "s1", "id": "x2", "ts": 10.0})
        self.assertEqual(watch.delivery_record(dict(base, outcome="block", ids=["x9"])),
                         {"sid": "s1", "id": "x9", "ts": 10.0})
        for outcome in ("none", "void", "skip_subagent", "slash_add"):
            self.assertIsNone(watch.delivery_record(dict(base, outcome=outcome, ids=["x"])))
        self.assertIsNone(watch.delivery_record(dict(base, outcome="deny", ids=[])))
        self.assertIsNone(watch.delivery_record({"event": "turn.end", "session_id": "s1"}))

    def test_turn_end_needs_session_and_start_time(self):
        ev = {"event": "turn.end", "session_id": "s1", "ts_epoch": 100.0}
        self.assertTrue(watch.is_turn_end(ev, "s1", 100.0))
        self.assertTrue(watch.is_turn_end(ev, "s1", 99.9))
        self.assertFalse(watch.is_turn_end(ev, "s1", 100.1), "更早的 turn.end 属于上一回合")
        self.assertFalse(watch.is_turn_end(ev, "s2", 0.0))
        self.assertFalse(watch.is_turn_end(dict(ev, event="hook.fired"), "s1", 0.0))

    def test_event_tail_reads_only_complete_new_lines(self):
        tail = watch.EventTail(self.home / "events.log")
        self.append_event({"event": "a"})
        self.assertEqual([e["event"] for e in tail.read_new()], ["a"])
        self.assertEqual(tail.read_new(), [])
        with open(self.home / "events.log", "a", encoding="utf-8") as f:
            f.write('{"event": "half')  # no newline yet
        self.assertEqual(tail.read_new(), [])
        with open(self.home / "events.log", "a", encoding="utf-8") as f:
            f.write('-done"}\n')
        self.assertEqual([e["event"] for e in tail.read_new()], ["half-done"])
        # 轮转 / 截断后从头再读
        (self.home / "events.log").write_text(json.dumps({"event": "fresh"}) + "\n", encoding="utf-8")
        self.assertEqual([e["event"] for e in tail.read_new()], ["fresh"])


class TestClaim(TempHome):
    def test_pid_name_is_safe(self):
        self.assertEqual(core.watch_pid_name("sess-A_1"), "watch.sess-A_1.pid")
        self.assertEqual(core.watch_pid_name("a/b c"), "watch.a_b_c.pid")
        self.assertEqual(core.watch_pid_name(""), "watch.auto.pid")

    def test_live_holder_blocks_and_stale_file_does_not(self):
        child = subprocess.Popen([PY, "-c", "import time; time.sleep(30)"])
        try:
            name = core.watch_pid_name("sess-B")
            core.write_pid(name, child.pid)
            got_name, holder = watch.claim_watch("sess-B")
            self.assertIsNone(got_name)
            self.assertEqual(holder, child.pid)
        finally:
            child.kill()
            child.wait(timeout=15)
        name, holder = watch.claim_watch("sess-B")
        self.assertEqual(holder, 0)
        self.assertEqual(name, core.watch_pid_name("sess-B"))
        self.assertEqual(core.read_pid(name), os.getpid())
        self.assertTrue(core.clear_pid(name, pid=os.getpid()))

    def test_live_watchers_lists_only_alive_pids(self):
        core.write_pid(core.watch_pid_name("sess-live"), os.getpid())
        core.write_pid(core.watch_pid_name("sess-dead"), 99999999)
        live = core.live_watchers()
        self.assertIn(("sess-live", os.getpid()), live)
        self.assertNotIn(("sess-dead", 99999999), live)
        core.clear_pid(core.watch_pid_name("sess-live"), pid=os.getpid())


class TestStatusCli(TempHome):
    def status(self) -> str:
        r = subprocess.run([PY, str(CLI), "status"], capture_output=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.decode("utf-8", errors="replace")

    def test_reports_watcher_running_or_not(self):
        self.assertIn("进度 watcher: 未运行", self.status())
        core.write_pid(core.watch_pid_name("sess-A"), os.getpid())
        try:
            out = self.status()
            self.assertIn("进度 watcher: 运行中", out)
            self.assertIn("session=sess-A", out)
        finally:
            core.clear_pid(core.watch_pid_name("sess-A"), pid=os.getpid())


class TestWatcherProcess(TempHome):
    def test_max_seconds_cap_exits_zero_with_final_line(self):
        r = subprocess.run(
            [PY, str(WATCH), "--session", "sess-cap", "--interval", "0.05",
             "--heartbeat", "0.2", "--max-seconds", "0.6"],
            capture_output=True, env=self.env, timeout=40)
        out = r.stdout.decode("utf-8", errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [x for x in out.splitlines() if x.strip()]
        self.assertTrue(lines, "watcher 至少打印一行状态")
        self.assertIn("[interject]", lines[0])
        self.assertIn("上限，退出", lines[-1])
        self.assertEqual(list(self.home.glob("watch.*.pid")), [], "退出后要删掉自己的 pid 文件")

    def test_turn_end_after_start_exits_zero(self):
        p = self.start_watcher("--session", "sess-T", "--interval", "0.05",
                               "--heartbeat", "0.2", "--max-seconds", "20")
        try:
            q = self.reader(p)
            first, _ = self.wait_line(q, lambda ln: "[interject]" in ln)
            self.assertIn("会话 sess-T", first)
            self.append_event({"ts": core.now_iso(), "ts_epoch": time.time(),
                               "event": "turn.end", "session_id": "sess-T"})
            rest = self.drain(q, timeout=15)
            rc = p.wait(timeout=15)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=15)
            for stream in (p.stdout, p.stderr):
                try:
                    stream.close()
                except Exception:
                    pass
        self.assertEqual(rc, 0)
        self.assertTrue(any("回合结束，退出" in ln for ln in rest), rest)
        self.assertEqual(list(self.home.glob("watch.*.pid")), [])

    def test_old_turn_end_is_ignored_and_auto_session_follows_events(self):
        now = time.time()
        self.append_event({"ts": core.now_iso(now - 50), "ts_epoch": now - 50, "event": "hook.fired",
                           "hook_event": "UserPromptSubmit", "session_id": "sess-old", "outcome": "none"})
        self.append_event({"ts": core.now_iso(now - 40), "ts_epoch": now - 40,
                           "event": "turn.end", "session_id": "sess-old"})
        core.add_interjection("给新会话的插话")
        p = self.start_watcher("--interval", "0.05", "--heartbeat", "0.2", "--max-seconds", "20")
        try:
            q = self.reader(p)
            first, _ = self.wait_line(q, lambda ln: "[interject]" in ln)
            self.assertIn("会话 sess-old", first)
            self.assertIn("待消费 1", first)
            self.assertIsNone(p.poll(), "上一回合的 turn.end 不能让它退出")
            self.assertTrue((self.home / "watch.sess-old.pid").exists())

            self.append_event({"ts": core.now_iso(), "ts_epoch": time.time(), "event": "hook.fired",
                               "hook_event": "PreToolUse", "session_id": "sess-new",
                               "outcome": "none", "tool": "Read"})
            line, _ = self.wait_line(q, lambda ln: "会话 sess-new" in ln)
            self.assertIn("待消费 1", line)
            self.assertTrue((self.home / "watch.sess-new.pid").exists())
            self.assertFalse((self.home / "watch.sess-old.pid").exists(), "跟随新会话后旧 pid 文件要清掉")

            self.append_event({"ts": core.now_iso(), "ts_epoch": time.time(),
                               "event": "turn.end", "session_id": "sess-new"})
            rest = self.drain(q, timeout=15)
            rc = p.wait(timeout=15)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=15)
            for stream in (p.stdout, p.stderr):
                try:
                    stream.close()
                except Exception:
                    pass
        self.assertEqual(rc, 0)
        self.assertTrue(any("回合结束，退出" in ln for ln in rest), rest)
        self.assertEqual(list(self.home.glob("watch.*.pid")), [])

    def test_second_instance_reports_already_watching(self):
        first = self.start_watcher("--session", "sess-D", "--interval", "0.05",
                                   "--heartbeat", "0.2", "--max-seconds", "20")
        try:
            q = self.reader(first)
            self.wait_line(q, lambda ln: "[interject]" in ln)
            r = subprocess.run(
                [PY, str(WATCH), "--session", "sess-D", "--interval", "0.05", "--max-seconds", "20"],
                capture_output=True, env=self.env, timeout=30)
            out = r.stdout.decode("utf-8", errors="replace")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("already watching pid=", out)
            self.assertIn(str(first.pid), out)
            self.assertIsNone(first.poll(), "第一个 watcher 应继续运行")
        finally:
            if first.poll() is None:
                self.append_event({"ts": core.now_iso(), "ts_epoch": time.time(),
                                   "event": "turn.end", "session_id": "sess-D"})
                try:
                    first.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    first.kill()
                    first.wait(timeout=15)
            for stream in (first.stdout, first.stderr):
                try:
                    stream.close()
                except Exception:
                    pass

    def test_progress_line_updates_on_add_and_hook_delivery(self):
        text = "别改测试文件，只改源码，然后先跑一遍单元测试再继续"
        p = self.start_watcher("--session", "sess-P", "--interval", "0.05",
                               "--heartbeat", "0.2", "--max-seconds", "20")
        try:
            q = self.reader(p)
            first, _ = self.wait_line(q, lambda ln: "[interject]" in ln)
            self.assertIn("待消费 0", first)
            self.assertIn("最近投递 -", first)

            entry = core.add_interjection(text, source="cli")
            line, _ = self.wait_line(q, lambda ln: "待消费 1" in ln)
            self.assertIn("本会话已消费 0", line)

            out = self.run_hook({"hook_event_name": "PreToolUse", "session_id": "sess-P",
                                 "tool_name": "Bash", "tool_input": {"command": "echo hi"}})
            self.assertIn("permissionDecision", out)  # deny 消费了这条插话
            # hook 先写游标再写日志，watcher 可能先打印一条「最近投递 -」，随后带上投递记录
            line, _ = self.wait_line(q, lambda ln: f"id={entry['id'][:8]}" in ln)
            self.assertIn("待消费 0", line)
            self.assertIn("本会话已消费 1", line)
            self.assertIn(f"「{text[:20]}…」", line)
            self.assertRegex(line, r"最近投递 \d\d:\d\d:\d\d id=")

            self.append_event({"ts": core.now_iso(), "ts_epoch": time.time(),
                               "event": "turn.end", "session_id": "sess-P"})
            rest = self.drain(q, timeout=15)
            rc = p.wait(timeout=15)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=15)
            for stream in (p.stdout, p.stderr):
                try:
                    stream.close()
                except Exception:
                    pass
        self.assertEqual(rc, 0)
        self.assertTrue(any("回合结束，退出" in ln for ln in rest), rest)


if __name__ == "__main__":
    unittest.main(verbosity=2)
