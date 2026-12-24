# 双轨同行（Tandem）第二轮代码审计缺陷报告

- **审计日期**：2026-12-24
- **审计基线**：提交 `98127a6`（第一轮 B01–B25 修复后）及当前工作区全部未提交改动
- **审计范围**：核心编排引擎（`duet_core/`）、实时只读实况流（`duet_core/live_stream.py`、`ui/live-console.js`）、运行中角色热切换（`ui/role-editor.js`、`duet_core/engine.py`、`duet_server.py`）、项目与规划层（`duet_core/projects/`）、前端工作台（`ui/`）、启动器（`duet_core/launcher.py`、`start.command` / `restart.command` / `stop.command`）及测试套件（`tests/`、`acceptance_tests/`）
- **缺陷统计**：共 **18 项**（**P0 严重 3 项**、**P1 高危 6 项**、**P2 中危 6 项**、**P3 低危 3 项**）

---

## 缺陷总览

| 编号 | 级别 | 模块 | 核心问题摘要 | 代码位置 |
| :--- | :--- | :--- | :--- | :--- |
| R2-01 | **P0** | Git / 安全越界 | 父仓库或 Monorepo 子目录下，`git_init_repo` 与 `git_quick_commit` 越界提交整个父仓库及兄弟项目 `.duet/config.json` 明文密钥 | `duet_core/projects/store.py:362-386,398-436` |
| R2-02 | **P0** | 目录沙盒 / 越权 | `resolve_dir` 将 `$HOME` 与 `/` 推荐为允许根目录且 `save_settings` 未拦截，一键放开全盘浏览与主目录子文件夹废纸篓删除；裸 `exists()` 遇受限路径报 500 | `duet_core/projects/store.py:113-118,265-277,466-470` |
| R2-03 | **P0** | 角色热切换 / 权限 | `run_config` 与磁盘 `config.json` 割裂：热切换弹窗静默提权至 `full` 或跨 CLI 串入 `args`/`env`，保存超时设置回退运行中 Agent，且无视外部 CLI `RunLock` | `ui/views.js:678-686,814`、`duet_server.py:271-285,422-516` |
| R2-04 | **P1** | 实况流 / 受阻恢复 | `Controller.reply_blocked` 漏传 `live_broker=self.live_streams`，受阻任务离线恢复后整个后续周期「实况」窗口零回显 | `duet_server.py:397` |
| R2-05 | **P1** | 进程管控 / 超时 | `Agent.run` 被高频输出的 `setsid` 孙进程无限饿死使超时与停止彻底失效；第 276 行停止判断为恒假死代码，`stop_event` 无法终止子进程 | `duet_core/adapters.py:259-278` |
| R2-06 | **P1** | 实况窗口 / 前端 | 回放条目缺失 `seq`/`id` 触发同毫秒 `Date.now()` 碰撞，Claude 多段回复被后段覆写；Gemini 硬编码 `id="gm-msg"` 跨工具吞并或清空前文 | `ui/live-console.js:142,162-173`、`duet_core/live_stream.py:147-151,235` |
| R2-07 | **P1** | 实况流 / OpenCode | OpenCode 每步 `step_finish` 误刷「本轮已完成」并吞掉终态耗时与用量；日志头正则将 `--model anthropic/claude` 误判为 `claude` 致回放全空；长流式增量重复截断乱码 | `duet_core/live_stream.py:225,251-256,316,339` |
| R2-08 | **P1** | CLI 适配器 / 思考 | `OpenCode.command` 在默认模型或带 `#` 模型下静默丢弃 `effort`；`Codex.command` 硬传 `--effort` 在 `< 0.180.0` 版本上 100% 启动报错 | `duet_core/adapters.py:371-372,464-466` |
| R2-09 | **P1** | 服务重启 / 启动器 | `POST /api/restart` 丢失单项目绑定目录，前端 `1600ms` 盲刷新与后端 `3s+` 停机竞态致浏览器报连接拒绝；`restart.command` 漏检运行中的 AI 分析与检查命令 | `duet_server.py:591,678-698`、`ui/views.js:972`、`duet_core/launcher.py:32-47` |
| R2-10 | **P2** | 受阻决策提取 | `read_blocked_info` 剥离健康交接块的正则跨代码块吞掉整节 `### 需要人类决策`，且提取章节时未跟踪代码围栏，被 Shell `#` 注释提前截断 | `duet_core/projects/readers.py:151-152,193-201` |
| R2-11 | **P2** | 跨 CLI 交接上下文 | 同轮 `A→B→A` 往返切换误毁原会话并注入伪造交接；首轮失败后切换 CLI 重复拼接双份规则；阶段 2+ 切换验证者裁掉 `### 测试计划` 格式模板 | `duet_core/engine.py:194-259,345-350`、`duet_server.py:449-456` |
| R2-12 | **P2** | 启动确认与预检 | `#start-dialog` 打开即自动发起双角色真实 LLM 计费请求且关窗不取消；检出阻塞错误时未禁用「开始任务」主按钮；独立预检弹窗漏传 `effort`/`args` 与运行覆写 | `ui/views.js:474-539,615`、`ui/index.html:590-594` |
| R2-13 | **P2** | 添加项目弹窗 | `#np-path-input` 输入无效/受保护路径后直接改写文本，`input` 事件未清理旧 `resolvedDir`，导致提交按钮一直锁死在 `disabled` 状态 | `ui/views.js:217-237,304-310` |
| R2-14 | **P2** | 历史任务视图 | 异常退出遗留的未归档任务（磁盘 `status` 为 `running`/`waiting` 且无锁）在工作台显示「已停止」，但被 `list_history` 漏判而在历史页消失 | `duet_core/projects/readers.py:312` |
| R2-15 | **P2** | 实况 SSE 队列 | `LiveStreamBroker.close_all` 在订阅队列满时静默吞掉 `None` 终止信号，慢客户端的 `/stream` 连接线程在停服或删项目时无法及时退出 | `duet_core/live_stream.py:364-371` |
| R2-16 | **P3** | 等价命令与 CLI | `#start-dialog` 的「等价命令」未包含 `effort` 与权限档位，且 `duet_core/cli.py` 的 `run` 子命令本身不支持传入思考等级参数 | `ui/views.js:428-433`、`duet_core/cli.py:211-225` |
| R2-17 | **P3** | 实况窗口状态栏 | 本进程刚完成的轮次因内存 `items` 非空使 `replayed=false` 且 `active=false`，实况窗口顶部圆点与状态文案误显示为「等待开始」 | `duet_server.py:806-810`、`ui/live-console.js:114-116` |
| R2-18 | **P3** | 术语门禁测试 | `test_ui_glossary.py` 的 JS 字符串提取器未识别正则字面量，在 `ui/role-editor.js:213` 的 `/[\s"'\\]/` 处发生引号反相，导致后续字符串漏检 | `tests/test_ui_glossary.py:44-103`、`ui/role-editor.js:213` |

