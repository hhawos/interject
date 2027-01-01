#!/usr/bin/env python
"""Uninstall the interrupt adapter for WorkBuddy desktop.

    python uninstall.py [--purge]

Removes: our hook entries from ~/.workbuddy/settings.json (backed up first),
~/.workbuddy/interrupt/app/, ~/.workbuddy/skills/breakin/ (plus the legacy
~/.workbuddy/skills/interrupt/ when it belongs to this plugin), the old Windows
Start Menu shortcut (Interject 插话.lnk) plus leftovers of older designs
(Startup\\Interrupt Hotkey.vbs, the InterjectWidget scheduled task), and stops
the hotkey daemon and any running popup. Keeps user data (inbox.jsonl,
cursor.json, config.json, events.log, widget.log) unless --purge.
Data dir follows INTERJECT_HOME when set (same resolution as core.data_dir()).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))
from adapters.workbuddy import install as ins  # noqa: E402

core = ins._core


def stop_popup() -> str:
    """Kill the hotkey daemon and any running one-shot popup. Idempotent."""
    msgs: list[str] = []
    try:
        killed = core.stop_daemon()
        if killed:
            msgs.append("已停止热键守护 pid=" + ", ".join(str(x) for x in killed))
        killed = core.stop_popup()
        if killed:
            msgs.append("已关闭插话弹窗 pid=" + ", ".join(str(x) for x in killed))
    except Exception as e:  # noqa: BLE001
        return f"关闭失败: {type(e).__name__}: {e}"
    return "；".join(msgs) if msgs else "没有正在运行的热键守护或插话弹窗"


def remove_shortcut() -> str:
    p = ins.shortcut_path()
    if not p.exists():
        return "开始菜单快捷方式: 无"
    try:
        p.unlink()
        return f"开始菜单快捷方式: 已删除 {p}"
    except OSError as e:
        return f"开始菜单快捷方式: 删除失败 {e}"


def unpatch_settings() -> dict:
    p = ins.settings_path()
    if not p.exists():
        return {"changed": False, "removed": 0, "backup": None}
    original_text = p.read_text(encoding="utf-8")
    try:
        settings = json.loads(original_text)
    except ValueError as e:
        raise RuntimeError(f"{p} 不是合法 JSON: {e}")
    if not isinstance(settings, dict) or "hooks" not in settings:
        return {"changed": False, "removed": 0, "backup": None}
    clean, removed = ins.strip_our_hooks(settings.get("hooks"))
    if removed == 0:
        return {"changed": False, "removed": 0, "backup": None}
    bak = ins.backup_settings()
    new_settings = dict(settings)
    if clean:
        new_settings["hooks"] = clean
    else:
        new_settings.pop("hooks", None)
    ins.write_settings_atomic(new_settings, original_text)
    check = json.loads(p.read_text(encoding="utf-8"))
    if ins._canon(check.get("hooks")) != ins._canon(new_settings.get("hooks")):
        raise RuntimeError("settings.json 回写后校验失败，请检查备份")
    return {"changed": True, "removed": removed, "backup": str(bak) if bak else None}


def rmtree(path: Path) -> str:
    if not path.exists():
        return f"{path} 不存在"
    import shutil
    shutil.rmtree(path)
    return f"已删除 {path}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Uninstall the WorkBuddy interrupt skill")
    ap.add_argument("--purge", action="store_true", help="also delete user data (inbox, cursor, logs)")
    args = ap.parse_args(argv)

    try:
        widget_msg = stop_popup()
        res = unpatch_settings()
        app_msg = rmtree(ins.app_dir())
        skill_msg = rmtree(ins.skill_target())
        legacy = [ins.remove_legacy_skill(), remove_shortcut()]
        if ins.is_windows():
            legacy.append(ins.remove_legacy_startup())
            legacy.append(ins.remove_legacy_task())
        purge_msg = ""
        if args.purge:
            purge_msg = rmtree(ins.data_root())
        else:
            for leftover in (core.WIDGET_PID, core.DAEMON_PID):
                try:
                    (ins.data_root() / leftover).unlink()
                except OSError:
                    pass
    except Exception as e:  # noqa: BLE001
        print(f"[uninstall] 失败: {type(e).__name__}: {e}", file=sys.stderr)
        return 1

    print("interrupt adapter 已卸载")
    print(f"  {widget_msg}")
    if res["changed"]:
        print(f"  settings: 移除 {res['removed']} 条 hook 条目（备份 {res['backup']}）")
    else:
        print("  settings: 没有发现需要移除的 hook 条目")
    print("  " + app_msg)
    print("  " + skill_msg)
    for msg in legacy:
        print("  " + msg)
    if args.purge:
        print("  " + purge_msg)
    else:
        print(f"  用户数据保留在 {ins.data_root()}（--purge 可一并删除）")
    print("重启 WorkBuddy 后生效")
    return 0


if __name__ == "__main__":
    sys.exit(main())
