# duet GUI 落地方案

> **定位**：给 duet 加一个只做一件事的本地 Web 界面——看清、控制"实施者 ↔ 验证者"的轮次循环。
>
> **写法**：本文按"接口约定 + 验收标准"的方式写，既能给人照着做，也能直接作为 duet 的方案文件，让两个 agent 自举实现（见 §8）。
>
> **验证课题**：[topics/cron-next/](topics/cron-next/README.md)。

---

## 0. 目标与原则

**目标**：在浏览器里完成 duet 命令行版的全部日常操作——开始、继续、暂停、立即停止、插话、回复受阻、加轮次、看报告、接管会话；同时实时看到两个 agent 在做什么、**当前在第几阶段**、每轮结论如何、缓存命中率是多少。

**多阶段**（引擎需新增，规格见 §2.8；GUI 需要展示）：方案中如果有 `## 阶段 N：标题`（或 `## Phase N` / `## Stage N`）形式的二级标题，引擎逐阶段推进：
- 每个阶段都执行"并行（实施 ∥ 建测试）→ 验证 → 打回修复"的循环；
- 验证者给出 PASS 后才进入下一阶段；
- 轮次上限按阶段分别计算；
- 多阶段时报告文件名带 `P<阶段>-` 前缀，例如 `P2-R01-implementer.md`。

**四条原则**（实现过程中任何取舍都以此为准）：

1. **零依赖**：Python 3.9+ 标准库，加一个内联 CSS/JS 的 HTML 文件。不用 Node、不需要构建步骤、不加载 CDN。
2. **零侵入**：GUI 只是引擎的另一个前端。**发给 agent 的消息内容与命令行版逐字节一致**（人类主动插的话除外）；不加 hook、不加 MCP、不改系统提示。
3. **一份状态**：CLI 和 GUI 共用 `.duet/`，可以交替使用（但同一时刻只能有一个在跑）。
4. **只做一件事**：以下明确**不做**——

| 不做 | 理由 / 替代 |
|---|---|
| git worktree 管理、diff 查看器、提交与 PR | 用 IDE、T3 Code 或 Orca 打开同一个仓库即可 |
| 内置浏览器、手机端、远程访问、多用户 | 超出"本机单人"场景 |
| 多项目同时运行、看板、任务队列 | 一个 serve 进程只对应一个项目 |
| 编辑提示词的 UI | 直接编辑 `.duet/prompts/*.md` |
| Windows 支持 | 先只保证 macOS / Linux |

---

## 1. 总体架构

```mermaid
flowchart LR
  subgraph Browser["浏览器 ui/index.html"]
    UI["状态栏 · 时间线 · 实时流 · 输入框"]
  end
  subgraph Server["duet.py serve（duet_server.py）"]
    API["HTTP JSON API"]
    SSE["SSE 事件流"]
    CTL["Controller：引擎线程 + 控制信号"]
  end
  subgraph Engine["duet.py 引擎"]
    TEAM["Team 轮次循环"]
    BUS["EventBus"]
    IA["Interaction 接口"]
  end
  UI -- "POST /api/*" --> API --> CTL --> TEAM
  TEAM --> BUS --> SSE --> UI
  BUS --> LOG[".duet/events.jsonl"]
  TEAM --> IA
  TEAM --> CLI1["claude -p"]
  TEAM --> CLI2["codex exec"]
```

**文件布局**：

```
duet.py              引擎 + CLI（新增 serve 子命令，按需 import duet_server）
duet_server.py       HTTP/SSE 服务、Controller、WebInteraction
ui/index.html        单页界面（内联 CSS/JS，无外部资源）
tests/fakes/         假 agent：不消耗 token 即可端到端测试（§5）
tests/               实施者的单元测试
acceptance_tests/    验证者的验收测试
```

---

## 2. 引擎改造（duet.py）

### 2.1 事件总线 EventBus

- 引擎里所有面向人的输出改为 `bus.emit(type, **fields)`。
- 每个事件是一个 dict：`{"seq": int, "ts": float, "type": str, ...fields}`。
- **seq**：从 1 开始严格递增，跨进程延续——启动时读取 `.duet/events.jsonl` 最后一行的 seq，接着往下编号。
- **写入顺序**：先追加写入 `.duet/events.jsonl`（一行一个 JSON，写完立即 flush），再分发给订阅者。
- **订阅者 sink**：
  - `ConsoleSink`：CLI 使用，输出效果与当前 duet 基本一致；
  - `SSEHub`：GUI 使用。
- `reset` 和 `--fresh` 会把 `events.jsonl` 与其它记录一起归档。

**事件类型（接口约定，字段名固定）**：

