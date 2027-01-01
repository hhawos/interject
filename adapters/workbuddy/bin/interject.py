#!/usr/bin/env python
"""interject - CLI for the interrupt skill.

Usage:
  interject add "文本"     写入一条插话（也可以 echo 文本 | interject add）
  interject list           列出收件箱与待消费状态
  interject clear          清空所有待消费插话（历史保留为已作废）
  interject status         待消费数、热键配置、小窗状态、events.log 尾部
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # app/ dir -> core.py

import core  # noqa: E402


def _out(text: str = "") -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("gbk", errors="replace").decode("gbk"))


def _setup_stdout() -> None:
    try:
        if not sys.stdout.isatty():
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def pending_all() -> list[dict]:
    st = core.load_state()
    inbox = core.load_inbox()
    voided = set(st.get("voided", []))
    consumed_any: set[str] = set()
    for rec in st.get("sessions", {}).values():
        consumed_any.update(rec.get("consumed", []))
    return [m for m in inbox if m["id"] not in voided and m["id"] not in consumed_any]


def cmd_add(args: list[str]) -> int:
    text = " ".join(args).strip()
    if not text:
        if not sys.stdin.isatty():
            try:
                text = sys.stdin.read().strip()
            except Exception:
                text = ""
    if not text:
        _out("用法: interject add \"要插话的内容\"")
        return 2
    entry = core.add_interjection(text, source="cli")
    n = len(pending_all())
    _out(f"已写入插话 id={entry['id']} 当前待消费 {n} 条")
    return 0


def cmd_list(_args: list[str]) -> int:
    st = core.load_state()
    inbox = core.load_inbox()
    voided = set(st.get("voided", []))
    consumed_any: set[str] = set()
    for rec in st.get("sessions", {}).values():
        consumed_any.update(rec.get("consumed", []))
    if not inbox:
        _out("收件箱为空")
        return 0
    _out(f"收件箱 {len(inbox)} 条（最多保留 {core.MAX_INBOX} 条）:")
    for m in inbox:
        if m["id"] in voided:
            state = "voided"
        elif m["id"] in consumed_any:
            state = "consumed"
        else:
            state = "PENDING"
        when = core.now_iso(m["ts"])
        text = m["text"].replace("\n", " ")
        if len(text) > 80:
            text = text[:80] + "…"
        _out(f"  [{state:8}] {when} {m['id']} ({m['source']}) {text}")
    _out(f"待消费合计: {len(pending_all())} 条")
    return 0


def cmd_clear(_args: list[str]) -> int:
    ids = core.void_pending()
    core.log_event({"event": "cli.clear", "count": len(ids)})
    _out(f"已清空 {len(ids)} 条待消费插话（历史保留，标记为已作废）")
    return 0


def cmd_status(_args: list[str]) -> int:
    d = core.data_dir()
    st = core.load_state()
    inbox = core.load_inbox()
    pend = pending_all()
    cfg = core.load_config()
    _out(f"数据目录: {d}")
    _out(f"收件箱: {len(inbox)} 条；待消费: {len(pend)} 条")
    # 每个会话剩余的 pending（未消费且未作废）
    sessions = st.get("sessions", {})
    if sessions:
        for sid, rec in sorted(sessions.items(), key=lambda kv: kv[1].get("updated", 0), reverse=True)[:5]:
            mine = [m for m in pref(sid, st, inbox)]
            _out(f"  会话 {sid}: 已消费 {len(rec.get('consumed', []))} 条，未消费 {len(mine)} 条")
    pid = core.read_pid("widget.pid")
    alive = core.pid_alive(pid) if pid else False
    _out(f"热键: {cfg['hotkey']}；小窗进程: {pid if pid else '未运行'}{'（存活）' if alive else ''}")
    tail = core.read_events(10)
    _out(f"events.log 尾部 {len(tail)} 行:")
    for ev in tail:
        bits = [str(ev.get("ts", "")), str(ev.get("event", ""))]
        for k in ("hook_event", "outcome", "count", "tool", "source", "id", "error", "message"):
            if k in ev and ev[k] not in (None, ""):
                v = str(ev[k])
                if len(v) > 60:
                    v = v[:60] + "…"
                bits.append(f"{k}={v}")
        _out("  " + " ".join(bits))
    return 0


def pref(sid: str, st: dict, inbox: list[dict]) -> list[dict]:
    return core.pending_for(st, sid, inbox)


USAGE = """interject - 给正在运行的 WorkBuddy agent 插话

  interject add "文本"   写入一条插话
  interject list         列出收件箱与状态
  interject clear        清空待消费插话
  interject status       待消费数 / 热键 / 小窗 / events.log 尾部
"""


def main(argv: list[str]) -> int:
    _setup_stdout()
    if len(argv) < 2 or argv[1] in ("-h", "--help", "help"):
        _out(USAGE)
        return 0 if len(argv) >= 2 else 2
    cmd, rest = argv[1], argv[2:]
    if cmd == "add":
        return cmd_add(rest)
    if cmd == "list":
        return cmd_list(rest)
    if cmd == "clear":
        return cmd_clear(rest)
    if cmd == "status":
        return cmd_status(rest)
    _out(f"未知命令: {cmd}\n")
    _out(USAGE)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except KeyboardInterrupt:
        sys.exit(130)
