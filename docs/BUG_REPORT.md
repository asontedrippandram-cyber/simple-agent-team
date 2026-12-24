# 双轨同行（Tandem）代码审计缺陷报告

- **审计日期**：2026-12-23
- **审计范围**：核心编排引擎（`duet_core/`）、项目与规划层（`duet_core/projects/`）、本地 Web 服务（`duet_server.py`）、提示词（`prompts/`）、前端工作台（`ui/`）、启动器（`start.command` / `stop.command` / `install-launcher`）及测试套件（`tests/`、`acceptance_tests/`）
- **缺陷统计**：共 **25 项**（**P0 严重 4 项**、**P1 高危 10 项**、**P2 中危 8 项**、**P3 低危 3 项**）

---

## 缺陷总览

| 编号 | 级别 | 模块 | 核心问题摘要 | 代码位置 |
| :--- | :--- | :--- | :--- | :--- |
| B01 | **P0** | Git / 安全 | `git_init_repo` 先 `git add -A && commit` 后写 `exclude`，将含明文密钥的 `.duet/config.json` 直接提交进 Git 历史 | `duet_core/projects/store.py:335-350` |
| B02 | **P0** | 引擎 / Claude | Claude 首轮调用失败时仍把预生成的空会话 UUID 写入 `state.json`，导致后续「重试 / 继续」永久报错无法恢复 | `duet_core/adapters.py:274`、`duet_core/engine.py:265-282` |
| B03 | **P0** | Git / Diff | `git diff-tree` 未加 `core.quotepath=false`，所有中文/非 ASCII 文件名显示为八进制乱码且点击文件 Diff 恒为空 | `duet_core/gitops.py:79-143` |
| B04 | **P0** | 协议解析 / 前端 | 代码围栏剥离漏掉 `~~~`、4 反引号与带注释围栏：代码块内 `VERDICT: PASS` 可劫持真实 `FAIL`，前端预览吞掉后续正文 | `duet_core/state.py:64-74`、`ui/index.html:1252` |
| B05 | **P1** | Git / Monorepo | 子目录作为项目时 `diff-tree` 返回仓库根相对路径，导致单文件 Diff 全空、并行首轮角色改动归属全部失效 | `duet_core/gitops.py:79-143`、`duet_core/engine.py:257-262` |
| B06 | **P1** | 环境探测 / PATH | `detect_planners` 使用扩展 `search_path()`，而 `detect_env` / `Agent` 只查裸 `PATH`，Finder 启动时同一 CLI 前后状态分裂 | `duet_core/projects/planner_tools.py:68-77`、`duet_core/projects/envdetect.py:265,375` |
| B07 | **P1** | 环境探测 / 权限 | `/Applications/*.app` 或 `~/.nvm` 受 macOS TCC/权限限制时 `is_dir()` / `is_file()` 抛出未捕获 `PermissionError` 致接口 500 | `duet_core/projects/envdetect.py:354`、`duet_core/projects/planner_tools.py:76,90` |
| B08 | **P1** | 项目管理 | `POST /api/projects` 与前端入口无条件强校验 AI 分析模型，未配置分析器时内置模板项目与已有文档目录均无法创建或打开 | `duet_server.py:1165-1178`、`ui/views.js:378,461` |
| B09 | **P1** | 状态机 / 续跑 | 在 `blocked` 状态下点击「停止」后，通过 `tandem.py run --note` 或 `/continue` 提交的补充回复被静默丢弃并死循环重入 `blocked` | `duet_core/cli.py:86-97`、`duet_server.py:124-131,519` |
| B10 | **P1** | 状态机 / 队列 | 运行中排队的 `queued_notes` 与首轮门禁 `note` 仅存于内存，遇报错、超时、停止或单边首轮重试即永久丢失或双角色指令不对称 | `duet_core/engine.py:48,298,487-498` |
| B11 | **P1** | 文档匹配与锁定 | `list_plans` 不校验文件哈希，只要文件名曾由 AI 生成即永久锁死 `role="generated"`，手写覆盖后仍无法关联验证文档或取消置顶 | `duet_core/projects/plans.py:92-99`、`ui/views.js:489` |
| B12 | **P1** | AI 项目分析 | `.git` 为软链或 `git ls-files` 失败/超时时 `visible={""}` 过滤掉 100% 项目文件；含 `"PRIVATE KEY-----"` 字面量的源码整篇被清空 | `duet_core/projects/planner.py:48-50,102-103` |
| B13 | **P1** | 适配器协议 | `OpenCode` 多步工具调用覆盖而非累加 token 用量且无换行粘连正文；`Agy` 首 `{` 解析脆弱且非 JSON 零退出码静默当作成功 | `duet_core/adapters.py:360-375,392-411` |
| B14 | **P1** | 预检 / 并发 | `run_preflight(ping=True)` 不加 `RunLock` 且复用 `.duet/raw/{role}.last.txt`，并发点击连通性测试会覆盖正在运行的 Codex 输出为 `"OK"` | `duet_core/projects/envdetect.py:463-480`、`duet_core/adapters.py:303-305` |
| B15 | **P2** | Web 服务 / Host | `--host 0.0.0.0` 未放行局域网 `Host`/`Origin`，外部访问全部 `403 非法 Host 请求头`；`--port 80` 因浏览器省略 `:80` 同样 403 | `duet_server.py:910-918` |
| B16 | **P2** | Web 服务 / 容错 | 单个项目 `.duet/state.json` 或 `config.json` 损坏会导致 `GET /api/projects` 全局 500 崩溃；Git 子进程异常未捕获直接断连 | `duet_server.py:867,1219`、`duet_core/state.py:124,216` |
| B17 | **P2** | 配置管理 | `tests_dir="."` 绕过校验导致每轮全盘扫描 `.git`/`.duet` 且并行过滤失效；切换 `cli` 残留旧 `bin`/`args`；代理 URL 泄露密码 | `duet_core/projects/project_config.py:41-51,113-119,149-152` |
| B18 | **P2** | 追问 (`say`) / 抽屉 | `say` 失败会污染 `state.json["last_error"]`；若 `say` 报错或被停止，已打开的会话抽屉不刷新，永久卡在「思考并回复中…」 | `duet_core/engine.py:280-282`、`ui/run.js:733-746,906,912` |
| B19 | **P2** | 进度追踪组件 | 多轮返工时 `VERDICT: FAIL` 清空已提交项，且实施者重报已通过项会被从 `done` 降级并在下次 `FAIL` 时清零；前置 `stage: 0` 项卡死分母 | `ui/plan-progress.js:42-50,235-261` |
| B20 | **P2** | 进程管理 / 管道 | `Agent.run` 主线程关闭 `stdin` 与守护线程 `feed()` 竞态抛 `ValueError`；孙进程脱离进程组继承 `stdout` 会令单轮超时失效永久挂死 | `duet_core/adapters.py:201-251` |
| B21 | **P2** | 日志与轮次读取 | `read_raw_log` 按 `"\n### "` 切分，Agent 输出含 Markdown 三级标题时截断真实命令头与错误日志；`ROUND_FILE_RE` 仅支持两位数轮次 | `duet_core/projects/readers.py:42-43`、`duet_core/projects/store.py:22` |
| B22 | **P2** | 检查命令并发 | `start_run` 与 `reset` 归档重置 `events.jsonl` 时未检查/终止正在运行的 `_check_thread`，旧检查输出会串入新任务事件流 | `duet_server.py:486-489,613-616,640` |
| B23 | **P3** | 历史与设置前端 | 历史详情「以此为模板新建任务」用 `.split("/").pop()` 丢掉子目录前缀致匹配错文件；自定义 `args` 按空白切分打碎带空格参数 | `ui/views.js:972,1124,1277,1299` |
| B24 | **P3** | 运行横幅焦点 | `renderNextBanner()` 仅在 `running` 态恢复输入框焦点，`waiting` 与 `blocked` 态后台定时刷新会在用户打字中途抢走光标焦点 | `ui/run.js:158-160,232-311` |
| B25 | **P3** | 启动器与文件发现 | `install-launcher` 仅探测 TCP 端口、未转义 `$PORT` 与空格路径；`launcher.py` 超时泄漏孤儿进程；`discovery.py` 漏识别 `QAPlan.md` | `duet_core/cli.py:184-226`、`duet_core/launcher.py:53-65`、`duet_core/projects/discovery.py:92` |

