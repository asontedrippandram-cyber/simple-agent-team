(() => {
  "use strict";
  const D = window.Duet;
  const { $, el, api, setMarkdown, toast, fmtK, fmtHit, fmtClock, CN, STATUS_TEXT } = D;
  const TITLE_PREFIX = { waiting: "⏸ ", blocked: "⛔ ", done: "✅ ", max_rounds: "⏹ ", error: "✖ " };

  let state = null, seenSeq = 0, initialSeq = 0, es = null, refreshTimer = null;
  let pauseRequested = false, selectedLabel = null, drawerTab = "report", drawerRole = "implementer";
  let pendingData = null, pendingExpanded = false, activeCheckBuf = {};
  // 横幅每次重绘都会重建输入框，用草稿变量保住正在输入的内容
  let gateDraft = "", replyDraft = "";
  const cards = new Map(), notices = [], checkCards = new Map();
  const activeStart = { implementer: null, verifier: null }, expandedStages = new Set();

  function notifyStatus(st, detail) {
    if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
    try { new Notification("duet · " + (STATUS_TEXT[st] || st), { body: detail || "" }); } catch (_) {}
  }

  function shortStageTitle(title, num) {
    const cleaned = String(title || "").replace(/^(?:阶段|phase|stage)\s*\d+\s*[:：.、\-—]?\s*/i, "").trim();
    return num + (cleaned ? " " + (cleaned.length > 14 ? cleaned.slice(0, 14) + "…" : cleaned) : "");
  }

  function renderStages() {
    const bar = $("stages"), stages = (state && state.stages) || [];
    bar.textContent = "";
    if (stages.length < 2) { bar.hidden = true; return; }
    bar.hidden = false;
    bar.appendChild(el("span", { className: "stages-label" }, "阶段"));
    const cur = Number((state && state.stage) || 1);
    const passed = new Set(((state && state.stage_log) || []).map((x) => Number(x.stage)));
    const allDone = state && state.status === "done";
    stages.forEach((title, idx) => {
      const n = idx + 1;
      const st = (allDone || passed.has(n) || n < cur) ? "passed" : (n === cur ? "current" : "todo");
      const icon = st === "passed" ? "✔ " : (st === "current" ? "● " : "○ ");
      if (idx > 0) bar.appendChild(el("span", { className: "stage-arrow" }, "──"));
      bar.appendChild(el("span", { className: "stage-step", "data-stage": n, "data-state": st, title }, icon + shortStageTitle(title, n)));
    });
  }

  function renderHeader() {
    if (!state) return;
    const st = state.status || "idle";
    $("project-name").textContent = state.project_name || "未选择项目";
    $("project-name").title = state.workdir || "";
    $("nav-project-hint").textContent = state.project_name || "未选择项目";
    const planBase = state.plan ? state.plan.split("/").pop() : "未选择方案";
    $("plan-name").textContent = planBase;
    const impl = (state.agents && state.agents.implementer) || { cli: "claude", model: "" };
    const ver = (state.agents && state.agents.verifier) || { cli: "codex", model: "" };
    const fmtAg = (a) => a.model ? a.cli + ":" + a.model : a.cli;
    $("agents-pair").textContent = fmtAg(impl) + " → " + fmtAg(ver);
    $("live-title-implementer").textContent = "实时 · 实施者 (" + fmtAg(impl) + ")";
    $("live-title-verifier").textContent = "实时 · 验证者 (" + fmtAg(ver) + ")";
    const stages = state.stages || [];
    $("round").textContent = stages.length >= 2
      ? ("阶段 " + (state.stage || 1) + "/" + stages.length + " · 本阶段第 " + (state.round || 0) + "/" + (state.max_rounds || 5) + " 轮")
      : ("第 " + (state.round || 0) + "/" + (state.max_rounds || 5) + " 轮");

    $("status").setAttribute("data-status", st);
    $("status-text").textContent = STATUS_TEXT[st] || st;
    document.title = (TITLE_PREFIX[st] || "") + "duet" + (state.project_name ? " · " + state.project_name : "");
    const u = state.usage || {};
    $("cache-summary").textContent = "缓存命中 实施 " + fmtHit(u.implementer) + " · 验证 " + fmtHit(u.verifier);
    renderStages();

    const extLocked = Boolean(state.lock && !state.running);
    const sayRunning = Boolean(state.running && !["running", "waiting", "blocked"].includes(st));
    $("btn-start").disabled = extLocked || sayRunning || !["idle", "stopped", "error", "max_rounds", "done"].includes(st);
    $("btn-continue").disabled = extLocked || sayRunning || !["waiting", "stopped", "error", "max_rounds"].includes(st);
    $("btn-pause").disabled = extLocked || sayRunning || st !== "running";
    $("btn-stop").disabled = extLocked || (!sayRunning && !["running", "waiting", "blocked"].includes(st));
    $("btn-reset").disabled = extLocked || sayRunning || !["idle", "stopped", "error", "max_rounds", "done"].includes(st);
    $("btn-takeover").disabled = !(state.resume_cmds && Object.keys(state.resume_cmds).length > 0);

    // Footer composer mode (§4.3 & U12)
    const comp = $("composer"), sendBtn = $("composer-send"), roleSel = $("say-role");
    let mode = "disabled", ph = "当前不可输入", lbl = "发送";
    if (!extLocked && !sayRunning) {
      if (st === "running") { mode = "note"; ph = "附加到下一条待发消息…"; lbl = "附加"; }
      else if (st === "waiting") { mode = "gate"; ph = "附加补充说明（可选）…"; lbl = "附带放行"; }
      else if (st === "blocked") { mode = "reply"; ph = "回复" + (CN[state.blocked_role] || "受阻角色") + "…"; lbl = "回复"; }
      else if (["stopped", "error", "max_rounds", "done"].includes(st)) { mode = "say"; ph = "直接向某个角色提问（不改变当前流程）…"; lbl = "发送"; }
    }
    comp.setAttribute("data-mode", mode);
    comp.placeholder = ph;
    sendBtn.textContent = lbl;
    roleSel.hidden = mode !== "say";
    if (mode === "say") {
      const sess = state.sessions || {};
      let any = false;
      for (const opt of roleSel.options) { opt.disabled = !sess[opt.value]; if (!opt.disabled) any = true; }
      if (any && roleSel.options[roleSel.selectedIndex].disabled) {
        for (let i = 0; i < roleSel.options.length; i++) if (!roleSel.options[i].disabled) { roleSel.selectedIndex = i; break; }
      }
      comp.disabled = sendBtn.disabled = !any;
      if (!any) comp.placeholder = "尚无可用会话";
    } else {
      comp.disabled = sendBtn.disabled = (mode === "disabled");
    }
  }

  async function refreshPending() {
    if (!state) return;
    try { pendingData = await api("GET", D.apiBase() + "/pending"); } catch (_) { pendingData = null; }
  }

  function renderNextBanner() {
    const box = $("next-banner");
    if (!state) { box.textContent = ""; return; }
    const st = state.status || "idle";
    if (st !== "waiting") gateDraft = "";
    if (st !== "blocked") replyDraft = "";
    box.setAttribute("data-status", st);
    box.textContent = "";

    const extLocked = Boolean(state.lock && !state.running);
    if (extLocked) {
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "外部实例运行中（" + state.lock.mode + ", pid=" + state.lock.pid + "）"),
        el("button", { className: "primary", onClick: () => loadRunView() }, "刷新状态")
      ));
      return;
    }

    const checks = state.checks || [];
    const runCheckBtn = (c) => el("button", {
      className: "sm", disabled: Boolean(state.check_running),
      onClick: async () => {
        try { await api("POST", D.apiBase() + "/checks/" + encodeURIComponent(c.name) + "/run", {}); toast("开始检查：" + c.name); }
        catch (e) { toast(e.message); }
      }
    }, "检查 · " + c.name);

    if (st === "idle") {
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "还没有任务"),
        el("div", { className: "banner-actions" },
          el("button", { onClick: () => D.go("#/p/" + D.pid + "/plans") }, "去写方案"),
          el("button", { className: "primary", onClick: () => D.openWizard() }, "新任务")
        )
      ));
    } else if (st === "running") {
      const runningRoles = ["implementer", "verifier"].filter((r) => activeStart[r]).map((r) => CN[r]).join(" ∥ ") || "引擎";
      const noteText = pauseRequested ? "（已请求本轮后暂停）" : "";
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "● " + runningRoles + " 处理中…" + noteText),
        el("div", { className: "banner-actions" },
          el("button", { className: "primary sm", onClick: () => $("composer").focus() }, "附加说明")
        )
      ));
      const qnotes = state.queued_notes || [];
      if (qnotes.length) {
        const list = el("div", { className: "queued-list" }, el("span", { className: "mono-sm" }, "将附加到下一条消息："));
        qnotes.forEach((txt, idx) => {
          list.appendChild(el("span", { className: "queued-chip" },
            txt.length > 40 ? txt.slice(0, 40) + "…" : txt,
            el("button", { title: "撤回", onClick: async () => {
              try { await api("DELETE", D.apiBase() + "/notes/" + idx); await refreshStateOnly(); toast("已撤回"); }
              catch (e) { toast(e.message); }
            } }, "×")
          ));
        });
        box.appendChild(list);
      }
    } else if (st === "waiting") {
      const w = state.waiting || {};
      const isSwitch = Boolean(w.stage_switch && w.prev_stage);
      const title = isSwitch
        ? ("阶段回顾：第 " + w.prev_stage.stage + " 阶段「" + w.prev_stage.title + "」已通过（" + w.prev_stage.rounds + " 轮）")
        : ("⏸ " + (w.desc || "等待确认放行"));
      const noteInput = el("input", { type: "text", placeholder: "附加补充说明（可选）…", value: gateDraft, onInput: (e) => { gateDraft = e.target.value; } });
      const primaryLabel = isSwitch ? ("进入阶段 " + (state.stage || 2)) : "放行";
      const acts = el("div", { className: "banner-actions" });
      if (isSwitch && w.prev_stage.report) {
        const repFile = w.prev_stage.report.split("/").pop();
        const repLbl = repFile.replace(/\.md$/, "");
        acts.appendChild(el("button", { className: "sm", onClick: () => openDrawerTab({ label: repLbl, role: "verifier", report: repFile, sent: repLbl + ".in.md" }, "report") }, "查看结论"));
        acts.appendChild(el("button", { className: "sm", onClick: () => openDrawerTab({ label: "all", role: "implementer" }, "changes") }, "查看改动"));
        for (const c of checks) acts.appendChild(runCheckBtn(c));
      }
      acts.appendChild(el("button", { className: "sm danger", onClick: doStop }, "停止"));
      acts.appendChild(el("button", { onClick: async () => {
        const txt = noteInput.value.trim();
        if (!txt) { toast("请先输入补充说明"); noteInput.focus(); return; }
        await doContinue({ note: txt });
      } }, "附加说明并放行"));
      acts.appendChild(el("button", { className: "primary", onClick: () => doContinue({}) }, primaryLabel));
      box.appendChild(el("div", { className: "banner-row" }, el("span", { className: "banner-title" }, title), acts));

      const pmsg = (pendingData && pendingData.msg) || "";
      if (pmsg) {
        const pre = el("pre", { className: "banner-pre" + (pendingExpanded ? "" : " collapsed") }, pmsg);
        const toggle = el("button", { className: "sm", onClick: () => { pendingExpanded = !pendingExpanded; renderNextBanner(); } },
          pendingExpanded ? "收起待发消息" : "展开待发消息");
        box.appendChild(el("div", { className: "banner-row" }, el("span", { className: "mono-sm" }, "待发消息预览："), toggle));
        box.appendChild(pre);
      }
      box.appendChild(el("div", { className: "banner-inline" }, el("span", { className: "mono-sm" }, "附加说明："), noteInput));
    } else if (st === "blocked") {
      const who = CN[state.blocked_role] || "角色";
      const replyInput = el("textarea", { rows: "2", placeholder: "输入给" + who + "的回复…", value: replyDraft, onInput: (e) => { replyDraft = e.target.value; } });
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "⛔ " + who + "受阻，需要人类回复"),
        el("div", { className: "banner-actions" },
          el("button", { className: "sm", onClick: () => openDrawerTab({ label: "session", role: state.blocked_role || "implementer" }, "session") }, "查看完整报告"),
          el("button", { className: "sm danger", onClick: doStop }, "停止"),
          el("button", { className: "primary", onClick: async () => {
            const txt = replyInput.value.trim();
            if (!txt) { toast("请输入回复内容"); replyInput.focus(); return; }
            try { await api("POST", D.apiBase() + "/reply", { text: txt }); toast("已发送回复"); await refreshStateOnly(); }
            catch (e) { toast(e.message); }
          } }, "回复并继续")
        )
      ));
      if (state.blocked_tail) box.appendChild(el("pre", { className: "banner-pre" }, state.blocked_tail));
      box.appendChild(el("div", { className: "banner-inline" }, replyInput));
    } else if (st === "stopped") {
      const to = state.pending ? ("待发给 " + (CN[state.pending.role] || state.pending.role)) : "启动阶段";
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "⏸ 已停止于 阶段 " + (state.stage || 1) + " · 第 " + (state.round || 0) + " 轮 · " + to),
        el("div", { className: "banner-actions" },
          el("button", { className: "sm", onClick: async () => { await refreshPending(); pendingExpanded = true; renderNextBanner(); } }, "查看待发消息"),
          el("button", { onClick: () => D.openWizard() }, "新任务"),
          el("button", { className: "primary", onClick: () => doContinue({}) }, "继续")
        )
      ));
      if (pendingExpanded && pendingData && pendingData.msg) box.appendChild(el("pre", { className: "banner-pre" }, pendingData.msg));
    } else if (st === "max_rounds") {
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "⏹ 阶段 " + (state.stage || 1) + " 已用完 " + (state.max_rounds || 5) + " 轮，仍未通过"),
        el("div", { className: "banner-actions" },
          el("button", { onClick: () => { $("dlg-add-rounds").value = "2"; $("rounds-dialog").showModal(); } }, "自定义轮数"),
          el("button", { onClick: () => D.openWizard() }, "新任务"),
          el("button", { className: "primary", onClick: () => doContinue({ rounds: (state.max_rounds || 5) + 2 }) }, "再给 2 轮")
        )
      ));
    } else if (st === "error") {
      const errRole = (state.last_error && state.last_error.role) || "implementer";
      const errMsg = (state.last_error && state.last_error.message) || "运行出错，请查看日志";
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "✖ 出错：" + errMsg),
        el("div", { className: "banner-actions" },
          el("button", { className: "sm", onClick: () => openDrawerTab({ label: "log", role: errRole }, "log") }, "查看完整日志"),
          el("button", { className: "sm", onClick: () => D.go("#/p/" + D.pid + "/settings") }, "修改角色设置"),
          el("button", { className: "primary", onClick: () => doContinue({}) }, "重试")
        )
      ));
      if (state.error_log_tail) box.appendChild(el("pre", { className: "banner-pre" }, state.error_log_tail));
    } else if (st === "done") {
      const u = state.usage || {};
      const stageTxt = (state.stage_log && state.stage_log.length)
        ? state.stage_log.map((x) => "阶段" + x.stage + ":" + x.rounds + "轮").join(" · ")
        : ("共 " + (state.round || 0) + " 轮");
      const acts = el("div", { className: "banner-actions" });
      for (const c of checks) acts.appendChild(runCheckBtn(c));
      acts.appendChild(el("button", { onClick: () => D.go("#/p/" + D.pid + "/history") }, "历史"));
      acts.appendChild(el("button", { onClick: () => D.openWizard() }, "新任务"));
      acts.appendChild(el("button", { className: "primary", onClick: () => openDrawerTab({ label: "all", role: "implementer" }, "changes") }, "查看改动"));
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "✅ 验证通过 · " + stageTxt + " · 缓存命中 实施 " + fmtHit(u.implementer) + " / 验证 " + fmtHit(u.verifier)),
        acts
      ));
    }
    // 续跑一律使用任务开始时冻结的方案；方案文件在此之后被改过时明确告知
    if (state.plan_edited && ["stopped", "error", "max_rounds", "blocked"].includes(st)) {
      box.appendChild(el("div", { className: "event-note warning" }, "⚠ 方案文件在任务开始后被修改。「继续」使用的是任务开始时的方案版本；想按新方案执行请新建任务。"));
    }
  }

  function cardTitle(c) {
    if (c.kind === "tests" || (c.label && c.label.includes("verifier-tests"))) return "建测试";
    if (c.kind === "say" || (c.label && c.label.includes("-say"))) return "对话 · " + (CN[c.role] || c.role);
    return c.role === "implementer" ? "实施汇报" : "验证";
  }

  function inferCard(fname) {
    const label = fname.replace(/\.md$/, "");
    const m = label.match(/^(?:P(\d+)-)?R(\d+)-(implementer|verifier)(?:-(.+))?$/);
    const kind = label.includes("verifier-tests") ? "tests" : (label.includes("-say") ? "say" : "handoff");
    return { label, stage: m && m[1] ? Number(m[1]) : 1, role: m ? m[3] : "implementer", round: m ? Number(m[2]) : 1, kind, state: "done", report: fname, sent: label + ".in.md" };
  }

  function buildRoundGroups(list, onCardClick) {
    const out = [], groups = new Map();
    for (const c of list) {
      const r = c.round > 0 ? c.round : 1;
      if (!groups.has(r)) groups.set(r, []);
      groups.get(r).push(c);
    }
    for (const r of Array.from(groups.keys()).sort((a, b) => a - b)) {
      const row = el("div", { className: "cards" });
      for (const c of groups.get(r)) {
        let badgeText = "完成", badgeCls = "badge";
        if (c.state === "running") { badgeText = "运行中…"; badgeCls += " running"; }
        else if (c.state === "stopped") badgeText = "已停止";
        else if (c.verdict) { badgeText = (c.verdict === "PASS" ? "✔ " : c.verdict === "FAIL" ? "✖ " : "") + c.verdict; badgeCls += " " + c.verdict.toLowerCase(); }
        else if (c.status) { badgeText = c.status; if (c.status === "BLOCKED") badgeCls += " blocked"; }
        else if (c.kind === "tests") badgeText = "TESTS";

        const parts = [c.label];
        if (typeof c.secs === "number") parts.push(Math.round(c.secs) + "s");
        if (c.usage && c.usage.in) parts.push(fmtK(c.usage.in) + " " + fmtHit(c.usage));
        if (c.changes && c.changes.length) parts.push("改动 " + c.changes.length + " 文件");

        const attrs = {
          type: "button",
          className: "card" + (c.state === "running" ? " running" : "") + (selectedLabel === c.label ? " selected" : ""),
          "data-label": c.label,
          onClick: c.state !== "running" ? () => onCardClick(c) : null
        };
        if (c.verdict) attrs["data-verdict"] = c.verdict;
        else if (c.status) attrs["data-status"] = c.status;
        else attrs["data-status"] = c.state === "running" ? "running" : (c.kind === "tests" ? "TESTS" : "DONE");

        row.appendChild(el("button", attrs,
          el("div", { className: "card-top" }, el("span", { className: "card-title" }, cardTitle(c)), el("span", { className: badgeCls }, badgeText)),
          el("div", { className: "card-meta" }, parts.join(" · "))
        ));
      }
      out.push(el("div", { className: "round-group" }, el("div", { className: "round-header" }, "第 " + r + " 轮"), row));
    }
    return out;
  }

  function renderTimeline() {
    const root = $("timeline");
    root.textContent = "";
    const list = Array.from(cards.values());
    $("timeline-count").textContent = list.length ? list.length + " 项" : "";
    if (!list.length && !notices.length && !checkCards.size) {
      root.appendChild(el("div", { className: "empty-hint" }, "暂无轮次记录。点击「新任务」选择方案启动协作。"));
      return;
    }
    const stages = (state && state.stages) || [];
    const onCard = (c) => openDrawerTab(c, "report");
    if (stages.length >= 2) {
      const logMap = new Map(((state && state.stage_log) || []).map((x) => [Number(x.stage), x]));
      const byStage = new Map();
      for (const c of list) {
        const s = Number(c.stage) || 1;
        if (!byStage.has(s)) byStage.set(s, []);
        byStage.get(s).push(c);
      }
      const curStage = Number((state && state.stage) || 1);
      if (!byStage.has(curStage) && state && state.status !== "idle") byStage.set(curStage, []);
      for (const s of Array.from(byStage.keys()).sort((a, b) => a - b)) {
        const title = stages[s - 1] || ("阶段 " + s);
        const log = logMap.get(s);
        const sec = el("div", { className: "stage-section", "data-stage": s });
        if (log) {
          const isOpen = expandedStages.has(s);
          const repFile = log.report ? log.report.split("/").pop() : "";
          const repLabel = repFile.replace(/\.md$/, "");
          const toggleBtn = el("button", {
            type: "button", className: "stage-toggle",
            onClick: () => { if (expandedStages.has(s)) expandedStages.delete(s); else expandedStages.add(s); renderTimeline(); }
          }, (isOpen ? "▾ " : "▸ ") + title, el("span", { className: "stage-pass-tag" }, "✔ 通过（" + log.rounds + " 轮）"));
          const head = el("div", { className: "stage-summary" }, toggleBtn);
          if (repLabel) head.appendChild(el("button", { type: "button", className: "sm", onClick: () => onCard(cards.get(repLabel) || { label: repLabel, role: "verifier", report: repFile, sent: repLabel + ".in.md" }) }, "查看结论"));
          sec.appendChild(head);
          if (isOpen) for (const grp of buildRoundGroups(byStage.get(s), onCard)) sec.appendChild(grp);
        } else {
          sec.appendChild(el("div", { className: "stage-heading" }, title));
          for (const grp of buildRoundGroups(byStage.get(s), onCard)) sec.appendChild(grp);
        }
        root.appendChild(sec);
      }
    } else {
      for (const grp of buildRoundGroups(list, onCard)) root.appendChild(grp);
    }

    // Human check command cards (AC-W15: never sent to agents)
    for (const ck of checkCards.values()) {
      const ok = ck.exit_code === 0;
      const badgeCls = ck.running ? "badge running" : (ok ? "badge pass" : "badge fail");
      const badgeTxt = ck.running ? "运行中…" : (ok ? "✔ PASS" : "✖ FAIL (" + ck.exit_code + ")");
      const box = el("div", { className: "round-group" },
        el("div", { className: "card-top" },
          el("span", { className: "card-title" }, "人类检查 · " + ck.name),
          el("span", { className: badgeCls }, badgeTxt)
        ),
        el("pre", { className: "banner-pre", style: "margin-top:6px" }, ck.output || "等待输出…")
      );
      root.appendChild(box);
    }

    for (const n of notices.slice(-6)) {
      root.appendChild(el("div", { className: "event-note " + n.level }, (n.level === "warning" ? "⚠ " : "✖ ") + n.message));
    }
  }

  function appendActivity(role, tool, detail) {
    const pane = $("live-" + role);
    if (!pane) return;
    const empty = pane.querySelector(".live-empty");
    if (empty) empty.remove();
    const nearBottom = pane.scrollHeight - pane.scrollTop - pane.clientHeight < 40;
    pane.appendChild(el("div", { className: "live-item" }, "· ", el("span", { className: "live-tool" }, tool || ""), detail ? " " + detail : ""));
    while (pane.children.length > 300) pane.removeChild(pane.firstChild);
    if (nearBottom) pane.scrollTop = pane.scrollHeight;
  }

  function clearLivePanes() {
    for (const r of ["implementer", "verifier"]) {
      activeStart[r] = null;
      const pane = $("live-" + r);
      pane.textContent = "";
      pane.appendChild(el("div", { className: "live-empty" }, "等待工具调用…"));
    }
    updateTimers();
  }

  function updateTimers() {
    const now = Date.now() / 1000;
    for (const r of ["implementer", "verifier"]) {
      const t = $("timer-" + r);
      if (activeStart[r]) { t.textContent = "⏱ " + fmtClock(now - activeStart[r]); t.classList.add("active"); }
      else { t.textContent = "空闲"; t.classList.remove("active"); }
    }
  }
  setInterval(updateTimers, 1000);

  // ──── Drawer (Report / Sent / Changes / Session / Log) ────
  async function loadDrawer() {
    const body = $("drawer-body"), tb = $("drawer-toolbar");
    tb.textContent = ""; tb.hidden = true;
    for (const t of ["report", "sent", "changes", "session", "log"]) $("tab-" + t).classList.toggle("active", drawerTab === t);
    body.textContent = "加载中…";
    const c = (selectedLabel && cards.get(selectedLabel)) || { label: selectedLabel || "all", role: drawerRole };
    $("drawer-title").textContent = drawerTab === "session" ? ("会话 · " + (CN[drawerRole] || drawerRole))
      : drawerTab === "log" ? ("原始日志 · " + (CN[drawerRole] || drawerRole))
      : (c.label === "all" ? "任务改动汇总" : (c.label + " · " + (CN[c.role] || c.role)));

    try {
      if (drawerTab === "report" || drawerTab === "sent") {
        if (!c.label || c.label === "all" || c.label === "session" || c.label === "log") {
          body.textContent = "请点击时间线中的轮次卡片查看报告。"; return;
        }
        const fname = drawerTab === "sent" ? (c.sent || c.label + ".in.md") : (c.report || c.label + ".md");
        const data = await api("GET", D.apiBase() + "/file?name=" + encodeURIComponent(fname));
        setMarkdown(body, data.text || "");
      } else if (drawerTab === "changes") {
        const lbl = (c.label && c.label !== "session" && c.label !== "log") ? c.label : "all";
        const data = await api("GET", D.apiBase() + "/changes?label=" + encodeURIComponent(lbl));
        body.textContent = "";
        if (!data.git) { body.textContent = "不可用（非 git 仓库）"; return; }
        if (!data.changes || !data.changes.length) { body.textContent = "本范围无文件改动。"; return; }
        const diffBox = el("div", { style: "margin-top:10px" });
        const list = el("div", { style: "display:flex;flex-direction:column;gap:5px" });
        const showFileDiff = async (path) => {
          diffBox.textContent = "加载 diff…";
          try {
            const d = await api("GET", D.apiBase() + "/diff?label=" + encodeURIComponent(lbl) + "&path=" + encodeURIComponent(path));
            diffBox.textContent = "";
            diffBox.appendChild(el("div", { className: "mono-sm", style: "margin-bottom:6px" }, path + (d.truncated ? "（已截断至 2000 行）" : "")));
            const pre = el("div", { style: "border:1px solid var(--border);border-radius:6px;overflow-x:auto;padding:6px 0" });
            for (const ln of (d.diff || "").split("\n")) {
              const cls = ln.startsWith("+") && !ln.startsWith("+++") ? "diff-line diff-add"
                : ln.startsWith("-") && !ln.startsWith("---") ? "diff-line diff-del"
                : ln.startsWith("@@") ? "diff-line diff-hunk" : "diff-line";
              pre.appendChild(el("div", { className: cls }, ln));
            }
            diffBox.appendChild(pre);
          } catch (e) { diffBox.textContent = "加载失败：" + e.message; }
        };
        for (const ch of data.changes) {
          list.appendChild(el("button", { className: "menu-btn", style: "border:1px solid var(--border)", onClick: () => showFileDiff(ch.path) },
            ch.status + "  " + ch.path + "  (+" + ch.added + " / -" + ch.deleted + ")"));
        }
        body.append(list, diffBox);
        showFileDiff(data.changes[0].path);
      } else if (drawerTab === "session") {
        tb.hidden = false;
        for (const r of ["implementer", "verifier"]) {
          tb.appendChild(el("button", { className: "sm" + (drawerRole === r ? " primary" : ""), onClick: () => { drawerRole = r; loadDrawer(); } }, CN[r]));
        }
        const data = await api("GET", D.apiBase() + "/session?role=" + encodeURIComponent(drawerRole));
        body.textContent = "";
        if (!data.messages || !data.messages.length) {
          body.appendChild(el("div", { className: "empty-hint" }, CN[drawerRole] + " 尚无对话记录。"));
        } else {
          for (const m of data.messages) {
            const content = el("div", { className: "md-body" });
            setMarkdown(content, m.text || "");
            body.appendChild(el("div", { className: "chat-bubble " + m.dir },
              el("div", { className: "chat-meta" }, (m.dir === "in" ? "→ 发送 · " : "← 回复 · ") + m.label),
              content
            ));
          }
        }
        const canSay = state && !state.running && state.sessions && state.sessions[drawerRole];
        const inp = el("textarea", { rows: "2", placeholder: canSay ? ("向" + CN[drawerRole] + "追问（不改变流程）…") : "仅空闲且已有会话时可追问", disabled: !canSay });
        const btn = el("button", { className: "primary sm", disabled: !canSay, onClick: async () => {
          const txt = inp.value.trim(); if (!txt) return;
          try { await api("POST", D.apiBase() + "/say", { role: drawerRole, text: txt }); inp.value = ""; toast("已发送"); setTimeout(() => loadDrawer(), 400); }
          catch (e) { toast(e.message); }
        } }, "发送追问");
        body.appendChild(el("div", { className: "banner-inline", style: "margin-top:12px" }, inp, btn));
      } else if (drawerTab === "log") {
        tb.hidden = false;
        let onlyErr = false;
        const logPre = el("pre", { className: "banner-pre", style: "max-height:none" });
        const renderLogData = (data) => {
          logPre.textContent = onlyErr ? ((data.error_lines || []).join("\n") || "（未发现错误行）") : (data.text || "（暂无原始日志）");
        };
        for (const r of ["implementer", "verifier"]) {
          tb.appendChild(el("button", { className: "sm" + (drawerRole === r ? " primary" : ""), onClick: () => { drawerRole = r; loadDrawer(); } }, CN[r]));
        }
        const data = await api("GET", D.apiBase() + "/log?role=" + encodeURIComponent(drawerRole) + "&lines=400");
        const chk = el("input", { type: "checkbox", onChange: (e) => { onlyErr = e.target.checked; renderLogData(data); } });
        tb.appendChild(el("label", { className: "check-row", style: "margin:0 0 0 auto" }, chk, "只看错误行"));
        body.textContent = "";
        renderLogData(data);
        body.appendChild(logPre);
      }
    } catch (err) {
      body.textContent = "无法加载：" + err.message;
    }
  }

  function openDrawerTab(card, tab) {
    selectedLabel = card.label;
    if (card.role) drawerRole = card.role;
    drawerTab = tab || "report";
    $("drawer").classList.add("open");
    $("drawer").setAttribute("aria-hidden", "false");
    renderTimeline();
    loadDrawer();
  }

  function closeDrawer() {
    selectedLabel = null;
    $("drawer").classList.remove("open");
    $("drawer").setAttribute("aria-hidden", "true");
    renderTimeline();
  }

  async function refreshStateOnly() {
    state = await api("GET", D.apiBase() + "/state");
    if (state.status === "waiting" || state.status === "stopped") await refreshPending();
    renderHeader();
    renderNextBanner();
  }

  function scheduleRefresh() {
    if (refreshTimer) return;
    refreshTimer = setTimeout(async () => {
      refreshTimer = null;
      try { await refreshStateOnly(); } catch (_) {}
    }, 90);
  }

  function handleEvent(ev) {
    if (!ev || typeof ev.seq !== "number" || ev.seq <= seenSeq) return;
    seenSeq = ev.seq;
    const isLive = ev.seq > initialSeq, t = ev.type;
    if (t === "run_started") {
      pauseRequested = false;
      if (state) Object.assign(state, { status: "running", max_rounds: ev.max_rounds, pause_each: ev.pause_each, pause_mode: ev.pause_mode || "never", stage: ev.stage || 1, stages: ev.stages || [] });
      renderHeader(); renderNextBanner(); renderTimeline(); scheduleRefresh();
    } else if (t === "stage_started") {
      if (state) state.stage = ev.stage;
      renderHeader(); renderTimeline(); scheduleRefresh();
    } else if (t === "stage_passed") {
      if (state) {
        state.stage_log = (state.stage_log || []).filter((x) => Number(x.stage) !== Number(ev.stage));
        state.stage_log.push({ stage: ev.stage, title: ev.title, rounds: ev.rounds, report: ev.report });
      }
      expandedStages.delete(Number(ev.stage));
      renderHeader(); renderTimeline(); scheduleRefresh();
    } else if (t === "turn_started") {
      activeStart[ev.role] = ev.ts || Date.now() / 1000;
      cards.set(ev.label, { label: ev.label, stage: ev.stage || 1, role: ev.role, round: ev.round, kind: ev.kind, cli: ev.cli, model: ev.model, state: "running" });
      renderTimeline(); updateTimers(); renderNextBanner();
    } else if (t === "activity") {
      appendActivity(ev.role, ev.tool, ev.detail);
    } else if (t === "turn_finished") {
      activeStart[ev.role] = null;
      const prev = cards.get(ev.label) || {};
      cards.set(ev.label, { ...ev, stage: ev.stage || prev.stage || 1, kind: ev.kind || prev.kind, state: "done" });
      renderTimeline(); updateTimers(); scheduleRefresh();
    } else if (t === "warning") {
      notices.push({ seq: ev.seq, level: "warning", message: ev.message }); renderTimeline();
    } else if (t === "waiting") {
      pauseRequested = false; pendingExpanded = false;
      if (state) { state.status = "waiting"; state.waiting = { desc: ev.desc, to: ev.to, round: ev.round, stage: ev.stage, stage_switch: ev.stage_switch, prev_stage: ev.prev_stage }; }
      renderHeader(); renderNextBanner();
      if (isLive) notifyStatus("waiting", ev.desc);
      scheduleRefresh();
    } else if (t === "blocked") {
      if (state) { state.status = "blocked"; state.blocked_role = ev.role; }
      renderHeader(); renderNextBanner();
      if (isLive) notifyStatus("blocked", (CN[ev.role] || ev.role) + "等待人工回复");
      scheduleRefresh();
    } else if (t === "stopped") {
      pauseRequested = false; activeStart.implementer = activeStart.verifier = null;
      for (const c of cards.values()) if (c.state === "running") c.state = "stopped";
      if (state) state.status = "stopped";
      renderTimeline(); updateTimers(); renderHeader(); renderNextBanner(); scheduleRefresh();
    } else if (t === "error") {
      activeStart.implementer = activeStart.verifier = null;
      notices.push({ seq: ev.seq, level: "error", message: ev.message });
      renderTimeline(); updateTimers();
      if (isLive) notifyStatus("error", ev.message);
      scheduleRefresh();
    } else if (t === "run_finished") {
      pauseRequested = false; activeStart.implementer = activeStart.verifier = null;
      if (state) { state.status = ev.status; state.round = ev.round; if (ev.usage) state.usage = ev.usage; }
      updateTimers(); renderHeader(); renderNextBanner();
      if (isLive && ["done", "max_rounds", "error"].includes(ev.status)) notifyStatus(ev.status, "第 " + ev.round + " 轮");
      scheduleRefresh();
    } else if (t === "check_started") {
      activeCheckBuf[ev.name] = [];
      checkCards.set(ev.name, { name: ev.name, running: true, output: "", exit_code: null });
      renderTimeline(); scheduleRefresh();
    } else if (t === "check_output") {
      const buf = activeCheckBuf[ev.name] || (activeCheckBuf[ev.name] = []);
      buf.push(ev.line || "");
      if (buf.length > 200) buf.shift();
      checkCards.set(ev.name, { name: ev.name, running: true, output: buf.join("\n"), exit_code: null });
      renderTimeline();
    } else if (t === "check_finished") {
      checkCards.set(ev.name, { name: ev.name, running: false, output: ev.output || "", exit_code: ev.exit_code });
      renderTimeline(); scheduleRefresh();
    } else if (t === "handoff") {
      scheduleRefresh();
    }
  }

  // 归档（重置 / 新任务）后事件序号从 1 重新计数：清空本地状态并重新加载，避免旧序号挡住新事件
  function handleReset() {
    loadRunView(true);
  }

  function connectSSE() {
    if (es) { es.close(); es = null; }
    if (!D.pid && !D.DEFAULT_PID) return;
    es = new EventSource(D.apiBase() + "/events?token=" + encodeURIComponent(D.TOKEN) + "&since=0");
    for (const t of ["run_started", "stage_started", "stage_passed", "turn_started", "activity", "turn_finished",
                     "handoff", "warning", "waiting", "blocked", "stopped", "run_finished", "error",
                     "check_started", "check_output", "check_finished"]) {
      es.addEventListener(t, (e) => { try { handleEvent(JSON.parse(e.data)); } catch (_) {} });
    }
    es.addEventListener("reset", () => { try { handleReset(); } catch (_) {} });
  }

  async function doContinue(body) {
    try {
      await api("POST", D.apiBase() + "/continue", body || {});
      await refreshStateOnly();
    } catch (err) { toast(err.message); }
  }

  async function doStop() {
    try { await api("POST", D.apiBase() + "/stop", {}); toast("正在停止…"); }
    catch (err) { toast(err.message); }
  }

  async function handleComposerSend() {
    const comp = $("composer"), mode = comp.getAttribute("data-mode"), text = comp.value.trim();
    if (mode === "gate") { await doContinue(text ? { note: text } : {}); if (text) comp.value = ""; return; }
    if (!text) return;
    try {
      if (mode === "note") { await api("POST", D.apiBase() + "/note", { text }); comp.value = ""; toast("已附加到下一条消息"); }
      else if (mode === "reply") { await api("POST", D.apiBase() + "/reply", { text }); comp.value = ""; toast("已发送回复"); }
      else if (mode === "say") { await api("POST", D.apiBase() + "/say", { role: $("say-role").value, text }); comp.value = ""; toast("已发送消息"); }
      await refreshStateOnly();
    } catch (err) { toast(err.message); }
  }

  function renderTakeover() {
    const pop = $("takeover-popover"), cmds = (state && state.resume_cmds) || {};
    pop.textContent = "";
    const keys = Object.keys(cmds);
    if (!keys.length) { pop.textContent = "尚无会话可接管"; return; }
    for (const r of keys) {
      const btn = el("button", { type: "button", className: "sm" }, "复制");
      btn.addEventListener("click", async () => {
        try { await navigator.clipboard.writeText(cmds[r]); btn.textContent = "已复制"; setTimeout(() => { btn.textContent = "复制"; }, 1200); }
        catch (_) { toast("请手动复制：" + cmds[r]); }
      });
      pop.appendChild(el("div", { className: "cmd-row" }, el("span", { className: "mono-sm" }, CN[r] || r), el("code", { className: "cmd-code" }, cmds[r]), btn));
    }
  }

  async function loadRunView(resetLocal) {
    if (resetLocal) {
      cards.clear(); notices.length = 0; checkCards.clear(); expandedStages.clear();
      seenSeq = initialSeq = 0; pendingData = null; clearLivePanes(); closeDrawer();
    }
    if (!D.pid && !D.DEFAULT_PID) return;
    try {
      state = await api("GET", D.apiBase() + "/state");
      if (resetLocal) {
        initialSeq = state.last_seq || 0;
        for (const f of (state.rounds_files || [])) { const c = inferCard(f); cards.set(c.label, c); }
      }
      if (state.status === "waiting" || state.status === "stopped") await refreshPending();
      renderHeader(); renderNextBanner(); renderTimeline();
      if (resetLocal || !es) connectSSE();
    } catch (err) { toast(err.message); }
  }

  // Event wiring
  $("btn-start").addEventListener("click", () => D.openWizard());
  $("btn-continue").addEventListener("click", () => {
    if (state && state.status === "max_rounds") { $("dlg-add-rounds").value = "2"; $("rounds-dialog").showModal(); }
    else doContinue({});
  });
  $("rounds-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const nextMax = ((state && state.max_rounds) || 5) + Math.max(1, Number($("dlg-add-rounds").value) || 2);
    $("rounds-dialog").close();
    await doContinue({ rounds: nextMax });
  });
  $("dlg-rounds-cancel").addEventListener("click", () => $("rounds-dialog").close());
  $("btn-pause").addEventListener("click", async () => {
    try { await api("POST", D.apiBase() + "/pause", {}); pauseRequested = true; renderHeader(); renderNextBanner(); toast("已请求本轮后暂停"); }
    catch (err) { toast(err.message); }
  });
  $("btn-stop").addEventListener("click", doStop);
  $("btn-more").addEventListener("click", (e) => {
    e.stopPropagation();
    $("takeover-popover").hidden = true;
    $("more-popover").hidden = !$("more-popover").hidden;
  });
  $("btn-open-session").addEventListener("click", () => { $("more-popover").hidden = true; openDrawerTab({ label: "session", role: "implementer" }, "session"); });
  $("btn-open-changes").addEventListener("click", () => { $("more-popover").hidden = true; openDrawerTab({ label: "all", role: "implementer" }, "changes"); });
  $("btn-open-log").addEventListener("click", () => { $("more-popover").hidden = true; openDrawerTab({ label: "log", role: "implementer" }, "log"); });
  $("btn-takeover").addEventListener("click", (e) => {
    e.stopPropagation(); $("more-popover").hidden = true;
    renderTakeover(); $("takeover-popover").hidden = false;
  });
  $("btn-reset").addEventListener("click", () => { $("more-popover").hidden = true; $("archive-dialog").showModal(); });
  $("dlg-archive-cancel").addEventListener("click", () => $("archive-dialog").close());
  $("dlg-archive-ok").addEventListener("click", async () => {
    $("archive-dialog").close();
    try {
      await api("POST", D.apiBase() + "/reset", {});
      await loadRunView(true);
      toast("已归档并清空，可在「历史」中回看");
    } catch (err) { toast(err.message); }
  });
  document.addEventListener("click", (e) => {
    for (const id of ["more-popover", "takeover-popover"]) {
      const pop = $(id);
      if (!pop.hidden && !pop.contains(e.target) && e.target !== $("btn-more") && e.target !== $("btn-takeover")) pop.hidden = true;
    }
  });
  $("composer-send").addEventListener("click", handleComposerSend);
  // U12: Cmd/Ctrl + Enter sends, Enter inserts newline
  $("composer").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); handleComposerSend(); }
  });
  $("drawer-close").addEventListener("click", closeDrawer);
  for (const t of ["report", "sent", "changes", "session", "log"]) {
    $("tab-" + t).addEventListener("click", () => { drawerTab = t; loadDrawer(); });
  }
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

  D.run = {
    load: loadRunView,
    getState: () => state,
    closeSSE: () => { if (es) { es.close(); es = null; } },
    openDrawerTab,
    buildRoundGroups,
  };
})();
