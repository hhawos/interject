# interject 设计说明：协议与生命周期

本文说明 interject 的数据模型、投递协议、边界条件和已知取舍。实现见 `interject_core/`（宿主无关核心包）与 `adapters/workbuddy/`、`adapters/trae/`（宿主胶水与安装器）。

## 1. 问题与约束

用户希望在 agent 思考或执行期间补一句「方向不对，改成 X」。宿主（WorkBuddy 桌面版）没有提供「往运行中的回合插入用户消息」的接口，但提供了 hooks：在固定事件点调用外部命令，命令可以通过 stdout 返回 JSON 影响引擎行为。

所以 interject 不去碰对话流，而是：

1. 把用户的话写进一个**本地收件箱**（append-only JSONL），与宿主进程完全解耦；
2. 由 hooks 在**下一个回合边界**把收件箱里未投递的条目取出来，包装成带 `<user-interjection>` 标签的注入文本；
3. 模型按 `skills/breakin/SKILL.md` 的协议处理：立刻停、复述、重规划、继续。

一句话：**插话是队列投递，不是流式中断。** 纯 SKILL.md 做不到运行中插话，必须有宿主 hooks 这个投递通道。

## 2. 数据模型

数据目录：默认按宿主区分（WorkBuddy `~/.workbuddy/interrupt`、Trae `~/.trae/interrupt`，由各适配器胶水在 import 时声明；都没有时回退 `~/.interject/interrupt`）。环境变量 `INTERJECT_HOME` 可全局覆盖（所有宿主共用这一个变量；默认值分宿主，不会串数据）。`core.data_dir()` 是唯一解析点，hook、CLI、弹窗、安装器共用。

### inbox.jsonl

每行一条插话，只追加：

```json
{"id": "9f2c1a7b3d40", "ts": 1798776000.123, "text": "别改测试文件，只改源码", "source": "hotkey", "sid": "sess-A"}
```

| 字段 | 含义 |
| --- | --- |
| `id` | 12 位十六进制随机串，投递与作废的唯一键 |
| `ts` | epoch 秒（float），多条按 `(ts, id)` 升序投递 |
| `text` | 用户原文，已 `strip()`，不允许空 |
| `source` | `hotkey` / `cli` / `slash`（对话框 `/breakin` 命令）/ 其它调用方自定义 |
| `sid` | 归属会话 id；`""` 表示未归属，旧行缺 `sid` 也按未归属处理 |

读取时容错：坏行跳过、重复 id 只取第一条、空 text 丢弃、超过 1000 行时裁剪最旧的。裁剪由 `add_interjection` 在加锁后执行。

`owner_session(entry, st)` 是唯一的归属判定：优先 `entry.sid`；若为空，看是否有会话的 `consumed` 含该 id（旧数据），归最近更新的那个会话；再无则 `None`（未归属，可被任一会话认领）。

### cursor.json

```json
{
  "version": 1,
  "voided": ["id1", "id2"],
  "deleted": ["id2"],
  "sessions": {
    "<session_id>": {"consumed": ["id3"], "updated": 1798776000.0}
  }
}
```

- `voided`：全局作废的 id（显式 `interject clear` / `/breakin clear`，或历史版本遗留的自动作废；普通对话消息不再写这里）。弹窗点 `×` 也会写这里。
- `deleted`：用户在弹窗点「待消费」行正文回填或点 `×` 手动移走的 id；同时一定在 `voided` 里，列表直接过滤这些 id，使其立即消失。已消费 / 已作废行点正文只回填，不写 `deleted` 或 `voided`。
- `sessions[sid].consumed`：该会话已投递的 id。
- 三个 id 列表各保留最近 800 个 id，会话记录最多保留最近更新的 60 个，避免文件无限增长。读旧 cursor 时缺 `deleted` 视为空列表。

一条插话对某个会话 `sid` 是 **pending（待投递）** 当且仅当：`owner_session(entry, st) ∈ {None, sid}` 且 `id ∉ voided ∪ deleted` 且 `id ∉ sessions[sid].consumed`。

