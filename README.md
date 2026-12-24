# 双轨同行 · Tandem — 极简双 Agent 协作：实施者 × 验证者

> **alongside.top** · 两条隔离轨道并行推进，把「让两个 Agent 生成提示词、人工来回复制」交给一个零依赖的 Python 编排器（支持命令行与本地 Web 控制台）。

| 2D · [矢量](assets/tandem-logo.svg) / [平面](assets/tandem-logo-2d.jpg) | 3D · [金边珐琅](assets/tandem-logo-3d.jpg) | 3D · [月光水晶](assets/tandem-logo-3d-dark.jpg) |
| :---: | :---: | :---: |
| <img src="assets/tandem-logo-2d.jpg" width="192" alt="深蓝和蓝紫色的双燕绕着一颗金星飞行" /> | <img src="assets/tandem-logo-3d.jpg" width="192" alt="双燕逐星，金边珐琅版" /> | <img src="assets/tandem-logo-3d-dark.jpg" width="192" alt="双燕逐星，月光水晶版" /> |

**双燕逐星**。两只燕子代表实施者和验证者。它们围出的留白像一只眼睛，注视着同一颗星。[下载 3D 模型（GLB）](assets/tandem-logo.glb)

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

## AI 接手已有项目（可选）

AI 分析是可选功能。不配置也能直接添加项目并自动识别已有方案。如需启用，可在「设置 → 全局设置 → 项目分析模型」点「配置模型」或「更换模型」，再点「重新扫描」。模型配置由所有项目共用，实施者和验证者仍可各自选择工具和模型。

扫描范围包括 `PATH`、用户命令目录、常用 Node 和 Homebrew 安装目录，以及部分 macOS 应用内置的命令行工具。

| 项目分析工具 | 模型选择 |
|---|---|
| Codex、Claude Code、Antigravity、OpenCode、Gemini CLI、CodeBuddy（含 WorkBuddy 内置版） | 从本机检测到的模型中选择，或输入模型 ID |
| ZCode、DeepSeek Harness | 沿用工具内的模型配置。要切换模型，请在该工具里更改 |

同一工具的多个命令入口只显示一次。扫描不会安装软件、自动登录或提交项目内容。仅有桌面应用、缺少可调用命令行入口的工具会在「其他检测结果」中提示。检测到工具不代表账号有权访问所有列出的模型。

1. 在侧栏点加号（`+ 添加项目`），可在同一弹窗中切换「打开已有目录」（默认）或「新建空目录」。打开已有目录支持直接粘贴路径按 Enter、点击「浏览…」调用系统目录选择框或逐层浏览；若目录不在允许的根目录下，可一键将父目录加入允许的根目录并打开。
2. 如已配置 AI 分析模型，可按需勾选「添加后用 AI 分析进度并生成方案」（默认不勾选），分析过程中随时可以取消。模型结合原有计划、文档、代码和测试片段、近期 Git 提交、未提交改动以及 Tandem 阶段记录判断进度。
3. 工作台自动选中生成的方案，展示已完成事项、待核实内容、后续实施步骤和验收标准。检查后点「新建任务」打开一屏「启动确认」框，核对方案、角色、规则与自动预检结果后点「开始任务」。「继续任务」仍使用原任务开始时的方案快照。

分析使用所选 CLI 的登录与路由配置。项目摘要会发给对应模型，可能产生用量费用。请只选择允许共享的目录。程序会过滤常见密钥文件、隐藏目录、依赖目录和部分敏感行，不能保证识别全部敏感信息。分析仅抽取有限的项目内容，不会实际运行项目测试，模型对完成度的判断需要结合证据复核。

### 文件保存和重新分析

- 默认写入 `PLAN.md`。已有同名文件时，保存为 `plans/AI-PLAN.md`，重名时追加序号。原计划和手工修改过的生成文件保留。打开已有项目不会自动初始化 Git。
- 再次分析时，若项目摘要和模型设置未变会复用上次的 AI 方案。日常在侧栏切换项目不会调用模型。在方案菜单选择「AI 分析进度并生成方案」可以主动更新。
- 在任务运行期间不会重新生成方案。分析失败时可展开「详细信息」查看错误原因，并支持重试或更换模型；超时时间可在「设置 → 全局设置」中调整（默认 600 秒）。选择原有 Markdown 文件时，工作台仍可按名称和标题匹配分开的方案与验证方案。
- 命令行的 `run` 继续使用已有方案文件。Web 工作台生成的方案也能在命令行使用。

