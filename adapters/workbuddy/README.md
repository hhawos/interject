# WorkBuddy 适配器

把 interject 接到 WorkBuddy 桌面端：用 `~/.workbuddy/settings.json` 的 `hooks` 字段在回合边界投递插话，并把 `skills/interrupt/SKILL.md` 安装成 WorkBuddy 技能（`~/.workbuddy/skills/interrupt/SKILL.md`）。

实测环境：WorkBuddy 桌面版 5.13.2（Windows）。更早版本或别的平台没验证过，见文末「限制」。

## 目录

```
adapters/workbuddy/
  install.py                 幂等安装：拷贝运行时、装 skill、合并 settings.json hooks、--autostart
  uninstall.py               卸载：移除 hooks / skill / 运行时（--purge 连数据一起删）
  core.py                    收件箱、游标、事件日志（hook、CLI、小窗共用）
  hooks/interject_hook.py    单进程 hook：按 stdin 的 hook_event_name 分发
  bin/interject.py           CLI 实现（add / list / clear / status）
  widget/hotkey_popup.pyw    全局热键小窗（仅 Windows；tkinter + ctypes RegisterHotKey，无第三方依赖）
  templates/                 interject.cmd / start_widget.vbs / 开机启动 vbs（仅 Windows 使用）
  tests/test_hook.py         hook、CLI、settings 合并的单元测试
  tests/test_install.py      可移植层单测：hook 命令构造、路径解析、平台降级
```

安装后的布局（`~/.workbuddy/interrupt/`，可用 `INTERJECT_HOME` 覆盖）：

```
~/.workbuddy/interrupt/
  app/  core.py  hooks/interject_hook.py  bin/interject.py  bin/interject.cmd
        widget/hotkey_popup.pyw  widget/start_widget.vbs  README.md
  inbox.jsonl   插话收件箱（追加写）
  cursor.json   每会话已消费 id + 全局作废 id
  config.json   {"hotkey": "ctrl+alt+i"}
  events.log    hook / CLI 事件日志（hook.fired 为主）
  widget.log    热键小窗日志
  widget.pid    小窗进程号
~/.workbuddy/skills/interrupt/SKILL.md   模型侧「插话协议」
```

## 安装

在仓库根目录执行：

```bash
python adapters/workbuddy/install.py               # 写入 hook + skill + 运行时
python adapters/workbuddy/install.py --autostart   # Windows：另外写 Startup 启动项（开机自启小窗）
python adapters/workbuddy/install.py --no-autostart  # Windows：删掉之前写的启动项
```

- `install.py` 先把 `~/.workbuddy/settings.json` 备份为 `settings.json.bak-interrupt-<时间戳>`，再合并 4 条 hooks，只动 `hooks` 这一个键；写失败或写后 JSON 复验失败会回滚到原始字节。重复执行不会重复追加，也不会重复备份（内容已一致时直接跳过并打印「已是最新」）。
- 数据目录与 hook、CLI、小窗共用同一套解析：默认 `~/.workbuddy/interrupt`，设了 `INTERJECT_HOME` 就用它。
- WorkBuddy 在进程启动时读取 `settings.json`，所以装完建议完全退出 WorkBuddy（托盘退出）再重新打开。实测较新版本会在下一次工具调用时读到新 hooks，但重启最稳。如果退出时 WorkBuddy 把 `settings.json` 覆盖回去，重跑一次 `install.py`。
- 安装器不会往仓库里写任何生成文件；所有渲染产物（`interject.cmd`、`start_widget.vbs`）都在 `~/.workbuddy/interrupt/app/` 下。

### 运行时解释器怎么选

hook 命令里写的是安装时选中的解释器绝对路径，按顺序找：

1. 环境变量 `INTERJECT_PYTHON`（手动指定，优先级最高）
2. 运行 `install.py` 的 `sys.executable`
3. PATH 上的 `python3` / `python`

hook 只用标准库（在 3.13 上测试，按语法应兼容 Python 3.9+）。

热键小窗额外要求解释器能 `import tkinter`（找不到就跳过小窗，见下）。在 Windows 上装好、给 WorkBuddy 用的 python 若没有 tkinter（部分打包版就是这样），在 PATH 里放一个带 tkinter 的 python，或把 `INTERJECT_PYTHON` 指向它，再运行安装器。

写完 settings 后，hook 命令长这样（Git Bash，单引号转义，路径含空格也安全）：

