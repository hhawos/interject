"""interject: shared inbox / cursor / event-log helpers (host-agnostic core).

Data dir: the INTERJECT_HOME env var overrides everything; otherwise each host
glue sets its own default via set_default_data_dir (WorkBuddy:
~/.workbuddy/interrupt, Trae: ~/.trae/interrupt).
Layout:
  inbox.jsonl   append-only user interjections  {"id","ts","text","source","sid"}
  cursor.json   per-session consumed ids + globally voided / deleted ids
  config.json   {"hotkey": "ctrl+alt+i"}
  events.log    jsonl audit trail (hook / cli / widget)
  app/          installed runtime copy (core.py, hooks/, bin/, widget/)
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

INBOX = "inbox.jsonl"
STATE = "cursor.json"
CONFIG = "config.json"
EVENTS = "events.log"
WIDGET_PID = "widget.pid"
DAEMON_PID = "daemon.pid"
POPUP_MARKER = "hotkey_popup.pyw"
DAEMON_MARKER = "hotkey_daemon.pyw"
POPUP_MUTEX_PREFIX = "Local\\interject_popup_"
DAEMON_MUTEX_PREFIX = "Local\\interject_daemon_"
MAX_INBOX = 1000
MAX_EVENT_BYTES = 512 * 1024
MAX_KEEP_IDS = 800
SESSION_FRESH_S = 120.0


_default_data_dir: Path | None = None


def set_default_data_dir(p: Path | None) -> None:
    """Host glue calls this at import time to declare its default data dir.

    None clears the default (core then falls back to ~/.interject/interrupt).
    """
    global _default_data_dir
    _default_data_dir = None if p is None else Path(p)


def data_dir() -> Path:
    env = os.environ.get("INTERJECT_HOME", "").strip()
    if env:
        return Path(env)
    if _default_data_dir is not None:
        return _default_data_dir
    return Path.home() / ".interject" / "interrupt"


def app_dir() -> Path:
    return Path(__file__).resolve().parent


def now_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time()).astimezone().isoformat(timespec="seconds")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _append_line(path: Path, line: str, retries: int = 40) -> None:
    """Append one line. Retries briefly on Windows sharing violations."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (line + "\n").encode("utf-8")
    last = None
    for _ in range(retries):
        try:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND)
            try:
                os.write(fd, data)
                os.fsync(fd)
            finally:
                os.close(fd)
            return
        except PermissionError as e:  # another process holds the file
            last = e
            time.sleep(0.01)
        except OSError as e:
            last = e
            time.sleep(0.01)
    if last:
        raise last


class FileLock:
    """Tiny cross-process lock (exclusive-create lock file, stale after `stale` s)."""

    def __init__(self, path: Path, timeout: float = 0.6, stale: float = 5.0):
        self.path = path
        self.timeout = timeout
        self.stale = stale
        self.held = False

    def __enter__(self):
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode("ascii"))
                os.close(fd)
                self.held = True
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > self.stale:
                        os.unlink(self.path)
                        continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    return self  # proceed lock-less rather than hang the hook
                time.sleep(0.01)
            except OSError:
                return self

    def __exit__(self, *exc):
        if self.held:
            try:
                os.unlink(self.path)
            except OSError:
                pass
            self.held = False
        return False


def lock_path() -> Path:
    return data_dir() / "state.lock"


# ----------------------------------------------------------------- inbox

def load_inbox() -> list[dict]:
    path = data_dir() / INBOX
    out: list[dict] = []
    seen: set[str] = set()
    try:
        raw = path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return out
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        mid = obj.get("id")
        text = obj.get("text")
        if not isinstance(mid, str) or not isinstance(text, str) or not text.strip():
            continue
        if mid in seen:
            continue
        seen.add(mid)
        sid = obj.get("sid")
        out.append({
            "id": mid,
            "ts": float(obj.get("ts") or 0.0),
            "text": text,
            "source": obj.get("source") if isinstance(obj.get("source"), str) else "unknown",
            "sid": sid.strip() if isinstance(sid, str) and sid.strip() else "",
        })
    out.sort(key=lambda m: (m["ts"], m["id"]))
    return out


def new_entry(text: str, source: str, ts: float | None = None, sid: str | None = None) -> dict:
    return {
        "id": uuid.uuid4().hex[:12],
        "ts": time.time() if ts is None else ts,
        "text": text,
        "source": source,
        "sid": sid.strip() if isinstance(sid, str) and sid.strip() else "",
    }


