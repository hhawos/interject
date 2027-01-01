#!/usr/bin/env python
"""Uninstall the interrupt adapter for WorkBuddy desktop.

    python uninstall.py [--purge]

Removes: our hook entries from ~/.workbuddy/settings.json (backed up first),
~/.workbuddy/interrupt/app/, ~/.workbuddy/skills/interrupt/, the Windows Startup
launcher, and stops a running hotkey widget. Keeps user data
(inbox.jsonl, cursor.json, config.json, events.log) unless --purge.
Data dir follows INTERJECT_HOME when set (same resolution as core.data_dir()).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import install as ins  # noqa: E402


def kill_widget() -> str:
    pid_file = ins.data_root() / "widget.pid"
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return "小窗未运行"
    if not ins.data_root().exists():
        return "小窗未运行"
    if not ins.is_windows():
        try:
            os.kill(pid, signal.SIGTERM)
            return f"已结束小窗进程 {pid}"
        except OSError:
            return f"小窗进程 {pid} 不存在"
    try:
        import ctypes
        PROCESS_TERMINATE = 0x0001
        h = ctypes.windll.kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
        if not h:
            return f"小窗进程 {pid} 不存在"
        ok = ctypes.windll.kernel32.TerminateProcess(h, 0)
        ctypes.windll.kernel32.CloseHandle(h)
        return f"已结束小窗进程 {pid}" if ok else f"结束小窗进程 {pid} 失败"
    except Exception as e:  # noqa: BLE001
        return f"结束小窗进程失败: {e}"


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
    shutil.rmtree(path)
    return f"已删除 {path}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Uninstall the WorkBuddy interrupt skill")
    ap.add_argument("--purge", action="store_true", help="also delete user data (inbox, cursor, logs)")
    args = ap.parse_args(argv)

    try:
        widget_msg = kill_widget()
        res = unpatch_settings()
        app_msg = rmtree(ins.app_dir())
        skill_msg = rmtree(ins.skill_target())
        startup_msg = "未创建开机启动项"
        if ins.is_windows():
            startup = ins.startup_dir() / ins.startup_marker_name()
            if startup.exists():
                startup.unlink()
                startup_msg = f"已删除 {startup}"
        purge_msg = ""
        if args.purge:
            purge_msg = rmtree(ins.data_root())
        else:
            for leftover in ("widget.pid",):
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
    print("  " + startup_msg)
    if args.purge:
        print("  " + purge_msg)
    else:
        print(f"  用户数据保留在 {ins.data_root()}（--purge 可一并删除）")
    print("重启 WorkBuddy 后生效")
    return 0


if __name__ == "__main__":
    sys.exit(main())
