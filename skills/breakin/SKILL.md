---
name: breakin
description: 用户在 Agent 思考或执行期间插话纠正方向时的最高优先级处理协议。当消息里出现 <user-interjection> 标签，或用户说「插话」「打断一下」「纠正方向」「你跑偏了」「别按 X 做」「停下，改成…」「先别改这个」「stop / wait, do Y instead」时，必须立刻停下原方向、一句话复述新指示、重新规划再继续，不许忽略或留到最后才提。也告诉用户怎么用热键、`/breakin` 命令与 CLI 插话。
version: "1.4.0"
display_name: "插话协议"
display_name_en: "Break-in Protocol"
description_zh: "运行中插话纠正方向的协议：收到 <user-interjection> 立即停、复述、重规划、继续。含热键、/breakin 命令与 CLI 用法。"
description_en: "Protocol for handling mid-run user interjections delivered as <user-interjection>."
---

# 插话协议（breakin）

适用于支持 hooks 的 agent 宿主（当前适配 WorkBuddy 桌面版）。用户在任务运行期间通过热键（Windows，默认 `Ctrl+Alt+I`，仅 WorkBuddy 前台生效，随会话启动待命）、对话框里的 `/breakin 内容` 命令、或 `interject add "…"` 写一条插话，宿主 hooks 会在**下一个边界**——下一次工具调用前、一次工具返回后、或回合结束前——把它注入到你的上下文。注入内容用 `<user-interjection>` 标签包裹。

`/breakin` 命令在 `UserPromptSubmit` hook 里被拦下并转写进收件箱，**不会**作为新一轮对话发给模型；所以模型只会看到 `<user-interjection>`，看不到 `/breakin` 这行字本身。（曾用名 `/interrupt`，已让位给宿主自己的同名命令，hook 不再匹配。）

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

- **热键（仅 Windows，随 WorkBuddy 启动即待命）**：一个轻量 `pythonw` 守护由 `SessionStart` hook 拉起（不是后台任务，不显示在侧边栏，无系统开机自启），启动时预热好弹窗 UI，按 `Ctrl+Alt+I` 近乎即时弹出。**仅 WorkBuddy 前台生效**，其它软件前台时按键被忽略。按会话隔离，新对话不显示旧对话历史。面板上方显示当前会话最近 7 条插话及状态，已消费和历史已作废的条目加删除线灰显；待消费 / 已消费 / 已作废三种状态的行都可点正文，把该条**完整原文**回填下方输入框（聚焦并全选，方便改写或直接回车）。待消费行点正文同时按删除处理原条目（写 `deleted` 与 `voided`，行立即消失，是移动不是复制）；已消费 / 已作废行点正文只回填，原条目保留在列表里划掉，`cursor.json` 不变。点右侧 `×` 在任意状态都只删除该条目，不动输入框。回填后按 `Enter` 以新 id 写入一条新插话（当前会话、待消费），原条目不会复活；已经注入模型的历史无法撤回，只能发新插话纠正。`inbox.jsonl` 历史保留，弹窗保持打开；下方输入框按 `Enter` 即写入收件箱并隐藏弹窗、守护继续待命；`Esc` 隐藏不写；再按一次就是新的一次。改热键：编辑数据目录 `config.json` 的 `hotkey` 字段（如 `ctrl+alt+j`）后重跑 `install.py`，或直接 `python install.py --hotkey ctrl+alt+j`。守护状态看 `interject daemon status`。
- **对话框命令 `/breakin`（WorkBuddy，免切窗口）**：在对话输入框直接发送 `/breakin 别用方案B，改走A`。这行字不会变成新一轮对话：`UserPromptSubmit` hook 把它拦下，内容写进收件箱（`source="slash"`），正在跑（或下一个到达边界）的回合照常收到 `<user-interjection>`。`/breakin` 不带内容只返回待消费条数与用法；`/breakin list` 看待消费；`/breakin clear` 清空待消费；内容两端成对的引号会被去掉。同名的 `breakin` 技能也在斜杠补全里，发送后被 hook 拦下，不会执行技能正文。
- **手动打开弹窗 / 守护管理**：`interject popup` 起一次弹窗（守护待命时提示已预热、不重复弹窗）；`interject stop` 关掉一次性弹窗（不动守护）；`interject daemon start|stop|status` 管理驻留热键守护。
- **CLI（全平台，脚本 / 测试 / 非 Windows 的兜底）**：
  - Windows：`~/.workbuddy/interrupt/app/bin/interject.cmd add "别动测试文件，只改源码"`
  - macOS / Linux：`~/.workbuddy/interrupt/app/bin/interject add "别动测试文件，只改源码"`（或 `python ~/.workbuddy/interrupt/app/bin/interject.py add "…"`）
  - `interject list` 看待消费 / 已作废 / 已消费；`interject clear` 清空待消费；`interject status` 看待消费数、热键、弹窗状态、`widget.log` 与 `events.log` 尾部。
- **查看证据**：`~/.workbuddy/interrupt/events.log`，每次触发一行 `hook.fired`，`outcome` 为 `deny` / `inject` / `block` / `kept` / `none` / `skip_subagent`；`/breakin` 命令记 `slash_add` / `slash_status` / `slash_list` / `slash_clear`。热键延迟看 `widget.log` 的 `hotkey.pressed` → `popup.shown`（均带 `ts_epoch`）。
- **生效时机（限制）**：插话不会打断正在流式生成的 thinking / 输出；它在下一个边界生效：下一次工具调用前（拦截并注入）、一次工具返回后（附加提示）、或回合结束前（阻止收尾并继续）。整个回合都不调用工具且已经结束时，插话会留到该会话下一次工具调用或结束边界再注入；用户在对话框里发普通消息**不会**清掉待消费插话（`UserPromptSubmit` 记 `outcome=kept`）。只有弹窗点「待消费」行正文回填、点 `×` 或显式 `clear`（`/breakin clear` / `interject clear`）才清除待消费插话。
- **不生效时排查**：看 `events.log` 有没有新的 `hook.fired`；没有就重启宿主再试、重跑 `install.py`，并确认 `~/.workbuddy/settings.json` 里有 `hooks.PreToolUse` 且命令含 `interject_hook.py`；热键没反应就跑 `interject daemon status`，再看 `widget.log` 尾部是否有 `hotkey.daemon.ready` / `hotkey.ignored`（WorkBuddy 不在前台）/ `hotkey.daemon.register_failed`（热键冲突），此时改用 `interject popup` / `interject add "…"`。
