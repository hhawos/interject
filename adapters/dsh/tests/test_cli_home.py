"""Tests for the shared CLI's --home flag (used by the dsh adapter, whose
data dir has no host default: `interject --home ~/.dsh/interrupt add "..."`)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CLI = REPO / "bin" / "interject.py"


class TestCliHome(unittest.TestCase):
    def run_cli(self, args: list[str], env_extra: dict) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k != "INTERJECT_HOME"}
        env.update(env_extra)
        return subprocess.run(
            [sys.executable, "-S", str(CLI), *args],
            capture_output=True, timeout=30, env=env, text=True, errors="replace",
        )

    def test_home_flag_routes_add_to_given_dir(self):
        with tempfile.TemporaryDirectory(prefix="interject-dsh-cli-") as tmp:
            out = self.run_cli(["--home", tmp, "add", "别改测试文件"], {})
            self.assertEqual(out.returncode, 0, out.stderr)
            inbox = Path(tmp) / "inbox.jsonl"
            self.assertTrue(inbox.exists())
            rows = [json.loads(x) for x in inbox.read_text(encoding="utf-8").splitlines() if x.strip()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["text"], "别改测试文件")
            self.assertEqual(rows[0]["source"], "cli")

    def test_home_equals_form_and_list(self):
        with tempfile.TemporaryDirectory(prefix="interject-dsh-cli-") as tmp:
            self.run_cli([f"--home={tmp}", "add", "第二条"], {})
            out = self.run_cli([f"--home={tmp}", "list"], {})
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("第二条", out.stdout)
            self.assertIn("PENDING", out.stdout)

    def test_home_is_stripped_before_subcommand_only(self):
        # "--home" after the subcommand is treated as plain text (backward compat)
        with tempfile.TemporaryDirectory(prefix="interject-dsh-cli-") as tmp:
            out = self.run_cli(["add", "--home", tmp], {})
            self.assertEqual(out.returncode, 0, out.stderr)
            inbox = Path(tmp) / "inbox.jsonl"
            self.assertFalse(inbox.exists())  # nothing written to tmp
            rows = self.run_cli(["--home", tmp, "list"], {})
            self.assertIn("收件箱为空", rows.stdout)

    def test_home_without_value_errors(self):
        out = self.run_cli(["--home"], {})
        self.assertEqual(out.returncode, 2)

    def test_backward_compat_without_home(self):
        with tempfile.TemporaryDirectory(prefix="interject-dsh-cli-") as tmp:
            out = self.run_cli(["add", "无 --home 也照常"], {"INTERJECT_HOME": tmp})
            self.assertEqual(out.returncode, 0, out.stderr)
            rows = [json.loads(x) for x in (Path(tmp) / "inbox.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
            self.assertEqual(rows[0]["text"], "无 --home 也照常")


if __name__ == "__main__":
    unittest.main()
