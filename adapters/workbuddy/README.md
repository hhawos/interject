# WorkBuddy 适配器

把 interject 接到 WorkBuddy 桌面端：用 `~/.workbuddy/settings.json` 的 `hooks` 字段在回合边界投递插话，并把 `skills/breakin/SKILL.md` 安装成 WorkBuddy 技能（`~/.workbuddy/skills/breakin/SKILL.md`）。

实测环境：WorkBuddy 桌面版 5.13.2（Windows）。更早版本或别的平台没验证过，见文末「限制」。

## 入口与时机

WorkBuddy 桌面端在 agent 回合进行中（聊天期间）会禁用一切斜杠命令：此时发 `/breakin` 会弹 toast「聊天期间无法使用 Breakin」，消息不提交、`UserPromptSubmit` hook 不触发——这是 UI 层规则，hooks 绕不过。按时机选入口：

| 时机 | 可用入口 |
| --- | --- |
| 回合进行中 | `Ctrl+Alt+I` 热键弹窗（预热守护约 30ms 弹出，插话在下一个工具边界 deny 注入）；CLI `interject add` |
| 空闲 | 对话框 `/breakin 文本`（排队：block 不进模型，下一回合第一个工具边界送达）；CLI `interject add` |
| 管理队列 | `/breakin list` / `/breakin clear`；`interject list` / `interject clear` |
| 任何时机 | CLI：`interject add / popup / list / clear / status` |

各入口细节见下文「对话框命令 `/breakin`」「热键守护与预热弹窗」「CLI」三节。

## 目录

```
adapters/workbuddy/
  install.py                 幂等安装：拷贝运行时、装 skill、合并 settings.json hooks、删旧 .lnk、清旧残留
  uninstall.py               卸载：移除 hooks / skill / 运行时 / 旧残留，停守护（--purge 连数据一起删）
  core.py                    收件箱、游标、事件日志、pid 与守护/弹窗单实例互斥（共用）
  hooks/interject_hook.py    单进程 hook：按 stdin 的 hook_event_name 分发
  bin/interject.py           CLI 实现（add / popup / stop / daemon / list / clear / status）
  bin/start_hotkey_daemon.py SessionStart 极简启动器（幂等，已在跑时 <0.2s 返回）
  widget/hotkey_popup.pyw    可复用弹窗 UI（PopupUI）与一次性弹窗入口
  widget/hotkey_daemon.pyw   驻留热键守护：预热弹窗 + RegisterHotKey + 前台范围判定
  templates/                 interject.cmd / start_widget.vbs（仅 Windows 使用）
  tests/test_hook.py         hook、CLI、settings 合并的单元测试
  tests/test_install.py      可移植层单测：hook 命令构造、路径解析、平台降级、热键解析
  tests/test_popup.py        弹窗单测：inbox 写入、空输入、pid 文件、单实例互斥、平台分支、真实进程
  tests/test_popup_list.py   弹窗列表单测：状态分类 / 删除线、最近 N 条、幂等删除、Tk 渲染与按钮回调
  tests/test_daemon.py       守护单测：前台范围、预热复用、Enter 后存活、单实例、启动器幂等、平台降级
```

安装后的布局（`~/.workbuddy/interrupt/`，可用 `INTERJECT_HOME` 覆盖）：

```
~/.workbuddy/interrupt/
  app/  core.py  hooks/interject_hook.py  bin/interject.py  bin/interject.cmd
        bin/start_hotkey_daemon.py  widget/hotkey_popup.pyw  widget/hotkey_daemon.pyw
        widget/start_widget.vbs  README.md
  inbox.jsonl   插话收件箱（追加写，每行带归属 sid）
  cursor.json   每会话已消费 id + 全局作废 id + 手动删除 id
  config.json   {"hotkey": "ctrl+alt+i"}
  events.log    hook / CLI 事件日志（hook.fired 为主）
  widget.log    守护与弹窗日志（ready / pressed / shown / submit / hide / ignore）
  daemon.pid    热键守护进程号（守护存活期间存在）
  widget.pid    弹窗或守护进程号（弹窗/守护存活期间存在）
~/.workbuddy/skills/breakin/SKILL.md   模型侧「插话协议」
```

## 安装

在仓库根目录执行：

