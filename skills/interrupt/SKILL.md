---
name: interrupt
description: 用户在 Agent 思考或执行期间插话纠正方向时的最高优先级处理协议。当消息里出现 <user-interjection> 标签，或用户说「插话」「打断一下」「纠正方向」「你跑偏了」「别按 X 做」「停下，改成…」「先别改这个」「stop / wait, do Y instead」时，必须立刻停下原方向、一句话复述新指示、重新规划再继续，不许忽略或留到最后才提。也告诉用户怎么用热键、`/interrupt` 命令与 CLI 插话。
version: "1.3.0"
display_name: "插话协议"
display_name_en: "Interrupt Protocol"
description_zh: "运行中插话纠正方向的协议：收到 <user-interjection> 立即停、复述、重规划、继续。含热键、/interrupt 命令与 CLI 用法。"
description_en: "Protocol for handling mid-run user interjections delivered as <user-interjection>."
---

# 插话协议（interrupt）

适用于支持 hooks 的 agent 宿主（当前适配 WorkBuddy 桌面版）。用户在任务运行期间通过全局热键（Windows，默认 `Ctrl+Alt+I`）、对话框里的 `/interrupt 内容` 命令、或 `interject add "…"` 写一条插话，宿主 hooks 会在**下一个边界**——下一次工具调用前、一次工具返回后、或回合结束前——把它注入到你的上下文。注入内容用 `<user-interjection>` 标签包裹。

`/interrupt` 命令在 `UserPromptSubmit` hook 里被拦下并转写进收件箱，**不会**作为新一轮对话发给模型；所以模型只会看到 `<user-interjection>`，看不到 `/interrupt` 这行字本身。

这份 SKILL.md 定义「收到插话后怎么做」，也规定技能生效时开工前先起一个后台进度 watcher。它本身不能把消息送进正在运行的回合；投递靠宿主的 hooks 适配器（见仓库 `adapters/`）。

## 开工前先起进度 watcher（后台任务）

本 skill 生效时，**开始干活前的第一个动作**是用后台任务方式启动插话消费进度 watcher，然后再干自己的活：

- 调用 WorkBuddy 的 Bash 工具，`run_in_background: true`，命令：
  `python "$HOME/.workbuddy/interrupt/app/bin/interject_watch.py"`
  （数据目录被 `INTERJECT_HOME` 覆盖时改用该目录下的 `app/bin/interject_watch.py`；Git Bash 里 `$HOME` 可用，也可直接写 `~/.workbuddy/interrupt/app/bin/interject_watch.py`。）
- 它在「后台任务」面板打印进度，每行形如
  `[interject] 会话 d45a51e0 | 待消费 1 | 本会话已消费 2 | 已作废 0 | 最近投递 12:21:45 id=b9146da5 「…」`；
  有变化立刻打印，无变化每 1 秒心跳一行。会话缺省自动跟随 `events.log` 里最近活动的 `session_id`（也可加 `--session <id>`）。
- **不要手动停它，也不要 kill。** 回合真正结束（Stop hook 放行）时会写一条 `turn.end`，watcher 看到后自己以 0 退出；另有 `--max-seconds` 默认 1800 秒的上限兜底。
- **同一会话已在跑就不重复起。** 若输出 `already watching pid=…`，说明本会话已有 watcher 在跑，直接继续干活。
- 这是本 skill 唯一的后台任务，不要为它再起别的常驻进程。没加载本 skill 的会话不会自动出现这条进度（用户可手动运行上面的命令）。

## 识别

只要当前回合里出现下面任意一种，就算收到插话：

- 一条 `<user-interjection ts="…" source="…">…</user-interjection>` 消息（可能多条，按 `ts` 升序排列）。
- 工具报错里带 `PreToolUse:<工具> hook blocked this tool call: <user-interjection …>`，说明被拦下的那个工具调用不再是用户想要的。
- 回合继续的提示里带 `Stop hook feedback:` 且内容含 `<user-interjection>`，说明用户在你准备收尾时改了方向。

## 处理协议（最高优先级，覆盖此前的计划）

1. **立刻停。** 放弃当前方向：不要继续原计划，不要先执行被拦下的工具调用，不要「先把手上这一步做完再改」。
2. **一句话复述。** 用一句话确认你理解到的调整，例如「收到插话：不再改测试文件，只改 `src/app.py`」。不要长篇解释，不要道歉堆砌。
3. **重新规划。** 基于插话重排剩余步骤；已经过时的待办标为作废（有任务清单就更新它），不要保留失效的中间结论。
4. **继续做。** 复述完直接按新方向执行，不要停下来等用户再确认，除非插话本身有歧义到无法行动。
5. **新指示优先。** 插话晚于此前所有用户消息，冲突时以插话为准。多条插话按 `ts` 顺序理解，互相矛盾时取最后一条，并在复述里点明。