---

## P0 · 严重级缺陷

### B01 · `git_init_repo` 先提交后写 `exclude`，将 `.duet/config.json` 中的明文 API 密钥提交进 Git 仓库
- **代码位置**：`duet_core/projects/store.py:335-350`（关联 `duet_core/projects/store.py:368-395` `git_quick_commit`）
- **触发与复现**：
  1. 打开一个尚未初始化 Git 的本地目录；
  2. 在「设置 → 项目设置」中为角色配置 `env` 密钥（如 `ANTHROPIC_AUTH_TOKEN=sk-ant-...`，明文保存在 `.duet/config.json`），或先运行一次任务产生 `.duet/`；
  3. 在顶部项目菜单或启动向导预检中点击「初始化 Git」（调用 `POST /api/p/<pid>/git-init` → `git_init_repo`）。
- **根因分析**：
  `git_init_repo` 在第 337 行执行 `git init -q`，第 340 行执行 `git add -A`，第 341 行直接 `git commit -qm "init"`，直到**第 348 行**才调用 `exclude_from_git(workdir)` 把 `/.duet/` 写入 `.git/info/exclude`。此时 `.duet/config.json` 已被提交进 `HEAD`。更严重的是，一旦 `.duet/config.json` 进入 Git index（tracked 状态），Git 规则会永久忽略 `.git/info/exclude` 对已追踪文件的排除，后续每次 `git_quick_commit`（`git add -A`）都会持续把更新后的密钥与会话日志提交进仓库历史。
- **修复建议**：
  在 `git init -q` 之后、`git add -A` **之前**立即调用 `exclude_from_git(workdir)`；并在 `git_init_repo` 与 `git_quick_commit` 的 `git add -A` 之后执行 `git rm -rf --cached --ignore-unmatch .duet` 确保 `.duet/` 绝不被暂存。

### B02 · Claude 首轮调用失败会永久污染 `state["sessions"]`，导致「重试 / 继续」彻底锁死
- **代码位置**：`duet_core/adapters.py:270-278`、`duet_core/adapters.py:149`、`duet_core/engine.py:264-284`
- **触发与复现**：
  1. 实施者或验证者选用 `claude`，启动新任务进入第 1 轮；
  2. 首轮因未登录（`401`）、网络断开、模型 ID 拼写错误或参数错误导致 `claude` 退出码非 0（尚未在本地创建 Claude 会话文件）；
  3. 完成 `claude login` 或修正角色配置后，点击横幅上的「重试」（`POST /continue`）或运行 `tandem.py run`。
- **根因分析**：
  不同于 `Codex` / `Gemini` / `OpenCode`（仅在收到服务端 `thread.started` / `init` 事件后才给 `res["session"]` 赋值），`Claude.command()` 在 `session` 为空时预先生成 `session = str(uuid.uuid4())` 传给 `--session-id`（`adapters.py:274-275`），`Agent.run()` 随即初始化 `res = {"session": session, ...}`（`adapters.py:149`）。而在 `Team.turn()` 中，第 265-266 行在检查 `if res["error"]:`（第 279 行）**之前**就无条件执行了 `if a["session"]: self.st["sessions"][role] = a["session"]` 并落盘。下次重试时 `Claude.command()` 看到 `session` 非空，改为执行 `claude --resume <uuid>`，每次必然报错 `Error: No conversation found with session ID`（与 `ui/help.js:158` 文档指引直接冲突）。