## 设计取舍：为什么轻

| | 双轨同行（Tandem）的做法 |
|---|---|
| 侵入性 | **不装任何 hook / MCP / 插件**，不改系统提示。只调用 CLI 的官方无头模式：`claude -p`、`codex exec`、`agy -p`、`opencode run`、`gemini -p` |
| 缓存命中 | 每个角色是**一条长期原生会话**（`--resume`），每轮只**追加一条**新消息；角色说明 + 方案只在首条消息发一次，之后不变；消息里不放时间戳等易变内容。每轮都会打印 `缓存命中 xx%` 供你核对 |
| 状态 | 全部是 `.duet/` 下的明文文件（完全向下兼容），可随时 Ctrl‑C，再次 `run` 从断点继续 |
| 人工介入 | 随时可以用原 CLI 打开同一条会话接管（`status` 会给出 `claude --resume <id>` / `codex resume <id>`） |

## 快速开始（Web 版，推荐）

macOS 用户可以在项目根目录直接双击 `start.command`。如果服务尚未运行，它会在后台启动服务并打开[工作台](http://127.0.0.1:8765/#/projects)；**如果服务已在运行，会直接打开工作台页面，不会打断正在运行的任务**（与 `Tandem.command` 行为一致）。关闭终端或网页后，服务仍会运行。

需要重启服务时，请双击 `restart.command`（或执行 `python3 -B -m duet_core.launcher restart`）：若存在运行中、等待确认或受阻的任务，脚本会先列出项目和状态并要求输入 `y` 确认；非交互终端下会自动拒绝以防误杀任务。

双击 `stop.command` 即可停止服务（停止前会列出当前运行中的项目，并一并停止对应任务）。以上脚本只管理当前安装和数据目录的多项目控制台。请通过本地服务访问网页，直接打开 `ui/index.html` 无法加载完整界面。

也可以在终端安装桌面启动器，之后就能在浏览器里建项目、写方案、配置角色、预检、运行、审阅改动和回看历史。

```bash
# 1. 安装桌面启动器（只需执行一次）
python3 /path/to/tandem.py install-launcher

# 2. 以后直接双击 ~/Applications/Tandem.command（macOS）或应用菜单中的「双轨同行 (Tandem)」（Linux）
```

也可以直接用命令行启动 Web 服务或跑命令行版（旧入口 `duet.py` 保持完整兼容）：

```bash
python3 /path/to/tandem.py serve --home              # 打开多项目 Web 控制台（#/projects）
python3 /path/to/tandem.py -C your-project serve     # 直接打开指定项目的工作台
python3 /path/to/tandem.py run PLAN.md               # 命令行版：实施者=claude，验证者=codex，最多 5 轮
```

常用命令：

```bash
tandem.py run PLAN.md --impl codex --verify claude   # 互换角色；可带模型：--impl codex:gpt-5
tandem.py run PLAN.md --rounds 8 --pause             # 每次转交前暂停：回车继续 / 输入文字追加说明 / q 退出
tandem.py run PLAN.md --pause-at-stage               # 仅在阶段切换处暂停（适合多阶段方案）
tandem.py run                                        # 新任务自动匹配，已有任务从断点继续
tandem.py run docs/实施计划.md --verification-plan docs/验证计划.md  # 手动指定两份文件
tandem.py run --rounds 8                             # 达到上限后再给几轮
tandem.py run --note "接口以 docs/api.md 为准"        # 受阻时=给对方的回复；否则附加到下一条待发消息（@file 读文件）
tandem.py say verifier "为什么第 3 条判失败？"         # 直接问某个角色（不推进流程）
tandem.py status                                     # 进度、各角色 token 与缓存命中率、会话 ID
tandem.py run PLAN.md --fresh                        # 归档旧记录，重新开始
tandem.py init                                       # 生成 .duet/config.json 和可编辑的提示词副本
tandem.py install-launcher [--dir ...] [--port 8765] # 生成可双击桌面启动器
tandem.py serve [--home] [--port 8765] [--no-open]   # 启动本地 Web 界面（--port 0 为随机端口）
```

## 本地 Web 界面（零外部依赖）

* **界面皮肤**。在侧栏底部选择「双燕逐星」（默认）或「经典暖色」。两套皮肤都可以跟随系统或固定为浅色、深色。偏好保存在当前浏览器中，同一地址的标签页同步生效。窄屏下点击左上角的菜单按钮展开侧栏。
* **工作台**。从侧栏切换项目，点「+ 添加项目」在同一弹窗内切换「打开已有目录」（支持粘贴路径、系统「浏览…」选择框、一键加入允许根目录、逐层浏览）或「新建空目录」。首页会记住上次查看的项目。点项目名称旁的箭头查看路径、初始化 Git 或删除项目。
* **删除项目**。在顶部项目菜单选择「删除项目」，也可以点侧栏项目旁的垃圾桶。默认只从工作台移除，所有文件留在原处。勾选「同步删除原项目工程」并确认后，整个目录（含未提交改动、Git 记录和本地方案）会移到系统废纸篓。仅支持允许的根目录下的工程，根目录本身、工具和数据目录以及包含其他登记项目的目录受到保护。若系统废纸篓不可用，操作会停止并保留项目记录。
* **方案**。点文件名切换、新建或导入 Markdown 方案。点「编辑」直接修改（支持「取消」安全退出），宽屏下点「展开」可以分栏预览。点底部阶段数查看大纲和体检建议。运行中的方案只读，切换项目或方案时会提醒未保存的修改。
* **协作进度与启动确认**。点「新建任务」弹出单屏「启动确认」框，集中核对方案、角色（与顶栏「调整角色」和项目设置共用同一组件）、轮次与暂停策略，自动并行执行环境预检和连通性测试后点「开始任务」。等待确认时可点「确认发送」或「进入阶段 N」；点阶段可定位到方案正文。「继续任务」使用开始时的方案版本。在「时间线」打开详情抽屉查看回复、发送、改动、会话与原始日志。
* **方案进度**。左栏根据实际执行记录自动高亮当前阶段和条目。实施者提交的条目显示「待验收」，验证者确认后打绿勾，通过整个阶段时勾选该阶段剩余条目。完成比例四舍五入计算，包含原有勾选和「已完成」列表。缺少清单的阶段按阶段数统计。手动滚动可暂停跟随，点「定位当前」恢复。标记只显示在预览里，原始 Markdown 保持不变。
* **动态与实况**。运行时默认显示两个角色的任务、用时、最近一次工具操作和本地进程号；点击角色卡或「实况」按钮打开该角色的实况窗口查看实时回显，也可从实况窗口顶栏或详情抽屉的「原始日志」标签查看 CLI 原始输出。工作台每两秒采样一次子进程及其标准输出时间，采样不写入项目历史。
* **查看过程**。「动态」列表按时间倒序展示最近 350 条记录，可按角色筛选。工具详情和命令退出码取决于各 CLI 实际上报的事件。由其他终端启动的任务仅同步事件。当前运行时间从最近一次开始或续跑计算，含等待人工确认的时间。
* **历史记录与设置**：历史记录同时显示当前已结束但未归档的任务与已归档记录（支持一键「归档任务」与只读回看）；设置页包含项目配置（含检查命令一键运行，结果不进入 agent 上下文；含 CLI 自动重试配置）、提示词编辑与恢复默认、全局设置（含 AI 分析超时设置、一键重启服务与停止服务）。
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

本地 Web 验收环境配置与产物保留规则见 [docs/DEV.md](docs/DEV.md)。

## 文件

```
tandem.py             双轨同行（Tandem）主命令行入口
duet.py               兼容命令行入口（`import duet` 与既有脚本仍然有效）
duet_projects.py      项目层的兼容入口（`import duet_projects as dp` 仍然有效）
duet_core/            实现包：common 常量 / locking 运行锁 / adapters 各 CLI 适配器 / state 配置与状态 /
                      gitops 改动快照 / events 事件总线 / engine 协作流程 / cli 子命令
duet_core/projects/   项目注册表、环境探测、方案管理、配置与提示词、日志与历史读取
duet_server.py        多项目本地 HTTP/SSE 服务、Controller、WebInteraction 与检查命令执行
ui/                   工作台、历史、设置和帮助，布局样式位于 workspace.css，外观设置和皮肤位于 appearance.js 和 appearance.css
assets/               双轨同行 · Tandem 标志（SVG、平面图、浅色与深色渲染图、GLB 模型）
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
