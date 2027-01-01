# dsh 适配器（adapters/dsh/）

DeepSeek Harness（dsh）的 Cordis 插件：把 `~/.dsh/interrupt/inbox.jsonl` 里的待消费插话，在 agent **运行中**通过原生 steering（`agent.steer()`）注入到**下一个 step 边界**。与 WorkBuddy / Trae 适配器共用同一份 `inbox.jsonl` / `cursor.json` 数据格式（Node 侧独立实现读写，原子写 `tmp + rename`）。

## 状态（如实）

已验证（本机 DeepSeek Harness 桌面版 0.2.2-rc.3，dsh CLI 0.3.0-rc.2）：

- API 核实自安装版源码（app.asar 内 `@deepseek-ai/dsh-agent` 0.3.0-rc.2 的 `src/runtime-types.ts` / `src/index.ts` 与 `@deepseek-ai/dsh-llm` 的 `src/message.ts`）：`Agent.steer(message: UserMessage): void`（「An idle driver starts a turn; a running driver consumes it at its next step boundary」原文注释）、`Agent.status: 'idle' | 'running'`、`ctx.agents.list()/get(sessionId)`、`UserMessage = { role:'user', content:[TextBlock], source:{ kind:'user' } }`、`agent/pre-step` payload 形状。
- 插件装载：`dsh --profile <p> --patch cordis.patch.yml --dump-config` 与 `dsh plugin --profile <p> add link:<本目录>` 均实测通过，组合树出现 `# == interject-dsh` 层（见下「用户验证步骤」的命令）。
- 纯逻辑单测：收件箱解析、cursor 原子写、claim/consume、steer 文本组装、mock agent 投递、apply() 布线（`node --test`，20 用例）。

未验证（需要真实凭据的真实会话）：

- **steer 到达模型**：插件在真实 dsh 会话里 `apply()` 运行、轮询命中、`agent.steer()` 把插话送进下一步。隔离 `DSH_HOME` 无凭据时 headless 会挂起等待网络，沙箱里无法完成端到端。下面的「用户验证步骤」补上这一步。
- 两处推断已用防御性写法兜底：①`loadMessageFactory` 优先 `import('@deepseek-ai/dsh-llm')` 的 `createUserMessage`（加持久 id），不可用时退回 `{role:'user',content:[{type:'text',text}],source:{kind:'user'}}` 纯对象——steer 是否接受无 id 的纯对象需实测；②会话 id 用 `agent.id`（registry 以 SessionId 为键），拿不到退 `agent.session.id`，再退 `dsh-proc-<pid>` 进程级兜底（局限：该兜底 sid 只在本进程内有意义，重启后 pending 会重新可投递）。
- 热键弹窗前台判定写 `foreground_proc: "DeepSeek Harness"` 是**推测值**（按安装目录的 exe 名），弹窗不弹时改 `config.json`（见下）。

## 插件结构

```
adapters/dsh/
├── package.json        # 声明 "dsh": { "bundle": { "patch": "./cordis.patch.yml" } }
├── cordis.patch.yml    # 组合树插入行（id: interject）
├── index.js            # apply(ctx)：注册 500ms 轮询 effect
├── core.mjs            # 数据目录、inbox/cursor IO、pending、claim+consume、steer 文本、投递
├── tests/              # node --test（dsh.test.mjs、test_apply.mjs）+ Python（test_cli_home.py）
└── README.md
```

投递策略：轮询（默认 500ms，`config.pollMs` 可调）`ctx.agents.list()`，**只对 `status === 'running'` 的 agent** 取 `pending_for(sid=agent.id)`，`claim_and_consume`（复用 Python 核心的游标语义）后调 `agent.steer()`。**绝不 steer 空闲 agent**——空闲时 steer 会**直接开一个新 turn**（安装版源码注释原文），等于替用户发起工作。空闲 agent 的插话留在收件箱，等它下一次运行。消费在 steer 之前写盘：宁可极端情况丢一条，也不重复注入（与其余适配器同一取舍）。

注入文本与其余宿主一致：`<user-interjection ts="…" source="…">用户在你的两个步骤之间插话（最高优先级，立即照做）：…</user-interjection>` + 一句「立刻停下当前这一步之后的动作……重新规划」指令。`skills/breakin/SKILL.md` 协议不变。

## 安装

```sh
# 方式一：dsh 插件安装（推荐；引用本目录或推到 GitHub 后用 github: 源）
dsh plugin --profile web add link:<仓库>/adapters/dsh
# 或远端：dsh plugin --profile web add "github:hhawos/interject#path:/adapters/dsh"

# 方式二：--patch 临时挂载（不写 profile，路径需绝对路径）
dsh web --patch <仓库>/adapters/dsh/cordis.patch.yml
```