```
P='C:/Program Files/Python312/python.exe'; [ -x "$P" ] || P=python; "$P" -S 'C:/Users/<你>/.workbuddy/interrupt/app/hooks/interject_hook.py' 2>/dev/null; exit 0
```

## 平台行为

| 平台 | hooks + CLI | 热键小窗 | `--autostart` |
| --- | --- | --- | --- |
| Windows + 带 tkinter 的 python | 可用 | 可用 | 可用（写 Startup 的 `Interrupt Hotkey.vbs`） |
| Windows，没有 tkinter | 可用 | 不可用，安装器打印提示并降级为纯 CLI | 跳过并提示 |
| macOS / Linux | 可用（生成 POSIX 可执行包装器 `app/bin/interject`） | 不提供（`hotkey_popup.pyw` 直接退出并提示） | 跳过并提示 |

降级不会让安装失败：小窗只是可选入口，CLI 与 hooks 仍然完整工作。

hook 引擎在 Windows 上用 Git Bash 执行命令（`bash.exe -c "<command>"`），macOS / Linux 假定同样走 POSIX shell。如果宿主版本改用别的 shell，请按 `install.py` 的 `build_hook_command` 调整后重跑。

## 启动热键小窗（仅 Windows）

```bat
wscript "%USERPROFILE%\.workbuddy\interrupt\app\widget\start_widget.vbs"
```

或双击该 `start_widget.vbs`（`pythonw.exe` 启动，无黑框）；开机自启见上面的 `--autostart`。

小窗常驻后按 `Ctrl+Alt+I`：屏幕中下方出现输入框，底部提示「待消费 N 条」，`Enter` 写入收件箱并显示「已插话 ✓ 待消费 N 条」后约 0.9 秒收起，`Esc` 取消。可连续按热键写多条，按时间顺序一起注入。

- 改热键：编辑 `~/.workbuddy/interrupt/config.json` 的 `"hotkey"`（如 `"ctrl+alt+j"`，支持 ctrl / alt / shift / win + 字母 / 数字 / F1–F24），结束旧小窗进程后重启。
- 热键被别的程序占用：小窗不崩溃，`widget.log` 写 `hotkey.register.failed err=1409` 并注明回退 CLI，进程退出。改用 CLI 即可。

## CLI

