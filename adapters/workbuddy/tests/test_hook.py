"""Unit tests for the interrupt hook, CLI and settings merge.

Run from the repo root:
    python -m unittest discover -s adapters/workbuddy/tests -v
Every test uses a throw-away INTERJECT_HOME, the real user data dir is never touched.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
WB = HERE.parent  # adapters/workbuddy/
REPO = HERE.parents[2]  # repo root

from adapters.workbuddy import install as installer  # noqa: E402

HOOK = WB / "hooks" / "interject_hook.py"
CLI = REPO / "bin" / "interject.py"
PY = sys.executable


class HookTestBase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="interject-test-"))
        (self.home / "inbox.jsonl").write_text("", encoding="utf-8")
        (self.home / "cursor.json").write_text('{"version":1,"voided":[],"sessions":{}}', encoding="utf-8")
        (self.home / "config.json").write_text('{"hotkey":"ctrl+alt+i"}', encoding="utf-8")
        self.env = dict(os.environ, INTERJECT_HOME=str(self.home), PYTHONIOENCODING="utf-8")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    # helpers ---------------------------------------------------------
    def run_hook(self, payload, raw: bytes | None = None):
        data = raw if raw is not None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        r = subprocess.run([PY, str(HOOK)], input=data, capture_output=True, env=self.env, timeout=30)
        return r

    def hook(self, event: str, **extra):
        payload = {"hook_event_name": event, "session_id": "sess-A", "cwd": str(self.home), "transcript_path": ""}
        payload.update(extra)
        r = self.run_hook(payload)
        self.assertEqual(r.returncode, 0, f"hook exit {r.returncode} stderr={r.stderr!r}")
        out = r.stdout.decode("utf-8", errors="replace").strip()
        return json.loads(out) if out else None

    def add(self, text: str, source: str = "cli") -> dict:
        r = subprocess.run([PY, str(CLI), "add", text], capture_output=True, env=self.env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", errors="replace"))
        lines = [json.loads(x) for x in (self.home / "inbox.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        return lines[-1]

    def state(self) -> dict:
        return json.loads((self.home / "cursor.json").read_text(encoding="utf-8"))

    def inbox_rows(self) -> list[dict]:
        return [json.loads(x) for x in (self.home / "inbox.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]

    def events(self) -> list[dict]:
        p = self.home / "events.log"
        if not p.exists():
            return []
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


class TestNoInterjection(HookTestBase):
    def test_pre_tool_use_silent(self):
        out = self.hook("PreToolUse", tool_name="Bash", tool_input={"command": "ls"}, tool_use_id="t1")
        self.assertIsNone(out)
        self.assertEqual(self.state()["sessions"], {})

    def test_all_events_silent(self):
        for ev in ("PreToolUse", "PostToolUse", "Stop", "UserPromptSubmit"):
            self.assertIsNone(self.hook(ev, tool_name="Read"))

    def test_unknown_event_silent(self):
        self.assertIsNone(self.hook("Notification", message="hi"))

    def test_fired_logged_every_time(self):
        self.hook("PreToolUse", tool_name="Bash")
        evs = [e for e in self.events() if e.get("event") == "hook.fired"]
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["outcome"], "none")
        self.assertEqual(evs[0]["hook_event"], "PreToolUse")


class TestPreToolUse(HookTestBase):
    def test_deny_and_reason(self):
        e = self.add("别改测试文件，只改源码", "hotkey")
        out = self.hook("PreToolUse", tool_name="Edit", tool_input={"file_path": "x"}, tool_use_id="t1")
        self.assertIsNotNone(out)
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "deny")
        reason = hso["permissionDecisionReason"]
        self.assertIn("<user-interjection", reason)
        self.assertIn('source="cli"', reason)  # added through the CLI wrapper
        self.assertIn("别改测试文件，只改源码", reason)
        self.assertIn("Edit", reason)
        self.assertIn("重新规划", reason)
        st = self.state()
        self.assertIn(e["id"], st["sessions"]["sess-A"]["consumed"])

    def test_consumed_not_delivered_twice(self):
        self.add("第一条")
        self.assertIsNotNone(self.hook("PreToolUse", tool_name="Bash"))
        self.assertIsNone(self.hook("PreToolUse", tool_name="Bash"))
        self.assertIsNone(self.hook("PreToolUse", tool_name="Read"))
        fired = [e for e in self.events() if e.get("event") == "hook.fired"]
        self.assertEqual([e["outcome"] for e in fired], ["deny", "none", "none"])

    def test_new_session_does_not_see_old_session_entry(self):
        e = self.add("给 A 的插话")
        out_a = self.hook("PreToolUse", tool_name="Bash", session_id="sess-A")
        self.assertIsNotNone(out_a)
        self.assertEqual(self.inbox_rows()[-1]["sid"], "sess-A")
        out_b = self.hook("PreToolUse", tool_name="Bash", session_id="sess-B")
        self.assertIsNone(out_b, "A 会话消费过的插话不再注入 B 会话")
        self.assertIsNone(self.hook("PreToolUse", tool_name="Bash", session_id="sess-A"))

    def test_multiple_in_order(self):
        e1 = self.add("先做甲")
        time.sleep(0.02)
        e2 = self.add("再做乙")
        out = self.hook("PreToolUse", tool_name="Bash")
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertLess(reason.index("先做甲"), reason.index("再做乙"))
        self.assertEqual(reason.count("<user-interjection"), 2)
        consumed = self.state()["sessions"]["sess-A"]["consumed"]
        self.assertEqual(consumed, [e1["id"], e2["id"]])

    def test_subagent_does_not_consume(self):
        self.add("给主会话的插话")
        out = self.hook("PreToolUse", tool_name="Bash", agent_type="general-purpose", agent_id="task-1")
        self.assertIsNone(out)
        self.assertEqual(self.state()["sessions"], {})
        fired = [e for e in self.events() if e.get("event") == "hook.fired"]
        self.assertEqual(fired[-1]["outcome"], "skip_subagent")
        main = self.hook("PreToolUse", tool_name="Bash", agent_type="default")
        self.assertIsNotNone(main)

    def test_shipped_main_agent_cli_receives(self):
        # product.internal.json: the default main agent is named "cli"
        self.add("给 cli 主会话的插话")
        out = self.hook("PreToolUse", tool_name="Bash", agent_type="cli", agent_id="store-1")
        self.assertIsNotNone(out)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(len(self.state()["sessions"]["sess-A"]["consumed"]), 1)

    def test_two_concurrent_hooks_consume_once(self):
        self.add("只消费一次")
        payload = json.dumps({"hook_event_name": "PreToolUse", "session_id": "sess-A", "tool_name": "Bash"}).encode()

        def fire():
            r = subprocess.run([PY, str(HOOK)], input=payload, capture_output=True, env=self.env, timeout=30)
            return r.stdout.decode("utf-8", errors="replace").strip()

        with ThreadPoolExecutor(max_workers=2) as ex:
            outs = list(ex.map(lambda _: fire(), range(2)))
        denies = [o for o in outs if o]
        self.assertEqual(len(denies), 1, f"并发时只能有一个 deny，实际: {outs}")


class TestPostToolUse(HookTestBase):
    def test_additional_context(self):
        e = self.add("改方向 B")
        out = self.hook("PostToolUse", tool_name="Bash", tool_response={"stdout": "ok"})
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PostToolUse")
        self.assertIn("改方向 B", hso["additionalContext"])
        self.assertIn("之后插话", hso["additionalContext"])
        self.assertNotIn("permissionDecision", hso)
        self.assertIn(e["id"], self.state()["sessions"]["sess-A"]["consumed"])
        self.assertIsNone(self.hook("PostToolUse", tool_name="Bash"))
        self.assertEqual([x["outcome"] for x in self.events() if x.get("event") == "hook.fired"], ["inject", "none"])

    def test_subagent_skipped(self):
        self.add("x")
        self.assertIsNone(self.hook("PostToolUse", tool_name="Bash", agent_type="general-purpose"))
        self.assertEqual(self.state()["sessions"], {})


class TestStop(HookTestBase):
    def test_block(self):
        e = self.add("还没跑测试，别收尾")
        out = self.hook("Stop", stop_hook_active=False, last_assistant_message="done")
        self.assertEqual(out["decision"], "block")
        self.assertIn("还没跑测试，别收尾", out["reason"])
        self.assertIn("不要结束回合", out["reason"])
        self.assertIn(e["id"], self.state()["sessions"]["sess-A"]["consumed"])
        self.assertIsNone(self.hook("Stop", stop_hook_active=True))
        self.assertEqual([x["outcome"] for x in self.events() if x.get("event") == "hook.fired"], ["block", "none"])


class TestUserPromptSubmit(HookTestBase):
    def test_plain_prompt_keeps_pending_and_later_boundary_injects(self):
        e1 = self.add("保留插话 1")
        time.sleep(0.01)
        e2 = self.add("保留插话 2")
        out = self.hook("UserPromptSubmit", prompt="我自己在对话框里说了")
        self.assertIsNone(out, "普通对话消息不阻断")
        st = self.state()
        self.assertEqual(st["voided"], [])
        fired = [x for x in self.events() if x.get("event") == "hook.fired"]
        self.assertEqual(fired[0]["outcome"], "kept")
        self.assertEqual(fired[0]["count"], 2)
        # 同一会话的下一个边界照常注入
        nxt = self.hook("PreToolUse", tool_name="Bash", session_id="sess-A")
        reason = nxt["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("保留插话 1", reason)
        self.assertIn("保留插话 2", reason)
        self.assertEqual(self.state()["sessions"]["sess-A"]["consumed"], [e1["id"], e2["id"]])

    def test_kept_pending_survives_multiple_messages_and_other_boundaries(self):
        e = self.add("排队等 Stop 的插话")
        for i in range(3):
            self.assertIsNone(self.hook("UserPromptSubmit", prompt=f"普通对话 {i}"))
        self.assertEqual(self.state()["voided"], [])
        out = self.hook("Stop", stop_hook_active=False)
        self.assertEqual(out["decision"], "block")
        self.assertIn("排队等 Stop 的插话", out["reason"])
        self.assertIn(e["id"], self.state()["sessions"]["sess-A"]["consumed"])

    def test_no_pending_no_void(self):
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="hi"))
        fired = [x for x in self.events() if x.get("event") == "hook.fired"]
        self.assertEqual(fired[-1]["outcome"], "none")


class TestSlashBreakin(HookTestBase):
    """`/breakin` typed in the WorkBuddy input box: UserPromptSubmit blocks the
    prompt and writes the text into the inbox instead of talking to the model."""

    def inbox(self) -> list[dict]:
        p = self.home / "inbox.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]

    def test_raw_prompt_writes_inbox_and_blocks(self):
        earlier = self.add("之前写的插话")
        out = self.hook("UserPromptSubmit", prompt="/breakin 别用方案B，改走A")
        self.assertEqual(out["decision"], "block")
        self.assertIn("已写入插话", out["reason"])
        self.assertIn("没有作为对话发给模型", out["reason"])
        rows = self.inbox()
        self.assertEqual(len(rows), 2)
        entry = rows[-1]
        self.assertEqual(entry["text"], "别用方案B，改走A")
        self.assertEqual(entry["source"], "slash")
        self.assertIn(entry["id"], out["reason"])
        # 写插话不是用户在发新消息：既有待消费插话不作废
        self.assertEqual(self.state()["voided"], [])
        fired = [e for e in self.events() if e.get("event") == "hook.fired"]
        self.assertEqual(fired[-1]["outcome"], "slash_add")
        # 下一条边界取走两条，新那条带 source="slash"
        nxt = self.hook("PreToolUse", tool_name="Bash")
        reason = nxt["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("之前写的插话", reason)
        self.assertIn('source="slash"', reason)
        self.assertIn("别用方案B，改走A", reason)
        self.assertIn(earlier["id"], self.state()["sessions"]["sess-A"]["consumed"])
        self.assertIn(entry["id"], self.state()["sessions"]["sess-A"]["consumed"])

    def test_expanded_skill_prompt(self):
        # WorkBuddy 把 `/breakin …` 当同名技能展开后再触发 UserPromptSubmit
        prompt = (
            "插话协议（breakin）……\n"
            "<command-message>breakin</command-message> <command-name>/breakin</command-name>"
            " <command-args>改走方案A</command-args>"
        )
        out = self.hook("UserPromptSubmit", prompt=prompt)
        self.assertEqual(out["decision"], "block")
        rows = self.inbox()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "改走方案A")
        self.assertEqual(rows[0]["source"], "slash")
        self.assertEqual(self.state()["voided"], [])
        fired = [e for e in self.events() if e.get("event") == "hook.fired"]
        self.assertEqual(fired[-1]["form"], "skill")

    def test_expanded_without_args_is_status(self):
        prompt = (
            "<command-message>breakin</command-message> <command-name>/breakin</command-name>"
        )
        out = self.hook("UserPromptSubmit", prompt=prompt)
        self.assertEqual(out["decision"], "block")
        self.assertIn("待消费 0 条", out["reason"])
        self.assertIn("用法", out["reason"])
        self.assertEqual(self.inbox(), [])

    def test_quotes_are_unwrapped_but_inner_quotes_kept(self):
        out = self.hook("UserPromptSubmit", prompt='/breakin "别改测试文件，\'单引号\'也保留"')
        self.assertEqual(out["decision"], "block")
        self.assertEqual(self.inbox()[-1]["text"], "别改测试文件，'单引号'也保留")
        self.hook("UserPromptSubmit", prompt="/breakin “中文引号包住的一句”")
        self.assertEqual(self.inbox()[-1]["text"], "中文引号包住的一句")

    def test_quoted_subcommand_is_text(self):
        out = self.hook("UserPromptSubmit", prompt='/breakin "clear"')
        self.assertEqual(out["decision"], "block")
        self.assertIn("已写入插话", out["reason"])
        self.assertEqual(self.inbox()[-1]["text"], "clear")
        self.assertEqual(self.state()["voided"], [])

    def test_multiline(self):
        self.hook("UserPromptSubmit", prompt="/breakin 第一行\n第二行")
        self.assertEqual(self.inbox()[-1]["text"], "第一行\n第二行")
        self.hook("UserPromptSubmit", prompt=(
            "<command-name>/breakin</command-name> <command-args>甲\n乙</command-args>"))
        self.assertEqual(self.inbox()[-1]["text"], "甲\n乙")

    def test_empty_args_returns_status_and_usage(self):
        self.add("已有的插话")
        out = self.hook("UserPromptSubmit", prompt="/breakin")
        self.assertEqual(out["decision"], "block")
        self.assertIn("待消费 1 条", out["reason"])
        self.assertIn("用法", out["reason"])
        self.assertIn("/breakin list", out["reason"])
        self.assertEqual(len(self.inbox()), 1)
        self.assertEqual(self.state()["voided"], [])
        out2 = self.hook("UserPromptSubmit", prompt="   /breakin   \n")
        self.assertEqual(out2["decision"], "block")
        self.assertIn("待消费 1 条", out2["reason"])
        fired = [e for e in self.events() if e.get("event") == "hook.fired"]
        self.assertEqual([e["outcome"] for e in fired], ["slash_status", "slash_status"])

    def test_list_and_clear(self):
        e = self.add("列给我看")
        out = self.hook("UserPromptSubmit", prompt="/breakin list")
        self.assertEqual(out["decision"], "block")
        self.assertIn(e["id"], out["reason"])
        self.assertIn("列给我看", out["reason"])
        out = self.hook("UserPromptSubmit", prompt="/breakin CLEAR")
        self.assertEqual(out["decision"], "block")
        self.assertIn("已清空 1 条", out["reason"])
        self.assertEqual(self.state()["voided"], [e["id"]])
        out = self.hook("UserPromptSubmit", prompt="/breakin list")
        self.assertIn("没有待消费插话", out["reason"])

    def test_user_query_wrapper(self):
        out = self.hook("UserPromptSubmit", prompt="<channel>x</channel><user_query>/breakin 包在标签里</user_query>")
        self.assertEqual(out["decision"], "block")
        self.assertEqual(self.inbox()[-1]["text"], "包在标签里")

    def test_plain_prompts_never_void_and_never_block(self):
        for prompt in ("/breakinx 不是命令", "/breakin-other hi", "先别动，我跟你说 /breakin 怎么用", "正常一句话", ""):
            e = self.add("排队插话")
            out = self.hook("UserPromptSubmit", prompt=prompt)
            self.assertIsNone(out, f"prompt={prompt!r}")
            self.assertEqual(self.state()["voided"], [], f"prompt={prompt!r}")
            self.assertIn(e["id"], [m["id"] for m in self.inbox()])
        # 队列里 5 条都还在，下一条 PostToolUse 边界一次性注入
        nxt = self.hook("PostToolUse", tool_name="Bash")
        self.assertEqual(nxt["hookSpecificOutput"]["additionalContext"].count("<user-interjection"), 5)

    def test_interrupt_belongs_to_host_and_passes_through(self):
        # `/interrupt` 已让位给宿主自己的命令：任何以它开头的 prompt 都不再被拦
        for prompt in ("/interrupt 原命令", "/interrupt list", "/interrupt"):
            e = self.add("排队插话")
            out = self.hook("UserPromptSubmit", prompt=prompt)
            self.assertIsNone(out, f"prompt={prompt!r}")
            self.assertEqual(self.state()["voided"], [], f"prompt={prompt!r}")
            self.assertIn(e["id"], [m["id"] for m in self.inbox()])
        fired = [x for x in self.events() if x.get("event") == "hook.fired"]
        self.assertEqual([x["outcome"] for x in fired[-3:]], ["kept", "kept", "kept"])
        nxt = self.hook("PostToolUse", tool_name="Bash")
        self.assertEqual(nxt["hookSpecificOutput"]["additionalContext"].count("<user-interjection"), 3)


class TestSessionScoping(HookTestBase):
    """Interjections belong to one session; other sessions never see them."""

    def slash(self, text: str, sid: str):
        return self.hook("UserPromptSubmit", prompt=f"/breakin {text}", session_id=sid)

    def test_two_sessions_are_invisible_to_each_other(self):
        self.slash("只给 A", "sess-A")
        self.slash("只给 B", "sess-B")
        self.assertEqual(self.inbox_rows()[-1]["sid"], "sess-B")
        out_a = self.hook("PreToolUse", tool_name="Bash", session_id="sess-A")
        self.assertIn("只给 A", out_a["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertNotIn("只给 B", out_a["hookSpecificOutput"]["permissionDecisionReason"])
        out_b = self.hook("PreToolUse", tool_name="Bash", session_id="sess-B")
        self.assertIn("只给 B", out_b["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertNotIn("只给 A", out_b["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIsNone(self.hook("PreToolUse", tool_name="Bash", session_id="sess-C"))

    def test_unassigned_entry_claimed_by_first_hook(self):
        row = {"id": "legacy1", "ts": time.time(), "text": "旧格式无 sid", "source": "cli"}
        (self.home / "inbox.jsonl").write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
        out = self.hook("PreToolUse", tool_name="Bash", session_id="sess-A")
        self.assertIsNotNone(out)
        self.assertEqual(self.inbox_rows()[0]["sid"], "sess-A")
        self.assertIsNone(self.hook("PreToolUse", tool_name="Bash", session_id="sess-B"))

    def test_user_prompt_submit_keeps_both_sessions(self):
        a = self.slash("A 的插话", "sess-A")
        b = self.slash("B 的插话", "sess-B")
        self.assertEqual(a["decision"], "block")
        self.assertEqual(b["decision"], "block")
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="B 自己说话", session_id="sess-B"))
        self.assertEqual(self.state()["voided"], [])
        out_a = self.hook("PreToolUse", tool_name="Bash", session_id="sess-A")
        self.assertIn("A 的插话", out_a["hookSpecificOutput"]["permissionDecisionReason"])
        out_b = self.hook("PreToolUse", tool_name="Bash", session_id="sess-B")
        self.assertIn("B 的插话", out_b["hookSpecificOutput"]["permissionDecisionReason"])

    def test_slash_status_list_and_clear_are_per_session(self):
        self.slash("A 的插话", "sess-A")
        status_b = self.hook("UserPromptSubmit", prompt="/breakin", session_id="sess-B")
        self.assertIn("待消费 0 条", status_b["reason"])
        list_b = self.hook("UserPromptSubmit", prompt="/breakin list", session_id="sess-B")
        self.assertIn("没有待消费插话", list_b["reason"])
        clear_b = self.hook("UserPromptSubmit", prompt="/breakin clear", session_id="sess-B")
        self.assertIn("已清空 0 条", clear_b["reason"])
        self.assertEqual(self.state()["voided"], [])
        status_a = self.hook("UserPromptSubmit", prompt="/breakin", session_id="sess-A")
        self.assertIn("待消费 1 条", status_a["reason"])
        clear_a = self.hook("UserPromptSubmit", prompt="/breakin clear", session_id="sess-A")
        self.assertIn("已清空 1 条", clear_a["reason"])
        self.assertEqual(self.state()["voided"], [self.inbox_rows()[0]["id"]])


class TestBadInput(HookTestBase):
    def test_malformed_inputs_never_fail(self):
        cases = [b"", b"   \n", b"not json", b"[]", b"null", b'{"hook_event_name": 123}', b"\xff\xfe\x00bad"]
        for raw in cases:
            r = self.run_hook(None, raw=raw)
            self.assertEqual(r.returncode, 0, f"raw={raw!r} stderr={r.stderr!r}")
            self.assertEqual(r.stdout.strip(), b"", f"raw={raw!r} stdout={r.stdout!r}")

    def test_missing_fields_ok(self):
        r = self.run_hook({"hook_event_name": "PreToolUse"})
        self.assertEqual(r.returncode, 0)
        r2 = self.run_hook({"session_id": "x"})
        self.assertEqual(r2.returncode, 0)

    def test_corrupt_cursor_recovers(self):
        (self.home / "cursor.json").write_text("{not json", encoding="utf-8")
        (self.home / "inbox.jsonl").write_text("garbage\n" + json.dumps({"id": "a1", "ts": time.time(), "text": "有效插话", "source": "cli"}) + "\n", encoding="utf-8")
        out = self.hook("PreToolUse", tool_name="Bash")
        self.assertIsNotNone(out)
        self.assertIn("有效插话", out["hookSpecificOutput"]["permissionDecisionReason"])


class TestCli(HookTestBase):
    def cli(self, *args):
        r = subprocess.run([PY, str(CLI), *args], capture_output=True, env=self.env, timeout=30)
        return r.returncode, r.stdout.decode("utf-8", errors="replace")

    def test_add_list_clear_status(self):
        rc, out = self.cli("add", "CLI 插话内容")
        self.assertEqual(rc, 0)
        self.assertIn("待消费 1 条", out)
        rc, out = self.cli("list")
        self.assertEqual(rc, 0)
        self.assertIn("PENDING", out)
        self.assertIn("CLI 插话内容", out)
        rc, out = self.cli("status")
        self.assertEqual(rc, 0)
        self.assertIn("待消费: 1 条", out)
        self.assertIn("events.log", out)
        rc, out = self.cli("clear")
        self.assertEqual(rc, 0)
        self.assertIn("已清空 1 条", out)
        rc, out = self.cli("list")
        self.assertIn("voided", out)
        self.assertIn("待消费合计: 0 条", out)

    def test_add_empty_fails_cleanly(self):
        rc, out = self.cli("add", "")
        self.assertEqual(rc, 2)
        self.assertIn("用法", out)

    def test_unknown_command(self):
        rc, out = self.cli("frobnicate")
        self.assertEqual(rc, 2)

    def test_add_then_hook(self):
        self.cli("add", "来自 CLI 的插话")
        out = self.hook("PreToolUse", tool_name="Bash")
        self.assertIn("来自 CLI 的插话", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_add_attaches_sid_only_for_recent_activity(self):
        fresh = {"ts": "now", "ts_epoch": time.time(), "event": "hook.fired", "session_id": "sess-active"}
        (self.home / "events.log").write_text(json.dumps(fresh) + "\n", encoding="utf-8")
        self.cli("add", "活跃会话插话")
        self.assertEqual(self.inbox_rows()[-1]["sid"], "sess-active")
        stale = {"ts": "old", "ts_epoch": time.time() - 300, "event": "hook.fired", "session_id": "sess-old"}
        (self.home / "events.log").write_text(json.dumps(stale) + "\n", encoding="utf-8")
        self.cli("add", "空闲时插话")
        self.assertEqual(self.inbox_rows()[-1]["sid"], "")


class TestSettingsMerge(unittest.TestCase):
    CMD = "P='/usr/local/bin/python3'; [ -x \"$P\" ] || P=python; \"$P\" '/opt/interject/hooks/interject_hook.py' 2>/dev/null; exit 0"
    SESSION_CMD = "P='/usr/local/bin/python3'; [ -x \"$P\" ] || P=python; \"$P\" -S '/opt/interject/bin/start_hotkey_daemon.py' 2>/dev/null; exit 0"

    def test_preserves_foreign_hooks_and_keys(self):
        existing = {
            "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo other"}]}],
            "Stop": [{"hooks": [{"type": "command", "command": "echo stop-other"}]}],
            "SessionStart": [{"hooks": [{"type": "command", "command": "echo session-other"}]}],
        }
        merged = installer.merged_hooks(existing, self.CMD, self.SESSION_CMD)
        self.assertEqual(merged["PreToolUse"][0]["hooks"][0]["command"], "echo other")
        self.assertEqual(len(merged["PreToolUse"]), 2)
        self.assertIn(installer.MARKER, merged["PreToolUse"][1]["hooks"][0]["command"])
        self.assertEqual(merged["Stop"][0]["hooks"][0]["command"], "echo stop-other")
        self.assertEqual(len(merged["Stop"]), 2)
        self.assertEqual(len(merged["PostToolUse"]), 1)
        self.assertEqual(len(merged["UserPromptSubmit"]), 1)
        self.assertEqual(merged["PreToolUse"][1]["matcher"], "*")
        self.assertEqual(merged["SessionStart"][0]["hooks"][0]["command"], "echo session-other")
        self.assertIn(installer.DAEMON_MARKER, merged["SessionStart"][1]["hooks"][0]["command"])

    def test_idempotent(self):
        m1 = installer.merged_hooks(None, self.CMD, self.SESSION_CMD)
        m2 = installer.merged_hooks(m1, self.CMD, self.SESSION_CMD)
        self.assertEqual(json.dumps(m1, sort_keys=True), json.dumps(m2, sort_keys=True))

    def test_strip_only_ours(self):
        mixed = installer.merged_hooks(
            {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo keep"}]}]},
            self.CMD, self.SESSION_CMD)
        clean, removed = installer.strip_our_hooks(mixed)
        self.assertEqual(removed, 5)
        self.assertEqual(clean, {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo keep"}]}]})

    def test_strip_all_returns_empty(self):
        clean, removed = installer.strip_our_hooks(installer.merged_hooks(None, self.CMD, self.SESSION_CMD))
        self.assertEqual(removed, 5)
        self.assertEqual(clean, {})

    def test_hook_command_shape(self):
        cmd = installer.build_hook_command(
            r"C:\Program Files\Python312\python.exe",
            Path(r"C:\Users\A B\.workbuddy\interrupt\app\hooks\interject_hook.py"))
        self.assertIn("'C:/Program Files/Python312/python.exe'", cmd)
        self.assertIn("interject_hook.py", cmd)
        self.assertTrue(cmd.endswith("exit 0"))
        self.assertIn("'C:/Users/A B/.workbuddy/interrupt/app/hooks/interject_hook.py'", cmd)


if __name__ == "__main__":
    unittest.main(verbosity=2)
