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


if __name__ == "__main__":
    unittest.main(verbosity=2)