---

## P0 · 严重级缺陷

### R2-01 · 父级 Git 仓库或 Monorepo 子目录下，`git_init_repo` 与 `git_quick_commit` 越界提交整个父仓库及兄弟项目的 `.duet/config.json` 明文密钥
- **代码位置**：`duet_core/projects/store.py:310-316, 362-386, 398-436`
- **触发与复现**：
  1. **新建空目录污染父仓库**：当允许根目录（如某个 Monorepo 的 `packages/`，或曾被执行过 `git init` 的 `~/workspaces`）本身处于上层 Git 仓库内时，在「添加项目 → 新建空目录」（默认勾选 `为新目录初始化 Git 并创建首次提交`）创建子项目 `new_pkg`。`new_pkg/.git` 不会被创建，父仓库反而新增一条作者为 `duet <duet@local>` 的 `"init"` 提交，把父仓库根目录下所有未跟踪的私密文件一并提交进历史。
  2. **Monorepo 检查点提交泄密兄弟项目**：在 Monorepo 内包含两个子项目 `sub_a` 与 `sub_b`（其中 `sub_b/.duet/config.json` 存有明文环境变量密钥，且尚未单独触发 `exclude_from_git`），在 `sub_a` 启动预检点击「先提交一次」（`POST /api/p/<pid>/git-commit` → `git_quick_commit`）。`HEAD` 提交不仅把 `sub_b` 未完成的改动全部提交，还会将 **`sub_b/.duet/config.json` 明文密钥直接提交进 Git 历史**。
- **根因分析**：
  1. `is_git_repo(workdir)`（第 311 行）执行 `git rev-parse --is-inside-work-tree`，只要任意祖先目录存在 `.git` 即返回 `True`。`git_init_repo(target)`（第 364 行）看到 `is_git_repo(target)` 为 `True` 就跳过了 `git init -q`，直接在 `cwd=target` 下执行不带路径限定的 `git add -A`。在 Git 2.x 中，`git add -A` 默认作用于**整个 Git 仓库根目录（`--show-toplevel`）**而非当前子目录。
  2. `git_quick_commit(workdir)`（第 408-425 行）同样在未限定 `-- .` 的情况下执行 `git diff --cached`、`git status --porcelain` 与 `git add -A`，随后第 422 行 `git rm -rf --cached --ignore-unmatch .duet` 只匹配当前 `workdir/.duet`，完全漏掉了同仓库其他子目录下的 `*/.duet/`。
- **修复建议**：
  1. `git_init_repo(workdir)` 应检查 `(workdir / ".git").exists()`（或 `git rev-parse --show-toplevel` 是否等于 `workdir.resolve()`）：新目录自身无 `.git` 时执行 `git init -q` 建立独立仓库，或提示已在父仓库内而拒绝执行全仓 `git add -A`。
  2. `git_quick_commit(workdir)` 中所有 `git diff`、`git status`、`git add`、`git commit` 均应限定在当前子目录（`-- .`），并用路径规格 `:(glob)**/.duet/**` 从暂存区彻底剔除任意层级的 `.duet`。

### R2-02 · 「添加项目」路径解析将 `$HOME` 与 `/` 推荐为允许根目录且 `save_settings` 未校验，一键解除全盘沙盒隔离；裸 `p.exists()` 引发 `PermissionError` 500 回归
- **代码位置**：`duet_core/projects/store.py:113-118, 265-277, 438-496`、`duet_server.py:550, 554`、`ui/views.js:228-231, 343-352`
- **触发与复现**：
  1. 打开「添加项目 → 打开已有目录」，在路径框输入位于主目录直属的项目（如 `~/my-project`）或一级系统目录（如 `/usr`、`/opt`）并按回车；
  2. `/api/fs/resolve` 返回 `protected: false`，并将 `suggested_root` 设为 **`/Users/<用户名>`（整个用户主目录）** 或 **`/`（系统根目录）**；
  3. 弹窗主按钮变为 `将 /Users/<用户名> 加入允许的根目录并打开`（或 `将 / 加入允许的根目录并打开`），用户点击一次即永久写入 `~/.duet/settings.json` 的 `roots`。