- **修复建议**：
  `Claude` 初始 `res["session"]` 应设为 `None`（仅保留内部待传 `--session-id`），只在 `Claude.on_event` 收到有效会话事件（如 `ev.get("session_id")` 或首轮无错完成）时才写回 `res["session"]`；同时 `Team.turn()` 避免在首轮零事件报错时持久化未建成的会话 ID。

### B03 · 中文及非 ASCII 文件名在改动列表与 Diff 视图中乱码且 Diff 恒为空
- **代码位置**：`duet_core/gitops.py:79-143`（`git_diff_trees`、`git_file_diff`）
- **触发与复现**：
  任务中新建或修改任意含中文或非 ASCII 字符的文件（如 `架构设计.md`、`docs/验收说明.md`），打开抽屉「改动」标签页。
- **根因分析**：
  `git_diff_trees` 调用 `git diff-tree` 时未传 `-c core.quotepath=false`（或 `-z`）。Git 默认对字节 `> 0x7f` 的路径加双引号并转为八进制转义（例如返回 `path = '"\\346\\236\\266\\346\\236\\204\\346\\226\\271\\346\\241\\210.md"'`）。前端列表直接渲染该乱码字符串；点击文件时又把带双引号和反斜杠的字符串传给 `git diff --no-renames before after -- <rel_path>`（`gitops.py:130`），Git 按字面文件名匹配不到任何路径，返回空字符串 `""`。
- **修复建议**：
  在 `git_diff_trees` 和 `git_file_diff` 的所有 `git` 调用中统一加上 `"-c", "core.quotepath=false"`（或改用 `-z` 以 `\0` 分隔解析路径）。

