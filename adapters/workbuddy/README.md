# WorkBuddy 适配器

把 interject 接到 WorkBuddy 桌面端：用 `~/.workbuddy/settings.json` 的 `hooks` 字段在回合边界投递插话，并把 `skills/interrupt/SKILL.md` 安装成 WorkBuddy 技能（`~/.workbuddy/skills/interrupt/SKILL.md`）。

实测环境：WorkBuddy 桌面版 5.13.2（Windows）。更早版本或别的平台没验证过，见文末「限制」。

## 目录

```
adapters/workbuddy/
  install.py                 幂等安装：拷贝运行时、装 skill、合并 settings.json hooks、建热键快捷方式、清旧残留
  uninstall.py               卸载：移除 hooks / skill / 运行时 / 快捷方式 / 旧残留（--purge 连数据一起删）
  core.py                    收件箱、游标、事件日志、pid 与弹窗单实例互斥（hook、CLI、弹窗共用）
  hooks/interject_hook.py    单进程 hook：按 stdin 的 hook_event_name 分发
  bin/interject.py           CLI 实现（add / popup / stop / list / clear / status）
  bin/interject_watch.py     进度 watcher：按变化 / 每秒打印插话消费进度，turn.end 自动退出
  widget/hotkey_popup.pyw    一次性弹窗（仅 Windows；tkinter + ctypes，无第三方依赖，无常驻进程）
  templates/                 interject.cmd / start_widget.vbs（仅 Windows 使用）
  tests/test_hook.py         hook、CLI、settings 合并的单元测试
  tests/test_install.py      可移植层单测：hook 命令构造、路径解析、平台降级、快捷方式热键
  tests/test_popup.py        弹窗单测：inbox 写入、空输入、pid 文件、单实例互斥、平台分支、真实进程
  tests/test_watch.py        进度 watcher 单测：进度计算、无游标首次、turn.end 退出、上限、重复实例、自动跟随会话
```

安装后的布局（`~/.workbuddy/interrupt/`，可用 `INTERJECT_HOME` 覆盖）：

```
~/.workbuddy/interrupt/
  app/  core.py  hooks/interject_hook.py  bin/interject.py  bin/interject_watch.py  bin/interject.cmd
        widget/hotkey_popup.pyw  widget/start_widget.vbs  README.md
  inbox.jsonl   插话收件箱（追加写）
  cursor.json   每会话已消费 id + 全局作废 id
  config.json   {"hotkey": "ctrl+alt+i"}
  events.log    hook / CLI 事件日志（hook.fired 为主）
  widget.log    弹窗日志（启动 / 写入 / 退出 / 单实例拦截）
  widget.pid    弹窗进程号（只在弹窗开着时存在）
  watch.<session>.pid   进度 watcher 进程号（只在某个会话的 watcher 运行期间存在）
~/.workbuddy/skills/interrupt/SKILL.md   模型侧「插话协议」
%APPDATA%\Microsoft\Windows\Start Menu\Programs\Interject 插话.lnk   热键快捷方式（仅 Windows）
```

## 安装

在仓库根目录执行：

```bash
python adapters/workbuddy/install.py                  # 写入 hook + skill + 运行时 + 热键快捷方式 + 清理旧残留
python adapters/workbuddy/install.py --hotkey ctrl+alt+j   # 换热键（同时写回 config.json）
```

