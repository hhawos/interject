"""Unit tests for the Trae adapter: hooks.json merge, PowerShell commands, hook pipe.

Run from the repo root:
    python -m unittest discover -s adapters/trae/tests -v
Every test uses a throw-away INTERJECT_HOME and temp config paths; real Trae
config and data are never touched.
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
from pathlib import Path

HERE = Path(__file__).resolve().parent
TRAE = HERE.parent  # adapters/trae/
REPO = HERE.parents[2]  # repo root
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from adapters.trae import install as installer  # noqa: E402
from interject_core import hookconfig  # noqa: E402

HOOK = TRAE / "hooks" / "interject_hook.py"
CLI = REPO / "bin" / "interject.py"
PY = sys.executable


class TempHome(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="interject-trae-test-"))
        (self.home / "inbox.jsonl").write_text("", encoding="utf-8")
        (self.home / "cursor.json").write_text('{"version":1,"voided":[],"sessions":{}}', encoding="utf-8")
        (self.home / "config.json").write_text('{"hotkey":"ctrl+alt+i"}', encoding="utf-8")
        self.env = dict(os.environ, INTERJECT_HOME=str(self.home), PYTHONIOENCODING="utf-8")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def run_hook(self, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        r = subprocess.run([PY, str(HOOK)], input=data, capture_output=True, env=self.env, timeout=30)
        self.assertEqual(r.returncode, 0, f"hook exit {r.returncode} stderr={r.stderr!r}")
        out = r.stdout.decode("utf-8", errors="replace").strip()
        return json.loads(out) if out else None

    def add(self, text: str, source: str = "cli") -> dict:
        r = subprocess.run([PY, str(CLI), "add", text], capture_output=True, env=self.env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", errors="replace"))
        rows = self.inbox_rows()
        return rows[-1]

    def state(self) -> dict:
        return json.loads((self.home / "cursor.json").read_text(encoding="utf-8"))

    def inbox_rows(self) -> list[dict]:
        return [json.loads(x) for x in (self.home / "inbox.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]

    def events(self) -> list[dict]:
        p = self.home / "events.log"
        if not p.exists():
            return []
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


class TestPowerShellCommand(unittest.TestCase):
    def test_spaces_and_forward_slashes(self):
        cmd = installer.build_ps_hook_command(
            r"C:\Program Files\Python312\python.exe",
            r"C:\Users\A B\.trae\interrupt\app\hooks\interject_hook.py")
        self.assertIn("$P='C:/Program Files/Python312/python.exe'", cmd)
        self.assertIn("& $P -S 'C:/Users/A B/.trae/interrupt/app/hooks/interject_hook.py'", cmd)

    def test_apostrophe_doubled(self):
        cmd = installer.build_ps_hook_command("/home/o'brien/python3", "/x/interject_hook.py")
        self.assertIn("'/home/o''brien/python3'", cmd)

    def test_ends_with_exit_zero_and_falls_back_to_path_python(self):
        cmd = installer.build_ps_hook_command("/x/python3", "/x/interject_hook.py")
        self.assertTrue(cmd.endswith("exit 0"))
        self.assertIn("if (-not (Test-Path $P)) { $P='python' }", cmd)

    def test_is_pure(self):
        a = installer.build_ps_hook_command(sys.executable, "/x/interject_hook.py")
        b = installer.build_ps_hook_command(sys.executable, Path("/x/interject_hook.py"))
        self.assertEqual(a, b)


class TestHooksJsonMerge(unittest.TestCase):
    CMD = "$P='/usr/bin/python3'; & $P -S '/opt/interject/hooks/interject_hook.py' 2>$null; exit 0"
    SESSION_CMD = "$P='/usr/bin/python3'; & $P -S '/opt/interject/bin/start_hotkey_daemon.py' 2>$null; exit 0"

    def patched(self, existing_cfg):
        p = Path(tempfile.mkdtemp(prefix="interject-trae-cfg-")) / "hooks.json"
        if existing_cfg is not None:
            p.write_text(json.dumps(existing_cfg, ensure_ascii=False), encoding="utf-8")
        res = installer.patch_hooks(p, self.CMD, self.SESSION_CMD)
        return p, res

    def tearDown(self):
        for d in Path(tempfile.gettempdir()).glob("interject-trae-cfg-*"):
            shutil.rmtree(d, ignore_errors=True)

    def test_merges_and_wraps_version(self):
        existing = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "echo other"}]}]}}
        p, res = self.patched(existing)
        self.assertTrue(res["changed"])
        cfg = json.loads(p.read_text(encoding="utf-8"))
        self.assertEqual(cfg["version"], 1)
        merged = cfg["hooks"]
        # foreign hooks untouched
        self.assertEqual(merged["PreToolUse"][0]["hooks"][0]["command"], "echo other")
        self.assertEqual(merged["PreToolUse"][0]["matcher"], "Bash")
        # our 5 groups appended, matcher "*"
        ours = merged["PreToolUse"][1]
        self.assertIn(hookconfig.MARKER, ours["hooks"][0]["command"])
        self.assertEqual(ours["matcher"], "*")
        for ev in ("PostToolUse", "Stop", "UserPromptSubmit", "SessionStart"):
            self.assertIn(ev, merged)
        self.assertIn(hookconfig.DAEMON_MARKER,
                      json.dumps(merged["SessionStart"], ensure_ascii=False))

    def test_idempotent_no_rewrite(self):
        p, res1 = self.patched(None)
        cfg_before = p.read_text(encoding="utf-8")
        res2 = installer.patch_hooks(p, self.CMD, self.SESSION_CMD)
        self.assertFalse(res2["changed"], "第二次 install 不应改写")
        self.assertEqual(cfg_before, p.read_text(encoding="utf-8"))

    def test_backup_created(self):
        existing = {"description": "policy", "hooks": {}}
        p, res = self.patched(existing)
        self.assertTrue(res["backup"])
        bak = Path(res["backup"])
        self.assertEqual(json.loads(bak.read_text(encoding="utf-8")), existing)
        cfg = json.loads(p.read_text(encoding="utf-8"))
        self.assertEqual(cfg["description"], "policy")

    def test_bad_json_refused(self):
        p = Path(tempfile.mkdtemp(prefix="interject-trae-bad-")) / "hooks.json"
        p.write_text("{not json", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            installer.patch_hooks(p, self.CMD)
        self.assertEqual(p.read_text(encoding="utf-8"), "{not json", "失败时原文件不动")
        shutil.rmtree(p.parent, ignore_errors=True)

    def test_strip_only_ours(self):
        mixed = hookconfig.merged_hooks(
            {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo keep"}]}]},
            self.CMD, self.SESSION_CMD)
        clean, removed = hookconfig.strip_our_hooks(mixed)
        self.assertEqual(removed, 5)
        self.assertEqual(clean, {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "echo keep"}]}]})


class TestTraeEventPipe(TempHome):
    """Feed sample Trae stdin JSON per event; assert outputs and cursor."""

    def test_pre_tool_use_deny_with_trae_fields(self):
        e = self.add("别改测试文件，只改源码")
        out = self.run_hook({"hook_event_name": "PreToolUse", "session_id": "sess-A",
                             "cwd": str(self.home), "workspace_roots": [str(self.home)],
                             "tool_use_id": "t1", "tool_name": "Edit", "llm_tool_name": "Edit",
                             "tool_input": {"file_path": "x"}})
        self.assertIsNotNone(out)
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "deny")
        self.assertIn("别改测试文件，只改源码", hso["permissionDecisionReason"])
        self.assertIn("Edit", hso["permissionDecisionReason"])
        self.assertIn(e["id"], self.state()["sessions"]["sess-A"]["consumed"])
        # consumed entries are never delivered twice
        self.assertIsNone(self.run_hook({"hook_event_name": "PreToolUse", "session_id": "sess-A",
                                         "tool_name": "Edit"}))

    def test_post_tool_use_additional_context(self):
        self.add("改方向 B")
        out = self.run_hook({"hook_event_name": "PostToolUse", "session_id": "sess-A",
                             "tool_name": "Bash", "tool_response": {"stdout": "ok"}})
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PostToolUse")
        self.assertIn("改方向 B", hso["additionalContext"])
        self.assertNotIn("permissionDecision", hso)

    def test_stop_block(self):
        self.add("还没跑测试，别收尾")
        out = self.run_hook({"hook_event_name": "Stop", "session_id": "sess-A",
                             "stop_hook_active": False, "loop_count": 0, "last_assistant_message": "done"})
        self.assertEqual(out["decision"], "block")
        self.assertIn("还没跑测试，别收尾", out["reason"])
        self.assertIn("不要结束回合", out["reason"])

    def test_user_prompt_submit_slash_and_plain(self):
        e = self.add("已排队的插话")
        out = self.run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "sess-A",
                             "prompt": "/breakin 别用方案B，改走A"})
        self.assertEqual(out["decision"], "block")
        self.assertIn("已写入插话", out["reason"])
        rows = self.inbox_rows()
        self.assertEqual(rows[-1]["text"], "别用方案B，改走A")
        self.assertEqual(rows[-1]["source"], "slash")
        self.assertEqual(self.state()["voided"], [])
        # plain prompt keeps pending (never auto-void)
        self.assertIsNone(self.run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "sess-A",
                                         "prompt": "普通消息"}))
        self.assertEqual(self.state()["voided"], [])
        fired = [x for x in self.events() if x.get("event") == "hook.fired"]
        self.assertEqual(fired[-1]["outcome"], "kept")
        # status / list / clear
        st = self.run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "sess-A", "prompt": "/breakin"})
        self.assertIn("待消费 2 条", st["reason"])
        lst = self.run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "sess-A", "prompt": "/breakin list"})
        self.assertIn(e["id"], lst["reason"])
        clr = self.run_hook({"hook_event_name": "UserPromptSubmit", "session_id": "sess-A", "prompt": "/breakin clear"})
        self.assertIn("已清空 2 条", clr["reason"])
        self.assertEqual(len(self.state()["voided"]), 2)

    def test_session_start_and_notification_are_silent(self):
        self.add("不投递到这些事件")
        self.assertIsNone(self.run_hook({"hook_event_name": "SessionStart", "session_id": "sess-A",
                                         "source": "startup"}))
        self.assertIsNone(self.run_hook({"hook_event_name": "Notification", "session_id": "sess-A",
                                         "notification_type": "permission_request"}))
        self.assertEqual(self.state()["sessions"], {})

    def test_malformed_inputs_never_fail(self):
        for raw in (b"", b"not json", b"[]", b"null"):
            r = subprocess.run([PY, str(HOOK)], input=raw, capture_output=True, env=self.env, timeout=30)
            self.assertEqual(r.returncode, 0)
            self.assertEqual(r.stdout.strip(), b"")


class TestTraeDefaults(unittest.TestCase):
    def test_glue_default_data_dir_is_trae(self):
        env = {k: v for k, v in os.environ.items() if k != "INTERJECT_HOME"}
        r = subprocess.run([PY, "-c",
                            "import sys; sys.path.insert(0, r'{}'); import core; print(core.data_dir())".format(TRAE)],
                           capture_output=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(Path(r.stdout.decode().strip()), Path.home() / ".trae" / "interrupt")

    def test_interject_home_still_overrides(self):
        r = subprocess.run([PY, "-c",
                            "import sys; sys.path.insert(0, r'{}'); import core; print(core.data_dir())".format(TRAE)],
                           capture_output=True, env=dict(os.environ, INTERJECT_HOME=r"D:/x y"), timeout=30)
        self.assertEqual(Path(r.stdout.decode().strip()), Path(r"D:/x y"))

    def test_foreground_scope_written_by_ensure(self):
        home = Path(tempfile.mkdtemp(prefix="interject-trae-fg-"))
        old = os.environ.get("INTERJECT_HOME")
        os.environ["INTERJECT_HOME"] = str(home)
        try:
            installer.ensure_foreground_config()
            cfg = json.loads((home / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["foreground_proc"], "Trae")
            self.assertEqual(cfg["foreground_title"], "trae")
        finally:
            if old is None:
                os.environ.pop("INTERJECT_HOME", None)
            else:
                os.environ["INTERJECT_HOME"] = old
            shutil.rmtree(home, ignore_errors=True)

    def test_detect_config_path_prefers_existing_trae_cn(self):
        home = Path(tempfile.mkdtemp(prefix="interject-trae-home-"))
        (home / ".trae").mkdir()
        (home / ".trae-cn").mkdir()
        (home / ".trae-cn" / "hooks.json").write_text("{}", encoding="utf-8")
        old = Path.home
        try:
            Path.home = lambda: home  # type: ignore
            self.assertEqual(installer.detect_config_path(), home / ".trae-cn" / "hooks.json")
            (home / ".trae" / "hooks.json").write_text("{}", encoding="utf-8")
            self.assertEqual(installer.detect_config_path(), home / ".trae" / "hooks.json")
            (home / ".trae" / "hooks.json").unlink()
            (home / ".trae-cn" / "hooks.json").unlink()
            self.assertEqual(installer.detect_config_path(), home / ".trae" / "hooks.json")
        finally:
            Path.home = old  # type: ignore
            shutil.rmtree(home, ignore_errors=True)


@unittest.skipUnless(shutil.which("powershell.exe"), "needs PowerShell (Trae runs hook commands through it)")
class TestPsCommandRuns(unittest.TestCase):
    """Executes the generated PowerShell command like Trae would on Windows."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="interject-trae-ps-"))
        (self.home / "inbox.jsonl").write_text("", encoding="utf-8")
        (self.home / "cursor.json").write_text('{"version":1,"voided":[],"sessions":{}}', encoding="utf-8")
        self.env = dict(os.environ, INTERJECT_HOME=str(self.home), PYTHONIOENCODING="utf-8")

    def tearDown(self):
        shutil.rmtree(self.home, ignore_errors=True)

    def test_command_with_spaces_in_paths_delivers_deny(self):
        # copy the hook into a path with spaces to prove the quoting works
        hook_dir = self.home / "app dir with spaces" / "hooks"
        hook_dir.mkdir(parents=True)
        hook = hook_dir / "interject_hook.py"
        shutil.copy2(HOOK, hook)
        core_dir = self.home / "app dir with spaces"
        shutil.copy2(TRAE / "core.py", core_dir / "core.py")
        shutil.copytree(REPO / "interject_core", core_dir / "interject_core")
        # an interjection waiting for sess-A
        entry = {"id": "ps1", "ts": time.time(), "text": "PS 管道插话", "source": "cli", "sid": "sess-A"}
        (self.home / "inbox.jsonl").write_text(json.dumps(entry, ensure_ascii=False) + "\n", encoding="utf-8")

        cmd = installer.build_ps_hook_command(PY, hook)
        self.assertIn("app dir with spaces", cmd)
        ps = shutil.which("powershell.exe")
        payload = json.dumps({"hook_event_name": "PreToolUse", "session_id": "sess-A", "tool_name": "Bash"})
        r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", cmd],
                           input=payload.encode("utf-8"), capture_output=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout.decode("utf-8", errors="replace"))
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "deny")
        self.assertIn("PS 管道插话", hso["permissionDecisionReason"])
        self.assertEqual(self.state_consumed(), "ps1")

    def state_consumed(self) -> str:
        st = json.loads((self.home / "cursor.json").read_text(encoding="utf-8"))
        return st["sessions"]["sess-A"]["consumed"][0]

    def test_broken_script_never_blocks(self):
        cmd = installer.build_ps_hook_command(PY, self.home / "no_such_dir" / "interject_hook.py")
        ps = shutil.which("powershell.exe")
        r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", cmd],
                           input=b"{}", capture_output=True, env=self.env, timeout=60)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), b"")


if __name__ == "__main__":
    unittest.main(verbosity=2)