`pending_all` / `void_pending` 使用同一范围（未传 `sid` 时从 `events.log` 推断当前会话）。`void_pending` 现在仅供显式 clear 调用，普通 `UserPromptSubmit` 不再触碰它；未归属条目由第一次投递它的 hook 调用 `claim_entries` 写回 `sid` 认领，之后只对那个会话可见。弹窗提交、CLI `add` 和 `/breakin` 都只在 `events.log` 最近一条带 `session_id` 的事件距今不超过 120 秒时写入 `sid`，否则留空，避免空闲预写插话误绑到上个会话。

### 其它文件

| 文件 | 用途 |
| --- | --- |
| `config.json` | `{"hotkey": "ctrl+alt+i"}`；可加 `"main_agent_types": [...]` 覆盖主会话 agent 名单 |
| `events.log` | hook / CLI 审计日志，每行一个 JSON；超过 512 KB 轮转为 `events.log.1` |
| `widget.log` | 守护与弹窗日志（仅 Windows）：`hotkey.daemon.start` / `ready` / `hotkey.pressed` / `hotkey.ignored` / `popup.shown` / `popup.hide` / `popup.submit` / `popup.delete` / `popup.delete.click` / `popup.recycle` / `popup.cancel` / `popup.exit` 等 |
| `install.log` | 安装 / 卸载结果 |
| `state.lock` | 跨进程互斥用的锁文件（见 §6） |
| `daemon.pid` | 热键守护进程号，守护存活期间存在；退出时由它自己删除 |
| `widget.pid` | 弹窗或守护进程号，弹窗/守护存活期间存在；退出时由它自己删除 |

### 输入通道：随 WorkBuddy 启动的轻量驻留热键守护

