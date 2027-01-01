"""Interject popup (WorkBuddy adapter, Windows only). One-shot, no resident process.

Every trigger starts a fresh process: press the Start Menu shortcut hotkey
(default Ctrl+Alt+I, registered by Explorer through the shortcut's Hotkey
property), run `interject popup`, or run start_widget.vbs. The process:

  1. takes the single-instance mutex (second launch just logs and exits),
  2. shows a small always-on-top panel: a scrollable list of recent
     interjections on top, the original input box below,
  3. each row shows `[source|status] time summary`; consumed and voided rows
     are struck through and greyed out; `×` voids one row (cursor.json only,
     inbox.jsonl history is kept) and refreshes the list without closing,
  4. Enter  -> append the text to inbox.jsonl (source="hotkey") and exit at once,
     Esc    -> exit without writing.

Nothing stays in the background after that. No RegisterHotKey, no polling loop,
no third-party dependencies (tkinter + ctypes only).

Needs Windows and a Python with tkinter (pythonw.exe for no console). On any
other platform main() returns non-zero with a hint; use `interject add "..."`
instead.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]  # .../interrupt/app
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import core  # noqa: E402

IS_WINDOWS = sys.platform.startswith("win")
LOG_NAME = "widget.log"

if IS_WINDOWS:
    import ctypes
    import ctypes.wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
else:  # keep the module importable for tests on other platforms
    ctypes = None
    wt = None
    user32 = None
    kernel32 = None

# window theme
BG, FG, MUTED, OK, BAD, ACCENT = "#111827", "#f9fafb", "#9ca3af", "#34d399", "#f87171", "#fbbf24"
FONT = "Microsoft YaHei UI"
WINDOW_W, WINDOW_H = 660, 272
INPUT_H = 72
LIST_H = WINDOW_H - INPUT_H
LIST_LIMIT = 7
SUMMARY_CHARS = 30
STATUS_LABEL = {"pending": "待消费", "consumed": "已消费", "voided": "已作废"}


def widget_log(rec: dict) -> None:
    rec = dict(rec)
    rec.setdefault("ts", core.now_iso())
    try:
        path = core.data_dir() / LOG_NAME
        if path.exists() and path.stat().st_size > 256 * 1024:
            try:
                os.replace(path, path.with_suffix(".log.1"))
            except OSError:
                pass
        core._append_line(path, json.dumps(rec, ensure_ascii=False))
    except Exception:
        pass


def pending_count() -> int:
    """Entries still waiting to be delivered to some session (best effort, 0 on errors)."""
    try:
        st = core.load_state()
        inbox = core.load_inbox()
        voided = set(st.get("voided", []))
        consumed_any: set[str] = set()
        for rec in st.get("sessions", {}).values():
            consumed_any.update(rec.get("consumed", []))
        return sum(1 for m in inbox if m["id"] not in voided and m["id"] not in consumed_any)
    except Exception:
        return 0


# ----------------------------------------------------------------- pure list logic

def snippet(text: str, limit: int = SUMMARY_CHARS) -> str:
    """Single-line summary of an interjection, at most `limit` characters plus ellipsis."""
    t = " ".join(str(text).split())
    if len(t) <= limit:
        return t
    return t[:limit] + "…"


def row_time(ts: float) -> str:
    try:
        ts = float(ts or 0.0)
    except (TypeError, ValueError):
        ts = 0.0
    return time.strftime("%H:%M", time.localtime(ts)) if ts > 0 else "--:--"


def row_font(struck: bool) -> tuple:
    """Tk font for a row; struck rows use the overstrike style."""
    return (FONT, 10, "overstrike") if struck else (FONT, 10)


def current_session(events: list[dict] | None = None, st: dict | None = None) -> str:
    """Most recently active session_id from events.log, falling back to cursor.json."""
    events = core.read_events(200) if events is None else events
    for ev in reversed(events):
        sid = ev.get("session_id")
        if isinstance(sid, str) and sid.strip() and sid.strip() != "unknown":
            return sid.strip()
    st = core.load_state() if st is None else st
    sessions = st.get("sessions", {})
    if isinstance(sessions, dict) and sessions:
        return max(sessions, key=lambda k: float(sessions[k].get("updated", 0.0) or 0.0))
    return ""


def build_views(inbox: list[dict], st: dict, sid: str) -> list[dict]:
    """Pure: classify every inbox entry for one session into an EntryView row.

    EntryView = {"id","ts","source","status","struck","label","summary","time","display"}.
    status is "voided" > "consumed" > "pending"; struck is True unless pending.
    """
    voided = set(st.get("voided", []))
    consumed = core.consumed_set(st, sid) if sid else set()
    views: list[dict] = []
    for m in sorted(inbox, key=lambda x: (x["ts"], x["id"])):
        mid = m["id"]
        if mid in voided:
            status = "voided"
        elif mid in consumed:
            status = "consumed"
        else:
            status = "pending"
        label = STATUS_LABEL[status]
        summary = snippet(m["text"])
        when = row_time(m["ts"])
        views.append({
            "id": mid,
            "ts": m["ts"],
            "source": m["source"],
            "status": status,
            "struck": status != "pending",
            "label": label,
            "summary": summary,
            "time": when,
            "display": f"[{m['source']}|{label}] {when} {summary}",
        })
    return views


def recent_views(inbox: list[dict], st: dict, sid: str, limit: int = LIST_LIMIT) -> list[dict]:
    """Latest `limit` EntryView rows in chronological order."""
    return build_views(inbox, st, sid)[-max(0, limit):]


def build_list_rows(inbox: list[dict] | None = None, st: dict | None = None,
                    sid: str | None = None, limit: int = LIST_LIMIT) -> list[dict]:
    """Load inbox / cursor / session and return the latest EntryView rows."""
    try:
        inbox = core.load_inbox() if inbox is None else inbox
        st = core.load_state() if st is None else st
        if sid is None:
            sid = current_session(st=st)
        return recent_views(inbox, st, sid, limit)
    except Exception as e:  # noqa: BLE001
        widget_log({"event": "popup.list.error", "error": repr(e)})
        return []


def submit(text: str) -> dict | None:
    """Enter handler: one interjection into the inbox. Blank text writes nothing."""
    text = (text or "").strip()
    if not text:
        return None
    entry = core.add_interjection(text, source="hotkey")
    widget_log({"event": "popup.submit", "id": entry["id"], "chars": len(text)})
    return entry


def delete_entry(mid: str) -> bool:
    """Void one id in cursor.json (atomic write). Idempotent; inbox history is untouched."""
    mid = str(mid or "").strip()
    if not mid:
        return False
    with core.FileLock(core.lock_path(), timeout=0.6):
        st = core.load_state()
        voided = list(st.get("voided", []))
        if mid in voided:
            return False
        voided.append(mid)
        st["voided"] = voided
        core.save_state(st)
    widget_log({"event": "popup.delete", "id": mid})
    return True


def supported_platform(platform_name: str | None = None) -> bool:
    return (platform_name or sys.platform).startswith("win")


def focus_pid(pid: int) -> bool:
    """Best effort: bring an already-open popup window to the foreground."""
    if not IS_WINDOWS or pid <= 0:
        return False
    found: list[int] = []

    def _cb(hwnd, _lparam):
        try:
            wpid = wt.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if wpid.value == pid and user32.IsWindowVisible(hwnd):
                found.append(hwnd)
                return False
        except Exception:
            pass
        return True

    try:
        proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)(_cb)
        user32.EnumWindows(proc, 0)
        if not found:
            return False
        user32.ShowWindow(found[0], 9)  # SW_RESTORE
        user32.SetForegroundWindow(found[0])
        return True
    except Exception:
        return False


class ListPanel:
    """Scrollable top area of the popup: one row per recent interjection plus `×`."""

    def __init__(self, tk, parent, on_delete):
        self.tk = tk
        self.on_delete = on_delete
        self.rows: list[dict] = []
        self.container = tk.Frame(parent, bg=BG, height=LIST_H)
        self.container.pack(fill="x", pady=(6, 2))
        self.container.pack_propagate(False)
        self.canvas = tk.Canvas(self.container, bg=BG, highlightthickness=0, bd=0)
        self.scroll = tk.Scrollbar(self.container, orient="vertical", command=self.canvas.yview, bg=BG)
        self.inner = tk.Frame(self.canvas, bg=BG)
        self.win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scroll.pack(side="right", fill="y")
        self.inner.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.win, width=e.width))
        self.canvas.bind("<MouseWheel>", self._wheel)

    def _wheel(self, event):
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def refresh(self) -> list[dict]:
        for w in self.inner.winfo_children():
            w.destroy()
        self.rows = []
        views = build_list_rows()
        for view in views:
            row = self.tk.Frame(self.inner, bg=BG, height=26)
            row.pack(fill="x", padx=6, pady=1)
            row.pack_propagate(False)
            label = self.tk.Label(row, text=view["display"], bg=BG,
                                  fg=MUTED if view["struck"] else FG,
                                  font=row_font(view["struck"]), anchor="w")
            label.pack(side="left", fill="both", expand=True)
            btn = self.tk.Button(row, text="×", width=2, bg=BG,
                                 fg=MUTED if view["struck"] else ACCENT,
                                 relief="flat", bd=0, font=(FONT, 11),
                                 command=lambda mid=view["id"]: self.on_delete(mid))
            btn.pack(side="right", padx=(4, 2))
            self.rows.append({"view": view, "label": label, "delete": btn})
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self.canvas.yview_moveto(1.0)
        return views


def main(platform_name: str | None = None) -> int:
    if not supported_platform(platform_name):
        sys.stderr.write(
            "interject popup 仅支持 Windows；其他平台请用 CLI：interject add \"...\"\n"
        )
        return 3

    handle = core.acquire_popup_mutex()
    if handle is None:
        old = core.live_pid(core.WIDGET_PID)
        widget_log({"event": "popup.already_running", "pid": old, "focused": focus_pid(old)})
        return 0

    code = 0
    state: dict = {"reason": "error", "id": None}
    try:
        try:
            core.write_pid(core.WIDGET_PID)
        except OSError:
            pass
        try:
            import tkinter as tk
        except Exception as e:  # noqa: BLE001
            widget_log({"event": "popup.tk.missing", "error": repr(e),
                        "fallback": "当前 python 没有 tkinter；请用带 tkinter 的 pythonw 运行，CLI 仍可用"})
            return 4
        try:
            root = tk.Tk()
        except Exception as e:  # noqa: BLE001
            widget_log({"event": "popup.tk.init_failed", "error": repr(e)})
            return 4

        root.withdraw()
        root.overrideredirect(True)
        root.configure(bg=BG)
        try:
            root.attributes("-topmost", True)
            root.attributes("-alpha", 0.97)
        except Exception:
            pass

        frame = tk.Frame(root, bg=BG, highlightthickness=2, highlightbackground=ACCENT, highlightcolor=ACCENT)
        frame.pack(fill="both", expand=True)
        panel: ListPanel | None = None
        refresh_list = None

        def on_delete(mid: str):
            try:
                deleted = delete_entry(mid)
                widget_log({"event": "popup.delete.click", "id": mid, "added": deleted})
            except Exception as e:  # noqa: BLE001
                widget_log({"event": "popup.delete.failed", "id": mid, "error": repr(e)})
            if refresh_list is not None:
                refresh_list()

        try:
            panel = ListPanel(tk, frame, on_delete)
            widget_log({"event": "popup.list.init", "limit": LIST_LIMIT})
        except Exception as e:  # noqa: BLE001
            panel = None
            widget_log({"event": "popup.list.init_failed", "error": repr(e), "fallback": "input_only"})

        input_row = tk.Frame(frame, bg=BG)
        input_row.pack(fill="x", pady=(2, 0))
        tk.Label(input_row, text=" 插话 ", bg=ACCENT, fg="#111827",
                 font=(FONT, 10, "bold")).pack(side="left", padx=(12, 8), pady=14)
        entry = tk.Entry(input_row, bg=BG, fg=FG, insertbackground=FG, relief="flat", bd=0,
                         highlightthickness=0, font=(FONT, 14))
        entry.pack(side="left", fill="both", expand=True, pady=12)
        pending = pending_count()
        hint = tk.Label(input_row, text=f"待消费 {pending} 条 · Enter 发送 · Esc 取消", bg=BG, fg=MUTED,
                        font=(FONT, 9), justify="right")
        hint.pack(side="right", padx=(6, 12))

        def _refresh_list():
            if panel is None:
                return
            try:
                panel.refresh()
                hint.config(text=f"待消费 {pending_count()} 条 · Enter 发送 · Esc 取消")
            except Exception as e:  # noqa: BLE001
                widget_log({"event": "popup.list.refresh_failed", "error": repr(e)})

        refresh_list = _refresh_list

        def place():
            root.update_idletasks()
            sw = root.winfo_screenwidth()
            sh = root.winfo_screenheight()
            h = WINDOW_H if panel is not None else INPUT_H
            x = max(0, (sw - WINDOW_W) // 2)
            y = max(0, int(sh * 0.64) - (h - INPUT_H))
            root.geometry(f"{WINDOW_W}x{h}+{x}+{y}")

        def force_focus():
            try:
                root.lift()
                root.attributes("-topmost", True)
                root.focus_force()
                entry.focus_set()
                hwnd_top = user32.GetParent(root.winfo_id()) or root.winfo_id()
                user32.SetForegroundWindow(hwnd_top)
                user32.SetFocus(entry.winfo_id())
            except Exception:
                pass

        def close(reason: str, entry_id: str | None = None, rc: int = 0):
            nonlocal code
            code = rc
            state["reason"] = reason
            state["id"] = entry_id
            try:
                root.destroy()
            except Exception:
                pass

        def on_return(_evt=None):
            text = entry.get()
            try:
                wrote = submit(text)
            except Exception as ex:  # noqa: BLE001
                hint.config(text=f"写入失败: {type(ex).__name__}", fg=BAD)
                widget_log({"event": "popup.add_failed", "error": repr(ex)})
                return "break"
            if wrote is None:  # blank input: stay open, write nothing
                return "break"
            close("submitted", wrote["id"])
            return "break"

        def on_escape(_evt=None):
            widget_log({"event": "popup.cancel", "pid": os.getpid()})
            close("cancelled")
            return "break"

        entry.bind("<Return>", on_return)
        entry.bind("<KP_Enter>", on_return)
        root.bind("<Escape>", on_escape)
        root.protocol("WM_DELETE_WINDOW", on_escape)

        refresh_list()
        place()
        widget_log({"event": "popup.start", "pid": os.getpid(), "pending": pending,
                    "rows": len(panel.rows) if panel is not None else 0})
        root.deiconify()
        root.lift()
        root.after(20, force_focus)
        root.after(120, force_focus)
        probe = os.environ.get("INTERJECT_POPUP_TEST_ENTER")  # test seam: simulate typing + Enter
        del_probe = os.environ.get("INTERJECT_POPUP_TEST_DELETE")  # test seam: click `×` on one id
        if probe or del_probe:
            def _probe():
                if panel is not None:
                    widget_log({"event": "popup.list.render", "rows": [
                        {"id": r["view"]["id"], "display": r["label"].cget("text"),
                         "font": str(r["label"].cget("font")), "fg": r["label"].cget("fg"),
                         "status": r["view"]["status"], "struck": r["view"]["struck"]}
                        for r in panel.rows
                    ]})
                if del_probe and panel is not None:
                    for r in panel.rows:
                        if r["view"]["id"] == del_probe:
                            r["delete"].invoke()
                            widget_log({"event": "popup.list.render", "rows": [
                                {"id": r2["view"]["id"], "display": r2["label"].cget("text"),
                                 "font": str(r2["label"].cget("font")), "fg": r2["label"].cget("fg"),
                                 "status": r2["view"]["status"], "struck": r2["view"]["struck"]}
                                for r2 in panel.rows
                            ]})
                            break
                if probe:
                    entry.insert(0, probe)
                    entry.event_generate("<Return>")
                else:
                    root.after(100, lambda: close("cancelled"))
            root.after(250, _probe)
        root.mainloop()
        return code
    finally:
        core.clear_pid(core.WIDGET_PID, os.getpid())
        core.release_popup_mutex(handle)
        rec = {"event": "popup.exit", "reason": state["reason"], "pid": os.getpid(), "code": code}
        if state["id"]:
            rec["id"] = state["id"]
        widget_log(rec)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as _e:  # noqa: BLE001
        widget_log({"event": "popup.fatal", "error": repr(_e)})
        sys.exit(1)