- **根因分析**：
  1. `_protected_reason(p)`（第 438-452 行）只校验了目标目录 `p` 本身是否为 `/` 或 `Path.home()`，但 `resolve_dir`（第 470 行）对不在 `roots` 下的目录直接取 `suggested_root = str(p.parent)`，却从未对 `p.parent` 调用 `_protected_reason`；`save_settings`（第 113-118 行）同样未拒绝将 `/`、`$HOME`、`TOOL_DIR`、`duet_home()` 写入 `roots`。
  2. 一旦 `$HOME` 或 `/` 进入 `roots`：`/api/fs/dirs?show_hidden=1` 可直接遍历 `~/.ssh`、`~/.aws`、`~/.gnupg` 与全盘目录；同时 `_trash_project`（第 271-273 行）的保护条件 `any(path == p or path in p.parents for p in protected)` 只保护了 `Path.home()` 及其祖先（`/Users`、`/`），**不保护 `Path.home()` 的子目录**，任何主目录子目录被登记后均可通过 `DELETE /api/projects/<pid>` 移入系统废纸篓。
  3. **B07 同类回归**：`resolve_dir` 第 466-467 行使用了裸 `p.exists()` / `p.is_dir()`，`list_projects` 第 550/554 行使用了裸 `p.is_dir()`，未复用 `duet_core/common.py` 中的 `safe_exists` / `safe_is_dir`。在 Python 3.13+ 下访问 macOS TCC 受限目录或无权限父目录（`chmod 000`）时直接抛出未捕获的 `PermissionError`，导致 HTTP 500。
- **修复建议**：
  1. 当 `p.parent` 命中 `_protected_reason(p.parent)`（如 `p.parent` 为 `/`、`/Users`、`$HOME` 等宽泛目录）时，将 `suggested_root` 退回为项目目录 `str(p)` 本身而非其父目录；同时在 `save_settings` 中禁止把 `/`、`/Users`、`$HOME`、`TOOL_DIR`、`duet_home()` 加入 `roots`。
  2. 在 `_trash_project` 中显式禁止删除 `~/.ssh`、`~/.gnupg`、`~/Library`、`~/Desktop`、`~/Documents` 等系统与敏感主目录直属目录。
  3. `store.py` 与 `duet_server.py` 中对外部路径统一改用 `safe_exists` / `safe_is_dir`。

### R2-03 · 任务级 `run_config` 与磁盘 `config.json` 割裂：热切换弹窗静默提权至 `full` 并跨 CLI 串入 `args`/`env`，保存项目超时设置会重置运行中 Agent，且热更新无视外部 CLI `RunLock`
- **代码位置**：`ui/views.js:678-686, 775-824`、`duet_server.py:143-165, 271-285, 422-516`、`duet_core/projects/project_config.py:97-137`
- **触发与复现**：
  1. **静默提权与跨 CLI 参数污染**：项目 `.duet/config.json` 中 `implementer` 原为 `claude` 且设为 `full`（「完全放开」权限）或自定义 `args`；用户在 `#start-dialog` 启动任务时将本次任务 `implementer` 改为 `codex` + `standard`（「标准权限」）。任务运行或暂停期间，点击顶部角色胶囊打开「调整角色」（`#roles-dialog`），哪怕只把思考等级改为 `high` 点保存，运行中的 `codex` 会被**静默提权为 `--dangerously-bypass-approvals-and-sandbox`**（若磁盘原为 `claude` 的 `custom` 参数如 `--permission-mode acceptEdits`，则会把 Claude 参数直接传给 Codex 导致下一轮必崩）。
  2. **跨 CLI 环境变量串味**：上述保存后，原 `claude` 的 `env`（如 `ANTHROPIC_BASE_URL`）被一并复制写入了 `codex` 的 `.duet/config.json`。
  3. **保存超时设置意外打断并切换运行中 Agent**：上述以 `codex` 覆写运行的任务执行期间，用户打开「设置 → 项目设置」仅把「单轮超时」从 60 分钟改为 90 分钟并点击「保存项目配置」，正在运行的任务实施者会被瞬间强行从 `codex` 切回磁盘旧值 `claude`，并清空 `codex` 会话。
  4. **无视外部 CLI `RunLock`**：终端正在运行 `python3 tandem.py run`（持有 `.duet/run.lock`）时，在 Web 端调用 `POST /roles` 或 `PUT /config`，服务端未检查 `RunLock` 直接改写 `.duet/state.json`，随后又被 CLI 进程内存快照覆盖。
- **根因分析**：
  1. `start_run` 的角色覆写仅保存在 `state.json["run_config"]` 中，而 `GET /state` 的 `agents[role]`（`duet_server.py:271-285`）只暴露了 `{cli, model, effort}`，丢掉了 `run_config` 中的 `args` 与推导出的 `permission_preset`。`openRolesDialog`（`ui/views.js:679`）执行 `{ ...(cfg.implementer || {}), ...(st.agents.implementer || {}) }`，把磁盘旧 CLI 的 `permission_preset` 和 `args` 嫁接到了运行态新 CLI 上。
  2. `write_config`（`project_config.py:123`）和 `_apply_run_config`（`duet_server.py:143-165`）在 `cli_changed` 为真时只清空了 `bin` 和 `args`，漏掉了清空或隔离旧 CLI 的 `env`。
  3. 「项目设置」页只拉取 `GET /config`（不含 `run_config`），保存时却全量提交 `implementer` 和 `verifier`，触发 `update_config -> _apply_live_role_updates` 覆写内存 `self._team`。
  4. `_apply_live_role_updates`（`duet_server.py:432`）在 `self._team is None` 分支未检查 `duet.read_lock(self.dd)`。
