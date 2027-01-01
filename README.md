# interject

在 AI agent 任务**运行期间**插一句话，把它的方向掰回来。

按一个热键（默认 `Ctrl+Alt+I`），或者在对话框发 `/interrupt 别用方案B，改走A`，或者跑一条命令，写下「别改测试文件，只改源码」。正在跑的任务在下一个回合边界收到这句话，当作你的最新最高优先级指示：停下原方向、一句话复述、重新规划、继续。

**无常驻进程，即发即用。** 热键是开始菜单快捷方式自带的快捷键属性（Explorer 负责注册），按下才起一个一次性输入框：回车把话写进收件箱，进程立刻退出；Esc 直接退出。没有后台守护、不开机自启、不在 WorkBuddy 里留下结束不了的后台任务。每次触发的都是独立的一次性进程。

> **先说清楚它能做什么、不能做什么**
>
> - 光装一份 `SKILL.md` **做不到**运行中插话。本工具靠宿主提供的 hooks 在回合边界把插话注入模型上下文；`skills/interrupt/SKILL.md` 只定义模型收到之后怎么做。
> - **不能打断正在流式生成的 thinking / 文本。** 插话在边界生效：下一次工具调用之前（拦下该调用并说明原因）、一次工具返回之后（附加提示）、或模型准备结束回合时（阻止收尾并继续）。
> - 目前只适配了 WorkBuddy 桌面版（在 5.13.2 / Windows 上实测）。适配层是独立的，见 [Roadmap](#roadmap)。

## 目录

```
README.md
LICENSE                                  MIT
docs/DESIGN.md                           协议与生命周期：消息格式、游标、边界、为何不能打断流式 thinking
skills/interrupt/SKILL.md                模型侧「插话协议」：识别 <user-interjection>，立刻停、复述、重规划、继续
adapters/workbuddy/                      WorkBuddy 适配器（Windows / macOS / Linux）
  install.py  uninstall.py  core.py
  hooks/interject_hook.py                hook 进程：按事件名分发 deny / additionalContext / block / void
  bin/interject.py                       CLI：add / popup / stop / list / clear / status
  bin/interject_watch.py                 进度 watcher（后台任务）：把插话消费进度打到「后台任务」面板，回合结束自动退出
  widget/hotkey_popup.pyw                一次性弹窗（仅 Windows，tkinter + ctypes，无第三方依赖，无常驻）
  templates/                             interject.cmd / start_widget.vbs 模板
  tests/test_hook.py  tests/test_install.py  tests/test_popup.py  tests/test_watch.py
  README.md                              适配器细节、验证步骤、故障排查
```

## 原理（一图流）

```
  你 ──(热键弹窗 / interject popup / interject add / 对话框 /interrupt 内容)──►  inbox.jsonl   ~/.workbuddy/interrupt/
                                          │
       WorkBuddy 在每个边界触发 hooks ◄────┘
         PreToolUse        有未投递插话 → deny，理由=插话原文+指令（该工具调用被拦，模型必须重规划）
         PostToolUse       有未投递插话 → additionalContext（拼进工具结果）
         Stop              有未投递插话 → {"decision":"block"}（不许收尾，继续干）
         UserPromptSubmit  prompt 是 /interrupt … → 写收件箱，block 整条 prompt（不进模型）
                           其他 prompt（你在对话框亲自发消息）→ 残留插话全部作废
                                          │
      模型读到 <user-interjection> ──► 按 skills/interrupt/SKILL.md：立刻停 → 一句话复述 → 重规划 → 继续
```

- **队列投递，不是流式中断。** 收件箱是本地 append-only JSONL，与宿主进程无关；hook 每次是一个新进程，读收件箱和游标，投递后前移游标。
- 游标按会话隔离，每条插话对每个会话至多投递一次；`UserPromptSubmit` 或 `interject clear` 全局作废。
- hook 永不阻断：任何异常都只记日志、退出码 0；命令末尾固定 `exit 0`。
- 协议、状态机、并发与失败模式详见 [`docs/DESIGN.md`](docs/DESIGN.md)。

## 侧边栏进度（后台任务 watcher）

想在 agent 干活时看到「插话消费进度」，用一个短命的 watcher 进程把状态流打出来：

- 加载了 `interrupt` 技能的回合，模型开工前的第一个动作是用 Bash 工具以**后台任务**（`run_in_background`）启动 `python ~/.workbuddy/interrupt/app/bin/interject_watch.py`，随后照常干活。WorkBuddy 侧边栏的「后台任务」面板会实时显示它的输出。
- 输出是有变化立刻打、无变化每 1 秒心跳一行的进度快照：
  `[interject] 会话 d45a51e0 | 待消费 1 | 本会话已消费 2 | 已作废 0 | 最近投递 12:21:45 id=b9146da5 「别改测试文件…」`
  （待消费 = 该会话未消费且未作废条数；首次无游标按 hook 语义全部算待消费。会话缺省自动跟随 `events.log` 里最近活动的 `session_id`，也可 `--session <id>` 固定。）
- **回合结束自动退出，不留常驻。** `Stop` hook 放行回合时会往 `events.log` 追加一条 `turn.end`（带 `session_id`）；watcher 看到自己关注会话且 `ts_epoch ≥` 启动时刻的 `turn.end` 后打印最后一行并以 0 退出。Stop 被 block（还有插话要投递）或子代理的 Stop 不写 `turn.end`。下一回合模型再起一个新的。
- 防呆：`--max-seconds` 默认 1800 秒到点自动退出；输出管道被关闭（BrokenPipe）静默退 0；同会话已有存活 watcher 时（数据目录里的 `watch.<session>.pid`）新实例打印 `already watching pid=…` 后立即退 0，不重复起。`interject status` 也会列出正在跑的 watcher。
- **依赖模型按 skill 指示启动。** hook 无法直接往侧边栏 UI 塞内容，watcher 也不是常驻服务或宿主插件：没加载 `interrupt` 技能的会话不会自动出现进度条（可手动运行上面的命令）；每个这样的回合会短暂出现一条后台任务；回合被用户手动点停止时引擎不调放行的 Stop hook，`turn.end` 不会写，watcher 会在下一会话活动中跟随新会话、或到 `--max-seconds` 上限自行退出。

## Quickstart

环境：WorkBuddy 桌面版 5.13.2（Windows 实测）；Python 3.9+（在 3.13 上测试）；Windows 上 WorkBuddy 自身需要 Git Bash，hook 命令就跑在它里面。

```bash
git clone <你的仓库地址> interject && cd interject
python adapters/workbuddy/install.py              # 写入 hooks + 技能 + 运行时 + （Windows）热键快捷方式
python adapters/workbuddy/install.py --hotkey ctrl+alt+j   # 可选：换热键（默认 Ctrl+Alt+I）
```

然后：

1. 完全退出 WorkBuddy（托盘退出）再重新打开。
2. 新开一个任务，让它至少调用一次工具（例如「用 Bash 跑 `echo hi`」）。
3. 看 `~/.workbuddy/interrupt/events.log`：出现 `{"event": "hook.fired", "hook_event": "PreToolUse", ..., "outcome": "none"}` 说明 hook 已经在工作。
4. 任务运行时按 `Ctrl+Alt+I`（或跑 `interject popup`），输入一句明显改方向的话，回车。窗口随即关闭，`interject list` 能看到这条 `PENDING`。下一条 `hook.fired` 的 `outcome` 是 `deny`（工具调用前）或 `block`（收尾时），模型回复里应该先用一句话复述你的新指示。
5. 不想切窗口：直接在对话框发送 `/interrupt 别用方案B，改走A`。对话里会出现一条被拦下的提示（`已写入插话（id=…，待消费 N 条）`）而不是模型回复；`interject list` 里它是 `PENDING`、`source=slash`，`events.log` 记 `outcome=slash_add`。`/interrupt` 单独发返回待消费条数与用法，`/interrupt list` / `/interrupt clear` 看队列 / 清空。

装了什么：

| 位置 | 内容 |
| --- | --- |
| `~/.workbuddy/settings.json` | 合并进 4 条 hooks（`hooks` 键之外一个字节都不动；先备份为 `settings.json.bak-interrupt-<时间戳>`） |
| `~/.workbuddy/interrupt/app/` | 运行时副本（core、hook、CLI、进度 watcher、弹窗） |
| `~/.workbuddy/skills/interrupt/SKILL.md` | 模型侧插话协议 |
| 数据文件 `~/.workbuddy/interrupt/` | `inbox.jsonl`、`cursor.json`、`config.json`、`events.log`（已存在的不覆盖） |
| 开始菜单 `Programs\Interject 插话.lnk`（仅 Windows，带 tkinter 的 Python） | 快捷方式属性里的 Hotkey = `CTRL+ALT+I`；按下只启动一次弹窗，不留常驻进程 |

安装器同时清理旧版常驻方案的残留：`Startup\Interrupt Hotkey.vbs`、计划任务 `InterjectWidget`、以及正在跑的旧弹窗进程。没有开机自启项。

数据目录默认 `~/.workbuddy/interrupt`，可用环境变量 `INTERJECT_HOME` 覆盖；installer、hook、CLI、弹窗共用同一套解析。

## 热键、/interrupt 命令与 CLI

**对话框命令 `/interrupt`（WorkBuddy，免切窗口）**

- `/interrupt 别用方案B，改走A`：这行字**不会**作为新一轮对话发给模型。`UserPromptSubmit` hook 拦下整条 prompt（输出 `{"decision":"block","reason":"已写入插话（id=…，待消费 N 条）…"}`），把内容写进 `inbox.jsonl`（`source="slash"`），正在跑的回合在下一个边界照常收到 `<user-interjection>`。
- `/interrupt`（不带内容）：返回待消费条数 + 用法，同样不进模型。`/interrupt list` 看待消费列表，`/interrupt clear` 清空待消费。
- 内容两端成对的引号会去掉（`"…"`、`'…'`、`“…”`），引号里的 `"list"` / `"clear"` 当正文；支持多行。不是 `/interrupt` 开头的消息（含 `/interruptx`、句中出现 `/interrupt`）维持原行为：作废残留插话、正常对话。
- `/interrupt` 也正好是已安装技能名，WorkBuddy 会先按技能展开 prompt 再触发 hook；hook 两种形态都认（`<command-name>/interrupt</command-name>` + `<command-args>`，或原始 `/interrupt …` 文本），展开后的技能正文随整条 prompt 一起被拦下，不会进模型。协议出处与实测见 [`adapters/workbuddy/README.md`](adapters/workbuddy/README.md)。

**热键弹窗（仅 Windows，需要带 tkinter 的 Python）**

- **无常驻进程。** 全局热键由开始菜单快捷方式 `Interject 插话.lnk` 的「快捷键」属性提供，Explorer 自己注册，不需要任何守护进程。
- 按 `Ctrl+Alt+I`：启动一次 `hotkey_popup.pyw`，屏幕中下方弹出置顶输入框，标题旁显示「待消费 N 条」。`Enter` 把文本写进 `inbox.jsonl`（`source="hotkey"`）后**进程立即退出**；`Esc` 直接退出不写；空白回车不写、窗口留着。
- 也可以不等热键：`interject popup` 立刻脱离当前 shell 起一次弹窗并返回；`interject stop` 关掉当前开着的弹窗（幂等）。
- 单实例：弹窗启动时抢一个命名互斥量，已有弹窗开着就记日志、尝试把它置前，然后自己直接退出，不会双开。进程退出时删掉自己的 `widget.pid`；残留的 stale pid 文件不阻塞下次启动。
- 改热键：`python install.py --hotkey ctrl+alt+j`（会同时写回 `config.json`），或直接编辑 `~/.workbuddy/interrupt/config.json` 的 `"hotkey"` 后重跑 `install.py`。支持 `CTRL` / `ALT` / `SHIFT` + 字母 / 数字 / F1–F12，至少要有一个 CTRL 或 ALT（Windows 快捷方式热键的限制）。
- 快捷方式丢了或热键没反应：重跑 `install.py`；热键被别的程序占用时改用 `interject popup` / `interject add`。
- 隐藏启动脚本 `~/.workbuddy/interrupt/app/widget/start_widget.vbs`（快捷方式指向它）：用 `pythonw.exe` 隐藏起弹窗然后自己结束，无黑框。

**CLI（全平台）**

```bat
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" add "别改测试文件，只改源码"
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" popup
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" stop
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" list
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" clear
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" status
```

macOS / Linux 用 `~/.workbuddy/interrupt/app/bin/interject`，或任何平台都行：`python ~/.workbuddy/interrupt/app/bin/interject.py add "…"`。

- `add`（无参数时读 stdin）、`popup`（无参数时默认走这条；脱离 shell 后立即返回，已开着则提示「已打开」返回 0）、`stop`、`list`（`PENDING` / `consumed` / `voided`）、`clear`（全部作废，历史保留）、`status`（待消费数、热键、弹窗是否在跑、进度 watcher 是否在跑、`widget.log` 与 `events.log` 尾部）。
- `popup` 仅 Windows；其它平台明确报错并返回非 0（用 `add`）。
- 进度 watcher：`python ~/.workbuddy/interrupt/app/bin/interject_watch.py [--session <id>] [--max-seconds 1800] [--interval 0.25] [--heartbeat 1.0]`，通常由模型按 skill 指示以后台任务方式启动，见上一节。

**平台降级**：热键弹窗仅 Windows。macOS / Linux、或者 Windows 上找不到带 tkinter 的 Python 时，`install.py` 不报错，打印提示并降级为纯 CLI 模式（不创建快捷方式）。`--autostart` / `--no-autostart` 已废弃，只为兼容旧脚本保留，只会打印废弃提示并照常清理旧残留。

## 限制（如实）

- **不能打断正在流式生成的 thinking / 文本**；插话只在回合边界生效：下一个工具调用前、一次工具返回后、回合结束前。机理见 [`docs/DESIGN.md`](docs/DESIGN.md) 第 7 节。
- 整个回合都不调用工具且已经结束时，插话留在收件箱，等该会话下一次边界；你在对话框里直接发新消息会让残留插话作废。
- `/interrupt` 走同一条队列与边界，不能打断正在流式生成的 thinking / 文本；空闲时发 `/interrupt` 写下的插话没有回合可注入，下一条普通消息会把它作废。桌面端「回合运行中输入框能不能发送」取决于 WorkBuddy UI（有的版本会把运行中发的消息排队到回合结束才提交），这一步没有自动化端到端验证；若被排队，就改用热键或 `interject add`。
- 你手动点「停止」时，引擎会丢弃 `Stop` hook 的 block，插话留在队列，等下次工具调用再注入。
- **子代理不消费也不接收插话**（子代理事件带父会话 id，让它消费会吞掉消息）；纠正发生在主会话的下一步。
- 作废是全局的：任意会话里你在对话框发新消息，都会作废当前所有待消费插话。
- hook 每次调用是一个新 Python 进程。经 Git Bash 实测 8 次为 209–253 ms（中位 217 ms），空闲后首次最高约 0.5 s，这笔开销加到每个工具调用上。介意的话可以在 `settings.json` 里删掉 `hooks.PostToolUse`，或只在需要时安装。
- 注入文本是提示，不是硬约束：模型偶尔会无视「立刻停」。重新插一条更明确的通常管用。
- 进度 watcher 依赖 agent 按 `skills/interrupt/SKILL.md` 的指示在开工前用后台任务启动；hook 无法直接往侧边栏 UI 塞内容。没加载该技能的会话不会自动出现进度条；每个生效回合会短暂出现一条后台任务（随回合结束自行退出，不留常驻）。回合被手动点停止时没有 `turn.end`，watcher 要等下一会话活动或 `--max-seconds` 上限才退出。
- Windows 上依赖 Git Bash；hook 命令里写的是安装时选中的 Python 绝对路径，换 / 升级 Python 后要重跑 `install.py`。
- 只在 WorkBuddy 桌面版 5.13.2（Windows）实测。macOS / Linux 的路径解析与命令拼接有单测，但没有在真实宿主上跑过。

## 安全说明

- 全部本地：不联网、不上传、无遥测。hook 只读写数据目录里的文件。
- **安装会修改 `~/.workbuddy/settings.json`**：只在 `hooks` 键下追加 4 条指向 `interject_hook.py` 的条目，其余键和别人的 hooks 原样保留；改前备份为 `settings.json.bak-interrupt-<时间戳>`，写入临时文件并重新解析校验后再原子替换，失败回滚到原始字节。卸载（`uninstall.py`）只移除带 `interject_hook.py` 的条目，同样先备份。
- 插话原文会进入模型上下文，等价于你自己发的消息；`inbox.jsonl` 存的是你的原话，共享机器上注意家目录权限。`events.log` 只记元数据（长度、id、outcome、工具名），不记正文。
- hook 命令只执行那条 python 脚本并以 `exit 0` 结尾，不拼接用户输入；路径在安装时单引号转义（含空格与单引号）。
- 收件箱建议只写给你的 agent 的话；任何能写你数据目录的本地进程都能伪造插话，这超出了本工具能防的范围。

## 卸载

```bash
python adapters/workbuddy/uninstall.py          # 移除 hooks、技能、运行时、开始菜单快捷方式、旧残留；保留数据
python adapters/workbuddy/uninstall.py --purge  # 连收件箱、游标、日志一起删
```

卸载会删掉开始菜单快捷方式、`Startup\Interrupt Hotkey.vbs`（若存在）、计划任务 `InterjectWidget`（若存在），并结束正在跑的弹窗。卸载后重启 WorkBuddy 生效。想手工恢复 settings：把 `~/.workbuddy/settings.json.bak-interrupt-*` 覆盖回去。

## 常见问题

**Q：装完 `events.log` 里一直没有 `hook.fired`？**
重启 WorkBuddy 再试；确认 `~/.workbuddy/settings.json` 的 `hooks.PreToolUse` 还在（WorkBuddy 退出时可能把文件写回旧内容，重跑 `install.py` 即可）；再到 `~/.workbuddy/logs/` 里搜 `[HookExecutor] spawn` 或 `Hook`，看引擎有没有尝试执行 hook 命令。

**Q：`hook.fired` 有，但 `outcome` 总是 `none`？**
插话没写进收件箱（`interject list` 看），或者写插话的会话不是主会话（日志里看 `skip_subagent`）。给主会话换了自定义 agent 名的话，在 `config.json` 加 `"main_agent_types": ["你的名字", "cli"]`。

**Q：按热键没反应？**
先确认快捷方式还在：`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Interject 插话.lnk` 的「属性 → 快捷键」里是 `Ctrl+Alt+I`（重跑 `install.py` 会重建）。再直接跑 `interject popup` 看弹窗能不能起来、`interject status` 看弹窗状态与 `widget.log` 尾部。弹窗只在按下那一刻存在，平时查不到常驻进程是正常的。改用 `interject add "…"` 永远可用。

**Q：模型收到了插话却继续原方向？**
确认 `~/.workbuddy/skills/interrupt/SKILL.md` 存在（重跑 `install.py` 会写上）；再插一条更明确、更短的。

**Q：为什么不能像聊天那样直接打断它？**
宿主没有提供往运行中的回合插入用户消息的接口；本工具只能用宿主 hooks 在边界投递。详见 [`docs/DESIGN.md`](docs/DESIGN.md) 第 1、7 节。

**Q：会不会把别的程序的 hooks 弄坏？**
不会。合并时保留其它所有键和 hooks；只认命令里含 `interject_hook.py` 的条目。卸载同样只删这些。

**Q：怎么跑测试？**
仓库根目录：`python -m unittest discover -s adapters/workbuddy/tests -v`。全部用临时 `INTERJECT_HOME`，不碰真实数据。

## Roadmap

- `adapters/dsh/`：DeepSeek Harness 插件适配（规划中，本仓库暂未包含）。
- 更多宿主适配：任何支持「工具前拦截 / 工具后附言 / 收尾拦截 / 用户输入」四类事件的 hooks 引擎都可以按 `adapters/workbuddy/` 的形状接入，模型侧协议（`skills/interrupt/SKILL.md`）不需要改。

## English (short)

**interject** lets you cut into a running AI agent turn with a one-line correction. You write the correction through a one-shot hotkey popup (Windows, `Ctrl+Alt+I`, started by a Start Menu shortcut's Hotkey property), the dialog command `/interrupt <text>` (the `UserPromptSubmit` hook blocks the prompt, writes it to the inbox and never sends it to the model), or a tiny CLI; a host hook delivers it at the next turn boundary as a `<user-interjection>` message, and the bundled skill tells the model to stop, restate the new direction, replan and continue. No resident process: the popup starts on demand, writes the inbox on Enter and exits at once; there is no autostart and nothing lingers in the background. While a turn runs, the skill also has the agent start a short-lived background watcher (`bin/interject_watch.py`) that prints one progress line per second (pending / consumed / voided / last delivery) into the sidebar background-task panel and exits by itself when the Stop hook releases the turn (`turn.end` event).

Honest scope:

- A `SKILL.md` alone cannot do this. Delivery relies on host hooks (`PreToolUse` deny, `PostToolUse` additionalContext, `Stop` block, `UserPromptSubmit` void).
- It cannot interrupt a streaming response or in-progress thinking. Injections take effect at tool boundaries or before the agent ends its turn.
- Only the WorkBuddy desktop adapter (tested on 5.13.2, Windows) ships today. The popup is Windows-only; on other platforms or without tkinter, installation degrades gracefully to CLI-only.
- Installing edits `~/.workbuddy/settings.json` (hooks key only, backed up first, fully reversible with `uninstall.py`).

Install: `python adapters/workbuddy/install.py`, restart WorkBuddy, then use the hotkey or `interject add "..."`. Design notes: [`docs/DESIGN.md`](docs/DESIGN.md). Tests: `python -m unittest discover -s adapters/workbuddy/tests -v`.

## License

MIT © hhawos