| type | 关键字段 | 何时发出 |
|---|---|---|
| `run_started` | plan, implementer, verifier, max_rounds, pause_each, stage, stages | 每次开始或继续运行。stages 为阶段标题列表，单阶段时为空列表 |
| `stage_started` | stage, total, title | 进入某个阶段（仅多阶段方案） |
| `stage_passed` | stage, title, rounds, report | 某个阶段验证通过（仅多阶段方案） |
| `turn_started` | label, role, cli, model, stage, round, kind | 调用某个 agent 前 |
| `activity` | label, role, tool, detail | agent 每次调用工具（detail 截断到 200 字符） |
| `turn_finished` | label, role, stage, round, secs, usage{in,cached,out}, report, sent, status, verdict, preview | 一轮调用结束。report / sent 是 rounds/ 下的文件名；status 为 READY / BLOCKED / null；verdict 为 PASS / FAIL / BLOCKED / null；preview 为报告前 14 行 |
| `handoff` | to, round, kind | 新的待发消息生成后 |
| `warning` | message | 例如实施者改动了测试目录、缺少 TESTS: READY |
| `waiting` | desc, to, round | 进入人工确认（gate）等待 |
| `blocked` | role | 某个角色报告受阻 |
| `stopped` | reason | 被立即停止 |
| `run_finished` | status, round, usage | 循环退出。status 取值见 §2.6 |
| `error` | message | 某轮失败（CLI 出错、超时等） |

### 2.2 人机交互接口 Interaction

把 `Team.gate()` 和受阻时的 `input()` 抽象成接口，交给引擎注入：

```python
class Interaction:
    def gate(self, desc: str, to: str, rnd: int) -> str | None: ...  # 返回附加说明（"" 表示直接继续），None 表示停止
    def blocked(self, role: str) -> str | None: ...  # 返回给该角色的回复，None 表示停止
```

- `ConsoleInteraction`：保持现在的终端行为。
- `WebInteraction`：内部阻塞在 `threading.Event` 上，等待 Controller 送来的 continue / reply / stop 信号。

### 2.3 立即停止（取消正在运行的一轮）

- `Agent.run` 用 `start_new_session=True` 启动子进程，并把进程对象保存在 `self.proc`。
- `Agent.cancel()` 用 `os.killpg` 杀掉整个进程组——agent 自己启动的 bash、测试进程也要一起结束。
- 被取消的一轮抛出 `Cancelled`：
  - **待发消息保持不变**，轮次号不变；
  - 状态置为 `stopped`，发出 `stopped` 事件；
  - 不写 rounds 报告（`.in.md` 可以保留）。
- 继续运行时重发同一条待发消息，label 按现有规则自动加 `-2` 后缀。
- 第 1 轮（并行阶段）停止时，两个进程都要取消；已经完成的一方结果保留（沿用现有的 `boot` 记录）。

### 2.4 发出的消息落盘

`turn()` 在调用 agent 之前，把本轮发出的完整消息写入 `.duet/rounds/<label>.in.md`。GUI 的"发送"页读的就是这个文件，AC-E3 的逐字节对比也依赖它。

### 2.5 运行锁

- 锁文件为 `.duet/run.lock`，内容是 JSON：`{"pid": int, "mode": "cli"|"gui", "started": float}`。
- CLI 的 `run` / `say` 和 GUI 启动引擎线程前都要获取锁，退出时释放（`finally` 和 `atexit` 都要处理）。
- 如果锁中 `pid` 对应的进程已经不存在（`os.kill(pid, 0)` 失败），视为陈旧锁，直接接管。
- 获取锁失败时：CLI 打印"已有运行实例（mode, pid）"并以退出码 1 退出；API 返回 409。
- GUI 的 serve 进程空闲时**不持有锁**，只在引擎线程运行期间持有，这样 GUI 开着时也能在终端跑 CLI。

### 2.6 状态值

`state.json` 中的 `status` 取以下值之一：

| status | 含义 | 引擎线程 |
|---|---|---|
| `idle` | 尚未开始，或刚重置 | 无 |
| `running` | 正在调用 agent | 运行中 |
| `waiting` | 在 gate 等待人工确认 | 运行中（阻塞） |
| `blocked` | 某个角色受阻，等待人类回复 | CLI 下退出；GUI 下阻塞等待 |
| `stopped` | 被立即停止 | 无 |
| `max_rounds` | 达到轮次上限 | 无 |
| `done` | 验证通过 | 无 |
| `error` | 某轮失败 | 无 |

### 2.7 CLI 行为保持不变

`init / run / status / say / reset` 的参数、输出含义、退出码（0 完成、2 达上限、3 受阻、1 出错、130 中断）全部保持。改造后的变化只有三处：多出 `events.jsonl`、`.in.md`、`run.lock`（以及 §2.8 的多阶段能力）。

