"""Shared hook dispatch framework for the interject adapters.

The host glue hook script does:

    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # app/ dir -> core.py
    try:
        import core
        from interject_core import hooklib
    except Exception:
        sys.exit(0)
    handle, main = hooklib.make(core)
    if __name__ == "__main__":
        try:
            main()
        except BaseException:
            pass
        sys.exit(0)

Reads one hook JSON payload on stdin, dispatches on hook_event_name, writes at
most one JSON object on stdout. Never raises, never exits non-zero.

Events handled (same wire protocol as Claude Code / WorkBuddy / Trae):
  PreToolUse        pending interjections -> permissionDecision deny + reason
  PostToolUse       pending interjections -> additionalContext (no block)
  Stop              pending interjections -> {"decision":"block","reason":...}
  UserPromptSubmit  `/breakin ...` slash command -> write inbox, block prompt
                    any other prompt -> keep pending interjections (never auto-void)
"""
from __future__ import annotations

import json
import re
import sys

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

# /breakin slash command (UserPromptSubmit). The installed `breakin` skill has
# the same name (WorkBuddy), so the host may expand `/breakin ...` into the skill
# text plus `<command-message>breakin</command-message>
# <command-name>/breakin</command-name> <command-args>...</command-args>` before
# UserPromptSubmit fires. Match both shapes. `/interrupt` belongs to the host's
# own command now and is never matched here: prompts starting with it are
# treated as ordinary messages.
SLASH_CMD = "/breakin"
CMD_NAME_RE = re.compile(r"<command-name>\s*" + re.escape(SLASH_CMD) + r"\s*</command-name>")
ARGS_TAG_RE = re.compile(r"<command-args>([\s\S]*?)</command-args>")
USER_QUERY_RE = re.compile(r"<user_query>([\s\S]*?)</user_query>")
QUOTE_PAIRS = {'"': '"', "'": "'", "“": "”", "‘": "’"}


def unquote_args(args: str) -> tuple[str, bool]:
    """Strip one pair of quotes that wraps the whole text. Returns (text, was_quoted)."""
    a = args.strip()
    if len(a) >= 2 and QUOTE_PAIRS.get(a[0]) == a[-1]:
        inner = a[1:-1]
        if a[0] not in inner and a[-1] not in inner:
            return inner.strip(), True
    return a, False


def parse_slash_command(raw: str) -> tuple[str, bool, str] | None:
    """Return (args, quoted, form) when the prompt is the /breakin command, else None.

    form is "skill" for the host-expanded shape and "raw" for text starting with /breakin.
    """
    text = (raw or "").strip()
    if not text:
        return None
    if CMD_NAME_RE.search(text):
        m = ARGS_TAG_RE.search(text)
        args, quoted = unquote_args(m.group(1) if m else "")
        return args, quoted, "skill"
    m = USER_QUERY_RE.search(text)
    cand = (m.group(1) if m else text).strip()
    if cand == SLASH_CMD:
        return "", False, "raw"
    if cand.startswith(SLASH_CMD) and len(cand) > len(SLASH_CMD) and cand[len(SLASH_CMD)].isspace():
        args, quoted = unquote_args(cand[len(SLASH_CMD):])
        return args, quoted, "raw"
    return None


def make(core, main_agent_types: set[str] | None = None):
    """Build (handle, main) bound to the host glue core module."""

    main_types = main_agent_types if main_agent_types is not None else DEFAULT_MAIN_AGENT_TYPES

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
        return agent_type.lower() not in main_types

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

    def slash_usage() -> str:
        hotkey = core.load_config().get("hotkey") or core.DEFAULT_HOTKEY
        return (
            "用法：\n"
            "  /breakin 内容      写入一条插话，给当前正在运行的回合在下一个边界处理\n"
            "  /breakin list      查看待消费插话\n"
            "  /breakin clear     清空待消费插话\n"
            f"也可以用热键 {hotkey}（宿主前台生效时）或 interject add \"…\"。"
        )

    def handle_slash(args: str, quoted: bool, form: str, sid: str) -> None:
        """UserPromptSubmit for `/breakin ...`: never reaches the model, always blocks."""
        key = "" if quoted else args.strip().lower()

        if key == "list":
            pend = core.pending_all(sid=sid)
            if pend:
                lines = [f"待消费插话 {len(pend)} 条（按时间升序）："]
                for m in pend[-10:]:
                    t = " ".join(str(m["text"]).split())
                    if len(t) > 60:
                        t = t[:60] + "…"
                    lines.append(f"  {m['id']} ({m['source']}) {t}")
                reason = "\n".join(lines)
            else:
                reason = "没有待消费插话。"
            log(event="hook.fired", hook_event="UserPromptSubmit", session_id=sid, outcome="slash_list", count=len(pend))
            emit({"decision": "block", "reason": reason})
            return

        if key == "clear":
            ids = core.void_pending(sid=sid)
            log(event="hook.fired", hook_event="UserPromptSubmit", session_id=sid, outcome="slash_clear", count=len(ids))
            emit({"decision": "block", "reason": f"已清空 {len(ids)} 条待消费插话。" + ("" if ids else "\n" + slash_usage())})
            return

        if not args:
            pend = core.pending_all(sid=sid)
            reason = f"插话待消费 {len(pend)} 条。\n" + slash_usage()
            log(event="hook.fired", hook_event="UserPromptSubmit", session_id=sid, outcome="slash_status", count=len(pend))
            emit({"decision": "block", "reason": reason})
            return

        entry = core.add_interjection(args, source="slash", sid="" if sid == "unknown" else sid)
        n = len(core.pending_all(sid=sid))
        reason = (
            f"已写入插话（id={entry['id']}，待消费 {n} 条），没有作为对话发给模型。\n"
            "它会在当前回合的下一个边界注入：下一次工具调用前、一次工具返回后、或回合收尾前。"
            "若当前没有回合在运行，它留在收件箱里。"
        )
        log(event="hook.fired", hook_event="UserPromptSubmit", session_id=sid, outcome="slash_add",
            count=n, ids=[entry["id"]], form=form)
        emit({"decision": "block", "reason": reason})

    def handle(data: dict) -> None:
        event = str(data.get("hook_event_name") or "")
        sid = str(data.get("session_id") or "unknown")
        tool = str(data.get("tool_name") or "")
        sub = is_subagent(data)

        if event not in ("PreToolUse", "PostToolUse", "Stop", "UserPromptSubmit"):
            return

        if event == "UserPromptSubmit":
            cmd = parse_slash_command(str(data.get("prompt") or ""))
            if cmd is not None:
                handle_slash(cmd[0], cmd[1], cmd[2], sid)
                return

        with core.FileLock(core.lock_path(), timeout=0.5):
            st = core.load_state()
            inbox = core.load_inbox()

            if event == "UserPromptSubmit":
                # Ordinary conversation messages must never discard queued interjections.
                # They stay pending and are delivered at the next PreToolUse / PostToolUse / Stop
                # boundary. Only popup `×` and explicit `clear` remove entries.
                pend = core.pending_for(st, sid, inbox)
                log(event="hook.fired", hook_event=event, session_id=sid, tool=tool,
                    outcome="kept" if pend else "none", count=len(pend))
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
            if sid != "unknown":
                core.claim_entries(ids, sid)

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

    return handle, main
