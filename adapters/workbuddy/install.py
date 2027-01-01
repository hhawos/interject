#!/usr/bin/env python
"""Install the interrupt adapter for WorkBuddy desktop.

    python install.py [--hotkey ctrl+alt+j]

Idempotent. What it does:
  1. copies the runtime (core.py, hook, CLI, and on Windows the one-shot popup)
     to ~/.workbuddy/interrupt/app/ and creates the data files there
  2. copies skills/interrupt/SKILL.md to ~/.workbuddy/skills/interrupt/
  3. merges 4 hook entries (PreToolUse / PostToolUse / Stop / UserPromptSubmit)
     into ~/.workbuddy/settings.json, keeping every other key untouched.
     Backs the file up to settings.json.bak-interrupt-<timestamp> first and
     rolls back if the write or the JSON re-parse fails.
  4. on Windows only: renders interject.cmd and start_widget.vbs, and creates a
     Start Menu shortcut (Interject 插话.lnk) whose own Hotkey property is the
     global hotkey. Explorer registers that hotkey, so no process has to stay
     resident. Every press starts the popup once; it writes the interjection and
     exits.
  5. removes leftovers of the old resident design: Startup\\Interrupt Hotkey.vbs,
     a scheduled task named InterjectWidget, and a running popup process.

There is no autostart and no resident process. --autostart / --no-autostart are
still accepted for old scripts, they only print a deprecation note and run the
same cleanup.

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
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

MARKER = "interject_hook.py"  # every hook command we write contains this
HOOK_EVENTS = ("PreToolUse", "PostToolUse", "Stop", "UserPromptSubmit")
HOOK_TIMEOUT_S = 10
DEFAULT_HOTKEY = "ctrl+alt+i"
SHORTCUT_NAME = "Interject 插话.lnk"
LEGACY_TASK_NAME = "InterjectWidget"
CREATE_NO_WINDOW = 0x08000000
VERSION = "1.1.0"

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
    """skills/interrupt/SKILL.md of the repo this adapter lives in."""
    here = repo_root()
    candidates = [
        here.parent.parent / "skills" / "interrupt" / "SKILL.md",  # repo/adapters/workbuddy -> repo/skills/...
        here / "SKILL.md",
    ]
    for c in candidates:
        if c.is_file():
            return c
    raise FileNotFoundError("找不到 skills/interrupt/SKILL.md（请从完整的仓库目录运行 install.py）")


def skill_target() -> Path:
    return wb_home() / "skills" / "interrupt"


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


# ------------------------------------------------------------------ shortcut + hotkey

def build_shortcut_hotkey(spec: str) -> str:
    """'ctrl+alt+i' -> 'CTRL+ALT+I'. Pure. Raises ValueError when a .lnk cannot hold it.

    The shell only accepts CTRL or ALT (plus optional SHIFT) and one main key:
    a letter, a digit or F1-F12.
    """
    parts = [p.strip().lower() for p in (spec or "").replace(" ", "").split("+") if p.strip()]
    mods: list[str] = []
    key = ""
    for p in parts:
        if p in ("ctrl", "control"):
            name = "CTRL"
        elif p == "alt":
            name = "ALT"
        elif p == "shift":
            name = "SHIFT"
        elif len(p) == 1 and p.isascii() and p.isalnum():
            key = p.upper()
            continue
        elif re.fullmatch(r"f([1-9]|1[0-2])", p):
            key = p.upper()
            continue
        else:
            raise ValueError(f"快捷方式热键不支持: {p!r}（支持 CTRL / ALT / SHIFT + 字母 / 数字 / F1-F12）")
        if name not in mods:
            mods.append(name)
    if not key:
        raise ValueError(f"热键 {spec!r} 缺少主键（字母 / 数字 / F1-F12）")
    if not ({"CTRL", "ALT"} & set(mods)):
        raise ValueError(f"热键 {spec!r} 至少需要 CTRL 或 ALT 之一（Windows 快捷方式热键的限制）")
    ordered = [m for m in ("CTRL", "ALT", "SHIFT") if m in mods]
    return "+".join(ordered + [key])


def programs_shortcut_spec(wscript_exe: str, vbs: Path, app: Path, hotkey: str) -> dict:
    """Pure: the properties written into the Start Menu .lnk."""
    return {
        "TargetPath": wscript_exe,
        "Arguments": f'"{vbs}"',
        "WorkingDirectory": str(app),
        "WindowStyle": 7,  # start minimized; wscript itself shows nothing
        "Hotkey": hotkey,  # already normalized, e.g. CTRL+ALT+I
        "Description": "Interject 插话：打开一次性输入框，回车写入并退出",
    }


def _system32(name: str) -> str:
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    p = Path(root) / "System32" / name
    return str(p) if p.is_file() else name


def _vbs_str(s) -> str:
    return '"' + str(s).replace('"', '""') + '"'


def create_shortcut(lnk: Path, spec: dict) -> Path:
    """Write one .lnk through WScript.Shell (a throw-away VBS run by cscript)."""
    lines = [
        'Set sh = CreateObject("WScript.Shell")',
        f"Set lnk = sh.CreateShortcut({_vbs_str(lnk)})",
        f"lnk.TargetPath = {_vbs_str(spec['TargetPath'])}",
        f"lnk.Arguments = {_vbs_str(spec['Arguments'])}",
        f"lnk.WorkingDirectory = {_vbs_str(spec['WorkingDirectory'])}",
        f"lnk.WindowStyle = {int(spec['WindowStyle'])}",
        f"lnk.Description = {_vbs_str(spec.get('Description', ''))}",
        f"lnk.Hotkey = {_vbs_str(spec['Hotkey'])}",
        "lnk.Save",
    ]
    lnk.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="interject-shortcut-", suffix=".vbs")
    os.close(fd)
    tmp_path = Path(tmp)
    try:
        tmp_path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-16")
        r = subprocess.run([_system32("cscript.exe"), "//nologo", str(tmp_path)],
                           capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW)
        if r.returncode != 0 or not lnk.exists():
            out = (r.stdout + r.stderr).decode("mbcs", errors="replace").strip()
            raise RuntimeError(f"创建快捷方式失败 rc={r.returncode}: {out or '未知错误'}")
    finally:
        try:
            tmp_path.unlink()
        except OSError:
            pass
    return lnk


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
    """Normalized shortcut hotkey: --hotkey wins, else config.json, else Ctrl+Alt+I."""
    if arg:
        return build_shortcut_hotkey(arg)
    try:
        return build_shortcut_hotkey(_core.load_config().get("hotkey", ""))
    except ValueError:
        return build_shortcut_hotkey(DEFAULT_HOTKEY)


def install_shortcut(hotkey: str, info: dict) -> dict:
    """Windows only: Start Menu shortcut whose Hotkey property is the global hotkey."""
    if not is_windows():
        return {"path": None, "hotkey": hotkey, "note": "跳过：仅 Windows 有开始菜单快捷方式热键"}
    app = app_dir()
    vbs = app / "widget" / "start_widget.vbs"
    spec = programs_shortcut_spec(_system32("wscript.exe"), vbs, app, hotkey)
    lnk = create_shortcut(shortcut_path(), spec)
    return {"path": str(lnk), "hotkey": hotkey, "note": None}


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
    return [remove_legacy_startup(), remove_legacy_task(), stop_legacy_widget()]


# ------------------------------------------------------------------ hook command

def _shq(s: str) -> str:
    """Single-quote one argument for a POSIX shell (Git Bash on Windows)."""
    return "'" + s.replace("'", "'\\''") + "'"


def _posix_path(p) -> str:
    return str(p).replace("\\", "/")


def build_hook_command(python_exe, hook_script) -> str:
    """Pure function: the Git Bash command WorkBuddy runs for every hook event.

    Both paths are single-quoted, so spaces (e.g. in Windows user profiles) and
    apostrophes survive. Always ends with `exit 0` so a broken hook can never
    block tools.
    """
    py = _shq(_posix_path(python_exe))
    hk = _shq(_posix_path(hook_script))
    return f'P={py}; [ -x "$P" ] || P=python; "$P" -S {hk} 2>/dev/null; exit 0'


def build_posix_cli_wrapper(python_exe, cli_script) -> str:
    """Pure function: POSIX sh wrapper for the CLI, rendered to app/bin/interject."""
    return f"#!/bin/sh\nexec {_shq(_posix_path(python_exe))} {_shq(_posix_path(cli_script))} \"$@\"\n"


# ------------------------------------------------------------------ settings merge

def is_our_hook(h) -> bool:
    return isinstance(h, dict) and MARKER in str(h.get("command", ""))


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


def our_hooks(cmd: str) -> dict:
    def entry():
        return [{"type": "command", "command": cmd, "timeout": HOOK_TIMEOUT_S}]

    return {
        "PreToolUse": [{"matcher": "*", "hooks": entry()}],
        "PostToolUse": [{"matcher": "*", "hooks": entry()}],
        "Stop": [{"hooks": entry()}],
        "UserPromptSubmit": [{"hooks": entry()}],
    }


def merged_hooks(existing_hooks, cmd: str) -> dict:
    clean, _ = strip_our_hooks(existing_hooks)
    out = dict(clean)
    for ev, groups in our_hooks(cmd).items():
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
        (r / "bin" / "interject_watch.py", app / "bin" / "interject_watch.py"),
    ]
    if widget_ok:
        files.append((r / "widget" / "hotkey_popup.pyw", app / "widget" / "hotkey_popup.pyw"))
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
                          ("cursor.json", json.dumps({"version": 1, "voided": [], "sessions": {}}, ensure_ascii=False, indent=1))):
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


def patch_settings(hook_cmd: str) -> dict:
    p = settings_path()
    original_text = p.read_text(encoding="utf-8") if p.exists() else None
    try:
        settings = json.loads(original_text) if original_text and original_text.strip() else {}
    except ValueError as e:
        raise RuntimeError(f"{p} 不是合法 JSON，拒绝改写: {e}")
    if not isinstance(settings, dict):
        raise RuntimeError(f"{p} 顶层不是对象，拒绝改写")

    existing_hooks = settings.get("hooks")
    new_hooks = merged_hooks(existing_hooks, hook_cmd)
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
                    help="开始菜单快捷方式的热键，如 ctrl+alt+i（默认读 config.json，否则 Ctrl+Alt+I）")
    ap.add_argument("--autostart", action="store_true",
                    help="已废弃：interject 不再常驻 / 开机自启；保留仅为兼容旧脚本")
    ap.add_argument("--no-autostart", action="store_true",
                    help="已废弃：同 --autostart，只会清理旧的开机启动项")
    args = ap.parse_args(argv)

    notes: list[str] = []
    shortcut: dict = {"path": None, "hotkey": None}
    try:
        if args.hotkey:
            spec = build_shortcut_hotkey(args.hotkey)
            save_hotkey(spec.lower())
        info = install_runtime()
        skill_dst = install_skill()
        cmd = build_hook_command(info["hook_python"], Path(info["hook_path"]))
        res = patch_settings(cmd)
        if args.autostart or args.no_autostart:
            notes.append("--autostart 已废弃：不再常驻、不再开机自启；热键改由开始菜单快捷方式的属性提供")
        notes.extend(cleanup_legacy())
        if not is_windows():
            notes.append("快捷方式热键: 跳过（仅 Windows）；请用 CLI: interject add \"...\"")
        elif not info["widget_ok"]:
            notes.append("快捷方式热键: 跳过（没有找到带 tkinter 的 python，弹窗不可用，CLI 仍可用）")
        else:
            hotkey = resolve_hotkey(args.hotkey)
            try:
                shortcut = install_shortcut(hotkey, info)
            except Exception as e:  # noqa: BLE001
                notes.append(f"快捷方式热键: 创建失败 {type(e).__name__}: {e}（可用 interject popup / interject add 代替）")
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
        print(f"  弹窗 python: {info['widget_pythonw']} (tkinter ok，一次性进程，无常驻)")
    else:
        print("  插话弹窗:    不可用（仅 Windows + 带 tkinter 的 python 支持），已降级为纯 CLI 模式")
    if res["changed"]:
        print(f"  settings:    {settings_path()} 已合并 hooks（备份 {res['backup']}）")
    else:
        print(f"  settings:    {settings_path()} 里的 hooks 已是最新，未改写")
    print(f"  hook 命令:   {cmd}")
    if shortcut.get("path"):
        print(f"  热键:        {shortcut['hotkey']}（{shortcut['path']} 的快捷键属性）")
    for n in notes:
        print(f"  {n}")
    print()
    print("下一步:")
    print("  1. 建议完全退出 WorkBuddy（托盘退出）再重新打开；新任务一定使用新 hooks")
    if shortcut.get("path"):
        print(f"  2. 任意界面按 {shortcut['hotkey']}（或 interject popup）弹出输入框，回车写入即退出")
    elif info["widget_ok"]:
        print(f"  2. 弹窗未创建，可用 CLI 或 pythonw \"{app_dir() / 'widget' / 'hotkey_popup.pyw'}\"")
    else:
        print(f"  2. CLI: \"{info['hook_python']}\" \"{app_dir() / 'bin' / 'interject.py'}\" add \"...\"")
    print(f"  3. 状态: python \"{app_dir() / 'bin' / 'interject.py'}\" status")
    print(f"  4. 验证: 新开任务跑一个会用工具的任务，看 {data_root() / 'events.log'} 是否出现 hook.fired")
    log_line({"event": "install.ok", "version": VERSION, "changed": res["changed"], "backup": res["backup"],
              "hook_python": info["hook_python"], "widget_pythonw": info["widget_pythonw"],
              "widget_ok": info["widget_ok"], "shortcut": shortcut.get("path"),
              "hotkey": shortcut.get("hotkey"), "notes": notes})
    return 0


if __name__ == "__main__":
    sys.exit(main())
