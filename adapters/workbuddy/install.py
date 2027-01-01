#!/usr/bin/env python
"""Install the interrupt adapter for WorkBuddy desktop.

    python install.py [--hotkey ctrl+alt+j]

Idempotent. What it does:
  1. copies the runtime (core.py, hook, CLI, and on Windows the popup + hotkey
     daemon) to ~/.workbuddy/interrupt/app/ and creates the data files there
  2. copies skills/breakin/SKILL.md to ~/.workbuddy/skills/breakin/ and removes
     the old ~/.workbuddy/skills/interrupt/ when it belongs to this plugin
  3. merges 5 hook entries (PreToolUse / PostToolUse / Stop / UserPromptSubmit /
     SessionStart) into ~/.workbuddy/settings.json, keeping every other key
     untouched. Backs the file up to settings.json.bak-interrupt-<timestamp>
     first and rolls back if the write or the JSON re-parse fails.
  4. on Windows only: renders interject.cmd and start_widget.vbs, and removes
     the old Start Menu hotkey shortcut (Interject 插话.lnk) so Ctrl+Alt+I has
     no Explorer conflict with the daemon's RegisterHotKey.
  5. removes leftovers of old designs: Startup\\Interrupt Hotkey.vbs, a
     scheduled task named InterjectWidget, and a running one-shot popup.

The hotkey is listened to by a lightweight resident pythonw daemon started from
the SessionStart hook (WorkBuddy foreground only, pre-warmed popup). No OS
autostart, no background task shown in WorkBuddy's sidebar. --autostart /
--no-autostart are accepted for old scripts as a deprecation note.

Platform notes:
  * Hooks and the CLI work on Windows (Git Bash), macOS and Linux as long as
    WorkBuddy runs hooks through a POSIX shell (it uses Git Bash on Windows).
  * The popup (hotkey or `interject popup`) needs Windows + a Python with
    tkinter. Without it install still succeeds; only the CLI is available.

Data dir: ~/.workbuddy/interrupt (override with INTERJECT_HOME).
WorkBuddy reads ~/.workbuddy/settings.json at process start, so restart
WorkBuddy (fully quit from the tray, then reopen) after installing.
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

MARKER = "interject_hook.py"  # our 4 turn-boundary hook commands contain this
DAEMON_MARKER = "start_hotkey_daemon.py"  # our SessionStart hook command
HOOK_EVENTS = ("PreToolUse", "PostToolUse", "Stop", "UserPromptSubmit", "SessionStart")
HOOK_TIMEOUT_S = 10
SESSION_HOOK_TIMEOUT_S = 5
DEFAULT_HOTKEY = "ctrl+alt+i"
SHORTCUT_NAME = "Interject 插话.lnk"
LEGACY_TASK_NAME = "InterjectWidget"
CREATE_NO_WINDOW = 0x08000000
VERSION = "1.2.0"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import core as _core  # noqa: E402


# ------------------------------------------------------------------ paths

def repo_root() -> Path:
    return Path(__file__).resolve().parent


def wb_home() -> Path:
    return Path.home() / ".workbuddy"


def data_root() -> Path:
    """Same resolution as core.data_dir(): INTERJECT_HOME, else ~/.workbuddy/interrupt."""
    return _core.data_dir()


def app_dir() -> Path:
    return data_root() / "app"


def settings_path() -> Path:
    return wb_home() / "settings.json"


def skill_source() -> Path:
    """skills/breakin/SKILL.md of the repo this adapter lives in."""
    here = repo_root()
    candidates = [
        here.parent.parent / "skills" / "breakin" / "SKILL.md",  # repo/adapters/workbuddy -> repo/skills/...
        here / "SKILL.md",
    ]
    for c in candidates:
        if c.is_file():
            return c
    raise FileNotFoundError("找不到 skills/breakin/SKILL.md（请从完整的仓库目录运行 install.py）")


def skill_target() -> Path:
    return wb_home() / "skills" / "breakin"


def legacy_skill_dir() -> Path:
    """Skill dir of the old name (slash command /interrupt moved to the host)."""
    return wb_home() / "skills" / "interrupt"


def _skill_is_ours(p: Path) -> bool:
    """True when <p>/SKILL.md is the skill shipped by this plugin (old or new name)."""
    md = p / "SKILL.md"
    if not p.is_dir() or not md.is_file():
        return False
    try:
        head = md.read_text(encoding="utf-8", errors="replace")[:400]
    except OSError:
        return False
    for m in ("name: interrupt", "name: breakin"):
        if m in head:
            return True
    return False


def remove_legacy_skill() -> str:
    """Delete ~/.workbuddy/skills/interrupt/ when it is our old install (idempotent)."""
    p = legacy_skill_dir()
    if not p.exists():
        return "旧技能目录 skills/interrupt: 无"
    if not _skill_is_ours(p):
        return f"旧技能目录 skills/interrupt: 存在但不是本插件安装的，跳过（请手动处理 {p}）"
    try:
        shutil.rmtree(p)
        return f"旧技能目录 skills/interrupt: 已删除（skill 已改名为 breakin）"
    except OSError as e:
        return f"旧技能目录 skills/interrupt: 删除失败 {e}"


def startup_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def programs_dir() -> Path:
    """Start Menu\\Programs: Explorer registers hotkeys of shortcuts kept here."""
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def shortcut_path() -> Path:
    return programs_dir() / SHORTCUT_NAME


def startup_marker_name() -> str:
    """Leftover of the old resident design (created by install.py --autostart <= 1.0)."""
    return "Interrupt Hotkey.vbs"


def hooks_log() -> Path:
    return data_root() / "install.log"


def is_windows() -> bool:
    return sys.platform.startswith("win")


# ------------------------------------------------------------------ python discovery

def _tk_available(exe: str) -> bool:
    try:
        r = subprocess.run([exe, "-c", "import tkinter"], capture_output=True, timeout=20)
        return r.returncode == 0
    except Exception:
        return False


def _candidates() -> list[Path]:
    out: list[Path] = []
    raw = (
        os.environ.get("INTERJECT_PYTHON", ""),
        sys.executable,
        shutil.which("python3") or "",
        shutil.which("python") or "",
    )
    for c in raw:
        if not c:
            continue
        p = Path(c)
        try:
            if p.is_file() and p not in out:
                out.append(p)
        except OSError:
            continue
    return out


_PY_CACHE: dict[bool, str | None] = {}


def find_python(need_tk: bool = False) -> str | None:
    """Interpreter for the hook (need_tk=False) or the hotkey widget (need_tk=True).

    Returns None when need_tk=True and no interpreter has tkinter, so the caller
    degrades to CLI-only mode instead of failing the install.
    """
    key = bool(need_tk)
    if key in _PY_CACHE:
        return _PY_CACHE[key]
    chosen: str | None = None
    for c in _candidates():
        if need_tk and not _tk_available(str(c)):
            continue
        chosen = str(c)
        break
    if chosen is None and not need_tk:
        chosen = sys.executable
    _PY_CACHE[key] = chosen
    return chosen


def pythonw_of(py: str) -> str:
    p = Path(py)
    w = p.with_name("pythonw.exe")
    return str(w) if w.is_file() else py


def widget_available(platform_name: str, tk_python: str | None) -> bool:
    """The popup is Windows-only and needs a Python with tkinter."""
    return platform_name.startswith("win") and bool(tk_python)


# ------------------------------------------------------------------ hotkey

def build_shortcut_hotkey(spec: str) -> str:
    """'ctrl+alt+i' -> 'CTRL+ALT+I'. Pure; validates a hotkey spec for config.json."""
    _mods, vk = _core.parse_hotkey(spec)
    parts = [p.strip().lower() for p in (spec or "").replace(" ", "").split("+") if p.strip()]
    mods: list[str] = []
    for p in parts:
        if p in ("ctrl", "control"):
            name = "CTRL"
        elif p == "alt":
            name = "ALT"
        elif p == "shift":
            name = "SHIFT"
        else:
            continue
        if name not in mods:
            mods.append(name)
    key = chr(vk) if vk < 0x70 else f"F{vk - 0x70 + 1}"
    ordered = [m for m in ("CTRL", "ALT", "SHIFT") if m in mods]
    return "+".join(ordered + [key])


def _system32(name: str) -> str:
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    p = Path(root) / "System32" / name
    return str(p) if p.is_file() else name


def save_hotkey(spec: str) -> None:
    """Persist the hotkey in config.json, keeping every other key (e.g. main_agent_types)."""
    p = data_root() / _core.CONFIG
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(obj, dict):
            obj = {}
    except (OSError, ValueError):
        obj = {}
    obj["hotkey"] = spec
    _core._atomic_write(p, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def resolve_hotkey(arg: str | None) -> str:
    """Normalized hotkey: --hotkey wins, else config.json, else Ctrl+Alt+I."""
    if arg:
        return build_shortcut_hotkey(arg)
    try:
        return build_shortcut_hotkey(_core.load_config().get("hotkey", ""))
    except ValueError:
        return build_shortcut_hotkey(DEFAULT_HOTKEY)


def remove_hotkey_shortcut() -> str:
    """Delete the old Start Menu .lnk so Explorer does not own Ctrl+Alt+I."""
    p = shortcut_path()
    if not p.exists():
        return "旧开始菜单热键快捷方式: 无"
    try:
        p.unlink()
        return f"旧开始菜单热键快捷方式: 已删除 {p}"
    except OSError as e:
        return f"旧开始菜单热键快捷方式: 删除失败 {e}"


# ------------------------------------------------------------------ legacy cleanup

def remove_legacy_startup() -> str:
    """Delete the Startup launcher the old resident design installed (if any)."""
    p = startup_dir() / startup_marker_name()
    if not p.exists():
        return "旧开机启动项: 无"
    try:
        p.unlink()
        return f"旧开机启动项: 已删除 {p}"
    except OSError as e:
        return f"旧开机启动项: 删除失败 {e}"


def remove_legacy_task() -> str:
    """Best effort: unregister the InterjectWidget scheduled task older builds could create."""
    if not is_windows():
        return "旧计划任务: 跳过（仅 Windows）"
    ps = (
        f"$t = Get-ScheduledTask -TaskName '{LEGACY_TASK_NAME}' -ErrorAction SilentlyContinue; "
        "if ($t) { $t | Unregister-ScheduledTask -Confirm:$false; 'removed' } else { 'absent' }"
    )
    try:
        r = subprocess.run(
            [_system32("WindowsPowerShell\\v1.0\\powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, timeout=25, text=True, errors="replace", creationflags=CREATE_NO_WINDOW)
        out = (r.stdout or "").strip().lower()
        if r.returncode == 0 and out.endswith("absent"):
            return f"旧计划任务: {LEGACY_TASK_NAME} 不存在"
        if r.returncode == 0 and "removed" in out:
            return f"旧计划任务: 已删除 {LEGACY_TASK_NAME}"
    except Exception:
        pass
    return f"旧计划任务: 无法检查 {LEGACY_TASK_NAME}（不存在则无影响）"


def stop_legacy_widget() -> str:
    """Terminate a running popup / old resident widget so nothing lingers."""
    try:
        killed = _core.stop_popup()
    except Exception as e:  # noqa: BLE001
        return f"旧小窗进程: 清理异常 {type(e).__name__}"
    if killed:
        return "旧小窗进程: 已结束 pid=" + ", ".join(str(x) for x in killed)
    return "旧小窗进程: 无"


def cleanup_legacy() -> list[str]:
    return [remove_legacy_startup(), remove_legacy_task(), stop_legacy_widget(),
            remove_hotkey_shortcut(), remove_legacy_skill()]


# ------------------------------------------------------------------ hook command

def _shq(s: str) -> str:
    """Single-quote one argument for a POSIX shell (Git Bash on Windows)."""
    return "'" + s.replace("'", "'\\''") + "'"


def _posix_path(p) -> str:
    return str(p).replace("\\", "/")


def build_hook_command(python_exe, hook_script) -> str:
    """Pure function: the Git Bash command WorkBuddy runs for every turn-boundary hook.

    Both paths are single-quoted, so spaces (e.g. in Windows user profiles) and
    apostrophes survive. Always ends with `exit 0` so a broken hook can never
    block tools.
    """
    return _shell_python_cmd(python_exe, hook_script)


def build_session_start_command(python_exe, launcher_script) -> str:
    """Pure function: the Git Bash command WorkBuddy runs on SessionStart."""
    return _shell_python_cmd(python_exe, launcher_script)


def _shell_python_cmd(python_exe, script) -> str:
    py = _shq(_posix_path(python_exe))
    sc = _shq(_posix_path(script))
    return f'P={py}; [ -x "$P" ] || P=python; "$P" -S {sc} 2>/dev/null; exit 0'


def build_posix_cli_wrapper(python_exe, cli_script) -> str:
    """Pure function: POSIX sh wrapper for the CLI, rendered to app/bin/interject."""
    return f"#!/bin/sh\nexec {_shq(_posix_path(python_exe))} {_shq(_posix_path(cli_script))} \"$@\"\n"


# ------------------------------------------------------------------ settings merge

def is_our_hook(h) -> bool:
    if not isinstance(h, dict):
        return False
    cmd = str(h.get("command", ""))
    return MARKER in cmd or DAEMON_MARKER in cmd


def strip_our_hooks(hooks_obj) -> tuple[dict, int]:
    """Remove our hook entries from a settings 'hooks' object. Returns (clean, removed)."""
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


def our_hooks(cmd: str, session_cmd: str | None = None) -> dict:
    def entry(timeout: int = HOOK_TIMEOUT_S):
        return [{"type": "command", "command": cmd, "timeout": timeout}]

    return {
        "PreToolUse": [{"matcher": "*", "hooks": entry()}],
        "PostToolUse": [{"matcher": "*", "hooks": entry()}],
        "Stop": [{"hooks": entry()}],
        "UserPromptSubmit": [{"hooks": entry()}],
        "SessionStart": [{"hooks": [{"type": "command", "command": session_cmd or cmd,
                                     "timeout": SESSION_HOOK_TIMEOUT_S}]}],
    }


def merged_hooks(existing_hooks, cmd: str, session_cmd: str | None = None) -> dict:
    clean, _ = strip_our_hooks(existing_hooks)
    out = dict(clean)
    for ev, groups in our_hooks(cmd, session_cmd).items():
        cur = out.get(ev, [])
        if not isinstance(cur, list):
            raise RuntimeError(f"settings.json hooks.{ev} 不是数组，拒绝改写，请手动检查")
        out[ev] = list(cur) + groups
    return out


def _canon(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def backup_settings() -> Path | None:
    p = settings_path()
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


def write_settings_atomic(obj: dict, original_text: str | None) -> None:
    p = settings_path()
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
        # roll back to the exact original bytes
        try:
            if original_text is not None:
                p.write_text(original_text, encoding="utf-8", newline="")
        except OSError:
            pass
        raise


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

def _copy(src: Path, dst: Path) -> None:
    if not src.is_file():
        raise FileNotFoundError(f"缺少源文件 {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and dst.resolve() == src.resolve():
        return
    shutil.copy2(src, dst)


def render_text(tmpl: Path, mapping: dict) -> str:
    text = tmpl.read_text(encoding="utf-8")
    for k, v in mapping.items():
        text = text.replace("{{" + k + "}}", str(v))
    return text


def _write(path: Path, text: str, newline: str = "\n") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline=newline)
    return str(path)


def install_runtime() -> dict:
    r = repo_root()
    app = app_dir()
    py_hook = find_python(need_tk=False) or sys.executable
    py_ui = find_python(need_tk=True) if is_windows() else None
    pyw_ui = pythonw_of(py_ui) if py_ui else None
    widget_ok = widget_available(sys.platform, py_ui)

    files = [
        (r / "core.py", app / "core.py"),
        (r / "hooks" / "interject_hook.py", app / "hooks" / "interject_hook.py"),
        (r / "bin" / "interject.py", app / "bin" / "interject.py"),
    ]
    if widget_ok:
        files.append((r / "widget" / "hotkey_popup.pyw", app / "widget" / "hotkey_popup.pyw"))
        files.append((r / "widget" / "hotkey_daemon.pyw", app / "widget" / "hotkey_daemon.pyw"))
        files.append((r / "bin" / "start_hotkey_daemon.py", app / "bin" / "start_hotkey_daemon.py"))
    if (r / "README.md").is_file():
        files.append((r / "README.md", app / "README.md"))
    for src, dst in files:
        _copy(src, dst)

    mapping = {"PYTHON": py_hook, "PYTHONW": pyw_ui or "", "APP": str(app)}
    rendered: list[str] = []
    if is_windows():
        rendered.append(_write(app / "bin" / "interject.cmd",
                               render_text(r / "templates" / "interject.cmd.tmpl", mapping),
                               newline="\r\n"))
        if widget_ok:
            rendered.append(_write(app / "widget" / "start_widget.vbs",
                                   render_text(r / "templates" / "start_widget.vbs.tmpl", mapping)))
    else:
        wrapper = app / "bin" / "interject"
        rendered.append(_write(wrapper, build_posix_cli_wrapper(py_hook, app / "bin" / "interject.py")))
        try:
            wrapper.chmod(0o755)
        except OSError:
            pass

    # data files (never overwrite existing ones)
    d = data_root()
    d.mkdir(parents=True, exist_ok=True)
    for name, content in (("inbox.jsonl", ""), ("events.log", ""),
                          ("cursor.json", json.dumps({"version": 1, "voided": [], "deleted": [], "sessions": {}},
                                                     ensure_ascii=False, indent=1))):
        p = d / name
        if not p.exists():
            p.write_text(content, encoding="utf-8", newline="\n")
    cfg = d / "config.json"
    if not cfg.exists():
        cfg.write_text(json.dumps({"hotkey": DEFAULT_HOTKEY}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    return {"hook_python": py_hook, "widget_python": py_ui, "widget_pythonw": pyw_ui,
            "widget_ok": widget_ok, "hook_path": str(app / "hooks" / "interject_hook.py"),
            "rendered": rendered, "widget_vbs": str(app / "widget" / "start_widget.vbs")}


def install_skill() -> str:
    src = skill_source()
    dst = skill_target() / "SKILL.md"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return str(dst)


def patch_settings(hook_cmd: str, session_cmd: str | None = None) -> dict:
    p = settings_path()
    original_text = p.read_text(encoding="utf-8") if p.exists() else None
    try:
        settings = json.loads(original_text) if original_text and original_text.strip() else {}
    except ValueError as e:
        raise RuntimeError(f"{p} 不是合法 JSON，拒绝改写: {e}")
    if not isinstance(settings, dict):
        raise RuntimeError(f"{p} 顶层不是对象，拒绝改写")

    existing_hooks = settings.get("hooks")
    new_hooks = merged_hooks(existing_hooks, hook_cmd, session_cmd)
    if existing_hooks is not None and _canon(new_hooks) == _canon(existing_hooks):
        return {"changed": False, "backup": None}

    bak = backup_settings()
    new_settings = dict(settings)
    new_settings["hooks"] = new_hooks
    write_settings_atomic(new_settings, original_text)
    # post-write verification
    check = json.loads(p.read_text(encoding="utf-8"))
    if _canon(check.get("hooks")) != _canon(new_hooks) or any(k not in check for k in settings if k != "hooks"):
        raise RuntimeError("settings.json 写入后校验失败")
    return {"changed": True, "backup": str(bak) if bak else None}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Install the WorkBuddy interrupt adapter")
    ap.add_argument("--hotkey", default=None,
                    help="驻留热键守护监听的组合键，如 ctrl+alt+i（默认读 config.json，否则 Ctrl+Alt+I）")
    ap.add_argument("--autostart", action="store_true",
                    help="已废弃：interject 不再常驻 / 开机自启；保留仅为兼容旧脚本")
    ap.add_argument("--no-autostart", action="store_true",
                    help="已废弃：同 --autostart，只会清理旧的开机启动项")
    args = ap.parse_args(argv)

    notes: list[str] = []
    try:
        if args.hotkey:
            spec = build_shortcut_hotkey(args.hotkey)
            save_hotkey(spec.lower())
            _core.stop_daemon()  # let the next SessionStart launch with the new hotkey
        info = install_runtime()
        skill_dst = install_skill()
        cmd = build_hook_command(info["hook_python"], Path(info["hook_path"]))
        session_cmd = build_session_start_command(info["hook_python"], app_dir() / "bin" / "start_hotkey_daemon.py")
        res = patch_settings(cmd, session_cmd)
        if args.autostart or args.no_autostart:
            notes.append("--autostart 已废弃：热键守护随 WorkBuddy SessionStart 启动，无系统自启项")
        notes.extend(cleanup_legacy())
        hotkey = resolve_hotkey(args.hotkey)
        if not is_windows():
            notes.append("热键守护: 跳过（仅 Windows）；请用 CLI: interject add \"...\"")
        elif not info["widget_ok"]:
            notes.append("热键守护: 跳过（没有找到带 tkinter 的 python，弹窗不可用，CLI 仍可用）")
        else:
            try:
                subprocess.run([sys.executable, str(app_dir() / "bin" / "start_hotkey_daemon.py")],
                               capture_output=True, timeout=4, creationflags=CREATE_NO_WINDOW)
                notes.append(f"热键守护: 已待命（{hotkey}，仅 WorkBuddy 前台生效）")
            except Exception as e:  # noqa: BLE001
                notes.append(f"热键守护: 本次未启动 {type(e).__name__}: {e}（下次 SessionStart 会再试）")
    except Exception as e:  # noqa: BLE001
        print(f"[install] 失败: {type(e).__name__}: {e}", file=sys.stderr)
        log_line({"event": "install.failed", "error": f"{type(e).__name__}: {e}"})
        return 1

    print("interrupt adapter 已安装")
    print(f"  版本:        {VERSION}")
    print(f"  运行时:      {app_dir()}")
    print(f"  数据目录:    {data_root()}")
    print(f"  skill:       {skill_dst}")
    print(f"  hook python: {info['hook_python']}")
    if info["widget_ok"]:
        print(f"  弹窗 python: {info['widget_pythonw']} (tkinter ok，预热弹窗 + 轻量驻留守护)")
    else:
        print("  插话弹窗:    不可用（仅 Windows + 带 tkinter 的 python 支持），已降级为纯 CLI 模式")
    if res["changed"]:
        print(f"  settings:    {settings_path()} 已合并 hooks（备份 {res['backup']}）")
    else:
        print(f"  settings:    {settings_path()} 里的 hooks 已是最新，未改写")
    print(f"  hook 命令:   {cmd}")
    print(f"  SessionStart: {session_cmd}")
    print(f"  热键:        {hotkey}（仅 WorkBuddy 前台生效）")
    for n in notes:
        print(f"  {n}")
    print()
    print("下一步:")
    print("  1. 建议完全退出 WorkBuddy（托盘退出）再重新打开；新会话触发 SessionStart，热键守护随即待命")
    if info["widget_ok"]:
        print(f"  2. WorkBuddy 前台按 {hotkey} 弹出预热输入框；也可用 interject daemon status / interject popup")
    else:
        print(f"  2. CLI: \"{info['hook_python']}\" \"{app_dir() / 'bin' / 'interject.py'}\" add \"...\"")
    print(f"  3. 状态: python \"{app_dir() / 'bin' / 'interject.py'}\" status")
    print(f"  4. 验证: 新开任务跑一个会用工具的任务，看 {data_root() / 'events.log'} 是否出现 hook.fired")
    log_line({"event": "install.ok", "version": VERSION, "changed": res["changed"], "backup": res["backup"],
              "hook_python": info["hook_python"], "widget_pythonw": info["widget_pythonw"],
              "widget_ok": info["widget_ok"], "hotkey": hotkey, "notes": notes})
    return 0


if __name__ == "__main__":
    sys.exit(main())
