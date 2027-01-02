"""Shared runtime-install helpers for the interject adapters (stdlib only)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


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


def is_windows() -> bool:
    return sys.platform.startswith("win")


def copy_file(src: Path, dst: Path) -> None:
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


def write_text(path: Path, text: str, newline: str = "\n") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline=newline)
    return str(path)


def build_shortcut_hotkey(spec: str, parse_hotkey) -> str:
    """'ctrl+alt+i' -> 'CTRL+ALT+I'. Pure; validates a hotkey spec for config.json."""
    _mods, vk = parse_hotkey(spec)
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


def posix_path(p) -> str:
    return str(p).replace("\\", "/")


def sh_quote(s: str) -> str:
    """Single-quote one argument for a POSIX shell (Git Bash on Windows)."""
    return "'" + s.replace("'", "'\\''") + "'"


def build_posix_cli_wrapper(python_exe, cli_script) -> str:
    """Pure function: POSIX sh wrapper for the CLI, rendered to app/bin/interject."""
    return f"#!/bin/sh\nexec {sh_quote(posix_path(python_exe))} {sh_quote(posix_path(cli_script))} \"$@\"\n"


def resolve_script(
    filename: str,
    package_dir: Path,
    launcher_dir: Path | None,
    env_var: str,
) -> tuple[Path | None, list[Path]]:
    """Locate a runtime script (e.g. widget/hotkey_daemon.pyw) across install layouts.

    Installs come in several shapes (repo top-level bin/ + widget/, installed app/
    with bin/ widget/ interject_core/ as siblings, widget bundled inside the
    package), so no single relative path is reliable. Probes in order and returns
    the first existing file:
      1. $env_var (explicit override, highest priority),
      2. launcher_dir/../filename and launcher_dir/../../filename,
      3. package_dir/widget/filename and package_dir/../widget/filename,
      4. python exe dir/../filename.
    When none exists, one last glob pass searches the app tree (package_dir's
    parent, two directory levels deep) for filename. Returns (path or None,
    every probed path) so callers can log diagnostics instead of failing silently.
    """
    rel = Path("widget") / filename
    bases: list[Path] = []
    if launcher_dir is not None:
        bases += [launcher_dir.parent, launcher_dir.parent.parent]
    bases += [package_dir, package_dir.parent, Path(sys.executable).parent.parent]
    probed: list[Path] = []
    override = os.environ.get(env_var, "").strip()
    if override:
        p = Path(override)
        probed.append(p)
        if p.is_file():
            return p, probed
    for b in bases:
        p = b / rel
        if p in probed:
            continue
        probed.append(p)
        if p.is_file():
            return p, probed
    root = package_dir.parent
    for pat in ("widget/" + filename, "*/widget/" + filename, "*/*/widget/" + filename):
        for hit in sorted(root.glob(pat)):
            if hit.is_file():
                probed.append(hit)
                return hit, probed
    return None, probed


def create_data_files(data_root: Path, default_hotkey: str) -> None:
    """Create the inbox / cursor / config data files; never overwrite existing ones."""
    data_root.mkdir(parents=True, exist_ok=True)
    for name, content in (("inbox.jsonl", ""), ("events.log", ""),
                          ("cursor.json", json.dumps({"version": 1, "voided": [], "deleted": [], "sessions": {}},
                                                     ensure_ascii=False, indent=1))):
        p = data_root / name
        if not p.exists():
            p.write_text(content, encoding="utf-8", newline="\n")
    cfg = data_root / "config.json"
    if not cfg.exists():
        cfg.write_text(json.dumps({"hotkey": default_hotkey}, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8", newline="\n")
