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
REPO = HERE.parents[2]  # repo root

from adapters.workbuddy import core  # noqa: E402
from adapters.workbuddy import install as installer  # noqa: E402

POPUP = REPO / "widget" / "hotkey_popup.pyw"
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
        self.env.pop("INTERJECT_POPUP_TEST_RECYCLE", None)
        self._old_home = os.environ.get("INTERJECT_HOME")
        os.environ["INTERJECT_HOME"] = str(self.home)

    def tearDown(self):
        core.stop_popup()
        if self._old_home is None:
            os.environ.pop("INTERJECT_HOME", None)
        else:
            os.environ["INTERJECT_HOME"] = self._old_home
        shutil.rmtree(self.home, ignore_errors=True)

    def seed(self, n: int = 9, consumed: list[str] | None = None, voided: list[str] | None = None,
             deleted: list[str] | None = None, sid: str | None = None,
             active_session: str | None = "sid-a", texts: list[str] | None = None) -> list[dict]:
        inbox = []
        for i in range(n):
            rec = {"id": f"id{i}", "ts": 1700000000.0 + i,
                   "text": (texts or [f"插话内容 {i}" for _ in range(n)])[i],
                   "source": "hotkey"}
            if sid is not None:
                rec["sid"] = sid
            inbox.append(rec)
        (self.home / core.INBOX).write_text(
            "\n".join(json.dumps(m, ensure_ascii=False) for m in inbox) + "\n", encoding="utf-8")
        st = core.default_state()
        st["voided"] = list(voided or [])
        st["deleted"] = list(deleted or [])
        st["sessions"] = {"sid-a": {"consumed": list(consumed or []), "updated": 1700000100.0}}
        core.save_state(st)
        if active_session is None:
            (self.home / core.EVENTS).write_text("", encoding="utf-8")
        else:
            ev = {"ts": core.now_iso(), "ts_epoch": time.time(),
                  "event": "hook.fired", "session_id": active_session}
            (self.home / core.EVENTS).write_text(json.dumps(ev, ensure_ascii=False) + "\n", encoding="utf-8")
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

    def test_views_keep_full_text_for_recycle(self):
        long_text = "请只改 " + "核心模块 " * 20 + "，不要动测试文件"
        inbox = self.seed(2, consumed=["id0"], voided=["id1"], texts=[long_text, "第二条"])
        rows = popup.build_views(inbox, core.load_state(), "sid-a")
        self.assertEqual(len(rows[0]["summary"]), popup.SUMMARY_CHARS + 1)
        self.assertEqual(rows[0]["text"], long_text)
        self.assertEqual(rows[1]["text"], "第二条")

    def test_current_session_requires_fresh_event_and_no_cursor_fallback(self):
        self.seed(1)
        now = time.time()
        ev = [{"ts_epoch": now, "session_id": "unknown"},
              {"ts_epoch": now, "session_id": "sid-events"},
              {"ts_epoch": now, "session_id": "unknown"}]
        self.assertEqual(popup.current_session(events=ev), "sid-events")
        stale = [{"ts_epoch": now - 300, "session_id": "sid-events"}]
        self.assertEqual(popup.current_session(events=stale), "")
        st = core.default_state()
        st["sessions"] = {"old": {"updated": 10.0}, "new": {"updated": 20.0}}
        self.assertEqual(popup.current_session(events=[], st=st), "")