- `install.py` 先把 `~/.workbuddy/settings.json` 备份为 `settings.json.bak-interrupt-<时间戳>`，再合并 4 条 hooks，只动 `hooks` 这一个键；写失败或写后 JSON 复验失败会回滚到原始字节。重复执行不会重复追加，也不会重复备份（内容已一致时直接跳过并打印「已是最新」）。
- **没有常驻进程、没有开机自启。** `--autostart` / `--no-autostart` 已废弃，只为兼容旧脚本保留：接受参数但只打印一行废弃提示，照常做旧残留清理。
- 每次安装都会清理旧版常驻方案的残留（幂等）：`Startup\Interrupt Hotkey.vbs`、计划任务 `InterjectWidget`（存在才删）、正在跑的旧弹窗进程（按 `widget.pid` 与命令行匹配）。
- 数据目录与 hook、CLI、弹窗共用同一套解析：默认 `~/.workbuddy/interrupt`，设了 `INTERJECT_HOME` 就用它。
- WorkBuddy 在进程启动时读取 `settings.json`，所以装完建议完全退出 WorkBuddy（托盘退出）再重新打开。实测较新版本会在下一次工具调用时读到新 hooks，但重启最稳。如果退出时 WorkBuddy 把 `settings.json` 覆盖回去，重跑一次 `install.py`。
- 安装器不会往仓库里写任何生成文件；所有渲染产物（`interject.cmd`、`start_widget.vbs`）都在 `~/.workbuddy/interrupt/app/` 下；快捷方式写在开始菜单。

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

## 平台行为

| 平台 | hooks + CLI | 热键弹窗 | 开始菜单快捷方式 |
| --- | --- | --- | --- |
| Windows + 带 tkinter 的 python | 可用 | 可用（一次性进程，无常驻） | 创建，Hotkey 属性 = 全局热键 |
| Windows，没有 tkinter | 可用 | 不可用，安装器打印提示并降级为纯 CLI | 不创建 |
| macOS / Linux | 可用（生成 POSIX 可执行包装器 `app/bin/interject`） | 不提供（`hotkey_popup.pyw` 直接退出并提示，`interject popup` 返回非 0） | 不创建 |

降级不会让安装失败：弹窗只是可选入口，CLI 与 hooks 仍然完整工作。

hook 引擎在 Windows 上用 Git Bash 执行命令（`bash.exe -c "<command>"`），macOS / Linux 假定同样走 POSIX shell。如果宿主版本改用别的 shell，请按 `install.py` 的 `build_hook_command` 调整后重跑。

## 热键弹窗（仅 Windows）：无常驻、即发即用

没有任何常驻进程。全局热键写进开始菜单快捷方式的「快捷键」属性（`Interject 插话.lnk`，由 Explorer 注册），按一下才启动一次 `hotkey_popup.pyw`。

```
快捷键按下
  → wscript.exe "<app>\widget\start_widget.vbs"   （窗口样式 7，无黑框）
  → start_widget.vbs: WshShell.Run pythonw.exe "<app>\widget\hotkey_popup.pyw", 0, False，随即结束
  → hotkey_popup.pyw: 抢单实例互斥量 → 显示置顶输入框（居中偏下，自动聚焦，显示「待消费 N 条」）
        Enter → core.add_interjection(text, source="hotkey") 写入 inbox.jsonl → 进程立即退出
        Esc   → 不写，直接退出
```

- 单实例：`Local\interject_popup_<数据目录哈希>` 命名互斥量。已有弹窗开着时，新进程写一条 `popup.already_running` 到 `widget.log`、尝试把已有窗口置前，然后自己退出（退出码 0）；不会双开。
- 退出时删掉自己的 `widget.pid`；stale pid 文件（进程已死）不阻塞下次启动，`stop` 只按仍存活的 python 进程处理它。
- `interject popup`：脱离当前 shell 起一次弹窗（`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`，stdio 全接 NUL），命令立即返回；已有弹窗则提示「插话窗口已经打开」并返回 0。
- `interject stop`：结束当前开着的弹窗（`widget.pid` + 命令行匹配本安装目录的 `hotkey_popup.pyw`），没有弹窗时也返回 0。
- 改热键：`python install.py --hotkey ctrl+alt+j`（会写回 `config.json` 并重建快捷方式），或编辑 `~/.workbuddy/interrupt/config.json` 的 `"hotkey"` 后重跑 `install.py`。支持 `CTRL` / `ALT` / `SHIFT` + 字母 / 数字 / F1–F12，至少需要一个 CTRL 或 ALT；不合法时安装器报错退出。
- 不开机自启：没有 Startup 项、没有计划任务、没有后台服务。热键被别的程序占用时该快捷键静默失效，用 `interject popup` / `interject add` 即可。
- 也可以用 `wscript "%USERPROFILE%\.workbuddy\interrupt\app\widget\start_widget.vbs"` 直接起一次弹窗。