### 2.8 多阶段方案（阶段门禁）

**目的**：一份方案分成若干阶段，每个阶段必须经验证者 PASS 才进入下一阶段，否则打回修复。验证课题 [topics/cron-next/PLAN.md](topics/cron-next/PLAN.md) 就是 3 阶段方案。

**1）解析规则**

- 匹配正则为 `^##(?!#)\s*(?:阶段|phase|stage)\s*(\d+)\s*[:：.、\-—]?\s*(.*)$`（不区分大小写）。每个匹配行开始一个阶段。
- 阶段标题取去掉 `#` 后的整行文字（例如 `阶段 2：计算下次触发时间`）。
- 阶段正文从阶段标题行开始，到下一个任意二级标题（`^##(?!#)`）之前结束。三级及更低级的标题属于正文。
- 阶段标题少于 2 个时，按单阶段运行，行为与现在完全一致（包括文件名、消息内容和输出）。

**2）流程**

```
阶段 k：并行（实施 ∥ 建测试）→ 验证 ⇄ 修复 … 直到 VERDICT: PASS
         └→ k < N：进入阶段 k+1（轮次重置为 0，重新进入并行启动步骤）
         └→ k = N：状态变为 done
```

- `max_rounds` / `--rounds` 是**每个阶段**的轮次上限。
- 达到上限时停在当前阶段（`stage` 不变）；提高上限后继续，不会跳过阶段。
- 受阻、提醒、人类插话等机制在每个阶段内照常工作。
- `--pause` 在阶段切换处也会停下；gate 描述形如：`「阶段 2：…」第 1 轮：实施者开发 ∥ 验证者独立编写验收测试`。
- `--note` 在并行启动步骤里只作用于**当前阶段**的启动消息，用后清空。

**3）消息（缓存友好：只追加、不重发方案）**

- **阶段 1** 的启动消息仍然用 `prompts/implementer.md` / `prompts/verifier.md`（包含完整方案）。
  - 在两个模板「现在开始」一节的开头插入占位符 `{{stage_note}}`，单阶段时替换为空串。
  - 实施者的 stage_note：`本方案分 {N} 个阶段，逐阶段推进：每个阶段须经验证者给出 PASS 才进入下一阶段。现在只做「{阶段 1 标题}」，不要提前实现后续阶段。`
  - 验证者的 stage_note：`本方案分 {N} 个阶段，逐阶段推进：每个阶段须经你给出 PASS 才进入下一阶段。现在只为「{阶段 1 标题}」编写验收测试，不要为后续阶段写测试；建议测试文件按阶段命名（如 test_stage1_*.py）。`
- **阶段 k（k ≥ 2）** 的启动消息用仓库中已提供的模板 [prompts/stage_implementer.md](prompts/stage_implementer.md) / [prompts/stage_verifier.md](prompts/stage_verifier.md)。
  - 占位符：`{{stage_title}}`、`{{stage_no}}`、`{{stage_total}}`、`{{stage_text}}`（该阶段的完整正文）。
  - 这条消息作为新的一轮，追加到两个角色**各自原有的会话**中，不新开会话，也不重发整份方案。
- **转交模板**：`to_verifier.md` / `to_implementer.md` 的标题从 `第 {{round}} 轮` 改为占位符 `{{where}}`。
  - 多阶段时，where = `阶段 k/N · 第 r 轮`；单阶段时 = `第 r 轮`。
  - `to_verifier.md` 的结尾改为：`请运行全部验收测试（多阶段方案含此前各阶段的测试，确认无回归）并验证本轮成果，按「验证结论」格式回复。`
- **验证者模板**：`verifier.md` 中 PASS 的定义补充为"多阶段方案中表示当前阶段全部满足且此前阶段无回归"。
- **硬性要求**：任何发出的消息里都不得残留未替换的 `{{...}}`。

**4）状态、文件名、输出**

- `state.json` 新增字段：
  - `stage`：从 1 开始的当前阶段；
  - `stages`：阶段标题列表；
  - `stage_log`：每个已通过的阶段一条 `{stage, title, rounds, report}`。
  - 读取缺少这些字段的旧状态文件时，按单阶段的默认值处理。
- 多阶段时，所有 rounds 文件名加前缀 `P<k>-`，例如 `P1-R00-verifier-tests.md`、`P2-R01-implementer.md`、`P3-R02-verifier-remind.md`。
  - 相应地，§3.3 中 `/api/file` 的文件名正则扩展为 `^(P\d+-)?R\d{2}-[a-z-]+(-\d+)?(\.in)?\.md$`。
- 命令行输出：
  - 进入阶段时打印 `══ {标题}（k/N）══`；
  - 阶段通过时打印 `✅ 「{标题}」验证通过（r 轮）→ 进入下一阶段`；
  - 结束时的汇总逐行列出各阶段的轮数；
  - `status` 显示当前阶段和已通过的阶段。
