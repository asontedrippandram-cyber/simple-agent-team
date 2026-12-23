# 双轨同行 · Tandem — 极简双 Agent 协作：实施者 × 验证者

> **alongside.top** · 两条隔离轨道并行推进，把「让两个 Agent 生成提示词、人工来回复制」交给一个零依赖的 Python 编排器（支持命令行与 Claude 风格本地 Web 控制台）。

| 2D 平面矢量（`assets/tandem-logo.svg`） | 3D 浅色陶瓷图标（`assets/tandem-logo-3d.jpg`） | 3D 深色立体视图（`assets/tandem-logo-3d-dark.jpg`） |
| :---: | :---: | :---: |
| <img src="assets/tandem-logo.svg" width="128" alt="Tandem 2D Logo" /> | <img src="assets/tandem-logo-3d.jpg" width="128" alt="Tandem 3D Light Logo" /> | <img src="assets/tandem-logo-3d-dark.jpg" width="128" alt="Tandem 3D Dark Logo" /> |

```
第 1 轮   实施者：按方案开发          ∥   验证者：只看方案，独立写验收测试   （并行）
          实施汇报 ───────────────────────▶ 验证者：跑测试、出结论
          ◀─────────────── FAIL + 问题清单
第 2 轮   实施者：修复 → 汇报 ───────────▶ 验证者：复验 …
          … 直到 VERDICT: PASS / 达到轮次上限 / 任一方 BLOCKED（转人类）
```

## 多阶段方案（阶段门禁）

方案里用二级标题 `## 阶段 1：…`、`## 阶段 2：…`（也可以写 `## Phase N` / `## Stage N`）划分阶段，双轨同行（Tandem）将**逐阶段推进**：

```
阶段 1：并行（实施 ∥ 建测试）→ 验证 ⇄ 修复 … PASS
阶段 2：并行（实施 ∥ 建测试）→ 验证（含阶段 1 回归）⇄ 修复 … PASS
… 最后一个阶段 PASS → 完成
```

- **门禁**：验证者不给 PASS，就不会进入下一阶段。
- **缓存**：第一条消息包含完整方案（两边都能看到全局路线图），并明确"只做阶段 1"。进入后续阶段时，只在同一会话里追加一条"阶段 k 开始"消息（引用该阶段原文），不影响缓存。
- **轮次**：`--rounds` 是**每个阶段**的轮次上限。
- **报告命名**：报告文件名带 `P<阶段>-` 前缀；`status` 会显示当前阶段和已通过的阶段。
- **没有阶段标题的方案**：跟以前一样按单阶段运行。
- **阶段段落的范围**：从阶段标题开始，到下一个二级标题结束。通用约定请写在第一个阶段之前。

示例：[topics/cron-next/PLAN.md](topics/cron-next/PLAN.md)。

## 设计取舍：为什么轻

| | 双轨同行（Tandem）的做法 |
|---|---|
| 侵入性 | **不装任何 hook / MCP / 插件**，不改系统提示。只调用 CLI 的官方无头模式：`claude -p`、`codex exec`、`agy -p`、`opencode run`、`gemini -p` |
| 缓存命中 | 每个角色是**一条长期原生会话**（`--resume`），每轮只**追加一条**新消息；角色说明 + 方案只在首条消息发一次，之后不变；消息里不放时间戳等易变内容。每轮都会打印 `缓存命中 xx%` 供你核对 |
| 状态 | 全部是 `.duet/` 下的明文文件（完全向下兼容），可随时 Ctrl‑C，再次 `run` 从断点继续 |
| 人工介入 | 随时可以用原 CLI 打开同一条会话接管（`status` 会给出 `claude --resume <id>` / `codex resume <id>`） |

## 快速开始（Web 版，推荐）

只需在终端执行一次安装启动器，之后**所有日常操作（建项目、写方案、配置角色、预检、运行、审阅改动、回看历史）全部在浏览器里完成**：

```bash
# 1. 安装桌面启动器（只需执行一次）
python3 /path/to/tandem.py install-launcher

# 2. 以后直接双击 ~/Applications/Tandem.command（macOS）或应用菜单中的「双轨同行 (Tandem)」（Linux）
```

也可以直接用命令行启动 Web 服务或跑命令行版（旧入口 `duet.py` 保持完整兼容）：

```bash
python3 /path/to/tandem.py serve --home              # 打开多项目 Web 控制台（#/projects）
python3 /path/to/tandem.py -C your-project serve     # 直接打开指定项目的运行台
python3 /path/to/tandem.py run PLAN.md               # 命令行版：实施者=claude，验证者=codex，最多 5 轮
```

