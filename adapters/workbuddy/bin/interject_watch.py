#!/usr/bin/env python
"""interject_watch - print interjection consumption progress as a background task.

Start it from the agent's Bash tool with run_in_background while a turn runs:

    python ~/.workbuddy/interrupt/app/bin/interject_watch.py [--session <id>]

Each line is one status snapshot (compact, one line):

    [interject] 会话 d45a51e0 | 待消费 1 | 本会话已消费 2 | 已作废 0 | 最近投递 12:21:45 id=b9146da5 「…」

It prints immediately, again whenever the numbers change, and at least once per
heartbeat. It exits by itself (exit 0) when the watched session releases its
Stop hook (the hook appends a `turn.end` event with ts_epoch >= watcher start),
when --max-seconds is reached, when another live watcher already owns the
session (watch.<session>.pid), or when the output pipe is closed.

Pure standard library; works on Windows and POSIX.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # app/ dir -> core.py

import core  # noqa: E402

POLL_S = 0.25
HEARTBEAT_S = 1.0
DEFAULT_MAX_SECONDS = 1800.0
SUMMARY_CHARS = 20
DELIVERY_OUTCOMES = ("deny", "inject", "block")
TURN_END_EVENT = "turn.end"


# ----------------------------------------------------------------- text helpers

def snippet(text: str, limit: int = SUMMARY_CHARS) -> str:
    """Single-line summary of an interjection, at most `limit` characters plus ellipsis."""
    t = " ".join(str(text).split())
    if len(t) <= limit:
        return t
    return t[:limit] + "…"


def event_session(ev: dict) -> str:
    sid = ev.get("session_id")
    return sid.strip() if isinstance(sid, str) else ""


def latest_session(events: list[dict]) -> str:
    """session_id of the most recent event that names a real session ('' when none)."""
    for ev in reversed(events):
        sid = event_session(ev)
        if sid and sid != "unknown":
            return sid
    return ""


def delivery_record(ev: dict) -> dict | None:
    """A hook.fired event that delivered interjections -> {'sid', 'id', 'ts'} or None."""
    if ev.get("event") != "hook.fired" or ev.get("outcome") not in DELIVERY_OUTCOMES:
        return None
    ids = ev.get("ids")
    sid = event_session(ev)
    if not isinstance(ids, list) or not ids or not sid:
        return None
    try:
        ts = float(ev.get("ts_epoch") or 0.0)
    except (TypeError, ValueError):
        ts = 0.0
    return {"sid": sid, "id": str(ids[-1]), "ts": ts}


def is_turn_end(ev: dict, sid: str, since: float) -> bool:
    """True for a turn.end event of `sid` written at or after `since`."""
    if ev.get("event") != TURN_END_EVENT or not sid:
        return False
    if event_session(ev) != sid:
        return False
    try:
        ts = float(ev.get("ts_epoch") or 0.0)
    except (TypeError, ValueError):
        return False
    return ts >= since


# ----------------------------------------------------------------- status view

def build_view(sid: str, st: dict, inbox: list[dict], delivery: dict | None = None) -> dict:
    """Pure: counts for one session plus the last delivered interjection."""
    pending = core.pending_for(st, sid, inbox)
    view = {
        "sid": sid,
        "pending": len(pending),
        "consumed": len(core.consumed_set(st, sid)),
        "voided": len(st.get("voided", [])),
        "last_id": "",
        "last_ts": 0.0,
        "last_text": "",
    }
    if delivery and delivery.get("id"):
        view["last_id"] = str(delivery["id"])
        view["last_ts"] = float(delivery.get("ts") or 0.0)
        for m in inbox:
            if m["id"] == view["last_id"]:
                view["last_text"] = snippet(m["text"])
                break
    return view


def format_status(v: dict) -> str:
    sid = v.get("sid") or "-"
    short = sid if len(sid) <= 8 else sid[:8]
    last = "-"
    if v.get("last_id"):
        ts = float(v.get("last_ts") or 0.0)
        when = time.strftime("%H:%M:%S", time.localtime(ts)) if ts > 0 else "--:--:--"
        last = f"{when} id={str(v['last_id'])[:8]}"
        if v.get("last_text"):
            last += f" 「{v['last_text']}」"
    return (
        f"[interject] 会话 {short} | 待消费 {v['pending']} | 本会话已消费 {v['consumed']} | "
        f"已作废 {v['voided']} | 最近投递 {last}"
    )


def _signature(v: dict) -> tuple:
    return (v["sid"], v["pending"], v["consumed"], v["voided"], v["last_id"], v["last_ts"], v["last_text"])


# ----------------------------------------------------------------- events tail

class EventTail:
    """Incrementally read complete JSON lines appended to events.log (survives rotation)."""

    def __init__(self, path: Path):
        self.path = path
        self.offset = 0

    def read_new(self) -> list[dict]:
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if size < self.offset:
            self.offset = 0  # rotated or truncated
        if size == self.offset:
            return []
        try:
            with open(self.path, "rb") as f:
                f.seek(self.offset)
                raw = f.read()
        except OSError:
            return []
        nl = raw.rfind(b"\n")
        if nl < 0:
            return []
        chunk = raw[: nl + 1]
        self.offset += len(chunk)
        out: list[dict] = []
        for line in chunk.decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                out.append(obj)
        return out


# ----------------------------------------------------------------- single instance

def claim_watch(sid: str) -> tuple[str | None, int]:
    """Claim watch.<sid>.pid for this process.

    Returns (pid_file_name, 0) on success ('' means no pid file was written),
    or (None, holder_pid) when another live watcher already owns the session.
    """
    name = core.watch_pid_name(sid)
    path = core.data_dir() / name
    me = os.getpid()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return "", 0
    for _ in range(3):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            other = core.read_pid(name)
            if other > 0 and other != me and core.pid_alive(other):
                return None, other
            try:
                path.unlink()
            except OSError:
                pass
            continue
        except OSError:
            return "", 0
        try:
            os.write(fd, str(me).encode("ascii"))
        finally:
            os.close(fd)
        return name, 0
    return "", 0


# ----------------------------------------------------------------- watcher

def _setup_stdout() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except Exception:
        pass


def _stdout_write(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


class Watcher:
    def __init__(self, session: str | None = None, max_seconds: float = DEFAULT_MAX_SECONDS,
                 interval: float = POLL_S, heartbeat: float = HEARTBEAT_S,
                 write=None, data_dir: Path | None = None):
        self.fixed = (session or "").strip() or None
        self.sid = self.fixed or ""
        self.max_seconds = float(max_seconds)
        self.interval = max(0.01, float(interval))
        self.heartbeat = max(0.01, float(heartbeat))
        self.started = time.time()
        self.claimed = ""
        self.data_dir = data_dir or core.data_dir()
        self.tail = EventTail(self.data_dir / core.EVENTS)
        self.latest = ""
        self.deliveries: dict[str, dict] = {}
        self.turn_ends: list[dict] = []
        self.last_sig: tuple | None = None
        self.last_print = 0.0
        self.write = write or _stdout_write

    # -- output
    def _emit(self, line: str) -> bool:
        try:
            self.write(line + "\n")
            return True
        except (BrokenPipeError, OSError, ValueError):
            return False

    # -- pid slot
    def _bind(self, sid: str) -> int:
        """Claim the pid slot for sid. Returns the holder pid when someone else owns it."""
        old_claimed = self.claimed
        self.sid = sid
        name, holder = claim_watch(sid)
        if holder:
            return holder
        self.claimed = name or ""
        if old_claimed and old_claimed != self.claimed:
            core.clear_pid(old_claimed, pid=os.getpid())
        return 0

    def _release(self) -> None:
        if self.claimed:
            core.clear_pid(self.claimed, pid=os.getpid())
            self.claimed = ""

    # -- state
    def _view(self) -> dict:
        st = core.load_state()
        inbox = core.load_inbox()
        return build_view(self.sid, st, inbox, self.deliveries.get(self.sid))

    def _already_line(self, holder: int) -> str:
        return f"[interject] already watching pid={holder}（session={self.sid or '-'}）"

    # -- loop
    def run(self) -> int:
        if self.fixed:
            holder = self._bind(self.fixed)
            if holder:
                self._emit(self._already_line(holder))
                return 0
        try:
            return self._loop()
        finally:
            self._release()

    def _loop(self) -> int:
        while True:
            now = time.time()
            if self.max_seconds > 0 and now - self.started >= self.max_seconds:
                self._emit(format_status(self._view()) + f" | 达到 {self.max_seconds:g}s 上限，退出")
                return 0

            for ev in self.tail.read_new():
                rec = delivery_record(ev)
                if rec:
                    self.deliveries[rec["sid"]] = rec
                sid_ev = event_session(ev)
                if sid_ev and sid_ev != "unknown":
                    self.latest = sid_ev
                if ev.get("event") == TURN_END_EVENT:
                    self.turn_ends.append(ev)

            if not self.fixed:
                target = self.latest or self.sid
                if target and target != self.sid:
                    holder = self._bind(target)
                    if holder:
                        self._emit(self._already_line(holder))
                        return 0

            if self.sid and any(is_turn_end(ev, self.sid, self.started) for ev in self.turn_ends):
                self._emit(format_status(self._view()) + " | 回合结束，退出")
                return 0

            view = self._view()
            sig = _signature(view)
            if sig != self.last_sig or now - self.last_print >= self.heartbeat:
                self.last_sig = sig
                self.last_print = now
                if not self._emit(format_status(view)):
                    return 0

            time.sleep(self.interval)


# ----------------------------------------------------------------- cli

def parse_args(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(description="interject 插话消费进度 watcher（后台任务，回合结束自动退出）")
    ap.add_argument("--session", default=None, help="只关注这个 session_id；缺省跟随 events.log 里最近活动的会话")
    ap.add_argument("--max-seconds", type=float, default=DEFAULT_MAX_SECONDS, help="最长运行秒数，默认 1800")
    ap.add_argument("--interval", type=float, default=POLL_S, help="轮询间隔秒，默认 0.25")
    ap.add_argument("--heartbeat", type=float, default=HEARTBEAT_S, help="无变化时心跳打印间隔秒，默认 1.0")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    _setup_stdout()
    try:
        return Watcher(session=args.session, max_seconds=args.max_seconds,
                       interval=args.interval, heartbeat=args.heartbeat).run()
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
    except BrokenPipeError:
        sys.exit(0)