- 对应的事件是 §2.1 中的 `stage_started` / `stage_passed`。

---

## 3. 服务端（duet_server.py）

### 3.1 启动

```
python3 duet.py [-C 项目目录] serve [--port 8765] [--host 127.0.0.1] [--no-open]
```

- `--port 0` 表示随机端口。
- 启动后打印 `duet GUI: http://127.0.0.1:<port>/`，并用 `webbrowser` 打开该地址（加 `--no-open` 则不打开）。
- 使用 `http.server.ThreadingHTTPServer`。服务进程内只有一个 Controller，同一时刻最多一个引擎线程。
- 如果 `--host` 不是 127.0.0.1 或 localhost，打印醒目警告：agent 拥有本机执行权限，暴露到网络有风险。

### 3.2 安全（agent 有执行权限，必须防止浏览器跨站调用）

- **token**：每次启动用 `secrets.token_hex(16)` 生成。服务 `/` 时注入到 HTML 的 `<meta name="duet-token" content="...">` 中。
- **鉴权**：所有 `/api/*` 请求必须带请求头 `X-Duet-Token`。SSE 因为 EventSource 无法设置请求头，改用 `?token=` 参数。不匹配返回 **403**。
- **Host 校验**：只接受 `127.0.0.1:<port>` 或 `localhost:<port>`，否则返回 403，用来防 DNS rebinding。
- **POST 请求**：
  - 必须是 `Content-Type: application/json`，否则返回 415；
  - 如果带 `Origin` 头，必须与服务地址一致，否则返回 403。
- **文件读取**：只允许读 `.duet/rounds/` 下、名字符合正则的文件（见 §3.3）。

### 3.3 API（接口约定）

所有响应都是 JSON。出错时返回 `{"error": "中文说明"}` 加相应状态码。

| 方法 | 路径 | 请求体 | 成功响应 | 主要错误 |
|---|---|---|---|---|
| GET | `/` | — | HTML | — |
| GET | `/api/state` | — | 状态对象（下文） | 403 |
| GET | `/api/events?token=&since=N` | — | SSE 事件流 | 403 |
| GET | `/api/file?name=...` | — | `{"name", "text"}` | 400 名字非法；404 不存在 |
| POST | `/api/run` | `{plan?, fresh?, rounds?, impl?, verify?, pause_each?}` | 202 `{"ok": true}` | 409 正在运行或被锁；400 方案文件不存在 |
| POST | `/api/continue` | `{note?, rounds?}` | 202 | 409（见下文语义） |
| POST | `/api/pause` | `{}` | 200 | 409 未在运行 |
| POST | `/api/stop` | `{}` | 200 | 409 未在运行 |
| POST | `/api/note` | `{text}` | 200 | 409 没有待发消息 |
| POST | `/api/reply` | `{text}` | 202 | 409 不在受阻状态 |
| POST | `/api/say` | `{role, text}` | 202（回复以事件形式推送） | 409 正在运行；400 角色未知或该角色还没有会话 |
| POST | `/api/reset` | `{}` | 200 | 409 正在运行 |

**语义**：

- **`run`**：与 `duet.py run` 等价。`impl` / `verify` 的格式同 CLI，例如 `"codex:gpt-5"`。`pause_each=true` 等价于 `--pause`。
- **`continue`**：
  - 若状态为 `waiting`：放行 gate，`note` 追加到这条待发消息的末尾（格式与 CLI 相同：`\n【人类补充】\n...`）。
  - 若状态为 `stopped`、`max_rounds` 或 `error`：重新启动循环；`rounds` 用来提高轮次上限。
  - 若状态为 `done` 或 `idle`：返回 409。
- **`pause`**：一次性请求——当前这轮结束后，在下一次转交前进入 `waiting`。
- **`stop`**：立即取消正在运行的一轮（§2.3），3 秒内生效。
- **`note`**：把文字追加到当前待发消息的末尾（运行中也可以，在发出前生效）。
- **`reply`**：受阻时把人类回复发给受阻的角色，然后继续循环。

**`/api/state` 返回字段**：

