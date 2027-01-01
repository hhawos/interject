"""Tests for the WorkBuddy-scoped hotkey daemon, launcher and foreground gate.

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

DAEMON = REPO / "widget" / "hotkey_daemon.pyw"
LAUNCHER = REPO / "bin" / "start_hotkey_daemon.py"
CLI = REPO / "bin" / "interject.py"
PY = sys.executable
IS_WIN = sys.platform.startswith("win")


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod


daemon = _load("interject_daemon_under_test", DAEMON)
cli = _load("interject_cli_daemon_under_test", CLI)
launcher = _load("interject_launcher_under_test", LAUNCHER)


def _tk_ok(exe: str) -> bool:
    try:
        return subprocess.run([exe, "-c", "import tkinter"], capture_output=True, timeout=20).returncode == 0
    except Exception:
        return False


TK_PY = PY if _tk_ok(PY) else (installer.find_python(need_tk=True) if IS_WIN else None)
if TK_PY and not _tk_ok(TK_PY):
    TK_PY = None


class TempHome(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="interject-daemon-"))
        (self.home / "inbox.jsonl").write_text("", encoding="utf-8")
        (self.home / "cursor.json").write_text('{"version":1,"voided":[],"sessions":{}}', encoding="utf-8")
        (self.home / "config.json").write_text('{"hotkey":"ctrl+alt+i"}', encoding="utf-8")
        # Use a hotkey unlikely to be owned by Explorer's old .lnk during tests.
        self.env = dict(os.environ, INTERJECT_HOME=str(self.home), PYTHONIOENCODING="utf-8",
                        INTERJECT_HOTKEY="ctrl+alt+f9")
        self._old_home = os.environ.get("INTERJECT_HOME")
        os.environ["INTERJECT_HOME"] = str(self.home)

    def tearDown(self):
        core.stop_daemon()
        core.stop_popup()
        if self._old_home is None:
            os.environ.pop("INTERJECT_HOME", None)
        else:
            os.environ["INTERJECT_HOME"] = self._old_home
        shutil.rmtree(self.home, ignore_errors=True)

    def widget_log(self) -> list[dict]:
        p = self.home / "widget.log"
        if not p.exists():
            return []
        return [json.loads(x) for x in p.read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]

    def inbox(self) -> list[dict]:
        return [json.loads(x) for x in (self.home / "inbox.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]

    def wait_event(self, event: str, count: int = 1, timeout: float = 20.0) -> list[dict]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            hits = [e for e in self.widget_log() if e.get("event") == event]
            if len(hits) >= count:
                return hits
            time.sleep(0.05)
        self.fail(f"widget.log 未出现 {count} 次 {event}: {[e.get('event') for e in self.widget_log()]}")


class TestForegroundScope(TempHome):
    def test_only_workbuddy_process_or_title_passes(self):
        orig = daemon.foreground_info
        try:
            for info, expected in (
                ({"process": "WorkBuddy-app", "title": ""}, True),
                ({"process": "WORKBUDDY-APP", "title": ""}, True),
                ({"process": "WorkBuddy-app.exe", "title": ""}, True),
                ({"process": "explorer.exe", "title": "WorkBuddy - 项目"}, True),
                ({"process": "notepad.exe", "title": "untitled.txt"}, False),
                ({"process": "WindowsTerminal.exe", "title": "bash"}, False),
                ({"process": "", "title": ""}, False),
            ):
                daemon.foreground_info = lambda i=info: i
                self.assertEqual(daemon.is_host_foreground(), expected, info)
        finally:
            daemon.foreground_info = orig

    def test_foreground_info_shape(self):
        info = daemon.foreground_info()
        self.assertEqual(set(("hwnd", "pid", "process", "title")) - set(info), set())


@unittest.skipUnless(IS_WIN, "named mutex is Windows-only")
class TestSingleInstance(TempHome):
    def test_daemon_mutex_is_exclusive_and_separate_from_popup(self):
        self.assertFalse(core.daemon_running())
        self.assertNotEqual(core.daemon_mutex_name(), core.popup_mutex_name())
        h = core.acquire_daemon_mutex()
        self.assertIsNotNone(h)
        try:
            self.assertIsNone(core.acquire_daemon_mutex())
            self.assertTrue(core.daemon_running())
            p = core.acquire_popup_mutex()
            self.assertIsNotNone(p, "daemon mutex must not block the popup mutex")
            core.release_popup_mutex(p)
        finally:
            core.release_daemon_mutex(h)
        self.assertFalse(core.daemon_running())

    def test_stale_daemon_pid_does_not_block(self):
        p = subprocess.Popen([PY, "-c", "pass"])
        p.wait(timeout=20)
        core.write_pid(core.DAEMON_PID, p.pid)
        self.assertEqual(core.live_pid(core.DAEMON_PID), 0)
        h = core.acquire_daemon_mutex()
        self.assertIsNotNone(h)
        core.release_daemon_mutex(h)


class TestPlatformDegradation(TempHome):
    def test_daemon_refuses_non_windows(self):
        self.assertEqual(daemon.main(platform_name="linux"), 3)
        self.assertIn("hotkey.daemon.unsupported", [e["event"] for e in self.widget_log()])

    def test_launcher_returns_zero_without_windows(self):
        orig = sys.platform
        try:
            sys.platform = "linux"
            self.assertEqual(launcher.main(), 0)
        finally:
            sys.platform = orig
        self.assertIn("hotkey.daemon.launcher.unsupported", [e["event"] for e in self.widget_log()])


class TestCliDaemonCommands(TempHome):
    def test_status_and_popup_compatibility(self):
        rc = cli.cmd_daemon(["status"], platform_name="win32")
        self.assertEqual(rc, 0)
        if IS_WIN:
            h = core.acquire_daemon_mutex()
            p = core.acquire_popup_mutex()
            try:
                self.assertEqual(cli.cmd_popup([], platform_name="win32"), 0)
                self.assertEqual(cli.cmd_daemon(["status"], platform_name="win32"), 0)
                self.assertEqual(cli.cmd_daemon(["bogus"], platform_name="win32"), 2)
            finally:
                core.release_popup_mutex(p)
                core.release_daemon_mutex(h)


@unittest.skipUnless(IS_WIN and TK_PY, "daemon needs Windows + a python with tkinter")
class TestDaemonProcess(TempHome):
    def start_daemon(self, extra_env: dict | None = None) -> subprocess.Popen:
        env = dict(self.env)
        env.pop("INTERJECT_DAEMON_TEST_ENTER", None)
        env.pop("INTERJECT_DAEMON_TEST_TWICE", None)
        if extra_env:
            env.update(extra_env)
        return subprocess.Popen([TK_PY, str(DAEMON)], env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=0x08000000)  # CREATE_NO_WINDOW

    def test_prewarmed_popup_reuse_and_survives_enter(self):
        p = self.start_daemon({"INTERJECT_DAEMON_TEST_ENTER": "预热弹窗插话",
                               "INTERJECT_DAEMON_TEST_TWICE": "1"})
        try:
            ready = self.wait_event("hotkey.daemon.ready")
            self.assertEqual(ready[0]["pid"], p.pid)
            self.wait_event("hotkey.daemon.test.entered", count=2)
            self.assertIsNone(p.poll(), "Enter 提交后守护必须继续待命")
            self.assertEqual(core.read_pid(core.DAEMON_PID), p.pid)
            self.assertTrue(core.daemon_running())
            rows = self.inbox()
            self.assertEqual([r["text"] for r in rows], ["预热弹窗插话", "预热弹窗插话 第二条"])
            self.assertEqual([r["source"] for r in rows], ["hotkey", "hotkey"])
            events = [e["event"] for e in self.widget_log()]
            self.assertEqual(events.count("popup.ui.init"), 1, "弹窗 UI 只初始化一次（预热复用）")
            self.assertEqual(events.count("popup.shown"), 2)
            self.assertEqual(events.count("popup.hide"), 2)
            self.assertEqual(events.count("popup.submit"), 2)
            self.assertNotIn("popup.exit", events)
        finally:
            core.stop_daemon()
            if p.poll() is None:
                p.kill()
            p.wait(timeout=10)

    def _seed_daemon_recycle(self, consumed: list[str]) -> None:
        entry = {"id": "old1", "ts": 1700000000.0, "text": "请只改 " + "核心模块 " * 20 + "，不要动测试文件",
                 "source": "hotkey", "sid": "sid-a"}
        (self.home / core.INBOX).write_text(json.dumps(entry, ensure_ascii=False) + "\n", encoding="utf-8")
        st = core.default_state()
        st["sessions"] = {"sid-a": {"consumed": consumed, "updated": 1700000010.0}}
        core.save_state(st)
        ev = {"ts": core.now_iso(), "ts_epoch": time.time(),
              "event": "hook.fired", "session_id": "sid-a"}
        (self.home / core.EVENTS).write_text(json.dumps(ev, ensure_ascii=False) + "\n", encoding="utf-8")

    def test_prewarmed_popup_consumed_recycle_only_refills(self):
        long_text = "请只改 " + "核心模块 " * 20 + "，不要动测试文件"
        self._seed_daemon_recycle(["old1"])
        cursor_before = core.load_state()
        p = self.start_daemon({"INTERJECT_DAEMON_TEST_RECYCLE": "old1",
                               "INTERJECT_DAEMON_TEST_ENTER_RECYCLED": "1"})
        try:
            self.wait_event("hotkey.daemon.ready")
            recycled = self.wait_event("hotkey.daemon.test.recycled")[0]
            self.assertEqual(recycled["entry"], long_text)
            self.assertEqual(recycled["chars"], len(long_text))
            self.assertEqual(recycled["rows"], 1)
            self.assertIsNone(p.poll(), "回填回车后守护必须继续待命")
            self.assertEqual(core.load_state(), cursor_before)
            rows = self.inbox()
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[-1]["text"], long_text)
            self.assertEqual(rows[-1]["source"], "hotkey")
            self.assertNotEqual(rows[-1]["id"], "old1")
            events = [e["event"] for e in self.widget_log()]
            self.assertEqual(events.count("popup.ui.init"), 1)
            self.assertEqual(events.count("popup.recycle"), 1)
            self.assertEqual(events.count("popup.delete"), 0)
            rec = [e for e in self.widget_log() if e["event"] == "popup.recycle"][0]
            self.assertEqual((rec["id"], rec["status"], rec["removed"]), ("old1", "consumed", False))
            self.assertEqual(events.count("popup.submit"), 1)
            self.assertNotIn("popup.exit", events)
        finally:
            core.stop_daemon()
            if p.poll() is None:
                p.kill()
            p.wait(timeout=10)

    def test_prewarmed_popup_pending_recycle_removes_and_submits_new_id(self):
        long_text = "请只改 " + "核心模块 " * 20 + "，不要动测试文件"
        self._seed_daemon_recycle([])
        p = self.start_daemon({"INTERJECT_DAEMON_TEST_RECYCLE": "old1",
                               "INTERJECT_DAEMON_TEST_ENTER_RECYCLED": "1"})
        try:
            self.wait_event("hotkey.daemon.ready")
            recycled = self.wait_event("hotkey.daemon.test.recycled")[0]
            self.assertEqual(recycled["entry"], long_text)
            self.assertEqual(recycled["chars"], len(long_text))
            self.assertEqual(recycled["rows"], 0)
            self.assertIsNone(p.poll(), "回填回车后守护必须继续待命")
            self.assertEqual(core.load_state()["deleted"], ["old1"])
            self.assertEqual(core.load_state()["voided"], ["old1"])
            rows = self.inbox()
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[-1]["text"], long_text)
            self.assertEqual(rows[-1]["source"], "hotkey")
            self.assertNotEqual(rows[-1]["id"], "old1")
            events = [e["event"] for e in self.widget_log()]
            self.assertEqual(events.count("popup.ui.init"), 1)
            self.assertEqual(events.count("popup.recycle"), 1)
            rec = [e for e in self.widget_log() if e["event"] == "popup.recycle"][0]
            self.assertEqual((rec["id"], rec["status"], rec["removed"]), ("old1", "pending", True))
            self.assertEqual(events.count("popup.submit"), 1)
            self.assertNotIn("popup.exit", events)
        finally:
            core.stop_daemon()
            if p.poll() is None:
                p.kill()
            p.wait(timeout=10)

    def test_launcher_is_idempotent_and_fast_when_ready(self):
        r1 = subprocess.run([PY, str(LAUNCHER)], env=self.env, capture_output=True, timeout=15)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.wait_event("hotkey.daemon.ready")
        self.assertTrue(core.daemon_running())
        t0 = time.monotonic()
        r2 = subprocess.run([PY, str(LAUNCHER)], env=self.env, capture_output=True, timeout=15)
        elapsed = time.monotonic() - t0
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertLess(elapsed, 0.2, f"守护已在跑时启动器应 <0.2s 返回，实测 {elapsed:.3f}s")
        already = [e for e in self.widget_log() if e["event"] == "hotkey.daemon.launcher.already"]
        self.assertTrue(already)
        self.assertEqual(len([e for e in self.widget_log() if e["event"] == "hotkey.daemon.ready"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