## CLI

```bat
rem Windows
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" add "别改测试文件，只改源码"
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" popup
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" stop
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

- `add`：写入一条（source=cli）；不带参数时读 stdin（`echo 文本 | interject add`）。
- `popup`：起一次弹窗后立即返回（仅 Windows；无参数运行 `interject` 时默认走这条）。非 Windows 明确报「仅 Windows」并返回非 0。
- `stop`：关掉当前开着的弹窗，幂等。
- `list`：每条标 `PENDING` / `consumed` / `voided`，末尾给待消费合计。
- `clear`：把所有待消费插话标为作废（历史保留）。
- `status`：待消费数、每会话未消费数、热键配置、弹窗是否在跑（互斥量 + pid）、进度 watcher 是否在跑（`watch.*.pid` 且进程存活）、`widget.log` 尾部 3 行、`events.log` 最后 10 行。

## 进度 watcher（后台任务）

`bin/interject_watch.py` 把插话消费进度打成一行行文本，供 WorkBuddy 侧边栏「后台任务」面板显示：

```
python ~/.workbuddy/interrupt/app/bin/interject_watch.py [--session <id>] [--max-seconds 1800] [--interval 0.25] [--heartbeat 1.0]
```

```
[interject] 会话 d45a51e0 | 待消费 1 | 本会话已消费 2 | 已作废 0 | 最近投递 12:21:45 id=b9146da5 「别改测试文件…」
```

- 启动后立刻打印一行；之后计数变化（inbox 新增、hook 消费、作废）时立刻打印，无变化每 `--heartbeat`（默认 1s）心跳一行。
- 会话：`--session` 固定；缺省自动取 `events.log` 里最近一条带 `session_id` 的记录，随新事件更新。待消费 = `pending_for(sid)`，首次无游标按 hook 语义把所有未作废条目算作待消费。最近投递取该会话最近一条 `outcome ∈ {deny, inject, block}` 的 `hook.fired` 的最后一个 id，并附 inbox 里原文的前 20 字摘要。
- 自动退出：`Stop` hook 放行回合（没有待消费插话、非子代理）时写一条 `{"event":"turn.end","session_id":…}`；watcher 轮询 `events.log`（增量 tail，支持轮转），看到关注会话的 `turn.end` 且 `ts_epoch ≥` 启动时刻就打印最后一行 `… | 回合结束，退出` 并退 0。Stop 被 block 或子代理 Stop 不写 `turn.end`。
- 防呆：`--max-seconds` 默认 1800，到点打印 `… | 达到 1800s 上限，退出` 退 0；输出管道断开（BrokenPipe）静默退 0；同会话已有存活 watcher 时（`watch.<session>.pid` 指向存活进程），新实例打印 `[interject] already watching pid=<pid>（session=<sid>）` 后立即退 0。watcher 退出时删除自己的 pid 文件；stale pid 文件不阻塞新实例。自动跟随会话时换会话会改持新会话的 pid 文件并清掉旧的。
- 模型侧由 `skills/interrupt/SKILL.md` 指示：技能生效时开工前第一个动作是用 Bash `run_in_background` 启动它，回合结束自己退出，下一回合再起。**它依赖模型按指示启动**：hook 无法往侧边栏 UI 塞内容；没加载该技能的会话不会自动出现进度条；每回合会短暂出现一条后台任务。

## 对话框命令 `/interrupt`

在 WorkBuddy 对话框直接发送 `/interrupt 别用方案B，改走A`，不用切窗口按热键：

| 输入 | 结果（`UserPromptSubmit` hook 输出） | 是否进模型 |
| --- | --- | --- |
| `/interrupt 内容` | 写一条插话（`source="slash"`）进 `inbox.jsonl`；`{"decision":"block","reason":"已写入插话（id=…）…"}` | 否，整条 prompt 被拦下 |
| `/interrupt`（空，或只有空白） | `{"decision":"block","reason":"插话待消费 N 条。\n用法…"}` | 否 |
| `/interrupt list` | `block`，reason 列出待消费条目与 id | 否 |
| `/interrupt clear` | `block`，把待消费全部作废，reason 报清掉几条 | 否 |
| 其它任意 prompt | 无输出（和以前一样把残留插话作废） | 是，正常对话 |

- 写插话**不会**作废已有待消费插话（用户不是在发新消息）；之后下一个边界（`PreToolUse` / `PostToolUse` / `Stop`）照常投递，注入文本里 `source="slash"`。
- 内容两端成对的引号（`"…"`、`'…'`、`“…”`）会去掉；引号包起来的 `"list"` / `"clear"` 当正文，不当子命令。支持多行。`/interruptx`、`/interrupt-other`、句中出现 `/interrupt` 都按普通 prompt 处理。
- 拦截协议出处：WorkBuddy 5.13.2 `resources/app.asar.unpacked/cli/dist/codebuddy-lite-wb.mjs` 的 `parseHookOutput`（`"block"===t.decision` → `allowed=false, blocking=true, message=t.reason`）与 `executeUserPromptSubmitHooks`（`!c.allowed` 抛 `UserPromptSubmit` 阻断，引擎记一条 `hookStatus:"blocked"` 消息到会话并当作正常结束，不调模型）。
- 同名技能：已安装的 `interrupt` 技能与命令同名。实测引擎（`handleSkillSlashCommand`）会先把 `/interrupt 内容` 展开成「技能正文 + `<command-message>interrupt</command-message> <command-name>/interrupt</command-name> <command-args>内容</command-args>`」再触发 `UserPromptSubmit`。hook 同时认原始形态和展开形态：只要 prompt 里有 `<command-name>/interrupt</command-name>`，就取 `<command-args>` 作为内容并 `block` 整条，技能正文不会进模型。`events.log` 里该字段记为 `form=skill`（原始形态 `form=raw`）。
- 已知限制（如实）：hook 端协议与输出已在包内代码核实、并用管道实测；桌面端「回合运行中输入框能否发送」取决于 WorkBuddy UI（有的版本运行中会把消息排队到回合结束才提交），那一步没有自动化端到端验证。如果发送被排队，`/interrupt` 会在排队消息真正提交时才写收件箱（那时本回合多半已结束），此时改用热键 / `interject add`。

## Hook 行为（`~/.workbuddy/settings.json` → `hooks`）

| 事件 | matcher | 有待消费插话时 | 游标 |
| --- | --- | --- | --- |
| `PreToolUse` | `*` | `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"<插话全文+指令>"}}` | 前移 |
| `PostToolUse` | `*` | `{"hookSpecificOutput":{"hookEventName":"PostToolUse","additionalContext":"<插话全文+指令>"}}` | 前移 |
| `Stop` | 无 | `{"decision":"block","reason":"<插话全文+指令>"}`；放行（无待消费、非子代理）时另记一行 `turn.end` | 前移 |
| `UserPromptSubmit` | 无 | prompt 是 `/interrupt …`（原始或技能展开形态）→ `{"decision":"block","reason":"…"}`，按子命令写收件箱 / 报状态 / 列表 / 清空；否则无输出，把当时所有待消费插话标为作废 | 仅普通 prompt 作废 |

- 无插话时：无输出、退出码 0。
- 注入文本形如 `<user-interjection ts="2026-01-01T12:00:00+08:00" source="hotkey">用户在你执行 Edit 之前插话（最高优先级，立即照做）：别改测试文件</user-interjection>` 后跟一句明确指令；多条按时间升序各包一层。
- 游标按 `session_id` 隔离；某会话没有游标记录时，所有未作废且未被任何会话消费过的条目都算待消费（首次注入）。并发写用 `state.lock` 锁文件，游标用临时文件 + `os.replace` 原子替换。
- 子代理事件（`agent_type` 不在主会话名单里；默认名单 `cli` / `default` / `main` / `workbuddy` / `codebuddy` / `codebuddy-code` / `primary`）跳过注入且不消费游标，避免后台子代理把插话吞掉。给主会话换了自定义 agent 名时，在 `config.json` 加 `"main_agent_types": ["你的名字", "cli"]`。
- 任何异常（坏 JSON、缺字段、core 缺失、写盘失败）只记 `hook.error`，退出码 0 且无输出；命令尾部固定 `exit 0`，python 路径失效时退回 PATH 里的 `python`。

协议细节、生命周期与取舍见 [`docs/DESIGN.md`](../../docs/DESIGN.md)。

## 数据文件

- `events.log` 里每次 hook 调用一行 `hook.fired`：`hook_event`、`session_id`、`tool`、`outcome`（`deny` / `inject` / `block` / `void` / `none` / `skip_subagent` / `slash_add` / `slash_status` / `slash_list` / `slash_clear`）、`count`、`ids`（`/interrupt` 写插话时 `form` 为 `raw` 或 `skill`）。Stop 放行结束回合时另记一行 `{"event":"turn.end","session_id":…}`（进度 watcher 据此自动退出）。>512 KB 轮转为 `events.log.1`。
- `watch.<session>.pid`：进度 watcher 运行期间存在，内容为它的 pid；退出时自行删除。
- `widget.log`：弹窗事件 `popup.start`、`popup.submit`、`popup.cancel`、`popup.exit`（含 `reason`）、`popup.already_running`、`popup.tk.missing`。弹窗开着时才存在 `widget.pid`。
- `install.log`：每次安装 / 卸载结果。

## 自己验证

1. 单元测试（仓库根目录）：`python -m unittest discover -s adapters/workbuddy/tests -v`。全部用临时目录，不碰真实数据。
2. 装好后看 settings：`~/.workbuddy/settings.json` 的 `hooks.PreToolUse[].hooks[].command` 含 `interject_hook.py`。
3. 重启 WorkBuddy，新开一个任务让它至少调用一次工具（例如「用 Bash 跑 `echo hi`」）。
4. 打开 `~/.workbuddy/interrupt/events.log`，应看到 `{"event": "hook.fired", "hook_event": "PreToolUse", ..., "outcome": "none"}`，说明 hook 已被引擎调用。
5. 任务运行中按 `Ctrl+Alt+I` 输入一句明显改变方向的话（例如「停，改用一个 Python 脚本重新做」），或 `interject add "..."`；下一条 `hook.fired` 的 `outcome` 应为 `deny`（工具前）或 `block`（收尾时），模型回复中应出现一句话复述新方向。
6. 对话框命令：直接发送 `/interrupt 别用方案B，改走A`。对话里应出现一条被拦下的提示（含 `id=…，待消费 N 条`）而不是模型回复；`interject list` 能看到 `PENDING` 且 `source=slash`，`events.log` 记 `outcome=slash_add`。再发 `/interrupt` 看状态与用法。

## 限制（如实）

- **不能打断正在流式生成的 thinking / 文本**。WorkBuddy 桌面端没有「运行中往对话框插话」的能力，插话只在边界生效：下一个工具调用前、一次工具返回后、回合结束前。
- 如果 agent 整个回合不调用任何工具并且已经结束，插话留在收件箱，等该会话下一次工具调用或结束边界才注入；如果用户在对话框里直接发了新消息，残留插话被 `UserPromptSubmit` 作废，不会重复或过期注入。
- `/interrupt` 与热键、CLI 走同一条收件箱与边界：它拦下的是「提交后」的 prompt，不能打断正在流式生成 thinking / 文本；空闲时写入的插话没有回合可注入，下一条普通消息会把它作废。桌面端运行中能否在输入框发送 `/interrupt` 没有自动化端到端验证（见上一节「已知限制」）。
- `Stop` hook 只在正常完成（`stopReason=completed`）时能把回合拉回来继续；用户手动点停止（interrupted / cancelled）时引擎会丢弃 `Stop` block，这时插话留在队列里，下次该会话工具调用时注入。
- 作废是全局的：任意会话里用户在对话框发新消息，都会作废当前所有待消费插话。
- 子代理不消费也不接收插话（见上）。
- 进度 watcher 依赖 agent 按 skill 指示在开工前用后台任务启动；hook 无法直接往侧边栏 UI 塞内容。未加载该技能的会话不会自动出现进度条；每个生效回合会短暂出现一条后台任务（随回合结束退出，不留常驻）。回合被用户手动点停止时没有 `turn.end`，watcher 要等自动跟随的下一会话结束或 `--max-seconds` 上限才退出。
- hook 每次调用是一个新 python 进程：经 Git Bash 实测 8 次为 209–253 ms（中位 217 ms），空闲后第一次最高约 0.5 s，这笔开销加到每个工具调用上；不需要插话时可在 `settings.json` 里临时删掉 `hooks.PostToolUse` 降噪，或卸载。
- Windows 上依赖 Git Bash（WorkBuddy 在该平台本来就要求它）。python 解释器路径写在 hook 命令里，升级 / 卸载 python 后要重跑 `install.py`。
- 只在 WorkBuddy 桌面版 5.13.2（Windows）实测过；macOS / Linux 路径按 POSIX shell 实现并有单测覆盖命令拼接，但没有在真实宿主上验证。

## 故障排查

| 现象 | 检查 |
| --- | --- |
| `events.log` 一直没有 `hook.fired` | 是否重启过 WorkBuddy；`settings.json` 里 `hooks` 是否还在（重跑 `install.py`）；WorkBuddy 日志（`~/.workbuddy/logs/`）里搜 `[HookExecutor] spawn` 或 `Hook` |
| `hook.fired` 有但 `outcome` 总是 `none` | 插话没写进去（`interject list`）；或插话的会话不是主会话（看 `skip_subagent`） |
| 按热键没反应 | 快捷方式在不在（`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Interject 插话.lnk`，属性里的「快捷键」应为 `Ctrl+Alt+I`，重跑 `install.py` 重建）；`interject popup` 能否起弹窗；`widget.log` 最后几行；`interject status` 看弹窗状态。弹窗平时不存在是正常的（无常驻） |
| 弹不起来 / 一按就没了 | `interject popup` 直接跑，看输出与 `widget.log` 的 `popup.tk.missing`、`popup.already_running`；解释器缺 tkinter 时重装时换带 tkinter 的 python |
| 模型收到插话却继续原方向 | 检查 `~/.workbuddy/skills/interrupt/SKILL.md` 是否存在；模型偶尔会忽略提示词，重新插一条更明确的 |
| `settings.json` 写失败 | 看 `~/.workbuddy/interrupt/install.log`；用 `settings.json.bak-interrupt-*` 恢复 |

## 卸载

```bash
python adapters/workbuddy/uninstall.py            # 移除 hooks、skill、运行时、开始菜单快捷方式、旧残留，保留数据
python adapters/workbuddy/uninstall.py --purge    # 连数据一起删
```

卸载会删掉开始菜单快捷方式、`Startup\Interrupt Hotkey.vbs`（若存在）、计划任务 `InterjectWidget`（若存在），并结束正在跑的弹窗。卸载后重启 WorkBuddy 生效。卸载不会动 `settings.json` 里别人的 hooks；数据目录同样遵循 `INTERJECT_HOME`。
