"""Unit tests for the one-shot popup, its pid / single-instance plumbing and the new CLI commands.

Run from the repo root:
    python -m unittest discover -s adapters/workbuddy/tests -v
Every test points INTERJECT_HOME at a throw-away directory; the real data dir is never touched.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
WB = HERE.parent  # adapters/workbuddy/
REPO = HERE.parents[2]  # repo root

from adapters.workbuddy import core  # noqa: E402
from adapters.workbuddy import install as installer  # noqa: E402

POPUP = REPO / "widget" / "hotkey_popup.pyw"
CLI = REPO / "bin" / "interject.py"
PY = sys.executable
IS_WIN = sys.platform.startswith("win")

# a python that can actually build tkinter windows (the test runner may not have tkinter)
def _tk_ok(exe: str) -> bool:
    try:
        return subprocess.run([exe, "-c", "import tkinter"], capture_output=True, timeout=20).returncode == 0
    except Exception:
        return False


TK_PY = PY if _tk_ok(PY) else None
if TK_PY is None and IS_WIN:
    found = installer.find_python(need_tk=True)
    if found and _tk_ok(found):
        TK_PY = found


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod


popup = _load("interject_popup_under_test", POPUP)
cli = _load("interject_cli_under_test", CLI)


class TempHome(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="interject-popup-"))
        (self.home / "inbox.jsonl").write_text("", encoding="utf-8")
        (self.home / "cursor.json").write_text('{"version":1,"voided":[],"sessions":{}}', encoding="utf-8")
        (self.home / "config.json").write_text('{"hotkey":"ctrl+alt+i"}', encoding="utf-8")
        self.env = dict(os.environ, INTERJECT_HOME=str(self.home), PYTHONIOENCODING="utf-8")
        self._old_home = os.environ.get("INTERJECT_HOME")
        os.environ["INTERJECT_HOME"] = str(self.home)

    def tearDown(self):
        core.stop_popup()
        if self._old_home is None:
            os.environ.pop("INTERJECT_HOME", None)
        else:
            os.environ["INTERJECT_HOME"] = self._old_home
        shutil.rmtree(self.home, ignore_errors=True)

    def inbox(self) -> list[dict]:
        p = self.home / "inbox.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]

    def widget_log(self) -> list[dict]:
        p = self.home / "widget.log"
        if not p.exists():
            return []
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


class TestSubmit(TempHome):
    def test_submit_writes_inbox_with_hotkey_source(self):
        entry = popup.submit("  别改测试文件，只改源码  ")
        self.assertIsNotNone(entry)
        rows = self.inbox()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "别改测试文件，只改源码")
        self.assertEqual(rows[0]["source"], "hotkey")
        self.assertEqual(rows[0]["id"], entry["id"])
        self.assertTrue(rows[0]["ts"] > 0)
        self.assertEqual([e["event"] for e in self.widget_log()], ["popup.submit"])

    def test_blank_text_writes_nothing(self):
        for text in ("", "   ", "\t\n", None):
            self.assertIsNone(popup.submit(text))
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.widget_log(), [])

    def test_two_submits_are_two_entries(self):
        a = popup.submit("先做甲")
        b = popup.submit("再做乙")
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual([r["text"] for r in self.inbox()], ["先做甲", "再做乙"])

    def test_submit_attaches_sid_only_for_recent_session(self):
        fresh = {"ts": core.now_iso(), "ts_epoch": time.time(), "event": "hook.fired", "session_id": "sid-live"}
        (self.home / core.EVENTS).write_text(json.dumps(fresh) + "\n", encoding="utf-8")
        popup.submit("活跃会话插话")
        self.assertEqual(self.inbox()[-1]["sid"], "sid-live")
        stale = {"ts": core.now_iso(), "ts_epoch": time.time() - 300, "event": "hook.fired", "session_id": "sid-old"}
        (self.home / core.EVENTS).write_text(json.dumps(stale) + "\n", encoding="utf-8")
        popup.submit("空闲插话")
        self.assertEqual(self.inbox()[-1]["sid"], "")


class TestPidFile(TempHome):
    def test_write_read_clear_own_pid(self):
        core.write_pid(core.WIDGET_PID)
        self.assertEqual(core.read_pid(core.WIDGET_PID), os.getpid())
        self.assertEqual(core.live_pid(core.WIDGET_PID), os.getpid())
        # foreign pid: must not remove someone else's file
        self.assertFalse(core.clear_pid(core.WIDGET_PID, pid=os.getpid() + 100000))
        self.assertEqual(core.read_pid(core.WIDGET_PID), os.getpid())
        self.assertTrue(core.clear_pid(core.WIDGET_PID, pid=os.getpid()))
        self.assertEqual(core.read_pid(core.WIDGET_PID), 0)

    def test_stale_pid_is_not_alive_and_does_not_block(self):
        # a real process we start and let exit, so its pid is genuinely dead
        p = subprocess.Popen([PY, "-c", "pass"])
        p.wait(timeout=30)
        core.write_pid(core.WIDGET_PID, p.pid)
        self.assertEqual(core.live_pid(core.WIDGET_PID), 0)
        # a fresh popup overwrites the stale file and holds the mutex
        handle = core.acquire_popup_mutex()
        try:
            self.assertIsNotNone(handle, "stale pid file must not block a new popup")
            core.write_pid(core.WIDGET_PID)
            self.assertEqual(core.read_pid(core.WIDGET_PID), os.getpid())
        finally:
            core.release_popup_mutex(handle)

    def test_corrupt_pid_file_reads_as_zero(self):
        (self.home / core.WIDGET_PID).write_text("not-a-pid", encoding="utf-8")
        self.assertEqual(core.read_pid(core.WIDGET_PID), 0)
        self.assertEqual(core.live_pid(core.WIDGET_PID), 0)


@unittest.skipUnless(IS_WIN, "named mutex is Windows-only")
class TestSingleInstance(TempHome):
    def test_second_acquire_is_refused_and_released_on_close(self):
        self.assertFalse(core.popup_running())
        h = core.acquire_popup_mutex()
        self.assertIsNotNone(h)
        try:
            self.assertIsNone(core.acquire_popup_mutex(), "second popup must not start")
            self.assertTrue(core.popup_running())
        finally:
            core.release_popup_mutex(h)
        self.assertFalse(core.popup_running())
        h2 = core.acquire_popup_mutex()
        self.assertIsNotNone(h2)
        core.release_popup_mutex(h2)

    def test_mutex_is_scoped_to_the_data_dir(self):
        other = Path(tempfile.mkdtemp(prefix="interject-other-"))
        h = core.acquire_popup_mutex()
        try:
            name_a = core.popup_mutex_name()
            os.environ["INTERJECT_HOME"] = str(other)
            name_b = core.popup_mutex_name()
            self.assertNotEqual(name_a, name_b)
        finally:
            os.environ["INTERJECT_HOME"] = str(self.home)
            core.release_popup_mutex(h)
            shutil.rmtree(other, ignore_errors=True)


class TestPlatformBranch(TempHome):
    def test_main_refuses_non_windows(self):
        rc = popup.main(platform_name="linux")
        self.assertNotEqual(rc, 0)
        self.assertEqual(self.inbox(), [])

    def test_cli_popup_refuses_non_windows(self):
        rc = cli.cmd_popup([], platform_name="darwin")
        self.assertNotEqual(rc, 0)


class TestCliPopupCommands(TempHome):
    def test_popup_already_open_reports_and_returns_zero(self):
        if not IS_WIN:
            self.skipTest("popup is Windows-only")
        h = core.acquire_popup_mutex()
        try:
            rc = cli.cmd_popup([], platform_name="win32")
            self.assertEqual(rc, 0)
        finally:
            core.release_popup_mutex(h)

    def test_popup_start_failure_returns_nonzero(self):
        if not IS_WIN:
            self.skipTest("popup is Windows-only")
        orig = cli.launch_popup

        def boom():
            raise FileNotFoundError("no popup script")

        cli.launch_popup = boom
        try:
            rc = cli.cmd_popup([], platform_name="win32")
        finally:
            cli.launch_popup = orig
        self.assertNotEqual(rc, 0)

    def test_stop_is_idempotent_when_nothing_runs(self):
        r = subprocess.run([PY, str(CLI), "stop"], capture_output=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.decode("utf-8", errors="replace")
        self.assertIn("没有正在运行的插话窗口", out)

    def test_status_reports_popup_state(self):
        r = subprocess.run([PY, str(CLI), "status"], capture_output=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.decode("utf-8", errors="replace")
        self.assertIn("插话窗口: 未运行", out)
        self.assertIn("events.log", out)

    def test_bare_cli_maps_to_popup(self):
        self.assertEqual(cli.main.__code__.co_argcount, 1)
        r = subprocess.run([PY, str(CLI), "--help"], capture_output=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0)
        self.assertIn("popup", r.stdout.decode("utf-8", errors="replace"))


@unittest.skipUnless(IS_WIN and TK_PY, "one-shot popup needs Windows + a python with tkinter")
class TestPopupProcess(TempHome):
    """Runs the real popup process. INTERJECT_POPUP_TEST_ENTER types text and presses Enter."""

    def start_popup(self, extra_env: dict | None = None) -> subprocess.Popen:
        env = dict(self.env)
        env.pop("INTERJECT_POPUP_TEST_ENTER", None)
        if extra_env:
            env.update(extra_env)
        return subprocess.Popen([TK_PY, str(POPUP)], env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=0x08000000)  # CREATE_NO_WINDOW

    def wait_log(self, event: str, timeout: float = 25.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for rec in self.widget_log():
                if rec.get("event") == event:
                    return rec
            time.sleep(0.05)
        self.fail(f"widget.log 未出现 {event}: {self.widget_log()}")

    def test_enter_writes_inbox_then_process_exits(self):
        p = self.start_popup({"INTERJECT_POPUP_TEST_ENTER": "自动化测试插话"})
        try:
            rc = p.wait(timeout=40)
        finally:
            if p.poll() is None:
                p.kill()
        self.assertEqual(rc, 0)
        rows = self.inbox()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "自动化测试插话")
        self.assertEqual(rows[0]["source"], "hotkey")
        events = [e["event"] for e in self.widget_log()]
        self.assertIn("popup.start", events)
        self.assertEqual(events[-1], "popup.exit")
        self.assertEqual(self.widget_log()[-1]["reason"], "submitted")
        self.assertEqual(core.read_pid(core.WIDGET_PID), 0, "退出时必须删掉自己的 pid 文件")

    def test_second_popup_refuses_while_first_is_open(self):
        first = self.start_popup()
        try:
            self.wait_log("popup.start")
            second = self.start_popup({"INTERJECT_POPUP_TEST_ENTER": "不该被写进去"})
            rc2 = second.wait(timeout=40)
            self.assertEqual(rc2, 0)
            self.assertEqual(self.inbox(), [], "第二个弹窗必须直接退出，不能写入")
            self.assertTrue(any(e["event"] == "popup.already_running" for e in self.widget_log()))
            self.assertIsNone(first.poll(), "第一个弹窗应仍然开着")
        finally:
            core.stop_popup()
            if first.poll() is None:
                first.kill()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and core.read_pid(core.WIDGET_PID):
            time.sleep(0.05)


if __name__ == "__main__":
    unittest.main(verbosity=2)
