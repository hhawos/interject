#!/usr/bin/env python
"""Minimal WorkBuddy SessionStart launcher for the resident hotkey daemon.

Returns in <0.2s when the daemon is already alive; otherwise starts it detached
and waits up to ~1s for daemon.pid and `hotkey.daemon.ready` in widget.log.
Never breaks the host session: on non-Windows / missing tkinter it logs and
returns 0.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

try:
    import core  # noqa: E402  (installed app dir or adapter dir glue)
except ImportError:  # repo source layout: fall back to the shared core
    from interject_core import core  # type: ignore  # noqa: E402

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
WIDGET_LOG = "widget.log"
READY_WAIT_S = 1.0


def _log(rec: dict) -> None:
    try:
        path = core.data_dir() / WIDGET_LOG
        rec = dict(rec)
        rec.setdefault("ts", core.now_iso())
        rec.setdefault("ts_epoch", round(time.time(), 3))
        core._append_line(path, json.dumps(rec, ensure_ascii=False))
    except Exception:
        pass


def pythonw_of(py: str) -> str:
    exe = Path(py)
    if exe.name.lower() == "pythonw.exe":
        return str(exe)
    w = exe.with_name("pythonw.exe")
    if w.is_file():
        return str(w)
    return shutil.which("pythonw") or str(exe)


def _ready_in_log(since: float, pid: int | None = None) -> bool:
    try:
        lines = (core.data_dir() / WIDGET_LOG).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    for ln in reversed(lines[-40:]):
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        if rec.get("event") == "hotkey.daemon.ready" and float(rec.get("ts_epoch") or 0) >= since:
            return pid is None or rec.get("pid") == pid
    return False


def main() -> int:
    t0 = time.monotonic()
    if not sys.platform.startswith("win"):
        _log({"event": "hotkey.daemon.launcher.unsupported", "platform": sys.platform})
        return 0
    if core.daemon_running():
        _log({"event": "hotkey.daemon.launcher.already", "pid": core.live_pid(core.DAEMON_PID),
              "ms": round((time.monotonic() - t0) * 1000, 1)})
        return 0
    script, probed = core.resolve_widget_script(core.DAEMON_MARKER, "INTERJECT_DAEMON_SCRIPT")
    if script is None:
        _log({"event": "hotkey.daemon.launcher.missing",
              "env": os.environ.get("INTERJECT_DAEMON_SCRIPT", ""),
              "candidates": [str(p) for p in probed]})
        return 0
    try:
        p = subprocess.Popen(
            [pythonw_of(sys.executable), str(script)],
            creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW,
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as e:  # noqa: BLE001
        _log({"event": "hotkey.daemon.launcher.failed", "error": repr(e)})
        return 0

    deadline = time.monotonic() + READY_WAIT_S
    while time.monotonic() < deadline:
        if core.daemon_running() and core.live_pid(core.DAEMON_PID) == p.pid and _ready_in_log(t0 - 0.5, p.pid):
            _log({"event": "hotkey.daemon.launcher.ready", "pid": p.pid,
                  "ms": round((time.monotonic() - t0) * 1000, 1)})
            return 0
        time.sleep(0.02)
    _log({"event": "hotkey.daemon.launcher.timeout", "pid": p.pid,
          "ms": round((time.monotonic() - t0) * 1000, 1),
          "daemon_running": core.daemon_running()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