```bash
python adapters/workbuddy/install.py                  # 写入 5 条 hooks + skill + 运行时 + 起热键守护 + 删旧 .lnk + 清旧残留
python adapters/workbuddy/install.py --hotkey ctrl+alt+j   # 换热键（写回 config.json 并重启守护）
```

- `install.py` 先把 `~/.workbuddy/settings.json` 备份为 `settings.json.bak-interrupt-<时间戳>`，再合并 5 条 hooks（4 条边界 hook + `SessionStart` 守护启动器），只动 `hooks` 这一个键；写失败或写后 JSON 复验失败会回滚到原始字节。重复执行不会重复追加，也不会重复备份（内容已一致时直接跳过并打印「已是最新」）。
- **随 WorkBuddy 会话启动即待命，无系统开机自启。** 热键守护是一个独立 `pythonw` 轻量进程，由 `SessionStart` hook 拉起（不是后台任务工具，不显示在侧边栏）。`--autostart` / `--no-autostart` 已废弃，只为兼容旧脚本保留：接受参数但只打印一行废弃提示，照常做旧残留清理。
- 每次安装都会删除旧开始菜单 `Interject 插话.lnk`（避免与守护争抢 `Ctrl+Alt+I`），并清理旧版残留（幂等）：`Startup\Interrupt Hotkey.vbs`、计划任务 `InterjectWidget`（存在才删）、正在跑的一次性弹窗进程（按 `widget.pid` 与命令行匹配，不杀守护）。
- 数据目录与 hook、CLI、弹窗、守护共用同一套解析：默认 `~/.workbuddy/interrupt`，设了 `INTERJECT_HOME` 就用它。
- WorkBuddy 在进程启动时读取 `settings.json`，所以装完建议完全退出 WorkBuddy（托盘退出）再重新打开；新会话触发 `SessionStart` 后守护立即待命。如果退出时 WorkBuddy 把 `settings.json` 覆盖回去，重跑一次 `install.py`。
- 安装器不会往仓库里写任何生成文件；所有渲染产物（`interject.cmd`、`start_widget.vbs`）都在 `~/.workbuddy/interrupt/app/` 下。

### 运行时解释器怎么选

hook 命令里写的是安装时选中的解释器绝对路径，按顺序找：

1. 环境变量 `INTERJECT_PYTHON`（手动指定，优先级最高）
2. 运行 `install.py` 的 `sys.executable`
3. PATH 上的 `python3` / `python`

hook 只用标准库（在 3.13 上测试，按语法应兼容 Python 3.9+）。

热键弹窗额外要求解释器能 `import tkinter`（找不到就跳过弹窗，见下）。在 Windows 上装好、给 WorkBuddy 用的 python 若没有 tkinter（部分打包版就是这样），在 PATH 里放一个带 tkinter 的 python，或把 `INTERJECT_PYTHON` 指向它，再运行安装器。用哪个解释器跑 `install.py` 决定了 hook 与弹窗用哪个 python：想让弹窗可用，就用带 tkinter 的那个 python 跑安装器。

写完 settings 后，hook 命令长这样（Git Bash，单引号转义，路径含空格也安全）：

```
P='C:/Program Files/Python312/python.exe'; [ -x "$P" ] || P=python; "$P" -S 'C:/Users/<你>/.workbuddy/interrupt/app/hooks/interject_hook.py' 2>/dev/null; exit 0
```

`SessionStart` 命令则调用极简启动器：

```
P='C:/Program Files/Python312/python.exe'; [ -x "$P" ] || P=python; "$P" -S 'C:/Users/<你>/.workbuddy/interrupt/app/bin/start_hotkey_daemon.py' 2>/dev/null; exit 0
```

## 平台行为

| 平台 | hooks + CLI | 热键守护 + 弹窗 | 开始菜单快捷方式 |
| --- | --- | --- | --- |
| Windows + 带 tkinter 的 python | 可用 | 可用（预热弹窗 + 轻量驻留守护，仅 WorkBuddy 前台生效） | 删除旧 `.lnk`（不再占用热键） |
| Windows，没有 tkinter | 可用 | 不可用，安装器打印提示并降级为纯 CLI | 删除旧 `.lnk` |
| macOS / Linux | 可用（生成 POSIX 可执行包装器 `app/bin/interject`） | 不提供（`hotkey_daemon.pyw` / `hotkey_popup.pyw` 直接退出并提示，`interject daemon` / `popup` 返回非 0） | 无 |