def add_interjection(text: str, source: str = "cli", sid: str | None = None) -> dict:
    text = text.strip()
    if not text:
        raise ValueError("empty interjection text")
    entry = new_entry(text, source, sid=sid)
    path = data_dir() / INBOX
    _append_line(path, json.dumps(entry, ensure_ascii=False))
    _trim_inbox(path)
    log_event({"event": "inbox.add", "id": entry["id"], "source": source, "sid": entry["sid"], "len": len(text)})
    return entry


def claim_entries(ids: list[str], sid: str) -> list[str]:
    """Bind unassigned inbox rows to `sid`. Returns the ids actually claimed."""
    if not sid or not ids:
        return []
    want = set(ids)
    path = data_dir() / INBOX
    try:
        lines = [ln for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    except OSError:
        return []
    claimed: list[str] = []
    out: list[str] = []
    for ln in lines:
        try:
            obj = json.loads(ln)
        except ValueError:
            out.append(ln)
            continue
        if isinstance(obj, dict) and obj.get("id") in want and not obj.get("sid"):
            obj["sid"] = sid
            claimed.append(obj["id"])
        out.append(json.dumps(obj, ensure_ascii=False))
    if claimed:
        _atomic_write(path, "\n".join(out) + "\n")
    return claimed


def _trim_inbox(path: Path) -> None:
    try:
        with FileLock(lock_path(), timeout=0.4):
            lines = [ln for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
            if len(lines) <= MAX_INBOX:
                return
            _atomic_write(path, "\n".join(lines[-MAX_INBOX:]) + "\n")
    except OSError:
        pass


# ----------------------------------------------------------------- state

def default_state() -> dict:
    return {"version": 1, "voided": [], "deleted": [], "sessions": {}}


def load_state() -> dict:
    path = data_dir() / STATE
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(obj, dict):
            raise ValueError("bad state")
    except (OSError, ValueError):
        return default_state()
    st = default_state()
    voided = obj.get("voided")
    if isinstance(voided, list):
        st["voided"] = [x for x in voided if isinstance(x, str)]
    deleted = obj.get("deleted")
    if isinstance(deleted, list):
        st["deleted"] = [x for x in deleted if isinstance(x, str)]
    sessions = obj.get("sessions")
    if isinstance(sessions, dict):
        for sid, rec in sessions.items():
            if not isinstance(sid, str) or not isinstance(rec, dict):
                continue
            consumed = rec.get("consumed")
            st["sessions"][sid] = {
                "consumed": [x for x in consumed if isinstance(x, str)] if isinstance(consumed, list) else [],
                "updated": float(rec.get("updated") or 0.0),
            }
    return st


def save_state(st: dict) -> None:
    st["voided"] = st.get("voided", [])[-MAX_KEEP_IDS:]
    st["deleted"] = st.get("deleted", [])[-MAX_KEEP_IDS:]
    sessions = st.get("sessions", {})
    for sid, rec in sessions.items():
        rec["consumed"] = rec.get("consumed", [])[-MAX_KEEP_IDS:]
    if len(sessions) > 60:
        keep = sorted(sessions.items(), key=lambda kv: kv[1].get("updated", 0.0))[-60:]
        st["sessions"] = dict(keep)
    _atomic_write(data_dir() / STATE, json.dumps(st, ensure_ascii=False, indent=1))


def consumed_set(st: dict, sid: str) -> set[str]:
    return set(st.get("sessions", {}).get(sid, {}).get("consumed", []))


def owner_session(entry: dict, st: dict) -> str | None:
    """Which session owns one entry: entry.sid, else the session that consumed it, else None."""
    sid = entry.get("sid")
    if isinstance(sid, str) and sid.strip():
        return sid.strip()
    mid = entry.get("id")
    sessions = st.get("sessions", {})
    if isinstance(sessions, dict):
        for sid, rec in sorted(sessions.items(),
                               key=lambda kv: (float(kv[1].get("updated", 0.0) or 0.0), kv[0]), reverse=True):
            if isinstance(rec, dict) and mid in rec.get("consumed", []):
                return sid
    return None


def voided_set(st: dict) -> set[str]:
    return set(st.get("voided", [])) | set(st.get("deleted", []))


def pending_for(st: dict, sid: str, inbox: list[dict] | None = None) -> list[dict]:
    """Entries owned by `sid` or unassigned, not voided/deleted and not consumed by `sid`."""
    inbox = load_inbox() if inbox is None else inbox
    voided = voided_set(st)
    consumed = consumed_set(st, sid)
    return [m for m in inbox
            if m["id"] not in voided and m["id"] not in consumed
            and owner_session(m, st) in (None, sid)]


def pending_all(st: dict | None = None, inbox: list[dict] | None = None, sid: str | None = None) -> list[dict]:
    """Entries pending for one session (inferred from events.log when sid is omitted)."""
    st = load_state() if st is None else st
    inbox = load_inbox() if inbox is None else inbox
    if sid is None:
        sid = current_session_id()
    return pending_for(st, sid, inbox)


def current_session_id(events: list[dict] | None = None, max_age: float = SESSION_FRESH_S) -> str:
    """Most recent session_id from events.log, only when active within max_age seconds."""
    events = read_events(200) if events is None else events
    now = time.time()
    for ev in reversed(events):
        sid = ev.get("session_id")
        if not isinstance(sid, str) or not sid.strip() or sid.strip() == "unknown":
            continue
        ts = ev.get("ts_epoch")
        if not isinstance(ts, (int, float)) or now - float(ts) > max_age:
            return ""
        return sid.strip()
    return ""


def mark_consumed(st: dict, sid: str, ids: list[str]) -> None:
    sessions = st.setdefault("sessions", {})
    rec = sessions.setdefault(sid, {"consumed": [], "updated": 0.0})
    cur = rec.setdefault("consumed", [])
    have = set(cur)
    for i in ids:
        if i not in have:
            cur.append(i)
            have.add(i)
    rec["updated"] = time.time()


def void_pending(sid: str | None = None) -> list[str]:
    """Explicit-clear only: void entries claimable by `sid` (or the active session).

    Ordinary UserPromptSubmit prompts never call this; pending interjections survive
    normal conversation messages and are delivered at the next hook boundary.
    Returns voided ids.
    """
    with FileLock(lock_path(), timeout=1.0) as lk:
        st = load_state()
        inbox = load_inbox()
        ids = [m["id"] for m in pending_all(st, inbox, sid)]
        if ids:
            st.setdefault("voided", []).extend(ids)
            save_state(st)
        _ = lk
        return ids


def clear_all() -> int:
    """Forget everything: inbox emptied, state reset. Returns removed entry count."""
    d = data_dir()
    with FileLock(lock_path(), timeout=1.0):
        n = len(load_inbox())
        _atomic_write(d / INBOX, "")
        save_state(default_state())
        return n


# ----------------------------------------------------------------- config

DEFAULT_HOTKEY = "ctrl+alt+i"


def load_config() -> dict:
    cfg = {"hotkey": DEFAULT_HOTKEY}
    try:
        obj = json.loads((data_dir() / CONFIG).read_text(encoding="utf-8"))
        if isinstance(obj, dict) and isinstance(obj.get("hotkey"), str) and obj["hotkey"].strip():
            cfg["hotkey"] = obj["hotkey"].strip()
    except (OSError, ValueError):
        pass
    return cfg


# ----------------------------------------------------------------- events

def log_event(obj: dict) -> None:
    rec = {"ts": now_iso(), "ts_epoch": round(time.time(), 3)}
    rec.update(obj)
    path = data_dir() / EVENTS
    try:
        if path.exists() and path.stat().st_size > MAX_EVENT_BYTES:
            try:
                os.replace(path, path.with_suffix(".log.1"))
            except OSError:
                pass
        _append_line(path, json.dumps(rec, ensure_ascii=False))
    except OSError:
        pass


def read_events(limit: int = 20) -> list[dict]:
    path = data_dir() / EVENTS
    out: list[dict] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for ln in lines[-limit:]:
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


# ----------------------------------------------------------------- pid

def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True
    try:
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return False
        code = ctypes.c_ulong(0)
        ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    except Exception:
        return False


def read_pid(name: str = WIDGET_PID) -> int:
    try:
        return int((data_dir() / name).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def write_pid(name: str = WIDGET_PID, pid: int | None = None) -> None:
    _atomic_write(data_dir() / name, str(os.getpid() if pid is None else pid))


def clear_pid(name: str = WIDGET_PID, pid: int | None = None) -> bool:
    """Delete the pid file. With `pid`, only while the file still holds that pid."""
    if pid is not None and read_pid(name) != pid:
        return False
    try:
        (data_dir() / name).unlink()
        return True
    except OSError:
        return False


def live_pid(name: str = WIDGET_PID) -> int:
    """Recorded pid if that process is alive, else 0 (missing or stale pid file)."""
    pid = read_pid(name)
    return pid if pid > 0 and pid_alive(pid) else 0


def kill_pid(pid: int, wait: float = 0.4) -> bool:
    """Terminate a process. True when it is gone afterwards."""
    if pid <= 0 or pid == os.getpid():
        return False
    if os.name != "nt":
        import signal
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return not pid_alive(pid)
    else:
        try:
            import ctypes
            PROCESS_TERMINATE = 0x0001
            h = ctypes.windll.kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
            if not h:
                return not pid_alive(pid)
            try:
                ctypes.windll.kernel32.TerminateProcess(h, 0)
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        except Exception:
            return False
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.02)
    return not pid_alive(pid)


def find_pids(marker: str) -> list[int]:
    """Windows only, best effort: pids of python processes whose command line contains `marker`."""
    if os.name != "nt" or not marker:
        return []
    import subprocess
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" "
        "| Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, timeout=10, text=True, errors="replace",
            creationflags=0x08000000,  # CREATE_NO_WINDOW
        )
    except Exception:
        return []
    try:
        data = json.loads((r.stdout or "").strip() or "[]")
    except ValueError:
        return []
    if isinstance(data, dict):
        data = [data]
    out: list[int] = []
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        cmd = row.get("CommandLine") or ""
        try:
            pid = int(row.get("ProcessId") or 0)
        except (TypeError, ValueError):
            continue
        if pid > 0 and marker.lower() in str(cmd).replace("\\", "/").lower():
            out.append(pid)
    return out


try:
    from . import runtime as _runtime
except ImportError:  # core.py copied flat, without package context
    import runtime as _runtime  # type: ignore


def resolve_widget_script(marker: str, env_var: str) -> tuple[Path | None, list[Path]]:
    """Resolve a widget/ script across install layouts (see runtime.resolve_script).

    The launcher script dir comes from sys.argv[0], which is the running entry
    point (bin/start_hotkey_daemon.py, bin/interject.py, a .pyw, or an installer).
    Returns (first existing path or None, every probed candidate).
    """
    launcher_dir: Path | None = None
    if sys.argv and sys.argv[0]:
        try:
            launcher_dir = Path(sys.argv[0]).resolve().parent
        except OSError:
            launcher_dir = None
    return _runtime.resolve_script(marker, app_dir(), launcher_dir, env_var)


def popup_script_path() -> Path:
    p, _ = resolve_widget_script(POPUP_MARKER, "INTERJECT_POPUP_SCRIPT")
    return p if p is not None else app_dir() / "widget" / POPUP_MARKER


def process_image(pid: int) -> str:
    """Executable path of a running process (Windows; '' when unknown)."""
    if pid <= 0 or os.name != "nt":
        return ""
    try:
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(1024)
            if ctypes.windll.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return buf.value
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    except Exception:
        pass
    return ""


def stop_popup() -> list[int]:
    """Terminate a running popup of this installation (pid file first, then command-line match).

    Idempotent: returns the pids that were terminated, empty when nothing was running.
    The pid-file entry is only trusted when that pid is still a python process; the
    command-line scan only matches this app dir's hotkey_popup.pyw. The resident
    daemon is left alone (use stop_daemon for it).
    """
    targets: list[int] = []
    pid = live_pid(WIDGET_PID)
    daemon_pid = live_pid(DAEMON_PID)
    if pid and pid != daemon_pid and (os.name != "nt" or Path(process_image(pid)).name.lower().startswith("python")):
        targets.append(pid)
    marker = str(popup_script_path()).replace("\\", "/")
    for p in find_pids(marker):
        if p not in targets and p != os.getpid() and p != daemon_pid:
            targets.append(p)
    killed = [p for p in targets if kill_pid(p)]
    if not live_pid(WIDGET_PID):
        clear_pid(WIDGET_PID)
    return killed


# ----------------------------------------------------------------- hotkey daemon

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004


def parse_hotkey(spec: str) -> tuple[int, int]:
    """'ctrl+alt+i' -> (Win32 MOD_* bitmask, VK_* code). Pure."""
    parts = [p.strip().lower() for p in (spec or "").replace(" ", "").split("+") if p.strip()]
    mods = 0
    key = ""
    for p in parts:
        if p in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif p == "alt":
            mods |= MOD_ALT
        elif p == "shift":
            mods |= MOD_SHIFT
        elif len(p) == 1 and p.isascii() and p.isalnum():
            key = p.upper()
        elif len(p) >= 2 and p[0] == "f" and p[1:].isdigit() and 1 <= int(p[1:]) <= 12:
            key = p.upper()
        else:
            raise ValueError(f"不支持的热键片段: {p!r}")
    if not key:
        raise ValueError(f"热键 {spec!r} 缺少主键")
    if not (mods & (MOD_CONTROL | MOD_ALT)):
        raise ValueError(f"热键 {spec!r} 至少需要 CTRL 或 ALT")
    if len(key) == 1 and key.isalpha():
        vk = ord(key)
    elif len(key) == 1 and key.isdigit():
        vk = ord(key)
    else:
        vk = 0x70 + int(key[1:]) - 1
    return mods, vk


def daemon_script_path() -> Path:
    p, _ = resolve_widget_script(DAEMON_MARKER, "INTERJECT_DAEMON_SCRIPT")
    return p if p is not None else app_dir() / "widget" / DAEMON_MARKER


def _mutex_name(prefix: str) -> str:
    import hashlib
    tag = hashlib.sha1(str(data_dir()).lower().encode("utf-8")).hexdigest()[:12]
    return prefix + tag


def popup_mutex_name() -> str:
    """Named Win32 mutex shared by the popup and the CLI, scoped to the data dir."""
    return _mutex_name(POPUP_MUTEX_PREFIX)


def daemon_mutex_name() -> str:
    """Named Win32 mutex held by the resident hotkey daemon for its whole lifetime."""
    return _mutex_name(DAEMON_MUTEX_PREFIX)


def _acquire_mutex(name: str) -> int | None:
    """Hold a named Win32 mutex for this process' lifetime.

    Returns the handle, or None when another process already holds it. On non-Windows
    there is no popup, so 0 is returned (caller never closes it).
    """
    if os.name != "nt":
        return 0
    try:
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        ctypes.set_last_error(0)
        h = k.CreateMutexW(None, False, name)
        err = ctypes.get_last_error()
        if not h:
            return 0
        if err == 183:  # ERROR_ALREADY_EXISTS
            k.CloseHandle(h)
            return None
        return int(h)
    except Exception:
        return 0


def _release_mutex(handle: int | None) -> None:
    if os.name != "nt" or not handle:
        return
    try:
        import ctypes
        ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(handle))
    except Exception:
        pass


