# interject

在 AI agent 任务**运行期间**插一句话，把它的方向掰回来。

按一个热键（默认 `Ctrl+Alt+I`），或者在对话框发 `/breakin 别用方案B，改走A`，或者跑一条命令，写下「别改测试文件，只改源码」。正在跑的任务在下一个回合边界收到这句话，当作你的最新最高优先级指示：停下原方向、一句话复述、重新规划、继续。

**随 WorkBuddy 启动即待命，热键近乎即时。** 一个轻量 `pythonw` 驻留守护由 WorkBuddy 的 `SessionStart` hook 拉起，启动时就预热好一个隐藏 Tk 窗口与弹窗 UI，独立线程 `RegisterHotKey(Ctrl+Alt+I)` 待命。只有 WorkBuddy 在前台时按热键才弹窗（其它软件前台时忽略，不抢键）；回车写入收件箱后隐藏弹窗、刷新列表并继续待命，Esc 隐藏继续待命。它不是后台任务工具启动的，不在 WorkBuddy 侧边栏显示，也没有系统开机自启项。

> **先说清楚它能做什么、不能做什么**
>
> - 光装一份 `SKILL.md` **做不到**运行中插话。本工具靠宿主提供的 hooks 在回合边界把插话注入模型上下文；`skills/breakin/SKILL.md` 只定义模型收到之后怎么做。
> - **不能打断正在流式生成的 thinking / 文本。** 插话在边界生效：下一次工具调用之前（拦下该调用并说明原因）、一次工具返回之后（附加提示）、或模型准备结束回合时（阻止收尾并继续）。
> - 目前已适配三个宿主：WorkBuddy 桌面版（5.13.2 / Windows 实测）、Trae IDE / CLI（hook 管道与配置合并经单测与沙箱实测，**Trae 真实宿主待用户验证**，见 [`adapters/trae/README.md`](adapters/trae/README.md)）与 dsh / DeepSeek Harness（Cordis 插件 + 原生 steering，dsh CLI 0.3.0-rc.2 装载实测，**真实会话待用户验证**，见 [`adapters/dsh/README.md`](adapters/dsh/README.md)）。适配层是独立的，见 [Roadmap](#roadmap)。

## 目录

```
README.md
LICENSE                                  MIT
docs/DESIGN.md                           协议与生命周期：消息格式、游标、边界、为何不能打断流式 thinking
skills/breakin/SKILL.md                模型侧「插话协议」：识别 <user-interjection>，立刻停、复述、重规划、继续
interject_core/                          宿主无关核心包（纯标准库）：core.py 收件箱/游标/事件、hooklib.py 事件分发、hookconfig.py hooks 合并、runtime.py 安装助手
bin/interject.py                         共享 CLI 入口（宿主决定默认数据目录）
bin/start_hotkey_daemon.py               SessionStart 极简启动器（幂等，已在跑时 <0.2s 返回）
widget/hotkey_popup.pyw                  可复用弹窗 UI（PopupUI）与一次性弹窗入口
widget/hotkey_daemon.pyw                 驻留热键守护（Windows；前台判定按宿主 config.json 参数化）
adapters/workbuddy/                      WorkBuddy 适配器（Windows / macOS / Linux，实测）
  core.py hooks/ install.py  uninstall.py  templates/  tests/  README.md
adapters/trae/                           Trae IDE / CLI 适配器（沙箱实测，真实宿主待验证）
  core.py hooks/ install.py  uninstall.py  tests/  README.md
adapters/dsh/                            dsh / DeepSeek Harness Cordis 插件（CLI 装载实测，真实会话待验证）
  package.json  cordis.patch.yml  index.js  core.mjs  tests/  README.md
```

每个适配器的 `core.py` 是十几行的胶水：设置自己的默认数据目录并转发到 `interject_core.core`；`hooks/interject_hook.py` 同样只做胶水，事件分发全部在 `interject_core/hooklib.py`。

## 原理（一图流）

```
  你 ──(热键弹窗 / interject popup / interject add / 对话框 /breakin 内容)──►  inbox.jsonl   ~/.workbuddy/interrupt/
                                          │
       WorkBuddy 在每个边界触发 hooks ◄────┘
         PreToolUse        有未投递插话 → deny，理由=插话原文+指令（该工具调用被拦，模型必须重规划）
         PostToolUse       有未投递插话 → additionalContext（拼进工具结果）
         Stop              有未投递插话 → {"decision":"block"}（不许收尾，继续干）
         UserPromptSubmit  prompt 是 /breakin … → 写收件箱，block 整条 prompt（不进模型）
                           其他 prompt（你在对话框亲自发消息）→ 保留 pending，日志 outcome=kept
  SessionStart         启动轻量热键守护（daemon 已在跑则直接返回）
                                          │
      模型读到 <user-interjection> ──► 按 skills/breakin/SKILL.md：立刻停 → 一句话复述 → 重规划 → 继续
```

- **队列投递，不是流式中断。** 收件箱是本地 append-only JSONL，与宿主进程无关；hook 每次是一个新进程，读收件箱和游标，投递后前移游标。
- 插话按会话隔离：新对话不显示旧对话历史，也不会重新注入旧会话消费过的插话；每条插话对每个会话至多投递一次。
- **普通对话消息绝不作废插话。** 发普通消息时 `UserPromptSubmit` 记 `outcome=kept`，pending 原样留下，在当前/下一个回合的 `PreToolUse` / `PostToolUse` / `Stop` 边界照常注入。只有弹窗点「待消费」行正文回填、点 `×` 删除、或显式 `interject clear` / `/breakin clear` 才清除待消费插话。
- hook 永不阻断：任何异常都只记日志、退出码 0；命令末尾固定 `exit 0`。
- 协议、状态机、并发与失败模式详见 [`docs/DESIGN.md`](docs/DESIGN.md)。

## Quickstart

环境：WorkBuddy 桌面版 5.13.2（Windows 实测）；Python 3.9+（在 3.13 上测试）；Windows 上 WorkBuddy 自身需要 Git Bash，hook 命令就跑在它里面。

> **入口按时机选择**：WorkBuddy 在 agent 回合进行中（聊天期间）禁用一切斜杠命令——此时 `/breakin` 发不出去（toast「聊天期间无法使用 Breakin」），回合内唯一入口是 `Ctrl+Alt+I` 热键弹窗；空闲时才可用 `/breakin` 或 CLI。详见[入口：分宿主说明](#入口分宿主说明)。

```bash
git clone https://github.com/hhawos/interject.git && cd interject
python adapters/workbuddy/install.py              # 写入 hooks + 技能 + 运行时 + （Windows）热键守护，删除旧 .lnk
python adapters/workbuddy/install.py --hotkey ctrl+alt+j   # 可选：换热键（默认 Ctrl+Alt+I）
python adapters/trae/install.py                   # Trae IDE / CLI：写入 ~/.trae/hooks.json + 运行时（重启 Trae 生效）
```

然后：

1. 完全退出 WorkBuddy（托盘退出）再重新打开。新会话触发 `SessionStart`，热键守护随即待命（打开软件即待命）。
2. 新开一个任务，让它至少调用一次工具（例如「用 Bash 跑 `echo hi`」）。
3. 看 `~/.workbuddy/interrupt/events.log`：出现 `{"event": "hook.fired", "hook_event": "PreToolUse", ..., "outcome": "none"}` 说明 hook 已经在工作；`widget.log` 出现 `hotkey.daemon.ready` 说明热键守护已待命。
4. 在 WorkBuddy 前台按 `Ctrl+Alt+I`（或跑 `interject popup`），输入一句明显改方向的话，回车。弹窗隐藏、`daemon` 继续待命，`interject list` 能看到这条 `PENDING`。下一条 `hook.fired` 的 `outcome` 是 `deny`（工具调用前）或 `block`（收尾时），模型回复里应该先用一句话复述你的新指示。
5. 不想切窗口：直接在对话框发送 `/breakin 别用方案B，改走A`。对话里会出现一条被拦下的提示（`已写入插话（id=…，待消费 N 条）`）而不是模型回复；`interject list` 里它是 `PENDING`、`source=slash`，`events.log` 记 `outcome=slash_add`。`/breakin` 单独发返回待消费条数与用法，`/breakin list` / `/breakin clear` 看队列 / 清空。

装了什么：

| 位置 | 内容 |
| --- | --- |
| `~/.workbuddy/settings.json` | 合并进 5 条 hooks（含 `SessionStart`；`hooks` 键之外一个字节都不动；先备份为 `settings.json.bak-interrupt-<时间戳>`） |
| `~/.workbuddy/interrupt/app/` | 运行时副本（core、hook、CLI、弹窗、热键守护与启动器） |
| `~/.workbuddy/skills/breakin/SKILL.md` | 模型侧插话协议 |
| 数据文件 `~/.workbuddy/interrupt/` | `inbox.jsonl`、`cursor.json`、`config.json`、`events.log`、`widget.log`、`daemon.pid`（已存在的不覆盖） |
| `daemon.pid` + 命名互斥量（仅 Windows，带 tkinter 的 Python） | `SessionStart` 拉起的轻量 `pythonw` 守护，单实例，监听 `Ctrl+Alt+I`，仅 WorkBuddy 前台生效 |

安装器会删除旧开始菜单热键快捷方式 `Interject 插话.lnk`（避免与守护的 `RegisterHotKey` 争抢 `Ctrl+Alt+I`），并清理旧版残留：`Startup\Interrupt Hotkey.vbs`、计划任务 `InterjectWidget`、以及正在跑的一次性弹窗进程。没有系统开机自启项。

数据目录默认 `~/.workbuddy/interrupt`，可用环境变量 `INTERJECT_HOME` 覆盖；installer、hook、CLI、弹窗共用同一套解析。

## 入口：分宿主说明

### WorkBuddy（已支持）

WorkBuddy 桌面端（5.13.2 实测）在 agent 回合进行中（聊天期间）会禁用一切斜杠命令：此时发 `/breakin` 会弹 toast「聊天期间无法使用 Breakin」，消息不提交、hook 不触发。这是 UI 层规则，hooks 绕不过。因此按时机选入口：

| 时机 | 可用入口 |
| --- | --- |
| 回合进行中 | `Ctrl+Alt+I` 热键弹窗（预热守护约 30ms 弹出，插话在下一个工具边界 deny 注入）；CLI `interject add` |
| 空闲 | 对话框 `/breakin 文本`（排队：block 不进模型，下一回合第一个工具边界送达）；CLI `interject add` |
| 管理队列 | `/breakin list` / `/breakin clear`；`interject list` / `interject clear` |
| 任何时机 | CLI：`interject add / popup / list / clear / status` |

以下为 WorkBuddy 各入口的细节。

**对话框命令 `/breakin`（WorkBuddy，免切窗口）**

> 曾用名 `/interrupt`，已让位给宿主自己的同名命令，hook 不再匹配它。

- `/breakin 别用方案B，改走A`：这行字**不会**作为新一轮对话发给模型。`UserPromptSubmit` hook 拦下整条 prompt（输出 `{"decision":"block","reason":"已写入插话（id=…，待消费 N 条）…"}`），把内容写进 `inbox.jsonl`（`source="slash"`），正在跑的回合在下一个边界照常收到 `<user-interjection>`。
- `/breakin`（不带内容）：返回当前会话待消费条数 + 用法，同样不进模型。`/breakin list` 看当前会话待消费列表，`/breakin clear` 清空当前会话可认领的待消费。
- 内容两端成对的引号会去掉（`"…"`、`'…'`、`“…”`），引号里的 `"list"` / `"clear"` 当正文；支持多行。不是 `/breakin` 开头的消息（含 `/breakinx`、句中出现 `/breakin`）正常对话，`UserPromptSubmit` 记 `outcome=kept`，**不清空待消费插话**。
- `/breakin` 也正好是已安装技能名，WorkBuddy 会先按技能展开 prompt 再触发 hook；hook 两种形态都认（`<command-name>/breakin</command-name>` + `<command-args>`，或原始 `/breakin …` 文本），展开后的技能正文随整条 prompt 一起被拦下，不会进模型。协议出处与实测见 [`adapters/workbuddy/README.md`](adapters/workbuddy/README.md)。

**热键守护与预热弹窗（仅 Windows，需要带 tkinter 的 Python）**

- **随 WorkBuddy 启动即待命。** `SessionStart` hook 调用极简启动器 `bin/start_hotkey_daemon.py`：检查 `daemon.pid` 与命名互斥量，已在跑就直接返回 0（实测 <0.2s），否则以 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW` 拉起 `widget/hotkey_daemon.pyw`，最多等 1s 确认 `hotkey.daemon.ready`。不通过后台任务工具启动，不在 WorkBuddy 侧边栏出现，也没有系统开机自启项。
- **仅 WorkBuddy 前台生效。** 守护线程 `RegisterHotKey(None, 1, MOD_CONTROL|MOD_ALT, VK_I)` + `GetMessageW`；收到热键时用 `GetForegroundWindow` → `GetWindowThreadProcessId` → 进程名 `WorkBuddy-app`（大小写不敏感）或窗口标题含 `WorkBuddy` 判定，前台不是 WorkBuddy 就记 `hotkey.ignored` 并忽略，不弹窗、不抢别的软件。
- **近乎即时。** 启动时一次性创建隐藏 Tk root 与可复用的 `PopupUI`，热键线程经 `root.after(0, ...)` 切回 Tk 主线程直接 `show()`，自动聚焦输入框。`widget.log` 记 `hotkey.pressed` 与 `popup.shown`（均带 `ts_epoch`）供测延迟。
- 面板上方是当前会话最近 7 条插话列表（`[来源|待消费/已消费/已作废] 时间 摘要`），新对话不显示旧对话历史，已消费与历史已作废条目加删除线并灰显；三种状态（待消费 / 已消费 / 已作废）的行都支持点正文，把该条的**完整原文**回填到下方输入框（聚焦并全选，方便改写或直接回车）。待消费行点正文同时把原条目写进 `cursor.json` 的 `deleted` 与 `voided` 并立即从列表移除（移动语义，未消费即回填并移走）；已消费与已作废行点正文只回填，原条目保留在列表里继续划掉，`cursor.json` 一字不改。右侧 `×` 对任何状态都执行删除（写 `deleted` 与 `voided`、行消失），不动输入框。回填后按 `Enter` 是用新 id 写入一条新插话（当前会话、待消费），已消费/已作废的旧行仍留在列表划掉，待消费的旧行已移走。下方输入框显示当前会话「待消费 N 条」。`Enter` 把文本连同当前会话 id 写进 `inbox.jsonl`（`source="hotkey"`）后**隐藏弹窗、刷新列表、进程继续待命**；空闲时会话 id 留空，由下一次 hook 认领；`Esc` 隐藏继续待命；空白回车不写、窗口留着。
- 单实例：守护持有 `Local\interject_daemon_<数据目录哈希>` 与 `Local\interject_popup_<哈希>` 两个命名互斥量，第二个守护直接退出；写 `daemon.pid` 与 `widget.pid`，退出时清理。stale pid 不阻塞重启。
- 改热键：`python install.py --hotkey ctrl+alt+j`（写回 `config.json` 并重启守护），或编辑 `config.json` 的 `"hotkey"` 后重跑 `install.py`；也可用 `INTERJECT_HOTKEY` 环境变量临时覆盖。支持 `CTRL` / `ALT` / `SHIFT` + 字母 / 数字 / F1–F12，至少要有一个 CTRL 或 ALT。
- 热键没反应：先 `interject daemon status` 看守护是否在跑、`widget.log` 尾部是否有 `hotkey.daemon.ready` / `hotkey.ignored` / `hotkey.daemon.register_failed`，以及 `hotkey.daemon.launcher.*`（守护没被 SessionStart 拉起时看这里，`launcher.missing` 会列出所有探测过的候选路径）；`interject daemon start` 可手动拉起，`interject popup` / `interject add` 永远可用；仍报 `launcher.missing` 时，可用环境变量 `INTERJECT_DAEMON_SCRIPT` 显式指定 `hotkey_daemon.pyw` 的绝对路径。旧 `Interject 插话.lnk` 由安装器删除，避免占用同一热键。

**CLI（全平台）**

```bat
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

macOS / Linux 用 `~/.workbuddy/interrupt/app/bin/interject`，或任何平台都行：`python ~/.workbuddy/interrupt/app/bin/interject.py add "…"`。

- `add`（无参数时读 stdin；活跃会话内带 `sid`，空闲时留空待 hook 认领）、`popup`（无参数时默认走这条；脱离 shell 后立即返回，daemon 待命时不重复弹窗）、`stop`（关掉一次性弹窗，不动 daemon）、`daemon start|stop|status`（管理驻留热键守护）、`list`（`PENDING` / `consumed` / `voided` / `deleted`）、`clear`（作废当前会话可认领的待消费插话，历史保留）、`status`（当前会话待消费数、热键、守护与弹窗状态、`widget.log` 与 `events.log` 尾部）。
- `popup` 与 `daemon` 仅 Windows；其它平台明确报错并返回非 0（用 `add`）。

**平台降级**：热键守护仅 Windows。macOS / Linux、或者 Windows 上找不到带 tkinter 的 Python 时，`install.py` 不报错，打印提示并降级为纯 CLI 模式（不安装守护、不删除 .lnk 之外的东西）。`--autostart` / `--no-autostart` 已废弃，只为兼容旧脚本保留，只会打印废弃提示并照常清理旧残留。

### Trae IDE / CLI（已支持，真实宿主待验证）

官方 hooks 文档（docs.trae.cn）确认：事件 `SessionStart` / `UserPromptSubmit` / `PreToolUse` / `PostToolUse` / `Stop` / `Notification`，stdout 支持 `hookSpecificOutput.permissionDecision: deny`、`additionalContext` 与 `decision: block`，Windows 下 hook 命令走 PowerShell。与 WorkBuddy 的差异主要有：

- 全局 hooks 是独立文件 `~/.trae/hooks.json`（CN 版为 `~/.trae-cn/hooks.json`，安装器自动探测），不是 settings.json；
- **Stop hook 受 `loop_limit`（默认 5）限制**：连续阻断 5 次后 Trae 跳过该 hook 组，Stop 边界的投递因此有次数上限；PreToolUse / PostToolUse 不受限；
- Trae 没有 skill 目录，本适配器不装 `skills/breakin/SKILL.md`，注入文本自带完整指令。

安装与验证步骤、入口、差异明细见 [`adapters/trae/README.md`](adapters/trae/README.md)。已实测的部分：hooks.json 合并/备份/回滚、PowerShell 命令构造与真实执行、CLI 与 hook 管道（单测 + 重定向 USERPROFILE 的沙箱端到端）。待验证的部分：Trae 真实触发 hook、热键弹窗的前台判定（`foreground_proc` 默认写 `Trae`，是推测值，弹窗不弹时按文档改 config.json）。

### 计划适配器（尚未实现）

无。dsh 已实现，见下。

### dsh / DeepSeek Harness（已实现，真实会话待验证）

dsh 的 Cordis waterfall 提供可拦截事件，且有原生 steering：`agent.steer()` 把输入驱动回**正在进行的回合**，在步间 drain steering 队列。dsh 版在 agent **运行中**的下一个 step 边界直接注入，不必依赖工具边界 deny，比 WorkBuddy 的注入点更早。适配器只 steer `status === 'running'` 的 agent（空闲时 steer 会替用户开新 turn），插话按会话隔离、消费即投递，与其余宿主同一套游标语义。

安装：`dsh plugin --profile web add link:<仓库>/adapters/dsh`（或 `--patch` 挂载），写插话用 `python bin/interject.py --home ~/.dsh/interrupt add "…"`。已实测：`agent.steer` API 与事件签名核实自安装版 dsh-agent 0.3.0-rc.2 源码；`--patch` / `plugin add` / `--dump-config` 装载链路在 dsh CLI 0.3.0-rc.2 上跑通；20 个 Node 用例 + CLI `--home` 单测。**未实测**：真实凭据会话里 steer 到达模型（沙箱无凭据，headless 挂起等网络）。安装、验证步骤、已知推断见 [`adapters/dsh/README.md`](adapters/dsh/README.md)。

## 限制（如实）

- **不能打断正在流式生成的 thinking / 文本**；插话只在回合边界生效：下一个工具调用前、一次工具返回后、回合结束前。机理见 [`docs/DESIGN.md`](docs/DESIGN.md) 第 7 节。
- 整个回合都不调用工具且已经结束时，插话留在收件箱，等该会话下一次边界；你在对话框里直接发普通消息不会清掉它，后续边界仍会注入。
- `/breakin` 走同一条队列与边界，不能打断正在流式生成的 thinking / 文本；空闲时发 `/breakin` 写下的插话没有回合可注入，会留在收件箱等下一个边界（不会因普通消息被作废）。桌面端「回合运行中输入框能不能发送」取决于 WorkBuddy UI（有的版本会把运行中发的消息排队到回合结束才提交），这一步没有自动化端到端验证；若被排队，就改用热键或 `interject add`。
- 你手动点「停止」时，引擎会丢弃 `Stop` hook 的 block，插话留在队列，等下次工具调用再注入。
- **子代理不消费也不接收插话**（子代理事件带父会话 id，让它消费会吞掉消息）；纠正发生在主会话的下一步。
- 弹窗点「待消费」行正文回填、点 `×`（任何状态）与显式 `clear`（`/breakin clear` / `interject clear`）会清除待消费插话；这些删除都全局写 `deleted` 与 `voided`，历史 `inbox.jsonl` 保留。已消费 / 已作废行点正文只回填不删除，旧的 `voided` 条目仍以删除线灰显留在列表里，可点 `×` 移除。
- 点正文回填、点 `×` 只改本地收件箱与游标，已经注入模型的历史无法撤回；想纠正已经发给模型的插话，只能回填改写后再发一条新插话（新 id、当前会话、待消费）。
- hook 每次调用是一个新 Python 进程。经 Git Bash 实测 8 次为 209–253 ms（中位 217 ms），空闲后首次最高约 0.5 s，这笔开销加到每个工具调用上。介意的话可以在 `settings.json` 里删掉 `hooks.PostToolUse`，或只在需要时安装。
- 注入文本是提示，不是硬约束：模型偶尔会无视「立刻停」。重新插一条更明确的通常管用。
- Windows 上依赖 Git Bash；hook 命令里写的是安装时选中的 Python 绝对路径，换 / 升级 Python 后要重跑 `install.py`。
- 只在 WorkBuddy 桌面版 5.13.2（Windows）实测过真实宿主。Trae 适配器的协议、配置合并与命令构造有单测，并在重定向 USERPROFILE 的沙箱里端到端跑通（安装 → 管道实测 → 卸载），但未在真实 Trae 上验证；macOS / Linux 的路径解析与命令拼接有单测，也没有在真实宿主上跑过。

## 安全说明

- 全部本地：不联网、不上传、无遥测。hook 只读写数据目录里的文件。
- **安装会修改 `~/.workbuddy/settings.json`**：只在 `hooks` 键下合并 5 条 hooks（4 条 `interject_hook.py` + 1 条 `SessionStart` 的 `start_hotkey_daemon.py`），其余键和别人的 hooks 原样保留；改前备份为 `settings.json.bak-interrupt-<时间戳>`，写入临时文件并重新解析校验后再原子替换，失败回滚到原始字节。卸载（`uninstall.py`）只移除这两类条目，同样先备份。
- 插话原文会进入模型上下文，等价于你自己发的消息；`inbox.jsonl` 存的是你的原话，共享机器上注意家目录权限。`events.log` 只记元数据（长度、id、outcome、工具名），不记正文。
- hook 命令只执行那条 python 脚本并以 `exit 0` 结尾，不拼接用户输入；路径在安装时单引号转义（含空格与单引号）。
- 收件箱建议只写给你的 agent 的话；任何能写你数据目录的本地进程都能伪造插话，这超出了本工具能防的范围。

## 卸载

```bash
python adapters/workbuddy/uninstall.py          # 移除 hooks、技能、运行时、旧快捷方式、旧残留，停掉热键守护；保留数据
python adapters/workbuddy/uninstall.py --purge  # 连收件箱、游标、日志一起删
```

卸载会停止热键守护、删掉旧开始菜单快捷方式、`Startup\Interrupt Hotkey.vbs`（若存在）、计划任务 `InterjectWidget`（若存在），并结束正在跑的一次性弹窗。卸载后重启 WorkBuddy 生效。想手工恢复 settings：把 `~/.workbuddy/settings.json.bak-interrupt-*` 覆盖回去。

## 常见问题

**Q：装完 `events.log` 里一直没有 `hook.fired`？**
重启 WorkBuddy 再试；确认 `~/.workbuddy/settings.json` 的 `hooks.PreToolUse` 还在（WorkBuddy 退出时可能把文件写回旧内容，重跑 `install.py` 即可）；再到 `~/.workbuddy/logs/` 里搜 `[HookExecutor] spawn` 或 `Hook`，看引擎有没有尝试执行 hook 命令。

**Q：`hook.fired` 有，但 `outcome` 总是 `none`？**
插话没写进收件箱（`interject list` 看），或者写插话的会话不是主会话（日志里看 `skip_subagent`）。给主会话换了自定义 agent 名的话，在 `config.json` 加 `"main_agent_types": ["你的名字", "cli"]`。

**Q：按热键没反应？**
先跑 `interject daemon status`：守护没在跑就 `interject daemon start`，或重开 WorkBuddy 让 `SessionStart` 拉起。再看 `widget.log` 尾部：`hotkey.daemon.ready` 表示已待命，`hotkey.ignored` 表示按下时 WorkBuddy 不在前台，`hotkey.daemon.register_failed` 表示热键被别的程序占用（改 `config.json` 后重跑 `install.py`）；守护没起来时查 `hotkey.daemon.launcher.*` 事件（`launcher.missing` 列出所有探测过的候选路径），仍找不到可用环境变量 `INTERJECT_DAEMON_SCRIPT` 显式指定 `hotkey_daemon.pyw` 绝对路径。`interject popup` 与 `interject add "…"` 永远可用。

**Q：模型收到了插话却继续原方向？**
确认 `~/.workbuddy/skills/breakin/SKILL.md` 存在（重跑 `install.py` 会写上）；再插一条更明确、更短的。

**Q：为什么不能像聊天那样直接打断它？**
宿主没有提供往运行中的回合插入用户消息的接口；本工具只能用宿主 hooks 在边界投递。详见 [`docs/DESIGN.md`](docs/DESIGN.md) 第 1、7 节。

**Q：会不会把别的程序的 hooks 弄坏？**
不会。合并时保留其它所有键和 hooks；只认命令里含 `interject_hook.py` 的条目。卸载同样只删这些。

**Q：怎么跑测试？**
仓库根目录：`python -m unittest discover`（跑全部：interject_core + 三个适配器的 Python 测试）。Node 侧（dsh 适配器）：`node --test adapters/dsh/tests/dsh.test.mjs adapters/dsh/tests/test_apply.mjs`。全部用临时数据目录，不碰真实数据。

## Roadmap

- 更多宿主适配：任何支持「工具前拦截 / 工具后附言 / 收尾拦截 / 用户输入」四类事件的 hooks 引擎都可以按 `adapters/workbuddy/` 的形状接入；有原生 steering 的引擎（如 dsh）按 `adapters/dsh/` 的形状接入。模型侧协议（`skills/breakin/SKILL.md`）不需要改。

## English (short)

**interject** lets you cut into a running AI agent turn with a one-line correction. You write the correction through a pre-warmed low-latency hotkey popup (Windows, `Ctrl+Alt+I`, handled by a lightweight resident daemon started from WorkBuddy's `SessionStart` hook and active only while WorkBuddy is foreground), the dialog command `/breakin <text>` (the `UserPromptSubmit` hook blocks the prompt, writes it to the inbox and never sends it to the model), or a tiny CLI; a host hook delivers it at the next turn boundary as a `<user-interjection>` message, and the bundled skill tells the model to stop, restate the new direction, replan and continue. Ordinary conversation prompts never discard pending interjections; clicking a popup row's text refills its full original text into the input box, removing the source entry only for pending rows (consumed and voided rows stay struck through), while `×` always removes the entry without refilling. Pressing Enter after a refill submits a new interjection with a new id; text already injected into the model cannot be recalled, so send a new interjection to correct it. No OS autostart and no background task shown in WorkBuddy's sidebar.

Honest scope:

- A `SKILL.md` alone cannot do this. Delivery relies on host hooks (`PreToolUse` deny, `PostToolUse` additionalContext, `Stop` block, `UserPromptSubmit` keep, `SessionStart` daemon launcher).
- It cannot interrupt a streaming response or in-progress thinking. Injections take effect at tool boundaries or before the agent ends its turn.
- Three host adapters ship today: WorkBuddy desktop (tested on 5.13.2, Windows), Trae IDE / CLI (hook pipeline, hooks.json merge and PowerShell commands are unit-tested and verified in a sandboxed end-to-end run; a real Trae host is still pending user verification, see `adapters/trae/README.md`), and dsh / DeepSeek Harness (a Cordis bundle delivering via native `agent.steer()` between steps; loading verified against dsh CLI 0.3.0-rc.2, live-session delivery pending user verification, see `adapters/dsh/README.md`). The daemon and popup are Windows-only; on other platforms or without tkinter, installation degrades gracefully to CLI-only. The hotkey daemon's foreground gate is parameterized per host (config.json `foreground_proc` / `foreground_title`).
- Installing edits `~/.workbuddy/settings.json` (hooks key only, backed up first, fully reversible with `uninstall.py`) or Trae's `~/.trae/hooks.json` (CN edition: `~/.trae-cn/hooks.json`).

Install: `python adapters/workbuddy/install.py`, restart WorkBuddy, then use the hotkey or `interject add "..."`. Design notes: [`docs/DESIGN.md`](docs/DESIGN.md). Tests: `python -m unittest discover -s adapters/workbuddy/tests -v`.

## License

MIT © hhawos