常用命令：

```bash
tandem.py run PLAN.md --impl codex --verify claude   # 互换角色；可带模型：--impl codex:gpt-5
tandem.py run PLAN.md --rounds 8 --pause             # 每次转交前暂停：回车继续 / 输入文字追加说明 / q 退出
tandem.py run PLAN.md --pause-at-stage               # 仅在阶段切换处暂停（适合多阶段方案）
tandem.py run                                        # 中断、超限、受阻后继续
tandem.py run --rounds 8                             # 达到上限后再给几轮
tandem.py run --note "接口以 docs/api.md 为准"        # 受阻时=给对方的回复；否则附加到下一条待发消息（@file 读文件）
tandem.py say verifier "为什么第 3 条判失败？"         # 直接问某个角色（不推进流程）
tandem.py status                                     # 进度、各角色 token 与缓存命中率、会话 ID
tandem.py run PLAN.md --fresh                        # 归档旧记录，重新开始
tandem.py init                                       # 生成 .duet/config.json 和可编辑的提示词副本
tandem.py install-launcher [--dir ...] [--port 8765] # 生成可双击桌面启动器
tandem.py serve [--home] [--port 8765] [--no-open]   # 启动本地 Web 界面（--port 0 为随机端口）
```

## 本地 Web 界面（6 个视图，零外部依赖）

* **项目视图**：多项目注册表（`~/.duet/projects.json`），支持多项目并发运行、一键新建项目（自动 `git init` + 可选 `cron-next` / 多阶段模板）、在受限根目录下浏览并打开已有目录。
* **方案视图**：只展示 `PLAN*.md` 与 `plans/*.md`，支持新建、重命名、删除、粘贴、拖拽导入 `.md`、左右分栏编辑与完整 GFM Markdown 预览、实时阶段大纲与体检提示、未保存提醒与运行中只读保护。
* **启动向导与运行台**：3 步启动向导（选方案 → 检测已安装 CLI/模型/权限档位 → 规则与预检/连通性测试），支持三档暂停策略（从不 / 仅阶段切换时 / 每次转交前）；「下一步」横幅集中展示待发消息预览、阶段回顾卡、受阻报告尾部、常驻错误与原始日志、可撤回的排队补充说明；抽屉集成「回复 / 发送 / 改动 diff / 会话追问 / 原始日志（结构化与原始文本切换）」。
* **历史与设置**：归档任务按阶段只读回看（完整 5 标签抽屉）、项目配置（含检查命令一键运行，结果不进入 agent 上下文；含 CLI 自动重试配置）、提示词编辑与恢复默认、全局设置与一键停止服务。
* **帮助**：内置使用指南，覆盖安装 CLI、配置角色、写方案到运行与回看的完整流程。
* **安全与零侵入**：默认仅监听 `127.0.0.1`，启用随机 token、Host 与 Origin 校验；改动追踪使用临时 git 索引，不触碰用户分支、暂存区或 stash；运行前的「先提交一次」会保留你已暂存的改动（单独成一个提交）和 git 提交者身份；发给 agent 的消息与命令行版逐字节一致。

## 自动化测试（假 agent，不消耗 token）

```bash
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s acceptance_tests -v
```

测试使用假的 agent 与临时的 `~/.duet` 目录，不消耗 token，也不会改动你真实的项目注册表。静态检查与格式化（需 Python 3.9+，ruff 可选）：

```bash
ruff check .        # 配置见 pyproject.toml
ruff format .
```

## 文件

```
tandem.py             双轨同行（Tandem）主命令行入口
duet.py               兼容命令行入口（`import duet` 与既有脚本仍然有效）
duet_projects.py      项目层的兼容入口（`import duet_projects as dp` 仍然有效）
duet_core/            实现包：common 常量 / locking 运行锁 / adapters 各 CLI 适配器 / state 配置与状态 /
                      gitops 改动快照 / events 事件总线 / engine 协作流程 / cli 子命令
duet_core/projects/   项目注册表、环境探测、方案管理、配置与提示词、日志与历史读取
duet_server.py        多项目本地 HTTP/SSE 服务、Controller、WebInteraction 与检查命令执行
ui/                   单页 6 视图 Claude 风格 Web 界面（index.html + run.js + views.js + help.js，零外部资源）
assets/               双轨同行 · Tandem 品牌 Logo（2D 矢量 SVG / 2D 平面图 / 3D 浅色与深色立体图）
pyproject.toml        ruff 静态检查与格式化配置
GUI_PLAN.md           GUI 落地方案
WEB_UX_PLAN.md        Web 化易用性审视与改进方案
topics/cron-next/     验证课题（3 阶段）：PLAN.md（给 agent）、README.md 与 referee/（只给人看）
tests/fakes/          假 agent（fake-claude / fake-codex）与内置剧本
tests/                单元测试；duet_testutil.py 为共享测试工具，ui_harness.js 为界面脚本的最小 DOM 桩
acceptance_tests/     验收测试（test_acceptance / test_web_ux / test_regressions）
prompts/
  implementer.md      实施者首条消息：角色规则 + 方案 + 汇报格式
  verifier.md         验证者首条消息：角色规则 + 方案 + 建测试要求 + 结论格式
  to_verifier.md      实施汇报 → 验证者 的转交模板
  to_implementer.md   验证结论 → 实施者 的转交模板
  stage_implementer.md / stage_verifier.md   多阶段方案中"阶段 k 开始"的消息模板
```

