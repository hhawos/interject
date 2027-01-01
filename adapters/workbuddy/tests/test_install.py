"""Unit tests for the portable install layer: hook command, path resolution, degradation.

Run from the repo root:
    python -m unittest discover -s adapters/workbuddy/tests -v
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
WB = HERE.parent  # adapters/workbuddy/

from adapters.workbuddy import core  # noqa: E402
from adapters.workbuddy import install as installer  # noqa: E402


class TestBuildHookCommand(unittest.TestCase):
    def test_windows_path_with_spaces_is_single_quoted(self):
        cmd = installer.build_hook_command(
            r"C:\Program Files\Python312\python.exe",
            r"C:\Users\A B\.workbuddy\interrupt\app\hooks\interject_hook.py")
        self.assertIn("P='C:/Program Files/Python312/python.exe'", cmd)
        self.assertIn("'C:/Users/A B/.workbuddy/interrupt/app/hooks/interject_hook.py'", cmd)

    def test_posix_paths_pass_through(self):
        cmd = installer.build_hook_command("/usr/bin/python3", "/home/a b/.workbuddy/interrupt/app/hooks/interject_hook.py")
        self.assertIn("P='/usr/bin/python3'", cmd)
        self.assertIn("'/home/a b/.workbuddy/interrupt/app/hooks/interject_hook.py'", cmd)

    def test_ends_with_exit_zero_and_has_python_fallback(self):
        cmd = installer.build_hook_command("/usr/bin/python3", "/x/interject_hook.py")
        self.assertTrue(cmd.endswith("exit 0"))
        self.assertIn('[ -x "$P" ] || P=python', cmd)

    def test_apostrophe_in_path_is_escaped(self):
        cmd = installer.build_hook_command("/home/o'brien/python3", "/x/interject_hook.py")
        self.assertIn("'/home/o'\\''brien/python3'", cmd)

    def test_is_pure(self):
        a = installer.build_hook_command(sys.executable, Path("/x/interject_hook.py"))
        b = installer.build_hook_command(sys.executable, "/x/interject_hook.py")
        self.assertEqual(a, b)
        self.assertEqual(a, installer.build_hook_command(sys.executable, Path("/x/interject_hook.py")))


class TestBuildPosixCliWrapper(unittest.TestCase):
    def test_shape(self):
        text = installer.build_posix_cli_wrapper("/usr/bin/python3", "/home/a b/app/bin/interject.py")
        self.assertTrue(text.startswith("#!/bin/sh\nexec "))
        self.assertIn("'/usr/bin/python3' '/home/a b/app/bin/interject.py' \"$@\"", text)

    def test_backslashes_become_slashes(self):
        text = installer.build_posix_cli_wrapper(r"C:\Python312\python.exe", r"C:\x\interject.py")
        self.assertIn("'C:/Python312/python.exe'", text)
        self.assertIn("'C:/x/interject.py'", text)


class TestWidgetAvailability(unittest.TestCase):
    def test_windows_with_tk_python(self):
        self.assertTrue(installer.widget_available("win32", r"C:\Python312\python.exe"))

    def test_not_windows(self):
        self.assertFalse(installer.widget_available("linux", "/usr/bin/python3"))
        self.assertFalse(installer.widget_available("darwin", "/usr/bin/python3"))

    def test_no_tk_python(self):
        self.assertFalse(installer.widget_available("win32", None))
        self.assertFalse(installer.widget_available("win32", ""))


class TestShortcutHotkey(unittest.TestCase):
    def test_default_spec_is_normalized(self):
        self.assertEqual(installer.build_shortcut_hotkey("ctrl+alt+i"), "CTRL+ALT+I")
        self.assertEqual(installer.build_shortcut_hotkey(" Ctrl + Alt + J "), "CTRL+ALT+J")
        self.assertEqual(installer.build_shortcut_hotkey("shift+ctrl+f5"), "CTRL+SHIFT+F5")

    def test_needs_ctrl_or_alt(self):
        with self.assertRaises(ValueError):
            installer.build_shortcut_hotkey("shift+i")

    def test_rejects_unsupported_parts(self):
        for bad in ("", "ctrl+alt", "ctrl+alt+space", "ctrl+alt+f13", "win+i"):
            with self.assertRaises(ValueError, msg=bad):
                installer.build_shortcut_hotkey(bad)

    def test_shortcut_path_is_only_for_legacy_removal(self):
        self.assertEqual(installer.shortcut_path().name, "Interject 插话.lnk")
        self.assertEqual(installer.shortcut_path().parent.name, "Programs")
        self.assertFalse(hasattr(installer, "install_shortcut"))

    def test_build_session_start_command(self):
        cmd = installer.build_session_start_command(
            r"C:\Program Files\Python312\python.exe",
            r"C:\Users\A B\.workbuddy\interrupt\app\bin\start_hotkey_daemon.py")
        self.assertIn("P='C:/Program Files/Python312/python.exe'", cmd)
        self.assertIn("'C:/Users/A B/.workbuddy/interrupt/app/bin/start_hotkey_daemon.py'", cmd)
        self.assertTrue(cmd.endswith("exit 0"))
        self.assertIn('[ -x "$P" ] || P=python', cmd)

    def test_is_our_hook_recognizes_daemon_launcher(self):
        self.assertTrue(installer.is_our_hook({"command": installer.build_session_start_command(
            "/usr/bin/python3", "/opt/bin/start_hotkey_daemon.py")}))
        self.assertFalse(installer.is_our_hook({"command": "echo other"}))


class TestParseHotkey(unittest.TestCase):
    def test_default_and_custom(self):
        self.assertEqual(core.parse_hotkey("ctrl+alt+i"), (core.MOD_CONTROL | core.MOD_ALT, ord("I")))
        self.assertEqual(core.parse_hotkey("ctrl+shift+f5"), (core.MOD_CONTROL | core.MOD_SHIFT, 0x74))

    def test_rejects_invalid(self):
        for bad in ("", "shift+i", "ctrl+alt+space", "win+i"):
            with self.assertRaises(ValueError, msg=bad):
                core.parse_hotkey(bad)


class TestHotkeyResolution(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="interject-hotkey-"))
        self.old = os.environ.get("INTERJECT_HOME")
        os.environ["INTERJECT_HOME"] = str(self.home)

    def tearDown(self):
        if self.old is None:
            os.environ.pop("INTERJECT_HOME", None)
        else:
            os.environ["INTERJECT_HOME"] = self.old
        shutil.rmtree(self.home, ignore_errors=True)

    def test_arg_wins_and_config_is_used_otherwise(self):
        self.assertEqual(installer.resolve_hotkey("ctrl+alt+j"), "CTRL+ALT+J")
        (self.home / "config.json").write_text('{"hotkey": "ctrl+shift+k"}', encoding="utf-8")
        self.assertEqual(installer.resolve_hotkey(None), "CTRL+SHIFT+K")

    def test_unusable_config_falls_back_to_default(self):
        (self.home / "config.json").write_text('{"hotkey": "shift+k"}', encoding="utf-8")
        self.assertEqual(installer.resolve_hotkey(None), "CTRL+ALT+I")

    def test_save_hotkey_keeps_other_keys(self):
        (self.home / "config.json").write_text('{"hotkey": "ctrl+alt+i", "main_agent_types": ["cli"]}', encoding="utf-8")
        installer.save_hotkey("ctrl+alt+j")
        cfg = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["hotkey"], "ctrl+alt+j")
        self.assertEqual(cfg["main_agent_types"], ["cli"])


class TestPathResolution(unittest.TestCase):
    def test_interject_home_shared_by_core_and_install(self):
        home = Path(tempfile.mkdtemp(prefix="interject-path-"))
        old = os.environ.get("INTERJECT_HOME")
        os.environ["INTERJECT_HOME"] = str(home)
        try:
            self.assertEqual(core.data_dir(), home)
            self.assertEqual(installer.data_root(), home)
            self.assertEqual(installer.app_dir(), home / "app")
        finally:
            if old is None:
                os.environ.pop("INTERJECT_HOME", None)
            else:
                os.environ["INTERJECT_HOME"] = old
            shutil.rmtree(home, ignore_errors=True)

    def test_skill_source_points_into_repo(self):
        src = installer.skill_source()
        self.assertEqual(src.name, "SKILL.md")
        self.assertEqual(src.parent.name, "breakin")
        self.assertEqual(src.parent.parent.name, "skills")


@unittest.skipUnless(shutil.which("bash") or shutil.which("sh"), "needs a POSIX shell (Git Bash on Windows)")
class TestHookCommandRuns(unittest.TestCase):
    """Executes the generated command in a real POSIX shell, like WorkBuddy does."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="interject cmd test "))
        self.shell = shutil.which("bash") or shutil.which("sh")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def run_cmd(self, cmd: str, stdin: bytes = b"{}"):
        return subprocess.run([self.shell, "-c", cmd], input=stdin, capture_output=True, timeout=30)

    def test_command_with_spaces_in_paths_runs_hook(self):
        hook = self.dir / "interject_hook.py"
        hook.write_text('import sys; sys.stdin.read(); sys.stdout.write(\'{"echo": true}\')\n', encoding="utf-8")
        cmd = installer.build_hook_command(sys.executable, hook)
        r = self.run_cmd(cmd)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(b'{"echo": true}', r.stdout)

    def test_broken_script_never_blocks(self):
        cmd = installer.build_hook_command(sys.executable, self.dir / "does_not_exist" / "interject_hook.py")
        r = self.run_cmd(cmd)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), b"")

    def test_missing_interpreter_falls_back_without_blocking(self):
        cmd = installer.build_hook_command(self.dir / "no_such_python", self.dir / "interject_hook.py")
        r = self.run_cmd(cmd)
        self.assertEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
