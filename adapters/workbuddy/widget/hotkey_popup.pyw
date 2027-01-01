"""Interject popup (WorkBuddy adapter, Windows only). One-shot, no resident process.

Every trigger starts a fresh process: press the Start Menu shortcut hotkey
(default Ctrl+Alt+I, registered by Explorer through the shortcut's Hotkey
property), run `interject popup`, or run start_widget.vbs. The process:

  1. takes the single-instance mutex (second launch just logs and exits),
  2. shows a small always-on-top input box near the bottom of the screen,
  3. Enter  -> append the text to inbox.jsonl (source="hotkey") and exit at once,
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
WINDOW_W, WINDOW_H = 640, 72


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


def submit(text: str) -> dict | None:
    """Enter handler: one interjection into the inbox. Blank text writes nothing."""
    text = (text or "").strip()
    if not text:
        return None
    entry = core.add_interjection(text, source="hotkey")
    widget_log({"event": "popup.submit", "id": entry["id"], "chars": len(text)})
    return entry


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
        tk.Label(frame, text=" 插话 ", bg=ACCENT, fg="#111827",
                 font=("Microsoft YaHei UI", 10, "bold")).pack(side="left", padx=(12, 8), pady=14)
        entry = tk.Entry(frame, bg=BG, fg=FG, insertbackground=FG, relief="flat", bd=0,
                         highlightthickness=0, font=("Microsoft YaHei UI", 14))
        entry.pack(side="left", fill="both", expand=True, pady=12)
        pending = pending_count()
        hint = tk.Label(frame, text=f"待消费 {pending} 条 · Enter 发送 · Esc 取消", bg=BG, fg=MUTED,
                        font=("Microsoft YaHei UI", 9), justify="right")
        hint.pack(side="right", padx=(6, 12))

        def place():
            root.update_idletasks()
            sw = root.winfo_screenwidth()
            sh = root.winfo_screenheight()
            x = max(0, (sw - WINDOW_W) // 2)
            y = max(0, int(sh * 0.64))
            root.geometry(f"{WINDOW_W}x{WINDOW_H}+{x}+{y}")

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

        place()
        widget_log({"event": "popup.start", "pid": os.getpid(), "pending": pending})
        root.deiconify()
        root.lift()
        root.after(20, force_focus)
        root.after(120, force_focus)
        probe = os.environ.get("INTERJECT_POPUP_TEST_ENTER")  # test seam: simulate typing + Enter
        if probe:
            def _probe():
                entry.insert(0, probe)
                entry.event_generate("<Return>")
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
