# Trae 适配器（adapters/trae/）

让 Trae IDE / Trae CLI 里的 agent 也能在运行中被插话纠偏。与 WorkBuddy 适配器共用同一套 `interject_core`（收件箱、游标、事件分发、热键弹窗），只有宿主胶水不同。

## 状态（如实）

- hook 协议、PowerShell 命令构造、hooks.json 合并/备份/回滚、CLI 与 hook 管道：有单测并在本机管道实测（含真实 PowerShell 执行生成的命令，见 `tests/test_trae.py`）。
- **Trae 本机未安装，未在真实 Trae 宿主上验证。** 安装步骤已在重定向 USERPROFILE 的沙箱里端到端跑通（安装 → 已装 hook 管道实测 → 卸载），但「Trae 真的会按文档触发 hook、弹窗只在 Trae 前台生效」这两点需要用户装好 Trae 后按下面步骤验证。
- 热键弹窗前台判定默认写的是进程名 `Trae`、标题含 `trae`（config.json 的 `foreground_proc` / `foreground_title`）。这是**推测值**：不同发行版（国际版 / CN 版）进程名可能不同；弹窗不弹出时改这两个键即可，也可用 `INTERJECT_FOREGROUND_PROC` / `INTERJECT_FOREGROUND_TITLE` 临时覆盖。Claude Code 的热键判定写死 `workbuddy-app` 的教训同样适用于这里。

## 安装

```bash
python adapters/trae/install.py
python adapters/trae/install.py --hotkey ctrl+alt+j     # 可选：换热键
python adapters/trae/install.py --config "D:/x/hooks.json"  # 可选：指定全局 hooks.json 路径
```

装了什么：

| 位置 | 内容 |
| --- | --- |
| `~/.trae/hooks.json`（CN 版为 `~/.trae-cn/hooks.json`；自动探测已存在的那个） | 合并进 5 条 hooks（PreToolUse / PostToolUse / Stop / UserPromptSubmit / SessionStart），先备份为 `hooks.json.bak-interrupt-<时间戳>`，写入前重解析校验，失败回滚；其他键和别人的 hooks 原样保留 |
| `~/.trae/interrupt/app/` | 运行时副本（interject_core、glue core.py、hook、CLI、弹窗与热键守护） |
| 数据文件 `~/.trae/interrupt/` | `inbox.jsonl`、`cursor.json`、`config.json`、`events.log`（已存在的不覆盖） |

数据目录默认 `~/.trae/interrupt`，可用环境变量 `INTERJECT_HOME` 覆盖（全局覆盖，与 WorkBuddy 适配器共用一个变量；默认值按宿主区分，不会串数据）。

安装后**重启 Trae**。若 Trae 在 Hook 设置里把新 hook 标记为需要审查 / 信任（CLI 版按定义哈希校验），先在 `/hooks` 里信任。

## 与 Claude Code / WorkBuddy 协议的差异（按官方文档核实）

来源：docs.trae.cn《Hook 配置详解》与《钩子(Hooks)》（CLI）。

