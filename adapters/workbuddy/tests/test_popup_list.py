"""Popup list: status classification, recent truncation, idempotent voiding and Tk rendering.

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
WB = HERE.parent
sys.path.insert(0, str(WB))

import core  # noqa: E402
import install as installer  # noqa: E402

POPUP = WB / "widget" / "hotkey_popup.pyw"
IS_WIN = sys.platform.startswith("win")


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod


popup = _load("interject_popup_list_under_test", POPUP)


def _tk_ok(exe: str) -> bool:
    try:
        return subprocess.run([exe, "-c", "import tkinter"], capture_output=True, timeout=20).returncode == 0
    except Exception:
        return False


def _tk_python() -> str | None:
    env = os.environ.get("INTERJECT_TEST_TK_PYTHON", "").strip()
    if env and _tk_ok(env):
        return env
    for cand in (sys.executable, installer.find_python(need_tk=True)):
        if cand and _tk_ok(cand):
            return cand
    return None


TK_PY = _tk_python()


class TempHome(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="interject-list-"))
        self.env = dict(os.environ, INTERJECT_HOME=str(self.home), PYTHONIOENCODING="utf-8")
        self.env.pop("INTERJECT_POPUP_TEST_ENTER", None)
        self.env.pop("INTERJECT_POPUP_TEST_DELETE", None)
        self._old_home = os.environ.get("INTERJECT_HOME")
        os.environ["INTERJECT_HOME"] = str(self.home)

    def tearDown(self):
        core.stop_popup()
        if self._old_home is None:
            os.environ.pop("INTERJECT_HOME", None)
        else:
            os.environ["INTERJECT_HOME"] = self._old_home
        shutil.rmtree(self.home, ignore_errors=True)

    def seed(self, n: int = 9, consumed: list[str] | None = None, voided: list[str] | None = None) -> list[dict]:
        inbox = [{"id": f"id{i}", "ts": 1700000000.0 + i,
                  "text": f"插话内容 {i}", "source": "hotkey"} for i in range(n)]
        (self.home / core.INBOX).write_text(
            "\n".join(json.dumps(m, ensure_ascii=False) for m in inbox) + "\n", encoding="utf-8")
        st = core.default_state()
        st["voided"] = list(voided or [])
        st["sessions"] = {"sid-a": {"consumed": list(consumed or []), "updated": 1700000100.0}}
        core.save_state(st)
        return inbox

    def inbox(self) -> list[dict]:
        p = self.home / core.INBOX
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]

    def state(self) -> dict:
        return json.loads((self.home / core.STATE).read_text(encoding="utf-8"))

    def widget_log(self) -> list[dict]:
        p = self.home / "widget.log"
        if not p.exists():
            return []
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


class TestClassification(TempHome):
    def test_consumed_voided_pending_map_to_strike_and_labels(self):
        inbox = self.seed(3, consumed=["id0"], voided=["id1"])
        rows = popup.build_list_rows(inbox, core.load_state(), "sid-a")
        self.assertEqual([r["status"] for r in rows], ["consumed", "voided", "pending"])
        self.assertEqual([r["label"] for r in rows], ["已消费", "已作废", "待消费"])
        self.assertEqual([r["struck"] for r in rows], [True, True, False])
        self.assertIn("overstrike", popup.row_font(True)[2])
        self.assertNotIn("overstrike", " ".join(str(x) for x in popup.row_font(False)))
        self.assertEqual(rows[0]["display"], "[hotkey|已消费] " + rows[0]["time"] + " 插话内容 0")
        self.assertIn("[hotkey|待消费]", rows[2]["display"])

    def test_void_beats_consumed(self):
        inbox = self.seed(1, consumed=["id0"], voided=["id0"])
        rows = popup.build_list_rows(inbox, core.load_state(), "sid-a")
        self.assertEqual(rows[0]["status"], "voided")
        self.assertTrue(rows[0]["struck"])

    def test_recent_limit_and_chronological_order(self):
        inbox = self.seed(12)
        inbox_shuffled = list(reversed(inbox))
        rows = popup.recent_views(inbox_shuffled, core.load_state(), "sid-a", limit=7)
        self.assertEqual(len(rows), 7)
        self.assertEqual([r["id"] for r in rows], [f"id{i}" for i in range(5, 12)])
        self.assertEqual([r["ts"] for r in rows], sorted(r["ts"] for r in rows))

    def test_snippet_is_single_line_and_truncated(self):
        s = popup.snippet("第一行\n第二行 " + "长" * 60, limit=20)
        self.assertEqual(s, "第一行 第二行 " + "长" * 12 + "…")

    def test_current_session_uses_events_then_cursor_fallback(self):
        rows = self.seed(1)
        ev = [{"session_id": "unknown"}, {"session_id": "sid-events"}, {"session_id": "unknown"}]
        self.assertEqual(popup.current_session(events=ev), "sid-events")
        st = core.default_state()
        st["sessions"] = {"old": {"updated": 10.0}, "new": {"updated": 20.0}}
        self.assertEqual(popup.current_session(events=[], st=st), "new")
        self.assertEqual(popup.current_session(events=[], st=core.default_state()), "")


class TestDelete(TempHome):
    def test_delete_writes_voided_and_preserves_sessions_and_inbox(self):
        inbox = self.seed(3, consumed=["id0", "id1"], voided=["id-kept"])
        st_before = self.state()
        self.assertTrue(popup.delete_entry("id2"))
        st = self.state()
        self.assertEqual(st["voided"], ["id-kept", "id2"])
        self.assertEqual(st["sessions"], st_before["sessions"])
        self.assertEqual([m["id"] for m in self.inbox()], [m["id"] for m in inbox])
        self.assertEqual([e["event"] for e in self.widget_log()], ["popup.delete"])
        self.assertEqual(self.widget_log()[0]["id"], "id2")
        rows = popup.build_list_rows(self.inbox(), st, "sid-a")
        self.assertEqual(rows[-1]["status"], "voided")
        self.assertTrue(rows[-1]["struck"])

    def test_delete_is_idempotent(self):
        self.seed(1)
        self.assertTrue(popup.delete_entry("id0"))
        self.assertFalse(popup.delete_entry("id0"))
        self.assertEqual(self.state()["voided"], ["id0"])
        self.assertEqual([e["event"] for e in self.widget_log()], ["popup.delete"])
        self.assertFalse(popup.delete_entry("  "))

    def test_missing_inbox_and_cursor_do_not_crash(self):
        self.assertEqual(popup.build_list_rows(), [])
        self.assertEqual(popup.pending_count(), 0)
        self.assertEqual(popup.current_session(), "")
        self.assertTrue(popup.delete_entry("id-x"))
        self.assertEqual(self.state()["voided"], ["id-x"])
        self.assertFalse((self.home / core.INBOX).exists())


@unittest.skipUnless(IS_WIN and TK_PY, "GUI test needs Windows + a python with tkinter")
class TestGuiRendering(TempHome):
    def test_tk_rows_show_overstrike_and_delete_button_refreshes_list(self):
        import tkinter as tk
        self.seed(3, consumed=["id0"], voided=["id1"])
        root = tk.Tk()
        root.withdraw()
        panel = None
        try:
            def on_delete(mid):
                popup.delete_entry(mid)
                panel.refresh()

            panel = popup.ListPanel(tk, root, on_delete)
            panel.refresh()
            root.update()
            self.assertEqual(len(panel.rows), 3)
            texts = [r["label"].cget("text") for r in panel.rows]
            fonts = [str(r["label"].cget("font")) for r in panel.rows]
            fgs = [r["label"].cget("fg") for r in panel.rows]
            self.assertIn("[hotkey|已消费]", texts[0])
            self.assertIn("[hotkey|已作废]", texts[1])
            self.assertIn("[hotkey|待消费]", texts[2])
            self.assertIn("overstrike", fonts[0])
            self.assertIn("overstrike", fonts[1])
            self.assertNotIn("overstrike", fonts[2])
            self.assertEqual(fgs[0], popup.MUTED)
            self.assertEqual(fgs[2], popup.FG)
            # click the `×` button of the pending row via Tk callback
            panel.rows[2]["delete"].invoke()
            root.update()
            self.assertEqual(self.state()["voided"], ["id1", "id2"])
            self.assertIn("popup.delete", [e["event"] for e in self.widget_log()])
            self.assertEqual(panel.rows[2]["view"]["status"], "voided")
            self.assertIn("overstrike", str(panel.rows[2]["label"].cget("font")))
            self.assertIn("[hotkey|已作废]", panel.rows[2]["label"].cget("text"))
        finally:
            root.destroy()

    def test_real_popup_process_renders_deletes_and_submits(self):
        inbox = self.seed(9, consumed=["id0", "id2", "id3", "id4", "id5", "id6", "id7", "id8"])
        env = dict(self.env, INTERJECT_POPUP_TEST_DELETE="id2", INTERJECT_POPUP_TEST_ENTER="新插话 GUI")
        p = subprocess.Popen([TK_PY, str(POPUP)], env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=0x08000000)
        try:
            rc = p.wait(timeout=40)
        finally:
            if p.poll() is None:
                p.kill()
        self.assertEqual(rc, 0)
        events = [e["event"] for e in self.widget_log()]
        self.assertIn("popup.start", events)
        self.assertIn("popup.list.init", events)
        self.assertIn("popup.list.render", events)
        self.assertIn("popup.delete", events)
        self.assertIn("popup.submit", events)
        self.assertEqual(events[-1], "popup.exit")
        self.assertEqual(self.widget_log()[-1]["reason"], "submitted")
        render = [e for e in self.widget_log() if e["event"] == "popup.list.render"][0]
        self.assertEqual(len(render["rows"]), 7)
        self.assertTrue(any(r["struck"] and "overstrike" in r["font"] for r in render["rows"]))
        self.assertEqual(self.state()["voided"], ["id2"])
        self.assertEqual(self.state()["sessions"]["sid-a"]["consumed"],
                         ["id0", "id2", "id3", "id4", "id5", "id6", "id7", "id8"])
        self.assertIn("popup.delete.click", events)
        self.assertEqual([e for e in self.widget_log() if e["event"] == "popup.delete.click"][0]["added"], True)
        rows = self.inbox()
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[-1]["text"], "新插话 GUI")
        self.assertEqual(rows[-1]["source"], "hotkey")
        self.assertEqual(core.read_pid(core.WIDGET_PID), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