降级不会让安装失败：热键守护只是可选入口，CLI 与 hooks 仍然完整工作。

hook 引擎在 Windows 上用 Git Bash 执行命令（`bash.exe -c "<command>"`），macOS / Linux 假定同样走 POSIX shell。如果宿主版本改用别的 shell，请按 `install.py` 的 `build_hook_command` 调整后重跑。

## 热键守护与预热弹窗（仅 Windows）：随 WorkBuddy 启动即待命

```
WorkBuddy SessionStart
  → bin/start_hotkey_daemon.py（<0.2s 返回；已在跑则直接退出 0）
  → pythonw widget/hotkey_daemon.pyw（DETACHED_PROCESS，无黑框）
       抢 daemon 与 popup 两个命名互斥量 → 写 daemon.pid / widget.pid
       → 一次性建隐藏 Tk root 与可复用 PopupUI → 记 hotkey.daemon.ready
       → 独立线程 RegisterHotKey(None, 1, MOD_CTRL|MOD_ALT, VK_I) + GetMessageW
            收到热键 → 前台判定：进程名 WorkBuddy-app（忽略大小写）或标题含 WorkBuddy
              非 WorkBuddy → 记 hotkey.ignored，忽略（不弹、不抢别的软件）
              WorkBuddy   → 记 hotkey.pressed → root.after(0, ui.show) → 记 popup.shown
        上方：当前会话最近 7 条插话列表 [来源|状态] 时间 摘要（已消费 / 历史已作废加删除线并灰显）
        点正文（待消费 / 已消费 / 已作废均支持）：从 inbox 原始条目取完整原文回填下方输入框，聚焦并全选
                → 仅待消费行把原 id 写进 cursor.json 的 deleted 与 voided、记 popup.recycle(removed=true)
                  与 popup.delete 并刷新列表移除该行；已消费 / 已作废行只回填，记 removed=false，行保留划掉
        右侧 ×：任何状态都把 id 写进 deleted 与 voided 并从列表移除该条，不动输入框，记 popup.delete 与 popup.delete.click
        下方：原输入框（显示当前会话「待消费 N 条」）
        Enter → core.add_interjection(text, source="hotkey", sid=当前会话) 写入 inbox.jsonl
                → ui.hide() 隐藏弹窗、刷新列表、守护继续待命
        Esc   → ui.hide() 隐藏，守护继续待命
```