```bat
rem Windows
"%USERPROFILE%\.workbuddy\interrupt\app\bin\interject.cmd" add "别改测试文件，只改源码"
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
- `list`：每条标 `PENDING` / `consumed` / `voided`，末尾给待消费合计。
- `clear`：把所有待消费插话标为作废（历史保留）。
- `status`：待消费数、每会话未消费数、热键配置、小窗进程是否存活、`events.log` 最后 10 行。

## Hook 行为（`~/.workbuddy/settings.json` → `hooks`）

| 事件 | matcher | 有待消费插话时 | 游标 |
| --- | --- | --- | --- |
| `PreToolUse` | `*` | `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"<插话全文+指令>"}}` | 前移 |
| `PostToolUse` | `*` | `{"hookSpecificOutput":{"hookEventName":"PostToolUse","additionalContext":"<插话全文+指令>"}}` | 前移 |
| `Stop` | 无 | `{"decision":"block","reason":"<插话全文+指令>"}` | 前移 |
| `UserPromptSubmit` | 无 | 无输出；把当时所有待消费插话标为作废 | 作废 |

- 无插话时：无输出、退出码 0。
- 注入文本形如 `<user-interjection ts="2026-01-01T12:00:00+08:00" source="hotkey">用户在你执行 Edit 之前插话（最高优先级，立即照做）：别改测试文件</user-interjection>` 后跟一句明确指令；多条按时间升序各包一层。
- 游标按 `session_id` 隔离；某会话没有游标记录时，所有未作废且未被任何会话消费过的条目都算待消费（首次注入）。并发写用 `state.lock` 锁文件，游标用临时文件 + `os.replace` 原子替换。
- 子代理事件（`agent_type` 不在主会话名单里；默认名单 `cli` / `default` / `main` / `workbuddy` / `codebuddy` / `codebuddy-code` / `primary`）跳过注入且不消费游标，避免后台子代理把插话吞掉。给主会话换了自定义 agent 名时，在 `config.json` 加 `"main_agent_types": ["你的名字", "cli"]`。
- 任何异常（坏 JSON、缺字段、core 缺失、写盘失败）只记 `hook.error`，退出码 0 且无输出；命令尾部固定 `exit 0`，python 路径失效时退回 PATH 里的 `python`。

协议细节、生命周期与取舍见 [`docs/DESIGN.md`](../../docs/DESIGN.md)。

## 数据文件

- `events.log` 里每次 hook 调用一行 `hook.fired`：`hook_event`、`session_id`、`tool`、`outcome`（`deny` / `inject` / `block` / `void` / `none` / `skip_subagent`）、`count`、`ids`。>512 KB 轮转为 `events.log.1`。
- `widget.log`：`hotkey.register.ok`、`hotkey.pressed`、`widget.interject`、`hotkey.register.failed` 等。
- `install.log`：每次安装 / 卸载结果。

## 自己验证

1. 单元测试（仓库根目录）：`python -m unittest discover -s adapters/workbuddy/tests -v`。全部用临时目录，不碰真实数据。
2. 装好后看 settings：`~/.workbuddy/settings.json` 的 `hooks.PreToolUse[].hooks[].command` 含 `interject_hook.py`。
3. 重启 WorkBuddy，新开一个任务让它至少调用一次工具（例如「用 Bash 跑 `echo hi`」）。
4. 打开 `~/.workbuddy/interrupt/events.log`，应看到 `{"event": "hook.fired", "hook_event": "PreToolUse", ..., "outcome": "none"}`，说明 hook 已被引擎调用。
5. 任务运行中按 `Ctrl+Alt+I` 输入一句明显改变方向的话（例如「停，改用一个 Python 脚本重新做」），或 `interject add "..."`；下一条 `hook.fired` 的 `outcome` 应为 `deny`（工具前）或 `block`（收尾时），模型回复中应出现一句话复述新方向。

## 限制（如实）

- **不能打断正在流式生成的 thinking / 文本**。WorkBuddy 桌面端没有「运行中往对话框插话」的能力，插话只在边界生效：下一个工具调用前、一次工具返回后、回合结束前。
- 如果 agent 整个回合不调用任何工具并且已经结束，插话留在收件箱，等该会话下一次工具调用或结束边界才注入；如果用户在对话框里直接发了新消息，残留插话被 `UserPromptSubmit` 作废，不会重复或过期注入。
- `Stop` hook 只在正常完成（`stopReason=completed`）时能把回合拉回来继续；用户手动点停止（interrupted / cancelled）时引擎会丢弃 `Stop` block，这时插话留在队列里，下次该会话工具调用时注入。
- 作废是全局的：任意会话里用户在对话框发新消息，都会作废当前所有待消费插话。
- 子代理不消费也不接收插话（见上）。
- hook 每次调用是一个新 python 进程：经 Git Bash 实测 8 次为 209–253 ms（中位 217 ms），空闲后第一次最高约 0.5 s，这笔开销加到每个工具调用上；不需要插话时可在 `settings.json` 里临时删掉 `hooks.PostToolUse` 降噪，或卸载。
- Windows 上依赖 Git Bash（WorkBuddy 在该平台本来就要求它）。python 解释器路径写在 hook 命令里，升级 / 卸载 python 后要重跑 `install.py`。
- 只在 WorkBuddy 桌面版 5.13.2（Windows）实测过；macOS / Linux 路径按 POSIX shell 实现并有单测覆盖命令拼接，但没有在真实宿主上验证。

## 故障排查

| 现象 | 检查 |
| --- | --- |
| `events.log` 一直没有 `hook.fired` | 是否重启过 WorkBuddy；`settings.json` 里 `hooks` 是否还在（重跑 `install.py`）；WorkBuddy 日志（`~/.workbuddy/logs/`）里搜 `[HookExecutor] spawn` 或 `Hook` |
| `hook.fired` 有但 `outcome` 总是 `none` | 插话没写进去（`interject list`）；或插话的会话不是主会话（看 `skip_subagent`） |
| 按热键没反应 | 小窗进程在不在（`interject status` 看「小窗进程」）；`widget.log` 最后几行；热键被占用就改用 CLI |
| 模型收到插话却继续原方向 | 检查 `~/.workbuddy/skills/interrupt/SKILL.md` 是否存在；模型偶尔会忽略提示词，重新插一条更明确的 |
| `settings.json` 写失败 | 看 `~/.workbuddy/interrupt/install.log`；用 `settings.json.bak-interrupt-*` 恢复 |

## 卸载

```bash
python adapters/workbuddy/uninstall.py            # 移除 hooks、skill、运行时、Startup 启动项，保留数据
python adapters/workbuddy/uninstall.py --purge    # 连数据一起删
```

卸载后重启 WorkBuddy 生效。卸载不会动 `settings.json` 里别人的 hooks；数据目录同样遵循 `INTERJECT_HOME`。
