"""Interject popup UI (WorkBuddy adapter, Windows only).

`PopupUI` builds the pre-warmed Tk panel once. The one-shot `main()` takes the
single-instance mutex, shows the panel, then exits on Enter/Esc; the resident
`hotkey_daemon.pyw` reuses the same PopupUI, hides it on Enter/Esc and keeps
waiting for the next hotkey.

Panel behavior:
  1. small always-on-top panel: scrollable list of recent interjections on top,
     input box below,
  2. each row shows `[source|status] time summary` for the current session;
     consumed and voided rows are struck through and greyed out; clicking the
     row text refills that entry's full original text into the input box and
     removes the entry only when status is pending (cursor.deleted + voided),
     while `×` removes the entry in every status without touching the input
     box; the list refreshes when a row is removed and the popup stays open,
  3. Enter -> append text to inbox.jsonl (source="hotkey"), Esc -> cancel.

No third-party dependencies (tkinter + ctypes only). Needs Windows and a Python
with tkinter (pythonw.exe for no console). On any other platform main() returns
non-zero with a hint; use `interject add "..."` instead.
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

try:
    import core  # noqa: E402  (installed app dir or adapter dir glue)
except ImportError:  # repo source layout: fall back to the shared core
    from interject_core import core  # type: ignore  # noqa: E402

IS_WINDOWS = sys.platform.startswith("win")
LOG_NAME = "widget.log"

if IS_WINDOWS:
    import ctypes
    import ctypes.wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetParent.argtypes = [wt.HWND]
    user32.GetParent.restype = wt.HWND
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.SetFocus.argtypes = [wt.HWND]
else:  # keep the module importable for tests on other platforms
    ctypes = None
    wt = None
    user32 = None
    kernel32 = None

# window theme
BG, FG, MUTED, OK, BAD, ACCENT, HOVER_BG = (
    "#111827", "#f9fafb", "#9ca3af", "#34d399", "#f87171", "#fbbf24", "#1f2937")
FONT = "Microsoft YaHei UI"
WINDOW_W, WINDOW_H = 660, 272
INPUT_H = 72
LIST_H = WINDOW_H - INPUT_H
LIST_LIMIT = 7
SUMMARY_CHARS = 30
STATUS_LABEL = {"pending": "待消费", "consumed": "已消费", "voided": "已作废"}
RECYCLE_TIP = "点击回填到输入框 · × 删除"


def widget_log(rec: dict) -> None:
    rec = dict(rec)
    rec.setdefault("ts", core.now_iso())
    rec.setdefault("ts_epoch", round(time.time(), 3))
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
    """Entries still waiting for the active session (best effort, 0 on errors)."""
    try:
        st = core.load_state()
        inbox = core.load_inbox()
        return len(core.pending_for(st, current_session(), inbox))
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
    """Active session_id from events.log, only when the agent was active recently."""
    return core.current_session_id(events=events)


def build_views(inbox: list[dict], st: dict, sid: str) -> list[dict]:
    """Classify entries owned by `sid` or unassigned into EntryView rows.

    Deleted entries and entries owned by another session are excluded.
    EntryView = {"id","ts","source","status","struck","label","summary","time","display","text"}.
    status is "voided" > "consumed" > "pending"; struck is True unless pending.
    `text` is the full original inbox text, kept separate from the truncated `summary`.
    """
    voided = core.voided_set(st)
    deleted = set(st.get("deleted", []))
    consumed = core.consumed_set(st, sid) if sid else set()
    views: list[dict] = []
    for m in sorted(inbox, key=lambda x: (x["ts"], x["id"])):
        mid = m["id"]
        if mid in deleted or core.owner_session(m, st) not in (None, sid):
            continue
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
            "text": m["text"],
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
    entry = core.add_interjection(text, source="hotkey", sid=current_session())
    widget_log({"event": "popup.submit", "id": entry["id"], "sid": entry["sid"], "chars": len(text)})
    return entry


def delete_entry(mid: str) -> bool:
    """Remove one id from the list and void it globally (atomic write). Idempotent."""
    mid = str(mid or "").strip()
    if not mid:
        return False
    with core.FileLock(core.lock_path(), timeout=0.6):
        st = core.load_state()
        deleted = list(st.get("deleted", []))
        if mid in deleted:
            return False
        voided = list(st.get("voided", []))
        if mid not in voided:
            voided.append(mid)
        deleted.append(mid)
        st["voided"] = voided
        st["deleted"] = deleted
        core.save_state(st)
    widget_log({"event": "popup.delete", "id": mid, "added": True})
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

    def __init__(self, tk, parent, on_delete, on_recycle=None):
        self.tk = tk
        self.on_delete = on_delete
        self.on_recycle = on_recycle
        self.rows: list[dict] = []
        self._tip = None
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

    def _tip_hide(self):
        if self._tip is not None:
            try:
                self._tip.destroy()
            except Exception:
                pass
            self._tip = None

    def _tip_show(self, event):
        if self.on_recycle is None or self._tip is not None:
            return
        try:
            tip = self.tk.Toplevel(self.container)
            tip.overrideredirect(True)
            tip.configure(bg=ACCENT)
            self.tk.Label(tip, text=RECYCLE_TIP, bg=ACCENT,
                          fg="#111827", font=(FONT, 9)).pack(padx=6, pady=2)
            tip.wm_geometry(f"+{event.x_root + 12}+{event.y_root + 18}")
            self._tip = tip
        except Exception:
            pass

    def _hover_in(self, widget, event):
        widget.configure(bg=HOVER_BG)
        self._tip_show(event)

    def _hover_out(self, widget):
        widget.configure(bg=BG)
        self._tip_hide()

    def refresh(self) -> list[dict]:
        self._tip_hide()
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
                                  font=row_font(view["struck"]), anchor="w",
                                  cursor="hand2" if self.on_recycle else "")
            label.pack(side="left", fill="both", expand=True)
            if self.on_recycle is not None:
                mid, text, status = view["id"], view["text"], view["status"]
                label.bind("<Button-1>", lambda _e, m=mid, t=text, s=status: self.on_recycle(m, t, s))
                label.bind("<Enter>", lambda e, w=label: self._hover_in(w, e))
                label.bind("<Leave>", lambda _e, w=label: self._hover_out(w))
            btn = self.tk.Button(row, text="×", width=2, bg=BG,
                                 fg=MUTED if view["struck"] else ACCENT,
                                 relief="flat", bd=0, font=(FONT, 11),
                                 command=lambda mid=view["id"]: self.on_delete(mid))
            btn.pack(side="right", padx=(4, 2))
            self.rows.append({"view": view, "label": label, "delete": btn})
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self.canvas.yview_moveto(1.0)
        return views


class PopupUI:
    """Pre-built Tk popup panel shared by the one-shot popup and the resident daemon.

    `resident=False`: close() destroys the root and ends mainloop (one-shot exit).
    `resident=True`: close() hides the window, refreshes the list and keeps the Tk
    mainloop alive so the next hotkey press shows the same pre-warmed panel.
    """

    def __init__(self, tk, resident: bool = False):
        self.tk = tk
        self.resident = resident
        self.code = 0
        self.state: dict = {"reason": "error", "id": None}
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.configure(bg=BG)
        try:
            self.root.attributes("-topmost", True)
            self.root.attributes("-alpha", 0.97)
        except Exception:
            pass
        if IS_WINDOWS:
            # Never steal foreground at daemon startup; show() activates explicitly.
            try:
                hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
                user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
                user32.GetWindowLongW.restype = ctypes.c_long
                user32.SetWindowLongW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_long]
                style = user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
                user32.SetWindowLongW(hwnd, -20, style | 0x08000000)  # WS_EX_NOACTIVATE
            except Exception:
                pass

        self.frame = tk.Frame(self.root, bg=BG, highlightthickness=2,
                              highlightbackground=ACCENT, highlightcolor=ACCENT)
        self.frame.pack(fill="both", expand=True)
        self.panel: ListPanel | None = None

        def on_delete(mid: str):
            try:
                deleted = delete_entry(mid)
                widget_log({"event": "popup.delete.click", "id": mid, "added": deleted})
            except Exception as e:  # noqa: BLE001
                widget_log({"event": "popup.delete.failed", "id": mid, "error": repr(e)})
            self.refresh_list()

        def on_recycle(mid: str, text: str, status: str):
            """Refill the full original text; remove only unconsumed (pending) entries."""
            removed = False
            if status == "pending":
                try:
                    removed = delete_entry(mid)
                except Exception as e:  # noqa: BLE001
                    widget_log({"event": "popup.recycle.failed", "id": mid, "error": repr(e)})
            try:
                self.entry.delete(0, "end")
                self.entry.insert(0, text)
                self.entry.focus_set()
                self.entry.selection_range(0, "end")
            except Exception as e:  # noqa: BLE001
                widget_log({"event": "popup.recycle.fill_failed", "id": mid, "error": repr(e)})
            widget_log({"event": "popup.recycle", "id": mid, "status": status,
                        "chars": len(text), "removed": removed})
            if removed:
                self.refresh_list()

        try:
            self.panel = ListPanel(tk, self.frame, on_delete, on_recycle)
            widget_log({"event": "popup.list.init", "limit": LIST_LIMIT})
        except Exception as e:  # noqa: BLE001
            self.panel = None
            widget_log({"event": "popup.list.init_failed", "error": repr(e), "fallback": "input_only"})

        input_row = tk.Frame(self.frame, bg=BG)
        input_row.pack(fill="x", pady=(2, 0))
        tk.Label(input_row, text=" 插话 ", bg=ACCENT, fg="#111827",
                 font=(FONT, 10, "bold")).pack(side="left", padx=(12, 8), pady=14)
        self.entry = tk.Entry(input_row, bg=BG, fg=FG, insertbackground=FG, relief="flat", bd=0,
                              highlightthickness=0, font=(FONT, 14))
        self.entry.pack(side="left", fill="both", expand=True, pady=12)
        pending = pending_count()
        self.hint = tk.Label(input_row, text=f"待消费 {pending} 条 · Enter 发送 · Esc 取消",
                             bg=BG, fg=MUTED, font=(FONT, 9), justify="right")
        self.hint.pack(side="right", padx=(6, 12))

        self.entry.bind("<Return>", self.on_return)
        self.entry.bind("<KP_Enter>", self.on_return)
        self.root.bind("<Escape>", self.on_escape)
        self.root.protocol("WM_DELETE_WINDOW", self.on_escape)

        self.refresh_list()
        self.place()
        widget_log({"event": "popup.start" if not resident else "popup.ui.init",
                    "pid": os.getpid(), "pending": pending,
                    "rows": len(self.panel.rows) if self.panel is not None else 0})

    def refresh_list(self) -> None:
        if self.panel is None:
            return
        try:
            self.panel.refresh()
            self.hint.config(text=f"待消费 {pending_count()} 条 · Enter 发送 · Esc 取消")
        except Exception as e:  # noqa: BLE001
            widget_log({"event": "popup.list.refresh_failed", "error": repr(e)})

    def place(self) -> None:
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        h = WINDOW_H if self.panel is not None else INPUT_H
        x = max(0, (sw - WINDOW_W) // 2)
        y = max(0, int(sh * 0.64) - (h - INPUT_H))
        self.root.geometry(f"{WINDOW_W}x{h}+{x}+{y}")

    def force_focus(self) -> None:
        try:
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.focus_force()
            self.entry.focus_set()
            hwnd_top = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            user32.SetForegroundWindow(hwnd_top)
            user32.SetFocus(self.entry.winfo_id())
        except Exception:
            pass

    def _noactivate(self, enable: bool) -> None:
        """Toggle WS_EX_NOACTIVATE so daemon startup never steals focus, but show() can."""
        if not IS_WINDOWS:
            return
        try:
            hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            style = user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
            flag = 0x08000000
            user32.SetWindowLongW(hwnd, -20, style | flag if enable else style & ~flag)
        except Exception:
            pass

    def show(self, reason: str = "hotkey") -> None:
        """Display the pre-built panel and focus the input box (called on Tk thread)."""
        try:
            self._noactivate(False)
            self.refresh_list()
            self.place()
            self.root.deiconify()
            self.root.lift()
            widget_log({"event": "popup.shown", "mode": "daemon" if self.resident else "one-shot",
                        "reason": reason, "pid": os.getpid()})
            self.root.after(20, self.force_focus)
            self.root.after(120, self.force_focus)
        except Exception as e:  # noqa: BLE001
            widget_log({"event": "popup.show_failed", "error": repr(e)})

    def hide(self, reason: str) -> None:
        self.state["reason"] = reason
        try:
            self.entry.delete(0, "end")
            self.root.withdraw()
            self._noactivate(True)
        except Exception:
            pass
        if self.resident:
            widget_log({"event": "popup.hide", "reason": reason, "pid": os.getpid()})
            self.refresh_list()

    def close(self, reason: str, entry_id: str | None = None, rc: int = 0) -> None:
        self.code = rc
        self.state["reason"] = reason
        self.state["id"] = entry_id
        if self.resident:
            self.hide(reason)
        else:
            try:
                self.root.destroy()
            except Exception:
                pass

    def on_return(self, _evt=None):
        text = self.entry.get()
        try:
            wrote = submit(text)
        except Exception as ex:  # noqa: BLE001
            self.hint.config(text=f"写入失败: {type(ex).__name__}", fg=BAD)
            widget_log({"event": "popup.add_failed", "error": repr(ex)})
            return "break"
        if wrote is None:  # blank input: stay open, write nothing
            return "break"
        self.close("submitted", wrote["id"])
        return "break"

    def on_escape(self, _evt=None):
        widget_log({"event": "popup.cancel", "pid": os.getpid()})
        self.close("cancelled")
        return "break"

    def run(self) -> int:
        self.root.mainloop()
        return self.code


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
            ui = PopupUI(tk, resident=False)
        except Exception as e:  # noqa: BLE001
            widget_log({"event": "popup.tk.init_failed", "error": repr(e)})
            return 4
        state = ui.state
        ui.show("one-shot")

        probe = os.environ.get("INTERJECT_POPUP_TEST_ENTER")  # test seam: simulate typing + Enter
        del_probe = os.environ.get("INTERJECT_POPUP_TEST_DELETE")  # test seam: click `×` on one id
        rec_probe = os.environ.get("INTERJECT_POPUP_TEST_RECYCLE")  # test seam: click row text on one id
        if probe or del_probe or rec_probe:
            def _render_rows():
                rows = [
                    {"id": r["view"]["id"], "display": r["label"].cget("text"),
                     "font": str(r["label"].cget("font")), "fg": r["label"].cget("fg"),
                     "status": r["view"]["status"], "struck": r["view"]["struck"]}
                    for r in ui.panel.rows
                ]
                widget_log({"event": "popup.list.render", "count": len(rows), "rows": rows})

            def _probe():
                if ui.panel is not None:
                    _render_rows()
                if rec_probe and ui.panel is not None:
                    for r in ui.panel.rows:
                        if r["view"]["id"] == rec_probe:
                            r["label"].event_generate("<Button-1>", when="now")
                            _render_rows()
                            widget_log({"event": "popup.recycle.probe", "id": rec_probe,
                                        "chars": len(ui.entry.get()), "entry": ui.entry.get(),
                                        "rows": len(ui.panel.rows)})
                            break
                if del_probe and ui.panel is not None:
                    for r in ui.panel.rows:
                        if r["view"]["id"] == del_probe:
                            r["delete"].invoke()
                            _render_rows()
                            break
                if probe == "__recycled__":  # submit the recycled text without replacing it
                    ui.entry.event_generate("<Return>")
                elif probe:
                    ui.entry.insert(0, probe)
                    ui.entry.event_generate("<Return>")
                else:
                    ui.root.after(100, lambda: ui.close("cancelled"))
            ui.root.after(250, _probe)
        code = ui.run()
        return code
    finally:
        core.clear_pid(core.WIDGET_PID, os.getpid())
        core.release_popup_mutex(handle)
        rec = {"event": "popup.exit", "reason": state["reason"], "pid": os.getpid(), "code": 0}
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