WorkBuddy 的 `SessionStart` hook 调用 `bin/start_hotkey_daemon.py`：检查 `daemon.pid` 与命名互斥量，守护已在跑就直接返回 0（实测 <0.2s）；否则按多候选解析定位 `hotkey_daemon.pyw`（`INTERJECT_DAEMON_SCRIPT` env 显式覆盖优先，其次启动器脚本目录、`interject_core` 包目录各层相邻的 `widget/`，全不命中再在 app 目录树两层深内 glob 搜索；解析自 runtime.resolve_script，`popup_script_path` 同规则走 `INTERJECT_POPUP_SCRIPT`），找不到时 `widget.log` 记 `launcher.missing` 并列出全部探测过的候选路径，找到则以 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW` 拉起，最多等 1s 确认 `daemon.pid` 与 `widget.log` 里的 `hotkey.daemon.ready`。守护不是后台任务工具启动的，不显示在 WorkBuddy 侧边栏，也没有系统开机自启项；旧开始菜单 `Interject 插话.lnk` 由安装器删除，避免 Explorer 与 `RegisterHotKey` 争抢同一快捷键。

守护的生命周期：

1. 抢两个命名互斥量 `Local\interject_daemon_<数据目录 sha1 前 12 位>`（单实例）与 `Local\interject_popup_<同前缀>`（与一次性弹窗互斥）；拿不到则记日志并退出码 0。写 `daemon.pid` 与 `widget.pid`。
2. 一次性创建隐藏 Tk root 与可复用的 `PopupUI`（定义在 `hotkey_popup.pyw`，一次性弹窗入口 `hotkey_popup.main()` 复用同一实现）：顶层置顶面板，上方是当前会话最近 7 条插话的可滚动列表（`[来源|状态] 时间 摘要`），下方是原输入框（自动聚焦、显示当前会话待消费条数）。记 `hotkey.daemon.ready`，进入 `root.mainloop()` 待命。
3. 独立线程 `RegisterHotKey(None, 1, MOD_CONTROL|MOD_ALT, VK_I)` + `GetMessageW` 循环。收到热键时先做前台判定：`GetForegroundWindow()` → `GetWindowThreadProcessId` → `core.process_image()` 取进程名，等于 `foreground_proc`（解析顺序：env `INTERJECT_FOREGROUND_PROC` → config.json → 默认 `workbuddy-app`；Trae 安装器写 `Trae`）或窗口标题包含 `foreground_title`（env `INTERJECT_FOREGROUND_TITLE` → config.json → 默认 `workbuddy`；Trae 写 `trae`）才放行；否则记 `hotkey.ignored` 并忽略（不弹窗，也不吞别的软件的按键）。放行则记 `hotkey.pressed`（带 `ts_epoch`），经 `root.after(0, ...)` 切回 Tk 主线程调用 `ui.show()`，记 `popup.shown`（带 `ts_epoch`）。注册失败（热键被占用）或非 Windows / 缺 tkinter 时优雅退出并记日志，CLI 与 `interject popup` 仍可用。
4. 列表只读 `inbox.jsonl` + `cursor.json`，按会话隔离，新对话不显示旧对话历史。当前会话只认 `events.log` 最近一条带 `session_id` 且距今不超过 120 秒的事件，否则留空未归属。列表保留 `owner_session ∈ {None, sid}` 且 `id ∉ deleted` 的条目；`id ∈ voided` 标「已作废」、`id ∈ sessions[sid].consumed` 标「已消费」，两者用 Tk `overstrike=True` 加删除线并灰显，其余标「待消费」正常高亮。三种状态的正文 Label 都可点击：取 `inbox.jsonl` 原始条目的完整 `text`（不是截断 `summary`）填入输入框、聚焦并全选，记 `popup.recycle`（带 `status` 与 `removed`）；仅 `status == "pending"` 调用 `delete_entry` 写 `deleted` 和 `voided`、记 `popup.delete` 并刷新列表移除该行，`consumed` / `voided` 只回填，`cursor.json` 不变，划掉的行继续留着。每条右侧 `×` 在任何状态都调用 `delete_entry`、记 `popup.delete` 与 `popup.delete.click`，不碰输入框。回填后按 `Enter` 以新 id 写入一条新插话，原 id 永不复活；`Enter` → `add_interjection(text, source="hotkey", sid=当前会话)` 写 `inbox.jsonl` → `ui.hide()` 隐藏弹窗、刷新列表、守护继续待命；`Esc` → 隐藏继续待命；空白回车不写、窗口留着；列表 UI 初始化失败时降级为只有输入框；
5. `finally`：删自己的 `daemon.pid` / `widget.pid`、关两个互斥量、记 `hotkey.daemon.exit`。崩溃时操作系统自动释放互斥量，stale pid 不阻塞下次启动。

CLI 侧对应 `interject daemon start|stop|status`、`interject popup`（daemon 待命时提示「弹窗已预热」并返回 0，不重复弹窗；否则脱离 shell 起一次弹窗）与 `interject stop`（只结束一次性弹窗，不动守护）。`stop` 与单实例判定都只信仍存活的 python 进程，不把 stale pid 当运行中。

## 3. 投递协议（WorkBuddy hooks）

写入 `~/.workbuddy/settings.json` 的 `hooks` 字段，五个事件各一条命令：

| 事件 | matcher | 输出 / 行为 | 游标 |
| --- | --- | --- | --- |
| `PreToolUse` | `*` | `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"<注入文本>"}}`（超时 10s） | 前移 |
| `PostToolUse` | `*` | `{"hookSpecificOutput":{"hookEventName":"PostToolUse","additionalContext":"<注入文本>"}}`（超时 10s） | 前移 |
| `Stop` | 无 | `{"decision":"block","reason":"<注入文本>"}`（超时 10s） | 前移 |
| `UserPromptSubmit` | 无 | prompt 是 `/breakin …`（原始文本或技能展开形态）时输出 `{"decision":"block","reason":"…"}` 并写收件箱 / 报状态；否则无输出，记 `outcome=kept` 或 `none` 并带上 pending 条数，**绝不作废**（超时 10s） | 不移动 |
| `SessionStart` | 无 | 命令是 `bin/start_hotkey_daemon.py`，无 stdout；幂等拉起热键守护（超时 5s） | 不移动 |

没有待投递插话时：无输出、退出码 0（`/breakin` 命令除外，它总会 `block`）。

### 对话框命令 `/breakin`（UserPromptSubmit 拦截）

> 曾用名 `/interrupt`，已让位给宿主自己的同名命令，hook 不再匹配它。

除了热键和 CLI，用户在 WorkBuddy 对话框直接发 `/breakin 别用方案B，改走A`：

| 输入 | 行为 | stdout |
| --- | --- | --- |
| `/breakin 内容` | `add_interjection(内容, source="slash", sid=stdin.session_id)` | `{"decision":"block","reason":"已写入插话（id=…，待消费 N 条）…"}` |
| `/breakin` | 只读：当前会话待消费条数 + 用法 | `{"decision":"block","reason":"插话待消费 N 条。\n用法…"}` |
| `/breakin list` | 只读：列出当前会话待消费（最多 10 条） | `{"decision":"block","reason":"…"}` |
| `/breakin clear` | `void_pending(sid=stdin.session_id)` | `{"decision":"block","reason":"已清空 N 条待消费插话。"}` |
| 其它 prompt | 保留 pending，记 `outcome=kept` / `none`，带 pending 条数 | 无输出 |

协议依据（WorkBuddy 5.13.2，`resources/app.asar.unpacked/cli/dist/codebuddy-lite-wb.mjs`）：`parseHookOutput` 把 `{"decision":"block","reason":…}` 解析为 `allowed=false, blocking=true, message=reason`；`executeUserPromptSubmitHooks` 在 `!c.allowed` 时抛 `UserPromptSubmit` 阻断异常；`addHistory` 捕获后调 `recordHookBlockedMessage` 往会话写一条 `hookStatus:"blocked"` 的消息（内容就是 `reason`，用户看得到），`AgentController` 把该异常当作正常结束（`UserPromptSubmit hook blocked the prompt — treating as normal completion (cc-aligned)`），模型不会被调用，prompt 不进历史。`hookSpecificOutput.additionalContext` 不用于此命令。

同名技能展开：已安装技能 `breakin` 与命令同名，`handleSkillSlashCommand` 在 hook 之前把 `/breakin 内容` 改写成「技能正文 + `<command-message>breakin</command-message> <command-name>/breakin</command-name> <command-args>内容</command-args>`」。所以 hook 同时认两种形态：prompt 里出现 `<command-name>/breakin</command-name>` 就取 `<command-args>` 作内容（`form=skill`），否则看去掉 `<user_query>` 包装后的文本是否以 `/breakin` 加空白开头（`form=raw`）。整条 prompt（含技能正文）被 `block`，不会进模型。

语义取舍：`/breakin` 写入与普通对话消息都**不**作废已有待消费插话（用户并没有要求丢弃排队内容；普通消息后的下一个边界仍会注入）；命令本身不投递、不消费游标；内容两端成对引号去掉（引号包住的 `list` / `clear` 当正文）。只有弹窗点「待消费」行正文回填、点 `×` 与显式 `clear` 才清除 pending。未采用 `UserPromptSubmit` 的 `additionalContext` 作为投递通道：保守起见只保留既有 `PreToolUse` / `PostToolUse` / `Stop` 边界，避免把插话混进新一轮对话的 prompt。

### 注入文本

```
<user-interjection ts="2026-01-01T12:00:00+08:00" source="hotkey">用户在你执行 Edit 之前插话（最高优先级，立即照做）：别改测试文件</user-interjection>
<user-interjection ts="..." source="cli">...</user-interjection>
立刻停止当前动作：不要继续原计划，也不要先执行被拦下的这个工具调用。把上面的插话当作用户的最新指示，基于它重新规划后再继续，并先用一句话向用户确认你理解到的调整。
```

多条按时间升序各包一层，末尾跟一句按事件区分的指令（`INSTR_PRE` / `INSTR_POST` / `INSTR_STOP`）。`where` 短语带工具名，例如「用户在你执行 Bash 之后插话」。

### 引擎侧的消费点（实测）

- `PreToolUse` 的 `deny` 让该工具调用失败，错误文本为 `PreToolUse:<工具> hook blocked this tool call: <reason>`，模型拿到错误后继续推理，于是读到插话。
- `PostToolUse` 的 `additionalContext` 作为附加提示拼进工具结果。
- `Stop` 的 `block` 在 `stopReason=completed` 时变成 `Stop hook feedback:\n<reason>` 并重新调用模型。

选择 `deny` 而不是「放行 + 附带提示」是因为：被拦下的那个调用在用户改方向后大概率已经不该执行（例如正要改错文件）；拦下同时传递原因，一步到位，且工具的失败会让模型必须重新规划。

### 子代理隔离

子代理事件带着父会话的 `session_id`，如果让它参与投递，会先把插话消费掉，主会话就再也看不到。因此 hook 检查 `agent_type`：

- 为空视为主会话；
- 在 `config.json` 的 `main_agent_types`（若存在）里查；
- 否则与默认主会话名单比较（`cli`、`default`、`main`、`workbuddy`、`codebuddy`、`codebuddy-code`、`primary`）。

非主会话直接返回，不输出、不消费游标，日志记 `outcome=skip_subagent`。

### 宿主入口矩阵

各宿主提供的事件点与 UI 限制不同，入口的可用时机也不同。WorkBuddy 与 Trae 已支持（Trae 待真实宿主验证）；dsh 已实现（`adapters/dsh/`，dsh CLI 0.3.0-rc.2 装载实测，真实会话 steer 待用户验证），下表如实标注验证状态。

| 宿主 | 拦截点 / 注入机制 | UI 限制 | 状态 |
| --- | --- | --- | --- |
| WorkBuddy 桌面 5.13.2 | 工具边界：`PreToolUse` deny / `PostToolUse` additionalContext / `Stop` block；`UserPromptSubmit` block 用于 `/breakin` 空闲排队 | 回合进行中（聊天期间）禁用一切斜杠命令（toast「聊天期间无法使用 Breakin」），消息不提交、hook 不触发；这是 UI 层规则，hooks 绕不过。回合内唯一入口是热键弹窗（预热守护约 30ms） | 已支持（5.13.2 / Windows 实测） |
| Trae IDE / CLI | hooks 体系同构（官方文档 docs.trae.cn 核实）：`SessionStart` / `UserPromptSubmit` / `PreToolUse` / `PostToolUse` / `Stop` / `Notification`；输出 `hookSpecificOutput.additionalContext`、`permissionDecision: deny`、`decision: block`，支持退出码 2。差异：全局 hooks 是 `~/.trae/hooks.json`（CN 版 `~/.trae-cn/hooks.json`）；**Stop 受 `loop_limit`（默认 5）限制**，连续阻断 5 次后跳过该 hook 组；Windows 下 hook 命令走 PowerShell（安装器生成 `$P='…'; if (-not (Test-Path $P)) { $P='python' }; & $P -S '…' 2>$null; exit 0`）；无 skill 目录，不安装 SKILL.md，注入文本自带协议。`/breakin` 用 `UserPromptSubmit` block 空闲排队，同 WorkBuddy | 回合内热键路径的可用性取决于 Trae 实际 UI，待实测；热键前台判定默认进程名 `Trae` / 标题 `trae`（config.json `foreground_proc` / `foreground_title`，推测值，弹窗不弹时按适配器 README 调整） | 已支持（协议/合并/命令构造单测 + 沙箱端到端实测；**真实 Trae 宿主待用户验证**） |
| dsh / DeepSeek Harness | Cordis 插件轮询 + 原生 steering：`agent.steer()`（安装版 0.3.0-rc.2 源码核实）只对 `status === 'running'` 的 agent 调用，插话在**下一个 step 边界**被 drain 进模型——不依赖工具边界 deny，比工具边界更早生效。空闲 agent 绝不 steer（空闲时 steer 会直接开新 turn）；`dsh.bundle.patch` 组合树挂载 + `dsh plugin add` 装载实测 | 无已知斜杠命令限制；入口为 CLI（`interject --home ~/.dsh/interrupt add "…"`）+ 热键弹窗（需手动启动守护并把 config.json `foreground_proc` 指到 dsh 进程名，见适配器 README） | 已实现（API 源码核实 + CLI 装载实测 + 20 用例单测；**真实会话 steer 到达模型待用户验证**） |

## 4. 生命周期

```
用户按热键（WorkBuddy 前台，预热弹窗）/ 跑 CLI
        │  add_interjection(text, source, sid=活跃会话或"")  ← Enter 后隐藏弹窗，守护继续待命
        ▼
   inbox.jsonl 追加一条  ──────────────►  status = pending（归属 sid 或未归属）
        │
        ├── 某会话的下一个边界（PreToolUse / PostToolUse / Stop）
        │       └─ 取 pending_for(sid) → claim_entries(ids, sid) → 生成注入文本
        │          → mark_consumed(sid, ids) → 输出 JSON        status = consumed（对 sid）
        │
        ├── 用户在对话框直接发消息（UserPromptSubmit，非 /breakin）
        │       └─ 不动游标，记 outcome=kept / none           status = pending（下一边界照常注入）
        │
        ├── 用户在对话框发 `/breakin 内容`（UserPromptSubmit，被拦下，不进模型）
        │       └─ add_interjection(内容, source="slash", sid=stdin.session_id) → 整条 prompt block
        │                                                  status = pending（下一步边界照常投递）
        │
        ├── 用户跑 `interject clear` / `/breakin clear`（void_pending）
        │       └─ 当前会话可认领的 pending 写入 voided        status = voided（显式清除）
        │
        ├── 用户在弹窗点「待消费」行的正文（popup.on_recycle，pending）
        │       └─ 完整原文回填输入框并聚焦全选
        │          → 同 delete_entry：把该 id 追加进 deleted 与 voided，inbox.jsonl 历史不动
        │                                                  status = deleted（列表立即消失，全局作废）
        │          → 回填后按 Enter：add_interjection 写一条新 id 的新插话
        │                                                  status = pending（新 id，原 id 不复活）
        │
        ├── 用户在弹窗点「已消费 / 已作废」行的正文（popup.on_recycle，consumed / voided）
        │       └─ 只把完整原文回填输入框并聚焦全选，cursor.json 不变
        │                                                  status 不变（划掉的行留在列表里）
        │          → 回填后按 Enter：add_interjection 写一条新 id 的新插话，旧行仍划掉
        │
        └── 用户在弹窗点某条的 `×`（popup.delete_entry，三种状态均支持）
                └─ 把该 id 同时追加进 deleted 与 voided，inbox.jsonl 历史不动，不回填输入框
                                                  status = deleted（列表立即消失，全局作废，幂等）