- 前台判定见 `hotkey_daemon.is_workbuddy_foreground()`：由 `GetForegroundWindow` → `GetWindowThreadProcessId` → `core.process_image()` 取进程名，等于 `WorkBuddy-app`（大小写不敏感）或窗口标题含 `WorkBuddy` 才放行。这样热键只在 WorkBuddy 内使用，其它软件前台时完全忽略。
- 预热：`PopupUI` 在 `hotkey_popup.pyw` 里定义，守护与一次性弹窗共用同一实现（无重复 UI 代码）。`widget.log` 的 `hotkey.pressed` 与 `popup.shown` 都带 `ts_epoch`，可直接算热键延迟。
- 列表数据来源：`inbox.jsonl` + `cursor.json`，按会话隔离，新对话不显示旧对话历史。当前会话只认 `events.log` 最近一条带 `session_id` 且距今不超过 120 秒的事件，否则留空未归属，由下一次 hook 首次看到时认领。列表只显示归属当前会话或未归属的条目，排除 `deleted`；状态分类 `voided > consumed > pending`，已消费与历史已作废条目加删除线并灰显。三种状态的正文 Label 都可点击（hand2 光标、悬停高亮与提示「点击回填到输入框 · × 删除」），点击后取 `inbox.jsonl` 对应 id 的完整原文（不是截断摘要）填入输入框、聚焦并全选，记 `popup.recycle`（带 `status` 与 `removed`）：仅 `pending` 调用 `delete_entry` 写 `deleted` 和 `voided`（`core.FileLock` + `core.save_state` 原子写）并刷新列表移除该行，`consumed` / `voided` 不调用 `delete_entry`、`cursor.json` 不变、已划掉的行继续留着。点 `×` 则在任何状态调用 `delete_entry`，不碰输入框，该行立即消失。`inbox.jsonl` 历史保留，删除幂等，hook 不再注入已删原 id；回填后按 `Enter` 写入一条带新 id 的新插话，原 id 不会复活。缺 tkinter 或列表 UI 创建失败时降级为只有输入框，不卡死。
- 单实例：`Local\interject_daemon_<数据目录哈希>` 与 `Local\interject_popup_<数据目录哈希>` 两个命名互斥量。第二个守护写 `hotkey.daemon.already_running` 后退出 0；一次性弹窗撞上守护时写 `popup.already_running` 并尝试置前，不会双开。退出时清理 `daemon.pid` / `widget.pid`；stale pid 不阻塞下次启动。
- `interject popup`：脱离当前 shell 起一次弹窗（仅 Windows；daemon 待命时提示「弹窗已预热」并返回 0，不重复弹窗）。
- `interject stop`：只结束一次性弹窗，不动守护；`interject daemon stop` 停守护；`interject daemon status` 看守护 pid 与热键。
- 改热键：`python install.py --hotkey ctrl+alt+j`（写回 `config.json` 并重启守护），或编辑 `~/.workbuddy/interrupt/config.json` 的 `"hotkey"` 后重跑 `install.py`；也支持 `INTERJECT_HOTKEY` 环境变量覆盖。支持 `CTRL` / `ALT` / `SHIFT` + 字母 / 数字 / F1–F12，至少需要一个 CTRL 或 ALT；不合法时安装器报错退出。
- 无系统开机自启：没有 Startup 项、没有计划任务、没有后台服务；守护随 WorkBuddy 会话启动，不显示在 WorkBuddy 侧边栏。热键被别的程序占用时看 `widget.log` 的 `hotkey.daemon.register_failed`，用 `interject popup` / `interject add` 兜底。
- 手动起一次弹窗仍可用：`wscript "%USERPROFILE%\.workbuddy\interrupt\app\widget\start_widget.vbs"`。

## CLI

```bat
rem Windows
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" add "别改测试文件，只改源码"
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" popup
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" stop
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" daemon start
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" daemon stop
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" daemon status
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" list
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" clear
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" status
```

```sh
# macOS / Linux
~/.workbuddy/interrupt/app/bin/interject add "别改测试文件，只改源码"
~/.workbuddy/interrupt/app/bin/interject status
```

任何平台都可以直接跑 `python ~/.workbuddy/interrupt/app/bin/interject.py <命令>`。

- `add`：写入一条（source=cli，活跃会话内带 `sid`，空闲时留空待 hook 认领）；不带参数时读 stdin（`echo 文本 | interject add`）。
- `popup`：起一次弹窗后立即返回（仅 Windows；无参数运行 `interject` 时默认走这条；daemon 待命时不重复弹窗）。非 Windows 明确报「仅 Windows」并返回非 0。
- `stop`：关掉当前开着的一次性弹窗，幂等，不动守护。
- `daemon start|stop|status`：手动拉起 / 停止驻留热键守护 / 看守护 pid 与热键（仅 Windows）。
- `list`：每条标 `PENDING` / `consumed` / `voided` / `deleted`，末尾给当前会话待消费合计。
- `clear`：把当前会话可认领的待消费插话标为作废（历史保留）。
- `status`：当前会话待消费数、每会话未消费数、热键配置、守护与弹窗是否在跑（互斥量 + pid）、`widget.log` 尾部 3 行、`events.log` 最后 10 行。

## 对话框命令 `/breakin`

> 曾用名 `/interrupt`，已让位给宿主自己的同名命令，hook 对 `/interrupt` 开头的 prompt 一律不拦、按普通 prompt 处理。

在 WorkBuddy 对话框直接发送 `/breakin 别用方案B，改走A`，不用切窗口按热键：

| 输入 | 结果（`UserPromptSubmit` hook 输出） | 是否进模型 |
| --- | --- | --- |
| `/breakin 内容` | 写一条插话（`source="slash"`）进 `inbox.jsonl`；`{"decision":"block","reason":"已写入插话（id=…）…"}` | 否，整条 prompt 被拦下 |
| `/breakin`（空，或只有空白） | `{"decision":"block","reason":"插话待消费 N 条。\n用法…"}` | 否 |
| `/breakin list` | `block`，reason 列出待消费条目与 id | 否 |
| `/breakin clear` | `block`，把当前会话可认领的待消费作废，reason 报清掉几条 | 否 |
| 其它任意 prompt | 无输出（记 `outcome=kept`，pending 原样保留） | 是，正常对话 |

