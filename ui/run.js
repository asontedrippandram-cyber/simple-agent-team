(() => {
  "use strict";
  const D = window.Duet;
  const { $, el, api, setMarkdown, toast, fmtK, fmtHit, CN, STATUS_TEXT } = D;
  const TITLE_PREFIX = { waiting: "⏸ ", blocked: "⛔ ", done: "✅ ", max_rounds: "⏹ ", error: "✖ " };

  let stateSeq = 0;
  let state = null, seenSeq = 0, initialSeq = 0, es = null, refreshTimer = null, timelineTimer = null;
  let pauseRequested = false, selectedLabel = null, drawerTab = "report", drawerRole = "implementer";
  let drawerCtx = { mode: "live", hid: null };
  let pendingData = null, pendingExpanded = false, pendingRole = "implementer", activeCheckBuf = {};
  let logViewMode = "structured";
  let pendingSay = null;
  let connTimer = null;
  let lastBannerKey = null, bannerComposing = false, bannerRenderPending = false;
  let curEvStage = 1, curEvRound = 1;
  // 横幅按需重绘，仍保留草稿变量以跨状态或切换后恢复
  let noteDraft = "", gateDraft = "", replyDraft = "";
  const cards = new Map(), notices = [], checkCards = new Map(), checkPreNodes = new Map();
  const userExpandedStages = new Set();

  function isSubmitKey(e, opts) {
    if (typeof D.isSubmitKey === "function") return D.isSubmitKey(e, opts);
    if (!e || e.isComposing || e.keyCode === 229 || e.key === "Process") return false;
    if (e.key !== "Enter") return false;
    return opts && opts.multiline ? Boolean(e.metaKey || e.ctrlKey) : (!e.shiftKey && !e.altKey && !e.metaKey && !e.ctrlKey);
  }

  function activeDisplayRound() {
    if (!state) return 0;
    const curStage = Number(state.stage || 1);
    let maxRun = 0;
    for (const c of cards.values()) {
      if (c.state === "running" && c.kind !== "say" && Number(c.stage || 1) === curStage) {
        maxRun = Math.max(maxRun, Number(c.round || 1));
      }
    }
    if (maxRun) return maxRun;
    return (state.status === "running" && (state.round || 0) === 0) ? 1 : (state.round || 0);
  }

  function notifyStatus(st, detail) {
    if (D.settings && D.settings.notifications === false) return;
    if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
    try { new Notification("双轨同行 · " + (STATUS_TEXT[st] || st), { body: detail || "" }); } catch (_) {}
  }

  function shortStageTitle(title, num) {
    const cleaned = String(title || "").replace(/^(?:阶段|phase|stage)\s*\d+\s*[:：.、·\-—]?\s*/i, "").trim();
    return cleaned || ("阶段 " + num);
  }

  function renderStages() {
    const bar = $("stages"), stages = (state && state.stages) || [];
    bar.textContent = "";
    if (stages.length < 2) { bar.hidden = true; return; }
    bar.hidden = false;
    const cur = Number((state && state.stage) || 1);
    const passed = new Set(((state && state.stage_log) || []).map((x) => Number(x.stage)));
    const allDone = state && state.status === "done";
    stages.forEach((title, idx) => {
      const n = idx + 1;
      const st = (allDone || passed.has(n) || n < cur) ? "passed" : (n === cur ? "current" : "todo");
      if (idx > 0) bar.appendChild(el("span", { className: "stage-arrow" }));
      bar.appendChild(el("button", {
        className: "stage-step", "data-stage": n, "data-state": st,
        title: "定位到方案 · " + title, "aria-label": "定位到方案 · " + title,
        onClick: () => D.workspace.locateStage(idx, true)
      },
        el("b", null, st === "passed" ? "✓" : String(n)), el("span", null, shortStageTitle(title, n))));
    });
  }

  function renderHeader() {
    if (!state) return;
    const st = state.status || "idle";
    $("project-name").textContent = state.project_name || "未选择项目";
    $("project-name").title = state.workdir || "";
    const impl = (state.agents && state.agents.implementer) || { cli: "claude", model: "", effort: "" };
    const ver = (state.agents && state.agents.verifier) || { cli: "codex", model: "", effort: "" };
    const fmtAg = (a) => {
      const base = a.model ? (a.cli + ":" + a.model) : a.cli;
      if (!a.effort) return base;
      const tail = "-" + a.effort.toLowerCase();
      return (a.model && a.model.toLowerCase().endsWith(tail)) ? base : (base + " · " + a.effort);
    };
    const pair = $("agents-pair");
    pair.textContent = "";
    for (const [role, agent] of [["implementer", impl], ["verifier", ver]]) {
      const label = role === "implementer" ? "实施" : "验证";
      const txt = fmtAg(agent);
      pair.appendChild(el("button", {
        type: "button", className: "agent-chip", "data-role": role,
        title: "点击动态切换" + CN[role] + "的 Agent、模型或思考等级（当前：" + txt + "）",
        onClick: () => D.openRolesDialog && D.openRolesDialog(role)
      }, label, el("b", null, txt)));
    }
    pair.appendChild(el("button", {
      type: "button", className: "plain agent-tune",
      title: "在运行或暂停中动态调整角色（Agent、模型与思考等级）",
      onClick: () => D.openRolesDialog && D.openRolesDialog()
    }, "调整角色"));
    D.monitor.update(state);
    D.planProgress.refresh();
    const item = document.querySelector('.project-item[aria-current="true"]');
    if (item) {
      item.dataset.status = st;
      item.title = state.workdir + " · " + (STATUS_TEXT[st] || st);
      item.querySelector("i")?.setAttribute("aria-label", STATUS_TEXT[st] || st);
    }
    const stages = state.stages || [];
    const dispRound = activeDisplayRound();
    const roundText = dispRound ? ("第 " + dispRound + "/" + (state.max_rounds || 5) + " 轮") : "待开始";
    $("round").textContent = stages.length >= 2 ? ("阶段 " + (state.stage || 1) + "/" + stages.length + " · " + roundText) : roundText;

    $("status").setAttribute("data-status", st);
    $("status-text").textContent = STATUS_TEXT[st] || st;
    // Non-run view background status pill
    const bgPill = $("bg-run-pill"), bgText = $("bg-run-text");
    if (bgPill && bgText) {
      const showBg = ["running", "waiting", "blocked"].includes(st);
      bgPill.hidden = !showBg;
      if (showBg) {
        bgPill.setAttribute("data-status", st);
        bgText.textContent = (STATUS_TEXT[st] || st) + " · 回到工作台";
      }
    }

    document.title = (TITLE_PREFIX[st] || "") + "双轨同行 · Tandem" + (state.project_name ? " · " + state.project_name : "");
    const u = state.usage || {};
    $("cache-summary").textContent = "缓存命中 实施 " + fmtHit(u.implementer) + " · 验证 " + fmtHit(u.verifier);
    $("cache-summary").hidden = !u.implementer?.in && !u.verifier?.in;
    const idle = st === "idle" && !state.lock;
    $("run-panel").classList.toggle("idle", idle);
    $("round").hidden = idle;
    $("btn-pause").hidden = st !== "running";
    $("btn-stop").hidden = st !== "running" && !state.running;
    if (["waiting", "blocked"].includes(st)) $("btn-stop").hidden = true;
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
    comp.title = ph;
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
      if (!any) { comp.placeholder = "尚无可用会话"; comp.title = "尚无可用会话"; }
    } else {
      comp.disabled = sendBtn.disabled = true;
      showFooter = false;
    }
    if (footer) footer.hidden = !showFooter;
    D.workspace?.updateContext(state);
  }

  async function refreshPending() {
    if (!state) return;
    const pid = D.pid;
    const data = await api("GET", D.apiBase() + "/pending").catch(() => null);
    if (pid === D.pid) pendingData = data;
  }

  function bannerRenderKey() {
    if (!state) return "none";
    const st = state.status || "idle";
    const extLocked = Boolean(state.lock && !state.running);
    const hasPlan = Boolean(D.workspace?.plan && D.workspace.plan());
    return JSON.stringify({
      pid: D.pid || "",
      st,
      extLocked,
      lock: extLocked ? [state.lock.mode, state.lock.pid] : null,
      running: Boolean(state.running),
      hasPlan,
      pauseRequested: Boolean(pauseRequested),
      queued_notes: state.queued_notes || [],
      waiting: state.waiting || null,
      stage: state.stage || 1,
      blocked_role: state.blocked_role || "",
      blocked_info: state.blocked_info || null,
      blocked_tail: state.blocked_tail || "",
      pending: state.pending || null,
      pendingExpanded: Boolean(pendingExpanded),
      pendingRole,
      pendingMsg: pendingData?.msg || "",
      pendingVerMsg: pendingData?.verifier_msg || "",
      max_rounds: state.max_rounds || 5,
      last_error: state.last_error || null,
      error_log_tail: state.error_log_tail || "",
      stage_log: state.stage_log || [],
      round: state.round || 0,
      plan_edited: Boolean(state.plan_edited),
      checks: (state.checks || []).map((c) => c.name),
      check_running: Boolean(state.check_running),
    });
  }

  const bannerBoxInit = $("next-banner");
  if (bannerBoxInit && typeof bannerBoxInit.addEventListener === "function") {
    bannerBoxInit.addEventListener("compositionstart", () => { bannerComposing = true; });
    bannerBoxInit.addEventListener("compositionend", () => {
      bannerComposing = false;
      if (bannerRenderPending) {
        bannerRenderPending = false;
        renderNextBanner();
      }
    });
  }

  function renderNextBanner(force) {
    const box = $("next-banner");
    if (bannerComposing && !force) {
      bannerRenderPending = true;
      return;
    }
    if (!state) {
      lastBannerKey = null;
      box.textContent = "";
      return;
    }
    const key = bannerRenderKey();
    if (!force && key === lastBannerKey && box.children && box.children.length > 0) return;
    lastBannerKey = key;
    const st = state.status || "idle";
    const newTask = () => D.workspace.newTask();
    if (st !== "running") noteDraft = "";
    if (st !== "waiting") { gateDraft = ""; pendingRole = "implementer"; }
    if (st !== "blocked") replyDraft = "";
    const focused = box.contains?.(document.activeElement) && box.dataset.status === st
      ? document.activeElement : null;
    const restoreFocus = (target) => {
      if (!focused || focused.tagName !== target.tagName) return;
      target.focus({ preventScroll: true });
      if (typeof focused.selectionStart === "number" && typeof focused.selectionEnd === "number") {
        try { target.setSelectionRange(focused.selectionStart, focused.selectionEnd); } catch (_) {}
      }
    };
    box.setAttribute("data-status", st);
    box.textContent = "";

    const extLocked = Boolean(state.lock && !state.running);
    if (extLocked) {
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "外部实例运行中（" + state.lock.mode + ", pid=" + state.lock.pid + "）"),
        el("button", { className: "primary", onClick: () => loadRunView().catch(err => D.notifyError(err)) }, "刷新状态")
      ));
      return;
    }

    const checks = state.checks || [];
    const runCheckBtn = (c) => el("button", {
      className: "sm", disabled: Boolean(state.check_running),
      onClick: async () => {
        try { await api("POST", D.apiBase() + "/checks/" + encodeURIComponent(c.name) + "/run", {}); toast("开始检查：" + c.name); }
        catch (e) { D.notifyError(e); }
      }
    }, "检查 · " + c.name);

    const planEditedWarn = (state.plan_edited && ["stopped", "error", "max_rounds", "blocked"].includes(st))
      ? el("div", { className: "event-note warning" }, "⚠ 方案文件在任务开始后被修改。「继续任务」使用的是任务开始时的方案版本；想按新方案执行请新建任务。")
      : null;

    if (state.running && !["running", "waiting", "blocked"].includes(st)) {
      box.appendChild(el("div", {className: "banner-title"}, "正在等待角色回复…"));
      return;
    }
    if (st === "idle") {
      const hasPlan = Boolean(D.workspace?.plan());
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, hasPlan ? "准备开始协作" : "先准备一份方案"),
        el("button", { className: "primary", onClick: () => hasPlan ? D.workspace.newTask() : D.workspace.createPlan() },
          hasPlan ? "新建任务" : "新建方案")
      ));
    } else if (st === "running") {
      const noteInput = el("input", {
        type: "text",
        placeholder: "补充说明，将在下次转交时发送…",
        value: noteDraft,
        onInput: (e) => { noteDraft = e.target.value; if (noteInput.value !== noteDraft) noteInput.value = noteDraft; }
      });
      const submitNote = async () => {
        const txt = noteInput.value.trim();
        if (!txt) { toast("请先输入补充说明"); noteInput.focus(); return; }
        try {
          await api("POST", D.apiBase() + "/note", { text: txt });
          noteDraft = "";
          toast("已附加到下一条待发消息");
          await refreshStateOnly();
        } catch (e) { D.notifyError(e); }
      };
      noteInput.addEventListener("keydown", (e) => {
        if (isSubmitKey(e, { multiline: false })) { e.preventDefault(); submitNote(); }
      });
      if (pauseRequested) box.appendChild(el("span", {className:"banner-title"}, "已请求本轮后暂停"));
      const qnotes = state.queued_notes || [];
      if (qnotes.length) {
        const list = el("div", { className: "queued-list" }, el("span", { className: "mono-sm" }, "将附加到下一条消息："));
        qnotes.forEach((txt, idx) => {
          list.appendChild(el("span", { className: "queued-chip" },
            txt.length > 40 ? txt.slice(0, 40) + "…" : txt,
            el("button", { title: "撤回", onClick: async () => {
              try { await api("DELETE", D.apiBase() + "/notes/" + idx); await refreshStateOnly(); toast("已撤回"); }
              catch (e) { D.notifyError(e); }
            } }, "×")
          ));
        });
        box.appendChild(list);
      }
      box.appendChild(el("div", { className: "banner-inline" },
        noteInput,
        el("button", { className: "primary sm", onClick: submitNote }, "附加")
      ));
      restoreFocus(noteInput);
    } else if (st === "waiting") {
      const w = state.waiting || {};
      const isSwitch = Boolean(w.stage_switch && w.prev_stage);
      const title = isSwitch
        ? ("阶段回顾：第 " + w.prev_stage.stage + " 阶段「" + w.prev_stage.title + "」已通过（" + w.prev_stage.rounds + " 轮）")
        : ("⏸ " + (w.desc || "等待确认发送"));
      const noteInput = el("input", { type: "text", placeholder: "附加补充说明（可选，按 Enter 确认）…", value: gateDraft, onInput: (e) => { gateDraft = e.target.value; if (noteInput.value !== gateDraft) noteInput.value = gateDraft; } });
      noteInput.addEventListener("keydown", (e) => {
        if (isSubmitKey(e, { multiline: false })) { e.preventDefault(); doContinue(noteInput.value.trim() ? { note: noteInput.value.trim() } : {}); }
      });
      const primaryLabel = isSwitch ? ("进入阶段 " + (state.stage || 2)) : "确认发送";
      const acts = el("div", { className: "banner-actions" });
      if (isSwitch && w.prev_stage.report) {
        const repFile = w.prev_stage.report.split("/").pop();
        const repLbl = repFile.replace(/\.md$/, "");
        acts.appendChild(el("button", { className: "sm", onClick: () => openDrawerTab({ label: repLbl, role: "verifier", report: repFile, sent: repLbl + ".in.md" }, "report") }, "查看结论"));
        acts.appendChild(el("button", { className: "sm", onClick: () => openDrawerTab({ label: "all", role: "implementer" }, "changes") }, "查看改动"));
        for (const c of checks) acts.appendChild(runCheckBtn(c));
      }
      acts.appendChild(el("button", { className: "sm", onClick: () => D.openRolesDialog && D.openRolesDialog() }, "调整角色"));
      acts.appendChild(el("button", { className: "sm danger", onClick: doStop }, "停止"));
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
      restoreFocus(noteInput);
    } else if (st === "blocked") {
      const who = CN[state.blocked_role] || "角色";
      const replyInput = el("textarea", { rows: "2", placeholder: "输入给" + who + "的回复（⌘/Ctrl+Enter 提交）…", value: replyDraft, onInput: (e) => { replyDraft = e.target.value; if (replyInput.value !== replyDraft) replyInput.value = replyDraft; } });
      const submitReply = async () => {
        const txt = replyInput.value.trim();
        if (!txt) { toast("请输入回复内容"); replyInput.focus(); return; }
        try { await api("POST", D.apiBase() + "/reply", { text: txt }); replyDraft = ""; toast("已发送回复"); await refreshStateOnly(); }
        catch (e) { D.notifyError(e); }
      };
      replyInput.addEventListener("keydown", (e) => {
        if (isSubmitKey(e, { multiline: true })) { e.preventDefault(); submitReply(); }
      });
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "⛔ 等待你的决策（来自" + who + "）"),
        el("div", { className: "banner-actions" },
          el("button", { className: "sm", onClick: () => D.openRolesDialog && D.openRolesDialog(state.blocked_role || "implementer") }, "调整角色"),
          el("button", { className: "sm", onClick: () => openDrawerTab({ label: "session", role: state.blocked_role || "implementer" }, "session") }, "查看完整报告"),
          el("button", { className: "sm danger", onClick: doStop }, "停止"),
          el("button", { className: "primary", onClick: submitReply }, "回复并继续")
        )
      ));
      const bInfo = state.blocked_info;
      if (bInfo && bInfo.summary) {
        const card = el("div", { className: "blocked-decision md-body" });
        setMarkdown(card, bInfo.summary);
        box.appendChild(card);
        if (Array.isArray(bInfo.quick_replies) && bInfo.quick_replies.length) {
          const qr = el("div", { className: "quick-replies" }, el("span", { className: "mono-sm" }, "快捷填入："));
          for (const opt of bInfo.quick_replies) {
            qr.appendChild(el("button", {
              type: "button", className: "quick-reply-chip",
              onClick: () => { replyInput.value = opt; replyDraft = opt; replyInput.focus(); }
            }, opt));
          }
          box.appendChild(qr);
        }
      } else if (state.blocked_tail) {
        box.appendChild(el("pre", { className: "banner-pre" }, state.blocked_tail));
      }
      if (planEditedWarn) box.appendChild(planEditedWarn);
      box.appendChild(el("div", { className: "banner-inline" }, replyInput));
      restoreFocus(replyInput);
      return;
    } else if (st === "stopped") {
      const next = state.pending ? "下一步 · " + (CN[state.pending.role] || "双方协作") : "等待继续";
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, next),
        el("div", { className: "banner-actions" },
          state.pending ? el("button", { className: "plain text-action", onClick: async () => { await refreshPending(); pendingExpanded = !pendingExpanded; renderNextBanner(); } }, pendingExpanded ? "收起消息" : "待发消息") : null,
          el("button", { onClick: newTask }, "新建任务"),
          el("button", { className: "primary", onClick: () => doContinue({}) }, "继续任务")
        )
      ));
      if (pendingExpanded && pendingData && pendingData.msg) box.appendChild(el("pre", { className: "banner-pre" }, pendingData.msg));
    } else if (st === "max_rounds") {
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "⏹ 阶段 " + (state.stage || 1) + " 已用完 " + (state.max_rounds || 5) + " 轮，仍未通过"),
        el("div", { className: "banner-actions" },
          el("button", { onClick: () => { $("dlg-add-rounds").value = "2"; $("rounds-dialog").showModal(); } }, "自定义轮数"),
          el("button", { onClick: newTask }, "新建任务"),
          el("button", { className: "primary", onClick: () => doContinue({ rounds: (state.max_rounds || 5) + 2 }) }, "再给 2 轮")
        )
      ));
    } else if (st === "error") {
      const errRole = (state.last_error && state.last_error.role) || "implementer";
      const errMsg = (state.last_error && state.last_error.message) || "运行出错，请查看原始日志";
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "✖ 出错：" + errMsg),
        el("div", { className: "banner-actions" },
          el("button", { className: "sm", onClick: () => openDrawerTab({ label: "log", role: errRole }, "log") }, "查看原始日志"),
          el("button", { className: "sm", onClick: () => D.openRolesDialog ? D.openRolesDialog(errRole) : D.go("#/p/" + D.pid + "/settings") }, "调整角色"),
          el("button", { className: "primary", onClick: () => doContinue({}) }, "重试")
        )
      ));
      if (state.error_log_tail) box.appendChild(el("pre", { className: "banner-pre" }, state.error_log_tail));
    } else if (st === "done") {
      const stageTxt = (state.stage_log && state.stage_log.length)
        ? state.stage_log.map((x) => "阶段" + x.stage + ":" + x.rounds + "轮").join(" · ")
        : ("共 " + (state.round || 0) + " 轮");
      const acts = el("div", { className: "banner-actions" });
      for (const c of checks) acts.appendChild(runCheckBtn(c));
      acts.appendChild(el("button", { onClick: newTask }, "新建任务"));
      acts.appendChild(el("button", { className: "primary", onClick: () => openDrawerTab({ label: "all", role: "implementer" }, "changes") }, "查看改动"));
      box.appendChild(el("div", { className: "banner-row" },
        el("span", { className: "banner-title" }, "验证通过 · " + stageTxt),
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

  function renderNoticeNode(n) {
    const src = "阶段 " + (n.stage || 1) + " · 第 " + (n.round || 1) + " 轮";
    return el("div", { className: "event-note " + n.level, "data-stage": n.stage || 1, "data-round": n.round || 1 },
      (n.level === "warning" ? "⚠ " : "✖ ") + "[" + src + "] " + n.message);
  }

  function buildRoundGroups(list, onCardClick, stageNotices) {
    const out = [], groups = new Map();
    for (const c of list) {
      const r = c.round > 0 ? c.round : 1;
      if (!groups.has(r)) groups.set(r, []);
      groups.get(r).push(c);
    }
    const noticesByRound = new Map();
    for (const n of (stageNotices || [])) {
      const r = n.round > 0 ? n.round : 1;
      if (!noticesByRound.has(r)) noticesByRound.set(r, []);
      noticesByRound.get(r).push(n);
      if (!groups.has(r)) groups.set(r, []);
    }
    for (const r of Array.from(groups.keys()).sort((a, b) => a - b)) {
      const row = el("div", { className: "cards" });
      for (const c of groups.get(r)) {
        let badgeText = "完成", badgeCls = "badge";
        if (c.state === "running") { badgeText = "运行中…"; badgeCls += " running"; }
        else if (c.state === "stopped") badgeText = "已停止";
        else if (c.state === "failed") { badgeText = "调用失败"; badgeCls += " fail"; }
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
          "data-role": c.role,
          title: c.label,
          onClick: c.state === "running"
            ? () => (D.liveConsole ? D.liveConsole.open(c.role) : selectTab("live"))
            : () => onCardClick(c)
        };
        if (c.verdict) attrs["data-verdict"] = c.verdict;
        else if (c.status) attrs["data-status"] = c.status;
        else attrs["data-status"] = c.state === "running" ? "running" : (c.kind === "tests" ? "TESTS" : "DONE");

        row.appendChild(el("button", attrs,
          el("div", { className: "card-top" }, el("span", { className: "card-title" }, cardTitle(c)), el("span", { className: badgeCls }, badgeText)),
          el("div", { className: "card-meta" }, ...metaNodes)
        ));
      }
      const grp = el("div", { className: "round-group", "data-round": r }, el("div", { className: "round-header" }, "第 " + r + " 轮"));
      if (groups.get(r).length) grp.appendChild(row);
      for (const n of (noticesByRound.get(r) || [])) grp.appendChild(renderNoticeNode(n));
      out.push(grp);
    }
    return out;
  }

  function buildStageTimeline(list, stages, stageLog, expandedSet, curStage, status, onCard, onToggleStage, cardLookup, allNotices) {
    const nodes = [];
    const nList = Array.isArray(allNotices) ? allNotices : [];
    if (stages && stages.length >= 2) {
      const logMap = new Map((stageLog || []).map((x) => [Number(x.stage), x]));
      const byStage = new Map();
      const noticesByStage = new Map();
      for (const c of list) {
        const s = Number(c.stage) || 1;
        if (!byStage.has(s)) byStage.set(s, []);
        byStage.get(s).push(c);
      }
      for (const n of nList) {
        const s = Number(n.stage) || 1;
        if (!noticesByStage.has(s)) noticesByStage.set(s, []);
        noticesByStage.get(s).push(n);
        if (!byStage.has(s)) byStage.set(s, []);
      }
      const cs = Number(curStage || 1);
      if (!byStage.has(cs) && status && status !== "idle") byStage.set(cs, []);
      for (const s of Array.from(byStage.keys()).sort((a, b) => a - b)) {
        const title = stages[s - 1] || ("阶段 " + s);
        const log = logMap.get(s);
        const sec = el("div", { className: "stage-section", "data-stage": s });
        const sNotices = noticesByStage.get(s) || [];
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
          if (isOpen) for (const grp of buildRoundGroups(byStage.get(s), onCard, sNotices)) sec.appendChild(grp);
        } else {
          sec.appendChild(el("div", { className: "stage-heading" }, title));
          for (const grp of buildRoundGroups(byStage.get(s), onCard, sNotices)) sec.appendChild(grp);
        }
        nodes.push(sec);
      }
    } else {
      for (const grp of buildRoundGroups(list, onCard, nList)) nodes.push(grp);
    }
    return nodes;
  }

  function renderTimeline() {
    const root = $("timeline");
    root.textContent = "";
    checkPreNodes.clear();
    const list = Array.from(cards.values());
    $("timeline-count").textContent = list.length ? String(list.length) : "";
    if (!list.length && !notices.length && !checkCards.size) {
      root.appendChild(el("div", { className: "empty-hint" }, "还没有轮次记录"));
      return;
    }
    const stages = (state && state.stages) || [];
    const onCard = (c) => openDrawerTab(c, ["failed", "stopped"].includes(c.state) ? "log" : "report");
    const stageNodes = buildStageTimeline(
      list, stages, (state && state.stage_log) || [], userExpandedStages,
      (state && state.stage) || 1, state && state.status,
      onCard,
      (s) => { if (userExpandedStages.has(s)) userExpandedStages.delete(s); else userExpandedStages.add(s); renderTimeline(); },
      (lbl) => cards.get(lbl),
      notices.slice(-12)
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
  }

  function scheduleTimelineRender() {
    if (timelineTimer) return;
    timelineTimer = setTimeout(() => {
      timelineTimer = null;
      renderTimeline();
    }, 25);
  }

  function selectTab(target) {
    $("run-grid").setAttribute("data-mtab", target);
    $("activity-filter").hidden = target !== "live";
    for (const btn of document.querySelectorAll("[data-mtab-btn]")) {
      const active = btn.dataset.mtabBtn === target;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    }
  }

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
          } else if (ev.event === "init" && !onlyErr) {
            const m = (ev.init && ev.init.model) || "";
            rows.push({ tag: "会话", text: "agy 已连接" + (m ? " · " + m : ""), err: false });
          } else if (ev.event === "step_update") {
            const su = ev.step_update || {};
            if (su.step_type === "tool") {
              const ti = su.tool_info || {};
              const nm = su.tool_name || ti.name || "tool";
              const isErr = su.state === "ERROR" || su.state === "FAILED";
              if (!onlyErr || isErr) {
                const p = ti.parameters || {};
                const det = p.CommandLine || p.Path || p.TargetFile || p.Pattern || p.Query || p.command || p.path || "";
                if (su.state === "ACTIVE" || isErr) {
                  rows.push({ tag: isErr ? "错误" : "工具", text: nm + (det ? " " + String(det).slice(0, 180) : ""), err: isErr });
                }
              }
            } else if (su.step_type === "agent_response" && su.text_delta && !onlyErr) {
              rows.push({ tag: "回复", text: String(su.text_delta).slice(0, 300), err: false });
            }
          } else if (ev.event === "result") {
            const r = ev.result || ev;
            const isErr = Boolean(r.error || (r.status && !["success", "SUCCESS"].includes(r.status)));
            if (!onlyErr || isErr) {
              rows.push({ tag: isErr ? "错误" : "结果", text: String(r.error || r.response || r.status || "").slice(0, 400), err: isErr });
            }
          } else if (!t && (ev.status || "response" in ev || ev.conversation_id)) {
            const isErr = Boolean(ev.error || (ev.status && !["success", "SUCCESS"].includes(ev.status)));
            if (!onlyErr || isErr) {
              const interrupted = isErr && (ev.error === "interrupted" || ev.finished_reason === "interrupted");
              const msg = interrupted
                ? "本轮进程已中断（" + String(ev.error || ev.status) + "）"
                : isErr
                  ? String(ev.error || ev.status || "执行失败")
                  : String(ev.response || "执行完成");
              rows.push({ tag: interrupted ? "已中断" : (isErr ? "错误" : "结果"), text: msg.slice(0, 400), err: isErr });
            }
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
            } catch (e) { D.notifyError(e); }
          };
          inp.addEventListener("keydown", (e) => {
            if (isSubmitKey(e, { multiline: true })) { e.preventDefault(); doDrawerSay(); }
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
          const isLiveRunning = !isHist && state && state.status === "running"
            && Array.from(cards.values()).some((card) => card.role === drawerRole && card.state === "running");
          const isNonStreaming = /--output-format\s+json(?:\s|$)/.test(data.text || "");
          const runningHint = () => el("div", { className: "empty-hint", style: "margin-top:8px" },
            isNonStreaming
              ? "当前工具（agy）会在本轮结束后一次性输出完整日志，运行期间暂无逐行输出属于正常现象。"
              : "进程已启动，正在等待输出…");
          if (logViewMode === "structured") {
            const entries = parseStructuredLog(data.text || "", onlyErr);
            if (!entries.length) {
              logContainer.appendChild(onlyErr
                ? el("div", { className: "empty-hint" }, "未发现错误行。")
                : (isLiveRunning ? runningHint() : el("div", { className: "empty-hint" }, "暂无原始日志。")));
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
            if (!onlyErr && isLiveRunning && entries.length <= 1 && entries[0].tag === "命令") {
              logContainer.appendChild(runningHint());
            }
          } else {
            const txt = onlyErr ? ((data.error_lines || []).join("\n") || "（未发现错误行）") : (data.text || "（暂无原始日志）");
            logContainer.appendChild(el("pre", { className: "banner-pre", style: "max-height:none" }, txt));
            if (!onlyErr && isLiveRunning && (data.total_lines || 0) <= 1) {
              logContainer.appendChild(runningHint());
            }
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
    const seq = stateSeq;
    if (!D.pid) return;
    const next = await api("GET", D.apiBase() + "/state");
    if (seq !== stateSeq) return;
    state = next;
    if (state.status === "waiting" || state.status === "stopped") await refreshPending();
    if (seq !== stateSeq) return;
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
    D.monitor.record(ev);
    D.planProgress.record(ev);
    const paintTimeline = () => { if (isLive) renderTimeline(); else scheduleTimelineRender(); };

    if (t === "run_started") {
      pauseRequested = false;
      notices.length = 0;
      userExpandedStages.clear();
      curEvStage = Number(ev.stage || 1);
      curEvRound = 1;
      if (isLive) selectTab("live");
      if (isLive && state) Object.assign(state, { status: "running", max_rounds: ev.max_rounds, pause_each: ev.pause_each, pause_mode: ev.pause_mode || "never", stage: ev.stage || 1, stages: ev.stages || [] });
      if (isLive) { renderHeader(); renderNextBanner(); scheduleRefresh(); }
      paintTimeline();
    } else if (t === "stage_started") {
      curEvStage = Number(ev.stage || 1);
      curEvRound = 1;
      if (isLive && state) { state.stage = ev.stage; state.round = 1; }
      if (isLive) { renderHeader(); scheduleRefresh(); }
      paintTimeline();
    } else if (t === "stage_passed") {
      if (isLive && state) {
        state.stage_log = (state.stage_log || []).filter((x) => Number(x.stage) !== Number(ev.stage));
        state.stage_log.push({ stage: ev.stage, title: ev.title, rounds: ev.rounds, report: ev.report });
      }
      if (isLive) { renderHeader(); scheduleRefresh(); }
      paintTimeline();
    } else if (t === "turn_started") {
      if (ev.stage) curEvStage = Number(ev.stage);
      if (ev.round && ev.kind !== "say") curEvRound = Number(ev.round);
      if (isLive && state && ev.kind !== "say") {
        state.round = ev.round || 1;
        state.status = "running";
      }
      cards.set(ev.label, { label: ev.label, stage: ev.stage || curEvStage || 1, role: ev.role, round: ev.round, kind: ev.kind, cli: ev.cli, model: ev.model, state: "running" });
      paintTimeline();
      if (isLive) { renderHeader(); renderNextBanner(); }
    } else if (t === "turn_failed") {
      const card = cards.get(ev.label);
      if (card) card.state = "failed";
      paintTimeline();
    } else if (t === "turn_finished") {
      const prev = cards.get(ev.label) || {};
      cards.set(ev.label, { ...ev, stage: ev.stage || prev.stage || 1, kind: ev.kind || prev.kind, state: "done" });
      for (let i = notices.length - 1; i >= 0; i--) {
        if (notices[i].retry && notices[i].role === ev.role) notices.splice(i, 1);
      }
      paintTimeline();
      if (isLive) {
        if (ev.kind === "say") {
          pendingSay = null;
          if (state) state.running = false;
          if ($("drawer").classList.contains("open") && drawerCtx.mode === "live" && drawerTab === "session") {
            loadDrawer();
          }
        }
        scheduleRefresh();
      }
    } else if (t === "warning") {
      notices.push({
        seq: ev.seq, level: "warning", message: ev.message,
        retry: Boolean(ev.retry), role: ev.role || "",
        stage: Number(ev.stage || curEvStage || (state && state.stage) || 1),
        round: Number(ev.round || curEvRound || (state && state.round) || 1),
      });
      paintTimeline();
    } else if (t === "waiting") {
      pauseRequested = false; pendingExpanded = false; pendingRole = "implementer";
      if (isLive && state) { state.status = "waiting"; state.waiting = { desc: ev.desc, to: ev.to, round: ev.round, stage: ev.stage, stage_switch: ev.stage_switch, prev_stage: ev.prev_stage }; }
      if (isLive) { renderHeader(); renderNextBanner(); notifyStatus("waiting", ev.desc); scheduleRefresh(); }
    } else if (t === "blocked") {
      if (isLive && state) { state.status = "blocked"; state.blocked_role = ev.role; }
      if (isLive) { renderHeader(); renderNextBanner(); notifyStatus("blocked", (CN[ev.role] || ev.role) + "等待人工回复"); scheduleRefresh(); }
    } else if (t === "stopped") {
      pauseRequested = false;
      const hadSay = Boolean(pendingSay);
      pendingSay = null;
      for (const c of cards.values()) if (c.state === "running") c.state = "stopped";
      if (isLive && state) {
        if (hadSay) state.running = false;
        else state.status = "stopped";
      }
      paintTimeline();
      if (isLive) {
        renderHeader(); renderNextBanner(); scheduleRefresh();
        if (hadSay && $("drawer").classList.contains("open") && drawerCtx.mode === "live" && drawerTab === "session") {
          loadDrawer();
        }
      }
    } else if (t === "error") {
      const hadSay = Boolean(pendingSay);
      pendingSay = null;
      if (isLive && hadSay && state) state.running = false;
      notices.push({
        seq: ev.seq, level: "error", message: ev.message,
        stage: Number(ev.stage || curEvStage || (state && state.stage) || 1),
        round: Number(ev.round || curEvRound || (state && state.round) || 1),
      });
      paintTimeline();
      if (isLive) {
        notifyStatus("error", ev.message); scheduleRefresh();
        if (hadSay && $("drawer").classList.contains("open") && drawerCtx.mode === "live" && drawerTab === "session") {
          loadDrawer();
        }
      }
    } else if (t === "run_finished") {
      pauseRequested = false;
      for (const c of cards.values()) if (c.state === "running") c.state = "stopped";
      paintTimeline();
      if (isLive && state) { state.status = ev.status; state.round = ev.round; if (ev.usage) state.usage = ev.usage; }
      if (isLive) {
        renderHeader(); renderNextBanner();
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
    } else if (t === "handoff" || t === "config_updated") {
      if (isLive) scheduleRefresh();
    }
  }

  // 归档（重置 / 新任务）后事件序号从 1 重新计数：清空本地状态并重新加载，避免旧序号挡住新事件
  function handleReset() {
    loadRunView(true).catch(err => D.notifyError(err));
  }

  async function probeConnection() {
    try {
      await api("GET", "/api/settings");
      if (D.hideConnBanner) D.hideConnBanner();
    } catch (err) {
      if (err && err.status === 403) {
        if (es) { es.close(); es = null; }
        if (D.showConnBanner) D.showConnBanner("error", "本地服务已重启，请刷新页面以重新连接。", false);
      } else {
        if (D.showConnBanner) D.showConnBanner("warn", "与本地服务连接已断开，正在尝试重连…", true);
      }
    }
  }

  function connectSSE() {
    if (typeof EventSource === "undefined") return;
    if (es) { es.close(); es = null; }
    if (!D.pid && !D.DEFAULT_PID) return;
    const stream = es = new EventSource(D.apiBase() + "/events?token=" + encodeURIComponent(D.TOKEN) + "&monitor=1&since=" + seenSeq);
    let external = Boolean(state?.lock && !state?.running);
    stream.addEventListener("runtime", e => {
      if (stream !== es) return;
      const data = JSON.parse(e.data);
      D.monitor.sample(data);
      if (external !== data.external || (state?.running && !data.managed)) scheduleRefresh();
      external = data.external;
    });
    es.onopen = () => {
      if (stream !== es) return;
      D.monitor.connection(true);
      clearTimeout(connTimer);
      if (D.hideConnBanner) D.hideConnBanner();
    };
    es.onerror = e => {
      if (stream !== es || e.data) return;
      D.monitor.connection(false);
      clearTimeout(connTimer);
      connTimer = setTimeout(probeConnection, 2500);
    };
    for (const t of ["run_started", "stage_started", "stage_passed", "turn_started", "activity", "plan_focus", "turn_finished", "turn_failed",
                     "handoff", "config_updated", "warning", "waiting", "blocked", "stopped", "run_finished", "error",
                     "check_started", "check_output", "check_finished"]) {
      es.addEventListener(t, e => {
        if (es !== stream || !e.data) return;
        try { handleEvent(JSON.parse(e.data)); } catch (err) { console.error("无法更新任务动态", err); }
      });
    }
    es.addEventListener("reset", () => { if (es === stream) handleReset(); });
  }

  async function doContinue(body) {
    try {
      await api("POST", D.apiBase() + "/continue", body || {});
      gateDraft = "";
      await refreshStateOnly();
    } catch (err) { D.notifyError(err); }
  }

  async function doStop() {
    try { await api("POST", D.apiBase() + "/stop", {}); toast("正在停止…"); }
    catch (err) { D.notifyError(err); }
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
    } catch (err) { D.notifyError(err); }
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
      D.run.closeSSE();
      state = null;
      lastBannerKey = null;
      bannerComposing = bannerRenderPending = false;
      curEvStage = curEvRound = 1;
      noteDraft = gateDraft = replyDraft = "";
      pauseRequested = pendingExpanded = false;
      activeCheckBuf = {};
      cards.clear(); notices.length = 0; checkCards.clear(); checkPreNodes.clear(); userExpandedStages.clear();
      seenSeq = initialSeq = 0; pendingData = null; pendingSay = null; closeDrawer();
    }
    if (!D.pid) return;
    const seq = ++stateSeq;
    const next = await api("GET", D.apiBase() + "/state");
    if (seq !== stateSeq) return;
    state = next;
    if (resetLocal) {
      selectTab(state.status === "running" ? "live" : "timeline");
      initialSeq = state.last_seq || 0;
      for (const f of (state.rounds_files || [])) { const c = inferCard(f); cards.set(c.label, c); }
    }
    if (state.status === "waiting" || state.status === "stopped") await refreshPending();
    if (seq !== stateSeq) return;
    renderHeader(); renderNextBanner(); renderTimeline();
    if (!es) connectSSE();
  }

  // Event wiring
  $("btn-start").addEventListener("click", () => D.workspace.newTask());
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
    catch (err) { D.notifyError(err); }
  });
  $("btn-stop").addEventListener("click", doStop);
  $("btn-open-session").addEventListener("click", () => { $("more-popover").hidden = true; openDrawerTab({ label: "session", role: "implementer" }, "session"); });
  $("btn-open-changes").addEventListener("click", () => { $("more-popover").hidden = true; openDrawerTab({ label: "all", role: "implementer" }, "changes"); });
  if ($("btn-open-preflight")) $("btn-open-preflight").addEventListener("click", () => {
    $("more-popover").hidden = true;
    if (D.openPreflightDialog) D.openPreflightDialog();
  });
  for (const button of document.querySelectorAll?.("[data-live-role]") || []) {
    button.addEventListener("click", (e) => {
      e.stopPropagation();
      if (D.liveConsole) D.liveConsole.open(button.dataset.liveRole);
    });
  }
  for (const role of ["implementer", "verifier"]) {
    const cardNode = $("live-" + role);
    if (cardNode && typeof cardNode.addEventListener === "function") {
      cardNode.addEventListener("click", () => {
        if (D.liveConsole) D.liveConsole.open(role);
      });
      cardNode.addEventListener("keydown", (e) => {
        if ((e.key === "Enter" || e.key === " ") && e.target === cardNode) {
          e.preventDefault();
          if (D.liveConsole) D.liveConsole.open(role);
        }
      });
    }
  }
  $("btn-takeover").addEventListener("click", (e) => {
    $("more-popover").hidden = true;
    $("btn-more").setAttribute("aria-expanded", "false");
    renderTakeover(); $("takeover-popover").hidden = false;
  });
  $("btn-reset").addEventListener("click", () => { $("more-popover").hidden = true; $("archive-dialog").showModal(); });
  $("dlg-archive-cancel").addEventListener("click", () => $("archive-dialog").close());
  $("dlg-archive-ok").addEventListener("click", async () => {
    $("archive-dialog").close();
    try {
      await api("POST", D.apiBase() + "/reset", {});
      await loadRunView(true);
      if (typeof D.onTaskArchived === "function") await D.onTaskArchived();
      toast("已归档任务，可在「历史记录」中回看");
    } catch (err) { D.notifyError(err); }
  });
  $("composer-send").addEventListener("click", handleComposerSend);
  // U12: Cmd/Ctrl + Enter sends, Enter inserts newline (IME-safe)
  $("composer").addEventListener("keydown", (e) => {
    if (isSubmitKey(e, { multiline: true })) { e.preventDefault(); handleComposerSend(); }
  });
  $("drawer-close").addEventListener("click", closeDrawer);
  if ($("drawer-backdrop")) $("drawer-backdrop").addEventListener("click", closeDrawer);
  if ($("bg-run-pill")) $("bg-run-pill").addEventListener("click", () => { if (D.pid) D.go("#/p/" + D.pid + "/workspace"); });
  if ($("btn-conn-retry")) $("btn-conn-retry").addEventListener("click", () => { connectSSE(); refreshStateOnly().catch(() => {}); });
  if (typeof document.querySelectorAll === "function") {
    for (const btn of document.querySelectorAll("[data-mtab-btn]")) {
      btn.addEventListener("click", () => selectTab(btn.dataset.mtabBtn));
    }
  }
  for (const t of ["report", "sent", "changes", "session", "log"]) {
    $("tab-" + t).addEventListener("click", () => { drawerTab = t; loadDrawer(); });
  }
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

  D.run = {
    load: loadRunView,
    refresh: refreshStateOnly,
    getState: () => state,
    planChanged: () => { if (state?.status === "idle") renderNextBanner(); },
    closeSSE: () => {
      ++stateSeq;
      D.monitor.reset();
      D.liveConsole?.close();
      D.planProgress.reset();
      clearTimeout(connTimer);
      clearTimeout(refreshTimer);
      refreshTimer = null;
      if (es) { es.close(); es = null; }
    },
    openDrawerTab,
    buildRoundGroups,
    buildStageTimeline,
  };
})();