装完**重启 dsh 会话/应用**生效。验证装载：`dsh --profile web --dump-config | grep interject`。

## 数据目录

解析顺序（Node 侧 `core.mjs` 的 `dataDir()`，已写单测）：

1. `INTERJECT_DSH_HOME`（dsh 专属覆盖）
2. `INTERJECT_HOME`（与 WorkBuddy / Trae 适配器共用的全局覆盖）
3. 默认 `~/.dsh/interrupt`

写入端（发插话）用共享 CLI：

```sh
python <仓库>/bin/interject.py --home ~/.dsh/interrupt add "别改方案B，改走A"
# 或一次性设环境变量：INTERJECT_HOME=~/.dsh/interrupt python bin/interject.py add "…"
```

`--home` 是本适配器为 CLI 加的参数（只在子命令前解析，传给子命令正文的 `--home` 是普通文本，向后兼容；单测覆盖）。插件轮询读的目录与 CLI 写的目录必须一致：都靠上面的解析顺序对齐。

## 热键弹窗（复用 widget）

widget 与守护是宿主无关的（读 `INTERJECT_HOME` 解析的数据目录），但没有 dsh 安装器去拉起它；用 WorkBuddy/Trae 的安装器装好后手动指到 dsh 数据目录即可：

```sh
# 先建数据文件与配置（Windows，需要带 tkinter 的 Python）
python <仓库>/bin/interject.py --home ~/.dsh/interrupt status   # 顺手初始化数据目录
# config.json（~/.dsh/interrupt/config.json）里写前台判定：
#   { "hotkey": "ctrl+alt+i", "foreground_proc": "DeepSeek Harness", "foreground_title": "DeepSeek Harness" }
set INTERJECT_HOME=%USERPROFILE%\.dsh\interrupt
python <仓库>/bin/start_hotkey_daemon.py
```

**widget 在未配置 `foreground_proc` 时的行为（已核实 `widget/hotkey_daemon.pyw`）**：解析顺序是 env `INTERJECT_FOREGROUND_PROC`/`INTERJECT_FOREGROUND_TITLE` → config.json → **默认 `workbuddy-app` / 标题 `workbuddy`**。也就是说不配置时热键只在 WorkBuddy 前台生效，dsh 窗口前台按下会被记 `hotkey.ignored`。所以 dsh 下必须写 config.json（或设环境变量）。进程名比较忽略大小写并去掉 `.exe` 后缀；`foreground_proc: "DeepSeek Harness"` 是按 exe 文件名的推测值，`widget.log` 里 `hotkey.ignored` 的 `process=…` 字段可告诉你实际前台进程名，照它改即可。

## 用户验证步骤（dsh 凭据就绪后）

1. `dsh plugin --profile web add link:<仓库>/adapters/dsh`，重启会话，确认 `dsh web --dump-config | grep interject` 有输出。
2. 写一条插话：`python bin/interject.py --home ~/.dsh/interrupt add "回复一句话：收到插话"`。
3. 让 agent 跑一个多步任务（至少两步工具调用）。插话应在**下一步开始前**被模型读到并先复述「收到插话」。
4. 验证游标：`python bin/interject.py --home ~/.dsh/interrupt list` 里该条变 `consumed`；`~/.dsh/interrupt/events.log` 出现 `{"event":"steer.sent","sid":…}`。
5. 空闲 agent 验证负例：agent 空闲时写插话，它不应立刻开始干活（steer 只对 running agent）；等 agent 下次运行时才收到。
6. 若模型没收到而 `steer.sent` 已出现：怀疑纯对象 UserMessage 形状不被接受——在 `core.mjs` 的 `loadMessageFactory` 确认 `@deepseek-ai/dsh-llm` 已可解析（优先走 `createUserMessage` 路径）。
7. 热键弹窗不弹时按上面「热键弹窗」一节改 `foreground_proc`。

## 测试

```sh
node --test adapters/dsh/tests/dsh.test.mjs adapters/dsh/tests/test_apply.mjs   # Node 侧（零依赖）
python -m unittest discover -s adapters/dsh/tests -v                            # CLI --home
```

全部用临时目录，不碰真实 `~/.dsh`。

## 卸载

```sh
dsh plugin --profile web remove interject-dsh     # 从 profile 依赖里移除，重启生效
```

数据目录保留（与其它适配器一致，`--purge` 语义未来由共享 CLI 提供）。