- **修复建议**：
  1. `GET /state` 的 `agents[role]` 应基于合并 `run_config` 后的有效配置返回完整的 `{cli, model, effort, permission_preset, args}`，`openRolesDialog` 直接以此为准（不再混拼磁盘另一 CLI 的 `permission_preset`/`args`）。
  2. `write_config` 与 `_apply_run_config` 在 `cli != prev_cli` 且未显式传入新 `env` 时不应跨 CLI 继承旧 `env`。
  3. 当外部进程持有 `RunLock`（`lock` 非空且 `not self.is_running()`）时，`POST /roles` 与修改运行态的 `PUT /config` 应返回 `409` 拒绝并发篡改 `state.json`。

---

## P1 · 高危级缺陷

### R2-04 · `Controller.reply_blocked` 漏传 `live_broker=self.live_streams`，受阻任务恢复后「实况」窗口彻底断流
- **代码位置**：`duet_server.py:397`
- **触发与复现**：
  1. 任一角色返回 `STATUS: BLOCKED` 或 `VERDICT: BLOCKED`；
  2. 用户点过一次「停止」（或期间重启过 Web 服务，或任务由 CLI 跑入 `blocked` 后切到 Web 恢复），此时 `self.is_running()` 为 `False`；
  3. 在工作台横幅输入决策内容并点击「回复并继续」（`POST /api/p/<pid>/reply`），随后打开「实况」窗口。
- **根因分析**：
  `_launch_loop`（`duet_server.py:258`）和 `say`（`duet_server.py:415`）实例化 `duet.Team` 时都传入了 `live_broker=self.live_streams`；唯独 `reply_blocked` 第 397 行写成了 `team = duet.Team(self.wd, cfg, st, pause_mode=pm, bus=self.bus, interaction=ia)`，漏传 `live_broker=self.live_streams`。该次 `Team.loop` 会一直运行到当前阶段乃至后续所有阶段结束，期间 `self.live_broker` 恒为 `None`，实况窗口收不到任何实时帧。
- **修复建议**：
  在 `duet_server.py:397` 补齐 `live_broker=self.live_streams`（或复用 `self._launch_loop` 统一启动逻辑，同步补齐 `run_config` 刷新与 `record_recent_model`）。

### R2-05 · `Agent.run` 被持续输出的 `setsid` 孙进程无限饿死使超时与停止失效，且第 276 行停止退出判断为恒假死代码
- **代码位置**：`duet_core/adapters.py:259-278`
- **触发与复现**：
  1. **孙进程高频输出饿死超时与停止**：实施者或验证者在测试中启动了一个脱离进程组（`setsid` / 守护化）并继承了 `stdout` 的后台进程，只要该后台进程每 `< 0.2s` 打印一行日志（如开发服务器心跳、watcher 输出），即使达到 `turn_timeout_sec` 或用户点击「停止」，回合也永远不会结束。
  2. **`stop_event` 单独触发完全无效**：调用 `ag.run(..., stop_event=ev)` 并在 0.3s 后置位 `ev.set()`，子进程完全不会被终止，一直卡满整个 `timeout` 才退出。
- **根因分析**：
  1. 第 260-270 行 `ready = sel.select(timeout=0.2)` 在有数据可读时处理完直接 `continue`，完全跳过了下方的 `p.poll()`、`killed` 与 `stopped_now` 检查。
  2. 第 273 行已经执行了 `if p.poll() is not None: break`；走到第 276 行时 `p.poll()` 必然是 `None`，因此第 276 行 `if (killed or stopped_now) and p.poll() is not None: break` 是 **100% 永远不可能为真的死代码**，且在检测到 `stopped_now` 为真时也漏调了 `_kill_proc_group(p, pgid=p.pid)`。
- **修复建议**：
  在 `while True:` 每轮循环顶部（`sel.select` 之前或读取块之后）统一检查 `killed` 与 `stopped_now`：一旦 `stopped_now` 为真立即调用 `_kill_proc_group(p, pgid=p.pid, grace=0.1)`，且只要 `killed or stopped_now`（或 `p.poll() is not None` 且排空当前非阻塞缓冲后）立即 `break` 跳出循环并关闭父进程侧管道。

### R2-06 · 实况控制台回放 ID 碰撞与 Gemini 固定 ID 复用，导致多段助手回复与思考块被静默覆盖
- **代码位置**：`ui/live-console.js:142, 162-173`、`duet_core/live_stream.py:147, 151, 235, 289, 314, 319`
- **触发与复现**：
  1. **Claude 回放吞消息**：Claude 在一轮中依次执行「思考 1 + 回复 1 → 调用工具 → 思考 2 + 回复 2」。本轮结束后（或服务重启后）打开「实况」触发日志回放，界面上「回复 2」直接覆盖了顶部的「回复 1」，工具下方不再有任何总结正文。
  2. **Gemini 实时流与回放跨工具吞文/覆写**：Gemini 先输出一段分析，调用工具后再输出结论。若 `delta=false`，后一段结论直接清空覆盖工具前的分析；若 `delta=true`，后一段结论被倒吸拼接进顶部工具前的第一个气泡中。
- **根因分析**：
  1. `normalize_event("claude", ...)` 发出的 `thinking` 和 `text` 条目均无 `id` 字段，纯文本行也无 `id`；同时 `replay_raw_log_items`（`live_stream.py:289`）推入回放列表时未赋予递增 `seq`。`_serve_live_stream` 在同一毫秒内连续写出所有回放帧，`live-console.js:142, 162` 计算 `it.id || ("text-" + (it.seq || Date.now()))` 在同毫秒内产生完全相同的 key，第 171 行 `blk.raw = txt` 直接覆盖旧节点。
  2. `live_stream.py:235` 为 Gemini 所有助手消息写死了固定 `"id": "gm-msg"`（OpenCode 无 `part.id` 时也写死了 `"oc-text"` / `"oc-think"`），跨工具调用后未切换分段 ID。