- 写插话**不会**作废已有待消费插话（用户不是在发新消息）；之后下一个边界（`PreToolUse` / `PostToolUse` / `Stop`）照常投递，注入文本里 `source="slash"`。
- 内容两端成对的引号（`"…"`、`'…'`、`“…”`）会去掉；引号包起来的 `"list"` / `"clear"` 当正文，不当子命令。支持多行。`/breakinx`、`/breakin-other`、句中出现 `/breakin` 都按普通 prompt 处理。
- 拦截协议出处：WorkBuddy 5.13.2 `resources/app.asar.unpacked/cli/dist/codebuddy-lite-wb.mjs` 的 `parseHookOutput`（`"block"===t.decision` → `allowed=false, blocking=true, message=t.reason`）与 `executeUserPromptSubmitHooks`（`!c.allowed` 抛 `UserPromptSubmit` 阻断，引擎记一条 `hookStatus:"blocked"` 消息到会话并当作正常结束，不调模型）。
- 同名技能：已安装的 `breakin` 技能与命令同名。实测引擎（`handleSkillSlashCommand`）会先把 `/breakin 内容` 展开成「技能正文 + `<command-message>breakin</command-message> <command-name>/breakin</command-name> <command-args>内容</command-args>`」再触发 `UserPromptSubmit`。hook 同时认原始形态和展开形态：只要 prompt 里有 `<command-name>/breakin</command-name>`，就取 `<command-args>` 作为内容并 `block` 整条，技能正文不会进模型。`events.log` 里该字段记为 `form=skill`（原始形态 `form=raw`）。
- 已知限制（如实）：hook 端协议与输出已在包内代码核实、并用管道实测；桌面端「回合运行中输入框能否发送」取决于 WorkBuddy UI（有的版本运行中会把消息排队到回合结束才提交），那一步没有自动化端到端验证。如果发送被排队，`/breakin` 会在排队消息真正提交时才写收件箱（那时本回合多半已结束），此时改用热键 / `interject add`。

## Hook 行为（`~/.workbuddy/settings.json` → `hooks`）

| 事件 | matcher | 有待消费插话时 | 游标 |
| --- | --- | --- | --- |
| `PreToolUse` | `*` | `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"<插话全文+指令>"}}` | 前移 |
| `PostToolUse` | `*` | `{"hookSpecificOutput":{"hookEventName":"PostToolUse","additionalContext":"<插话全文+指令>"}}` | 前移 |
| `Stop` | 无 | `{"decision":"block","reason":"<插话全文+指令>"}` | 前移 |
| `UserPromptSubmit` | 无 | prompt 是 `/breakin …`（原始或技能展开形态）→ `{"decision":"block","reason":"…"}`，按子命令写收件箱 / 报状态 / 列表 / 清空；否则无输出，记 `outcome=kept` 或 `none` 并带上 pending 条数，**绝不作废** | 不移动 |
| `SessionStart` | 无 | 无输出；由 `start_hotkey_daemon.py` 幂等拉起热键守护 | 不移动 |

- 无插话时：无输出、退出码 0。
- 注入文本形如 `<user-interjection ts="2026-01-01T12:00:00+08:00" source="hotkey">用户在你执行 Edit 之前插话（最高优先级，立即照做）：别改测试文件</user-interjection>` 后跟一句明确指令；多条按时间升序各包一层。
- 插话按会话隔离：写入时带 `sid`，归属由 `owner_session(entry, st)` 判定（`sid` 优先，旧数据看哪个会话消费过，再无则未归属）。`pending_for` / `pending_all` / `void_pending` 只作用于归属当前会话或未归属的条目；`void_pending` 现在仅在显式 clear 时调用，新对话与普通消息不会清掉队列。未归属条目由第一次看到它的 hook 认领并写回 `sid`。并发写用 `state.lock` 锁文件，游标用临时文件 + `os.replace` 原子替换。
- 子代理事件（`agent_type` 不在主会话名单里；默认名单 `cli` / `default` / `main` / `workbuddy` / `codebuddy` / `codebuddy-code` / `primary`）跳过注入且不消费游标，避免后台子代理把插话吞掉。给主会话换了自定义 agent 名时，在 `config.json` 加 `"main_agent_types": ["你的名字", "cli"]`。
- 任何异常（坏 JSON、缺字段、core 缺失、写盘失败）只记 `hook.error`，退出码 0 且无输出；命令尾部固定 `exit 0`，python 路径失效时退回 PATH 里的 `python`。

