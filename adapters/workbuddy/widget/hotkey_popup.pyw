"""Interject hotkey popup (WorkBuddy adapter, Windows only).

Global hotkey (default Ctrl+Alt+I, see ~/.workbuddy/interrupt/config.json).
Press it anywhere -> a small always-on-top input appears near the bottom of the
screen. Type the correction, press Enter -> it is appended to the interject
inbox; the hook delivers it to the running agent at the next tool boundary.
Esc cancels. No third-party dependencies (tkinter + ctypes only).

Needs Windows and a Python with tkinter (pythonw.exe is used for no console).
On any other platform this file exits immediately with a hint; use the CLI
(`interject add "..."`) instead.

Run with pythonw.exe so no console window stays open:
  pythonw.exe hotkey_popup.pyw
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
from pathlib import Path

if not sys.platform.startswith("win"):
    sys.stderr.write(
        "hotkey_popup.pyw: the global-hotkey widget only works on Windows. "
        "On this platform use the CLI instead, e.g. `interject add \"...\"`.\n"
    )
    raise SystemExit(0)

import ctypes  # noqa: E402
import ctypes.wintypes as wt  # noqa: E402

APP_DIR = Path(__file__).resolve().parents[1]  # .../interrupt/app
sys.path.insert(0, str(APP_DIR))

import core  # noqa: E402

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
HOTKEY_ID = 0x1A7
WM_HOTKEY = 0x0312
WM_DESTROY = 0x0002
WM_QUIT = 0x0012
HWND_MESSAGE = -3

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


def widget_log(rec: dict) -> None:
    rec = dict(rec)
    rec.setdefault("ts", core.now_iso())
    try:
        path = core.data_dir() / "widget.log"
        if path.exists() and path.stat().st_size > 256 * 1024:
            try:
                os.replace(path, path.with_suffix(".log.1"))
            except OSError:
                pass
        core._append_line(path, __import__("json").dumps(rec, ensure_ascii=False))
    except Exception:
        pass


VK_NAMES = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "pause": 0x13, "printscreen": 0x2C,
}
for _i in range(1, 25):
    VK_NAMES[f"f{_i}"] = 0x6F + _i


def parse_hotkey(spec: str) -> tuple[int, int]:
    """'ctrl+alt+i' -> (MOD_CONTROL|MOD_ALT, ord('I')). Raises ValueError."""
    parts = [p.strip().lower() for p in spec.replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise ValueError("empty hotkey")
    mods = 0
    key = None
    for p in parts:
        if p in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif p == "alt":
            mods |= MOD_ALT
        elif p == "shift":
            mods |= MOD_SHIFT
        elif p in ("win", "super", "meta"):
            mods |= MOD_WIN
        elif len(p) == 1 and (p.isalpha() or p.isdigit()):
            key = ord(p.upper())
        elif p in VK_NAMES:
            key = VK_NAMES[p]
        else:
            raise ValueError(f"unknown hotkey part: {p}")
    if key is None:
        raise ValueError("hotkey has no main key")
    return mods, key


class HotkeyThread(threading.Thread):
    """Owns a thread-level hotkey (RegisterHotKey with hwnd=NULL) and pumps its queue.

    Thread hotkeys post WM_HOTKEY to the registering thread's message queue with
    msg.hwnd == NULL, so DispatchMessage would drop them; the loop checks for
    WM_HOTKEY explicitly and forwards it through `events` to the Tk thread.
    """

    def __init__(self, mods: int, vk: int, events: "queue.Queue", result: "queue.Queue"):
        super().__init__(daemon=True, name="interrupt-hotkey")
        self.mods = mods
        self.vk = vk
        self.events = events
        self.result = result
        self.thread_id = 0

    def run(self):
        try:
            self.thread_id = kernel32.GetCurrentThreadId()
            ctypes.set_last_error(0)
            ok = user32.RegisterHotKey(None, HOTKEY_ID, self.mods | MOD_NOREPEAT, self.vk)
            err = ctypes.get_last_error()
            self.result.put(("register", bool(ok), err, 0))
            if not ok:
                return
            msg = wt.MSG()
            while True:
                r = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r <= 0:
                    break
                if msg.message == WM_HOTKEY:
                    self.events.put(("hotkey",))
                    continue
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as e:  # noqa: BLE001
            self.result.put(("register", False, -999, 0))
            widget_log({"event": "hotkey.thread.error", "error": repr(e)})

    def stop(self):
        try:
            user32.UnregisterHotKey(None, HOTKEY_ID)
            if self.thread_id:
                user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
        except Exception:
            pass


def pending_count() -> int:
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


def main() -> int:
    pid_file = core.data_dir() / "widget.pid"
    old = core.read_pid("widget.pid")
    if old and old != os.getpid() and core.pid_alive(old):
        widget_log({"event": "widget.already_running", "pid": old})
        return 0

    cfg = core.load_config()
    hotkey = cfg.get("hotkey", core.DEFAULT_HOTKEY)
    try:
        mods, vk = parse_hotkey(hotkey)
    except ValueError as e:
        widget_log({"event": "hotkey.invalid", "hotkey": hotkey, "error": str(e),
                    "fallback": f"改用默认 {core.DEFAULT_HOTKEY}"})
        hotkey = core.DEFAULT_HOTKEY
        mods, vk = parse_hotkey(hotkey)

    events: "queue.Queue" = queue.Queue()
    result: "queue.Queue" = queue.Queue()
    thread = HotkeyThread(mods, vk, events, result)
    thread.start()
    try:
        _kind, ok, err, hwnd = result.get(timeout=6)
    except queue.Empty:
        widget_log({"event": "hotkey.register.timeout", "hotkey": hotkey})
        return 3

    if not ok:
        hint = "ERROR_HOTKEY_ALREADY_REGISTERED: 热键被其他程序占用" if err == 1409 else f"RegisterHotKey 失败 err={err}"
        widget_log({"event": "hotkey.register.failed", "hotkey": hotkey, "err": err, "hint": hint,
                    "fallback": "热键不可用，回退 CLI 模式：interject add \"...\"（或改 config.json 里的 hotkey 后重启小窗）"})
        return 2

    widget_log({"event": "hotkey.register.ok", "hotkey": hotkey, "tid": thread.thread_id, "pid": os.getpid()})
    try:
        pid_file.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass

    try:
        import tkinter as tk
        from tkinter import font as tkfont
    except Exception as e:  # noqa: BLE001
        widget_log({"event": "widget.tk.missing", "error": repr(e),
                    "fallback": "当前 python 没有 tkinter，热键小窗不可用；请用带 tkinter 的 pythonw 运行，CLI 仍可用"})
        thread.stop()
        return 4

    try:
        root = tk.Tk()
    except Exception as e:  # noqa: BLE001
        widget_log({"event": "widget.tk.init_failed", "error": repr(e)})
        thread.stop()
        return 4

    W, H = 640, 72
    BG, FG, MUTED, OK, BAD, ACCENT = "#111827", "#f9fafb", "#9ca3af", "#34d399", "#f87171", "#fbbf24"

    root.withdraw()
    root.overrideredirect(True)
    root.configure(bg=BG)
    try:
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.97)
    except Exception:
        pass

    frame = tk.Frame(root, bg=BG, highlightthickness=2, highlightbackground="#374151", highlightcolor=ACCENT)
    frame.pack(fill="both", expand=True)
    badge = tk.Label(frame, text=" 插话 ", bg=ACCENT, fg="#111827",
                     font=("Microsoft YaHei UI", 10, "bold"))
    badge.pack(side="left", padx=(12, 8), pady=14)
    entry = tk.Entry(frame, bg=BG, fg=FG, insertbackground=FG, relief="flat", bd=0,
                     highlightthickness=0, font=("Microsoft YaHei UI", 14))
    entry.pack(side="left", fill="both", expand=True, pady=12)
    hint = tk.Label(frame, text="", bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 9), justify="right")
    hint.pack(side="right", padx=(6, 12))

    state = {"visible": False, "hide_job": None, "closing": False}

    def place():
        root.update_idletasks()
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        x = max(0, (sw - W) // 2)
        y = max(0, int(sh * 0.64))
        root.geometry(f"{W}x{H}+{x}+{y}")

    def force_focus():
        try:
            root.lift()
            root.attributes("-topmost", True)
            root.focus_force()
            entry.focus_set()
            try:
                hwnd_top = user32.GetParent(root.winfo_id()) or root.winfo_id()
                user32.SetForegroundWindow(hwnd_top)
                user32.SetFocus(entry.winfo_id())
            except Exception:
                pass
        except Exception:
            pass

    def hide():
        state["visible"] = False
        try:
            root.withdraw()
        except Exception:
            pass

    def show():
        if state["hide_job"]:
            try:
                root.after_cancel(state["hide_job"])
            except Exception:
                pass
            state["hide_job"] = None
        state["visible"] = True
        hint.config(text=f"待消费 {pending_count()} 条 · Enter 发送 · Esc 取消", fg=MUTED)
        frame.config(highlightbackground=ACCENT, highlightcolor=ACCENT)
        entry.delete(0, "end")
        place()
        root.deiconify()
        root.lift()
        root.attributes("-topmost", True)
        root.after(20, force_focus)
        root.after(120, force_focus)
        widget_log({"event": "widget.show", "pending": pending_count()})

    def on_return(_evt=None):
        text = entry.get().strip()
        if not text:
            return "break"
        try:
            e = core.add_interjection(text, source="hotkey")
        except Exception as ex:  # noqa: BLE001
            hint.config(text=f"写入失败: {type(ex).__name__}", fg=BAD)
            widget_log({"event": "widget.add_failed", "error": repr(ex)})
            return "break"
        n = pending_count()
        entry.delete(0, "end")
        hint.config(text=f"已插话 ✓ 待消费 {n} 条", fg=OK)
        frame.config(highlightbackground=OK, highlightcolor=OK)
        widget_log({"event": "widget.interject", "id": e["id"], "chars": len(text), "pending": n})
        if state["hide_job"]:
            try:
                root.after_cancel(state["hide_job"])
            except Exception:
                pass
        state["hide_job"] = root.after(900, hide)
        return "break"

    def on_escape(_evt=None):
        entry.delete(0, "end")
        hide()
        widget_log({"event": "widget.cancel"})
        return "break"

    entry.bind("<Return>", on_return)
    entry.bind("<KP_Enter>", on_return)
    root.bind("<Escape>", on_escape)
    entry.bind("<FocusIn>", lambda e: None)

    def poll():
        try:
            while True:
                kind = events.get_nowait()
                if kind and kind[0] == "hotkey":
                    if state["visible"]:
                        force_focus()
                    else:
                        show()
                    widget_log({"event": "hotkey.pressed", "visible": state["visible"]})
        except queue.Empty:
            pass
        except Exception:
            pass
        try:
            root.after(40, poll)
        except Exception:
            pass

    def on_close():
        state["closing"] = True
        thread.stop()
        try:
            root.destroy()
        except Exception:
            pass

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.after(40, poll)
    widget_log({"event": "widget.ready", "hotkey": hotkey, "tk": root.tk.call("info", "patchlevel")})
    try:
        root.mainloop()
    finally:
        thread.stop()
        try:
            if core.read_pid("widget.pid") == os.getpid():
                pid_file.unlink()
        except OSError:
            pass
        widget_log({"event": "widget.exit", "pid": os.getpid()})
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as _e:  # noqa: BLE001
        widget_log({"event": "widget.fatal", "error": repr(_e)})
        sys.exit(1)
