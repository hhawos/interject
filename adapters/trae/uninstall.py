#!/usr/bin/env python
"""Uninstall the interrupt adapter for Trae.

    python uninstall.py [--purge] [--config PATH]

Removes: our hook entries from the Trae global hooks.json (auto-detected, or
--config; backed up first), ~/.trae/interrupt/app/, and stops the hotkey daemon
and any running popup. Keeps user data (inbox.jsonl, cursor.json, config.json,
events.log, widget.log) unless --purge.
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
from adapters.trae import install as ins  # noqa: E402
from interject_core import hookconfig as _hc  # noqa: E402
from interject_core import runtime as _rt  # noqa: E402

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


def unpatch_hooks(p: Path) -> dict:
    if not p.exists():
        return {"changed": False, "removed": 0, "backup": None}
    original_text = p.read_text(encoding="utf-8")
    try:
        cfg = json.loads(original_text)
    except ValueError as e:
        raise RuntimeError(f"{p} 不是合法 JSON: {e}")
    if not isinstance(cfg, dict) or "hooks" not in cfg:
        return {"changed": False, "removed": 0, "backup": None}
    clean, removed = _hc.strip_our_hooks(cfg.get("hooks"))
    if removed == 0:
        return {"changed": False, "removed": 0, "backup": None}
    bak = ins.backup_config(p)
    new_cfg = dict(cfg)
    if clean:
        new_cfg["hooks"] = clean
    else:
        new_cfg.pop("hooks", None)
    ins.write_config_atomic(p, new_cfg, original_text)
    check = json.loads(p.read_text(encoding="utf-8"))
    if _hc.canon(check.get("hooks")) != _hc.canon(new_cfg.get("hooks")):
        raise RuntimeError("hooks.json 回写后校验失败，请检查备份")
    return {"changed": True, "removed": removed, "backup": str(bak) if bak else None}


def rmtree(path: Path) -> str:
    if not path.exists():
        return f"{path} 不存在"
    import shutil
    shutil.rmtree(path)
    return f"已删除 {path}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Uninstall the Trae interrupt adapter")
    ap.add_argument("--purge", action="store_true", help="also delete user data (inbox, cursor, logs)")
    ap.add_argument("--config", default=None,
                    help="Trae 全局 hooks.json 路径（默认自动探测 ~/.trae/hooks.json，其次 ~/.trae-cn/hooks.json）")
    args = ap.parse_args(argv)

    try:
        widget_msg = stop_popup()
        p = ins.config_path(args.config)
        res = unpatch_hooks(p)
        app_msg = rmtree(ins.app_dir())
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

    print("interrupt adapter (Trae) 已卸载")
    print(f"  {widget_msg}")
    if res["changed"]:
        print(f"  {p}: 移除 {res['removed']} 条 hook 条目（备份 {res['backup']}）")
    else:
        print(f"  {p}: 没有发现需要移除的 hook 条目")
    print("  " + app_msg)
    if args.purge:
        print("  " + purge_msg)
    else:
        print(f"  用户数据保留在 {ins.data_root()}（--purge 可一并删除）")
    print("重启 Trae 后生效")
    return 0


if __name__ == "__main__":
    sys.exit(main())