协议细节、生命周期与取舍见 [`docs/DESIGN.md`](../../docs/DESIGN.md)。

## 数据文件

- `events.log` 里每次 hook 调用一行 `hook.fired`：`hook_event`、`session_id`、`tool`、`outcome`（`deny` / `inject` / `block` / `kept` / `none` / `skip_subagent` / `slash_add` / `slash_status` / `slash_list` / `slash_clear`）、`count`、`ids`（`/breakin` 写插话时 `form` 为 `raw` 或 `skill`）。>512 KB 轮转为 `events.log.1`。
- `widget.log`：守护事件 `hotkey.daemon.start`、`hotkey.daemon.ready`、`hotkey.daemon.already_running`、`hotkey.daemon.register_failed`、`hotkey.daemon.launcher.*`、`hotkey.pressed`、`hotkey.ignored`、`popup.shown`、`popup.hide`、`hotkey.daemon.exit`；弹窗事件 `popup.start`、`popup.ui.init`、`popup.list.init`、`popup.list.render`、`popup.delete`（含 `added`）、`popup.delete.click`（含 `added`）、`popup.recycle`（含 `id`、`status`、`chars`、`removed`）、`popup.submit`、`popup.cancel`、`popup.exit`（含 `reason`）、`popup.already_running`、`popup.tk.missing`。守护/弹窗存活期间存在 `daemon.pid` 与 `widget.pid`。
- `install.log`：每次安装 / 卸载结果。

## 自己验证

1. 单元测试（仓库根目录）：`python -m unittest discover -s adapters/workbuddy/tests -v`。全部用临时目录，不碰真实数据。
2. 装好后看 settings：`~/.workbuddy/settings.json` 的 `hooks.PreToolUse[].hooks[].command` 含 `interject_hook.py`，`hooks.SessionStart[].hooks[].command` 含 `start_hotkey_daemon.py`。
3. 重启 WorkBuddy，新会话触发 `SessionStart`，`widget.log` 出现 `hotkey.daemon.ready`；新开一个任务让它至少调用一次工具（例如「用 Bash 跑 `echo hi`」）。
4. 打开 `~/.workbuddy/interrupt/events.log`，应看到 `{"event": "hook.fired", "hook_event": "PreToolUse", ..., "outcome": "none"}`，说明 hook 已被引擎调用。
5. 在 WorkBuddy 前台按 `Ctrl+Alt+I` 输入一句明显改变方向的话（例如「停，改用一个 Python 脚本重新做」），或 `interject add "..."`；`widget.log` 记 `hotkey.pressed` → `popup.shown`，下一条 `hook.fired` 的 `outcome` 应为 `deny`（工具前）或 `block`（收尾时），模型回复中应出现一句话复述新方向。Enter 后守护仍存活（`interject daemon status`）。
6. 对话框命令：直接发送 `/breakin 别用方案B，改走A`。对话里应出现一条被拦下的提示（含 `id=…，待消费 N 条`）而不是模型回复；`interject list` 能看到 `PENDING` 且 `source=slash`，`events.log` 记 `outcome=slash_add`。再发 `/breakin` 看状态与用法。

## 限制（如实）

