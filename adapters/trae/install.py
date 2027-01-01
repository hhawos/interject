#!/usr/bin/env python
"""Install the interrupt adapter for Trae IDE.

    python install.py [--hotkey ctrl+alt+j] [--config PATH]

Idempotent. What it does:
  1. copies the runtime (interject_core package, glue core.py, hook, CLI, and
     on Windows the popup + hotkey daemon) to ~/.trae/interrupt/app/ and
     creates the data files there
  2. merges 5 hook entries (PreToolUse / PostToolUse / Stop / UserPromptSubmit /
     SessionStart) into the Trae global hooks.json, keeping every other key and
     foreign hook untouched. Backs the file up to
     hooks.json.bak-interrupt-<timestamp> first and rolls back if the write or
     the JSON re-parse fails.
  3. on Windows with tkinter: renders interject.cmd and starts the resident
     hotkey daemon (foreground gate configured for Trae via config.json).

Trae hooks configuration (official docs, docs.trae.cn / docs.trae.ai):
  * global hooks file: macOS/Linux ~/.trae/hooks.json, Windows
    %userprofile%/.trae/hooks.json; the CN edition stores them under
    ~/.trae-cn/hooks.json instead. install.py auto-detects: an existing
    ~/.trae/hooks.json wins, then an existing ~/.trae-cn/hooks.json, else
    ~/.trae/hooks.json is created. Override with --config PATH.
  * hook groups: {"version":1,"hooks":{"<Event>":[{"matcher":..., "hooks":[
    {"type":"command","command":...,"timeout":...}]}]}}. matcher accepts regex
    and is only honoured for PreToolUse / PostToolUse / Notification.
  * Windows runs hook commands through PowerShell (macOS/Linux: bash); this
    installer therefore emits PowerShell commands on all platforms, matching
    what the Windows host needs.
  * Stop hooks honour loop_limit (default 5): after 5 consecutive blocks Trae
    skips the hook group. Pending interjections are still delivered at
    PreToolUse / PostToolUse boundaries.

Trae has no per-user skill directory like ~/.workbuddy/skills, so nothing is
installed there; the <user-interjection> injection text carries the full
stop/restate/replan instructions by itself.

Data dir: ~/.trae/interrupt. The INTERJECT_HOME env var overrides it globally
(shared with other hosts).
Restart Trae after installing so it re-reads hooks.json.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))
from adapters.trae import core as _core  # noqa: E402
from interject_core import hookconfig as _hc  # noqa: E402
from interject_core import runtime as _rt  # noqa: E402

MARKER = _hc.MARKER
DAEMON_MARKER = _hc.DAEMON_MARKER
DEFAULT_HOTKEY = _hc.DEFAULT_HOTKEY
VERSION = "1.0.0"
CREATE_NO_WINDOW = 0x08000000

# Trae foreground scope for the hotkey daemon (best effort; verify the actual
# process name of your Trae build and adjust config.json if the popup does not
# fire: `foreground_proc` / `foreground_title`, or the INTERJECT_FOREGROUND_*
# env vars).
FOREGROUND_PROC = "Trae"
FOREGROUND_TITLE = "trae"

strip_our_hooks = _hc.strip_our_hooks
is_our_hook = _hc.is_our_hook
merged_hooks = _hc.merged_hooks
_canon = _hc.canon
find_python = _rt.find_python
pythonw_of = _rt.pythonw_of
widget_available = _rt.widget_available
is_windows = _rt.is_windows
render_text = _rt.render_text
_write = _rt.write_text
_copy = _rt.copy_file
build_ps_hook_command = _hc.build_ps_hook_command


def build_shortcut_hotkey(spec: str) -> str:
    return _rt.build_shortcut_hotkey(spec, _core.parse_hotkey)


# ------------------------------------------------------------------ paths

def adapter_dir() -> Path:
    return Path(__file__).resolve().parent


def repo_root() -> Path:
    return adapter_dir().parent.parent


def data_root() -> Path:
    """Same resolution as core.data_dir(): INTERJECT_HOME, else ~/.trae/interrupt."""
    return _core.data_dir()


def app_dir() -> Path:
    return data_root() / "app"


def detect_config_path() -> Path:
    """Global Trae hooks.json: existing ~/.trae wins, then ~/.trae-cn, else ~/.trae."""
    home = Path.home()
    for cand in (home / ".trae" / "hooks.json", home / ".trae-cn" / "hooks.json"):
        if cand.is_file():
            return cand
    return home / ".trae" / "hooks.json"


def config_path(override: str | None = None) -> Path:
    return Path(override) if override else detect_config_path()


def hooks_log() -> Path:
    return data_root() / "install.log"


# ------------------------------------------------------------------ hotkey

def save_hotkey(spec: str) -> None:
    p = data_root() / _core.CONFIG
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(obj, dict):
            obj = {}
    except (OSError, ValueError):
        obj = {}
    obj["hotkey"] = spec
    _core._atomic_write(p, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def ensure_foreground_config() -> None:
    """Record the Trae foreground scope in config.json if missing.

    The hotkey daemon reads these keys (env INTERJECT_FOREGROUND_PROC /
    INTERJECT_FOREGROUND_TITLE override) so the popup only fires in Trae.
    """
    p = data_root() / _core.CONFIG
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(obj, dict):
            obj = {}
    except (OSError, ValueError):
        obj = {}
    changed = False
    if not obj.get("foreground_proc"):
        obj["foreground_proc"] = FOREGROUND_PROC
        changed = True
    if not obj.get("foreground_title"):
        obj["foreground_title"] = FOREGROUND_TITLE
        changed = True
    if changed:
        _core._atomic_write(p, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def resolve_hotkey(arg: str | None) -> str:
    if arg:
        return build_shortcut_hotkey(arg)
    try:
        return build_shortcut_hotkey(_core.load_config().get("hotkey", ""))
    except ValueError:
        return build_shortcut_hotkey(DEFAULT_HOTKEY)


# ------------------------------------------------------------------ hooks.json merge

def backup_config(p: Path) -> Path | None:
    if not p.exists():
        return None
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    bak = p.with_name(p.name + f".bak-interrupt-{ts}")
    n = 1
    while bak.exists():
        n += 1
        bak = p.with_name(p.name + f".bak-interrupt-{ts}-{n}")
    shutil.copy2(p, bak)
    return bak


def write_config_atomic(p: Path, obj: dict, original_text: str | None) -> None:
    text = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    tmp = p.with_name(p.name + f".tmp-interrupt-{os.getpid()}")
    try:
        tmp.write_text(text, encoding="utf-8", newline="\n")
        json.loads(tmp.read_text(encoding="utf-8"))  # re-parse before swapping in
        os.replace(tmp, p)
    except BaseException:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        try:
            if original_text is not None:
                p.write_text(original_text, encoding="utf-8", newline="")
        except OSError:
            pass
        raise


def patch_hooks(p: Path, hook_cmd: str, session_cmd: str | None = None) -> dict:
    """Merge our 5 hook groups into the Trae hooks.json (idempotent, backup, rollback)."""
    original_text = p.read_text(encoding="utf-8") if p.exists() else None
    try:
        cfg = json.loads(original_text) if original_text and original_text.strip() else {}
    except ValueError as e:
        raise RuntimeError(f"{p} 不是合法 JSON，拒绝改写: {e}")
    if not isinstance(cfg, dict):
        raise RuntimeError(f"{p} 顶层不是对象，拒绝改写")

    existing = cfg.get("hooks")
    new_hooks = merged_hooks(existing, hook_cmd, session_cmd)
    new_cfg = dict(cfg)
    new_cfg["hooks"] = new_hooks
    if not new_cfg.get("version"):
        new_cfg["version"] = 1
    if existing is not None and _canon(new_hooks) == _canon(existing):
        return {"changed": False, "backup": None}

    bak = backup_config(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_config_atomic(p, new_cfg, original_text)
    check = json.loads(p.read_text(encoding="utf-8"))
    if _canon(check.get("hooks")) != _canon(new_hooks) or any(k not in check for k in cfg if k != "hooks"):
        raise RuntimeError("hooks.json 写入后校验失败")
    return {"changed": True, "backup": str(bak) if bak else None}


def log_line(rec: dict) -> None:
    try:
        rec = dict(rec)
        rec.setdefault("ts", datetime.now().astimezone().isoformat(timespec="seconds"))
        data_root().mkdir(parents=True, exist_ok=True)
        with open(hooks_log(), "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ------------------------------------------------------------------ install steps

def _copy_tree(src: Path, dst: Path) -> None:
    if not src.is_dir():
        raise FileNotFoundError(f"缺少源目录 {src}")
    for p in sorted(src.rglob("*")):
        if p.is_dir() or "__pycache__" in p.parts:
            continue
        _copy(p, dst / p.relative_to(src))


def render_cli_cmd(python_exe, app: Path) -> str:
    return f'@echo off\r\nrem Interrupt skill CLI wrapper (generated by install.py; do not edit)\r\n"{_rt.posix_path(python_exe)}" "{_rt.posix_path(app / "bin" / "interject.py")}" %*\r\n'


def install_runtime() -> dict:
    r = adapter_dir()
    repo = repo_root()
    app = app_dir()
    py_hook = find_python(need_tk=False) or sys.executable
    py_ui = find_python(need_tk=True) if is_windows() else None
    pyw_ui = pythonw_of(py_ui) if py_ui else None
    widget_ok = widget_available(sys.platform, py_ui)

    files = [
        (r / "core.py", app / "core.py"),
        (r / "hooks" / "interject_hook.py", app / "hooks" / "interject_hook.py"),
        (repo / "bin" / "interject.py", app / "bin" / "interject.py"),
        (r / "README.md", app / "README.md"),
    ]
    if widget_ok:
        files.append((repo / "widget" / "hotkey_popup.pyw", app / "widget" / "hotkey_popup.pyw"))
        files.append((repo / "widget" / "hotkey_daemon.pyw", app / "widget" / "hotkey_daemon.pyw"))
        files.append((repo / "bin" / "start_hotkey_daemon.py", app / "bin" / "start_hotkey_daemon.py"))
    for src, dst in files:
        _copy(src, dst)
    _copy_tree(repo / "interject_core", app / "interject_core")

    rendered: list[str] = []
    if is_windows():
        rendered.append(_write(app / "bin" / "interject.cmd", render_cli_cmd(py_hook, app), newline="\r\n"))
    else:
        wrapper = app / "bin" / "interject"
        rendered.append(_write(wrapper, _rt.build_posix_cli_wrapper(py_hook, app / "bin" / "interject.py")))
        try:
            wrapper.chmod(0o755)
        except OSError:
            pass

    _rt.create_data_files(data_root(), DEFAULT_HOTKEY)
    ensure_foreground_config()

    return {"hook_python": py_hook, "widget_python": py_ui, "widget_pythonw": pyw_ui,
            "widget_ok": widget_ok, "hook_path": str(app / "hooks" / "interject_hook.py"),
            "rendered": rendered}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Install the Trae interrupt adapter")
    ap.add_argument("--hotkey", default=None,
                    help="驻留热键守护监听的组合键，如 ctrl+alt+i（默认读 config.json，否则 Ctrl+Alt+I）")
    ap.add_argument("--config", default=None,
                    help="Trae 全局 hooks.json 路径（默认自动探测 ~/.trae/hooks.json，其次 ~/.trae-cn/hooks.json）")
    args = ap.parse_args(argv)

    notes: list[str] = []
    try:
        if args.hotkey:
            spec = build_shortcut_hotkey(args.hotkey)
            save_hotkey(spec.lower())
            _core.stop_daemon()
        info = install_runtime()
        cmd = build_ps_hook_command(info["hook_python"], Path(info["hook_path"]))
        session_cmd = build_ps_hook_command(info["hook_python"], app_dir() / "bin" / "start_hotkey_daemon.py")
        p = config_path(args.config)
        res = patch_hooks(p, cmd, session_cmd)
        hotkey = resolve_hotkey(args.hotkey)
        if not is_windows():
            notes.append("热键守护: 跳过（仅 Windows）；请用 CLI: interject add \"...\"")
        elif not info["widget_ok"]:
            notes.append("热键守护: 跳过（没有找到带 tkinter 的 python，弹窗不可用，CLI 仍可用）")
        else:
            try:
                subprocess.run([sys.executable, str(app_dir() / "bin" / "start_hotkey_daemon.py")],
                               capture_output=True, timeout=4, creationflags=CREATE_NO_WINDOW)
                notes.append(f"热键守护: 已待命（{hotkey}，仅 Trae 前台生效）")
            except Exception as e:  # noqa: BLE001
                notes.append(f"热键守护: 本次未启动 {type(e).__name__}: {e}（下次 SessionStart 会再试）")
        notes.append("Stop hook 受 Trae loop_limit（默认 5）限制：连续阻断 5 次后 Trae 跳过该 hook 组；"
                     "插话仍会在 PreToolUse / PostToolUse 边界照常投递")
    except Exception as e:  # noqa: BLE001
        print(f"[install] 失败: {type(e).__name__}: {e}", file=sys.stderr)
        log_line({"event": "install.failed", "error": f"{type(e).__name__}: {e}"})
        return 1

    print("interrupt adapter (Trae) 已安装")
    print(f"  版本:        {VERSION}")
    print(f"  运行时:      {app_dir()}")
    print(f"  数据目录:    {data_root()}")
    print(f"  hooks 配置:  {p}" + (f" 已合并 hooks（备份 {res['backup']}）" if res["changed"] else " 里的 hooks 已是最新，未改写"))
    print(f"  hook python: {info['hook_python']}")
    print(f"  hook 命令:   {cmd}")
    print(f"  热键:        {hotkey}（仅 Trae 前台生效）")
    for n in notes:
        print(f"  {n}")
    print()
    print("下一步:")
    print("  1. 重启 Trae 使其重新读取 hooks.json；如 Trae 在 Hook 设置里要求审查 / 信任新 hook，请先信任")
    print(f"  2. 状态: python \"{app_dir() / 'bin' / 'interject.py'}\" status")
    print(f"  3. 验证: 新开会话跑一个会用工具的任务，看 {data_root() / 'events.log'} 是否出现 hook.fired")
    log_line({"event": "install.ok", "version": VERSION, "changed": res["changed"], "backup": res["backup"],
              "config": str(p), "hook_python": info["hook_python"], "widget_ok": info["widget_ok"],
              "hotkey": hotkey, "notes": notes})
    return 0


if __name__ == "__main__":
    sys.exit(main())
