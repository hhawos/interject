# interject 设计说明：协议与生命周期

本文说明 interject 的数据模型、投递协议、边界条件和已知取舍。实现见 `adapters/workbuddy/`（WorkBuddy 桌面端适配）。

## 1. 问题与约束

用户希望在 agent 思考或执行期间补一句「方向不对，改成 X」。宿主（WorkBuddy 桌面版）没有提供「往运行中的回合插入用户消息」的接口，但提供了 hooks：在固定事件点调用外部命令，命令可以通过 stdout 返回 JSON 影响引擎行为。

所以 interject 不去碰对话流，而是：

1. 把用户的话写进一个**本地收件箱**（append-only JSONL），与宿主进程完全解耦；
2. 由 hooks 在**下一个回合边界**把收件箱里未投递的条目取出来，包装成带 `<user-interjection>` 标签的注入文本；
3. 模型按 `skills/interrupt/SKILL.md` 的协议处理：立刻停、复述、重规划、继续。

一句话：**插话是队列投递，不是流式中断。** 纯 SKILL.md 做不到运行中插话，必须有宿主 hooks 这个投递通道。

## 2. 数据模型

数据目录：`~/.workbuddy/interrupt`（环境变量 `INTERJECT_HOME` 可覆盖；`core.data_dir()` 是唯一解析点，hook、CLI、弹窗、安装器共用）。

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
| `source` | `hotkey` / `cli` / `slash`（对话框 `/interrupt` 命令）/ 其它调用方自定义 |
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

- `voided`：全局作废的 id（用户在对话框里自己发了消息，或执行了 `interject clear` / `/interrupt clear`）。弹窗自动作废只写这里。
- `deleted`：用户在弹窗点 `×` 手动删除的 id；同时一定在 `voided` 里，列表直接过滤这些 id，使其立即消失。
- `sessions[sid].consumed`：该会话已投递的 id。
- 三个 id 列表各保留最近 800 个 id，会话记录最多保留最近更新的 60 个，避免文件无限增长。读旧 cursor 时缺 `deleted` 视为空列表。

一条插话对某个会话 `sid` 是 **pending（待投递）** 当且仅当：`owner_session(entry, st) ∈ {None, sid}` 且 `id ∉ voided ∪ deleted` 且 `id ∉ sessions[sid].consumed`。

`pending_all` / `void_pending` 使用同一范围（未传 `sid` 时从 `events.log` 推断当前会话），因此自动作废不会碰别的会话的待消费插话。未归属条目由第一次投递它的 hook 调用 `claim_entries` 写回 `sid` 认领，之后只对那个会话可见。弹窗提交、CLI `add` 和 `/interrupt` 都只在 `events.log` 最近一条带 `session_id` 的事件距今不超过 120 秒时写入 `sid`，否则留空，避免空闲预写插话误绑到上个会话。

### 其它文件

| 文件 | 用途 |
| --- | --- |
| `config.json` | `{"hotkey": "ctrl+alt+i"}`；可加 `"main_agent_types": [...]` 覆盖主会话 agent 名单 |
| `events.log` | hook / CLI 审计日志，每行一个 JSON；超过 512 KB 轮转为 `events.log.1` |
| `widget.log` | 弹窗日志（仅 Windows）：`popup.start` / `popup.list.init` / `popup.delete` / `popup.submit` / `popup.cancel` / `popup.exit` / `popup.already_running` |
| `install.log` | 安装 / 卸载结果 |
| `state.lock` | 跨进程互斥用的锁文件（见 §6） |
| `widget.pid` | 弹窗进程号，只在该弹窗开着时存在；退出时由它自己删除 |

### 输入通道：没有常驻进程

热键入口是开始菜单快捷方式 `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Interject 插话.lnk` 的「快捷键」属性（默认 `CTRL+ALT+I`）。Explorer 负责注册这个热键，**不需要任何守护进程**：按下才启动一次 `wscript.exe start_widget.vbs` → `pythonw.exe hotkey_popup.pyw`。弹窗是纯一次性进程：

1. 抢命名互斥量 `Local\interject_popup_<数据目录 sha1 前 12 位>`，拿不到说明已有弹窗开着 → 记 `popup.already_running`、尝试把已有窗口置前、退出码 0；
2. 写 `widget.pid`（自己的 pid），显示置顶面板：上方是当前会话最近 7 条插话的可滚动列表（`[来源|状态] 时间 摘要`），下方是原输入框（居中偏下、自动聚焦、显示当前会话待消费条数）；
3. 列表只读 `inbox.jsonl` + `cursor.json`，按会话隔离，新对话不显示旧对话历史。当前会话只认 `events.log` 最近一条带 `session_id` 且距今不超过 120 秒的事件，否则留空未归属。列表保留 `owner_session ∈ {None, sid}` 且 `id ∉ deleted` 的条目；`id ∈ voided` 标「已作废」、`id ∈ sessions[sid].consumed` 标「已消费」，两者用 Tk `overstrike=True` 加删除线并灰显，其余标「待消费」正常高亮。每条右侧 `×` 调用 `delete_entry`，把该 id 同时追加到 `cursor.json` 的 `deleted` 和 `voided`（`state.lock` + 临时文件 + `os.replace`，重复点幂等）、记 `popup.delete` 并刷新列表，该行立即消失且弹窗不关；`Enter` → `add_interjection(text, source="hotkey", sid=当前会话)` 写 `inbox.jsonl` → 销毁窗口 → 退出；`Esc` → 不写，退出；空白回车不写、窗口留着；列表 UI 初始化失败时降级为只有输入框；
4. `finally`：删自己的 `widget.pid`、关互斥量、记 `popup.exit`。进程结束即全部释放，崩溃也不会留下锁或 pid 残骸。