- **修复建议**：
  1. `replay_raw_log_items` 为每条生成项分配单调递增的 `seq`；前端 `live-console.js` 对无显式 `it.id` 的非增量块（`kind === "text"` / `"thinking"`）使用本地自增计数器生成唯一 key，不依赖 `Date.now()`，且在收到 `tool_start` / `tool_end` 时切断上一流式文本块的复用 ID。
  2. Gemini / OpenCode 在遇到 `tool_use` 事件后递增消息段序号（或前端遇到工具卡片后强制新建文本块）。

### R2-07 · OpenCode 每步工具调用误刷「✔ 本轮已完成」并吞掉总耗时与用量；日志头正则将 `--model anthropic/claude` 误判为 `claude` CLI 致回放全空；长增量流重复截断乱码
- **代码位置**：`duet_core/live_stream.py:21-24, 224-225, 251-256, 286, 315-318, 338-341`
- **根因分析**：
  1. **OpenCode `step_finish` 误映射为终态 `result`**：OpenCode 在每次工具调用步结束时都会输出 `type: "step_finish"`。`normalize_event`（第 225 行）将其转为 `{"kind": "result", "text": ""}`，导致一轮多步执行期间实况窗口反复刷出多条「✔ 本轮已完成」；且回合真正结束进入 `LiveStreamBroker.end_turn`（第 316 行）时，`any(x.get("kind") == "result" for x in st["items"][-3:])` 命中该空 `result`，导致带真实 `duration` 与累计 `usage` 的最终结算横幅被跳过。
  2. **`_detect_cli_from_header` 正则误判**：第 252-254 行按 `("agy", "claude", "codex", "opencode", "gemini")` 顺序对**整行命令文本**匹配 `(?:^|[/\s]){cli}(?:\s|$)`。当命令行形如 `/usr/local/bin/opencode run --format json --model anthropic/claude --auto <prompt>`（或工作目录/路径段含 `/claude/`、`/agy/`）时，`/claude ` 满足前置 `/` 与后置空格，抢在 `"opencode"` 之前返回 `"claude"`，导致 `replay_raw_log_items` 用 Claude 解析器处理 OpenCode JSON，回放内容全部丢失。
  3. **增量合并重复 `_clip` 破坏文本**：`_append_locked`（第 339 行）和 `replay_raw_log_items.push`（第 286 行）每次收到 `text_delta` 都执行 `_clip(prev + delta)`。当单段输出超过 `16000` 字符后，第一次截断在末尾拼上 `\n…（输出较长，已截断，原始共 N 字符）`，下一块 `delta` 到来时被拼在截断提示语后面，随后又从第 16000 字符处把截断提示语腰斩并再拼一条新截断提示。
- **修复建议**：
  1. OpenCode 的 `step_finish` 不应映射为终态 `result`（可忽略或映射为轻量 `status`），由 `end_turn` 统一输出最终耗时与累计 Token。
  2. `_detect_cli_from_header` 应解析命令行首参数（`$ ` 后的可执行文件路径 `shlex.split` 首项的 `Path(argv0).name`）来识别 CLI，而非扫描全行参数。
  3. 缓冲区记录原始长度并在已达上限后停止向正文追加新 `delta`（仅更新原始总字符数计数），仅在展示或落定截断标记时格式化一次提示语。

### R2-08 · `OpenCode` 在默认模型下静默丢弃思考等级 `effort`；`Codex` 硬传 `--effort` 在 `< 0.180.0` 版本上 100% 启动失败
- **代码位置**：`duet_core/adapters.py:371-372, 464-466`、`duet_core/projects/envdetect.py:41-47`
- **根因分析**：
  1. **`OpenCode.command` 静默丢弃 `effort`**：UI 中模型默认值为 `""`（「跟随系统默认」），同时思考等级下拉框对 `opencode` 完全开放（`low` / `medium` / `high` / `max`）。但 `OpenCode.command`（第 464-466 行）仅在 `if self.model:` 为真时才拼接 `f"{self.model}#{self.effort}"`——只要用户保持默认模型，选定的 `effort` 被彻底丢弃（顶部胶囊与实况窗口却仍显示 `思考:high`）；此外若所选模型 ID 已含 `#low`（如 `openai/gpt-5#low`），`"# " in self.model` 判断会直接忽略新选的 `effort`。
  2. **`Codex.command` 参数向后兼容性断裂**：第 372 行直接传入 `["--effort", self.effort]`。OpenAI Codex CLI 直到 `v0.180.0`（2026-12-23 发布）才在 `codex exec` 中引入 `--effort` 选项，此前所有版本均使用 `-c model_reasoning_effort="<level>"` 配置推理等级。对于尚未升级到 `0.180.0` 的本机 Codex CLI，只要用户在界面选择了思考等级，每次调用都会因未知参数 `--effort` 立即报错退出。
- **修复建议**：
  1. `OpenCode`：当 `self.model` 已含 `#` 且 `self.effort` 非空时，替换 `#` 后的后缀为 `self.effort`；当 `self.model` 为空时，从 `discover_models_opencode` 解析出的 `default_model` 补齐模型名再拼 `#effort`（或在未选定模型且无默认模型时禁用/提示需配合具体模型使用）。
  2. `Codex`：改用全版本通用的 `["-c", f'model_reasoning_effort="{self.effort}"']`（或在 `detect_env` 探测 `codex exec --help` 确认支持 `--effort` 时才传 `--effort`，否则回退 `-c model_reasoning_effort=...`）。

