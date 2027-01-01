#!/usr/bin/env python
"""Install the interrupt adapter for WorkBuddy desktop.

    python install.py [--hotkey ctrl+alt+j]

Idempotent. What it does:
  1. copies the runtime (interject_core package, glue core.py, hook, CLI, and
     on Windows the popup + hotkey daemon) to ~/.workbuddy/interrupt/app/ and
     creates the data files there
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

Data dir: ~/.workbuddy/interrupt. The INTERJECT_HOME env var overrides it
globally (shared with other hosts); the Trae adapter defaults to
~/.trae/interrupt instead.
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

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))
from adapters.workbuddy import core as _core  # noqa: E402
from interject_core import hookconfig as _hc  # noqa: E402
from interject_core import runtime as _rt  # noqa: E402

MARKER = _hc.MARKER
DAEMON_MARKER = _hc.DAEMON_MARKER
HOOK_EVENTS = _hc.HOOK_EVENTS
HOOK_TIMEOUT_S = _hc.HOOK_TIMEOUT_S
SESSION_HOOK_TIMEOUT_S = _hc.SESSION_HOOK_TIMEOUT_S
DEFAULT_HOTKEY = _hc.DEFAULT_HOTKEY
VERSION = "1.3.0"
SHORTCUT_NAME = "Interject 插话.lnk"
LEGACY_TASK_NAME = "InterjectWidget"
CREATE_NO_WINDOW = 0x08000000

# WorkBuddy-specific: the hotkey daemon only fires while WorkBuddy is foreground.
FOREGROUND_PROC = "workbuddy-app"
FOREGROUND_TITLE = "workbuddy"

# re-exported shared helpers (tests and uninstall.py import them from here)
strip_our_hooks = _hc.strip_our_hooks
is_our_hook = _hc.is_our_hook
our_hooks = _hc.our_hooks
merged_hooks = _hc.merged_hooks
_canon = _hc.canon
find_python = _rt.find_python
pythonw_of = _rt.pythonw_of
widget_available = _rt.widget_available
is_windows = _rt.is_windows
render_text = _rt.render_text
_write = _rt.write_text
_copy = _rt.copy_file


def build_shortcut_hotkey(spec: str) -> str:
    return _rt.build_shortcut_hotkey(spec, _core.parse_hotkey)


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


# ------------------------------------------------------------------ hotkey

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


def ensure_foreground_config() -> None:
    """Record the foreground-scope process / title in config.json if missing.

    The hotkey daemon reads these keys (env INTERJECT_FOREGROUND_PROC /
    INTERJECT_FOREGROUND_TITLE override) so the popup only fires in WorkBuddy.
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

def build_hook_command(python_exe, hook_script) -> str:
    """Pure function: the Git Bash command WorkBuddy runs for every turn-boundary hook.

    Both paths are single-quoted, so spaces (e.g. in Windows user profiles) and
    apostrophes survive. Always ends with `exit 0` so a broken hook can never
    block tools.
    """
    py = _rt.sh_quote(_rt.posix_path(python_exe))
    sc = _rt.sh_quote(_rt.posix_path(hook_script))
    return f'P={py}; [ -x "$P" ] || P=python; "$P" -S {sc} 2>/dev/null; exit 0'


def build_session_start_command(python_exe, launcher_script) -> str:
    """Pure function: the Git Bash command WorkBuddy runs on SessionStart."""
    return build_hook_command(python_exe, launcher_script)


build_posix_cli_wrapper = _rt.build_posix_cli_wrapper


# ------------------------------------------------------------------ settings merge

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

def _copy_tree(src: Path, dst: Path) -> None:
    """Copy a package directory recursively, skipping __pycache__."""
    if not src.is_dir():
        raise FileNotFoundError(f"缺少源目录 {src}")
    for p in sorted(src.rglob("*")):
        if p.is_dir():
            continue
        if "__pycache__" in p.parts:
            continue
        _copy(p, dst / p.relative_to(src))


def install_runtime() -> dict:
    r = repo_root()
    repo = r.parent.parent  # repo/adapters/workbuddy -> repo
    app = app_dir()
    py_hook = find_python(need_tk=False) or sys.executable
    py_ui = find_python(need_tk=True) if is_windows() else None
    pyw_ui = pythonw_of(py_ui) if py_ui else None
    widget_ok = widget_available(sys.platform, py_ui)

    files = [
        (r / "core.py", app / "core.py"),
        (r / "hooks" / "interject_hook.py", app / "hooks" / "interject_hook.py"),
        (repo / "bin" / "interject.py", app / "bin" / "interject.py"),
    ]
    if widget_ok:
        files.append((repo / "widget" / "hotkey_popup.pyw", app / "widget" / "hotkey_popup.pyw"))
        files.append((repo / "widget" / "hotkey_daemon.pyw", app / "widget" / "hotkey_daemon.pyw"))
        files.append((repo / "bin" / "start_hotkey_daemon.py", app / "bin" / "start_hotkey_daemon.py"))
    if (r / "README.md").is_file():
        files.append((r / "README.md", app / "README.md"))
    for src, dst in files:
        _copy(src, dst)
    _copy_tree(repo / "interject_core", app / "interject_core")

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
    _rt.create_data_files(data_root(), DEFAULT_HOTKEY)
    ensure_foreground_config()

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