```json
{
  "workdir": "/abs/path", "plan": "/abs/PLAN.md", "plans": ["PLAN.md", "..."],
  "phase": "bootstrap|loop", "status": "idle|running|waiting|blocked|stopped|max_rounds|done|error",
  "stage": 2, "stages": ["阶段 1：…", "阶段 2：…", "阶段 3：…"],
  "stage_log": [{"stage": 1, "title": "阶段 1：…", "rounds": 2, "report": ".../P1-R02-verifier.md"}],
  "round": 2, "max_rounds": 5, "pause_each": false,
  "pending": {"role": "verifier", "round": 2, "kind": "handoff"},
  "waiting": {"desc": "...", "to": "verifier", "round": 2},
  "blocked_role": null,
  "agents": {"implementer": {"cli": "claude", "model": ""}, "verifier": {"cli": "codex", "model": ""}},
  "sessions": {"implementer": "uuid", "verifier": "uuid"},
  "resume_cmds": {"implementer": "claude --resume ...", "verifier": "codex resume ..."},
  "usage": {"implementer": {"in": 0, "cached": 0, "out": 0, "turns": 0}},
  "rounds_files": ["R00-verifier-tests.md", "R01-implementer.md", "..."],
  "running": true, "lock": {"pid": 123, "mode": "gui"},
  "last_seq": 87
}
```

其中 `plans` 是项目根目录下的 `*.md` 文件列表，供开始对话框选择。

**SSE 格式**：每个事件一帧：

```
id: <seq>
event: <type>
data: <JSON 全文>

```

- 连接时先回放 seq 大于 `since`（或请求头 `Last-Event-ID`）的历史事件，再推送实时事件。
- 回放与实时之间不重复、不遗漏：实现时先订阅，再读文件，按 seq 去重。
- 每 15 秒发一行 `: ping` 注释作为心跳。

---

## 4. 界面（ui/index.html）

### 4.1 布局

```
┌───────────────────────────────────────────────────────────────────────────────┐
│ duet · PLAN.md   claude → codex   第 2/5 轮   [● 运行中]   实施 82% · 验证 90%  │
│ 阶段  [✔ 1 解析]──[● 2 计算]──[○ 3 命令行]                                     │
│ [开始/继续] [本轮后暂停] [立即停止] [接管会话▾] [重置]                         │
├──────────────────────────────────────────────┬────────────────────────────────┤
│ 时间线                                        │ 实时 · 实施者 (claude)   ⏱ 01:12 │
│ ── 阶段 1：解析 ✔ 通过（2 轮）── [折叠]        │                                │
│ ── 阶段 2：计算 ──                          │                                │
│ ┌ 第 1 轮 ───────────────────────────────┐   │  · Write slug.py               │
│ │ [实施汇报 READY 9s 70.9k 80%]          │   │  · Bash python3 -m unittest …  │
│ │ [建测试 TESTS 33s]  [验证 ✖ FAIL 15s]  │   ├────────────────────────────────┤
│ └────────────────────────────────────────┘   │ 实时 · 验证者 (codex)    空闲   │
│ ┌ 第 2 轮 ───────────────────────────────┐   │  · $ python3 -m unittest …     │
│ │ [实施汇报 运行中…]                     │   │                                │
│ └────────────────────────────────────────┘   │                                │
├──────────────────────────────────────────────┴────────────────────────────────┤
│ [ 输入框：附加到下一条消息… ]                                        [发送]   │
└───────────────────────────────────────────────────────────────────────────────┘
点击卡片 → 右侧抽屉：标签页「回复 | 发送」，显示 markdown 渲染后的全文
```

### 4.2 固定元素 id（接口约定，供测试使用）

| id | 元素 |
|---|---|
| `status` | 状态药丸（`data-status` 属性等于 state.status） |
| `round` | 轮次显示 |
| `stages` | 阶段进度条：每个阶段一个子元素，带 `data-stage`（从 1 开始）和 `data-state`（`passed` / `current` / `todo`）；单阶段方案时隐藏 |
| `btn-start` / `btn-continue` / `btn-pause` / `btn-stop` / `btn-reset` / `btn-takeover` | 按钮 |
| `timeline` | 时间线容器；每张卡片带 `data-label`，以及 `data-verdict` 或 `data-status` |
| `live-implementer` / `live-verifier` | 两个角色的实时工具调用流 |
| `composer` / `composer-send` | 输入框与发送按钮（`composer` 带 `data-mode` 属性） |
| `drawer` | 报告抽屉 |
| `start-dialog` | 开始对话框：方案选择、两个角色的 CLI 和模型、轮次上限、"每次转交前暂停"、重新开始 |

### 4.3 状态与按钮可用矩阵

| status | 开始 | 继续 | 本轮后暂停 | 立即停止 | 重置 | 输入框模式 |
|---|---|---|---|---|---|---|
| idle | ✅（打开对话框） | — | — | — | ✅ | 禁用 |
| running | — | — | ✅ | ✅ | — | `note`：附加到下一条消息 |
| waiting | — | ✅（附带输入框内容） | — | ✅ | — | `gate`：附加说明并继续 |
| blocked | — | — | — | ✅ | — | `reply`：回复〈角色〉 |
| stopped / error | ✅（对话框，可选重新开始） | ✅ | — | — | ✅ | `say`：直接问某个角色（带角色下拉框） |
| max_rounds | ✅ | ✅（弹出"再给几轮"，默认 +2） | — | — | ✅ | `say` |
| done | ✅（对话框，默认勾选重新开始） | — | — | — | ✅ | `say` |