class TestDelete(TempHome):
    def test_delete_removes_row_and_writes_deleted_and_voided(self):
        inbox = self.seed(3, consumed=["id0", "id1"], voided=["id-kept"])
        st_before = self.state()
        rows_before = popup.build_list_rows(inbox, st_before, "sid-a")
        self.assertEqual([r["id"] for r in rows_before], ["id0", "id1", "id2"])
        self.assertTrue(popup.delete_entry("id2"))
        st = self.state()
        self.assertEqual(st["voided"], ["id-kept", "id2"])
        self.assertEqual(st["deleted"], ["id2"])
        self.assertEqual(st["sessions"], st_before["sessions"])
        self.assertEqual([m["id"] for m in self.inbox()], [m["id"] for m in inbox])
        self.assertEqual([e["event"] for e in self.widget_log()], ["popup.delete"])
        self.assertEqual(self.widget_log()[0]["id"], "id2")
        self.assertTrue(self.widget_log()[0]["added"])
        rows_after = popup.build_list_rows(self.inbox(), st, "sid-a")
        self.assertEqual([r["id"] for r in rows_after], ["id0", "id1"])
        self.assertNotIn("id2", [r["id"] for r in rows_after])

    def test_auto_void_stays_struck_until_manual_delete(self):
        self.seed(2, voided=["id0"])
        st = self.state()
        self.assertEqual(st["deleted"], [])
        rows = popup.build_list_rows(self.inbox(), st, "sid-a")
        self.assertEqual([r["id"] for r in rows], ["id0", "id1"])
        self.assertEqual(rows[0]["status"], "voided")
        self.assertTrue(rows[0]["struck"])
        self.assertTrue(popup.delete_entry("id0"))
        self.assertEqual([r["id"] for r in popup.build_list_rows(self.inbox(), self.state(), "sid-a")], ["id1"])

    def test_delete_is_idempotent(self):
        self.seed(1)
        self.assertTrue(popup.delete_entry("id0"))
        self.assertFalse(popup.delete_entry("id0"))
        self.assertEqual(self.state()["voided"], ["id0"])
        self.assertEqual(self.state()["deleted"], ["id0"])
        self.assertEqual([e["event"] for e in self.widget_log()], ["popup.delete"])
        self.assertFalse(popup.delete_entry("  "))

    def test_legacy_cursor_without_deleted_key(self):
        self.seed(1)
        (self.home / core.STATE).write_text('{"version":1,"voided":[],"sessions":{}}', encoding="utf-8")
        self.assertEqual(core.load_state()["deleted"], [])
        self.assertTrue(popup.delete_entry("id0"))
        self.assertEqual(self.state()["deleted"], ["id0"])
        self.assertEqual(popup.build_list_rows(), [])

    def test_missing_inbox_and_cursor_do_not_crash(self):
        self.assertEqual(popup.build_list_rows(), [])
        self.assertEqual(popup.pending_count(), 0)
        self.assertEqual(popup.current_session(), "")
        self.assertTrue(popup.delete_entry("id-x"))
        self.assertEqual(self.state()["voided"], ["id-x"])
        self.assertEqual(self.state()["deleted"], ["id-x"])
        self.assertFalse((self.home / core.INBOX).exists())