### R2-09 · Web「重启服务」丢失单项目工作目录且 `1600ms` 盲刷新必现断连报错；`restart.command` 漏检运行中的 AI 分析与检查命令
- **代码位置**：`duet_server.py:591-593, 678-698`、`ui/views.js:964-975`、`duet_core/launcher.py:32-47, 162-177`
- **根因分析**：
  1. **单项目模式丢失**：使用 `python3 tandem.py -C /path/to/proj serve`（或 `duet.py serve`）以单项目模式启动时，`ProjectManager` 将该目录存入 `_extra_paths` 并绑定 `default_pid`。点击 Web「设置 → 全局设置 → 重启服务」（`POST /api/restart`）时，第 691 行硬编码执行 `tandem.py serve --home`，丢失 `-C <workdir>` 绑定。
  2. **前后端重启时序竞态**：后端 `_restart()` 线程先调用 `shutdown_all()`，其中每个活跃 `Controller.shutdown()` 会 `th.join(timeout=3)` 阻塞最多 3 秒，随后才关闭监听套接字并拉起新进程；而前端 `ui/views.js:972` 写死 `setTimeout(() => location.reload(), 1600)`。只要后台有任务停止耗时超过 1.5 秒，1.6 秒触发的 `location.reload()` 就会撞上旧服务关闭或新服务尚未完成端口绑定的空窗期，浏览器直接跳入原生 `ERR_CONNECTION_REFUSED` 崩溃页。
  3. **`restart.command` 漏检活跃任务**：`ProjectManager.any_running()`（第 592 行）与 `list_projects()`（第 559-585 行）仅统计 `ctl.is_running()`，完全未计入正在运行的 **AI 项目分析（`ctl.planner.lock.locked()`）** 与 **人类检查命令（`ctl._check_thread.is_alive()`）**。此时执行 `restart.command` 会误判无运行中任务，跳过交互确认（非 TTY 下也不会拒绝）直接强杀服务。
- **修复建议**：
  1. `DuetHTTPServer` 保存启动时的 `default_workdir`，`/api/restart` 按原模式传递 `-C <workdir>` 或 `--home`。
  2. 前端点击「重启服务」后改为轮询探测 `GET /api/projects`（预期返回新连接或 `403` 新 Token），确认新服务就绪后再执行 `location.reload()`，而非固定 `1600ms` 盲刷。
  3. `Controller` 暴露统一活跃态（含 `is_running()`、`planner.lock.locked()`、`_check_thread.is_alive()`），同步纳入 `list_projects` 与 `any_running`。

---

## P2 · 中危级缺陷

### R2-10 · `read_blocked_info` 跨代码围栏贪婪吞文且未跳过代码块内 `#` 注释，导致 `### 需要人类决策` 整节被删空或截断
- **代码位置**：`duet_core/projects/readers.py:151-152, 174-201`
- **触发与复现**：
  1. **跨围栏误吞整篇决策**：验证者在受阻报告开头用 ```` ```text ```` 贴了一段失败测试输出，中间写了标准 `### 需要人类决策` 章节，末尾附带了 ```` ```text\n[WORKSPACE-HEALTH-HANDOFF]\n...``` ```` 交接块。`read_blocked_info` 处理后，`structured` 变为 `False`，整个 `### 需要人类决策` 被彻底删光，横幅只剩第一句 `"先看测试输出："`。
  2. **代码块内 `#` 注释提前截断**：实施者在 `### 需要人类决策` 中给出一段 ```` ```bash ```` 命令示例，首行为注释 `# 第一步：初始化环境`，下方写明 `- 建议回复：回复「允许执行」`。前端决策卡片在 ` ```bash ` 处戛然而止，命令正文、闭合围栏与快捷回复胶囊全部丢失。
- **根因分析**：
  1. `_HANDOFF_BLOCK_ONLY_RE`（第 152 行）定义为 ```` \n?\s*```[^\n]*\n[\s\S]*?\[WORKSPACE-HEALTH-HANDOFF\][\s\S]*?``` ````。正则中的 `[\s\S]*?` 可以跨越闭合围栏 ```` ``` ````，因此会从全文**第一个**代码块起始处一直匹配到文末的 `[WORKSPACE-HEALTH-HANDOFF]`，把两个代码块之间的全部正文吞噬。
  2. `_extract_decision_blocks`（第 193-200 行）逐行扫描 `### 需要人类决策` 时未使用 `state.py` 中的 `FenceTracker`，代码块内的 `# 注释` 直接命中 `_MD_HEADING_RE`（`^\s{0,3}#{1,4}\s+\S`）触发 `break`。
- **修复建议**：
  用 `FenceTracker` 按代码块粒度解析：仅移除内部包含 `[WORKSPACE-HEALTH-HANDOFF]` 的那一个独立围栏块；在 `_strip_blocked_noise` 与 `_extract_decision_blocks` 中仅在 `not fence.active` 时匹配 `_MARKER_LINE_RE`、`_BLOCKED_SECTION_RE` 和 `_MD_HEADING_RE`。

