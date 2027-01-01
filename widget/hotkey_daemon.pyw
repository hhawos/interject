"""Resident low-latency hotkey daemon for interject (Windows only).

Started by bin/start_hotkey_daemon.py from the WorkBuddy SessionStart hook.
Pre-builds one hidden Tk root and one reusable PopupUI (from hotkey_popup.pyw),
then waits on a Win32 RegisterHotKey thread. A hotkey press is only honoured
while WorkBuddy is the foreground window; otherwise the press is ignored.

No extra dependencies (tkinter + ctypes only). Exits gracefully on non-Windows
or when tkinter / RegisterHotKey is unavailable; `interject popup` and the CLI
remain usable as fallback.
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from pathlib import Path

WIDGET_DIR = Path(__file__).resolve().parent
APP_DIR = WIDGET_DIR.parent
for _p in (str(APP_DIR), str(WIDGET_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    import core  # noqa: E402  (installed app dir or adapter dir glue)
except ImportError:  # repo source layout: fall back to the shared core
    from interject_core import core  # type: ignore  # noqa: E402
import hotkey_popup as popup  # noqa: E402

IS_WINDOWS = sys.platform.startswith("win")
HOTKEY_ID = 1
WM_HOTKEY = 0x0312
DEFAULT_FOREGROUND_PROC = "workbuddy-app"
DEFAULT_FOREGROUND_TITLE = "workbuddy"

if IS_WINDOWS:
    import ctypes.wintypes as wt

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = wt.HWND
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
    user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
    user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, ctypes.c_uint, ctypes.c_uint]
else:
    wt = None
    user32 = None


def foreground_info() -> dict:
    """Process name and window title of the current foreground window."""
    if not IS_WINDOWS:
        return {"hwnd": 0, "pid": 0, "process": "", "title": ""}
    hwnd = int(user32.GetForegroundWindow() or 0)
    pid = wt.DWORD(0)
    title = ctypes.create_unicode_buffer(512)
    if hwnd:
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        user32.GetWindowTextW(hwnd, title, 512)
    proc_pid = int(pid.value)
    image = core.process_image(proc_pid) if proc_pid else ""
    return {"hwnd": hwnd, "pid": proc_pid,
            "process": Path(image).name if image else "", "title": title.value}


def _host_scope() -> tuple[str, str]:
    """(process_name, title_substring) the hotkey is honoured for.

    Resolution order: INTERJECT_FOREGROUND_PROC / INTERJECT_FOREGROUND_TITLE env
    vars, then config.json foreground_proc / foreground_title (each installer
    writes its own host, e.g. WorkBuddy: workbuddy-app / workbuddy, Trae:
    Trae / trae), then the WorkBuddy defaults.
    """
    proc = os.environ.get("INTERJECT_FOREGROUND_PROC", "").strip()
    title = os.environ.get("INTERJECT_FOREGROUND_TITLE", "").strip()
    if not proc or not title:
        try:
            cfg = core.load_config()
        except Exception:
            cfg = {}
        if not proc:
            proc = str(cfg.get("foreground_proc") or "").strip()
        if not title:
            title = str(cfg.get("foreground_title") or "").strip()
    return (proc or DEFAULT_FOREGROUND_PROC, title or DEFAULT_FOREGROUND_TITLE)


def is_host_foreground(info: dict | None = None) -> bool:
    """True only when the configured host owns the foreground window."""
    info = foreground_info() if info is None else info
    proc = str(info.get("process") or "").strip().lower()
    if proc.endswith(".exe"):
        proc = proc[:-4]
    title = str(info.get("title") or "").strip().lower()
    want_proc, want_title = _host_scope()
    return proc == want_proc.lower() or (want_title.lower() in title if want_title else False)


def hotkey_loop(show, mods: int, vk: int) -> None:
    """Win32 message loop: register Ctrl+Alt+I, dispatch presses to the Tk thread."""
    if not user32.RegisterHotKey(None, HOTKEY_ID, mods, vk):
        popup.widget_log({"event": "hotkey.daemon.register_failed", "pid": os.getpid(),
                          "error": ctypes.get_last_error()})
        return
    popup.widget_log({"event": "hotkey.daemon.ready", "pid": os.getpid(),
                      "hotkey": core.load_config().get("hotkey") or core.DEFAULT_HOTKEY})
    msg = wt.MSG()
    try:
        while True:
            got = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if got <= 0:
                break
            if msg.message == WM_HOTKEY and int(msg.wParam) == HOTKEY_ID:
                info = foreground_info()
                if not is_host_foreground(info):
                    popup.widget_log({"event": "hotkey.ignored", "pid": os.getpid(),
                                      "process": info["process"], "title": info["title"][:120]})
                    continue
                popup.widget_log({"event": "hotkey.pressed", "pid": os.getpid(),
                                  "process": info["process"], "title": info["title"][:120]})
                try:
                    show()
                except Exception as e:  # noqa: BLE001
                    popup.widget_log({"event": "hotkey.daemon.show_failed", "error": repr(e)})
            else:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
    finally:
        user32.UnregisterHotKey(None, HOTKEY_ID)


def main(platform_name: str | None = None) -> int:
    plat = platform_name or sys.platform
    if not plat.startswith("win"):
        popup.widget_log({"event": "hotkey.daemon.unsupported", "platform": plat, "pid": os.getpid()})
        return 3

    daemon_handle = core.acquire_daemon_mutex()
    if daemon_handle is None:
        popup.widget_log({"event": "hotkey.daemon.already_running",
                          "pid": core.live_pid(core.DAEMON_PID)})
        return 0

    popup_handle = None
    for _ in range(30):  # wait briefly if a one-shot popup is closing
        popup_handle = core.acquire_popup_mutex()
        if popup_handle is not None:
            break
        time.sleep(0.05)
    if popup_handle is None:
        popup.widget_log({"event": "hotkey.daemon.popup_busy", "pid": os.getpid()})
        core.release_daemon_mutex(daemon_handle)
        return 0

    reason = "exit"
    try:
        try:
            core.write_pid(core.DAEMON_PID)
            core.write_pid(core.WIDGET_PID)
        except OSError:
            pass
        try:
            import tkinter as tk
        except Exception as e:  # noqa: BLE001
            popup.widget_log({"event": "hotkey.daemon.tk.missing", "error": repr(e),
                              "fallback": "CLI 仍可用"})
            reason = "tk_missing"
            return 4

        hotkey = os.environ.get("INTERJECT_HOTKEY") or core.load_config().get("hotkey") or core.DEFAULT_HOTKEY
        try:
            mods, vk = core.parse_hotkey(hotkey)
        except ValueError:
            hotkey = core.DEFAULT_HOTKEY
            mods, vk = core.parse_hotkey(hotkey)
        popup.widget_log({"event": "hotkey.daemon.start", "pid": os.getpid(), "hotkey": hotkey})

        prev_fg = user32.GetForegroundWindow() if IS_WINDOWS else None
        try:
            ui = popup.PopupUI(tk, resident=True)
            # Tk briefly maps its root on creation; give focus back to whatever
            # was active before WorkBuddy's SessionStart launched the daemon.
            if prev_fg and prev_fg != user32.GetForegroundWindow():
                user32.SetForegroundWindow(prev_fg)
        except Exception as e:  # noqa: BLE001
            popup.widget_log({"event": "hotkey.daemon.tk.init_failed", "error": repr(e)})
            reason = "tk_init_failed"
            return 4

        show = lambda: ui.root.after(0, ui.show, "hotkey")
        worker = threading.Thread(target=hotkey_loop, args=(show, mods, vk), daemon=True)
        worker.start()

        probe = os.environ.get("INTERJECT_DAEMON_TEST_ENTER")
        rec_probe = os.environ.get("INTERJECT_DAEMON_TEST_RECYCLE")
        if probe or rec_probe:
            def _submit_once(text: str):
                ui.show("test")
                ui.entry.delete(0, "end")
                ui.entry.insert(0, text)
                ui.on_return()
                popup.widget_log({"event": "hotkey.daemon.test.entered", "pid": os.getpid()})

            def _recycle_once(mid: str):
                ui.show("test")
                for r in ui.panel.rows:
                    if r["view"]["id"] == mid:
                        r["label"].event_generate("<Button-1>", when="now")
                        popup.widget_log({"event": "hotkey.daemon.test.recycled", "pid": os.getpid(),
                                          "id": mid, "chars": len(ui.entry.get()),
                                          "entry": ui.entry.get(), "rows": len(ui.panel.rows)})
                        if os.environ.get("INTERJECT_DAEMON_TEST_ENTER_RECYCLED"):
                            ui.on_return()
                        break

            def _probe():
                if probe:
                    _submit_once(probe)
                    if os.environ.get("INTERJECT_DAEMON_TEST_TWICE"):
                        ui.root.after(150, lambda: _submit_once(probe + " 第二条"))
                if rec_probe:
                    ui.root.after(150, lambda: _recycle_once(rec_probe))
            ui.root.after(250, _probe)
        return ui.run()
    finally:
        core.clear_pid(core.DAEMON_PID, os.getpid())
        core.clear_pid(core.WIDGET_PID, os.getpid())
        core.release_popup_mutex(popup_handle)
        core.release_daemon_mutex(daemon_handle)
        popup.widget_log({"event": "hotkey.daemon.exit", "reason": reason, "pid": os.getpid()})


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as _e:  # noqa: BLE001
        popup.widget_log({"event": "hotkey.daemon.fatal", "error": repr(_e)})
        sys.exit(1)
