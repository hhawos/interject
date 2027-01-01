#!/usr/bin/env python
"""interject - CLI for the breakin skill.

Usage:
  interject add "文本"        写入一条插话（也可以 echo 文本 | interject add）
  interject popup             打开一次性插话窗口（仅 Windows；daemon 待命时不重复弹窗）
  interject stop              关掉当前开着的一次性插话窗口（幂等）
  interject daemon start|stop|status   管理随 WorkBuddy 启动的驻留热键守护
  interject list              列出收件箱与待消费状态
  interject clear             清空所有待消费插话（历史保留为已作废）
  interject status            待消费数、热键配置、daemon 与弹窗进程、events.log 尾部
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # installed app dir -> glue core.py

try:
    import core  # noqa: E402  (installed app dir or adapter dir glue)
except ImportError:  # repo source layout: fall back to the shared core
    from interject_core import core  # type: ignore  # noqa: E402

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000


def _out(text: str = "") -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("gbk", errors="replace").decode("gbk"))


def _setup_stdout() -> None:
    try:
        if not sys.stdout.isatty():
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def pending_all(sid: str | None = None) -> list[dict]:
    return core.pending_all(sid=sid)


def cmd_add(args: list[str]) -> int:
    text = " ".join(args).strip()
    if not text:
        if not sys.stdin.isatty():
            try:
                text = sys.stdin.read().strip()
            except Exception:
                text = ""
    if not text:
        _out("用法: interject add \"要插话的内容\"")
        return 2
    sid = core.current_session_id()
    entry = core.add_interjection(text, source="cli", sid=sid)
    n = len(pending_all(sid))
    _out(f"已写入插话 id={entry['id']} 当前待消费 {n} 条")
    return 0


def popup_script() -> Path:
    return Path(__file__).resolve().parents[1] / "widget" / "hotkey_popup.pyw"


def popup_python() -> str:
    """pythonw.exe next to the running interpreter, so launching leaves no console."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        return str(exe)
    w = exe.with_name("pythonw.exe")
    if w.is_file():
        return str(w)
    return shutil.which("pythonw") or str(exe)