1. **配置位置**：全局 hooks 是独立文件 `~/.trae/hooks.json`（不是 settings.json），CN 版文档写 `~/.trae-cn/hooks.json`；项目级 `<项目>/.trae/hooks.json`。Trae 也支持直接读取 Claude Code 的 `~/.claude/settings.json` / `.claude/settings.json` / `.claude/settings.local.json` 并合并执行——所以也可以不装本适配器、直接把 WorkBuddy 的 hooks 配进 `.claude/settings.json`；本适配器选择写 Trae 自己的 hooks.json，避免依赖 Claude 兼容层。
2. **JSON 格式**：`{"version":1,"hooks":{<Event>:[{matcher, loop_limit, hooks:[{type:"command",command,timeout}]}]}}`。matcher 支持正则，**仅对 PreToolUse / PostToolUse / Notification 生效**；`loop_limit` 仅对 Stop 生效。
3. **Stop 的 loop_limit（默认 5）**：连续阻断达到 5 次后 Trae 跳过该 hook 组——意味着 Stop 边界的插话投递最多连续 5 次；PreToolUse / PostToolUse 边界不受影响。
4. **stdin 字段**：通用字段同 Claude Code（`session_id`、`cwd`、`hook_event_name`）；PreToolUse 额外有 `tool_use_id` / `tool_name` / `llm_tool_name` / `tool_input`；Stop 有 `stop_hook_active` / `loop_count` / `last_assistant_message`；UserPromptSubmit 有 `prompt`。hook 胶水只读共同字段，多余字段忽略。
5. **stdout 协议**：与本仓库注入格式完全一致——PreToolUse `hookSpecificOutput.permissionDecision: "deny"` + `permissionDecisionReason`；PostToolUse `additionalContext`；Stop / UserPromptSubmit `decision:"block"` + `reason`。支持 exit code 2 阻断（我们不用，永远 exit 0）。
6. **Shell**：Windows 默认 PowerShell（WorkBuddy 用 Git Bash），macOS/Linux 用 Bash。安装器在所有平台都生成 PowerShell 形式的命令（`$P='…'; if (-not (Test-Path $P)) { $P='python' }; & $P -S '…' 2>$null; exit 0`），单引号内 `'` 转义为 `''`，路径统一正斜杠。
7. **timeout 默认 30 秒**（CLI 版默认 600 秒）；本适配器显式写 10 秒（会话启动 hook 5 秒）。
8. **无 skill 目录**：Trae 没有 `~/.workbuddy/skills` 等价的按用户安装技能的机制，所以本适配器不安装 `skills/breakin/SKILL.md`；`<user-interjection>` 注入文本自带「立刻停、一句话复述、重规划、继续」的完整指令，不依赖模型侧技能文件。想强化协议可把该 SKILL.md 内容放进 Trae 的项目规则。

## 入口

| 时机 | 可用入口 |
| --- | --- |
| 回合进行中 | 热键弹窗（Windows，默认 Ctrl+Alt+I，仅 Trae 前台生效；守护由 SessionStart hook 拉起）；CLI `interject add` |
| 空闲 | 对话框 `/breakin 文本`（UserPromptSubmit block，不进模型，下一回合边界投递）；CLI `interject add` |
| 管理队列 | `/breakin list` / `/breakin clear`；`interject list` / `interject clear` |

CLI（已装运行时）：

```bat
"%USERPROFILE%\.trae\interrupt\app\bin\interject.cmd" add "别改测试文件，只改源码"
python "%USERPROFILE%\.trae\interrupt\app\bin\interject.py" status
```

回合内 Trae 输入框能否发送消息取决于 Trae 自身 UI，未验证；不行就用热键或 CLI。

## 验证步骤（Trae 装好后）

1. 新开会话，让它至少调用一次工具（如「用终端跑 echo hi」）。
2. 看 `~/.trae/interrupt/events.log`：出现 `{"event":"hook.fired","hook_event":"PreToolUse","outcome":"none"}` 说明 hook 已被 Trae 触发执行。
3. 前台按热键（或 `interject add "…"`) 写一条插话；下一条 `hook.fired` 的 outcome 应是 `deny` 或 `block`，模型回复应先用一句话复述新指示。
4. 弹窗不弹时：`interject daemon status` 看守护；`widget.log` 里 `hotkey.ignored` 说明前台判定没过——改 `config.json` 的 `foreground_proc` / `foreground_title` 为 Trae 实际进程名 / 标题后重启守护（`interject daemon stop && interject daemon start`）。

## 卸载

```bash
python adapters/trae/uninstall.py            # 移除 hooks.json 里的条目（先备份）、运行时；停守护；保留数据
python adapters/trae/uninstall.py --purge    # 连收件箱、游标、日志一起删
```

## 测试

仓库根目录：`python -m unittest discover -s adapters/trae/tests -v`。全部用临时 `INTERJECT_HOME` 与临时配置路径，不碰真实 Trae 配置与数据。