### 4.4 交互细节

- **页面加载**：先请求 `GET /api/state` 渲染全貌，再用 `EventSource('/api/events?token=..&since=0')` 回放并订阅。按 seq 去重。断线后 EventSource 会自动重连，并带上 `Last-Event-ID`。
- **实时流**：`activity` 事件按 role 追加到对应栏，每栏最多保留 300 条，自动滚到底部（用户向上滚动时暂停自动滚动）。运行中的栏显示计时器。
- **阶段**：多阶段方案时，时间线先按阶段分组，再按轮分组。已通过的阶段默认折叠，只显示"✔ 通过（N 轮）"和最终验证结论的入口。收到 `stage_passed` 时进度条前进一格；如果开启了"每次转交前暂停"，阶段切换处的 gate 描述写明下一阶段的标题。
- **时间线**：按轮分组。`turn_started` 时先插入一张"运行中"占位卡片，`turn_finished` 时替换为结果卡片：
  - 卡片内容：标题、耗时、输入 token、缓存命中率、结论徽章；
  - 徽章颜色：PASS 绿、FAIL 红、BLOCKED 琥珀、READY 灰。
- **抽屉**：通过 `GET /api/file` 读取 `<label>.md`（回复）和 `<label>.in.md`（发送）。
- **Markdown 渲染**：自己写一个极简渲染器（约 60 行），支持标题、列表、粗体、行内代码、代码块。**必须先对全文做 HTML 转义**——agent 输出的内容一律视为不可信。不渲染原始 HTML，链接只显示为文本。
- **提醒**：进入 `waiting`、`blocked`、`done`、`max_rounds`、`error` 时：
  - 页面标题前缀变为 ⏸ / ⛔ / ✅ / ⏹ / ✖；
  - 如果用户已经授权，发一条系统通知（Notification API，第一次点击"开始"时请求权限）。
- **接管会话**：弹出层列出两条 `resume_cmds`，每条带"复制"按钮。
- **视觉风格**：系统字体；跟随系统的浅色/深色模式；除状态色外只用一个强调色；不引入任何图标字体或图片资源。

---

## 5. 假 agent（tests/fakes）

目的：不调用真实模型，就能端到端测试引擎、API 和 UI。也可以用来演示。

- **入口**：`tests/fakes/fake_agent.py`，外加两个可执行入口 `tests/fakes/fake-claude` 和 `tests/fakes/fake-codex`（薄包装或软链接都行，按 `argv[0]` 的文件名判断要扮演哪个 CLI）。
- **接入方式**：在 `.duet/config.json` 里把角色的 `bin` 指向这两个入口，duet 引擎无需任何特殊分支。
- **剧本**：通过环境变量 `DUET_FAKE_SCRIPT` 指定一个 JSON 文件：

```json
{
  "claude": [ {"text": "### 实施汇报\n...\nSTATUS: READY", "sleep": 0.3, "tools": ["Write slug.py", "Bash pytest"]} ],
  "codex":  [ {"text": "### 测试计划\nTESTS: READY"},
              {"text": "### 验证结论\n...\nVERDICT: FAIL", "write": {"acceptance_tests/t.py": "x=1\n"}},
              {"text": "### 验证结论\nVERDICT: PASS"} ]
}
```

- **调用计数**：保存在 `DUET_FAKE_STATE` 目录（默认是当前目录下的 `.duet-fake/`）。第 k 次调用执行第 k 步；步骤用完后重复最后一步。
- **步骤字段**：
  - `text`：最终回复；
  - `sleep`：总耗时（秒），用于测试"立即停止"；
  - `tools`：按顺序输出的工具调用；
  - `write`：要写入的文件；
  - `exit`：退出码，默认 0；
  - `usage`：可选，`{in, cached, out}`。
- **输出协议**：必须忠实模拟真实 CLI——
  - claude：读 stdin；输出 stream-json 的 system / assistant(tool_use) / result 事件；`--session-id` 和 `--resume` 都能用；
  - codex：读 stdin（参数 `-`）；输出 `thread.started` / `item.*` / `turn.completed`；写 `-o` 指定的文件；`exec resume <id>` 也能用。
- **自带剧本**（放在 `tests/fakes/`）：
  - `scenario_pass.json`：一轮通过；
  - `scenario_fail_then_pass.json`：第 1 轮 FAIL、第 2 轮 PASS；
  - `scenario_blocked.json`：实施者 BLOCKED，收到回复后继续；
  - `scenario_slow.json`：每步 sleep 30 秒，用于测试停止；
  - `scenario_stages.json`：配合一个 3 阶段的示例方案：阶段 1 先 FAIL 后 PASS，阶段 2 一次 PASS，阶段 3 先 FAIL 后 PASS。