class TestSessionFilter(TempHome):
    def test_list_shows_only_own_and_unassigned_entries(self):
        inbox = [
            {"id": "a1", "ts": 1700000001.0, "text": "A 会话", "source": "hotkey", "sid": "sid-a"},
            {"id": "b1", "ts": 1700000002.0, "text": "B 会话", "source": "hotkey", "sid": "sid-b"},
            {"id": "u1", "ts": 1700000003.0, "text": "未归属", "source": "cli", "sid": ""},
            {"id": "del1", "ts": 1700000004.0, "text": "已删除", "source": "hotkey", "sid": "sid-a"},
        ]
        (self.home / core.INBOX).write_text(
            "\n".join(json.dumps(m, ensure_ascii=False) for m in inbox) + "\n", encoding="utf-8")
        st = core.default_state()
        st["voided"] = ["b1", "del1"]
        st["deleted"] = ["del1"]
        st["sessions"] = {"sid-a": {"consumed": ["a1"], "updated": 1700000100.0}}
        core.save_state(st)
        self.assertEqual([r["id"] for r in popup.build_views(inbox, st, "sid-a")], ["a1", "u1"])
        self.assertEqual([r["id"] for r in popup.build_views(inbox, st, "sid-b")], ["b1", "u1"])
        self.assertEqual([r["id"] for r in popup.build_views(inbox, st, "")], ["u1"])
        a_rows = popup.build_list_rows(inbox, st, "sid-a")
        self.assertEqual(a_rows[0]["status"], "consumed")
        self.assertTrue(a_rows[0]["struck"])

    def test_legacy_inbox_consumed_by_other_session_is_hidden(self):
        self.seed(3, consumed=["id0", "id1"], sid=None)
        st = self.state()
        self.assertEqual(core.owner_session(self.inbox()[0], st), "sid-a")
        rows = popup.build_views(self.inbox(), st, "sid-b")
        self.assertEqual([r["id"] for r in rows], ["id2"])
        self.assertEqual([r["id"] for r in popup.build_views(self.inbox(), st, "sid-a")],
                         ["id0", "id1", "id2"])

    def test_no_active_session_shows_only_unassigned_rows(self):
        self.seed(3, consumed=["id0"], sid="sid-a", active_session=None)
        self.assertEqual(popup.current_session(), "")
        self.assertEqual([r["id"] for r in popup.build_list_rows()], [])
        added = core.add_interjection("空闲插话", source="cli", sid="")
        self.assertEqual([r["id"] for r in popup.build_list_rows()], [added["id"]])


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
            # click the `×` button of the pending row via Tk callback: the row disappears
            panel.rows[2]["delete"].invoke()
            root.update()
            self.assertEqual(self.state()["voided"], ["id1", "id2"])
            self.assertEqual(self.state()["deleted"], ["id2"])
            self.assertIn("popup.delete", [e["event"] for e in self.widget_log()])
            self.assertEqual(len(panel.rows), 2)
            self.assertEqual([r["view"]["id"] for r in panel.rows], ["id0", "id1"])
        finally:
            root.destroy()

    def test_tk_click_row_recycles_by_status_and_enter_submits_new_id(self):
        import tkinter as tk
        long_text = "请只改 " + "核心模块 " * 20 + "，不要动测试文件"
        void_text = "已作废长文本 " + "乙" * 40
        self.seed(3, consumed=["id0"], voided=["id1"],
                  texts=[long_text, void_text, "待消费内容"])
        ui = popup.PopupUI(tk, resident=True)
        try:
            ui.root.deiconify()
            ui.root.update()
            self.assertEqual([r["view"]["status"] for r in ui.panel.rows],
                             ["consumed", "voided", "pending"])
            self.assertTrue(all(r["label"].cget("cursor") == "hand2" for r in ui.panel.rows))
            self.assertIn("overstrike", str(ui.panel.rows[0]["label"].cget("font")))
            self.assertEqual(ui.panel.rows[0]["label"].cget("fg"), popup.MUTED)

            cursor_before = self.state()
            # consumed and voided rows only refill: rows and cursor stay untouched
            for mid, expected, status in (("id0", long_text, "consumed"),
                                          ("id1", void_text, "voided")):
                for row in ui.panel.rows:
                    if row["view"]["id"] == mid:
                        row["label"].event_generate("<Button-1>", when="now")
                        break
                ui.root.update()
                self.assertEqual(ui.entry.get(), expected)
                self.assertTrue(ui.entry.selection_present())
                self.assertEqual(ui.entry.selection_get(), expected)
                self.assertEqual([r["view"]["id"] for r in ui.panel.rows], ["id0", "id1", "id2"])
                self.assertEqual(self.state(), cursor_before)
                rec = [e for e in self.widget_log() if e["event"] == "popup.recycle"][-1]
                self.assertEqual((rec["id"], rec["status"], rec["removed"], rec["chars"]),
                                 (mid, status, False, len(expected)))
            self.assertEqual([e for e in self.widget_log() if e["event"] == "popup.delete"], [])

            # pending row refills and removes the source entry
            ui.panel.rows[2]["label"].event_generate("<Button-1>", when="now")
            ui.root.update()
            self.assertEqual(ui.entry.get(), "待消费内容")
            self.assertEqual([r["view"]["id"] for r in ui.panel.rows], ["id0", "id1"])
            st = self.state()
            self.assertEqual(st["deleted"], ["id2"])
            self.assertEqual(st["voided"], ["id1", "id2"])
            self.assertEqual(st["sessions"], cursor_before["sessions"])
            rec = [e for e in self.widget_log() if e["event"] == "popup.recycle"][-1]
            self.assertEqual((rec["id"], rec["status"], rec["removed"], rec["chars"]),
                             ("id2", "pending", True, 5))
            self.assertEqual(len([e for e in self.widget_log() if e["event"] == "popup.delete"]), 1)

            ui.on_return()
            ui.root.update()
            rows = self.inbox()
            self.assertEqual(len(rows), 4)
            new = rows[-1]
            self.assertEqual(new["text"], "待消费内容")
            self.assertEqual(new["source"], "hotkey")
            self.assertEqual(new["sid"], "sid-a")
            self.assertNotIn(new["id"], ("id0", "id1", "id2"))
            # consumed and voided entries keep their status and struck rows
            self.assertEqual([r["view"]["id"] for r in ui.panel.rows], ["id0", "id1", new["id"]])
            self.assertEqual([r["view"]["status"] for r in ui.panel.rows],
                             ["consumed", "voided", "pending"])
            self.assertEqual(self.state()["deleted"], ["id2"])
            self.assertEqual(self.state()["voided"], ["id1", "id2"])
            self.assertEqual([m["id"] for m in core.pending_all()], [new["id"]])
            self.assertEqual(len([e for e in self.widget_log() if e["event"] == "popup.submit"]), 1)
        finally:
            ui.root.destroy()

    def test_tk_click_delete_button_always_removes_without_refill(self):
        import tkinter as tk
        self.seed(3, consumed=["id0"], voided=["id1"])
        ui = popup.PopupUI(tk, resident=True)
        try:
            ui.root.update()
            ui.entry.insert(0, "保留这段文字")
            for mid, expected_deleted, expected_voided, left in (
                    ("id0", ["id0"], ["id1", "id0"], ["id1", "id2"]),
                    ("id1", ["id0", "id1"], ["id1", "id0"], ["id2"]),
                    ("id2", ["id0", "id1", "id2"], ["id1", "id0", "id2"], [])):
                ui.panel.rows[0]["delete"].invoke()
                ui.root.update()
                self.assertEqual(ui.entry.get(), "保留这段文字")
                st = self.state()
                self.assertEqual(st["deleted"], expected_deleted)
                self.assertEqual(st["voided"], expected_voided)
                self.assertEqual([r["view"]["id"] for r in ui.panel.rows], left)
            logs = self.widget_log()
            self.assertEqual(len([e for e in logs if e["event"] == "popup.delete.click"]), 3)
            self.assertNotIn("popup.recycle", [e["event"] for e in logs])
        finally:
            ui.root.destroy()

    def test_real_popup_process_pending_recycle_removes_and_submits_new_entry(self):
        self.seed(3, consumed=["id0"], voided=["id1"],
                  texts=["作废正文", "已消费正文", "待消费正文"])
        env = dict(self.env, INTERJECT_POPUP_TEST_RECYCLE="id2",
                   INTERJECT_POPUP_TEST_ENTER="__recycled__")
        p = subprocess.Popen([TK_PY, str(POPUP)], env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=0x08000000)
        try:
            rc = p.wait(timeout=40)
        finally:
            if p.poll() is None:
                p.kill()
        self.assertEqual(rc, 0)
        logs = self.widget_log()
        probe = [e for e in logs if e["event"] == "popup.recycle.probe"][0]
        self.assertEqual(probe["entry"], "待消费正文")
        self.assertEqual(probe["rows"], 2)
        rec = [e for e in logs if e["event"] == "popup.recycle"][0]
        self.assertEqual((rec["id"], rec["status"], rec["removed"]), ("id2", "pending", True))
        self.assertIn("popup.delete", [e["event"] for e in logs])
        self.assertEqual(self.state()["deleted"], ["id2"])
        self.assertEqual(self.state()["voided"], ["id1", "id2"])
        rows = self.inbox()
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[-1]["text"], "待消费正文")
        self.assertNotEqual(rows[-1]["id"], "id2")
        self.assertEqual(rows[-1]["sid"], "sid-a")
        self.assertEqual(core.read_pid(core.WIDGET_PID), 0)

    def test_real_popup_process_consumed_recycle_only_refills(self):
        long_text = "请只改 " + "核心模块 " * 20 + "，不要动测试文件"
        self.seed(3, consumed=["id0"], voided=["id1"],
                  texts=[long_text, "作废正文", "待消费正文"])
        self.seed(3, consumed=["id0"], voided=["id1"],
                  texts=[long_text, "作废正文", "待消费正文"])
        cursor_before = self.state()
        env = dict(self.env, INTERJECT_POPUP_TEST_RECYCLE="id0",
                   INTERJECT_POPUP_TEST_ENTER="__recycled__")
        p = subprocess.Popen([TK_PY, str(POPUP)], env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=0x08000000)
        try:
            rc = p.wait(timeout=40)
        finally:
            if p.poll() is None:
                p.kill()
        self.assertEqual(rc, 0)
        logs = self.widget_log()
        probe = [e for e in logs if e["event"] == "popup.recycle.probe"][0]
        self.assertEqual(probe["entry"], long_text)
        self.assertEqual(probe["chars"], len(long_text))
        self.assertEqual(probe["rows"], 3)
        rec = [e for e in logs if e["event"] == "popup.recycle"][0]
        self.assertEqual((rec["id"], rec["status"], rec["removed"], rec["chars"]),
                         ("id0", "consumed", False, len(long_text)))
        self.assertNotIn("popup.delete", [e["event"] for e in logs])
        self.assertEqual(self.state(), cursor_before)
        rows = self.inbox()
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[-1]["text"], long_text)
        self.assertNotEqual(rows[-1]["id"], "id0")
        self.assertEqual(rows[-1]["sid"], "sid-a")
        self.assertEqual(core.read_pid(core.WIDGET_PID), 0)

    def test_real_popup_process_renders_deletes_and_submits(self):
        self.seed(7, consumed=["id0", "id2", "id3", "id4", "id5", "id6"])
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
        renders = [e for e in self.widget_log() if e["event"] == "popup.list.render"]
        self.assertEqual(len(renders), 2)
        self.assertEqual([r["count"] for r in renders], [7, 6])
        self.assertEqual(len(renders[0]["rows"]), 7)
        self.assertEqual(len(renders[1]["rows"]), 6)
        self.assertNotIn("id2", [r["id"] for r in renders[1]["rows"]])
        self.assertTrue(any(r["struck"] and "overstrike" in r["font"] for r in renders[0]["rows"]))
        self.assertEqual(self.state()["voided"], ["id2"])
        self.assertEqual(self.state()["deleted"], ["id2"])
        self.assertEqual(self.state()["sessions"]["sid-a"]["consumed"],
                         ["id0", "id2", "id3", "id4", "id5", "id6"])
        self.assertIn("popup.delete.click", events)
        self.assertEqual([e for e in self.widget_log() if e["event"] == "popup.delete.click"][0]["added"], True)
        self.assertTrue([e for e in self.widget_log() if e["event"] == "popup.delete"][0]["added"])
        rows = self.inbox()
        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[-1]["text"], "新插话 GUI")
        self.assertEqual(rows[-1]["source"], "hotkey")
        self.assertEqual(rows[-1]["sid"], "sid-a")
        self.assertEqual(core.read_pid(core.WIDGET_PID), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