### B04 · Markdown 代码围栏解析缺陷：代码块内示例 `VERDICT: PASS` 可劫持真实 `VERDICT: FAIL`，且前端带注释围栏会吞掉后续正文
- **代码位置**：`duet_core/state.py:64-97, 161-183`、`duet_core/plan_progress.py:30, 88`、`duet_core/projects/plans.py:35`、`ui/index.html:1252`
- **触发与复现**：
  - **后端协议劫持**：验证者输出真实 `VERDICT: FAIL`，并在报告中用 `~~~` 围栏或 4 反引号 ```` ````markdown ```` 引用包含 `VERDICT: PASS` 的日志/提示词示例；`final_marker(VERDICT_RE, text)` 会直接误判为 **`PASS`** 并放行通过。
  - **单行反引号翻转**：文本中某行以三个反引号开头的行内代码（如 `` ```foo``` 是示例 ``）会让 `in_fence` 永久翻转为 `True`，后续所有结论行或阶段标题全部失效。
  - **前端渲染反相吞文**：Markdown 文档中若存在带空格注释或属性的代码块开头（如 `` ```bash # 运行测试 `` 或 `` ```ts title="app.ts" ``），工作台预览从代码块结尾的 `` ``` `` 开始把后续所有章节全部吞进 `<pre><code>`。
- **根因分析**：
  1. `state.py:_strip_fenced_code`（第 69 行）、`parse_stages`（第 166 行）和 `plan_index`（`plan_progress.py:30`）仅判断 `ln.lstrip().startswith("```")`，既不支持 CommonMark 的波浪线围栏 `~~~`，也不记录起始围栏长度（4 反引号遇到内部 3 反引号即提前闭合），且未排除同行闭合的行内反引号。
  2. 前端 `ui/index.html:1252` 使用 `/^\s*```([A-Za-z0-9_+#.-]*)\s*$/`，开围栏含空格时正则不匹配（`inCode` 仍为 `false`），闭围栏 `` ``` `` 却匹配成功，把 `inCode` 反相置为 **`true`**，导致后续所有 DOM 失去 `[data-line]` 属性，`plan-progress.js` 进度高亮一并失效。
- **修复建议**：
  前后端统一遵循 CommonMark 围栏规则：匹配 `^\s*(`{3,}|~{3,})(.*)$`（反引号围栏的 info string 中不得再出现反引号），记录围栏字符类型与起始长度 `N`，仅在遇到同字符、长度 `>= N` 且仅含空白尾随的行时闭合。

---

## P1 · 高危级缺陷

### B05 · Monorepo 子目录作为项目时，改动追踪、单文件 Diff 与并行首轮职责过滤全部失效
- **代码位置**：`duet_core/gitops.py:47-143`、`duet_core/engine.py:257-262`
- **触发与复现**：将 Git 仓库下的子目录（如 `repo/packages/subproj`）添加到 Tandem 并运行任务。
- **根因分析**：
  `git write-tree` 与底层命令 `git diff-tree` 无论 `cwd` 在何处，输出的路径永远相对于 **Git 仓库根目录**（如 `packages/subproj/src/a.py`、`packages/subproj/acceptance_tests/test_a.py`），引发三处连锁故障：
  1. `git_file_diff` 在 `cwd=workdir`（`packages/subproj`）下执行高层命令 `git diff ... -- packages/subproj/src/a.py`，Git 实际去查找 `packages/subproj/packages/subproj/src/a.py`，导致 **100% 文件的 Diff 为空**；
  2. `engine.py:258` 按 `c["path"].startswith("acceptance_tests/")` 拆分并行首轮改动，永远匹配不到 `packages/subproj/acceptance_tests/...`，导致验证者改动数为 0，测试文件全部混入实施者改动；
  3. `gitops.py:111` 的 `p.startswith(".duet/")` 前缀过滤同样假设仓库根等于 `workdir`。
- **修复建议**：
  在 `git_diff_trees` 中传入 `--relative`（或通过 `git rev-parse --show-prefix` 获取子目录前缀并裁剪），确保所有返回的 `path` 严格相对于 `workdir`。

### B06 · macOS Finder 启动时 PATH 探测不一致：AI 分析能用的 CLI 在任务启动向导中显示「未安装」
- **代码位置**：`duet_core/projects/planner_tools.py:68-77` 对比 `duet_core/projects/envdetect.py:265-272, 360-398`、`duet_core/adapters.py:92, 162`、`duet_server.py:345, 470`、`duet_core/cli.py:170-228`、`start.command:5`
- **触发与复现**：
  在 macOS 上通过 NVM（`~/.nvm/...`）、Bun（`~/.bun/bin`）、Volta（`~/.volta/bin`）、pnpm 或 `~/.opencode/bin` 安装 `codex` / `claude` / `opencode`，双击 `Tandem.command`（由 `install-launcher` 生成）或 `start.command` 启动控制台。
- **根因分析**：
  `planner_tools.py:search_path()` 专门补齐了 NVM、Bun、OpenCode、Volta、pnpm、`.npm-global/bin` 等路径并注入 `env={"PATH": search_path()}`；但 `envdetect.py:detect_env`（`_probe_binary`）、`Controller.start_run` 和 `Agent.__init__` / `Agent.run` 全部使用裸 `shutil.which()`（仅查当前进程 `os.environ["PATH"]`）。`install-launcher` 生成的脚本未扩展任何 `PATH`，`start.command` 也只加了 `.local/bin:/opt/homebrew/bin:/usr/local/bin`。结果用户在「配置项目分析模型」弹窗中能正常扫出并使用 `codex`，几秒后打开「启动新任务」向导时同一个 `codex` 却显示「未安装」且无法启动。
- **修复建议**：
  将 `search_path()` 下沉到 `duet_core/common.py`，在 `detect_env`、`Controller` 校验、`Agent.__init__`（`shutil.which(self.bin, path=search_path())`）及 `Agent.run` 子进程 `PATH` 中统一复用。

### B07 · 受限应用目录触发未捕获 `PermissionError`，导致 `/api/env?planner=1` 返回 HTTP 500
- **代码位置**：`duet_core/projects/envdetect.py:354`、`duet_core/projects/planner_tools.py:76, 90`（及 `tests/test_ai_planner.py:185`）
- **触发与复现**：当本机 `/Applications/Cursor.app`（或 `Gemini.app`、`Grok Bot.app`、`WorkBuddy.app`、`~/.nvm`）因 macOS TCC 沙盒/MDM 权限限制拒绝 `stat()` 时，调用 `GET /api/env?planner=1`。
- **根因分析**：
  Python `pathlib`（尤其 Python 3.13+）中 `Path.is_dir()` / `Path.is_file()` 仅忽略 `ENOENT`/`ENOTDIR`，**不会**抑制 `PermissionError`（`EPERM` / `EACCES`）。`detect_planners()` 第 354 行 `(root / (app + ".app")).is_dir()` 未捕获 `OSError`，而 `DuetHandler.do_GET` 只捕获 `(ApiError, dp.StoreError)`，导致整个扫描接口直接 500 崩溃。此外 `tests/test_ai_planner.py:185` 未 mock `app_dirs()`，将宿主机 `/Applications` 状态泄漏进了单元测试。
- **修复建议**：
  用捕获 `OSError` 的辅助函数替代裸 `.is_dir()` / `.is_file()` / `.glob()`，并在 `test_ai_planner.py` 中补齐对 `app_dirs` 的 patch。

### B08 · 未配置 AI 分析模型时，创建内置模板项目和打开已有文档目录被 100% 阻断
- **代码位置**：`duet_server.py:1165-1178`、`ui/views.js:263-271, 378, 461`
- **触发与复现**：首次使用或本机未配置 `settings["planner"]` 时，尝试使用内置模板（`cron-next`、`blank`、`multistage`）创建项目，或打开一个已经包含 `PLAN.md` 的现成项目目录。
- **根因分析**：
  `POST /api/projects` 在第 1165 行**无条件**先执行 `config = dp.validate_planner(dp.load_settings()["planner"])`，到第 1171 行才判断 `if body.get("path") or body.get("template") in (None, "", "auto"):` 是否需要运行 `planner.generate`。即使传入 `template="cron-next"`（根本不会调用 AI 分析），接口也直接抛 `400 请先在全局设置中配置项目分析模型`。前端 `views.js` 同样把 `#btn-new-project` 和 `#btn-open-dir` 全部锁在 `withPlanner(...)` 之后。
- **修复建议**：
  后端仅在需要执行 AI 分析且已配置 planner 时调用 `planner.generate`（创建固定模板时不校验 `validate_planner`；打开已有目录若未配置 planner，则正常注册目录并跳过自动分析）；前端解除新建项目和打开已有目录对 `withPlanner` 的强制前置拦截。

### B09 · `blocked` 状态下点击「停止」后，通过 `--note` 或 `/continue` 提交的人类回复被静默丢弃并死循环重入 `blocked`
- **代码位置**：`duet_core/cli.py:86-98`、`duet_server.py:124-131, 419-424, 495-524`、`ui/run.js:304, 312-322`
- **触发与复现**：
  1. 角色汇报 `STATUS: BLOCKED`（此时 `status="blocked", phase="loop", pending=None, blocked_role="implementer"`）；
  2. 点击 Web 横幅上的「停止」按钮（`ui/run.js:304`），状态变为 `status="stopped", phase="loop", pending=None, blocked_role="implementer"`；
  3. 在终端执行 `python3 tandem.py run --note "补充说明"`，或在 Web 端调用 `POST /continue {"note": "..."}` / 点击「继续任务」。
- **根因分析**：
  `cli.py:87-92` 处理 `note` 的三个分支依次检查 `st["status"] == "blocked"`、`st["phase"] == "bootstrap"`、`st.get("pending")`——此时 `status` 是 `"stopped"`、`phase` 是 `"loop"`、`pending` 是 `None`，**三个分支全部落空**，`note` 被静默丢弃。紧接着第 94-95 行检测到 `pending is None and blocked_role`，把 `status` 改回 `"blocked"` 进入 `team.loop`，在非交互环境下立即以退出码 3 退出。Web 端 `_append_note`（`duet_server.py:124-131`）同样返回 `False` 丢弃 `note`。
- **修复建议**：
  当 `st.get("pending") is None and st.get("blocked_role") and st["phase"] != "bootstrap"` 且传入了 `note` 时，直接调用 `team.set_pending(st["blocked_role"], f"【人类回复】\n{note}\n", st["round"], kind="human")` 将该 `note` 作为受阻回复立即可继续执行。

### B10 · 运行中排队的 `queued_notes` 与首轮门禁 `note` 仅存于内存，遇错/停止/半边重试即丢失
- **代码位置**：`duet_core/engine.py:48, 134-152, 298, 487-498`、`duet_server.py:539-558`
- **触发与复现**：
  - **场景 A**：任务运行中在横幅输入补充说明（界面提示「已附加到下一条待发消息」），随后当前轮次 CLI 报错、超时或用户点「停止」；再点「重试 / 继续」时，已排队的说明全部消失。
  - **场景 B**：首轮 `bootstrap` 门禁输入补充说明 `note`（或排队了 `queued_notes`）；首轮并行中 `implementer` 成功写入 `st["boot"]["implementer"]`，而 `verifier` 超时报错。点击「重试」续跑 `bootstrap` 时，`verifier` 收不到之前的 `note` 与 `extra`，导致实施者与验证者指令不对称。
- **根因分析**：
  `Team._queued_notes` 仅存于内存列表，从未写入 `state.json`；线程结束销毁 `self._team` 时直接丢失。`bootstrap()` 中 `extra = self._drain_notes()` 与 `gate()` 返回的 `note` 也只保存在局部变量中，未持久化进 `st["boot_note"]`。
- **修复建议**：
  将 `queued_notes` 持久化到 `state.json`（仅在转入 `pending` 或 `boot_note` 并落盘后清空）；`bootstrap()` 中把门禁 `note` 与排队的 `extra` 先合并写入 `st["boot_note"]` 并 `save()`，待 `implementer` 与 `verifier` 双边首轮全部完成后再移除 `boot_note`。

### B11 · AI 生成过的文件名即使被用户完全手写重写，仍永久锁死 `role="generated"`，无法关联验证文件或取消置顶
- **代码位置**：`duet_core/projects/plans.py:92-99`、`ui/views.js:488-490, 533-539`
- **触发与复现**：
  1. 项目曾用 AI 分析生成了 `PLAN.md`（写入 `~/.duet/projects.json` 的 `ai_plan.name = "PLAN.md"`）；
  2. 用户随后完全手写改写了 `PLAN.md`，并在目录中新增了 `VERIFICATION_PLAN.md`；
  3. 点击「重新匹配项目方案」或查看左侧面板的验证关联下拉框。
- **根因分析**：
  `planner.py:293` 判断旧 AI 文件是否未改动时校验了 SHA-256 哈希 `_unchanged(wd / name, previous.get("hash", ""))`；但 `plans.py:92-99` 的 `list_plans` 只检查了文件名 `if generated in names:`。结果：(1) `PLAN.md` 永远被强行覆写为 `role="generated", verification=None`；(2) 前端 `fillVerification`（`ui/views.js:489`）在 `primary.role === "generated"` 时将 `choices` 置空并隐藏 `#verification-row`，彻底无法关联 `VERIFICATION_PLAN.md`；(3) 点击「重新匹配」清除 `localStorage` 后，后端仍强制返回 `default_plan = generated`。
- **修复建议**：
  在 `list_plans` 中核对 `planning_record(wd).get("hash")` 与磁盘文件当前 SHA-256 是否一致；一旦内容已被用户手工改写，恢复其真实发现的 `role`、`verification` 配对与默认优先级。

### B12 · AI 项目分析快照在 `.git` 异常/超时时误判为空项目，且源码含 `"PRIVATE KEY-----"` 字面量时整文件被抹除
- **代码位置**：`duet_core/projects/planner.py:48-61, 66-76, 102-103, 192-214, 295`
- **根因分析**：
  1. **`visible` 空集误杀全部文件（`planner.py:102-103`）**：`_git(wd, "ls-files", ...)` 在 `.git` 为符号链接（第 67 行返回 `""`）、大仓库 `>4s` 超时、Git `safe.directory` 报错或异常时均返回 `""`。但第 103 行写的是 `visible = set(listed.split("\0")) if (wd / ".git").exists() else None`，此时 `visible` 变为 `{""}`，循环中 `rel not in visible` 会跳过 **100% 的项目文件**，直接误判为 `{"status": "empty"}`。
  2. **整文件过度脱敏与截断边界漏脱敏（`planner.py:48-61`）**：`_clean()` 第 48 行 `if "PRIVATE KEY-----" in text: return "[已省略密钥内容]"` 会把任何包含该字符串常量的源码文件（如 `planner.py` 自身、TLS 工具或测试代码）整篇清空；而 `_excerpt()` 按字节硬截断 `f.read(limit * 4)`，若末尾恰好把 `sk-xxxxxxxxxxxx` 截断在不足 12 字符处，又会漏过 `_SENSITIVE` 正则。
  3. **JSON 提取与标题重复（`planner.py:196, 209, 295`）**：`render_plan` 仅剥离首尾代码围栏，模型多输出一句引导语即 `502`；若模型返回的 `stage["title"]` 已带 `"阶段 1：..."`，第 209 行会拼出 `"## 阶段 1 · 阶段 1：..."`；第 295 行判空条件带了 `and not previous`，清空曾生成过 AI 文件的目录后重开仍会对空快照调用大模型。
- **修复建议**：
  `_git` 返回 `(ok, stdout)` 元组，仅在 `ls-files` 成功时启用 `visible`；将 PEM 私钥脱敏改为块级正则替换并在字节截断处丢弃末尾未换行的半截行；`render_plan` 清洗 `stage["title"]` 前缀并兼容提取首个完整 JSON 对象；空快照判据用 `not intact` 替代 `not previous`。

### B13 · `OpenCode`、`Agy`、`Gemini` 适配器协议解析与只读规划参数缺陷
- **代码位置**：`duet_core/adapters.py:360-375, 392-411, 445-462`、`duet_core/projects/planner_tools.py:43`
- **根因分析**：
  1. **`OpenCode` token 用量覆盖与无分隔拼接（`adapters.py:392-411`）**：多步工具调用会产生多个 `step_finish` 事件，第 411 行每次直接覆盖 `res["usage"] = ...` 而非累加，导致统计用量严重偏低；第 396 行 `"".join(chunks)` 跨步骤拼接 `text` 事件时无换行，易把前文句号与标题或 `PLAN_DONE:` 粘在同一行导致行首正则失效。
  2. **`Agy` JSON 定位脆弱且非 JSON 零退出码静默放行（`adapters.py:360-375`）**：`stdout_text.find("{")` 只要前置日志含 `{` 即解析报错；反之若 `agy` 退出码为 0 但输出无 `{` 的纯文本，`ev = {}` 令 `res["error"]` 保持 `None`，被静默当作成功回合写入 `"(空回复)"`。
  3. **`Gemini` 粘连、缓存命中率越界与规划器无只读限制（`adapters.py:449, 459`、`planner_tools.py:43`）**：`Gemini.on_event` 同样 `"".join(chunks)` 无换行粘连多轮消息；`inp` 未像 `Agy` 那样处理 `inp < cr` 口径差异，缓存命中率可超出 `100%`；且 `PLANNER_TOOLS["gemini"] = Tool("Gemini CLI", ())` 未传任何沙盒或禁工具参数。
- **修复建议**：
  `OpenCode` 对多个 `step_finish` 累加 `in`/`cached`/`out`，跨步骤文本块之间补换行；`Agy` 反向按行查找最后一个合法 JSON 对象并在无有效响应结构时报错；`Gemini` 补齐 `inp = max(inp, cr)` 并在规划模式下限制工具调用。

### B14 · 连通性预检 `run_preflight(ping=True)` 无锁共享 `.duet/raw/`，并发覆盖活跃 Codex 回合输出
- **代码位置**：`duet_core/projects/envdetect.py:463-480`、`duet_core/adapters.py:303-305`
- **触发与复现**：当项目后台正在运行 Codex 任务时，在任意标签页的启动向导第 3 步点击「连通性测试」（`POST /preflight {"ping": true}`）。
- **根因分析**：
  `run_preflight` 不检查 `RunLock`，直接在真实 `workdir / ".duet"` 上创建 `ADAPTERS[cli](role, ..., dd, 25)` 执行 `ag.run("请仅回复 OK", None)`。`Codex.command()` 第 303-305 行会先删掉 `.duet/raw/{role}.last.txt` 再写入 `"OK"`，导致正在运行的正式 Codex 回合在 `finish()`（第 343 行）读到被覆盖的 `"OK"`，同时污染 `{role}.jsonl`。
- **修复建议**：
  `run_preflight(ping=True)` 使用 `tempfile.TemporaryDirectory()` 作为临时 `duet_dir` 运行探测，不读写项目 `.duet/raw/`。

---

## P2 · 中危级缺陷

### B15 · `--host 0.0.0.0` 与 `--port 80` 被 `Host` / `Origin` 白名单全部拦截返回 403
- **代码位置**：`duet_server.py:910-918, 950-967`
- **根因分析**：
  `DuetHTTPServer.__init__` 仅放行 `127.0.0.1:{p}` 和 `localhost:{p}`，第 916 行 `if bind_host not in ("127.0.0.1", "localhost", "0.0.0.0", ""):` 明确排除了 `0.0.0.0`。用户指定 `tandem.py serve --host 0.0.0.0` 从局域网 IP 访问时，所有请求均被 `_check_host()` 以 `403 非法 Host 请求头` 拒绝；使用 `--port 80` 时浏览器默认省略 `:80`，本地访问同样 403。
- **修复建议**：
  当用户显式绑定 `0.0.0.0` / `::` 时放宽 `Host`/`Origin` 校验（校验端口与合法主机格式并依赖随机 Token 鉴权），并在端口为 80 时兼容无 `:80` 后缀的 `Host` 与 `Origin`。

### B16 · 单个项目 JSON 状态文件损坏导致整个控制台 500 崩溃，且 Git 异常未转为 API 错误
- **代码位置**：`duet_core/state.py:124, 216`、`duet_server.py:867, 1106, 1219-1223`、`duet_core/projects/store.py:337-340, 389`
- **根因分析**：
  1. `load_state` 与 `load_config` 直接 `json.loads(...)` 未捕获 `(OSError, ValueError)`。项目注册表中只要有**任意一个**项目的 `.duet/state.json` 损坏，`ProjectManager.list_projects()`（`duet_server.py:867`）即抛 `JSONDecodeError`，导致 `GET /api/projects` 全局 500，所有项目均无法加载。
  2. `git_init_repo` 与 `git_quick_commit` 中的 `subprocess.run(..., check=True, timeout=10)` 在遇到 `.git/index.lock`、hook 报错或超时时抛 `CalledProcessError` / `TimeoutExpired`，`DuetHandler.do_POST` 未捕获，直接断开 HTTP 连接而非返回 JSON 错误。
- **修复建议**：
  在 `list_projects` 与 `get_state` 中对单个项目的 JSON 损坏做降级容错（标为 `error` 而不影响其他项目）；将 `store.py` 中的 `SubprocessError` 统一包装为 `StoreError`。

### B17 · `project_config.py` 三处校验与脱敏漏洞（`tests_dir="."`、切换 CLI 串参、URL 凭据泄露）
- **代码位置**：`duet_core/projects/project_config.py:41-51, 107-120, 149-152`
- **根因分析**：
  1. **`tests_dir = "."` 绕过校验（第 149-152 行）**：`Path(".").parts` 为空元组，通过校验；随后 `engine.py:258` 算出 `tprefix = "./"` 使并行过滤失效，且 `snapshot(self.wd / ".")`（`engine.py:495, 597`）每轮全盘遍历 `.git/` 与 `.duet/`。
  2. **切换 `cli` 时残留旧 CLI 的 `bin` 与 `args`（第 107-120 行）**：API 更新角色 `cli` 但未同时传 `bin`/`args` 时，默认回退读取 `cur[r].get("bin")` 和 `cur[r].get("args")`，把上一个 CLI 的二进制和专属标志嫁接给新 CLI。
  3. **环境变量打码漏掉 URL 内嵌密码且误伤证书路径（第 41-51 行）**：`_PATH_LIKE_RE` 先豁免了 `https?://` 及含 2 个以上 `/` 的值，导致 `HTTPS_PROXY=http://user:pass@host:8080` 明文返回；而 `SECRET_KEY_RE` 匹配 `CERT`，将公开证书路径 `SSL_CERT_FILE=/etc/ssl/cert.pem` 误打码。
- **修复建议**：
  禁止 `tests_dir` 取 `.` 或以 `.` 开头的隐藏元数据目录；`cli != cur[r]["cli"]` 时默认重置 `bin` 和 `args`；在 `_PATH_LIKE_RE` 豁免前先检测 `://[^/\s:@]+:[^/\s@]+@` URL 凭据。

### B18 · 旁路追问（`say`）失败会篡改主流程 `last_error`，且报错/停止时会话抽屉永久卡死
- **代码位置**：`duet_core/engine.py:239-283`、`duet_server.py:434-436, 596-604`、`ui/run.js:733-746, 888-916`
- **根因分析**：
  1. 前端 `handleEvent` 在 `turn_finished`（`ui/run.js:887-892`）清空 `pendingSay = null` 后会调用 `loadDrawer()` 刷新抽屉；但在 `stopped`（第 906 行）和 `error`（第 912 行）分支只置了 `pendingSay = null`，漏调 `loadDrawer()`，导致已打开的会话抽屉一直停留在 `"● 思考并回复中…"` 且输入框保持禁用。
  2. 后端 `say` 调用 `team.turn(..., kind="say")`，一旦失败会在 `engine.py:281` 覆写 `state.json["last_error"]` 污染主流程，且在旁路提问时记录多余的 `turn_trees`；同时 `turn_finished` 早于 `_spawn` 释放锁与清零 `_thread`，与前端即时刷新存在竞态。
- **修复建议**：
  在 `stopped` / `error` 分支同步触发会话抽屉重绘；`kind == "say"` 时不覆写主任务 `last_error` 与 `turn_trees`。

### B19 · 进度追踪组件在多轮返工时丢失/降级已完成项，且前置任务项卡死百分比分母
- **代码位置**：`ui/plan-progress.js:40-52, 66-89, 230-265`、`duet_core/plan_progress.py:26, 61-81`
- **根因分析**：
  1. **多轮返工进度丢失与降级（`ui/plan-progress.js:42-50`）**：`VERDICT: FAIL` 时第 42-46 行会删除该阶段所有 `"submitted"` 条目，而提示词要求角色「只列你本轮确认的条目」，下一轮未重复汇报的条目便一直停在 `todo`；更严重的是，若实施者在下一轮重报了验证者已确认通过（`"done"`）的条目，第 48 行 `results.set(line, {stage, state: "submitted"})` 会把 `"done"` **降级回 `"submitted"`**，一旦再次 `FAIL` 就直接被删回 `todo`。
  2. **`stage: 0` 前置条目卡死分母（`plan_progress.py:26, 62`、`ui/plan-progress.js:255`）**：多阶段文档中位于第一个阶段标题之前的未勾选任务项（`- [ ] ...`）其 `stage` 为 `0`，永远不会出现在 `progress_prompt`（仅发 `stage >= 1`）或 `passed` 集合中，却被计入 `total = items.length`，导致全部阶段结束前完成率始终卡在 100% 以下。
- **修复建议**：
  禁止实施者的 `PLAN_DONE` 将已处于 `"done"` 状态的条目降级为 `"submitted"`（仅 `PLAN_REOPEN` 可重开）；多阶段计数时过滤掉未勾选的 `stage === 0` 条目或将其划归阶段 1。

### B20 · `Agent.run` 子进程 `stdin` 关闭竞态与脱离进程组孙进程导致超时挂死
- **代码位置**：`duet_core/adapters.py:201-251`
- **根因分析**：
  1. 子进程瞬时退出时，主线程清理代码（第 246-251 行）执行 `p.stdin.close()` 与守护线程 `feed()` 的 `p.stdin.write(prompt)` 并发冲突，`feed()` 抛出未捕获的 `ValueError: I/O operation on closed file`。
  2. 若 Agent 启动的任意后台孙进程调用了 `setsid` 脱离进程组并继承了 `stdout` 管道写端，超时触发 `_kill_proc_group` 杀掉主进程组后，`for line in p.stdout:`（第 215 行）仍因管道未达 EOF 而永久挂死。
- **修复建议**：
  `via_stdin=True` 时交由 `feed()` 独占关闭 `p.stdin` 并捕获 `ValueError`；超时杀死进程组且主进程已退出后主动关闭父进程侧 `p.stdout`/`p.stderr` 解除读阻塞。

### B21 · `read_raw_log` 被 Agent 输出中的 Markdown `### ` 标题截断，且第 100 轮起无法查看报告
- **代码位置**：`duet_core/projects/readers.py:42-43`、`duet_core/projects/store.py:22`、`duet_server.py:101-110`
- **根因分析**：
  1. `read_raw_log` 用 `content.split("\n### ")` 定位最后一次命令调用块，但 Agent 输出或错误日志中只要出现 Markdown 三级标题（如 `\n### 实施汇报`），就会在此处被错误切开，导致真实的命令行头与前半截报错被截断。
  2. `ROUND_FILE_RE`（`store.py:22`）写死 `R\d{2}-`，而 `--rounds` 与 `/continue` 均允许 `>= 100` 轮，第 100 轮起点击卡片会报 `400 非法文件名`。
- **修复建议**：
  日志分块改为匹配时间戳命令头正则 `\n(?=### \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \$ )`；`ROUND_FILE_RE` 放宽为 `R\d{2,}-`。

### B22 · `start_run` 与 `reset` 归档时未检查正在运行的「检查命令」，导致跨任务事件串流
- **代码位置**：`duet_server.py:486-489, 608-617, 631-720`
- **根因分析**：
  `removing()` 检查了 `_check_thread.is_alive()`，但 `start_run()` 和 `reset()` 均未检查或终止正在运行的 `_check_thread` / `_check_proc`。归档并重置 `EventBus` 后，仍在运行的旧检查命令会继续向新任务的 `events.jsonl` 写入 `check_output` 与 `check_finished` 事件。
- **修复建议**：
  在 `start_run` 与 `reset` 前拒绝操作或先终止并等待 `_check_proc` / `_check_thread` 退出。

---

## P3 · 低危与体验细节缺陷

### B23 · 历史页「以此为模板新建任务」丢失子目录前缀、自定义参数按空格切碎、超时秒数被四舍五入覆写
- **代码位置**：`ui/views.js:972-973, 1032, 1124, 1277, 1299, 1307`
- **根因分析**：
  1. `openHistoryDetail`（第 1124 行）调用 `D.openWizard(hst.plan ? hst.plan.split("/").pop() : "")`，把位于子目录下的文档（如 `/.../plans/AI-PLAN.md`）截成了 `"AI-PLAN.md"`，在向导下拉框（值为 `"plans/AI-PLAN.md"`）中匹配失败，静默跳回默认项。
  2. 自定义 CLI `args` 用 `.join(" ")` 与 `.split(/\s+/)` 往返，含空格或引号的参数（如 `-c 'key="a b"'`）保存即损坏。
  3. 设置页将 `turn_timeout_sec` 用 `Math.round(sec / 60)` 转为整数分钟，保存任何项目设置都会覆盖非整分钟的秒级超时配置。
- **修复建议**：
  用相对 `workdir` 路径提取历史任务的文档名；对自定义 `args` 支持 shell 引号分词（或每行一个参数）；超时输入框保留秒级或支持小数分钟。

### B24 · `waiting` 与 `blocked` 状态下后台刷新会打断用户输入并抢走光标焦点
- **代码位置**：`ui/run.js:158-160, 232-311`
- **根因分析**：
  `renderNextBanner()` 重建 DOM 后，仅在 `st === "running"` 分支（第 232-235 行）恢复了 `INPUT` 的焦点与光标位置，`st === "waiting"` 和 `st === "blocked"` 分支漏掉了焦点恢复逻辑，导致后台 `scheduleRefresh()` 触发时用户正在输入的文本框瞬间失焦。
- **修复建议**：
  在 `waiting` 的 `noteInput` 和 `blocked` 的 `replyInput` 创建后统一执行焦点与 `selectionStart`/`selectionEnd` 恢复。

### B25 · 桌面启动器端口误判与转义缺陷、`launcher.py` 孤儿进程泄漏、`discovery.py` 大写缩写词漏识别
- **代码位置**：`duet_core/cli.py:184-226`、`duet_core/launcher.py:53-65`、`duet_core/projects/discovery.py:92`
- **根因分析**：
  1. `cmd_install_launcher` 生成的 `is_up()` 仅测试 TCP 端口连通而不校验 `X-Tandem-Home` 头，端口被其他服务占用时会误打开非 Tandem 页面；`int('$PORT')` 将环境变量直接拼入 Python 代码串；Linux `.desktop` 的 `Exec={launcher}` 未处理含空格路径。
  2. `launcher.py:start()` 启动后台子进程 `proc` 后若等待就绪超时或端口校验失败抛 `SystemExit`，未终止已拉起的 `proc`。
  3. `discovery.py:92` 驼峰分词 `re.sub(r"([a-z])([A-Z])", r"\1-\2", path.stem)` 未拆分连续大写缩写与首字母大写词的边界（如 `QAPlan.md`、`APIPlan.md` → `qaplan`、`apiplan`），导致未命中 `_PLAN` 词边界匹配。
- **修复建议**：
  `install-launcher` 委托调用 `python3 -m duet_core.launcher start` 复用完整校验；`launcher.py:start()` 在异常退出前清理 `proc`；`discovery.py` 增加 `re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1-\2", ...)` 分词规则。