### R2-11 · 跨 CLI 热切换在往返切换、首轮失败重试与阶段 2+ 验证者切换三类场景下破坏会话或产生冲突提示词
- **代码位置**：`duet_core/engine.py:72-79, 194-259, 345-350`、`duet_server.py:449-456`、`prompts/verifier.md:27-61`
- **根因分析**：
  1. **同轮 `A → B → A` 往返切换误毁会话**：角色尚未启动下一轮时，用户将 `claude` 切为 `codex` 后又改回 `claude`。第一次切换已不可逆地将 `st["sessions"][role]` 置为 `None`；第二次切回时 `prev_cli` 为 `"codex"`，不仅原 `claude` 会话永久丢失，还写入了 `rehydrate_roles[role] = {"from_cli": "codex", "to_cli": "claude"}`，下一轮向 `claude` 注入「你已接替原 codex」的虚假上下文。
  2. **阶段 1 首轮运行中切换 CLI 后原进程失败，重试时拼接双份规则**：首轮 `bootstrap` 运行中（`in_flight=True`）切换 CLI 会设置 `rehydrate_roles`；若原进程随后报错失败（未写入 `st["boot"]`），点击「重试」重跑首轮时，`bootstrap()` 发送的 `implementer.md` 已包含完整工作规则与方案，而 `turn()` 又额外前置 `_build_rehydrate_prefix`，导致工作规则重复两次且误导新 Agent「此前代码已保留，请勿重头开始」。
  3. **多阶段（阶段 2+）切换验证者丢失「测试计划」格式**：`_build_rehydrate_prefix("verifier", ...)` 以 `## 方案` 为界截取 `verifier.md` 上半部分（仅含常规验证轮的 `VERDICT: PASS/FAIL/BLOCKED` 格式要求），裁掉了位于 `## 方案` 下方的建测试轮 `### 测试计划` + `TESTS: READY` 模板；与 `stage_verifier.md`（「按『测试计划』格式回复，最后一行 `TESTS: READY`」）拼接后产生指令冲突。
- **修复建议**：
  1. 在 `state.json` 中按 `{role: {cli: session_id}}` 分 CLI 缓存最近会话（或记录本轮起始 `active_cli`），切回原 CLI 时恢复原会话并清除 `rehydrate_roles`。
  2. `turn()` 仅在 `kind != "bootstrap"`（或 `stage >= 2`）且确实存在已完成轮次/阶段产物时才注入 `_build_rehydrate_prefix`；`kind == "tests"` 时为验证者补齐 `### 测试计划` 模板节。

### R2-12 · `#start-dialog` 打开即自动发起双角色真实大模型请求且关窗不取消、检出阻塞错误未禁用「开始任务」，且独立预检弹窗参数残缺
- **代码位置**：`ui/views.js:474-539, 615`、`ui/index.html:590-594`
- **根因分析**：
  1. **打开弹窗即消耗真实 Token 且无取消**：`openWizard`（第 615 行）在打开 `#start-dialog` 的瞬间即调用 `runWizPreflight() -> runCombinedPreflight()`，同时发出 `ping: false` 与 `ping: true` 两个请求。`ping: true` 会在服务端真实启动 `implementer` 和 `verifier` 两个 CLI 进程请求大模型（最长耗时 50s）；用户还没来得及展开更改模型，或直接点「取消」关掉弹窗，后台两个 LLM 进程也不会取消。
  2. **阻塞错误未禁用主按钮**：当预检发现 `errCount > 0` 时，第 510-514 行展示了 `#wiz-force-submit`（「仍要开始」），但从未设置 `$("wiz-submit").disabled = errCount > 0`。界面底部同时出现可点击的「仍要开始」与高亮的「开始任务」，两者调用同一个 `submitStartDialog()`，失去了阻塞拦截意义；且用户在弹窗内更改 CLI/模型后不会重新触发环境预检。
  3. **独立预检弹窗（`openPreflightDialog`）漏传字段**：第 523-529 行直接读磁盘 `/config`（忽略当前活跃任务的 `run_config`），且漏传了 `impl_effort`、`verify_effort`、`impl_args`、`verify_args`。
- **修复建议**：
  打开 `#start-dialog` 时默认仅自动执行快速本地预检（`ping: false`），将耗时计费的连通性测试（`ping: true`）作为可选按钮按需触发；当 `errCount > 0` 时禁用 `#wiz-submit`（仅保留 `#wiz-force-submit` 可点），并在角色编辑器 `onChange` 时刷新快速预检；`openPreflightDialog` 补齐全部角色参数并优先读取运行态配置。

### R2-13 · 「添加项目」输入受保护或不存在路径后修改文本，提交按钮永久锁死在 `disabled` 状态
- **代码位置**：`ui/views.js:217-237, 304-310`
- **触发与复现**：
  1. 打开「添加项目 → 打开已有目录」，在路径框输入 `~`（或任意拼错的不存在路径）按回车，界面提示目录受保护/不存在，底部主按钮 `#np-submit` 变为禁用态（`disabled = true`）；
  2. 用户直接在输入框末尾继续补全为合法路径 `~/workspaces/my-app`（中间未将输入框完全清空），然后点击底部主按钮提交——按钮依然灰显禁用，无法点击。
- **根因分析**：
  第 304-310 行的 `input` 监听器写为 `if (!$("np-path-input").value.trim()) { resolvedDir = null; ... }`，只在输入框被**彻底删空**时才清除上一次的 `resolvedDir`。只要用户是在原文本基础上增删字符，`resolvedDir` 仍保持上一次的错误对象，`updateAddProjectSubmit()` 也就一直维持 `btn.disabled = true`（反之若上次解析了合法路径 A，改写成路径 B 后不按回车，预览卡片也会一直张冠李戴显示路径 A 的元信息）。
- **修复建议**：
  在 `#np-path-input` 的 `input` 事件中，只要当前输入值与 `resolvedDir.path` 不一致，立即清空 `resolvedDir = null`、隐藏 `#np-resolve-box` 并调用 `updateAddProjectSubmit()`（或增加 250ms 防抖自动解析）。

