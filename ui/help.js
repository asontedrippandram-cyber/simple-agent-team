(() => {
  "use strict";
  const D = window.Duet;
  const { $, el, toast } = D;

  let rendered = false;

  function makeTable(headers, rows) {
    return el("table", { className: "help-table" },
      el("thead", null, el("tr", null, ...headers.map((h) => el("th", null, h)))),
      el("tbody", null, ...rows.map((r) => el("tr", null, ...r.map((cell) => el("td", null, cell)))))
    );
  }

  function cmdBox(cmd) {
    const btn = el("button", { type: "button", className: "sm" }, "复制");
    btn.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(cmd); btn.textContent = "已复制"; setTimeout(() => { btn.textContent = "复制"; }, 1200); }
      catch (_) { toast("请手动复制命令"); }
    });
    return el("div", { className: "cmd-row" }, el("code", { className: "cmd-code" }, cmd), btn);
  }

  function makeBulletList(items) {
    return el("ul", null, ...items.map(([lead, rest]) => el("li", null, el("strong", null, lead), rest)));
  }

  const SECTIONS = [
    {
      id: "help-overview",
      toc: "1. 工作原理与核心概念",
      title: "1. 双轨同行（Tandem）是什么？双 Agent 协作原理",
      build() {
        return el("div", null,
          el("p", null, "双轨同行（Tandem）是一个零依赖的双 Agent 协作编排控制台，让「实施者」与「独立的验证者」沿着两条隔离轨道并行推进，围绕同一份方案文件自动完成“开发 → 验收 → 打回修复 → 复验通过”的闭环，并把整个过程清晰可视化。"),
          el("pre", { className: "help-flow" },
            "第 1 轮（并行）  实施者：按方案编码开发   ∥   验证者：只看方案，独立编写验收测试\n" +
            "                 实施汇报 ──────────────────▶ 验证者：运行全部验收测试，给出结论\n" +
            "                 ◀──────────── FAIL + 问题清单（自动打回）\n" +
            "第 2 轮          实施者：逐条修复 → 汇报 ────▶ 验证者：复验（含回归检查）\n" +
            "                 …… 直到 VERDICT: PASS / 达到轮次上限 / 任一方 BLOCKED（转人类处理）"
          ),
          makeBulletList([
            ["独立性保障：", "第 1 轮建测试时验证者被要求不读实现代码，只依据方案编写验收测试（默认放在 acceptance_tests/）。每轮实施者前后编排器会对测试目录做快照，若被实施者修改，会自动告警并告知验证者审查。"],
            ["高缓存命中：", "两个角色各自维持一条长期原生会话（claude --resume / codex resume / agy --conversation / opencode --session / gemini --resume），首轮发一次完整方案，后续每轮只追加一条简洁转交消息，不掺入时间戳等易变内容，协作进度中显示「缓存命中」比例。"],
            ["零侵入与一份状态：", "不装任何 hook、MCP 或插件；Web 界面与命令行共用项目内的 .duet/ 目录，并靠 .duet/run.lock 防止同一项目同时跑两个实例。"]
          ])
        );
      }
    },
    {
      id: "help-quickstart",
      toc: "2. 五步快速上手",
      title: "2. 五步快速上手（全流程无需终端）",
      build() {
        const jumpRow = el("div", { className: "banner-actions", style: "margin-top:10px" },
          el("button", { className: "primary sm", onClick: () => D.go("#/projects") }, "打开工作台"),
          el("button", { className: "sm", onClick: () => D.pid ? D.go("#/p/" + D.pid + "/plans") : D.go("#/projects") }, "编辑当前方案"),
          el("button", { className: "sm", onClick: () => D.go(D.pid ? "#/p/" + D.pid + "/settings" : "#/settings") }, "前往「设置」")
        );
        return el("div", null,
          el("ol", null,
            el("li", null, "在侧栏点加号，可新建目录或「选择已有目录」。点目录名进入下一级，选好后核对路径，再点「添加并分析」。点侧栏文件夹也能直接打开已有目录。"),
            el("li", null, "添加项目时，工作台会自动扫描本机 AI 工具。选择分析模型后，它会读取项目摘要并生成当前进度、剩余任务和验收标准。已有 PLAN.md 会保留。"),
            el("li", null, "点方案右上角的「…」可以重新分析进度。点文件名可以切换、新建或导入 Markdown。点「编辑」修改内容，用 ⌘/Ctrl + S 保存。宽屏上点「展开」后可以边写边看预览。"),
            el("li", null, "左侧方案自动跟随执行进度。绿色勾表示原有完成项或验证已通过，「待验收」暂不计入完成数。无法定位到具体条目时会高亮当前阶段。"),
            el("li", null, "滚动方案可暂停跟随，点「定位当前」回到执行位置。进度保存在任务记录中，方案原文保持不变。"),
            el("li", null, "点方案底部的阶段数查看大纲和体检建议。点「协作进度」里的阶段可以直接定位到方案正文。"),
            el("li", null, "点「启动任务」或「新任务」，确认当前方案的角色、模型和权限，再设置轮次和暂停策略，查看预检结果。点「继续任务」会沿用原任务启动时的方案。"),
            el("li", null, "运行时「实时动态」按时间展示工具调用、转交和执行结果，可按角色筛选。点角色旁的「日志」检查原始输出，或在「时间线」打开报告和改动。")
          ),
          el("div", { className: "help-tip" }, "提示：方案正被运行中的任务使用时会自动锁定为只读，避免误改产生困惑（已发给 agent 的消息不会因改文件而改变）。需要调整方案请新建方案或发起新任务。"),
          el("p", null, "进程号来自工作台启动的本地 AI 工具。超过一分钟没有新的标准输出时，卡片会提示静默时长。有的工具只在执行结束时输出结果，静默期间仍可能正常运行。"),
          el("p", null, "点顶部项目名旁的箭头，选择「删除项目」。默认只从列表移除。勾选「同步删除原项目工程」并确认后，整个工程目录会移到系统废纸篓。"),
          el("p", null, "在侧栏底部选择「双燕逐星」或「经典暖色」，再选择跟随系统、浅色或深色。更换外观时，未保存的方案和输入内容会保留。"),
          jumpRow
        );
      }
    },
    {
      id: "help-stages",
      toc: "3. 多阶段方案写法",
      title: "3. 多阶段方案与阶段门禁写法规范",
      build() {
        return el("div", null,
          el("p", null, "对于较复杂的任务，可以在一份方案里用二级标题划分多个阶段。当方案中识别到 2 个及以上阶段标题时，双轨同行（Tandem）会自动启用「阶段门禁」：每个阶段必须经验证者给出 PASS，才会进入下一阶段，且后续阶段会要求验证者重跑此前阶段的测试以防回归。"),
          el("h4", null, "标题识别规则"),
          makeBulletList([
            ["支持的格式：", "行首必须是二级标题 ##，后跟「阶段 N」「Phase N」或「Stage N」（不区分大小写，可用 ：、:、.、-、— 分隔标题，例如 ## 阶段 1：表达式解析、## Stage 2: Compute）。"],
            ["阶段正文范围：", "从该阶段标题行开始，到下一个任意二级标题（## ...）之前结束。三级及更低级标题（### / ####）属于阶段正文；通用背景和全局约定请写在第一个阶段之前，非阶段结尾（如 ## 不在范围内）会自动截断最后一个阶段。"],
            ["少于 2 个阶段标题：", "自动按普通单阶段方案运行，不带 P<k>- 文件前缀。"]
          ]),
          el("pre", { className: "help-flow" },
            "# 方案：示例工具\n\n" +
            "## 0. 通用约定（写在阶段 1 之前）\n" +
            "- 语言与目录约定、运行测试命令：python3 -m unittest\n\n" +
            "## 阶段 1：核心解析\n" +
            "### 1-A 接口与边界条件\n" +
            "只在本阶段实现解析与匹配……\n\n" +
            "## 阶段 2：计算与命令行\n" +
            "在阶段 1 基础上实现计算与 CLI，且不得破坏阶段 1 行为……\n\n" +
            "## 不在范围内\n" +
            "明确排除的扩展需求……"
          ),
          el("div", { className: "help-tip" }, "缓存友好：阶段 1 会把完整方案发给双方并声明“只做阶段 1”；进入阶段 2、3 时，编排器不会重开会话，也不重发完整方案，而是在原会话里追加一条「阶段 k 开始」消息，只附上该阶段正文。轮次上限按每个阶段分别计算。")
        );
      }
    },
    {
      id: "help-console",
      toc: "4. 协作状态与操作",
      title: "4. 在工作台查看进度和处理任务",
      build() {
        return el("div", null,
          el("h4", null, "协作进度与下一步操作"),
          makeTable(
            ["状态", "含义", "主操作与建议做法"],
            [
              ["空闲 (idle)", "当前项目尚无进行中的任务", "选择或新建方案，再点「启动任务」。"],
              ["运行中 (running)", "实施者或验证者正在执行（首轮为并行）", "在协作进度的输入框直接输入补充说明（回车提交），将排队附加到下一条待发消息；已排队的说明显示为标签，点 × 可在发出前撤回。"],
              ["等待确认 (waiting)", "在转交前或阶段切换处暂停", "可展开预览即将发出的完整消息（并行首轮可切换查看实施者与验证者各自消息）。可以先填写补充说明，再点「放行」或「进入阶段」。"],
              ["受阻 (blocked)", "某角色上报了 BLOCKED，需要人类决策", "横幅直接内联显示该报告最后 20 行；在下方填写回复并点「回复并继续」（或 ⌘/Ctrl+Enter），消息会以【人类回复】发给对应角色。"],
              ["已停止 (stopped)", "任务被立即停止或上次中途退出", "保留原阶段、轮次和待发消息。可先「查看待发消息」，再点「继续任务」从断点重发同一条消息，或点「新任务」。"],
              ["达到上限 (max_rounds)", "本阶段已用完设定的轮次上限仍未 PASS", "不会跳过当前阶段。点「再给 2 轮」或「自定义轮数」继续修复。"],
              ["出错 (error)", "CLI 报错退出或单轮超时", "横幅常驻显示错误信息与原始日志最后 30 行。点「查看完整日志」排错，修复或调整设置后点「重试」。"],
              ["已完成 (done)", "全部阶段验证通过（VERDICT: PASS）", "汇总各阶段轮数与缓存命中率；可点「查看改动」审阅代码 diff、运行已配置的检查命令，或在底部直接向任一角色追问。"]
            ]
          ),
          el("h4", null, "三档暂停策略与停止方式"),
          makeBulletList([
            ["从不暂停：", "一路自动跑到 PASS、达到轮次上限或 BLOCKED，适合信任度高或无人值守的场景。"],
            ["仅阶段切换时（推荐用于多阶段）：", "每个阶段内部全自动打回修复，只在上一阶段 PASS、即将进入下一阶段前停下，展示阶段回顾卡供你把关或插话。"],
            ["每次转交前暂停：", "每次把汇报交给对方之前都停下确认，适合前期精细把控方向。"],
            ["本轮后暂停 vs 立即停止：", "运行中建议优先使用「本轮后暂停」（等当前这一轮自然写完报告再停）；「停止」会立即终止整个子进程组，不会生成本轮报告，但 agent 原生会话里可能留有半轮上下文，恢复时会重发同一条待发消息（文件名自动带 -2 后缀）。"]
          ]),
          el("h4", null, "右侧抽屉 5 个标签页"),
          makeTable(
            ["标签页", "内容与用途"],
            [
              ["回复", "该轮 agent 返回的完整 Markdown 报告（.duet/rounds/<label>.md），支持表格与嵌套列表并做 HTML 安全转义防 XSS。"],
              ["发送", "本轮实际发给 CLI 标准输入的完整消息（.duet/rounds/<label>.in.md），可核对是否附带了人类补充说明。"],
              ["改动", "基于独立临时 git 索引计算的本轮或整次任务的文件变更与带行号统一 diff（单文件最多展示 2000 行），绝不修改你的分支、暂存区或 stash。"],
              ["会话", "按时间顺序展示实施者或验证者的全部往来对话气泡；任务空闲且已有会话时，可直接在底部追问（say，不推进主流程、完成后自动刷新），替代去终端 resume。"],
              ["日志", "查看角色最近一次 CLI 调用的结构化摘要或原始 JSON 流与 stderr（最多 400 行），可勾选「只看错误行」快速定位失败原因。"]
            ]
          ),
          el("div", { className: "help-tip" }, "快捷键：底部追问框与横幅回复框按 ⌘/Ctrl + Enter 发送，单独按 Enter 换行；方案编辑器按 ⌘/Ctrl + S 保存；按 Esc 或点击遮罩可关闭右侧抽屉。")
        );
      }
    },
    {
      id: "help-settings",
      toc: "5. 设置、提示词与检查命令",
      title: "5. 设置、提示词、检查命令与服务管理",
      build() {
        return el("div", null,
          makeBulletList([
            ["项目设置（写入 .duet/config.json）：", "自动检测本机已安装的 CLI Agent（支持 claude / codex / agy / opencode / gemini），并动态读取各 Agent 的系统配置与 CLI 模型清单（如 ~/.claude/settings.json 的 Magpie modelPicker、~/.codex/config.toml 与 models_cache.json、agy models、opencode models）。同时支持自定义模型名、可执行文件路径（bin）、角色级环境变量覆写、权限档位、轮次上限、单轮超时与测试目录。运行中修改会在下一次调用生效；若更换已有会话的 CLI，需发起「新任务」。"],
            ["权限档位说明：", "「标准（推荐）」使用内置默认无头权限（claude 自动接受编辑与 Bash；codex 工作区可写沙箱且不弹审批）；「完全放开」会跳过全部安全审批，仅建议在独立 git 仓库/沙箱中使用；「自定义」可手动填写 CLI 参数数组。"],
            ["提示词模板：", "可在线编辑 6 个内置模板（implementer.md、verifier.md、to_implementer.md、to_verifier.md、stage_implementer.md、stage_verifier.md）并随时「恢复默认」。任务进行中修改仅影响后续转交和阶段消息，不会破坏已有缓存。"],
            ["检查命令（人类独立验收）：", "在「设置 → 检查命令」中预先保存命令（例如课题的裁判测试 python3 -m unittest discover -s ...）。之后可在阶段回顾卡或完成横幅一键运行，输出实时流式显示在时间线「人类检查」卡片中，且绝不会发送给 agent（保持评估独立性）。接口不接受未保存的任意命令，单条超时 10 分钟。"],
            ["全局设置与停止服务：", "在「设置 → 全局设置」可查看本机动态检测到的所有 Agent 及其系统配置模型数量（支持一键「重新检测」），配置允许打开/新建项目的根目录列表（默认 ~/workspaces）、默认角色组合、按需额外追加自定义模型 ID、桌面系统通知开关，以及「停止服务」按钮（确认后会终止所有正在运行的项目任务并关闭本地服务）。"]
          ])
        );
      }
    },
    {
      id: "help-cli-faq",
      toc: "6. 协议、CLI 与常见问题",
      title: "6. 协议约定、命令行速查与常见问题",
      build() {
        return el("div", null,
          el("h4", null, "Agent 通信协议（末行关键字）"),
          makeBulletList([
            ["实施者汇报末行：", "STATUS: READY（可交验证者）或 STATUS: BLOCKED（需人类介入）。"],
            ["验证者建测试末行：", "TESTS: READY（缺失时时间线会给出黄色警告）。"],
            ["验证者结论末行：", "VERDICT: PASS（通过当前阶段且无回归）、VERDICT: FAIL（打回修复）或 VERDICT: BLOCKED（转人类）。若缺失结论行，编排器会自动提醒一次，仍缺失则转人类处理。"]
          ]),
          el("h4", null, "常用命令行对照（兼容 duet.py 入口）"),
          cmdBox("python3 tandem.py install-launcher"),
          cmdBox("python3 tandem.py serve --home"),
          cmdBox("python3 tandem.py -C /path/to/project serve"),
          cmdBox("python3 tandem.py -C /path/to/project run PLAN.md --rounds 5 --pause-at-stage"),
          cmdBox("python3 tandem.py -C /path/to/project status"),
          el("h4", null, "常见问题排查"),
          makeTable(
            ["现象", "原因与解决方法"],
            [
              ["启动向导里某个 CLI 置灰显示「未安装」", "本机 PATH 中找不到对应命令，或需要指定绝对路径。请先在终端安装该 CLI，或在「设置 → 项目设置」中填写可执行文件路径（bin）。"],
              ["第 1 轮直接报认证/登录错误", "CLI 尚未在本机登录。请在终端先执行一次对应 CLI 完成登录，然后在「规则与预检」点「连通性测试」确认返回正常。"],
              ["提示「已有运行实例（409）」", "同一项目同一时刻只允许一个引擎在跑（CLI 或 Web 互斥，锁文件位于 .duet/run.lock）。等待另一实例结束即可；若旧进程异常崩溃，系统会自动识别失效 PID 并接管。不同项目可以同时运行。"],
              ["改动标签页显示「不可用（非 git 仓库）」", "该项目目录尚未初始化 git。去「项目」视图或启动向导预检中点「初始化 git」即可开启改动追踪。"],
              ["如何让工作台发现新装的 AI 工具？", "在「设置 → 全局设置 → 项目分析模型」打开模型配置，工作台会自动扫描。也可点「重新扫描」。只安装了桌面应用时，请检查是否另有命令行工具需要安装。ZCode 和 DeepSeek Harness 沿用工具内的模型配置。"],
              ["为什么新方案与「继续任务」的内容不同？", "继续任务沿用启动时的方案。要使用 AI 根据当前进度生成的方案，请点「新任务」。AI 分析使用项目摘要，未执行实际验收，请复核相关证据。"],
              ["方案列表里看不到 README.md 或某个 .md", "工作台默认展示 AI 生成的方案。也会按名称和标题查找根目录及 docs、plans、文档等目录中的 Markdown 文件。在方案菜单点「重新匹配项目方案」可恢复自动选择。仍未识别的文件可以点方案名后拖入。"],
              ["想切回终端直接操作原对话", "在协作进度右上角点「… → 复制终端接管命令」，把 claude --resume <id> 或 codex resume <id> 粘贴到终端即可继续同一会话。"]
            ]
          ),
          el("div", { className: "help-warn" }, "安全提醒：agent 具备本机命令与文件写入权限，双轨同行（Tandem）默认仅监听本机 127.0.0.1 并强制校验随机 token、Host 与 Origin。请勿随意用 --host 0.0.0.0 暴露到公网，并建议始终在独立的 git 仓库或 worktree 中运行任务。")
        );
      }
    }
  ];

  function render() {
    if (rendered) return;
    rendered = true;
    const toc = $("help-toc"), content = $("help-content");
    toc.textContent = "";
    content.textContent = "";

    toc.appendChild(el("strong", { style: "padding:4px 9px 8px;font-size:12.5px;color:var(--muted)" }, "使用指导目录"));
    content.appendChild(el("div", { className: "view-head", style: "max-width:860px;margin:0 auto 18px" },
      el("h2", null, "双轨同行 · Tandem 使用指导"),
      el("span", { className: "mono-sm" }, "alongside.top · 零外部依赖 · 本地离线可用")
    ));

    const tocBtns = [];
    for (const sec of SECTIONS) {
      const btn = el("button", {
        type: "button", className: "help-toc-btn",
        onClick: () => {
          const target = $(sec.id);
          if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
          tocBtns.forEach((b) => b.classList.toggle("active", b === btn));
        }
      }, sec.toc);
      tocBtns.push(btn);
      toc.appendChild(btn);

      content.appendChild(el("article", { id: sec.id, className: "help-card" },
        el("h3", null, sec.title),
        sec.build()
      ));
    }
    if (tocBtns[0]) tocBtns[0].classList.add("active");
  }

  D.help = { render };
})();