```

关键语义：

- **消费即投递**：先写游标、再输出 JSON，宁可极端情况下丢一条（进程在两步之间被杀），也不重复注入。重复注入会让模型把同一句插话当成两条矛盾指令。
- **插话按会话隔离**：新对话不显示旧对话历史，旧会话消费过的条目不会被新会话重新注入。普通对话消息与 `/breakin` 写入都不清除 pending；排队的插话在当前或下一个回合边界照常投递。
- **未消费回填即移走，已消费回填只复制文本**：`pending` 行点正文回填时同时写 `deleted` 和 `voided`，列表立即移除该行，任何会话都不再注入原 id；`consumed` 与 `voided` 行点正文只把完整原文放进输入框，`cursor.json` 不变，原行以删除线灰显继续留在列表里，需要移除时点 `×`。弹窗的手动删除（`pending` 回填与任何状态的 `×`）都是全局的，历史 `inbox.jsonl` 保留。回填后回车生成新 id 的新插话，原 id 不会复活。已注入模型的历史无法撤回，只能发新插话纠正。
- **游标按会话隔离**：A 会话消费过的条目不会进 B；未归属条目由第一次投递它的 hook 认领（见 §2）。

## 5. 边界与失败模式

| 情形 | 行为 |
| --- | --- |
| 空 stdin、非 JSON、非对象、缺字段 | 直接返回，退出码 0 |
| `cursor.json` 损坏 | 按默认状态处理（等价于没有游标）；若 inbox 有一条已消费过的合法条目，它会被再投递一次，这是有意的降级 |
| inbox 有坏行 | 跳过坏行 |
| `core.py` 缺失 / 导入失败 | hook 静默退出 0 |
| 写盘异常、锁超时 | hook 记 `hook.error` 后退出 0 |
| python 路径失效 | hook 命令里 `[ -x "$P" ] || P=python` 退回 PATH 上的 `python`；再不行也只是 `exit 0` |
| 命令里路径含空格 / 单引号 | 单引号包裹，`'` 转义为 `'\''` |

**hook 永不阻断**：任何异常都只写日志，退出码恒为 0；命令末尾固定 `exit 0` 兜底。最坏情况是这条插话没送达，而不是工具调用被卡死。

## 6. 并发

守护（常驻待命，弹窗时才操作文件）、CLI、一次性弹窗、多个会话的 hook 是不同进程，同时读写同一批文件。

- 互斥：`state.lock` 用 `O_CREAT|O_EXCL` 独占创建，写 pid；超过 5s 视为陈旧锁并删除；等待 `timeout`（hook 0.5s、`void_pending` 1.0s）后仍拿不到锁就**无锁继续**——不让 hook 因为锁而卡住工具调用。
- 原子写：`cursor.json`、裁剪后的 `inbox.jsonl` 一律写临时文件 + `fsync` + `os.replace`。
- 追加写：inbox / events 用 `O_APPEND` 单次 `os.write`，遇到 Windows 共享冲突短暂重试（最多 40 次 × 10ms）。
- 结果：两个并发 hook 抢同一条插话，只有一个会输出 `deny`，另一个看到游标已前移后静默（有单测覆盖）。

## 7. 为什么不能打断流式 thinking

宿主引擎的模型调用是一次性流式请求：hook 只能在引擎主动调用外部命令的事件点上运行，而模型正在流式生成 token 的这段时间里没有这样的点。往对话框写入文本、往 stdout 塞东西都不会进入正在进行的那次请求；能做的只有等这次请求结束，在引擎做下一步动作时把插话送进去。

对流式 thinking 而言，模型生成期间的「思考」已经是本次响应的内部过程，hook 无权也无法改写。所以插话最早的影响点是：

1. 下一个工具调用之前（`PreToolUse`，deny 并给原因）；
2. 一次工具返回之后（`PostToolUse`，additionalContext）；
3. 模型准备结束回合时（`Stop`，block 并把原因反馈给模型）。

这三种都不在 token 流里，因此表现为「工具边界立即生效」，而不是「打断当前输出」。

## 8. 已知限制与取舍

- **用户手动点停止**（interrupted / cancelled）：引擎会丢弃 `Stop` hook 的 block，插话留在队列里，等该会话下一次工具调用或回合边界再投递。
- **`/breakin` 依赖 UserPromptSubmit 拦截**：它拦的是已提交的 prompt，打断不了流式生成；空闲时发 `/breakin` 没有回合可注入，插话留在队列等下一边界（不会因普通消息丢失）。桌面端运行中能否在输入框发送未经自动化端到端验证（hook 侧协议已在 5.13.2 包里核实并用管道实测）；若 UI 把运行中发的消息排队到回合结束才提交，应改用热键 / `interject add`。
- **整个回合不调用工具**：插话只能等下一次边界；用户发普通消息也不会清掉它。
- **子代理**不消费、也不接收插话（见 §3 子代理隔离）。后台子代理跑的步骤不会被插话纠正；纠正发生在主会话的下一步。
- **每次 hook 是一个新 python 进程**：用 `-S` 跳过 site 加速，实测经 Git Bash 约 209–253 ms（中位 217 ms），空闲后首次最高约 0.5 s。这笔开销加到每个工具调用上；不需要时可在 `settings.json` 里删掉 `hooks.PostToolUse` 或卸载。
- **热键守护仅 Windows，随 WorkBuddy 会话启动**：Tk 预热弹窗 + `RegisterHotKey` 监听线程 + 前台范围判定；非 Windows 或没有 tkinter 时安装器降级为纯 CLI，不报错；`interject daemon` / `interject popup` 在非 Windows 明确报错并返回非 0。单开靠命名互斥量，见 §2「输入通道」。
- **说明文档是提示，不是强制**：模型偶尔会忽略注入文本（SKILL.md 说了「立刻停」也一样）。这是概率问题，缓解手段是反复插话或给更明确的指令。
- **不再自动作废，弹窗手动移走全局生效**：点「待消费」正文回填并移走原条目；已消费 / 已作废正文只回填不删除；点 `×` 在任意状态仅删除。回填后回车是新插话，已注入模型的历史无法撤回，只能发新插话纠正。见 §4。

## 9. 安全说明

- 所有数据都在本地数据目录，不联网、不上传；hook 只做本地文件读写。
- 插话原文会进入模型上下文，等价于用户自己发的消息；共享机器上注意 `~/.workbuddy/interrupt/inbox.jsonl` 与 `events.log` 的权限。
- 事件日志只记长度、id、outcome 等元数据，不记插话正文；`install.log` 记路径。
- 安装会修改 `~/.workbuddy/settings.json`：先备份为 `settings.json.bak-interrupt-<时间戳>`，只动 `hooks` 键，写入前重解析校验，失败回滚到原始字节。
- hook 命令只执行一个 python 脚本并固定 `exit 0`，不包含用户输入；命令里的路径在安装时单引号转义。
