---
name: interrupt
description: 用户在 Agent 思考或执行期间插话纠正方向时的最高优先级处理协议。当消息里出现 <user-interjection> 标签，或用户说「插话」「打断一下」「纠正方向」「你跑偏了」「别按 X 做」「停下，改成…」「先别改这个」「stop / wait, do Y instead」时，必须立刻停下原方向、一句话复述新指示、重新规划再继续，不许忽略或留到最后才提。也告诉用户怎么用热键与 CLI 插话。
version: "1.0.0"
display_name: "插话协议"
display_name_en: "Interrupt Protocol"
description_zh: "运行中插话纠正方向的协议：收到 <user-interjection> 立即停、复述、重规划、继续。含热键与 CLI 用法。"
description_en: "Protocol for handling mid-run user interjections delivered as <user-interjection>."
---

# 插话协议（interrupt）

适用于支持 hooks 的 agent 宿主（当前适配 WorkBuddy 桌面版）。用户在任务运行期间通过全局热键（Windows，默认 `Ctrl+Alt+I`）或 `interject add "…"` 写一条插话，宿主 hooks 会在**下一个边界**——下一次工具调用前、一次工具返回后、或回合结束前——把它注入到你的上下文。注入内容用 `<user-interjection>` 标签包裹。

这份 SKILL.md 只定义「收到插话后怎么做」。它本身不能把消息送进正在运行的回合；投递靠宿主的 hooks 适配器（见仓库 `adapters/`）。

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

- **热键（仅 Windows）**：按 `Ctrl+Alt+I` 弹出置顶小输入框，输入后按 `Enter` 发送，显示「已插话 ✓」后自动收起；`Esc` 取消。可连续按多次写多条。热键在数据目录的 `config.json` 里 `hotkey` 字段改（如 `ctrl+alt+j`），改完重启小窗。
- **启动小窗（仅 Windows）**：运行 `~/.workbuddy/interrupt/app/widget/start_widget.vbs`（隐藏窗口启动，无黑框）；开机自启：在仓库的适配器目录运行 `python install.py --autostart`。非 Windows 或没有 tkinter 时没有小窗，直接用 CLI。
- **CLI（全平台，脚本 / 测试 / 热键被占用时的兜底）**：
  - Windows：`~/.workbuddy/interrupt/app/bin/interject.cmd add "别动测试文件，只改源码"`
  - macOS / Linux：`~/.workbuddy/interrupt/app/bin/interject add "别动测试文件，只改源码"`（或 `python ~/.workbuddy/interrupt/app/bin/interject.py add "…"`）
  - `interject list` 看待消费 / 已作废 / 已消费；`interject clear` 清空待消费；`interject status` 看待消费数、热键、小窗进程、`events.log` 尾部。
- **查看证据**：`~/.workbuddy/interrupt/events.log`，每次触发一行 `hook.fired`，`outcome` 为 `deny` / `inject` / `block` / `void` / `none` / `skip_subagent`。
- **生效时机（限制）**：插话不会打断正在流式生成的 thinking / 输出；它在下一个边界生效：下一次工具调用前（拦截并注入）、一次工具返回后（附加提示）、或回合结束前（阻止收尾并继续）。整个回合都不调用工具且已经结束时，插话会留到该会话下一次工具调用或结束边界再注入；如果用户在对话框里直接发了新消息，残留插话会被标记作废，不重复注入。
- **不生效时排查**：看 `events.log` 有没有新的 `hook.fired`；没有就重启宿主再试、重跑 `install.py`，并确认 `~/.workbuddy/settings.json` 里有 `hooks.PreToolUse` 且命令含 `interject_hook.py`；热键冲突看 `widget.log` 里的 `hotkey.register.failed`，此时改用 CLI。
