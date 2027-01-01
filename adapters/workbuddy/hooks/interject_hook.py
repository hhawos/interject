#!/usr/bin/env python
"""Single-process hook for the interrupt skill (WorkBuddy 5.13.x).

Reads one hook JSON payload on stdin, dispatches on hook_event_name, writes at
most one JSON object on stdout. Never raises, never exits non-zero.

Events handled:
  PreToolUse        pending interjections -> permissionDecision deny + reason
  PostToolUse       pending interjections -> additionalContext (no block)
  Stop              pending interjections -> {"decision":"block","reason":...}
  UserPromptSubmit  void every still-pending interjection (user typed instead)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # app/ dir -> core.py

try:
    import core
except Exception:  # pragma: no cover - core must exist next to hooks/
    sys.exit(0)

# Agent names that belong to the main (foreground) session. `cli` is the shipped
# default main agent (product.internal.json: name=cli, tags=[cli, default]).
# Anything else that arrives in `agent_type` is treated as a subagent run, which
# neither consumes nor receives interjections (it reports the parent session_id,
# so consuming there would swallow the message before the main session sees it).
DEFAULT_MAIN_AGENT_TYPES = {"cli", "default", "main", "workbuddy", "codebuddy", "codebuddy-code", "primary"}

INSTR_PRE = (
    "立刻停止当前动作：不要继续原计划，也不要先执行被拦下的这个工具调用。"
    "把上面的插话当作用户的最新指示，基于它重新规划后再继续，并先用一句话向用户确认你理解到的调整。"
)
INSTR_POST = (
    "把上面的插话当作用户的最新最高优先级指示：停下原方向，基于它重新规划后再继续，"
    "并先用一句话向用户确认你理解到的调整。"
)
INSTR_STOP = (
    "不要结束回合：用户在你准备收尾时插话。先按上面的插话重新规划并继续执行，"
    "并先用一句话向用户确认你理解到的调整。"
)


def log(**kw):
    try:
        core.log_event(kw)
    except Exception:
        pass


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()


def is_subagent(data: dict) -> bool:
    agent_type = str(data.get("agent_type") or "").strip()
    if not agent_type:
        return False
    try:
        cfg = json.loads((core.data_dir() / core.CONFIG).read_text(encoding="utf-8"))
        allowed = cfg.get("main_agent_types")
        if isinstance(allowed, list) and allowed:
            return agent_type not in {str(x) for x in allowed}
    except Exception:
        pass
    return agent_type.lower() not in DEFAULT_MAIN_AGENT_TYPES


def fmt_entry(e: dict, where: str) -> str:
    ts = core.now_iso(e.get("ts") or None)
    return f'<user-interjection ts="{ts}" source="{e["source"]}">{where}：{e["text"]}</user-interjection>'


def build_body(entries: list[dict], where: str) -> str:
    return "\n".join(fmt_entry(e, where) for e in entries)


def where_pre(tool: str) -> str:
    if tool:
        return f"用户在你执行 {tool} 之前插话（最高优先级，立即照做）"
    return "用户在你下一步动作之前插话（最高优先级，立即照做）"


def where_post(tool: str) -> str:
    if tool:
        return f"用户在你执行 {tool} 之后插话（最高优先级，立即照做）"
    return "用户在刚才的动作之后插话（最高优先级，立即照做）"


WHERE_STOP = "用户在你结束回合之前插话（最高优先级，立即照做）"


def handle(data: dict) -> None:
    event = str(data.get("hook_event_name") or "")
    sid = str(data.get("session_id") or "unknown")
    tool = str(data.get("tool_name") or "")
    sub = is_subagent(data)

    if event not in ("PreToolUse", "PostToolUse", "Stop", "UserPromptSubmit"):
        return

    with core.FileLock(core.lock_path(), timeout=0.5):
        st = core.load_state()
        inbox = core.load_inbox()

        if event == "UserPromptSubmit":
            voided = set(st.get("voided", []))
            consumed_any: set[str] = set()
            for rec in st.get("sessions", {}).values():
                consumed_any.update(rec.get("consumed", []))
            ids = [m["id"] for m in inbox if m["id"] not in voided and m["id"] not in consumed_any]
            if ids:
                st.setdefault("voided", []).extend(ids)
                core.save_state(st)
            log(event="hook.fired", hook_event=event, session_id=sid, tool=tool, outcome="void" if ids else "none", count=len(ids))
            return

        pend = core.pending_for(st, sid, inbox)
        if sub:
            log(event="hook.fired", hook_event=event, session_id=sid, tool=tool, outcome="skip_subagent",
                agent_type=str(data.get("agent_type") or ""), pending=len(pend))
            return

        if not pend:
            log(event="hook.fired", hook_event=event, session_id=sid, tool=tool, outcome="none")
            return

        ids = [m["id"] for m in pend]

        if event == "PreToolUse":
            body = build_body(pend, where_pre(tool))
            reason = body + "\n" + INSTR_PRE
            core.mark_consumed(st, sid, ids)
            core.save_state(st)
            log(event="hook.fired", hook_event=event, session_id=sid, tool=tool, outcome="deny",
                count=len(ids), ids=ids)
            emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                         "permissionDecisionReason": reason}})
            return

        if event == "PostToolUse":
            body = build_body(pend, where_post(tool))
            ctx = body + "\n" + INSTR_POST
            core.mark_consumed(st, sid, ids)
            core.save_state(st)
            log(event="hook.fired", hook_event=event, session_id=sid, tool=tool, outcome="inject",
                count=len(ids), ids=ids)
            emit({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": ctx}})
            return

        if event == "Stop":
            body = build_body(pend, WHERE_STOP)
            reason = body + "\n" + INSTR_STOP
            core.mark_consumed(st, sid, ids)
            core.save_state(st)
            log(event="hook.fired", hook_event=event, session_id=sid, tool=tool, outcome="block",
                count=len(ids), ids=ids)
            emit({"decision": "block", "reason": reason})
            return


def main() -> int:
    try:
        raw = sys.stdin.buffer.read()
        if not raw or not raw.strip():
            return 0
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(data, dict):
            return 0
        handle(data)
    except SystemExit:
        raise
    except BaseException as e:  # never break the agent turn
        log(event="hook.error", error=type(e).__name__, message=str(e)[:300])
    return 0


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        pass
    sys.exit(0)