## 禁止

- 禁止忽略插话或只在最终总结里补一句「另外你提到……」。
- 禁止把插话当作普通参考信息，继续按原计划跑完。
- 禁止在收到插话后仍输出与原方向一致的下一步工具调用。
- 禁止伪造插话：没有 `<user-interjection>` 标签时，不要假装收到过。

## 给用户的用法（用户问「怎么插话」时照此回答）

路径里的 `~` 指当前用户主目录；数据目录默认 `~/.workbuddy/interrupt`（可用环境变量 `INTERJECT_HOME` 覆盖，本协议出现的所有数据文件都在这个目录下）。

- **热键（仅 Windows，无常驻进程）**：按 `Ctrl+Alt+I` 会启动一次性弹窗（由开始菜单快捷方式 `Interject 插话.lnk` 的快捷键属性触发，Explorer 注册，没有后台进程）。输入后按 `Enter` 即写入收件箱并立刻退出；`Esc` 直接退出不写；再按一次就是新的一次。改热键：编辑数据目录 `config.json` 的 `hotkey` 字段（如 `ctrl+alt+j`）后重跑 `install.py`，或直接 `python install.py --hotkey ctrl+alt+j`。不开机自启，也不在宿主里留下后台任务。
- **对话框命令 `/interrupt`（WorkBuddy，免切窗口）**：在对话输入框直接发送 `/interrupt 别用方案B，改走A`。这行字不会变成新一轮对话：`UserPromptSubmit` hook 把它拦下，内容写进收件箱（`source="slash"`），正在跑（或下一个到达边界）的回合照常收到 `<user-interjection>`。`/interrupt` 不带内容只返回待消费条数与用法；`/interrupt list` 看待消费；`/interrupt clear` 清空待消费；内容两端成对的引号会被去掉。同名的 `interrupt` 技能也在斜杠补全里，发送后被 hook 拦下，不会执行技能正文。
- **手动打开弹窗 / 关闭**：`interject popup` 起一次弹窗（已开着会提示已打开）；`interject stop` 关掉当前开着的弹窗。
- **CLI（全平台，脚本 / 测试 / 非 Windows 的兜底）**：
  - Windows：`~/.workbuddy/interrupt/app/bin/interject.cmd add "别动测试文件，只改源码"`
  - macOS / Linux：`~/.workbuddy/interrupt/app/bin/interject add "别动测试文件，只改源码"`（或 `python ~/.workbuddy/interrupt/app/bin/interject.py add "…"`）
  - `interject list` 看待消费 / 已作废 / 已消费；`interject clear` 清空待消费；`interject status` 看待消费数、热键、弹窗状态、进度 watcher 是否在跑、`widget.log` 与 `events.log` 尾部。
- **进度 watcher（侧边栏「后台任务」面板）**：`python ~/.workbuddy/interrupt/app/bin/interject_watch.py [--session <id>] [--max-seconds 1800]`。加载本 skill 的回合开始时 agent 会自动用后台任务方式起它；有变化立刻打印一行进度、无变化每 1 秒一行，回合结束（`turn.end`）自动退 0，同会话已有存活实例时打印 `already watching pid=…` 退 0。可随时手动运行查看当前进度。
- **查看证据**：`~/.workbuddy/interrupt/events.log`，每次触发一行 `hook.fired`，`outcome` 为 `deny` / `inject` / `block` / `void` / `none` / `skip_subagent`；`/interrupt` 命令记 `slash_add` / `slash_status` / `slash_list` / `slash_clear`；Stop 放行结束回合时另记一行 `turn.end`（带 `session_id`，供 watcher 判断退出）。
- **生效时机（限制）**：插话不会打断正在流式生成的 thinking / 输出；它在下一个边界生效：下一次工具调用前（拦截并注入）、一次工具返回后（附加提示）、或回合结束前（阻止收尾并继续）。整个回合都不调用工具且已经结束时，插话会留到该会话下一次工具调用或结束边界再注入；如果用户在对话框里直接发了新消息，残留插话会被标记作废，不重复注入。
- **不生效时排查**：看 `events.log` 有没有新的 `hook.fired`；没有就重启宿主再试、重跑 `install.py`，并确认 `~/.workbuddy/settings.json` 里有 `hooks.PreToolUse` 且命令含 `interject_hook.py`；热键没反应就看开始菜单快捷方式 `Interject 插话.lnk` 是否还在、属性里的快捷键是否为 `Ctrl+Alt+I`，或 `widget.log` 最后几行，此时改用 `interject popup` / `interject add "…"`。