### R2-14 · 服务崩溃或强杀遗留的未归档任务在工作台显示「已停止」，但在「历史记录」页被完全漏掉
- **代码位置**：`duet_core/projects/readers.py:307-335`（对比 `duet_server.py:267, 570`）
- **根因分析**：
  当任务在 `"running"` 或 `"waiting"` 状态遭遇服务停止/重启或进程崩溃时，`.duet/state.json` 上的 `status` 仍为 `"running"` 或 `"waiting"`，但 `.duet/run.lock` 已不存在。`Controller.get_state()` 与 `ProjectManager.list_projects()` 均通过 `read_lock(dd) is None` 将其归一化为 `"stopped"`；但 `list_history(dd)`（`readers.py:312`）直接读取磁盘原始 `cur_st.get("status") in ("done", "stopped", "error", "max_rounds")`，未做无锁归一化，导致 `GET /history` 漏掉该条已停止任务。
- **修复建议**：
  在 `list_history(dd)` 中同步引入 `read_lock(dd)` 判断：当 `cur_st.get("status") in ("running", "waiting") and read_lock(dd) is None` 时将有效状态视为 `"stopped"` 并纳入 `current` 历史项；反之若有活跃锁（正在运行中），则不应将其作为已结束任务展示。

### R2-15 · `LiveStreamBroker.close_all()` 在订阅队列满时丢弃 `None` 哨兵信号，导致停服或移除项目时 `/stream` 线程滞留
- **代码位置**：`duet_core/live_stream.py:364-371`、`duet_server.py:783-847`
- **根因分析**：
  `LiveStreamBroker._broadcast_locked` 在订阅队列满（`maxsize=1024`）时会先弹出最旧元素再推入新元素；但 `close_all()`（第 367-370 行）执行 `q.put_nowait(None)` 捕获 `queue.Full` 后直接 `pass`。一旦某个后台挂起标签页的 `/stream` 消费停滞填满队列，移除项目或重启/停止服务时 `None` 退出信号被静默丢弃，该 HTTP 线程无法立即跳出 `while True` 循环。
- **修复建议**：
  在 `close_all()` 捕获 `queue.Full` 时先清空或 `q.get_nowait()` 腾出槽位后再写入 `None`，并从 `st["subs"]` 清理集合。

---

## P3 · 低危与体验细节缺陷

### R2-16 · `#start-dialog`「等价命令」遗漏思考等级与权限参数，且 CLI `tandem.py run` 缺少思考等级选项
- **代码位置**：`ui/views.js:428-433`、`duet_core/cli.py:211-225`、`duet_core/state.py:157-162`
- **根因分析**：
  用户在 `#start-dialog` 中设置了思考等级（如 `high`）或切换了权限档位/自定义参数，展开底部「等价命令」时，生成的命令串仅包含 `--impl cli:model --verify cli:model --rounds N`，未体现思考等级与权限设置；同时 `cli.py` 的 `run` / `say` 参数解析器也未提供 `--impl-effort` / `--verify-effort` 参数。
- **修复建议**：
  在 `cli.py` 与 `load_config` 中支持 `--impl-effort` / `--verify-effort`（或 `cli:model#effort` 语法），并在 `#start-dialog` 等价命令中同步渲染。

### R2-17 · 本进程内刚跑完轮次后打开「实况」窗口，顶部状态栏误显示为「等待开始」
- **代码位置**：`duet_server.py:806-810`、`ui/live-console.js:114-116`
- **根因分析**：
  回合在当前服务进程内完成时，`LiveStreamBroker.end_turn` 将 `meta.active` 设为 `False`（记录 `finished_at`），同时内存缓冲 `items` 仍保留本轮完整输出。此时打开实况窗口（或原本开着的实况窗口刚收到结束 `meta`），后端因 `items` 非空而不走磁盘回放，`meta.replayed` 为 `False`；前端第 115-116 行写为 `active ? "回显中" : (replayed ? "最近一轮回放" : "等待开始")`，未判断 `meta.finished_at`（或已有内容），导致下方明明展示着刚跑完的完整回显与「✔ 本轮已完成」，顶部状态栏却退回灰色「等待开始」。
- **修复建议**：
  在 `live-console.js:updateHeader()` 中增加 `meta?.finished_at`（或 `body` 已有实况条目）分支，显示 `meta.ok === false ? "本轮已中止/出错" : "本轮已结束"` 并使用完成态圆点样式。

### R2-18 · `tests/test_ui_glossary.py` 的 JS 词法扫描器未处理正则字面量，在 `ui/role-editor.js:213` 发生引号反相漏检
- **代码位置**：`tests/test_ui_glossary.py:44-103`、`ui/role-editor.js:213`
- **根因分析**：
  `_extract_js_strings` 只解析了行/块注释和引号字符串，未识别 JS 正则字面量 `/.../`。在扫描真实文件 `ui/role-editor.js` 第 213 行 `if (!/[\s"'\\]/.test(s)) return s;` 时，正则字符类内部的 `"` 被误判为双引号字符串起点，`'` 被当成普通字符，直到下一行真正的字符串开引号 `"` 才闭合——导致后续真实代码被当成字符串、而真正的用户可见字符串字面量反而落在引号外被漏检。
- **修复建议**：
  在 `_extract_js_strings` 中补齐对正则字面量 `/.../`（含字符类 `[...]` 内部转义与引号跳过）以及模板字符串 `${...}` 嵌套表达式的词法状态处理。