---

## 6. 验收标准

验证者应主要依据本节编写测试。标 **[手动]** 的项目没有浏览器自动化，做静态检查加人工清单即可。

**引擎**

- **AC-E1** CLI 回归：§2.7 列出的命令、退出码和主流程（并行建测试 → 验证 → 打回 → 通过；达到上限；受阻 + `--note`）使用假 agent 时与改造前行为一致。
- **AC-E2** `events.jsonl`：每次 agent 调用恰好产生一对 `turn_started` / `turn_finished`；seq 从 1 开始严格递增，跨两次进程运行后继续递增；`reset` 后归档，新文件从 1 开始。
- **AC-E3** 消息不变性：用同一个剧本分别通过 CLI 和 GUI 运行（都不插话），两边 `.duet/rounds/*.in.md` 的文件集合和内容逐字节一致；消息中不包含时间戳或任何 GUI 特有的文字。
- **AC-E4** 互斥：引擎运行时，第二个 `duet.py run` 以退出码 1 退出并提示已有实例；`POST /api/run` 返回 409。锁中 pid 已不存在时可以接管。
- **AC-E5** 每次调用都生成 `<label>.in.md`，内容等于实际发给 CLI 的标准输入或参数。
- **AC-E6** 多阶段（§2.8）：用假 agent 和一个 3 阶段方案通过 CLI 运行。
  - 门禁：某阶段验证者 PASS 之前，不会发出下一阶段的任何消息；阶段 1 FAIL 后会先打回修复。
  - 文件名带 `P1-` / `P2-` / `P3-` 前缀；`stage_log` 有 3 条记录；退出码为 0。
  - 阶段 2 的启动消息（`P2-R01-implementer.in.md`）包含阶段 2 的正文，不包含完整方案，并且沿用阶段 1 的会话 ID。
  - 所有 `.in.md` 中都没有残留的 `{{`。
  - `--rounds 1` 时阶段 1 FAIL → 退出码 2，且 `stage` 仍为 1；之后 `run --rounds 3` 从阶段 1 继续。
  - 没有阶段标题的方案仍产生不带前缀的文件名，消息内容与改造前一致。

**服务**

- **AC-S1** `serve --port 0 --no-open` 能启动并打印 URL；默认只监听 127.0.0.1。
- **AC-S2** `/api/state` 包含 §3.3 列出的全部字段，类型正确。
- **AC-S3** SSE 帧格式符合 §3.3；同一个剧本运行时，事件顺序与 `events.jsonl` 一致。
- **AC-S4** 断线续传：先用 `since=N` 连接，再用 `Last-Event-ID` 重连，收到的事件 seq 连续、不重复、不遗漏。
- **AC-S5** 安全：不带 token 或 token 错误返回 403；Host 错误返回 403；POST 不是 JSON 返回 415；`/api/file?name=../state.json` 等非法名字返回 400。

**控制**

- **AC-C1** 使用 `scenario_fail_then_pass`：`POST /api/run` 后最终状态为 `done`；SSE 中能观察到 running → done 的转换，以及 FAIL、PASS 两个结论。
- **AC-C2** 设置 `pause_each=true` 后状态进入 `waiting`；调用 `continue {note:"X"}` 之后，下一份 `.in.md` 以 `【人类补充】\nX` 结尾。
- **AC-C3** 使用 `scenario_slow`：运行中调用 `stop`，3 秒内状态变为 `stopped`，进程组内没有残留进程；之后调用 `continue`，重发的消息与停止前的待发消息相同，轮次号不变。
- **AC-C4** 使用 `scenario_blocked`：状态变为 `blocked`；调用 `reply {text}` 后，被发给受阻角色的消息以 `【人类回复】` 开头，流程继续。
- **AC-C5** 设置 `rounds=1` 时如果 FAIL，状态为 `max_rounds`；调用 `continue {rounds:3}` 后流程继续。
- **AC-C6** 运行中调用 `/api/say` 返回 409；空闲时可以使用，回复以事件形式推送，且不改变 `pending`。
- **AC-C7** 多阶段：使用 `scenario_stages`，最终状态为 `done`。
  - 事件顺序依次包含 `stage_started(1)` → … → `stage_passed(1)` → `stage_started(2)` → … → `stage_passed(3)` → `run_finished(done)`；
  - 任何阶段在其验证者 PASS 之前，都不会出现下一阶段的 `turn_started`；
  - 报告文件名带 `P1-` / `P2-` / `P3-` 前缀，`state.stage_log` 有 3 条记录；
  - 当 `rounds=1` 且阶段 1 第 1 轮 FAIL 时，状态为 `max_rounds` 且 `stage` 仍然是 1。

