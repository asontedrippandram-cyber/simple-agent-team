(() => {
  "use strict";
  const D = window.Duet;
  const { $, el, api, setMarkdown, toast, fmtK, fmtHit, fmtClock, CN, STATUS_TEXT } = D;
  const TITLE_PREFIX = { waiting: "⏸ ", blocked: "⛔ ", done: "✅ ", max_rounds: "⏹ ", error: "✖ " };

  let state = null, seenSeq = 0, initialSeq = 0, es = null, refreshTimer = null, timelineTimer = null;
  let pauseRequested = false, selectedLabel = null, drawerTab = "report", drawerRole = "implementer";
  let drawerCtx = { mode: "live", hid: null };
  let pendingData = null, pendingExpanded = false, pendingRole = "implementer", activeCheckBuf = {};
  let logViewMode = "structured";
  let pendingSay = null;
  let connTimer = null, connDead = false;
  // 横幅每次重绘都会重建输入框，用草稿变量保住正在输入的内容
  let noteDraft = "", gateDraft = "", replyDraft = "";
  const cards = new Map(), notices = [], checkCards = new Map(), checkPreNodes = new Map();
  const activeStart = { implementer: null, verifier: null };
  const lastActivityAt = { implementer: null, verifier: null };
  const expandedStages = new Set();

  function notifyStatus(st, detail) {
    if (D.settings && D.settings.notifications === false) return;
    if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
    try { new Notification("双轨同行 · " + (STATUS_TEXT[st] || st), { body: detail || "" }); } catch (_) {}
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
    const dispRound = (st === "running" && (state.round || 0) === 0) ? 1 : (state.round || 0);
    $("round").textContent = stages.length >= 2
      ? ("阶段 " + (state.stage || 1) + "/" + stages.length + " · 本阶段第 " + dispRound + "/" + (state.max_rounds || 5) + " 轮")
      : ("第 " + dispRound + "/" + (state.max_rounds || 5) + " 轮");

    $("status").setAttribute("data-status", st);
    $("status-text").textContent = STATUS_TEXT[st] || st;
    // Non-run view background status pill
    const bgPill = $("bg-run-pill"), bgText = $("bg-run-text");
    if (bgPill && bgText) {
      const showBg = ["running", "waiting", "blocked"].includes(st);
      bgPill.hidden = !showBg;
      if (showBg) {
        bgPill.setAttribute("data-status", st);
        bgText.textContent = (STATUS_TEXT[st] || st) + " · 回到运行台";
      }
    }

    document.title = (TITLE_PREFIX[st] || "") + "双轨同行 · Tandem" + (state.project_name ? " · " + state.project_name : "");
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

    // Unified input policy: running/waiting/blocked inputs live exclusively in #next-banner;
    // #run-footer is shown only for idle side-channel Q&A (say) when sessions exist.
    const footer = $("run-footer"), comp = $("composer"), sendBtn = $("composer-send"), roleSel = $("say-role");
    let mode = "disabled", ph = "当前不可输入", lbl = "发送", showFooter = false;
    if (!extLocked && !sayRunning && ["stopped", "error", "max_rounds", "done"].includes(st)) {
      mode = "say";
      ph = "向该角色提问（不改变流程）…";
      lbl = "发送";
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
      showFooter = any;
      if (!any) comp.placeholder = "尚无可用会话";
    } else {
      comp.disabled = sendBtn.disabled = true;
      showFooter = false;
    }
    if (footer) footer.hidden = !showFooter;
  }

  async function refreshPending() {
    if (!state) return;
    try { pendingData = await api("GET", D.apiBase() + "/pending"); } catch (_) { pendingData = null; }
  }

  function renderNextBanner() {
    const box = $("next-banner");
    if (!state) { box.textContent = ""; return; }
    const st = state.status || "idle";
    if (st !== "running") noteDraft = "";
    if (st !== "waiting") { gateDraft = ""; pendingRole = "implementer"; }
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

    const planEditedWarn = (state.plan_edited && ["stopped", "error", "max_rounds", "blocked"].includes(st))
      ? el("div", { className: "event-note warning" }, "⚠ 方案文件在任务开始后被修改。「继续」使用的是任务开始时的方案版本；想按新方案执行请新建任务。")
      : null;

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
      const noteInput = el("input", {
        type: "text",
        placeholder: "输入补充说明，将在下一次转交时附加到消息末尾（回车提交）…",
        value: noteDraft,
        onInput: (e) => { noteDraft = e.target.value; }
      });
      const submitNote = async () => {
        const txt = noteInput.value.trim();
        if (!txt) { toast("请先输入补充说明"); noteInput.focus(); return; }
        try {
          await api("POST", D.apiBase() + "/note", { text: txt });
          noteDraft = "";
          toast("已附加到下一条待发消息");
          await refreshStateOnly();
        } catch (e) { toast(e.message); }
      };
      noteInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); submitNote(); }
      });
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "● " + runningRoles + " 处理中…" + noteText)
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
      box.appendChild(el("div", { className: "banner-inline" },
        noteInput,
        el("button", { className: "primary sm", onClick: submitNote }, "附加")
      ));
    } else if (st === "waiting") {
      const w = state.waiting || {};
      const isSwitch = Boolean(w.stage_switch && w.prev_stage);
      const title = isSwitch
        ? ("阶段回顾：第 " + w.prev_stage.stage + " 阶段「" + w.prev_stage.title + "」已通过（" + w.prev_stage.rounds + " 轮）")
        : ("⏸ " + (w.desc || "等待确认放行"));
      const noteInput = el("input", { type: "text", placeholder: "附加补充说明（可选）…", value: gateDraft, onInput: (e) => { gateDraft = e.target.value; } });
      noteInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); doContinue(noteInput.value.trim() ? { note: noteInput.value.trim() } : {}); }
      });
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
      acts.appendChild(el("button", { className: "primary", onClick: () => doContinue(noteInput.value.trim() ? { note: noteInput.value.trim() } : {}) }, primaryLabel));
      box.appendChild(el("div", { className: "banner-row" }, el("span", { className: "banner-title" }, title), acts));

      const hasBoth = Boolean(pendingData && pendingData.msg && pendingData.verifier_msg);
      const pmsg = (pendingData && (pendingRole === "verifier" && pendingData.verifier_msg ? pendingData.verifier_msg : pendingData.msg)) || "";
      if (pmsg) {
        const pre = el("pre", { className: "banner-pre" + (pendingExpanded ? "" : " collapsed") }, pmsg);
        const toggle = el("button", { className: "sm", onClick: () => { pendingExpanded = !pendingExpanded; renderNextBanner(); } },
          pendingExpanded ? "收起待发消息" : "展开待发消息");
        const pControls = el("div", { className: "banner-actions" });
        if (hasBoth) {
          pControls.appendChild(el("button", {
            type: "button", className: "tab-chip" + (pendingRole === "implementer" ? " active" : ""),
            onClick: () => { pendingRole = "implementer"; renderNextBanner(); }
          }, "发给实施者"));
          pControls.appendChild(el("button", {
            type: "button", className: "tab-chip" + (pendingRole === "verifier" ? " active" : ""),
            onClick: () => { pendingRole = "verifier"; renderNextBanner(); }
          }, "发给验证者"));
        }
        pControls.appendChild(toggle);
        box.appendChild(el("div", { className: "banner-row" }, el("span", { className: "mono-sm" }, "待发消息预览："), pControls));
        box.appendChild(pre);
      }
      box.appendChild(el("div", { className: "banner-inline" }, el("span", { className: "mono-sm" }, "附加说明："), noteInput));
    } else if (st === "blocked") {
      const who = CN[state.blocked_role] || "角色";
      const replyInput = el("textarea", { rows: "2", placeholder: "输入给" + who + "的回复（⌘/Ctrl+Enter 提交）…", value: replyDraft, onInput: (e) => { replyDraft = e.target.value; } });
      const submitReply = async () => {
        const txt = replyInput.value.trim();
        if (!txt) { toast("请输入回复内容"); replyInput.focus(); return; }
        try { await api("POST", D.apiBase() + "/reply", { text: txt }); replyDraft = ""; toast("已发送回复"); await refreshStateOnly(); }
        catch (e) { toast(e.message); }
      };
      replyInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); submitReply(); }
      });
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "⛔ " + who + "受阻，需要人类回复"),
        el("div", { className: "banner-actions" },
          el("button", { className: "sm", onClick: () => openDrawerTab({ label: "session", role: state.blocked_role || "implementer" }, "session") }, "查看完整报告"),
          el("button", { className: "sm danger", onClick: doStop }, "停止"),
          el("button", { className: "primary", onClick: submitReply }, "回复并继续")
        )
      ));
      if (state.blocked_tail) box.appendChild(el("pre", { className: "banner-pre" }, state.blocked_tail));
      if (planEditedWarn) box.appendChild(planEditedWarn);
      box.appendChild(el("div", { className: "banner-inline" }, replyInput));
      return;
    } else if (st === "stopped") {
      const to = state.pending ? ("待发给 " + (CN[state.pending.role] || state.pending.role)) : "启动阶段";
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "⏸ 已停止于 阶段 " + (state.stage || 1) + " · 第 " + (state.round || 0) + " 轮 · " + to),
        el("div", { className: "banner-actions" },
          el("button", { className: "sm", onClick: async () => { await refreshPending(); pendingExpanded = !pendingExpanded; renderNextBanner(); } }, pendingExpanded ? "收起待发消息" : "查看待发消息"),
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
    if (planEditedWarn) box.appendChild(planEditedWarn);
  }

  function cardTitle(c) {
    if (c.kind === "tests" || (c.label && c.label.includes("verifier-tests"))) return "建测试";
    if (c.kind === "say" || (c.label && c.label.includes("-say"))) return "追问 · " + (CN[c.role] || c.role);
    return c.role === "implementer" ? "实施汇报" : "验证结论";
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
        else if (c.verdict) {
          const vMap = { PASS: "✔ 通过", FAIL: "✖ 打回", BLOCKED: "⛔ 受阻" };
          badgeText = vMap[c.verdict] || c.verdict;
          badgeCls += " " + c.verdict.toLowerCase();
        } else if (c.status) {
          badgeText = c.status === "READY" ? "就绪" : (c.status === "BLOCKED" ? "⛔ 受阻" : c.status);
          if (c.status === "BLOCKED") badgeCls += " blocked";
        } else if (c.kind === "tests") badgeText = "已建测试";

        const metaNodes = [];
        if (typeof c.secs === "number") metaNodes.push(el("span", { className: "meta-chip" }, Math.round(c.secs) + "s"));
        if (c.usage && c.usage.in) {
          metaNodes.push(el("span", { className: "meta-chip", title: "输入 / 输出 token" }, "输入 " + fmtK(c.usage.in) + (c.usage.out ? (" · 输出 " + fmtK(c.usage.out)) : "")));
          metaNodes.push(el("span", { className: "meta-chip", title: "提示词缓存命中率（首轮 0% 为正常）" }, "缓存 " + fmtHit(c.usage)));
        }
        if (c.changes && c.changes.length) {
          metaNodes.push(el("span", { className: "meta-chip" }, "改动 " + c.changes.length + " 文件"));
        }
        if (!metaNodes.length) metaNodes.push(el("span", { className: "meta-chip" }, c.label));

        const attrs = {
          type: "button",
          className: "card" + (c.state === "running" ? " running" : "") + (selectedLabel === c.label ? " selected" : ""),
          "data-label": c.label,
          title: c.label,
          onClick: c.state !== "running" ? () => onCardClick(c) : null
        };
        if (c.verdict) attrs["data-verdict"] = c.verdict;
        else if (c.status) attrs["data-status"] = c.status;
        else attrs["data-status"] = c.state === "running" ? "running" : (c.kind === "tests" ? "TESTS" : "DONE");

        row.appendChild(el("button", attrs,
          el("div", { className: "card-top" }, el("span", { className: "card-title" }, cardTitle(c)), el("span", { className: badgeCls }, badgeText)),
          el("div", { className: "card-meta" }, ...metaNodes)
        ));
      }
      out.push(el("div", { className: "round-group" }, el("div", { className: "round-header" }, "第 " + r + " 轮"), row));
    }
    return out;
  }

  function buildStageTimeline(list, stages, stageLog, expandedSet, curStage, status, onCard, onToggleStage, cardLookup) {
    const nodes = [];
    if (stages && stages.length >= 2) {
      const logMap = new Map((stageLog || []).map((x) => [Number(x.stage), x]));
      const byStage = new Map();
      for (const c of list) {
        const s = Number(c.stage) || 1;
        if (!byStage.has(s)) byStage.set(s, []);
        byStage.get(s).push(c);
      }
      const cs = Number(curStage || 1);
      if (!byStage.has(cs) && status && status !== "idle") byStage.set(cs, []);
      for (const s of Array.from(byStage.keys()).sort((a, b) => a - b)) {
        const title = stages[s - 1] || ("阶段 " + s);
        const log = logMap.get(s);
        const sec = el("div", { className: "stage-section", "data-stage": s });
        if (log) {
          const isOpen = expandedSet.has(s);
          const repFile = log.report ? log.report.split("/").pop() : "";
          const repLabel = repFile.replace(/\.md$/, "");
          const toggleBtn = el("button", {
            type: "button", className: "stage-toggle",
            onClick: () => onToggleStage(s)
          }, (isOpen ? "▾ " : "▸ ") + title, el("span", { className: "stage-pass-tag" }, "✔ 通过（" + log.rounds + " 轮）"));
          const head = el("div", { className: "stage-summary" }, toggleBtn);
          if (repLabel) {
            const lookup = cardLookup ? cardLookup(repLabel) : null;
            head.appendChild(el("button", { type: "button", className: "sm", onClick: () => onCard(lookup || { label: repLabel, role: "verifier", report: repFile, sent: repLabel + ".in.md" }) }, "查看结论"));
          }
          sec.appendChild(head);
          if (isOpen) for (const grp of buildRoundGroups(byStage.get(s), onCard)) sec.appendChild(grp);
        } else {
          sec.appendChild(el("div", { className: "stage-heading" }, title));
          for (const grp of buildRoundGroups(byStage.get(s), onCard)) sec.appendChild(grp);
        }
        nodes.push(sec);
      }
    } else {
      for (const grp of buildRoundGroups(list, onCard)) nodes.push(grp);
    }
    return nodes;
  }

  function renderTimeline() {
    const root = $("timeline");
    root.textContent = "";
    checkPreNodes.clear();
    const list = Array.from(cards.values());
    $("timeline-count").textContent = list.length ? list.length + " 项" : "";
    if (!list.length && !notices.length && !checkCards.size) {
      root.appendChild(el("div", { className: "empty-hint" }, "暂无轮次记录。点击「新任务」选择方案启动协作。"));
      return;
    }
    const stages = (state && state.stages) || [];
    const onCard = (c) => openDrawerTab(c, "report");
    const stageNodes = buildStageTimeline(
      list, stages, (state && state.stage_log) || [], expandedStages,
      (state && state.stage) || 1, state && state.status,
      onCard,
      (s) => { if (expandedStages.has(s)) expandedStages.delete(s); else expandedStages.add(s); renderTimeline(); },
      (lbl) => cards.get(lbl)
    );
    for (const n of stageNodes) root.appendChild(n);

    // Human check command cards (AC-W15: never sent to agents)
    for (const ck of checkCards.values()) {
      const ok = ck.exit_code === 0;
      const badgeCls = ck.running ? "badge running" : (ok ? "badge pass" : "badge fail");
      const badgeTxt = ck.running ? "运行中…" : (ok ? "✔ PASS" : "✖ FAIL (" + ck.exit_code + ")");
      const pre = el("pre", { className: "banner-pre", style: "margin-top:6px" }, ck.output || "等待输出…");
      checkPreNodes.set(ck.name, pre);
      const box = el("div", { className: "round-group" },
        el("div", { className: "card-top" },
          el("span", { className: "card-title" }, "人类检查 · " + ck.name),
          el("span", { className: badgeCls }, badgeTxt)
        ),
        pre
      );
      root.appendChild(box);
    }

    for (const n of notices.slice(-6)) {
      root.appendChild(el("div", { className: "event-note " + n.level }, (n.level === "warning" ? "⚠ " : "✖ ") + n.message));
    }
  }

  function scheduleTimelineRender() {
    if (timelineTimer) return;
    timelineTimer = setTimeout(() => {
      timelineTimer = null;
      renderTimeline();
    }, 25);
  }

  function appendLiveDivider(role, labelText) {
    const pane = $("live-" + role);
    if (!pane) return;
    const empty = pane.querySelector(".live-empty");
    if (empty) empty.remove();
    const nearBottom = pane.scrollHeight - pane.scrollTop - pane.clientHeight < 40;
    pane.appendChild(el("div", { className: "live-divider" }, "── " + labelText + " ──"));
    while (pane.children.length > 350) pane.removeChild(pane.firstChild);
    if (nearBottom) pane.scrollTop = pane.scrollHeight;
  }

  function appendActivity(role, tool, detail) {
    const pane = $("live-" + role);
    if (!pane) return;
    const empty = pane.querySelector(".live-empty");
    if (empty) empty.remove();
    lastActivityAt[role] = Date.now() / 1000;
    const nearBottom = pane.scrollHeight - pane.scrollTop - pane.clientHeight < 40;
    pane.appendChild(el("div", { className: "live-item" }, "· ", el("span", { className: "live-tool" }, tool || ""), detail ? " " + detail : ""));
    while (pane.children.length > 350) pane.removeChild(pane.firstChild);
    if (nearBottom) pane.scrollTop = pane.scrollHeight;
  }

  function clearLivePanes() {
    for (const r of ["implementer", "verifier"]) {
      activeStart[r] = null;
      lastActivityAt[r] = null;
      const pane = $("live-" + r);
      pane.textContent = "";
      pane.appendChild(el("div", { className: "live-empty" }, "等待工具调用…"));
    }
    updateTimers();
  }

  function updateTimers() {
    if (connDead) return;
    const now = Date.now() / 1000;
    for (const r of ["implementer", "verifier"]) {
      const t = $("timer-" + r);
      if (activeStart[r]) {
        const silent = now - (lastActivityAt[r] || activeStart[r]);
        t.textContent = "⏱ " + fmtClock(now - activeStart[r]) + (silent >= 5 ? " · 思考中…" : "");
        t.classList.add("active");
      } else {
        t.textContent = "空闲";
        t.classList.remove("active");
      }
    }
  }
  setInterval(updateTimers, 1000);

  // ──── Structured Raw Log Formatter ────
  function parseStructuredLog(rawText, onlyErr) {
    const rows = [];
    let inStderr = false;
    for (const raw of (rawText || "").split("\n")) {
      const ln = raw.trim();
      if (!ln) continue;
      if (ln.startsWith("### ")) {
        inStderr = false;
        if (!onlyErr) rows.push({ tag: "命令", text: ln.slice(4), err: false });
        continue;
      }
      if (ln === "[stderr]") {
        inStderr = true;
        continue;
      }
      if (inStderr) {
        rows.push({ tag: "stderr", text: ln, err: true });
        continue;
      }
      if (ln.startsWith("{")) {
        try {
          const ev = JSON.parse(ln);
          const t = ev.type || "";
          if (t === "assistant" && ev.message && Array.isArray(ev.message.content)) {
            for (const b of ev.message.content) {
              if (b.type === "tool_use" && !onlyErr) {
                const inp = b.input || {};
                const det = inp.command || inp.file_path || inp.path || inp.pattern || "";
                rows.push({ tag: "工具", text: (b.name || "tool") + (det ? " " + String(det).slice(0, 180) : ""), err: false });
              } else if (b.type === "text" && b.text && !onlyErr) {
                rows.push({ tag: "文本", text: String(b.text).slice(0, 260), err: false });
              }
            }
          } else if (t === "result") {
            const isErr = Boolean(ev.is_error || (ev.status && !["success", "SUCCESS"].includes(ev.status)));
            if (!onlyErr || isErr) {
              rows.push({ tag: isErr ? "错误" : "结果", text: String(ev.result || ev.response || ev.error || ev.subtype || "").slice(0, 400), err: isErr });
            }
          } else if (t === "item.started" || t === "item.completed") {
            const it = ev.item || {};
            if (it.type === "command_execution" && t === "item.started" && !onlyErr) {
              rows.push({ tag: "命令", text: "$ " + String(it.command || "").slice(0, 180), err: false });
            } else if (it.type === "file_change" && !onlyErr) {
              const paths = (it.changes || []).map((c) => c.path).join(", ");
              rows.push({ tag: "改动", text: paths, err: false });
            } else if (it.type === "agent_message" && t === "item.completed" && !onlyErr) {
              rows.push({ tag: "回复", text: String(it.text || "").slice(0, 300), err: false });
            }
          } else if (t === "turn.failed" || t === "error") {
            rows.push({ tag: "错误", text: String(ev.error || ev.message || ln).slice(0, 400), err: true });
          } else if (t === "tool_use" && !onlyErr) {
            const nm = ev.tool_name || (ev.part && ev.part.tool) || ev.name || "tool";
            rows.push({ tag: "工具", text: String(nm), err: false });
          } else if (!onlyErr && t) {
            rows.push({ tag: t, text: ln.slice(0, 200), err: false });
          }
          continue;
        } catch (_) {}
      }
      const isErr = /error|traceback|exception|failed|退出码/i.test(ln);
      if (!onlyErr || isErr) rows.push({ tag: isErr ? "错误" : "输出", text: ln.slice(0, 400), err: isErr });
    }
    return rows;
  }

  // ──── Diff Table Renderer with Line Numbers ────
  function renderDiffTable(diffText) {
    const tbl = el("table", { className: "diff-table" });
    const tbody = el("tbody");
    let oldNo = 0, newNo = 0;
    const rawLines = (diffText || "").replace(/\r?\n$/, "");
    for (const ln of (rawLines ? rawLines.split("\n") : [])) {
      const hm = ln.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
      if (hm) {
        oldNo = Number(hm[1]); newNo = Number(hm[2]);
        tbody.appendChild(el("tr", { className: "diff-row-hunk" },
          el("td", { className: "diff-ln" }, "…"),
          el("td", { className: "diff-ln" }, "…"),
          el("td", { className: "diff-code" }, ln)
        ));
      } else if (ln.startsWith("+") && !ln.startsWith("+++")) {
        tbody.appendChild(el("tr", { className: "diff-row-add" },
          el("td", { className: "diff-ln" }, ""),
          el("td", { className: "diff-ln" }, String(newNo++)),
          el("td", { className: "diff-code" }, ln)
        ));
      } else if (ln.startsWith("-") && !ln.startsWith("---")) {
        tbody.appendChild(el("tr", { className: "diff-row-del" },
          el("td", { className: "diff-ln" }, String(oldNo++)),
          el("td", { className: "diff-ln" }, ""),
          el("td", { className: "diff-code" }, ln)
        ));
      } else if (ln.startsWith("diff ") || ln.startsWith("index ") || ln.startsWith("---") || ln.startsWith("+++")) {
        tbody.appendChild(el("tr", null,
          el("td", { className: "diff-ln" }, ""),
          el("td", { className: "diff-ln" }, ""),
          el("td", { className: "diff-code", style: "color:var(--muted)" }, ln)
        ));
      } else {
        const showNums = oldNo > 0 || newNo > 0;
        tbody.appendChild(el("tr", null,
          el("td", { className: "diff-ln" }, showNums ? String(oldNo++) : ""),
          el("td", { className: "diff-ln" }, showNums ? String(newNo++) : ""),
          el("td", { className: "diff-code" }, ln)
        ));
      }
    }
    tbl.appendChild(tbody);
    return tbl;
  }

  // ──── Drawer (Report / Sent / Changes / Session / Log) ────
  function drawerApiPrefix() {
    if (drawerCtx.mode === "history" && drawerCtx.hid) {
      return D.apiBase() + "/history/" + encodeURIComponent(drawerCtx.hid);
    }
    return D.apiBase();
  }

  async function loadDrawer() {
    const body = $("drawer-body"), tb = $("drawer-toolbar");
    tb.textContent = ""; tb.hidden = true;
    for (const t of ["report", "sent", "changes", "session", "log"]) $("tab-" + t).classList.toggle("active", drawerTab === t);
    body.textContent = "加载中…";
    const isHist = drawerCtx.mode === "history";
    const hPrefix = isHist ? ("[历史 " + (D.fmtHistId ? D.fmtHistId(drawerCtx.hid) : drawerCtx.hid) + "] ") : "";
    const c = (drawerCtx.card) || (selectedLabel && cards.get(selectedLabel)) || { label: selectedLabel || "all", role: drawerRole };
    $("drawer-title").textContent = hPrefix + (
      drawerTab === "session" ? ("会话 · " + (CN[drawerRole] || drawerRole))
      : drawerTab === "log" ? ("原始日志 · " + (CN[drawerRole] || drawerRole))
      : (c.label === "all" ? "任务改动汇总" : (c.label + " · " + (CN[c.role] || c.role)))
    );

    const base = drawerApiPrefix();
    try {
      if (drawerTab === "report" || drawerTab === "sent") {
        if (!c.label || c.label === "all" || c.label === "session" || c.label === "log") {
          body.textContent = "请点击时间线中的轮次卡片查看报告。"; return;
        }
        const fname = drawerTab === "sent" ? (c.sent || c.label + ".in.md") : (c.report || c.label + ".md");
        const data = await api("GET", base + "/file?name=" + encodeURIComponent(fname));
        setMarkdown(body, data.text || "");
      } else if (drawerTab === "changes") {
        const lbl = (c.label && c.label !== "session" && c.label !== "log") ? c.label : "all";
        const data = await api("GET", base + "/changes?label=" + encodeURIComponent(lbl));
        body.textContent = "";
        if (!data.git) { body.textContent = "不可用（非 git 仓库）"; return; }
        if (data.snapshot_failed) {
          body.appendChild(el("div", { className: "event-note warning" }, "⚠ 工作区 git 快照超时，无法计算完整改动（仓库体积较大时可直接在终端运行 git diff）。"));
          return;
        }
        if (data.parallel) {
          body.appendChild(el("div", { className: "mono-sm", style: "margin-bottom:8px" }, "提示：并行首轮已按职责目录归属本轮改动，完整改动可在「查看任务改动」中查看。"));
        }
        if (!data.changes || !data.changes.length) { body.appendChild(el("div", { className: "empty-hint" }, "本范围无文件改动。")); return; }
        const diffBox = el("div", { style: "margin-top:10px" });
        const list = el("div", { style: "display:flex;flex-direction:column;gap:5px" });
        const fileBtns = [];
        const afterParam = data.after_tree ? ("&after=" + encodeURIComponent(data.after_tree)) : "";
        const showFileDiff = async (path, activeBtn) => {
          fileBtns.forEach((b) => b.classList.toggle("active", b === activeBtn));
          diffBox.textContent = "加载 diff…";
          try {
            const d = await api("GET", base + "/diff?label=" + encodeURIComponent(lbl) + "&path=" + encodeURIComponent(path) + afterParam);
            diffBox.textContent = "";
            diffBox.appendChild(el("div", { className: "mono-sm", style: "margin-bottom:6px" }, path + (d.truncated ? "（已截断至 2000 行）" : "")));
            const wrap = el("div", { className: "diff-wrap" }, renderDiffTable(d.diff || ""));
            diffBox.appendChild(wrap);
          } catch (e) { diffBox.textContent = "加载失败：" + e.message; }
        };
        for (const ch of data.changes) {
          const btn = el("button", { type: "button", className: "diff-file-btn" },
            el("span", null, ch.status + "  " + ch.path),
            el("span", { className: "mono-sm no-wrap" }, "+" + ch.added + " / -" + ch.deleted)
          );
          btn.addEventListener("click", () => showFileDiff(ch.path, btn));
          fileBtns.push(btn);
          list.appendChild(btn);
        }
        body.append(list, diffBox);
        showFileDiff(data.changes[0].path, fileBtns[0]);
      } else if (drawerTab === "session") {
        tb.hidden = false;
        for (const r of ["implementer", "verifier"]) {
          tb.appendChild(el("button", { className: "sm" + (drawerRole === r ? " primary" : ""), onClick: () => { drawerRole = r; loadDrawer(); } }, CN[r]));
        }
        const data = await api("GET", base + "/session?role=" + encodeURIComponent(drawerRole));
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
        if (isHist) {
          body.appendChild(el("div", { className: "mono-sm", style: "margin-top:10px" }, "历史归档仅支持只读回看。"));
        } else {
          if (pendingSay && pendingSay.role === drawerRole) {
            body.appendChild(el("div", { className: "chat-bubble in" },
              el("div", { className: "chat-meta" }, "→ 追问 · 已发送"),
              el("div", null, pendingSay.text)
            ));
            body.appendChild(el("div", { className: "chat-bubble pending" }, "● " + CN[drawerRole] + " 思考并回复中，完成后将自动刷新…"));
          }
          const canSay = state && !state.running && !pendingSay && state.sessions && state.sessions[drawerRole];
          const inp = el("textarea", { rows: "2", placeholder: canSay ? ("向" + CN[drawerRole] + "追问（不改变流程，⌘/Ctrl+Enter 发送）…") : (pendingSay ? "等待上一条追问回复…" : "仅空闲且已有会话时可追问"), disabled: !canSay });
          const doDrawerSay = async () => {
            const txt = inp.value.trim(); if (!txt) return;
            try {
              await api("POST", D.apiBase() + "/say", { role: drawerRole, text: txt });
              pendingSay = { role: drawerRole, text: txt };
              inp.value = "";
              toast("已发送追问，等待回复…");
              loadDrawer();
            } catch (e) { toast(e.message); }
          };
          inp.addEventListener("keydown", (e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); doDrawerSay(); }
          });
          const btn = el("button", { className: "primary sm", disabled: !canSay, onClick: doDrawerSay }, "发送追问");
          body.appendChild(el("div", { className: "banner-inline", style: "margin-top:12px" }, inp, btn));
        }
      } else if (drawerTab === "log") {
        tb.hidden = false;
        let onlyErr = false;
        const logContainer = el("div");
        const renderLogData = (data) => {
          logContainer.textContent = "";
          if (data.truncated_file) {
            logContainer.appendChild(el("div", { className: "mono-sm", style: "margin-bottom:6px" }, "（日志文件较大，已仅读取尾部 2 MiB 内容）"));
          }
          if (logViewMode === "structured") {
            const entries = parseStructuredLog(data.text || "", onlyErr);
            if (!entries.length) {
              logContainer.appendChild(el("div", { className: "empty-hint" }, onlyErr ? "未发现错误行。" : "暂无原始日志。"));
              return;
            }
            const wrap = el("div", { className: "log-list" });
            for (const it of entries) {
              wrap.appendChild(el("div", { className: "log-entry" + (it.err ? " err" : "") },
                el("span", { className: "log-tag" }, it.tag),
                el("span", { className: "log-text" }, it.text)
              ));
            }
            logContainer.appendChild(wrap);
          } else {
            const txt = onlyErr ? ((data.error_lines || []).join("\n") || "（未发现错误行）") : (data.text || "（暂无原始日志）");
            logContainer.appendChild(el("pre", { className: "banner-pre", style: "max-height:none" }, txt));
          }
        };
        for (const r of ["implementer", "verifier"]) {
          tb.appendChild(el("button", { className: "sm" + (drawerRole === r ? " primary" : ""), onClick: () => { drawerRole = r; loadDrawer(); } }, CN[r]));
        }
        const data = await api("GET", base + "/log?role=" + encodeURIComponent(drawerRole) + "&lines=400");
        const btnStruct = el("button", { type: "button", className: "tab-chip" + (logViewMode === "structured" ? " active" : ""), onClick: () => { logViewMode = "structured"; btnStruct.classList.add("active"); btnRaw.classList.remove("active"); renderLogData(data); } }, "结构化摘要");
        const btnRaw = el("button", { type: "button", className: "tab-chip" + (logViewMode === "raw" ? " active" : ""), onClick: () => { logViewMode = "raw"; btnRaw.classList.add("active"); btnStruct.classList.remove("active"); renderLogData(data); } }, "原始文本");
        const chk = el("input", { type: "checkbox", onChange: (e) => { onlyErr = e.target.checked; renderLogData(data); } });
        tb.append(btnStruct, btnRaw, el("label", { className: "check-row", style: "margin:0 0 0 auto" }, chk, "只看错误行"));
        body.textContent = "";
        renderLogData(data);
        body.appendChild(logContainer);
      }
    } catch (err) {
      body.textContent = "无法加载：" + err.message;
    }
  }

  function openDrawerTab(card, tab, ctx) {
    drawerCtx = ctx ? { ...ctx, card } : { mode: "live", hid: null, card };
    selectedLabel = card.label;
    if (card.role) drawerRole = card.role;
    drawerTab = tab || "report";
    $("drawer").classList.add("open");
    $("drawer").setAttribute("aria-hidden", "false");
    if ($("drawer-backdrop")) $("drawer-backdrop").classList.add("open");
    if (drawerCtx.mode === "live") renderTimeline();
    loadDrawer();
  }

  function closeDrawer() {
    selectedLabel = null;
    $("drawer").classList.remove("open");
    $("drawer").setAttribute("aria-hidden", "true");
    if ($("drawer-backdrop")) $("drawer-backdrop").classList.remove("open");
    if (drawerCtx.mode === "live") renderTimeline();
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
    const paintTimeline = () => { if (isLive) renderTimeline(); else scheduleTimelineRender(); };

    if (t === "run_started") {
      pauseRequested = false;
      if (state) Object.assign(state, { status: "running", max_rounds: ev.max_rounds, pause_each: ev.pause_each, pause_mode: ev.pause_mode || "never", stage: ev.stage || 1, stages: ev.stages || [] });
      if (isLive) { renderHeader(); renderNextBanner(); scheduleRefresh(); }
      paintTimeline();
    } else if (t === "stage_started") {
      if (state) state.stage = ev.stage;
      if (isLive) { renderHeader(); scheduleRefresh(); }
      paintTimeline();
    } else if (t === "stage_passed") {
      if (state) {
        state.stage_log = (state.stage_log || []).filter((x) => Number(x.stage) !== Number(ev.stage));
        state.stage_log.push({ stage: ev.stage, title: ev.title, rounds: ev.rounds, report: ev.report });
      }
      expandedStages.delete(Number(ev.stage));
      if (isLive) { renderHeader(); scheduleRefresh(); }
      paintTimeline();
    } else if (t === "turn_started") {
      activeStart[ev.role] = ev.ts || Date.now() / 1000;
      lastActivityAt[ev.role] = activeStart[ev.role];
      const dispRnd = ev.round > 0 ? ev.round : 1;
      if (state && ev.kind !== "say" && dispRnd > (state.round || 0)) state.round = dispRnd;
      cards.set(ev.label, { label: ev.label, stage: ev.stage || 1, role: ev.role, round: ev.round, kind: ev.kind, cli: ev.cli, model: ev.model, state: "running" });
      const divPrefix = ((state && (state.stages || []).length >= 2) ? ("阶段 " + (ev.stage || 1) + " · ") : "") + "第 " + dispRnd + " 轮 · " + cardTitle(ev);
      appendLiveDivider(ev.role, divPrefix);
      paintTimeline();
      if (isLive) { updateTimers(); renderHeader(); renderNextBanner(); }
    } else if (t === "activity") {
      appendActivity(ev.role, ev.tool, ev.detail);
    } else if (t === "turn_finished") {
      activeStart[ev.role] = null;
      lastActivityAt[ev.role] = null;
      const prev = cards.get(ev.label) || {};
      cards.set(ev.label, { ...ev, stage: ev.stage || prev.stage || 1, kind: ev.kind || prev.kind, state: "done" });
      paintTimeline();
      if (isLive) {
        updateTimers();
        scheduleRefresh();
        if (ev.kind === "say") {
          pendingSay = null;
          if ($("drawer").classList.contains("open") && drawerCtx.mode === "live" && drawerTab === "session") {
            loadDrawer();
          }
        }
      }
    } else if (t === "warning") {
      notices.push({ seq: ev.seq, level: "warning", message: ev.message });
      paintTimeline();
    } else if (t === "waiting") {
      pauseRequested = false; pendingExpanded = false; pendingRole = "implementer";
      if (state) { state.status = "waiting"; state.waiting = { desc: ev.desc, to: ev.to, round: ev.round, stage: ev.stage, stage_switch: ev.stage_switch, prev_stage: ev.prev_stage }; }
      if (isLive) { renderHeader(); renderNextBanner(); notifyStatus("waiting", ev.desc); scheduleRefresh(); }
    } else if (t === "blocked") {
      if (state) { state.status = "blocked"; state.blocked_role = ev.role; }
      if (isLive) { renderHeader(); renderNextBanner(); notifyStatus("blocked", (CN[ev.role] || ev.role) + "等待人工回复"); scheduleRefresh(); }
    } else if (t === "stopped") {
      pauseRequested = false; activeStart.implementer = activeStart.verifier = null; lastActivityAt.implementer = lastActivityAt.verifier = null;
      pendingSay = null;
      for (const c of cards.values()) if (c.state === "running") c.state = "stopped";
      if (state) state.status = "stopped";
      paintTimeline();
      if (isLive) { updateTimers(); renderHeader(); renderNextBanner(); scheduleRefresh(); }
    } else if (t === "error") {
      activeStart.implementer = activeStart.verifier = null; lastActivityAt.implementer = lastActivityAt.verifier = null;
      pendingSay = null;
      notices.push({ seq: ev.seq, level: "error", message: ev.message });
      paintTimeline();
      if (isLive) { updateTimers(); notifyStatus("error", ev.message); scheduleRefresh(); }
    } else if (t === "run_finished") {
      pauseRequested = false; activeStart.implementer = activeStart.verifier = null; lastActivityAt.implementer = lastActivityAt.verifier = null;
      if (state) { state.status = ev.status; state.round = ev.round; if (ev.usage) state.usage = ev.usage; }
      if (isLive) {
        updateTimers(); renderHeader(); renderNextBanner();
        if (["done", "max_rounds", "error"].includes(ev.status)) notifyStatus(ev.status, "第 " + ev.round + " 轮");
        scheduleRefresh();
      }
    } else if (t === "check_started") {
      activeCheckBuf[ev.name] = [];
      checkCards.set(ev.name, { name: ev.name, running: true, output: "", exit_code: null });
      renderTimeline();
      if (isLive) scheduleRefresh();
    } else if (t === "check_output") {
      const buf = activeCheckBuf[ev.name] || (activeCheckBuf[ev.name] = []);
      for (const ln of String(ev.line || "").split("\n")) {
        buf.push(ln);
        if (buf.length > 200) buf.shift();
      }
      const text = buf.join("\n");
      checkCards.set(ev.name, { name: ev.name, running: true, output: text, exit_code: null });
      // Targeted DOM update instead of rebuilding the entire timeline
      const pre = checkPreNodes.get(ev.name);
      if (pre) {
        pre.textContent = text;
        pre.scrollTop = pre.scrollHeight;
      } else {
        paintTimeline();
      }
    } else if (t === "check_finished") {
      checkCards.set(ev.name, { name: ev.name, running: false, output: ev.output || "", exit_code: ev.exit_code });
      renderTimeline();
      if (isLive) scheduleRefresh();
    } else if (t === "handoff") {
      if (isLive) scheduleRefresh();
    }
  }

  // 归档（重置 / 新任务）后事件序号从 1 重新计数：清空本地状态并重新加载，避免旧序号挡住新事件
  function handleReset() {
    loadRunView(true);
  }

  async function probeConnection() {
    try {
      await api("GET", "/api/settings");
      connDead = false;
      if (D.hideConnBanner) D.hideConnBanner();
    } catch (err) {
      if (err && err.status === 403) {
        connDead = true;
        if (es) { es.close(); es = null; }
        if (D.showConnBanner) D.showConnBanner("error", "本地服务已重启，当前页面鉴权 token 已失效，请重新加载页面。", false);
      } else {
        connDead = true;
        if (D.showConnBanner) D.showConnBanner("warn", "与本地服务连接已断开，正在尝试重连…", true);
      }
    }
  }

  function connectSSE() {
    if (typeof EventSource === "undefined") return;
    if (es) { es.close(); es = null; }
    if (!D.pid && !D.DEFAULT_PID) return;
    es = new EventSource(D.apiBase() + "/events?token=" + encodeURIComponent(D.TOKEN) + "&since=" + seenSeq);
    es.onopen = () => {
      clearTimeout(connTimer);
      connDead = false;
      if (D.hideConnBanner) D.hideConnBanner();
    };
    es.onerror = () => {
      clearTimeout(connTimer);
      connTimer = setTimeout(probeConnection, 2500);
    };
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
      gateDraft = "";
      await refreshStateOnly();
    } catch (err) { toast(err.message); }
  }

  async function doStop() {
    try { await api("POST", D.apiBase() + "/stop", {}); toast("正在停止…"); }
    catch (err) { toast(err.message); }
  }

  async function handleComposerSend() {
    const comp = $("composer"), mode = comp.getAttribute("data-mode"), text = comp.value.trim();
    if (!text) return;
    try {
      if (mode === "say") {
        const role = $("say-role").value;
        await api("POST", D.apiBase() + "/say", { role, text });
        comp.value = "";
        pendingSay = { role, text };
        toast("已向" + (CN[role] || role) + "发送提问，请留意时间线或会话抽屉");
      }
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
      pop.appendChild(el("div", { className: "cmd-row" }, el("span", { className: "mono-sm no-wrap" }, CN[r] || r), el("code", { className: "cmd-code" }, cmds[r]), btn));
    }
  }

  async function loadRunView(resetLocal) {
    if (resetLocal) {
      cards.clear(); notices.length = 0; checkCards.clear(); checkPreNodes.clear(); expandedStages.clear();
      seenSeq = initialSeq = 0; pendingData = null; pendingSay = null; clearLivePanes(); closeDrawer();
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
      if (pop && !pop.hidden && !pop.contains(e.target) && e.target !== $("btn-more") && e.target !== $("btn-takeover")) pop.hidden = true;
    }
  });
  $("composer-send").addEventListener("click", handleComposerSend);
  // U12: Cmd/Ctrl + Enter sends, Enter inserts newline
  $("composer").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); handleComposerSend(); }
  });
  $("drawer-close").addEventListener("click", closeDrawer);
  if ($("drawer-backdrop")) $("drawer-backdrop").addEventListener("click", closeDrawer);
  if ($("bg-run-pill")) $("bg-run-pill").addEventListener("click", () => { if (D.pid) D.go("#/p/" + D.pid + "/run"); });
  if ($("btn-conn-retry")) $("btn-conn-retry").addEventListener("click", () => { connDead = false; connectSSE(); refreshStateOnly().catch(() => {}); });
  if (typeof document.querySelectorAll === "function") {
    for (const btn of document.querySelectorAll("[data-mtab-btn]")) {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-mtab-btn");
        if ($("run-grid")) $("run-grid").setAttribute("data-mtab", target);
        for (const b of document.querySelectorAll("[data-mtab-btn]")) b.classList.toggle("active", b === btn);
      });
    }
  }
  for (const t of ["report", "sent", "changes", "session", "log"]) {
    $("tab-" + t).addEventListener("click", () => { drawerTab = t; loadDrawer(); });
  }
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

  D.run = {
    load: loadRunView,
    getState: () => state,
    closeSSE: () => { clearTimeout(connTimer); if (es) { es.close(); es = null; } },
    openDrawerTab,
    buildRoundGroups,
    buildStageTimeline,
  };
})();
