"""Shared helpers for Claude-Code-style hooks configuration merging.

WorkBuddy stores this shape under the `hooks` key of settings.json; Trae stores
it (plus a top-level "version": 1) in hooks.json. Both merge foreign entries
untouched and are identified by our MARKER constants for removal.
"""
from __future__ import annotations

import json

MARKER = "interject_hook.py"  # our 4 turn-boundary hook commands contain this
DAEMON_MARKER = "start_hotkey_daemon.py"  # our SessionStart hook command
HOOK_EVENTS = ("PreToolUse", "PostToolUse", "Stop", "UserPromptSubmit", "SessionStart")
HOOK_TIMEOUT_S = 10
SESSION_HOOK_TIMEOUT_S = 5
DEFAULT_HOTKEY = "ctrl+alt+i"


def is_our_hook(h) -> bool:
    if not isinstance(h, dict):
        return False
    cmd = str(h.get("command", ""))
    return MARKER in cmd or DAEMON_MARKER in cmd


def strip_our_hooks(hooks_obj) -> tuple[dict, int]:
    """Remove our hook entries from a hooks object. Returns (clean, removed)."""
    if not isinstance(hooks_obj, dict):
        return {}, 0
    clean: dict = {}
    removed = 0
    for ev, groups in hooks_obj.items():
        if not isinstance(groups, list):
            clean[ev] = groups
            continue
        new_groups = []
        for g in groups:
            if isinstance(g, dict) and isinstance(g.get("hooks"), list):
                keep = [h for h in g["hooks"] if not is_our_hook(h)]
                removed += len(g["hooks"]) - len(keep)
                if keep:
                    ng = dict(g)
                    ng["hooks"] = keep
                    new_groups.append(ng)
            else:
                new_groups.append(g)
        if new_groups:
            clean[ev] = new_groups
    return clean, removed


def our_hooks(cmd: str, session_cmd: str | None = None,
              turn_timeout: int = HOOK_TIMEOUT_S,
              session_timeout: int = SESSION_HOOK_TIMEOUT_S) -> dict:
    """Our 5 hook groups in the shared Claude-Code shape."""

    def entry(timeout: int = turn_timeout):
        return [{"type": "command", "command": cmd, "timeout": timeout}]

    return {
        "PreToolUse": [{"matcher": "*", "hooks": entry()}],
        "PostToolUse": [{"matcher": "*", "hooks": entry()}],
        "Stop": [{"hooks": entry()}],
        "UserPromptSubmit": [{"hooks": entry()}],
        "SessionStart": [{"hooks": [{"type": "command", "command": session_cmd or cmd,
                                     "timeout": session_timeout}]}],
    }


def merged_hooks(existing_hooks, cmd: str, session_cmd: str | None = None,
                 turn_timeout: int = HOOK_TIMEOUT_S,
                 session_timeout: int = SESSION_HOOK_TIMEOUT_S) -> dict:
    clean, _ = strip_our_hooks(existing_hooks)
    out = dict(clean)
    for ev, groups in our_hooks(cmd, session_cmd, turn_timeout, session_timeout).items():
        cur = out.get(ev, [])
        if not isinstance(cur, list):
            raise RuntimeError(f"hooks.{ev} 不是数组，拒绝改写，请手动检查")
        out[ev] = list(cur) + groups
    return out


def canon(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


# ------------------------------------------------------- PowerShell commands
# Trae runs hook commands through PowerShell on Windows (official docs). Single
# quotes are literal in PowerShell; an embedded ' is escaped by doubling.

def ps_quote(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def ps_path(p) -> str:
    return str(p).replace("\\", "/")


def build_ps_hook_command(python_exe, hook_script) -> str:
    """Pure function: the PowerShell command Trae runs for every turn-boundary hook.

    Both paths are single-quoted, so spaces, apostrophes and forward slashes
    survive. Falls back to `python` on PATH when the recorded interpreter is
    gone, and always ends with `exit 0` so a broken hook can never block tools.
    """
    py = ps_quote(ps_path(python_exe))
    sc = ps_quote(ps_path(hook_script))
    return f"$P={py}; if (-not (Test-Path $P)) {{ $P='python' }}; & $P -S {sc} 2>$null; exit 0"