- **不能打断正在流式生成的 thinking / 文本**。WorkBuddy 桌面端没有「运行中往对话框插话」的能力，插话只在边界生效：下一个工具调用前、一次工具返回后、回合结束前。
- 如果 agent 整个回合不调用任何工具并且已经结束，插话留在收件箱，等该会话下一次工具调用或结束边界才注入；在对话框里发普通消息**不会**清掉它（`UserPromptSubmit` 记 `outcome=kept`）。
- `/breakin` 与热键、CLI 走同一条收件箱与边界：它拦下的是「提交后」的 prompt，不能打断正在流式生成 thinking / 文本；空闲时写入的插话没有回合可注入，会留在收件箱等下一个边界。桌面端运行中能否在输入框发送 `/breakin` 没有自动化端到端验证（见上一节「已知限制」）。
- `Stop` hook 只在正常完成（`stopReason=completed`）时能把回合拉回来继续；用户手动点停止（interrupted / cancelled）时引擎会丢弃 `Stop` block，这时插话留在队列里，下次该会话工具调用时注入。
- 弹窗点「待消费」行正文回填、点 `×`（三种状态都适用）与显式 `clear`（`/breakin clear` / `interject clear`）会清除待消费插话；这些手动删除都是全局的（从列表移除并写 `deleted` 与 `voided`）。已消费 / 已作废行点正文只回填、不删除，`cursor.json` 不变，划掉的历史行继续留在列表里，可用 `×` 移除。回填后回车写入的是新 id 的新插话，原条目不会复活。
- 回填和删除只改本地 `inbox.jsonl` / `cursor.json`，已经注入模型的历史无法撤回；想纠正已经发给模型的插话，只能回填改写后再发一条新插话。
- 子代理不消费也不接收插话（见上）。
- hook 每次调用是一个新 python 进程：经 Git Bash 实测 8 次为 209–253 ms（中位 217 ms），空闲后第一次最高约 0.5 s，这笔开销加到每个工具调用上；不需要插话时可在 `settings.json` 里临时删掉 `hooks.PostToolUse` 降噪，或卸载。
- Windows 上依赖 Git Bash（WorkBuddy 在该平台本来就要求它）。python 解释器路径写在 hook 命令里，升级 / 卸载 python 后要重跑 `install.py`。
- 只在 WorkBuddy 桌面版 5.13.2（Windows）实测过；macOS / Linux 路径按 POSIX shell 实现并有单测覆盖命令拼接，但没有在真实宿主上验证。

## 故障排查

| 现象 | 检查 |
| --- | --- |
| `events.log` 一直没有 `hook.fired` | 是否重启过 WorkBuddy；`settings.json` 里 `hooks` 是否还在（重跑 `install.py`）；WorkBuddy 日志（`~/.workbuddy/logs/`）里搜 `[HookExecutor] spawn` 或 `Hook` |
| `hook.fired` 有但 `outcome` 总是 `none` | 插话没写进去（`interject list`）；或插话的会话不是主会话（看 `skip_subagent`） |
| 按热键没反应 | `interject daemon status` 看守护是否在跑；`widget.log` 尾部看 `hotkey.daemon.ready`（已待命）、`hotkey.ignored`（WorkBuddy 不在前台）、`hotkey.daemon.register_failed`（热键冲突）；守护没起来时看 `hotkey.daemon.launcher.*`（`launcher.missing` 列出所有探测过的候选路径），仍找不到可用环境变量 `INTERJECT_DAEMON_SCRIPT` 显式指定 `hotkey_daemon.pyw` 绝对路径；`interject daemon start` 或重开会话；兜底用 `interject popup` / `interject add` |
| 弹不起来 / 一按就没了 | `interject popup` 直接跑，看输出与 `widget.log` 的 `popup.tk.missing`、`popup.already_running`、`hotkey.daemon.launcher.*`；解释器缺 tkinter 时重装时换带 tkinter 的 python |
| 模型收到插话却继续原方向 | 检查 `~/.workbuddy/skills/breakin/SKILL.md` 是否存在；模型偶尔会忽略提示词，重新插一条更明确的 |
| `settings.json` 写失败 | 看 `~/.workbuddy/interrupt/install.log`；用 `settings.json.bak-interrupt-*` 恢复 |

## 卸载

```bash
python adapters/workbuddy/uninstall.py            # 移除 hooks、skill、运行时、旧快捷方式、旧残留，停热键守护，保留数据
python adapters/workbuddy/uninstall.py --purge    # 连数据一起删
```

卸载会停掉热键守护、删掉旧开始菜单快捷方式、`Startup\Interrupt Hotkey.vbs`（若存在）、计划任务 `InterjectWidget`（若存在），并结束正在跑的一次性弹窗。卸载后重启 WorkBuddy 生效。卸载不会动 `settings.json` 里别人的 hooks；数据目录同样遵循 `INTERJECT_HOME`。
