"""Tests for the host-agnostic interject_core package.

Run from the repo root:
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from interject_core import core, hookconfig, hooklib, runtime  # noqa: E402


class TestDataDirResolution(unittest.TestCase):
    def test_env_var_wins_over_default(self):
        old = os.environ.get("INTERJECT_HOME")
        os.environ["INTERJECT_HOME"] = str(tempfile.gettempdir())
        try:
            self.assertEqual(core.data_dir(), Path(tempfile.gettempdir()))
        finally:
            if old is None:
                os.environ.pop("INTERJECT_HOME", None)
            else:
                os.environ["INTERJECT_HOME"] = old

    def test_default_follows_host_glue(self):
        # the WorkBuddy glue sets ~/.workbuddy/interrupt as its default
        old = os.environ.get("INTERJECT_HOME")
        os.environ.pop("INTERJECT_HOME", None)
        try:
            import importlib
            wb_glue = importlib.import_module("adapters.workbuddy.core")
            importlib.reload(wb_glue)
            self.assertEqual(wb_glue.data_dir(), Path.home() / ".workbuddy" / "interrupt")
        finally:
            if old is not None:
                os.environ["INTERJECT_HOME"] = old

    def test_fallback_without_any_host(self):
        old = os.environ.get("INTERJECT_HOME")
        os.environ.pop("INTERJECT_HOME", None)
        try:
            core.set_default_data_dir(None)  # type: ignore
            self.assertEqual(core.data_dir(), Path.home() / ".interject" / "interrupt")
        finally:
            core.set_default_data_dir(Path.home() / ".workbuddy" / "interrupt")
            if old is not None:
                os.environ["INTERJECT_HOME"] = old


class TestHookLibPure(unittest.TestCase):
    def test_parse_slash_command_shapes(self):
        self.assertEqual(hooklib.parse_slash_command("/breakin 内容"), ("内容", False, "raw"))
        self.assertEqual(hooklib.parse_slash_command('/breakin "带引号"'), ("带引号", True, "raw"))
        self.assertEqual(
            hooklib.parse_slash_command("正文 <command-name>/breakin</command-name> <command-args>甲</command-args>"),
            ("甲", False, "skill"))
        self.assertIsNone(hooklib.parse_slash_command("/breakinx 不是命令"))
        self.assertIsNone(hooklib.parse_slash_command("/interrupt 也放行"))
        self.assertIsNone(hooklib.parse_slash_command("普通消息 /breakin 在句中"))

    def test_unquote_args_keeps_inner_quotes(self):
        self.assertEqual(hooklib.unquote_args('"clear"'), ("clear", True))
        self.assertEqual(hooklib.unquote_args('"说"list"这个"'), ('"说"list"这个"', False))


class TestHookConfigShape(unittest.TestCase):
    def test_our_hooks_shape_and_strip(self):
        cmd = "x " + hookconfig.MARKER
        hooks = hookconfig.our_hooks(cmd)
        self.assertEqual(set(hooks), {"PreToolUse", "PostToolUse", "Stop", "UserPromptSubmit", "SessionStart"})
        self.assertEqual(hooks["PreToolUse"][0]["matcher"], "*")
        self.assertEqual(hooks["PreToolUse"][0]["hooks"][0]["timeout"], hookconfig.HOOK_TIMEOUT_S)
        clean, removed = hookconfig.strip_our_hooks(hooks)
        self.assertEqual((clean, removed), ({}, 5))

    def test_merged_hooks_rejects_non_list_group(self):
        with self.assertRaises(RuntimeError):
            hookconfig.merged_hooks({"Stop": "garbage"}, "cmd")

    def test_posix_wrapper(self):
        text = runtime.build_posix_cli_wrapper("/usr/bin/python3", "/home/a b/app/bin/interject.py")
        self.assertEqual(text, "#!/bin/sh\nexec '/usr/bin/python3' '/home/a b/app/bin/interject.py' \"$@\"\n")

    def test_sh_quote_escapes_apostrophe(self):
        self.assertEqual(runtime.sh_quote("/home/o'brien/py"), "'/home/o'\\''brien/py'")


class TestResolveScript(unittest.TestCase):
    """runtime.resolve_script + core-level widget script paths across layouts."""

    DAEMON = "hotkey_daemon.pyw"
    POPUP = "hotkey_popup.pyw"
    ENV_D = "INTERJECT_DAEMON_SCRIPT"
    ENV_P = "INTERJECT_POPUP_SCRIPT"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="interject_resolve_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for var in (self.ENV_D, self.ENV_P):
            self.addCleanup(os.environ.pop, var, None)
            os.environ.pop(var, None)

    def _pkg(self, root: Path) -> Path:
        pkg = root / "interject_core"
        pkg.mkdir(parents=True, exist_ok=True)
        return pkg

    def _launcher(self, root: Path) -> Path:
        d = root / "bin"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def test_env_override_wins(self):
        app = self.tmp / "app"
        (app / "widget").mkdir(parents=True)
        (app / "widget" / self.DAEMON).write_text("")
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        env_copy = elsewhere / self.DAEMON
        env_copy.write_text("")
        os.environ[self.ENV_D] = str(env_copy)
        got, probed = runtime.resolve_script(self.DAEMON, self._pkg(app), self._launcher(app), self.ENV_D)
        self.assertEqual(got, env_copy)
        self.assertIn(env_copy, probed)

    def test_launcher_sibling_widget(self):
        # installed app layout: app/bin + app/widget + app/interject_core as siblings
        app = self.tmp / "app"
        pkg = self._pkg(app)
        launcher = self._launcher(app)
        (app / "widget").mkdir(parents=True)
        target = app / "widget" / self.DAEMON
        target.write_text("")
        got, _ = runtime.resolve_script(self.DAEMON, pkg, launcher, self.ENV_D)
        self.assertEqual(got, target)

    def test_launcher_repo_top_level(self):
        # repo layout: repo/bin + repo/widget + repo/interject_core under one root
        root = self.tmp / "repo"
        pkg = self._pkg(root)
        launcher = self._launcher(root)
        (root / "widget").mkdir(parents=True)
        target = root / "widget" / self.DAEMON
        target.write_text("")
        got, _ = runtime.resolve_script(self.DAEMON, pkg, launcher, self.ENV_D)
        self.assertEqual(got, target)

    def test_widget_inside_package(self):
        pkg = self._pkg(self.tmp / "x")
        (pkg / "widget").mkdir(parents=True)
        target = pkg / "widget" / self.DAEMON
        target.write_text("")
        got, _ = runtime.resolve_script(self.DAEMON, pkg, None, self.ENV_D)
        self.assertEqual(got, target)

    def test_all_missing_lists_candidates_and_env(self):
        app = self.tmp / "app"
        pkg = self._pkg(app)
        launcher = self._launcher(app)
        os.environ[self.ENV_D] = str(self.tmp / "nope" / self.DAEMON)
        got, probed = runtime.resolve_script(self.DAEMON, pkg, launcher, self.ENV_D)
        self.assertIsNone(got)
        self.assertEqual(len(probed), 5)  # env + 4 base dirs
        self.assertIn(Path(os.environ[self.ENV_D]), probed)
        for p in probed:
            self.assertFalse(p.is_file())

    def test_glob_fallback_two_levels_deep(self):
        app = self.tmp / "app"
        pkg = self._pkg(app)
        target = app / "a" / "b" / "widget" / self.DAEMON
        target.parent.mkdir(parents=True)
        target.write_text("")
        got, probed = runtime.resolve_script(self.DAEMON, pkg, None, self.ENV_D)
        self.assertEqual(got, target)
        self.assertIn(target, probed)
        # three levels deep is out of glob scope
        deep = self.tmp / "deep" / "interject_core"
        deep.mkdir(parents=True)
        (deep.parent / "a" / "b" / "c" / "widget").mkdir(parents=True)
        (deep.parent / "a" / "b" / "c" / "widget" / self.DAEMON).write_text("")
        got2, _ = runtime.resolve_script(self.DAEMON, deep, None, self.ENV_D)
        self.assertIsNone(got2)

    def test_core_daemon_and_popup_paths_via_env(self):
        d = self.tmp / "d"
        p = self.tmp / "p"
        d.write_text("")
        p.write_text("")
        os.environ[self.ENV_D] = str(d)
        os.environ[self.ENV_P] = str(p)
        self.assertEqual(core.daemon_script_path(), d)
        self.assertEqual(core.popup_script_path(), p)

    def test_stop_daemon_marker_still_resolves(self):
        # stop_daemon matches running processes by script path; the robust
        # resolution must keep returning an existing path when one exists.
        app = self.tmp / "app"
        (app / "interject_core").mkdir(parents=True)
        (app / "widget").mkdir(parents=True)
        (app / "widget" / self.POPUP).write_text("")
        os.environ[self.ENV_P] = str(app / "widget" / self.POPUP)
        self.assertEqual(core.popup_script_path(), app / "widget" / self.POPUP)


if __name__ == "__main__":

    unittest.main(verbosity=2)