因此系统里没有常驻进程、没有开机自启项、没有计划任务。CLI 侧对应 `interject popup`（脱离 shell 起一次，立刻返回；已开着则提示并返回 0）与 `interject stop`（按 `widget.pid` 加命令行匹配结束弹窗，幂等）。stale pid（文件里的进程已死）不阻塞启动：单实例判定只看互斥量，`stop` 也只在那个 pid 仍是存活的 python 进程时才动手。

## 3. 投递协议（WorkBuddy hooks）

写入 `~/.workbuddy/settings.json` 的 `hooks` 字段，四个事件各一条命令（超时 10s）：

| 事件 | matcher | 有待投递插话时 stdout | 游标 |
| --- | --- | --- | --- |
| `PreToolUse` | `*` | `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"<注入文本>"}}` | 前移 |
| `PostToolUse` | `*` | `{"hookSpecificOutput":{"hookEventName":"PostToolUse","additionalContext":"<注入文本>"}}` | 前移 |
| `Stop` | 无 | `{"decision":"block","reason":"<注入文本>"}` | 前移 |
| `UserPromptSubmit` | 无 | prompt 是 `/interrupt …`（原始文本或技能展开形态）时输出 `{"decision":"block","reason":"…"}` 并写收件箱 / 报状态；否则无输出，把当前会话可认领的待投递插话写入 `voided` | 仅普通 prompt 作废 |

没有待投递插话时：无输出、退出码 0（`/interrupt` 命令除外，它总会 `block`）。

### 对话框命令 `/interrupt`（UserPromptSubmit 拦截）

除了热键和 CLI，用户在 WorkBuddy 对话框直接发 `/interrupt 别用方案B，改走A`：

| 输入 | 行为 | stdout |
| --- | --- | --- |
| `/interrupt 内容` | `add_interjection(内容, source="slash", sid=stdin.session_id)` | `{"decision":"block","reason":"已写入插话（id=…，待消费 N 条）…"}` |
| `/interrupt` | 只读：当前会话待消费条数 + 用法 | `{"decision":"block","reason":"插话待消费 N 条。\n用法…"}` |
| `/interrupt list` | 只读：列出当前会话待消费（最多 10 条） | `{"decision":"block","reason":"…"}` |
| `/interrupt clear` | `void_pending(sid=stdin.session_id)` | `{"decision":"block","reason":"已清空 N 条待消费插话。"}` |
| 其它 prompt | 原有行为：作废当前会话可认领的待消费 | 无输出 |

协议依据（WorkBuddy 5.13.2，`resources/app.asar.unpacked/cli/dist/codebuddy-lite-wb.mjs`）：`parseHookOutput` 把 `{"decision":"block","reason":…}` 解析为 `allowed=false, blocking=true, message=reason`；`executeUserPromptSubmitHooks` 在 `!c.allowed` 时抛 `UserPromptSubmit` 阻断异常；`addHistory` 捕获后调 `recordHookBlockedMessage` 往会话写一条 `hookStatus:"blocked"` 的消息（内容就是 `reason`，用户看得到），`AgentController` 把该异常当作正常结束（`UserPromptSubmit hook blocked the prompt — treating as normal completion (cc-aligned)`），模型不会被调用，prompt 不进历史。`hookSpecificOutput.additionalContext` 不用于此命令。

同名技能展开：已安装技能 `interrupt` 与命令同名，`handleSkillSlashCommand` 在 hook 之前把 `/interrupt 内容` 改写成「技能正文 + `<command-message>interrupt</command-message> <command-name>/interrupt</command-name> <command-args>内容</command-args>`」。所以 hook 同时认两种形态：prompt 里出现 `<command-name>/interrupt</command-name>` 就取 `<command-args>` 作内容（`form=skill`），否则看去掉 `<user_query>` 包装后的文本是否以 `/interrupt` 加空白开头（`form=raw`）。整条 prompt（含技能正文）被 `block`，不会进模型。