def _mutex_held(name: str, pid_file: str) -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        ctypes.set_last_error(0)
        h = k.CreateMutexW(None, False, name)
        err = ctypes.get_last_error()
        if not h:
            return bool(live_pid(pid_file))
        k.CloseHandle(h)
        return err == 183
    except Exception:
        return bool(live_pid(pid_file))


def acquire_popup_mutex() -> int | None:
    return _acquire_mutex(popup_mutex_name())


def release_popup_mutex(handle: int | None) -> None:
    _release_mutex(handle)


def acquire_daemon_mutex() -> int | None:
    return _acquire_mutex(daemon_mutex_name())


def release_daemon_mutex(handle: int | None) -> None:
    _release_mutex(handle)


def popup_running() -> bool:
    """True when a popup or the resident daemon holds the single-instance mutex."""
    return _mutex_held(popup_mutex_name(), WIDGET_PID)


def daemon_running() -> bool:
    """True when a live hotkey daemon holds the daemon mutex."""
    return _mutex_held(daemon_mutex_name(), DAEMON_PID)


def stop_daemon() -> list[int]:
    """Terminate the resident hotkey daemon (pid file first, then command-line match)."""
    targets: list[int] = []
    pid = live_pid(DAEMON_PID)
    if pid and (os.name != "nt" or Path(process_image(pid)).name.lower().startswith("python")):
        targets.append(pid)
    marker = str(daemon_script_path()).replace("\\", "/")
    for p in find_pids(marker):
        if p not in targets and p != os.getpid():
            targets.append(p)
    killed = [p for p in targets if kill_pid(p)]
    if not live_pid(DAEMON_PID):
        clear_pid(DAEMON_PID)
    return killed