运行后项目里会出现（并自动加入 `.git/info/exclude`，不影响仓库）：

```
.duet/state.json      阶段、轮次、两边的会话 ID、累计用量
.duet/plan.md         任务启动时冻结的方案正文（界面据此提示"方案在运行中被修改"）
.duet/pending.md      下一条将要发出的消息（--pause 时可先看）
.duet/events.jsonl    引擎事件流（SSE 断线续传与时间线恢复依据）
.duet/run.lock        运行互斥锁（仅引擎运行期间持有）
.duet/rounds/         每轮报告与发出消息：R00-verifier-tests.md / .in.md（多阶段带 P<k>- 前缀）…
.duet/transcript.md   完整往来记录
.duet/raw/            CLI 原始 JSON 输出（排错用）
```

## 协议（agent 之间靠这几行文字沟通）

* 实施者回复末行：`STATUS: READY` 或 `STATUS: BLOCKED`
* 验证者建测试回复末行：`TESTS: READY`
* 验证者结论末行：`VERDICT: PASS | FAIL | BLOCKED`（缺失时编排器会提醒一次，仍缺失则转人类）

## 独立性保障

* 验证者首轮被要求**不读实现代码**，只根据方案写测试，并列出接口假设。
* 测试统一放在 `tests_dir`（默认 `acceptance_tests/`）。实施者每轮前后编排器会对该目录做快照，**若被实施者改动，会在控制台告警并在转交给验证者的消息中注明**。
* 两边都被要求不读 `.duet/`（避免偷看对方原始日志）。

## 配置 `.duet/config.json`

```json
{
  "implementer": {"cli": "claude", "model": "", "args": null},
  "verifier":    {"cli": "codex",  "model": "", "args": null},
  "max_rounds": 5,
  "tests_dir": "acceptance_tests",
  "inline_limit": 12000,
  "turn_timeout_sec": 3600,
  "cli_retries": 2,
  "retry_delay_sec": 3
}
```

`args` 为 `null` 时使用内置默认权限参数：

| CLI | 默认参数 | 含义 |
|---|---|---|
| claude | `--permission-mode acceptEdits --allowedTools Bash` | 自动接受文件编辑与 shell 命令 |
| codex | `-c approval_policy="never" -c sandbox_mode="workspace-write"` | 沙箱内可写工作区，不弹审批 |
| agy | `--dangerously-skip-permissions` | 自动批准所有工具调用 |
| opencode | `--auto` | 自动批准工具调用 |
| gemini | `--yolo` | 自动批准工具调用 |

> ⚠️ 无头模式下没人点“允许”，所以 agent 必须有自动执行权限。请在 git 仓库 / 独立 worktree 中使用；想更保守可以把 `args` 改成你自己的白名单。

其它字段：

* `bin` 可指定可执行文件路径；`env` 可为该角色设置环境变量（如 `ANTHROPIC_AUTH_TOKEN`），疑似密钥的值在配置接口里会被打码，原样提交不会覆盖已保存的值。
* `inline_limit` 为报告内联转交的最大字符数，超过则只给文件路径让对方自己读。
* `cli_retries` / `retry_delay_sec`：CLI 偶发失败（限流、5xx、连接中断）时的自动重试次数与起始等待秒数（逐次递增）；认证、额度类错误不重试。

## 提示与建议

* 方案写得越像“验收标准”，验证者的测试越独立可靠；接口（模块名、函数签名、CLI 参数）最好在方案里写死。
* 两个角色用**不同厂商的模型**效果最好（偏差不相关）。
* 改提示词请在任务开始前进行（`init` 后编辑 `.duet/prompts/`）；中途修改只影响之后的转交消息，不会破坏已有会话缓存。