def launch_popup() -> subprocess.Popen:
    """Start the popup detached: the caller returns at once and nothing stays attached to it."""
    script = popup_script()
    if not script.is_file():
        raise FileNotFoundError(f"缺少 {script}（请重跑 install.py）")
    flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    return subprocess.Popen(
        [popup_python(), str(script)],
        creationflags=flags,
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def cmd_popup(_args: list[str], platform_name: str | None = None) -> int:
    plat = platform_name or sys.platform
    if not plat.startswith("win"):
        _out("interject popup 仅支持 Windows；其他平台请用: interject add \"要插话的内容\"")
        return 3
    if core.popup_running():
        if core.daemon_running():
            _out("热键守护已待命，弹窗已预热（不会重复弹窗；按 Ctrl+Alt+I 唤出）")
        else:
            _out("插话窗口已经打开（不会重复启动）")
        return 0
    try:
        p = launch_popup()
    except Exception as e:  # noqa: BLE001
        _out(f"启动插话窗口失败: {type(e).__name__}: {e}")
        return 1
    core.log_event({"event": "cli.popup", "pid": p.pid})
    _out(f"已打开插话窗口 pid={p.pid}（回车发送后窗口自行退出）")
    return 0


def cmd_daemon(args: list[str], platform_name: str | None = None) -> int:
    """Manage the resident WorkBuddy-scoped hotkey daemon."""
    sub = (args[0] if args else "status").lower()
    plat = platform_name or sys.platform
    if sub == "status":
        pid = core.live_pid(core.DAEMON_PID)
        running = core.daemon_running()
        cfg = core.load_config()
        _out(f"热键守护: {'运行中' if running else '未运行'}" + (f" pid={pid}" if pid else ""))
        _out(f"热键: {cfg['hotkey']}（仅 WorkBuddy 前台生效）")
        return 0
    if sub == "stop":
        killed = core.stop_daemon()
        _out("已停止热键守护 pid=" + ", ".join(str(x) for x in killed) if killed else "热键守护未运行")
        return 0
    if sub == "start":
        if not plat.startswith("win"):
            _out("热键守护仅支持 Windows；其他平台请用 interject add \"...\"")
            return 3
        if core.daemon_running():
            _out(f"热键守护已待命 pid={core.live_pid(core.DAEMON_PID)}")
            return 0
        launcher = Path(__file__).resolve().with_name("start_hotkey_daemon.py")
        if not launcher.is_file():
            _out(f"缺少 {launcher}（请重跑 install.py）")
            return 1
        r = subprocess.run([sys.executable, str(launcher)], capture_output=True, timeout=10)
        if r.returncode != 0 or not core.daemon_running():
            _out("热键守护启动失败，可查看 widget.log；CLI 仍可用")
            return 1
        _out(f"热键守护已待命 pid={core.live_pid(core.DAEMON_PID)}")
        return 0
    _out("用法: interject daemon start|stop|status")
    return 2


def cmd_stop(_args: list[str]) -> int:
    killed = core.stop_popup()
    if killed:
        _out("已关闭插话窗口 pid=" + ", ".join(str(x) for x in killed))
    else:
        _out("没有正在运行的插话窗口")
    return 0


def cmd_list(_args: list[str]) -> int:
    st = core.load_state()
    inbox = core.load_inbox()
    voided = core.voided_set(st)
    deleted = set(st.get("deleted", []))
    consumed_any: set[str] = set()
    for rec in st.get("sessions", {}).values():
        consumed_any.update(rec.get("consumed", []))
    if not inbox:
        _out("收件箱为空")
        return 0
    _out(f"收件箱 {len(inbox)} 条（最多保留 {core.MAX_INBOX} 条）:")
    for m in inbox:
        if m["id"] in deleted:
            state = "deleted"
        elif m["id"] in voided:
            state = "voided"
        elif m["id"] in consumed_any:
            state = "consumed"
        else:
            state = "PENDING"
        when = core.now_iso(m["ts"])
        text = m["text"].replace("\n", " ")
        if len(text) > 80:
            text = text[:80] + "…"
        _out(f"  [{state:8}] {when} {m['id']} ({m['source']}) {text}")
    _out(f"待消费合计: {len(pending_all())} 条")
    return 0


def cmd_clear(_args: list[str]) -> int:
    ids = core.void_pending()
    core.log_event({"event": "cli.clear", "count": len(ids)})
    _out(f"已清空 {len(ids)} 条待消费插话（历史保留，标记为已作废）")
    return 0


def _tail_widget_log(n: int = 3) -> list[str]:
    try:
        lines = (core.data_dir() / "widget.log").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [ln for ln in lines if ln.strip()][-n:]


def cmd_status(_args: list[str]) -> int:
    d = core.data_dir()
    st = core.load_state()
    inbox = core.load_inbox()
    pend = pending_all()
    cfg = core.load_config()
    _out(f"数据目录: {d}")
    _out(f"收件箱: {len(inbox)} 条；待消费: {len(pend)} 条")
    # 每个会话剩余的 pending（未消费且未作废）
    sessions = st.get("sessions", {})
    if sessions:
        for sid, rec in sorted(sessions.items(), key=lambda kv: kv[1].get("updated", 0), reverse=True)[:5]:
            mine = [m for m in pref(sid, st, inbox)]
            _out(f"  会话 {sid}: 已消费 {len(rec.get('consumed', []))} 条，未消费 {len(mine)} 条")
    running = core.popup_running()
    pid = core.live_pid(core.WIDGET_PID)
    daemon = core.daemon_running()
    dpid = core.live_pid(core.DAEMON_PID)
    _out(f"热键: {cfg['hotkey']}（仅 WorkBuddy 前台生效，改 config.json 后重跑 install.py 或重启会话）")
    _out(f"热键守护: {'运行中' if daemon else '未运行'}" + (f" pid={dpid}" if dpid else ""))
    if running:
        _out(f"插话窗口: 已预热/运行中 pid={pid or '未知'}")
    else:
        _out("插话窗口: 未运行（interject popup 或按热键打开）")
    wtail = _tail_widget_log(3)
    if wtail:
        _out(f"widget.log 尾部 {len(wtail)} 行:")
        for ln in wtail:
            _out("  " + (ln if len(ln) <= 160 else ln[:160] + "…"))
    tail = core.read_events(10)
    _out(f"events.log 尾部 {len(tail)} 行:")
    for ev in tail:
        bits = [str(ev.get("ts", "")), str(ev.get("event", ""))]
        for k in ("hook_event", "outcome", "count", "tool", "source", "id", "error", "message"):
            if k in ev and ev[k] not in (None, ""):
                v = str(ev[k])
                if len(v) > 60:
                    v = v[:60] + "…"
                bits.append(f"{k}={v}")
        _out("  " + " ".join(bits))
    return 0


def pref(sid: str, st: dict, inbox: list[dict]) -> list[dict]:
    return core.pending_for(st, sid, inbox)


USAGE = """interject - 给正在运行的 agent 插话

  interject add "文本"          写入一条插话
  interject popup               打开一次性插话窗口（仅 Windows；无参数时默认走这条）
  interject stop                关掉当前开着的一次性插话窗口
  interject daemon start|stop|status   管理驻留热键守护
  interject list                列出收件箱与状态
  interject clear               清空待消费插话
  interject status              待消费数 / 热键 / 守护与弹窗进程 / events.log 尾部

选项（放在子命令之前）：
  --home 目录                   覆盖数据目录（等价于 INTERJECT_HOME；给无默认目录的
                                宿主用，例如 dsh：interject --home ~/.dsh/interrupt add "…"）
"""


def _split_home(argv: list[str]) -> tuple[str | None, list[str], int]:
    """Extract --home DIR / --home=DIR before the subcommand. Returns (home, rest, exit_code)."""
    home: str | None = None
    rest: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-h", "--help", "help") or not a.startswith("--"):
            rest.extend(argv[i:])  # subcommand (or help) and everything after: untouched
            break
        if a == "--home":
            if i + 1 >= len(argv):
                _out("--home 需要一个目录参数")
                return None, [], 2
            home = argv[i + 1]
            i += 2
            continue
        if a.startswith("--home="):
            home = a[len("--home="):]
            i += 1
            continue
        rest.append(a)  # unknown option: keep it, let main() reject it
        i += 1
    return home, rest, 0


def main(argv: list[str]) -> int:
    _setup_stdout()
    args = argv[1:]
    home, rest, code = _split_home(args)
    if code:
        return code
    if home:
        os.environ["INTERJECT_HOME"] = home
    if not rest:
        return cmd_popup([])
    if rest[0] in ("-h", "--help", "help"):
        _out(USAGE)
        return 0
    cmd, sub = rest[0], rest[1:]
    if cmd == "add":
        return cmd_add(sub)
    if cmd == "popup":
        return cmd_popup(sub)
    if cmd == "stop":
        return cmd_stop(sub)
    if cmd == "daemon":
        return cmd_daemon(sub)
    if cmd == "list":
        return cmd_list(sub)
    if cmd == "clear":
        return cmd_clear(sub)
    if cmd == "status":
        return cmd_status(sub)
    _out(f"未知命令: {cmd}\n")
    _out(USAGE)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except KeyboardInterrupt:
        sys.exit(130)