语义取舍：`/interrupt` 写入**不**作废已有待消费插话（用户并没有发出新的对话指示）；命令本身不投递、不消费游标；内容两端成对引号去掉（引号包住的 `list` / `clear` 当正文）。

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

## 4. 生命周期

```
用户按热键（或 interject popup）/ 跑 CLI
        │  add_interjection(text, source, sid=活跃会话或"")  ← 弹窗回车后立即退出
        ▼
   inbox.jsonl 追加一条  ──────────────►  status = pending（归属 sid 或未归属）
        │
        ├── 某会话的下一个边界（PreToolUse / PostToolUse / Stop）
        │       └─ 取 pending_for(sid) → claim_entries(ids, sid) → 生成注入文本
        │          → mark_consumed(sid, ids) → 输出 JSON        status = consumed（对 sid）
        │
        ├── 用户在对话框直接发消息（UserPromptSubmit，非 /interrupt）
        │       └─ 当前会话可认领的 pending 写入 voided        status = voided（列表删除线保留）
        │
        ├── 用户在对话框发 `/interrupt 内容`（UserPromptSubmit，被拦下，不进模型）
        │       └─ add_interjection(内容, source="slash", sid=stdin.session_id) → 整条 prompt block
        │                                                  status = pending（下一步边界照常投递）
        │
        ├── 用户跑 `interject clear` / `/interrupt clear`（void_pending）
        │       └─ 同上，只作用于当前会话可认领范围
        │
        └── 用户在弹窗点某条的 `×`（popup.delete_entry）
                └─ 把该 id 同时追加进 deleted 与 voided，inbox.jsonl 历史不动
                                                  status = deleted（列表立即消失，全局作废，幂等）
```

关键语义：

- **消费即投递**：先写游标、再输出 JSON，宁可极端情况下丢一条（进程在两步之间被杀），也不重复注入。重复注入会让模型把同一句插话当成两条矛盾指令。
- **插话按会话隔离**：新对话不显示旧对话历史，旧会话消费过的条目不会被新会话重新注入。自动作废只作用于当前会话可认领的 pending；用户已经在对话框里亲口说了新要求，该会话的残留插话属过期信息。
- **手动删除是全局的**：弹窗点 `×` 同时写 `deleted` 和 `voided`，列表立即移除该行，任何会话都不再注入它；自动作废只写 `voided`，仍以删除线灰显展示，两者区分开。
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

弹窗（只在开着的那一两秒）、CLI、多个会话的 hook 是不同进程，同时读写同一批文件。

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
- **`/interrupt` 依赖 UserPromptSubmit 拦截**：它拦的是已提交的 prompt，打断不了流式生成；空闲时发 `/interrupt` 没有回合可注入，下一条普通消息会把它作废。桌面端运行中能否在输入框发送未经自动化端到端验证（hook 侧协议已在 5.13.2 包里核实并用管道实测）；若 UI 把运行中发的消息排队到回合结束才提交，应改用热键 / `interject add`。
- **整个回合不调用工具**：插话只能等下一次边界；若用户直接发新消息则被作废。
- **子代理**不消费、也不接收插话（见 §3 子代理隔离）。后台子代理跑的步骤不会被插话纠正；纠正发生在主会话的下一步。
- **每次 hook 是一个新 python 进程**：用 `-S` 跳过 site 加速，实测经 Git Bash 约 209–253 ms（中位 217 ms），空闲后首次最高约 0.5 s。这笔开销加到每个工具调用上；不需要时可在 `settings.json` 里删掉 `hooks.PostToolUse` 或卸载。
- **弹窗仅 Windows，且无常驻进程**：tkinter 窗口 + 一次性进程，热键由开始菜单快捷方式的 Hotkey 属性提供（Explorer 注册），不用 `RegisterHotKey`，没有守护线程。非 Windows 或没有 tkinter 时安装器降级为纯 CLI，不报错；`interject popup` 在非 Windows 明确报错并返回非 0。单开靠命名互斥量，见 §2「输入通道」。
- **说明文档是提示，不是强制**：模型偶尔会忽略注入文本（SKILL.md 说了「立刻停」也一样）。这是概率问题，缓解手段是反复插话或给更明确的指令。
- **自动作废按会话划范围，手动删除全局生效**：见 §4。

## 9. 安全说明

- 所有数据都在本地数据目录，不联网、不上传；hook 只做本地文件读写。
- 插话原文会进入模型上下文，等价于用户自己发的消息；共享机器上注意 `~/.workbuddy/interrupt/inbox.jsonl` 与 `events.log` 的权限。
- 事件日志只记长度、id、outcome 等元数据，不记插话正文；`install.log` 记路径。
- 安装会修改 `~/.workbuddy/settings.json`：先备份为 `settings.json.bak-interrupt-<时间戳>`，只动 `hooks` 键，写入前重解析校验，失败回滚到原始字节。
- hook 命令只执行一个 python 脚本并固定 `exit 0`，不包含用户输入；命令里的路径在安装时单引号转义。