**界面**

- **AC-U1** HTML 中没有任何外部 URL（不出现 `http://` 或 `https://` 资源引用）。断网时页面功能完整。
- **AC-U2** §4.2 列出的 id 全部存在。
- **AC-U3** [手动] `activity` 事件出现在对应角色的栏里，延迟小于 1 秒；第 1 轮两栏同时滚动。
- **AC-U4** [手动] 时间线卡片和徽章正确；抽屉的「回复」「发送」两页内容与文件一致。
- **AC-U5** [手动] 按钮可用状态和输入框模式符合 §4.3 的矩阵。
- **AC-U6** [手动] 接管弹出层显示两条 resume 命令，复制按钮可用。
- **AC-U7** 不可信文本必须转义：报告里含有 `<img src=x onerror=alert(1)>` 时，页面原样显示文本、不执行。静态检查要求：渲染代码先转义再做格式化，并且只对转义后的结果使用 `innerHTML`。
- **AC-U8** [手动] 运行中刷新页面，时间线和状态完整恢复，实时流继续。
- **AC-U9** 多阶段方案时 `#stages` 可见，各段的 `data-state` 与 `state.stage` 一致。[手动] 时间线按阶段分组，已通过的阶段折叠。

**非功能**

- 只用 Python 3.9 标准库；`duet_server.py` 约 500 行以内，`ui/index.html` 约 900 行以内。
- 最新版 Chrome、Safari、Firefox 都能正常使用。
- 全部自动化测试用假 agent 完成，在 60 秒内跑完。

---

## 7. 里程碑

| 里程碑 | 范围 | 对应验收 | 估计规模 |
|---|---|---|---|
| M1 引擎改造 + 假 agent | §2（含 §2.8 多阶段）、§5 | AC-E1 ~ E6 | duet.py +300 行，fakes 约 200 行 |
| M2 服务与控制 | §3 | AC-S1 ~ S5、AC-C1 ~ C7 | duet_server.py 约 450 行 |
| M3 界面 | §4 | AC-U1 ~ U9 | index.html 约 800 行 |
| M4 收尾 | README 更新；用 [cron-next 课题](topics/cron-next/README.md) 走一遍检查清单 | 全部 | — |

每个里程碑结束时，`python3 -m unittest discover -s tests` 和 `-s acceptance_tests` 都要全部通过。

---

## 8. 用 duet 自举实现本方案（可选）

```bash
cd /Users/fay/workspaces/agent-team-project
git init -q && git add -A && git commit -qm "duet v1 + GUI plan"
git worktree add ../duet-gui-dev            # agent 在 worktree 里改代码；运行用的 duet 保持稳定
cd ../duet-gui-dev
cat > PLAN-GUI.md <<'EOF'
# 落地 duet GUI。完整规格见仓库中的 GUI_PLAN.md，各阶段只做对应范围。
## 阶段 1：引擎改造与假 agent
范围 GUI_PLAN.md §2（含 §2.8）、§5；验收 AC-E1~E6。
## 阶段 2：服务与控制
范围 §3；验收 AC-S1~S5、AC-C1~C7。
## 阶段 3：界面
范围 §4；验收 AC-U1~U9。
EOF
python3 /Users/fay/workspaces/agent-team-project/duet.py run PLAN-GUI.md --rounds 5   # 每阶段最多 5 轮
```

- 这份方案本身就是 3 阶段的，需要支持 §2.8 的 duet 版本才能逐阶段跑。如果用的是尚未支持多阶段的版本，就把三个阶段拆成三份单阶段方案，依次运行。
- 运行 duet 用的是主目录里的稳定版本，agent 修改的是 worktree 里的副本，两者互不干扰。

---

## 9. 风险与对策

| 风险 | 对策 |
|---|---|
| 中途停止时，agent 会话里会留下半轮内容 | 重发同一条待发消息，并在文档中说明。必要时可以在"立即停止"按钮旁提示"建议优先用「本轮后暂停」" |
| agent 启动的子进程变成孤儿进程 | 用独立进程组启动，取消时 `killpg`；AC-C3 检查没有残留 |
| 第 1 轮两个线程并发写 state | 沿用现有的 `_lock` + 原子替换写文件；Controller 不直接写 state |
| 浏览器关闭 | 引擎在 serve 进程里继续跑，重新打开页面即可恢复（AC-U8） |
| serve 进程崩溃 | 状态全部在磁盘上；重新 serve 后点「继续」即可 |
| 误把服务暴露到网络 | 默认只监听 127.0.0.1，加 token、Host 和 Origin 校验；非本机地址需要显式参数并打印警告 |
