(() => {
  "use strict";
  const D = window.Duet;
  const { $, el, api, setMarkdown, toast, confirmModal, fmtK, fmtHit, fmtDur, fmtClock, fmtHistId, CN, STATUS_TEXT, VIEW_TITLES } = D;
  const RE = D.RoleEditor;

  let curPlanName = "", planSavedText = "", planDirty = false, planOutlineTimer = null;
  let wizEnv = null, wizImplEd = null, wizVerEd = null, wizPreflightSeq = 0;
  let rdEnv = null, rdOrig = null, rdImplEd = null, rdVerEd = null;
  let settingsTab = "project", openDirState = { root: "", rel: "", path: "" };
  let versionNoticeShown = false;

  function setPlanDirty(dirty) {
    planDirty = Boolean(dirty);
    if ($("plan-dirty-badge")) $("plan-dirty-badge").hidden = !planDirty;
  }

  async function guardUnsavedPlan() {
    if (!planDirty) return true;
    const ok = await confirmModal(
      "有未保存的方案修改",
      "当前方案「" + curPlanName + "」尚未保存，离开将丢失未保存的修改。确定继续离开吗？",
      "放弃修改并继续",
      true
    );

    return ok;
  }

  window.addEventListener("beforeunload", (e) => {
    if (planDirty) { e.preventDefault(); e.returnValue = ""; }
  });

  // Project selection and contextual menus
  const projectKey = "tandem-last-project";
  let projects = [], routeSeq = 0, activeHash = "";
  let autoPlans = false;
  const projectHash = (pid, view = "workspace") => "#/p/" + encodeURIComponent(pid) + "/" + view;
  const menuButtons = Array.from(document.querySelectorAll('button[aria-controls]'))
    .filter(b => $(b.getAttribute("aria-controls")).classList.contains("popover"));

  function closeMenus() {
    for (const btn of menuButtons) {
      $(btn.getAttribute("aria-controls")).hidden = true;
      btn.setAttribute("aria-expanded", "false");
    }
    $("takeover-popover").hidden = true;
  }
  for (const btn of menuButtons) {
    const pop = $(btn.getAttribute("aria-controls"));
    btn.addEventListener("click", () => {
      const open = pop.hidden;
      closeMenus();
      btn.setAttribute("aria-expanded", String(open));
      pop.hidden = !open;
    });
  }
  document.addEventListener("click", e => {
    if (menuButtons.some(b => b.contains(e.target)) || e.target.closest("#btn-takeover")) return;
    if (!e.target.closest(".popover") || e.target.closest("button")) closeMenus();
  });
  document.addEventListener("keydown", e => {
    if (e.key !== "Escape") return;
    if (e.target === $("plan-editor")) return;
    const btn = menuButtons.find(b => b.getAttribute("aria-expanded") === "true");
    closeMenus();
    if (btn) btn.focus();
    else if (!$("drawer").classList.contains("open") && !document.querySelector("dialog[open]")) expandPlan(false);
  }, true);

  function renderProjects() {
    const list = $("projects-list");
    list.textContent = "";
    for (const p of projects) {
      const current = p.id === D.pid;
      const btn = el("button", {
        className: "project-item", "data-status": p.status || "idle",
        "aria-current": current ? "true" : "false", title: p.path + " · " + (STATUS_TEXT[p.status] || "空闲"),
        onClick: () => {
          D.setNavOpen(false);
          if (!current || D.view !== "workspace") D.go(projectHash(p.id));
        }
      }, el("span", null, p.name), el("i", {"aria-label": STATUS_TEXT[p.status] || "空闲"}));
      const remove = el("button", {
        className:"icon-btn project-delete", "aria-label":"删除项目 " + p.name, title:"删除项目",
        onClick: () => openDeleteProject(p)
      }, $("project-delete-icon").content.cloneNode(true));
      list.appendChild(el("div", {className:"project-row"}, btn, remove));
    }
    const current = projects.find(p => p.id === D.pid);
    $("project-menu").disabled = !current;
    $("project-name").textContent = current ? current.name : "工作台";
    $("project-path").textContent = current?.path || "";
    $("project-git").hidden = !current || current.is_git;
    $("project-remove").disabled = !current;
  }
  $("project-git").addEventListener("click", async () => {
    try {
      await api("POST", D.apiBase() + "/git-init", {});
      $("project-git").hidden = true;
      toast("已初始化 Git");
    } catch (e) { D.notifyError(e); }
  });
  const deleteDialog = $("delete-project-dialog"), deleteFiles = $("delete-project-files");
  const deleteConfirm = $("delete-project-confirm"), deleteCancel = $("delete-project-cancel");
  let removing = null;

  function updateDeleteChoice() {
    $("delete-project-error").hidden = true;
    $("delete-project-hint").textContent = deleteFiles.checked
      ? "整个目录将移到系统废纸篓，包括源代码、未提交的修改、Git 记录和本地方案。"
      : "仅从工作台移除，保留原目录和所有文件。以后可以重新添加。";
    deleteConfirm.textContent = deleteFiles.checked ? "移到废纸篓并删除项目" : "从列表移除";
  }
  async function openDeleteProject(p) {
    if (!p || (p.id === D.pid && !await guardUnsavedPlan())) return;
    removing = p;
    $("delete-project-name").textContent = p.name;
    $("delete-project-path").textContent = p.path;
    deleteFiles.checked = false;
    deleteFiles.disabled = !p.directory_id;
    updateDeleteChoice();
    deleteDialog.showModal();
  }
  $("project-remove").addEventListener("click", () => openDeleteProject(projects.find(p => p.id === D.pid)));
  deleteFiles.addEventListener("change", updateDeleteChoice);
  deleteCancel.addEventListener("click", () => deleteDialog.close());
  deleteDialog.addEventListener("cancel", e => { if (deleteConfirm.disabled) e.preventDefault(); });
  deleteConfirm.addEventListener("click", async () => {
    const p = removing, trash = deleteFiles.checked;
    if (!p || deleteConfirm.disabled) return;
    deleteConfirm.disabled = deleteCancel.disabled = deleteFiles.disabled = true;
    try {
      const result = await api("DELETE", "/api/projects/" + encodeURIComponent(p.id),
        trash ? {delete_files:true, directory_id:p.directory_id} : {delete_files:false});
      deleteDialog.close();
      analysisErrors.delete(p.id);
      remember("tandem-plan:" + p.id, null);
      if (p.id === D.pid) {
        setPlanDirty(false);
        remember(projectKey, null);
        D.go("#/projects");
      } else {
        projects = projects.filter(item => item.id !== p.id);
        renderProjects();
      }
      toast(result.trashed ? "已将「" + p.name + "」移到废纸篓" : "已移除「" + p.name + "」，原工程已保留");
    } catch (e) {
      $("delete-project-error").textContent = e.message;
      $("delete-project-error").hidden = false;
    } finally {
      deleteConfirm.disabled = deleteCancel.disabled = false;
      deleteFiles.disabled = !p.directory_id;
    }
  });
  $("project-add").addEventListener("click", () => openAddProjectDialog("existing"));
  $("welcome-open-dir").addEventListener("click", () => openAddProjectDialog("existing"));
  $("welcome-new-project").addEventListener("click", () => openAddProjectDialog("new"));

  let aiPlanning = false, planner = null;
  const analysisErrors = new Map();
  const plannerDialog = $("planner-dialog");

  let scanId = 0;
  function plannerName(value) {
    if (!value) return "";
    return value.cli + " · " + (value.model === "@configured" ? "使用工具内已配置的模型" : value.model);
  }

  function configurePlanner(current, onSave) {
    const cli = $("planner-cli"), model = $("planner-model"), custom = $("planner-custom");
    const error = $("planner-error"), save = $("planner-save"), rescan = $("planner-rescan");
    const detected = $("planner-detected");
    const showError = msg => { error.textContent = msg; error.hidden = false; };
    const selected = () => ({cli: cli.value, model:RE.readModelPicker(model, custom)});

    async function scan(preferred) {
      const seq = ++scanId;
      save.disabled = rescan.disabled = cli.disabled = model.disabled = true;
      save.textContent = onSave ? "保存并继续" : "保存模型";
      error.hidden = custom.hidden = $("planner-other").hidden = true;
      cli.textContent = model.textContent = "";
      custom.value = "";
      cli.appendChild(el("option", {value:""}, "正在扫描…"));
      detected.title = "";
      detected.textContent = "正在检查本机命令、应用和可用模型";
      try {
        const env = await api("GET", "/api/env?planner=1");
        if (seq !== scanId || !plannerDialog.open) return;
        cli.textContent = detected.textContent = "";
        if (!Array.isArray(env._planners)) {
          showError("当前服务不支持模型扫描，请刷新页面或在「设置 → 全局设置」中重启服务。");
          return;
        }
        const available = env._planners;
        const other = $("planner-other-list");
        other.textContent = "";
        for (const line of env._unavailable || []) other.appendChild(el("li", null, line));
        $("planner-other").hidden = !other.children.length;
        $("planner-other").open = false;
        if (!available.length) {
          showError("未检测到可用于项目分析的命令行工具。请安装并登录后重新扫描。");
          return;
        }
        for (const key of available) cli.appendChild(el("option", {value:key}, env[key].label));
        if (available.includes(preferred?.cli)) cli.value = preferred.cli;
        else if (preferred?.cli) showError("上次选择的工具已不可用，请选择其他工具。");
        function bindModels() {
          const info = env[cli.value];
          const count = info.configured_model ? "跟随工具设置" : info.models.length + " 个模型选项";
          detected.textContent = "已检测到 " + available.length + " 个工具  ·  " + info.version + "  ·  " + count;
          detected.title = info.path;
          model.disabled = info.configured_model;
          if (info.configured_model) {
            model.textContent = "";
            model.appendChild(el("option", {value:info.default_model}, info.models[0].label));
            custom.value = "";
            custom.hidden = true;
            return;
          }
          const value = cli.value === preferred?.cli ? preferred.model : info.default_model;
          RE.bindModelPicker(model, custom, env, cli.value, value || "", () => { error.hidden = true; });
          model.options[0].textContent = "请选择模型";
          model.options[0].disabled = true;
          if (!value && !info.models.length) {
            model.value = "__custom__";
            custom.hidden = false;
          }
        }
        bindModels();
        cli.onchange = () => { error.hidden = true; bindModels(); };
        cli.disabled = save.disabled = false;
      } catch (e) {
        if (seq === scanId) {
          cli.textContent = detected.textContent = "";
          showError(e.message);
        }
      } finally {
        if (seq === scanId) rescan.disabled = false;
      }
    }

    rescan.onclick = () => scan(cli.value ? selected() : current);
    $("planner-form").onsubmit = async e => {
      e.preventDefault();
      if (save.disabled) return;
      const value = selected();
      if (!value.model) { showError("请选择模型或输入模型 ID"); return; }
      save.disabled = rescan.disabled = true;
      try {
        D.settings = await api("PUT", "/api/settings", {planner:value});
        planner = D.settings.planner;
        if (!plannerDialog.open) return;
        plannerDialog.close();
        if (onSave) await onSave();
        else { toast("已保存项目分析模型"); if (D.view === "settings") await loadSettingsView(); }
      } catch (err) { if (plannerDialog.open) D.notifyError(err, { near: "planner-error" }); else D.notifyError(err); }
      finally { save.disabled = rescan.disabled = false; }
    };
    plannerDialog.showModal();
    return scan(current);
  }
  $("planner-cancel").addEventListener("click", () => plannerDialog.close());

  async function withPlanner(action) {
    try {
      const settings = await api("GET", "/api/settings");
      planner = settings.planner;
      if (aiPlanning && !planner?.model) {
        await configurePlanner(planner, () => action(settings));
      } else await action(settings);
    } catch (e) { D.notifyError(e); }
  }
  function modelName() { return plannerName(planner); }

  let analysisPid = null, analysisTimer = 0, analysisStarted = 0, analysisCancelling = false;

  function showAnalysis(pid) {
    analysisPid = pid || D.pid || null;
    analysisCancelling = false;
    analysisStarted = Date.now();
    $("analysis-detail").textContent = modelName() + " 将结合现有计划、代码、测试和 Git 记录，整理已完成事项与下一步验收要求。";
    const elNode = $("analysis-elapsed");
    if (elNode) elNode.textContent = "已用时间 00:00";
    clearInterval(analysisTimer);
    analysisTimer = setInterval(() => {
      if (elNode) elNode.textContent = "已用时间 " + fmtClock((Date.now() - analysisStarted) / 1000);
    }, 1000);
    if (!$("analysis-busy").open) $("analysis-busy").showModal();
  }

  function hideAnalysis() {
    clearInterval(analysisTimer);
    analysisTimer = 0;
    analysisPid = null;
    if ($("analysis-busy").open) $("analysis-busy").close();
  }

  async function cancelAnalysis() {
    if (analysisCancelling) return;
    analysisCancelling = true;
    const pid = analysisPid;
    hideAnalysis();
    if (pid) {
      try { await api("POST", D.apiBase(pid) + "/plan/cancel", {}); } catch (_) {}
    }
    toast("已取消分析");
  }
  if ($("analysis-cancel")) $("analysis-cancel").addEventListener("click", cancelAnalysis);
  $("analysis-busy").addEventListener("cancel", () => { cancelAnalysis(); });

  function applyAnalysis(pid, result, goal) {
    analysisErrors.delete(pid);
    if (result?.status === "cancelled") {
      return;
    } else if (result?.status === "error") {
      analysisErrors.set(pid, {message:result.message, detail:result.detail || "", goal});
    } else if (result?.name) {
      remember("tandem-plan:" + pid, result.name);
      remember("tandem-plan:" + pid + ":verify:" + result.name, null);
      toast((result.status === "reused" ? "已载入" : "已生成") + " AI 方案 · " + result.progress);
    } else if (result?.status === "empty") toast("暂无可分析的文件，可以输入项目目标生成方案");
  }

  function displayAnalysis() {
    const error = analysisErrors.get(D.pid);
    $("analysis-note").hidden = !error;
    $("analysis-message").textContent = error?.message || "";
    const wrap = $("analysis-detail-wrap"), pre = $("analysis-detail-pre");
    if (wrap && pre) {
      wrap.hidden = !error?.detail;
      wrap.open = false;
      pre.textContent = error?.detail || "";
    }
  }

  async function runProjectAnalysis(pid, goal = "", force = true) {
    showAnalysis(pid);
    try {
      const result = await api("POST", D.apiBase(pid) + "/plan/generate", {goal, force});
      if (analysisCancelling || result?.status === "cancelled") return;
      applyAnalysis(pid, result, goal);
      if (pid === D.pid) await loadPlansView();
    } catch (e) {
      if (analysisCancelling) return;
      analysisErrors.set(pid, {message:e.message, detail:e.detail || "", goal});
      if (pid === D.pid) displayAnalysis();
    } finally { hideAnalysis(); }
  }

  async function addProject(body, dialog, opts = {}) {
    const error = $("np-error");
    error.hidden = true;
    const hasPlanner = Boolean(aiPlanning && planner?.model);
    const wantAi = Boolean(opts.runAi && hasPlanner);
    try {
      const {project} = await api("POST", "/api/projects", body);
      $(dialog).close();
      setPlanDirty(false);
      if (D.pid === project.id && D.view === "workspace") {
        await loadPlansView();
      } else {
        D.go(projectHash(project.id));
      }
      if (wantAi) {
        await runProjectAnalysis(project.id, body.goal || "", false);
      }
    } catch (err) {
      error.textContent = err.message;
      error.hidden = false;
    }
  }

  async function regenerate(goal = "") {
    await runProjectAnalysis(D.pid, goal, true);
  }

  async function requestAnalysis() {
    if (planDirty) { toast("请先保存当前方案，再分析项目"); return; }
    if (D.run.getState()?.running) { toast("请等当前任务结束后再分析项目"); return; }
    await withPlanner(() => {
      $("plan-goal").value = analysisErrors.get(D.pid)?.goal || "";
      $("goal-dialog").showModal();
    });
  }
  $("btn-ai-plan").addEventListener("click", requestAnalysis);
  $("btn-ai-empty").addEventListener("click", requestAnalysis);
  $("analysis-retry").addEventListener("click", async () => {
    if (planDirty) { toast("请先保存当前方案"); return; }
    await withPlanner(() => regenerate(analysisErrors.get(D.pid)?.goal));
  });
  $("analysis-settings").addEventListener("click", () => configurePlanner(planner));
  $("goal-cancel").addEventListener("click", () => $("goal-dialog").close());
  $("goal-form").addEventListener("submit", e => {
    e.preventDefault();
    $("goal-dialog").close();
    regenerate($("plan-goal").value.trim());
  });

  // ──── Merged Add-Project Dialog (Existing Directory + New Empty Directory) ────
  let addMode = "existing", resolvedDir = null, dirRequest = 0, pickAvailable = null;

  function fillRootSelect(sel, roots, current) {
    sel.textContent = "";
    for (const r of (roots || [])) {
      sel.appendChild(el("option", { value: r, title: r }, r));
    }
    if (current && (roots || []).includes(current)) sel.value = current;
    sel.title = sel.value || "";
  }

  function syncAiCheckbox() {
    const hasPlanner = Boolean(aiPlanning && planner?.model);
    $("np-ai-row").hidden = !hasPlanner;
    if (hasPlanner) {
      $("np-ai-label").textContent = "添加后用 AI 分析进度并生成方案（" + modelName() + "）";
      const hasPlan = addMode === "existing" && Boolean(resolvedDir && resolvedDir.has_plan);
      const planNote = $("np-ai-plan-note");
      planNote.hidden = !hasPlan;
      planNote.textContent = hasPlan ? (" · 已识别到 " + (resolvedDir.plan_name || "PLAN.md")) : "";
      $("np-goal-row").hidden = !$("np-run-ai").checked;
    } else {
      $("np-run-ai").checked = false;
      $("np-goal-row").hidden = true;
    }
  }

  function updateAddProjectSubmit() {
    const btn = $("np-submit");
    const err = $("np-error");
    if (addMode === "new") {
      btn.disabled = false;
      btn.textContent = "创建并打开";
      $("np-auto-hint").hidden = false;
      $("np-auto-hint").textContent = "可在上方选择内置方案模板，或先建空白目录稍后再添加方案。";
      syncAiCheckbox();
      return;
    }
    $("np-auto-hint").hidden = true;
    if (resolvedDir) {
      if (resolvedDir.protected) {
        btn.disabled = true;
        btn.textContent = "无法打开此目录";
        err.textContent = resolvedDir.protected_reason || "该目录受保护，不能作为项目打开";
        err.hidden = false;
      } else if (!resolvedDir.exists || !resolvedDir.is_dir) {
        btn.disabled = true;
        btn.textContent = "路径不存在";
        err.textContent = "目录不存在或不是有效文件夹：" + resolvedDir.path;
        err.hidden = false;
      } else if (!resolvedDir.under_roots) {
        err.hidden = true;
        btn.disabled = false;
        btn.textContent = "将 " + resolvedDir.suggested_root + " 加入允许的根目录并打开";
      } else {
        err.hidden = true;
        btn.disabled = false;
        btn.textContent = "打开此目录";
      }
    } else {
      err.hidden = true;
      btn.disabled = !openDirState.path && !$("np-path-input").value.trim();
      btn.textContent = $("np-path-input").value.trim() ? "解析并打开" : "打开当前目录";
    }
    syncAiCheckbox();
  }

  function setAddMode(mode) {
    addMode = mode === "new" ? "new" : "existing";
    $("np-error").hidden = true;
    $("np-mode-existing").setAttribute("aria-pressed", String(addMode === "existing"));
    $("np-mode-new").setAttribute("aria-pressed", String(addMode === "new"));
    $("np-existing-panel").hidden = addMode !== "existing";
    $("np-create-fields").hidden = addMode !== "new";
    $("np-name").required = addMode === "new";
    updateAddProjectSubmit();
  }

  async function resolveInputPath(rawPath) {
    const raw = String(rawPath || "").trim();
    if (!raw) {
      resolvedDir = null;
      $("np-resolve-box").hidden = true;
      updateAddProjectSubmit();
      return null;
    }
    $("np-error").hidden = true;
    try {
      const info = await api("GET", "/api/fs/resolve?path=" + encodeURIComponent(raw));
      resolvedDir = info;
      $("np-resolve-box").hidden = false;
      $("np-resolve-name").textContent = info.path.split("/").pop() || info.path;
      $("np-resolve-path").textContent = info.path;
      const tags = [];
      if (info.is_git) tags.push("Git 仓库");
      if (info.has_plan) tags.push("已识别到 " + (info.plan_name || "PLAN.md"));
      $("np-resolve-meta").textContent = tags.join(" · ");
      if (info.protected) {
        $("np-resolve-note").textContent = info.protected_reason || "该目录受保护";
      } else if (!info.exists || !info.is_dir) {
        $("np-resolve-note").textContent = "路径不存在或不是目录";
      } else if (!info.under_roots) {
        $("np-resolve-note").textContent = "不在当前允许的根目录下，点击下方按钮将自动加入 " + info.suggested_root + " 并打开。";
      } else {
        $("np-resolve-note").textContent = "位于允许的根目录下，可直接打开。";
      }
      updateAddProjectSubmit();
      return info;
    } catch (e) {
      resolvedDir = null;
      $("np-resolve-box").hidden = true;
      $("np-error").textContent = e.message;
      $("np-error").hidden = false;
      updateAddProjectSubmit();
      return null;
    }
  }

  async function renderOpenDir(root, rel) {
    const seq = ++dirRequest;
    const box = $("od-list");
    $("np-error").hidden = true;
    $("od-crumb").textContent = "";
    box.textContent = "正在读取目录…";
    const showHidden = $("od-show-hidden")?.checked ? "1" : "0";
    let data;
    try {
      data = await api("GET", "/api/fs/dirs?root=" + encodeURIComponent(root) + "&rel=" + encodeURIComponent(rel) + "&show_hidden=" + showHidden);
    } catch (e) {
      if (seq === dirRequest) box.textContent = e.message;
      return;
    }
    if (seq !== dirRequest) return;
    openDirState = { root: data.root, rel: data.rel, path: data.unavailable ? "" : data.path };
    fillRootSelect($("od-root"), data.roots || [], data.root);
    $("od-crumb").textContent = data.path;
    box.textContent = "";
    box.scrollTop = 0;
    if (data.rel) {
      const up = data.rel.split("/").slice(0, -1).join("/");
      box.appendChild(el("button", { type: "button", className: "menu-btn", onClick: () => renderOpenDir(data.root, up) }, "↑ 返回上级"));
    }
    for (const d of (data.dirs || [])) {
      const nextRel = data.rel ? (data.rel + "/" + d.name) : d.name;
      box.appendChild(el("div", { className: "banner-row" },
        el("button", { type: "button", className: "menu-btn", onClick: () => renderOpenDir(data.root, nextRel) },
          d.name + (d.is_git ? " [git]" : "")),
        el("button", { type: "button", className: "sm", onClick: async () => {
          $("np-path-input").value = d.path;
          await resolveInputPath(d.path);
        } }, "选择")
      ));
    }
    if (data.unavailable || !data.dirs?.length) {
      box.appendChild(el("div", { className: "empty-hint" }, data.unavailable || "该目录下没有子目录"));
    }
    updateAddProjectSubmit();
  }

  async function openAddProjectDialog(mode = "existing") {
    if (!await guardUnsavedPlan()) return;
    try {
      const [s, pickInfo] = await Promise.all([
        api("GET", "/api/settings"),
        pickAvailable === null ? api("GET", "/api/fs/pick").catch(() => ({ available: false })) : Promise.resolve({ available: pickAvailable }),
      ]);
      D.settings = s;
      planner = s.planner;
      pickAvailable = Boolean(pickInfo && pickInfo.available);
      $("np-browse").hidden = !pickAvailable;
      fillRootSelect($("np-root"), s.roots || [], (s.roots || [])[0] || "");
      $("np-name").value = "";
      $("np-git").checked = true;
      $("np-template").value = "";
      $("np-path-input").value = "";
      $("np-resolve-box").hidden = true;
      resolvedDir = null;
      $("np-run-ai").checked = false;
      $("np-goal").value = "";
      $("od-show-hidden").checked = false;
      setAddMode(mode);
      $("new-project-dialog").showModal();
      if (mode === "existing") {
        renderOpenDir("", "");
        $("np-path-input").focus();
      } else {
        $("np-name").focus();
      }
    } catch (e) { D.notifyError(e); }
  }

  $("btn-new-project").addEventListener("click", () => openAddProjectDialog("existing"));
  $("np-mode-existing").addEventListener("click", () => {
    setAddMode("existing");
    if (!$("od-list").children.length) renderOpenDir("", "");
  });
  $("np-mode-new").addEventListener("click", () => setAddMode("new"));
  $("np-root").addEventListener("change", () => { $("np-root").title = $("np-root").value; });
  $("od-root").addEventListener("change", () => {
    $("od-root").title = $("od-root").value;
    renderOpenDir($("od-root").value, "");
  });
  $("od-show-hidden").addEventListener("change", () => renderOpenDir($("od-root").value, openDirState.rel || ""));
  $("np-run-ai").addEventListener("change", syncAiCheckbox);
  $("np-path-input").addEventListener("keydown", (e) => {
    if (D.isSubmitKey(e, { multiline: false })) {
      e.preventDefault();
      resolveInputPath($("np-path-input").value);
    }
  });
  $("np-path-input").addEventListener("input", () => {
    const val = $("np-path-input").value.trim();
    if (!resolvedDir || val !== resolvedDir.path) {
      resolvedDir = null;
      $("np-resolve-box").hidden = true;
      $("np-error").hidden = true;
      updateAddProjectSubmit();
    }
  });
  $("np-browse").addEventListener("click", async () => {
    const btn = $("np-browse");
    btn.disabled = true;
    try {
      const res = await api("POST", "/api/fs/pick", {});
      if (res && !res.cancelled && res.path) {
        $("np-path-input").value = res.path;
        await resolveInputPath(res.path);
      }
    } catch (e) {
      $("np-error").textContent = e.message;
      $("np-error").hidden = false;
    } finally { btn.disabled = false; }
  });
  $("np-cancel").addEventListener("click", () => $("new-project-dialog").close());
  $("new-project-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const runAi = Boolean($("np-run-ai").checked);
    const goal = runAi ? $("np-goal").value.trim() : "";
    if (addMode === "new") {
      const name = $("np-name").value.trim();
      if (!name) { $("np-error").textContent = "请输入项目目录名"; $("np-error").hidden = false; return; }
      await addProject({
        root: $("np-root").value, name, goal,
        template: $("np-template").value, init_git: $("np-git").checked
      }, "new-project-dialog", { runAi });
      return;
    }
    let info = resolvedDir;
    const typed = $("np-path-input").value.trim();
    if (typed && (!info || info.path !== typed)) {
      info = await resolveInputPath(typed);
    }
    const targetPath = info ? info.path : openDirState.path;
    if (!targetPath) {
      $("np-error").textContent = "请粘贴或选择一个目录";
      $("np-error").hidden = false;
      return;
    }
    if (info && (info.protected || !info.exists || !info.is_dir)) {
      updateAddProjectSubmit();
      return;
    }
    if (info && !info.under_roots && info.suggested_root) {
      try {
        const s = await api("GET", "/api/settings");
        const roots = Array.from(new Set([...(s.roots || []), info.suggested_root]));
        D.settings = await api("PUT", "/api/settings", { roots });
      } catch (err) {
        $("np-error").textContent = err.message;
        $("np-error").hidden = false;
        return;
      }
    }
    await addProject({ path: targetPath, goal }, "new-project-dialog", { runAi });
  });

  // In-place document reader and editor
  let planSeq = 0, editing = false, planReadonly = false;
  const workspace = $("view-workspace");
  const panel = $("plan-panel");
  const projectPath = (st, path) => {
    const prefix = st?.workdir + "/";
    return path?.startsWith(prefix) ? path.slice(prefix.length) : path || "";
  };
  const currentTaskPlan = st => projectPath(st, st?.plan);
  let availablePlans = [], planSignature = "", currentOutline = {};
  const planKey = () => "tandem-plan:" + D.pid;
  const verifyKey = name => planKey() + ":verify:" + name;
  function preference(key) {
    try { return localStorage.getItem(key); } catch (_) { return null; }
  }
  function remember(key, value) {
    try {
      if (value == null) localStorage.removeItem(key);
      else localStorage.setItem(key, value);
    } catch (_) {}
  }

  function fillVerification(select, row, plans, name) {
    const primary = plans.find(p => p.name === name);
    const choices = primary && !["generated", "verification"].includes(primary.role) ? plans.filter(p => p.role === "verification") : [];
    const st = D.run.getState();
    const active = st?.running && currentTaskPlan(st) === name;
    let saved = preference(verifyKey(name));
    if (saved && !choices.some(p => p.name === saved)) saved = null;
    const match = active ? projectPath(st, st.verification_plan) : (saved ?? primary?.verification);
    select.textContent = "";
    select.appendChild(el("option", {value: ""}, "不关联其他文件"));
    for (const p of choices) {
      const label = p.name === primary?.verification ? "自动匹配 · " + p.name : p.name;
      select.appendChild(el("option", {value: p.name}, label));
    }
    if (match && choices.some(p => p.name === match)) select.value = match;
    select.disabled = Boolean(active);
    row.hidden = !choices.length;
  }

  const verifySelect = $("verification-select");
  verifySelect.addEventListener("change", () => {
    remember(verifyKey(curPlanName), verifySelect.value);
    $("verification-open").disabled = !verifySelect.value;
    verifySelect.title = verifySelect.value;
    renderOutline(currentOutline);
  });
  $("verification-open").addEventListener("click", async () => {
    const name = verifySelect.value, pid = D.pid;
    if (!name) return;
    try {
      const data = await api("GET", D.apiBase() + "/plan?name=" + encodeURIComponent(name));
      if (pid !== D.pid || name !== verifySelect.value || D.view !== "workspace") return;
      $("verification-name").textContent = name;
      setMarkdown($("verification-preview"), data.text);
      $("verification-dialog").showModal();
      $("verification-preview").scrollTop = 0;
    } catch (e) { D.notifyError(e); }
  });

  function refreshPlans() {
    if (!D.pid || D.view !== "workspace" || planDirty || editing || workspace.inert ||
        workspace.hasAttribute("aria-busy") || document.querySelector("dialog[open]") || D.run.getState()?.running) return;
    loadPlansView(true).catch(e => D.notifyError(e));
  }
  window.addEventListener("focus", refreshPlans);
  $("btn-choose-plan").addEventListener("click", e => {
    e.stopPropagation();
    $("plan-picker").click();
  });
  $("btn-rescan-plan").addEventListener("click", async () => {
    if (!await guardUnsavedPlan()) return;
    remember(planKey(), null);
    remember(verifyKey(curPlanName), null);
    try { await loadPlansView(false, true); }
    catch (e) { D.notifyError(e); }
  });

  function expandPlan(expanded) {
    workspace.classList.toggle("plan-expanded", expanded);
    $("btn-expand-plan").setAttribute("aria-pressed", String(expanded));
    $("btn-expand-plan").querySelector("span").textContent = expanded ? "收起" : "展开";
  }

  function editPlan(on) {
    editing = Boolean(on && curPlanName && !planReadonly);
    panel.classList.toggle("editing", editing);
    $("plan-editor").hidden = !editing;
    $("btn-edit-plan").textContent = editing ? "预览" : "编辑";
    if ($("btn-cancel-plan")) $("btn-cancel-plan").hidden = !editing;
    $("btn-save-plan").hidden = !editing && !planDirty;
    if (editing) $("plan-editor").focus();
    D.planProgress.refresh();
  }
  async function cancelEditPlan() {
    if (!editing) return;
    if (planDirty) {
      const ok = await confirmModal("放弃未保存的修改？", "当前方案的修改尚未保存，确定放弃吗？", "放弃修改", true);
      if (!ok) return;
      $("plan-editor").value = planSavedText;
      setMarkdown($("plan-preview"), planSavedText);
      setPlanDirty(false);
    }
    editPlan(false);
  }
  $("btn-edit-plan").addEventListener("click", () => editPlan(!editing));
  if ($("btn-cancel-plan")) $("btn-cancel-plan").addEventListener("click", cancelEditPlan);
  $("btn-expand-plan").addEventListener("click", () => expandPlan(!workspace.classList.contains("plan-expanded")));
  $("btn-plan-import").addEventListener("click", () => $("plan-import").click());
  $("btn-import-empty").addEventListener("click", () => $("plan-import").click());

  function locateStage(index, fromTask = false) {
    const task = currentTaskPlan(D.run.getState());
    if (fromTask && task && task !== curPlanName) {
      toast("请先切回任务方案 " + task);
      return;
    }
    const headings = Array.from($("plan-preview").querySelectorAll("h2"))
      .filter(h => /^(阶段|stage|phase)\s*\d+/i.test(h.textContent.trim()));
    const heading = headings[index];
    if (!heading) { toast("当前方案中没有对应的阶段标题"); return; }
    if (editing && !workspace.classList.contains("plan-expanded")) editPlan(false);
    if (getComputedStyle($("plan-preview")).display === "none") editPlan(false);
    D.planProgress.pauseFollow();
    heading.scrollIntoView({block: "start", inline: "nearest"});
    heading.classList.add("located");
    setTimeout(() => heading.classList.remove("located"), 1500);
  }
  $("back-to-plan").addEventListener("click", () => {
    selectPlan(currentTaskPlan(D.run.getState())).catch(err => D.notifyError(err));
  });
  function updateContext(st) {
    const p = projects.find(p => p.id === D.pid);
    if (!p || !st) return;
    if (p.status !== st.status || p.running !== st.running || p.is_git !== st.is_git) {
      Object.assign(p, {status:st.status, running:st.running, is_git:st.is_git});
      renderProjects();
    }
    const task = currentTaskPlan(st);
    $("task-context").hidden = !task || task === curPlanName;
    $("plan-name").textContent = "当前任务使用 " + task;
    $("back-to-plan").hidden = !Array.from($("plans-list").children).some(b => b.dataset.plan === task);
    workspace.classList.toggle("needs-plan", !curPlanName && st.status === "idle" && !st.lock);
    $("btn-run-this-plan").disabled = !curPlanName || $("btn-start").disabled;
    const locked = Boolean(st.running && task && [task, projectPath(st, st.verification_plan)].includes(curPlanName) && curPlanName);
    verifySelect.disabled = Boolean(st.running && task === curPlanName);
    if (curPlanName && locked !== planReadonly) {
      updatePlanButtons(true, locked);
      if (locked) editPlan(false);
    }
  }
  D.workspace = {
    updateContext,
    plan: () => curPlanName,
    locateStage,
    newTask: () => startSelectedPlan(),
    createPlan: () => $("btn-new-plan").click(),
    cancelEditPlan,
  };

  function renderOutline(data) {
    currentOutline = data;
    D.planProgress.bind(curPlanName, data.progress);
    const linked = availablePlans.find(p => p.name === verifySelect.value);
    const warns = (data.warnings || []).filter(w => !linked?.chars || w !== data.verification_warning);
    const ol = $("plan-outline-list"), wl = $("plan-warnings");
    ol.textContent = ""; wl.textContent = "";
    const stages = (data && data.stages) || [];
    const count = stages.length >= 2 ? stages.length : 1;
    const roadmap = $("plan-roadmap");
    roadmap.textContent = "";
    roadmap.hidden = !curPlanName;
    if (curPlanName) {
      roadmap.appendChild(el("h3", null, "执行计划"));
      const steps = stages.length > 1 ? stages.map(s => s.title) : ["按方案实施", "独立验证"];
      for (const [i, title] of steps.entries()) {
        const attrs = {className: "road-step"};
        if (stages.length > 1) attrs.onClick = () => locateStage(i);
        roadmap.appendChild(el(stages.length > 1 ? "button" : "div", attrs, el("b", null, String(i + 1)),
          el("span", null, title.replace(/^(阶段|phase|stage)\s*\d+\s*[:：.、·\-—]?\s*/i, ""))));
      }
    }
    const chars = $("plan-editor").value.length + (linked?.chars || 0);
    $("plan-stats").textContent = count + " 个阶段 · " + (linked ? "共 " : "") + chars + " 字"
      + (warns.length ? " · " + warns.length + " 条提示" : "");
    $("plan-stats").title = "查看阶段大纲和方案体检";
    if (stages.length >= 2) {
      ol.appendChild(el("div", { style: "font-weight:600;margin-bottom:4px" }, "识别到 " + stages.length + " 个阶段："));
      stages.forEach((s, i) => {
        ol.appendChild(el("button", { className: "outline-item", onClick: () => locateStage(i) },
          el("span", null, s.title),
          el("span", { className: "outline-chars" }, s.chars + " 字")
        ));
      });
    } else {
      ol.textContent = "单阶段方案（未包含 ≥2 个 ## 阶段 N 标题）";
    }
    if (!warns.length) wl.appendChild(el("div", { className: "pf-ok mono-sm" }, "✓ 未发现问题"));
    for (const w of warns) wl.appendChild(el("div", { className: "event-note warning" }, "⚠ " + w));
  }

  function updatePlanButtons(hasPlan, readonly) {
    planReadonly = Boolean(readonly);
    $("btn-edit-plan").hidden = !hasPlan || planReadonly;
    $("plan-editor").readOnly = planReadonly;
    $("plan-ai-badge").hidden = !hasPlan || availablePlans.find(p => p.name === curPlanName)?.role !== "generated";
    $("plan-ro-badge").hidden = !hasPlan || !planReadonly;
    panel.querySelector(".plan-foot").hidden = !hasPlan;
    $("btn-save-plan").disabled = !hasPlan || planReadonly;
    $("btn-run-this-plan").disabled = !hasPlan;
    $("btn-rename-plan").disabled = !hasPlan || Boolean(readonly);
    $("btn-delete-plan").disabled = !hasPlan || Boolean(readonly);
    $("plans-empty").hidden = hasPlan;
    $("plans-split").hidden = !hasPlan;
  }

  async function selectPlan(name, force, background = false) {
    if (!force && name === curPlanName) {
      remember(planKey(), name);
      return;
    }
    if (!force && !await guardUnsavedPlan()) return;
    const seq = ++planSeq;
    clearTimeout(planOutlineTimer);
    const data = await api("GET", D.apiBase() + "/plan?name=" + encodeURIComponent(name));
    if (seq !== planSeq || (background && (editing || planDirty))) return;
    if (!force) remember(planKey(), name);
    curPlanName = name;
    fillVerification(verifySelect, $("verification-row"), availablePlans, name);
    $("verification-open").disabled = !verifySelect.value;
    verifySelect.title = verifySelect.value;
    $("plan-cur-name").title = name;
    $("plan-cur-name").textContent = data.name;
    planSavedText = data.text || "";
    $("plan-editor").value = planSavedText;
    setPlanDirty(false);
    updatePlanButtons(true, data.readonly);
    editPlan(false);
    $("plan-preview").scrollTop = 0;
    updateContext(D.run.getState());
    D.run.planChanged();
    setMarkdown($("plan-preview"), planSavedText);
    renderOutline(data);
    for (const b of $("plans-list").querySelectorAll(".plan-item")) b.classList.toggle("active", b.dataset.plan === name);
  }

  async function loadPlansView(background = false, reset = false) {
    if (!D.pid) { D.go("#/projects"); return; }
    const seq = background ? planSeq : ++planSeq;
    const data = await api("GET", D.apiBase() + "/plans");
    const signature = JSON.stringify(data);
    if (seq !== planSeq || (background && (signature === planSignature || planDirty || editing || workspace.inert))) return;
    planSignature = signature;
    availablePlans = data.plans || [];
    const box = $("plans-list"); box.textContent = "";
    const plans = availablePlans;
    displayAnalysis();
    const roles = {generated:"AI 生成", implementation: "实施", verification: "验证", combined: "实施与验证"};
    for (const p of plans) {
      box.appendChild(el("button", { className: "plan-item" + (p.name === curPlanName ? " active" : ""), "data-plan": p.name, onClick: () => selectPlan(p.name).catch(e => D.notifyError(e)) },
        el("strong", null, p.name),
        el("span", { className: "mono-sm" }, (roles[p.role] ? roles[p.role] + " · " : "") + (p.stages >= 2 ? (p.stages + " 阶段 · ") : "单阶段 · ") + p.chars + " 字")
      ));
    }
    const obox = $("other-md-box"), olist = $("other-md-list");
    olist.textContent = "";
    if ((data.other_md || []).length) {
      obox.hidden = false;
      for (const f of data.other_md) {
        olist.appendChild(el("button", { className: "menu-btn sm", onClick: async () => {
          const base = D.apiBase();
          try {
            const src = await api("GET", base + "/plan?name=" + encodeURIComponent(f));
            if (base === D.apiBase()) await importPlan({name: f, text: async () => src.text});
          } catch (e) { D.notifyError(e); }
        } }, "导入 " + f));
      }
    } else obox.hidden = true;
    const state = D.run.getState();
    const task = currentTaskPlan(state);
    const remembered = preference(planKey());
    const fallback = autoPlans ? data.default_plan : plans[0]?.name;
    const chosen = [state?.running ? task : null, reset ? null : remembered, reset ? null : task, fallback].find(name => plans.some(p => p.name === name));
    if (chosen) {
      await selectPlan(chosen, true, background);
    } else {
      const ambiguous = plans.length > 0;
      $("plan-empty-title").textContent = ambiguous ? "发现多份方案" : "还没有方案";
      $("plan-empty-tip").textContent = ambiguous ? "选择本项目要用的方案，工作台会记住你的选择。"
        : "放入方案文件后，返回工作台即可自动识别。";
      $("btn-choose-plan").hidden = !ambiguous;
      $("btn-ai-empty").hidden = !aiPlanning || ambiguous;
      $("btn-new-plan-empty").hidden = ambiguous || aiPlanning;
      if (aiPlanning && !ambiguous) $("plan-empty-tip").textContent = "放入项目文件或用一句话描述目标，AI 会生成方案与验证方案。";
      $("verification-row").hidden = true;
      verifySelect.textContent = "";
      curPlanName = ""; planSavedText = ""; setPlanDirty(false);
      $("plan-cur-name").textContent = ambiguous ? "选择方案" : "暂无方案";
      $("plan-cur-name").title = "";
      $("plan-ro-badge").hidden = true;
      $("plan-editor").value = "";
      updatePlanButtons(false, true);
      editPlan(false);
      expandPlan(false);
      updateContext(D.run.getState());
      D.run.planChanged();
      setMarkdown($("plan-preview"), "");
      renderOutline({ stages: [], warnings: [] });
    }
  }

  async function saveCurrentPlan() {
    if (!curPlanName) { toast("请先新建或选择一个方案"); return false; }
    try {
      const txt = $("plan-editor").value;
      const seq = planSeq;
      const res = await api("PUT", D.apiBase() + "/plan?name=" + encodeURIComponent(curPlanName), { text: txt });
      if (seq !== planSeq) return false;
      planSavedText = txt;
      setPlanDirty($("plan-editor").value !== txt);
      if (planDirty) return false;
      renderOutline(res);
      toast("已保存 " + curPlanName);
      editPlan(false);
      const note = $("plans-list").querySelector(".active .mono-sm");
      if (note) note.textContent = (res.stages?.length || 1) + " 阶段 · " + txt.length + " 字";
      return true;
    } catch (e) { D.notifyError(e); return false; }
  }

  // Unified modal for creating and renaming plans (replaces window.prompt)
  let planDialogMode = "create";
  function openPlanNameDialog(mode) {
    planDialogMode = mode;
    $("pn-error").hidden = true;
    if (mode === "rename") {
      $("pn-title").textContent = "重命名方案";
      $("pn-label").textContent = "新路径（相对项目根目录，必须以 .md 结尾）";
      $("pn-input").value = curPlanName;
    } else {
      $("pn-title").textContent = "新建方案";
      $("pn-label").textContent = "方案名称或路径（留前缀则自动存入 plans/<名称>.md）";
      $("pn-input").value = "feature";
    }
    $("plan-name-dialog").showModal();
    $("pn-input").select();
  }
  $("pn-cancel").addEventListener("click", () => $("plan-name-dialog").close());
  $("plan-name-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const raw = $("pn-input").value.trim();
    if (!raw) return;
    $("pn-error").hidden = true;
    try {
      if (planDialogMode === "rename") {
        const nextName = raw.endsWith(".md") ? raw : (raw + ".md");
        await api("POST", D.apiBase() + "/plan/rename", { old_name: curPlanName, new_name: nextName });
        $("plan-name-dialog").close();
        curPlanName = nextName;
        remember(planKey(), curPlanName);
        setPlanDirty(false);
        await loadPlansView();
        toast("已重命名为 " + nextName);
      } else {
        const clean = raw.replace(/\.md$/i, "");
        const name = (clean.includes("/") || /^PLAN/i.test(clean)) ? (clean + ".md") : ("plans/" + clean + ".md");
        if (Array.from($("plans-list").children).some(b => b.dataset.plan === name)) {
          throw new Error("已有同名方案，请更换名称。");
        }
        const title = clean.split("/").pop();
        const tpl = "# " + title + "\n\n## 阶段 1：核心实现\n描述第一阶段目标与接口。\n\n## 阶段 2：完善与验证\n描述验收测试与运行命令：`python3 -m unittest`\n";
        await api("PUT", D.apiBase() + "/plan?name=" + encodeURIComponent(name), { text: tpl });
        $("plan-name-dialog").close();
        curPlanName = name;
        remember(planKey(), name);
        setPlanDirty(false);
        await loadPlansView();
        editPlan(true);
        toast("已新建 " + name);
      }
    } catch (err) {
      $("pn-error").textContent = err.message;
      $("pn-error").hidden = false;
    }
  });

  $("plan-editor").addEventListener("input", () => {
    const txt = $("plan-editor").value;
    setPlanDirty(txt !== planSavedText);
    setMarkdown($("plan-preview"), txt);
    D.planProgress.bind("", null);
    clearTimeout(planOutlineTimer);
    const seq = planSeq;
    planOutlineTimer = setTimeout(async () => {
      if (seq !== planSeq) return;
      try {
        const data = await api("POST", D.apiBase() + "/plan/outline", { text: txt });
        if (seq === planSeq && $("plan-editor").value === txt) renderOutline(data);
      } catch (_) {}
    }, 250);
  });
  $("plan-editor").addEventListener("keydown", (e) => {
    if (e.key.toLowerCase() === "s" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); saveCurrentPlan(); }
  });
  $("btn-save-plan").addEventListener("click", saveCurrentPlan);
  async function startSelectedPlan() {
    if (planDirty) {
      const ok = await confirmModal("方案尚未保存", "先保存「" + curPlanName + "」的修改，再配置任务？", "保存并继续");
      if (!ok || !(await saveCurrentPlan())) return;
    }
    await openWizard(curPlanName);
  }
  $("btn-run-this-plan").addEventListener("click", startSelectedPlan);
  $("btn-new-plan").addEventListener("click", async () => { if (await guardUnsavedPlan()) openPlanNameDialog("create"); });
  $("btn-new-plan-empty").addEventListener("click", () => openPlanNameDialog("create"));
  $("btn-rename-plan").addEventListener("click", async () => { if (curPlanName && await guardUnsavedPlan()) openPlanNameDialog("rename"); });
  $("btn-delete-plan").addEventListener("click", async () => {
    if (!curPlanName) return;
    const ok = await confirmModal("删除方案文件", "确定永久删除项目中的方案文件「" + curPlanName + "」吗？", "确认删除", true);
    if (!ok) return;
    try {
      await api("DELETE", D.apiBase() + "/plan?name=" + encodeURIComponent(curPlanName));
      toast("已删除 " + curPlanName);
      remember(planKey(), null);
      remember(verifyKey(curPlanName), null);
      curPlanName = ""; setPlanDirty(false);
      await loadPlansView();
    } catch (e) { D.notifyError(e); }
  });
  const dz = $("plan-drop-zone");
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("dragover"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", async (e) => {
    e.preventDefault(); dz.classList.remove("dragover");
    await importPlan(e.dataTransfer?.files[0]);
  });
  dz.addEventListener("click", () => $("plan-import").click());
  $("plan-import").addEventListener("change", e => {
    const file = e.target.files[0];
    e.target.value = "";
    if (file) importPlan(file);
  });
  async function importPlan(file) {
    const base = D.apiBase();
    if (!file || !file.name.endsWith(".md")) { toast("请拖入 .md 文件"); return; }
    if (!(await guardUnsavedPlan())) return;
    const text = await file.text();
    if (base !== D.apiBase()) return;
    const target = "plans/" + file.name;
    if (Array.from($("plans-list").children).some(b => b.dataset.plan === target)
        && !await confirmModal("覆盖同名方案", "已存在「" + target + "」，是否覆盖？", "覆盖", true)) return;
    try {
      await api("PUT", base + "/plan?name=" + encodeURIComponent(target), { text });
      if (base !== D.apiBase()) return;
      closeMenus();
      curPlanName = target;
      remember(planKey(), target);
      setPlanDirty(false);
      await loadPlansView();
      toast("已导入 " + target);
    } catch (err) { D.notifyError(err); }
  }

  // ──── Single-Screen Start Confirm (#start-dialog) ────
  function wizardRolePayload() {
    const iv = wizImplEd ? wizImplEd.getValue() : { cli: "claude", model: "", effort: "", permission_preset: "standard" };
    const vv = wizVerEd ? wizVerEd.getValue() : { cli: "codex", model: "", effort: "", permission_preset: "standard" };
    const body = {
      impl: iv.cli, impl_model: iv.model, impl_effort: iv.effort,
      verify: vv.cli, verify_model: vv.model, verify_effort: vv.effort,
      impl_preset: iv.permission_preset, verify_preset: vv.permission_preset,
    };
    if (iv.permission_preset === "custom") body.impl_args = iv.args || [];
    if (vv.permission_preset === "custom") body.verify_args = vv.args || [];
    return body;
  }

  function updateWizWarningsAndSummary() {
    const iv = wizImplEd ? wizImplEd.getValue() : { cli: "claude", model: "", effort: "", permission_preset: "standard" };
    const vv = wizVerEd ? wizVerEd.getValue() : { cli: "codex", model: "", effort: "", permission_preset: "standard" };
    $("wiz-roles-summary").textContent = RE.formatPairSummary(iv, vv);
    RE.updatePairWarnings($("wiz-same-cli-warn"), $("wiz-perm-warn"), wizEnv, iv, vv);

    const plan = $("dlg-plan").hidden ? $("dlg-plan-custom").value.trim() : $("dlg-plan").value;
    const pm = (document.querySelector('input[name="pause_mode"]:checked') || {}).value || "never";
    const flag = pm === "every" ? " --pause" : (pm === "stage" ? " --pause-at-stage" : "");
    const quote = path => /^[a-z0-9_.\/-]+$/i.test(path) ? path : "'" + path.replace(/'/g, "'\\''") + "'";
    const verification = $("dlg-verification").value;
    const permNotes = [];
    if (iv.permission_preset && iv.permission_preset !== "standard") {
      permNotes.push("实施权限:" + iv.permission_preset + (iv.permission_preset === "custom" && (iv.args || []).length ? "(" + RE.formatCliArgs(iv.args) + ")" : ""));
    }
    if (vv.permission_preset && vv.permission_preset !== "standard") {
      permNotes.push("验证权限:" + vv.permission_preset + (vv.permission_preset === "custom" && (vv.args || []).length ? "(" + RE.formatCliArgs(vv.args) + ")" : ""));
    }
    $("wiz-cmd-summary").textContent = "tandem.py run " + quote(plan)
      + (verification ? " --verification-plan " + quote(verification) : "")
      + " --impl " + (iv.model ? iv.cli + ":" + iv.model : iv.cli)
      + (iv.effort ? " --impl-effort " + iv.effort : "")
      + " --verify " + (vv.model ? vv.cli + ":" + vv.model : vv.cli)
      + (vv.effort ? " --verify-effort " + vv.effort : "")
      + " --rounds " + ($("dlg-rounds").value || 5) + flag
      + (permNotes.length ? "  # " + permNotes.join("，") : "");
  }

  function renderPreflightChecks(box, checks, onRecheck) {
    box.textContent = "";
    let errCount = 0;
    for (const c of checks) {
      if (c.level === "error") errCount++;
      const icon = c.level === "ok" ? "✓" : (c.level === "warn" ? "⚠" : "✖");
      const row = el("div", { className: "preflight-item", "data-check-id": c.id || "" },
        el("span", { className: "pf-" + c.level }, icon + " " + c.label + "：" + c.detail)
      );
      if (c.id === "git" && c.level !== "ok") {
        row.appendChild(el("button", { type: "button", className: "sm", onClick: async () => {
          await api("POST", D.apiBase() + "/git-init", {}); toast("已初始化 git"); if (onRecheck) onRecheck();
        } }, "初始化 git"));
      }
      if (c.id === "git_clean" && c.level !== "ok") {
        row.appendChild(el("button", { type: "button", className: "sm", onClick: async () => {
          try {
            const r = await api("POST", D.apiBase() + "/git-commit", {});
            toast(r && r.committed ? "已提交当前改动" : ((r && r.detail) || "没有可提交的改动"));
          } catch (e) { D.notifyError(e, { near: "wiz-submit-error" }); }
          if (onRecheck) onRecheck();
        } }, "先提交一次"));
      }
      box.appendChild(row);
    }
    return errCount;
  }

  const wizPreflightChecks = new Map();
  let wizPreflightDebounce = 0;

  async function runPreflightInto(box, cacheMap, rolePayload, { ping = false, onResult, onRecheck } = {}) {
    const seq = ++wizPreflightSeq;
    if (!ping) {
      cacheMap.clear();
      box.textContent = "正在执行环境预检…";
    } else {
      const list = [...cacheMap.values(), { id: "_ping_pending", level: "warn", label: "连通性测试", detail: "检测中…" }];
      renderPreflightChecks(box, list, onRecheck);
    }
    try {
      const res = await api("POST", D.apiBase() + "/preflight", { ...rolePayload, ping: Boolean(ping) });
      if (seq !== wizPreflightSeq) return;
      for (const c of (res.checks || [])) {
        const key = c.id || c.label;
        if (!ping || !cacheMap.has(key) || String(key).startsWith("ping")) {
          cacheMap.set(key, c);
        }
      }
    } catch (e) {
      if (seq !== wizPreflightSeq) return;
      cacheMap.set(ping ? "ping_err" : "_env_err", {
        id: ping ? "ping_err" : "_env_err",
        level: ping ? "warn" : "error",
        label: ping ? "连通性测试" : "环境预检",
        detail: e.message,
      });
    }
    const errCount = renderPreflightChecks(box, Array.from(cacheMap.values()), onRecheck);
    if (onResult) onResult(errCount);
  }

  function runWizPreflight(ping = false) {
    if (!ping) {
      $("wiz-force-submit").hidden = true;
      $("wiz-submit-error").hidden = true;
    }
    runPreflightInto($("wiz-preflight"), wizPreflightChecks, wizardRolePayload(), {
      ping,
      onResult: (errCount) => {
        $("wiz-submit").disabled = errCount > 0;
        $("wiz-force-submit").hidden = errCount === 0;
        if (errCount > 0) {
          $("wiz-submit-error").textContent = "预检发现 " + errCount + " 项阻塞错误，建议修正后再启动，或点击「仍要开始」。";
          $("wiz-submit-error").hidden = false;
        } else {
          $("wiz-submit-error").hidden = true;
        }
      },
      onRecheck: () => runWizPreflight(false),
    });
  }

  function scheduleWizPreflight() {
    clearTimeout(wizPreflightDebounce);
    if (!$("start-dialog").open) return;
    wizPreflightDebounce = setTimeout(() => {
      if ($("start-dialog").open) runWizPreflight(false);
    }, 220);
  }

  async function openPreflightDialog() {
    if (!D.pid && !D.DEFAULT_PID) return;
    const dlg = $("preflight-dialog");
    const pfCache = new Map();
    const buildPayload = async () => {
      const cfg = await api("GET", D.apiBase() + "/config");
      const st = D.run.getState();
      const effImpl = (st && st.agents && st.agents.implementer) ? st.agents.implementer : cfg.implementer;
      const effVer = (st && st.agents && st.agents.verifier) ? st.agents.verifier : cfg.verifier;
      const payload = {
        impl: effImpl.cli, impl_model: effImpl.model || "", impl_effort: effImpl.effort || "",
        verify: effVer.cli, verify_model: effVer.model || "", verify_effort: effVer.effort || "",
        impl_preset: effImpl.permission_preset || "standard",
        verify_preset: effVer.permission_preset || "standard",
      };
      if (payload.impl_preset === "custom" && Array.isArray(effImpl.args)) payload.impl_args = effImpl.args;
      if (payload.verify_preset === "custom" && Array.isArray(effVer.args)) payload.verify_args = effVer.args;
      return payload;
    };
    const run = async (ping = false) => {
      try {
        const payload = await buildPayload();
        await runPreflightInto($("pf-dialog-body"), pfCache, payload, { ping, onRecheck: () => run(false) });
      } catch (e) { $("pf-dialog-body").textContent = "预检失败：" + e.message; }
    };
    $("pf-dialog-rerun").onclick = () => run(false);
    if ($("pf-dialog-ping")) $("pf-dialog-ping").onclick = () => run(true);
    $("pf-dialog-close").onclick = () => dlg.close();
    if (!dlg.open) dlg.showModal();
    run(false);
  }
  D.openPreflightDialog = openPreflightDialog;

  async function openWizard(preferredPlan) {
    if (!D.pid && !D.DEFAULT_PID) { toast("请先选择项目"); return; }
    const pid = D.pid, seq = routeSeq;
    if ($("start-dialog").open || workspace.hasAttribute("aria-busy")) return;
    workspace.setAttribute("aria-busy", "true");
    try {
      const [plansData, cfg, env] = await Promise.all([
        api("GET", D.apiBase() + "/plans"),
        api("GET", D.apiBase() + "/config"),
        api("GET", "/api/env?pid=" + encodeURIComponent(D.pid || "")),
      ]);
      if (pid !== D.pid || seq !== routeSeq) return;
      wizEnv = env;
      $("wiz-env-summary").textContent = RE.envSummaryText(env);
      $("wiz-submit").textContent = "开始任务";
      $("wiz-plan-editor").hidden = true;
      $("wiz-plan-toggle").textContent = "更改";
      $("wiz-roles-editor").hidden = true;
      $("wiz-roles-toggle").textContent = "更改";
      $("wiz-cmd-details").open = false;
      $("wiz-submit-error").hidden = true;
      $("wiz-force-submit").hidden = true;

      const sel = $("dlg-plan"), custom = $("dlg-plan-custom");
      sel.textContent = "";
      const plans = (plansData.plans || []).map((x) => x.name);
      if (plans.length) {
        sel.hidden = false; custom.hidden = true;
        for (const p of plans) sel.appendChild(el("option", { value: p }, p));
        if (preferredPlan && plans.includes(preferredPlan)) sel.value = preferredPlan;
        else if (plansData.default_plan) sel.value = plansData.default_plan;
      } else {
        sel.hidden = true; custom.hidden = false; custom.value = preferredPlan || "PLAN.md";
      }

      const updatePlanSummary = async () => {
        const nm = sel.hidden ? custom.value.trim() : sel.value;
        const verify = $("dlg-verification");
        fillVerification(verify, $("wiz-verification-row"), plansData.plans || [], nm);
        let stageInfo = "单阶段";
        if (nm) {
          try {
            const p = await api("GET", D.apiBase() + "/plan?name=" + encodeURIComponent(nm));
            if (p.stages && p.stages.length >= 2) {
              stageInfo = p.stages.length + " 个阶段";
              $("wiz-outline").textContent = "识别到 " + p.stages.length + " 个阶段：" + p.stages.map((s) => s.title).join(" → ");
            } else {
              $("wiz-outline").textContent = "单阶段方案";
            }
            const radio = document.querySelector('input[name="pause_mode"][value="' + (p.stages && p.stages.length >= 2 ? "stage" : "never") + '"]');
            if (radio) radio.checked = true;
          } catch (_) { $("wiz-outline").textContent = ""; }
        } else {
          $("wiz-outline").textContent = "";
        }
        const vName = verify.value;
        $("wiz-plan-summary").textContent = (nm || "未选择方案") + " · " + stageInfo + (vName ? (" · 验证方案：" + vName) : "");
        updateWizWarningsAndSummary();
      };
      sel.onchange = updatePlanSummary;
      custom.oninput = updatePlanSummary;
      $("dlg-verification").onchange = () => {
        const nm = sel.hidden ? custom.value.trim() : sel.value;
        const vName = $("dlg-verification").value;
        const curSummary = $("wiz-plan-summary").textContent.split(" · 验证方案：")[0];
        $("wiz-plan-summary").textContent = curSummary + (vName ? (" · 验证方案：" + vName) : "");
        updateWizWarningsAndSummary();
      };

      const onWizRoleChange = () => {
        updateWizWarningsAndSummary();
        scheduleWizPreflight();
      };
      wizImplEd = D.RoleEditor.mount($("wiz-impl-slot"), {
        role: "implementer", env, value: cfg.implementer, advanced: false,
        onChange: onWizRoleChange,
      });
      wizVerEd = D.RoleEditor.mount($("wiz-verify-slot"), {
        role: "verifier", env, value: cfg.verifier, advanced: false,
        onChange: onWizRoleChange,
      });
      $("dlg-rounds").value = cfg.max_rounds || 5;
      await updatePlanSummary();

      if (pid !== D.pid || seq !== routeSeq) return;
      $("wiz-submit").disabled = false;
      $("start-dialog").showModal();
      runWizPreflight(false);
    } catch (e) { D.notifyError(e); }
    finally { workspace.removeAttribute("aria-busy"); }
  }
  D.openWizard = openWizard;

  $("wiz-plan-toggle").addEventListener("click", () => {
    const show = $("wiz-plan-editor").hidden;
    $("wiz-plan-editor").hidden = !show;
    $("wiz-plan-toggle").textContent = show ? "收起" : "更改";
  });
  $("wiz-roles-toggle").addEventListener("click", () => {
    const show = $("wiz-roles-editor").hidden;
    $("wiz-roles-editor").hidden = !show;
    $("wiz-roles-toggle").textContent = show ? "收起" : "更改";
  });
  $("btn-wiz-redetect").addEventListener("click", async () => {
    const btn = $("btn-wiz-redetect");
    btn.disabled = true; btn.textContent = "检测中…";
    try {
      const env = await api("GET", "/api/env?force=1&pid=" + encodeURIComponent(D.pid || ""));
      wizEnv = env;
      $("wiz-env-summary").textContent = RE.envSummaryText(env);
      wizImplEd?.setEnv(env);
      wizVerEd?.setEnv(env);
      toast("已刷新本机 Agent 与模型列表");
    } catch (e) { D.notifyError(e, { near: "wiz-submit-error" }); }
    finally { btn.disabled = false; btn.textContent = "重新检测"; }
  });
  $("btn-wiz-recheck").addEventListener("click", () => runWizPreflight(false));
  if ($("btn-wiz-ping")) $("btn-wiz-ping").addEventListener("click", () => runWizPreflight(true));
  $("dlg-rounds").addEventListener("input", updateWizWarningsAndSummary);
  for (const r of document.querySelectorAll('input[name="pause_mode"]')) r.addEventListener("change", updateWizWarningsAndSummary);
  $("dlg-cancel").addEventListener("click", () => $("start-dialog").close());

  async function submitStartDialog() {
    if (D.settings.notifications !== false && typeof Notification !== "undefined" && Notification.permission === "default") {
      try { Notification.requestPermission(); } catch (_) {}
    }
    const plan = $("dlg-plan").hidden ? $("dlg-plan-custom").value.trim() : $("dlg-plan").value;
    const roleBody = wizardRolePayload();
    if (RE.isFullPermissionEffective(wizEnv, roleBody.impl, roleBody.impl_preset)
        || RE.isFullPermissionEffective(wizEnv, roleBody.verify, roleBody.verify_preset)) {
      const ok = await confirmModal(
        "确认完全放开权限",
        "所选 Agent 将以完全放开权限运行（不经审批直接执行命令与修改文件）。建议仅在独立 git 仓库中使用，确定开始吗？",
        "确认并开始",
        false
      );
      if (!ok) return;
    }
    const body = {
      plan,
      verification_plan: $("dlg-verification").value || null,
      rounds: Number($("dlg-rounds").value) || 5,
      ...roleBody,
      pause_mode: (document.querySelector('input[name="pause_mode"]:checked') || {}).value || "never",
    };
    const subBtn = $("wiz-submit"), forceBtn = $("wiz-force-submit");
    subBtn.disabled = forceBtn.disabled = true;
    $("wiz-submit-error").hidden = true;
    try {
      await api("POST", D.apiBase() + "/run", body);
      $("start-dialog").close();
      expandPlan(false);
      if (plan !== curPlanName) remember(planKey(), plan);
      if (body.verification_plan !== (verifySelect.value || null) && !$("wiz-verification-row").hidden) {
        remember(verifyKey(plan), body.verification_plan || "");
      }
      curPlanName = plan;
      if (D.view !== "workspace") D.go(projectHash(D.pid));
      else {
        await D.run.load(true);
        await loadPlansView();
      }
      toast("任务已开始");
    } catch (err) {
      $("wiz-submit-error").textContent = "开始失败：" + err.message;
      $("wiz-submit-error").hidden = false;
    } finally {
      subBtn.disabled = forceBtn.disabled = false;
    }
  }
  $("start-form").addEventListener("submit", (e) => { e.preventDefault(); submitStartDialog(); });
  $("wiz-force-submit").addEventListener("click", () => submitStartDialog());

  // ──── Runtime Quick Role / Model / Thinking Switcher (#roles-dialog) ────
  function updateRolesHints() {
    const st = D.run.getState();
    const isRunning = Boolean(st && st.status === "running");
    const sessions = (st && st.sessions) || {};
    const iv = rdImplEd ? rdImplEd.getValue() : {};
    const vv = rdVerEd ? rdVerEd.getValue() : {};
    RE.updatePairWarnings($("rd-same-cli-warn"), $("rd-perm-warn"), rdEnv, iv, vv);
    for (const [r, ed, val] of [["implementer", rdImplEd, iv], ["verifier", rdVerEd, vv]]) {
      if (!ed) continue;
      const orig = (rdOrig && rdOrig[r]) || {};
      const cliChanged = Boolean(orig.cli && orig.cli !== val.cli);
      const hasSession = Boolean(sessions[r] || (st && st.status && st.status !== "idle"));
      ed.setBadge(isRunning ? "运行中可调" : (sessions[r] ? "已有会话" : ""));
      if (cliChanged && hasSession) {
        ed.setHint(isRunning
          ? "跨 Agent 切换：当前轮完成后生效，将自动携带方案与历史进度为新 Agent 建立会话。"
          : "跨 Agent 切换：将自动携带方案与历史进度建立新会话，无需重跑已完成阶段。");
      } else if (isRunning) {
        ed.setHint("同 Agent 调整：保留现有会话上下文，该角色下一次调用生效（如需立即切换请先点停止再继续）。");
      } else if (sessions[r]) {
        ed.setHint("同 Agent 调整：保留现有会话上下文，点「继续任务 / 重试」后立即生效。");
      } else {
        ed.setHint("保存后将同步更新项目配置，并用于下一次调用。");
      }
    }
  }

  async function openRolesDialog(focusRole) {
    if (!D.pid && !D.DEFAULT_PID) { toast("请先选择项目"); return; }
    const dlg = $("roles-dialog");
    if (!dlg || dlg.open) return;
    $("rd-error").hidden = true;
    try {
      const [cfg, env] = await Promise.all([
        api("GET", D.apiBase() + "/config"),
        api("GET", "/api/env?pid=" + encodeURIComponent(D.pid || "")),
      ]);
      const st = D.run.getState();
      const curImpl = (st && st.agents && st.agents.implementer)
        ? { ...st.agents.implementer }
        : { ...(cfg.implementer || {}) };
      const curVer = (st && st.agents && st.agents.verifier)
        ? { ...st.agents.verifier }
        : { ...(cfg.verifier || {}) };
      rdEnv = env;
      rdOrig = { implementer: { ...curImpl }, verifier: { ...curVer } };
      $("rd-env-summary").textContent = RE.envSummaryText(env);
      rdImplEd = D.RoleEditor.mount($("rd-impl-slot"), {
        role: "implementer", env, value: curImpl, advanced: false, onChange: updateRolesHints,
      });
      rdVerEd = D.RoleEditor.mount($("rd-verify-slot"), {
        role: "verifier", env, value: curVer, advanced: false, onChange: updateRolesHints,
      });
      updateRolesHints();
      dlg.showModal();
      if (focusRole === "verifier") rdVerEd.focusModel();
      else if (focusRole === "implementer") rdImplEd.focusModel();
    } catch (e) { D.notifyError("无法打开角色调整：" + e.message); }
  }
  D.openRolesDialog = openRolesDialog;

  if ($("rd-cancel")) $("rd-cancel").addEventListener("click", () => $("roles-dialog").close());
  if ($("btn-rd-redetect")) $("btn-rd-redetect").addEventListener("click", async () => {
    const btn = $("btn-rd-redetect");
    btn.disabled = true; btn.textContent = "检测中…";
    try {
      const env = await api("GET", "/api/env?force=1&pid=" + encodeURIComponent(D.pid || ""));
      rdEnv = env;
      $("rd-env-summary").textContent = RE.envSummaryText(env);
      rdImplEd?.setEnv(env);
      rdVerEd?.setEnv(env);
      toast("已刷新本机 Agent 与模型列表");
    } catch (e) { D.notifyError(e, { near: "rd-error" }); }
    finally { btn.disabled = false; btn.textContent = "重新检测"; }
  });
  if ($("roles-form")) $("roles-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const saveBtn = $("rd-save"), errBox = $("rd-error");
    saveBtn.disabled = true; errBox.hidden = true;
    try {
      const payload = {
        implementer: rdImplEd.getValue(),
        verifier: rdVerEd.getValue(),
      };
      const res = await api("POST", D.apiBase() + "/roles", payload);
      $("roles-dialog").close();
      if (D.run.refresh) await D.run.refresh();
      const effs = Object.values((res && res.effects) || {});
      const inFlight = effs.some((x) => x && x.in_flight);
      const switched = effs.some((x) => x && x.cli_changed);
      toast(inFlight
        ? "已保存，当前轮结束后于下一轮生效"
        : (switched ? "已切换 Agent，下一轮将自动续接进度" : "角色配置已更新，下一次调用生效"));
    } catch (err) {
      errBox.textContent = err.message || "保存失败";
      errBox.hidden = false;
    } finally {
      saveBtn.disabled = false;
    }
  });

  // ──── History View (#/p/<pid>/history) ────
  function fmtAgentPair(agents, models) {
    if (!agents || (!agents.implementer && !agents.verifier)) return "";
    const fmtOne = (r) => {
      const a = agents[r];
      if (!a) return "—";
      if (typeof a === "object") return a.model ? (a.cli + ":" + a.model) : (a.cli || "—");
      const m = (models && models[r]) || "";
      return m ? (a + ":" + m) : a;
    };
    return fmtOne("implementer") + " → " + fmtOne("verifier");
  }

  async function openHistoryDetail(hid) {
    const root = $("history-root"); root.textContent = "加载归档…";
    const histExpanded = new Set();
    try {
      const [hst, hevs] = await Promise.all([
        api("GET", D.apiBase() + "/history/" + encodeURIComponent(hid) + "/state"),
        api("GET", D.apiBase() + "/history/" + encodeURIComponent(hid) + "/events"),
      ]);
      const cards = [];
      const cardMap = new Map();
      for (const ev of (hevs.events || [])) {
        if (ev.type === "turn_finished") {
          const item = { ...ev, state: "done" };
          cards.push(item);
          cardMap.set(item.label, item);
        }
      }
      const histCtx = { mode: "history", hid };
      const openHistCard = (c, tab) => D.run.openDrawerTab(c, tab || "report", histCtx);

      const curProjPath = projects.find((p) => p.id === D.pid)?.path || D.run.getState()?.workdir || "";
      const histPlanRel = (hst.plan && curProjPath && hst.plan.startsWith(curProjPath + "/"))
        ? hst.plan.slice(curProjPath.length + 1)
        : (hst.plan ? hst.plan.split("/").pop() : "");
      const renderDetail = () => {
        root.textContent = "";
        root.appendChild(el("div", { className: "view-head" },
          el("h2", null, "历史回看 · " + fmtHistId(hid)),
          el("div", { className: "banner-actions" },
            el("button", { onClick: () => loadHistoryView() }, "← 返回列表"),
            el("button", { className: "sm", onClick: () => openHistCard({ label: "all", role: "implementer" }, "changes") }, "查看改动"),
            el("button", { className: "sm", onClick: () => openHistCard({ label: "session", role: "implementer" }, "session") }, "查看会话"),
            el("button", { className: "sm", onClick: () => openHistCard({ label: "log", role: "implementer" }, "log") }, "查看原始日志"),
            el("button", { className: "primary", onClick: () => D.openWizard(histPlanRel) }, "以此为模板新建任务")
          )
        ));
        const u = hst.usage || {};
        const pair = fmtAgentPair(hst.agents);
        root.appendChild(el("div", { className: "panel-card", style: "margin-bottom:14px" },
          el("div", { className: "banner-row" },
            el("strong", null, (hst.plan ? hst.plan.split("/").pop() : "未知方案") + (pair ? (" · " + pair) : "") + " · 第 " + hst.round + " 轮"),
            el("span", { className: "pill", "data-status": hst.status }, STATUS_TEXT[hst.status] || hst.status)
          ),
          el("div", { className: "mono-sm" },
            "实施：输入 " + fmtK((u.implementer || {}).in) + " / 输出 " + fmtK((u.implementer || {}).out) + "（缓存 " + fmtHit(u.implementer) + "） · " +
            "验证：输入 " + fmtK((u.verifier || {}).in) + " / 输出 " + fmtK((u.verifier || {}).out) + "（缓存 " + fmtHit(u.verifier) + "）"
          )
        ));
        if (!cards.length) {
          root.appendChild(el("div", { className: "empty-hint" }, "该归档中没有轮次事件记录。"));
          return;
        }
        const nodes = D.run.buildStageTimeline(
          cards, hst.stages || [], hst.stage_log || [], histExpanded,
          hst.stage || 1, hst.status,
          (c) => openHistCard(c, "report"),
          (s) => { if (histExpanded.has(s)) histExpanded.delete(s); else histExpanded.add(s); renderDetail(); },
          (lbl) => cardMap.get(lbl)
        );
        const wrap = el("div", { style: "display:flex;flex-direction:column;gap:12px" });
        for (const n of nodes) wrap.appendChild(n);
        root.appendChild(wrap);
      };
      renderDetail();
    } catch (e) { root.textContent = "加载失败：" + e.message; }
  }

  async function loadHistoryView() {
    if (!D.pid) { D.go("#/projects"); return; }
    const root = $("history-root"); root.textContent = "加载中…";
    try {
      const data = await api("GET", D.apiBase() + "/history");
      root.textContent = "";
      root.appendChild(el("div", { className: "view-head" }, el("h2", null, "历史任务")));
      const items = data.items || [];
      if (!items.length) {
        root.appendChild(el("div", { className: "empty-hint" }, "还没有任务记录。任务结束后会显示在这里；归档后的任务也可以随时回看。"));
        return;
      }
      const grid = el("div", { className: "grid-cards" });
      for (const it of items) {
        const u = it.usage || {};
        const dur = (it.started && it.finished && it.finished >= it.started) ? (" · 耗时 " + fmtDur(it.finished - it.started)) : "";
        const pair = fmtAgentPair(it.agents, it.models);
        const stageInfo = (it.stages && it.stages.length >= 2)
          ? (" · " + (it.stage_log ? it.stage_log.length : 0) + "/" + it.stages.length + " 阶段")
          : (" · 第 " + (it.round || 0) + " 轮");
        const isCur = Boolean(it.current);
        const actions = isCur
          ? el("div", { className: "banner-actions" },
              el("button", { className: "primary sm", onClick: () => D.go(projectHash(D.pid)) }, "回到工作台"),
              el("button", { className: "sm", onClick: () => $("archive-dialog").showModal() }, "归档任务")
            )
          : el("div", { className: "banner-actions" },
              el("button", { className: "primary sm", onClick: () => openHistoryDetail(it.id) }, "只读回看")
            );
        grid.appendChild(el("div", { className: "panel-card" },
          el("div", { className: "card-top" },
            el("strong", { title: isCur ? "当前任务（未归档）" : it.id }, isCur ? "当前任务（未归档）" : fmtHistId(it.id)),
            el("span", { className: "pill", "data-status": it.status }, STATUS_TEXT[it.status] || it.status)
          ),
          el("div", { className: "mono-sm" }, (it.plan ? it.plan.split("/").pop() : "—") + stageInfo + dur),
          pair ? el("div", { className: "mono-sm" }, pair) : null,
          el("div", { className: "mono-sm" }, "实施 " + fmtK((u.implementer || {}).in) + "（缓存 " + fmtHit(u.implementer) + "） · 验证 " + fmtK((u.verifier || {}).in) + "（缓存 " + fmtHit(u.verifier) + "）"),
          actions
        ));
      }
      root.appendChild(grid);
    } catch (e) { root.textContent = "加载失败：" + e.message; }
  }
  D.onTaskArchived = async () => {
    if (D.view === "history") await loadHistoryView();
  };

  function syncSettingsTabs() {
    if (!D.pid) settingsTab = "global";
    for (const b of $("settings-tabs").querySelectorAll("[data-stab]")) {
      b.hidden = !D.pid && b.dataset.stab !== "global";
      b.classList.toggle("active", b.dataset.stab === settingsTab);
    }
  }

  // ──── Settings View (#/p/<pid>/settings & #/settings) ────
  async function loadSettingsView() {
    syncSettingsTabs();
    const body = $("settings-body"); body.textContent = "加载中…";

    try {
      if (settingsTab === "project") {
        let [cfg, env] = await Promise.all([
          api("GET", D.apiBase() + "/config"),
          api("GET", "/api/env?pid=" + encodeURIComponent(D.pid || "")),
        ]);
        body.textContent = "";
        const envBarText = el("span", { className: "mono-sm" }, RE.envSummaryText(env));
        const implSlot = el("div"), verSlot = el("div");
        const permWarn = el("div", { className: "event-note warning", hidden: true, style: "margin-top:10px" });
        const sameWarn = el("div", { className: "event-note warning", hidden: true, style: "margin-top:6px" });
        let implEd = null, verEd = null;
        const syncPairWarns = () => {
          if (implEd && verEd) RE.updatePairWarnings(sameWarn, permWarn, env, implEd.getValue(), verEd.getValue());
        };
        implEd = D.RoleEditor.mount(implSlot, {
          role: "implementer", env, value: cfg.implementer, advanced: true, onChange: syncPairWarns,
        });
        verEd = D.RoleEditor.mount(verSlot, {
          role: "verifier", env, value: cfg.verifier, advanced: true, onChange: syncPairWarns,
        });
        syncPairWarns();
        const redetectBtn = el("button", { className: "sm", onClick: async () => {
          redetectBtn.disabled = true; redetectBtn.textContent = "检测中…";
          try {
            env = await api("GET", "/api/env?force=1&pid=" + encodeURIComponent(D.pid || ""));
            envBarText.textContent = RE.envSummaryText(env);
            implEd.setEnv(env); verEd.setEnv(env);
            toast("已重新检测本机 Agent 与模型");
          } catch (e) { D.notifyError(e); }
          finally { redetectBtn.disabled = false; redetectBtn.textContent = "重新检测"; }
        } }, "重新检测");
        const origTimeoutSec = Number(cfg.turn_timeout_sec) || 3600;
        const initTimeoutMin = Number((origTimeoutSec / 60).toFixed(2));
        const mr = el("input", { type: "number", min: "1", max: "99", value: cfg.max_rounds || 5 });
        const tmin = el("input", { type: "number", min: "0.2", max: "1440", step: "any", value: initTimeoutMin });
        const tdir = el("input", { type: "text", value: cfg.tests_dir || "acceptance_tests" });
        const ilim = el("input", { type: "number", min: "500", max: "200000", value: cfg.inline_limit || 12000 });
        const retriesInp = el("input", { type: "number", min: "0", max: "5", value: cfg.cli_retries != null ? cfg.cli_retries : 2 });
        const delayInp = el("input", { type: "number", min: "0", max: "300", step: "0.5", value: cfg.retry_delay_sec != null ? cfg.retry_delay_sec : 3 });
        const initImplJson = JSON.stringify(implEd.getValue());
        const initVerJson = JSON.stringify(verEd.getValue());
        const saveBtn = el("button", { className: "primary", onClick: async () => {
          try {
            const minVal = Number(tmin.value);
            const timeoutSec = minVal === initTimeoutMin ? origTimeoutSec : Math.round(minVal * 60);
            const body = {
              max_rounds: Number(mr.value), turn_timeout_sec: timeoutSec,
              tests_dir: tdir.value.trim(), inline_limit: Number(ilim.value),
              cli_retries: Number(retriesInp.value), retry_delay_sec: Number(delayInp.value)
            };
            const nextImpl = implEd.getValue(), nextVer = verEd.getValue();
            if (JSON.stringify(nextImpl) !== initImplJson) body.implementer = nextImpl;
            if (JSON.stringify(nextVer) !== initVerJson) body.verifier = nextVer;
            await api("PUT", D.apiBase() + "/config", body);
            toast("项目配置已保存（下一次调用生效）");
          } catch (e) { D.notifyError(e); }
        } }, "保存项目配置");
        body.append(
          el("div", { className: "form-section" },
            el("div", { className: "banner-row", style: "margin-bottom:12px" }, envBarText, redetectBtn),
            el("div", { className: "roles-grid" }, implSlot, verSlot),
            permWarn,
            sameWarn
          ),
          el("div", { className: "form-section" },
            el("h3", null, "执行参数与容错"),
            el("div", { className: "form-grid" },
              el("div", { className: "form-row" }, el("label", null, "每阶段默认轮次上限"), mr),
              el("div", { className: "form-row" }, el("label", null, "单轮超时（分钟）"), tmin)
            ),
            el("div", { className: "form-grid" },
              el("div", { className: "form-row" }, el("label", null, "验收测试目录 (tests_dir)"), tdir),
              el("div", { className: "form-row" }, el("label", null, "报告内联字符上限"), ilim)
            ),
            el("div", { className: "form-grid" },
              el("div", { className: "form-row" }, el("label", null, "CLI 临时故障自动重试次数 (0–5)"), retriesInp),
              el("div", { className: "form-row" }, el("label", null, "重试基础间隔（秒）"), delayInp)
            ),
            saveBtn
          )
        );
      } else if (settingsTab === "prompts") {
        const data = await api("GET", D.apiBase() + "/prompts");
        body.textContent = "";
        body.appendChild(el("div", { className: "form-section", style: "padding:10px 16px" },
          el("div", { className: "mono-sm" }, "提示：首条消息发出后，修改模板仅影响后续转交和阶段消息。保存单个模板不会影响其它模板的未保存草稿。")
        ));
        for (const p of (data.prompts || [])) {
          const titleEl = el("strong", null, p.name + (p.custom ? "（已自定义）" : "（内置默认）"));
          const dirtyTag = el("span", { className: "badge blocked", hidden: true }, "● 未保存");
          let savedVal = p.text;
          const ta = el("textarea", { rows: "7", style: "width:100%;font-family:var(--font-mono);font-size:12.5px" });
          ta.value = p.text;
          ta.addEventListener("input", () => { dirtyTag.hidden = (ta.value === savedVal); });
          const resetBtn = el("button", { className: "sm", disabled: !p.custom, onClick: async () => {
            try {
              const res = await api("DELETE", D.apiBase() + "/prompts/" + encodeURIComponent(p.name));
              savedVal = res.text; ta.value = res.text; dirtyTag.hidden = true;
              titleEl.textContent = p.name + "（内置默认）";
              resetBtn.disabled = true;
              toast("已恢复默认：" + p.name);
            } catch (e) { D.notifyError(e); }
          } }, "恢复默认");
          const saveBtn = el("button", { className: "primary sm", onClick: async () => {
            try {
              const res = await api("PUT", D.apiBase() + "/prompts/" + encodeURIComponent(p.name), { text: ta.value });
              savedVal = res.text; dirtyTag.hidden = true;
              titleEl.textContent = p.name + "（已自定义）";
              resetBtn.disabled = false;
              toast("已保存 " + p.name);
            } catch (e) { D.notifyError(e); }
          } }, "保存");
          body.appendChild(el("div", { className: "form-section" },
            el("div", { className: "banner-row", style: "margin-bottom:8px" },
              el("div", { className: "banner-actions" }, titleEl, dirtyTag),
              el("div", { className: "banner-actions" }, resetBtn, saveBtn)
            ),
            ta
          ));
        }
      } else if (settingsTab === "checks") {
        const cfg = await api("GET", D.apiBase() + "/config");
        let checks = (cfg.checks || []).map((c) => ({ ...c }));
        const renderChecks = () => {
          body.textContent = "";
          const sec = el("div", { className: "form-section" }, el("h3", null, "已保存的检查命令（仅人类运行，不发给 agent）"));
          checks.forEach((c, idx) => {
            const nm = el("input", { type: "text", value: c.name, placeholder: "名称", onInput: (e) => { c.name = e.target.value; } });
            const cmd = el("input", { type: "text", value: c.command, placeholder: "命令，如 python3 -m unittest", onInput: (e) => { c.command = e.target.value; } });
            const cwd = el("input", { type: "text", value: c.cwd || ".", placeholder: "工作目录（默认 .）", onInput: (e) => { c.cwd = e.target.value; } });
            sec.appendChild(el("div", { className: "panel-card", style: "margin-bottom:8px" },
              el("div", { className: "form-grid" }, nm, cwd), cmd,
              el("div", { className: "banner-actions" },
                el("button", { className: "sm danger", onClick: () => { checks.splice(idx, 1); renderChecks(); } }, "删除")
              )
            ));
          });
          sec.appendChild(el("div", { className: "banner-actions" },
            el("button", { onClick: () => { checks.push({ name: "检查" + (checks.length + 1), command: "", cwd: "." }); renderChecks(); } }, "+ 添加检查命令"),
            el("button", { className: "primary", onClick: async () => {
              try { await api("PUT", D.apiBase() + "/config", { checks }); toast("检查命令已保存"); }
              catch (e) { D.notifyError(e); }
            } }, "保存检查命令")
          ));
          body.appendChild(sec);
        };
        renderChecks();
      } else if (settingsTab === "global") {
        const renderGlobal = async (forceDetect) => {
          const [s, env] = await Promise.all([
            api("GET", "/api/settings"),
            api("GET", "/api/env" + (forceDetect ? "?force=1" : "")),
          ]);
          D.settings = s;
          body.textContent = "";
          const installed = (env && Array.isArray(env._agents)) ? env._agents : [];
          const detCards = el("div", { className: "grid-cards", style: "margin-top:8px" });
          for (const cli of installed) {
            const info = env[cli] || {};
            const sysModels = (info.models || []).filter((m) => m.source !== "user" && m.source !== "recent");
            const preview = sysModels.slice(0, 5).map((m) => m.id).join(", ") + (sysModels.length > 5 ? " …" : "");
            detCards.appendChild(el("div", { className: "panel-card" },
              el("div", { className: "card-top" },
                el("strong", null, cli),
                el("span", { className: "badge pass" }, sysModels.length + " 个系统模型")
              ),
              el("div", { className: "mono-sm" }, (info.version || info.path || "") + (info.default_model ? (" · 默认: " + info.default_model) : "")),
              el("div", { className: "mono-sm" }, preview || "未从配置文件发现显式模型（将跟随 CLI 默认）")
            ));
          }
          if (!installed.length) detCards.appendChild(el("div", { className: "empty-hint" }, "未在 PATH 中检测到受支持的 CLI Agent。"));
          const others = (env && Array.isArray(env._other_detected)) ? env._other_detected : [];
          const otherHint = others.length
            ? el("div", { className: "mono-sm", style: "margin-top:8px" }, "另检测到其他 CLI（暂未内置流式适配器）：" + others.map((o) => o.id + " (" + o.path + ")").join(" · "))
            : null;
          const redetectBtn = el("button", { className: "sm", onClick: async () => {
            redetectBtn.disabled = true; redetectBtn.textContent = "检测中…";
            try { await renderGlobal(true); toast("已重新检测本机 Agent 与系统配置模型"); }
            catch (e) { D.notifyError(e); redetectBtn.disabled = false; redetectBtn.textContent = "重新检测"; }
          } }, "重新检测");

          const rootsTa = el("textarea", { rows: "3", style: "width:100%;font-family:var(--font-mono)" });
          rootsTa.value = (s.roots || []).join("\n");
          const di = el("select"); RE.fillCliSelect(di, env, s.default_impl || installed[0] || "claude", true);
          const dv = el("select"); RE.fillCliSelect(dv, env, s.default_verify || installed[1] || installed[0] || "codex", true);
          const plannerTimeoutInp = el("input", { type: "number", min: "60", max: "3600", value: s.planner_timeout_sec || 600 });
          const notif = el("input", { type: "checkbox", checked: Boolean(s.notifications) });

          const mo = s.model_options || {};
          const extraAgents = Array.from(new Set([...installed, ...Object.keys(mo)]));
          const mTas = {};
          const extraNodes = [];
          for (const cli of extraAgents) {
            const ta = el("textarea", { rows: "2", style: "width:100%;font-family:var(--font-mono);font-size:12px", placeholder: "留空即可；仅填写未自动探测到的额外模型 ID，每行一个" });
            ta.value = (mo[cli] || []).join("\n");
            mTas[cli] = ta;
            extraNodes.push(el("div", { className: "form-row" }, el("label", null, cli + " 额外追加模型"), ta));
          }
          const splitLines = (v) => v.split("\n").map((x) => x.trim()).filter(Boolean);
          if (aiPlanning) body.appendChild(el("div", { className: "form-section" },
            el("div", {className:"banner-row"}, el("h3", {style:"margin:0"}, "项目分析模型"),
              el("button", {id:"change-planner", className:"sm", onClick: () => configurePlanner(s.planner)}, s.planner ? "更换模型" : "配置模型")),
            el("p", {className:"planner-copy"}, s.planner ? "当前使用 " + plannerName(s.planner) : "AI 分析是可选功能。不配置也能添加项目，并自动识别已有方案。")
          ));
          body.append(
            el("div", { className: "form-section" },
              el("div", { className: "banner-row" }, el("h3", { style: "margin:0" }, "可用于实施和验证的 Agent"), redetectBtn),
              detCards,
              otherHint
            ),
            el("div", { className: "form-section" },
              el("h3", null, "全局设置"),
              el("div", { className: "form-row" }, el("label", null, "允许的项目根目录（每行一个）"), rootsTa),
              el("div", { className: "form-grid" },
                el("div", { className: "form-row" }, el("label", null, "默认实施者 CLI（作用于新项目）"), di),
                el("div", { className: "form-row" }, el("label", null, "默认验证者 CLI（作用于新项目）"), dv)
              ),
              el("div", { className: "form-row" }, el("label", null, "AI 分析超时上限（秒，60–3600）"), plannerTimeoutInp),
              el("label", { className: "check-row" }, notif, "开启桌面系统通知（等待确认 / 受阻 / 完成 / 出错时提醒）"),
              el("h3", { style: "margin-top:16px" }, "额外追加模型（可选）"),
              el("div", { className: "mono-sm", style: "margin-bottom:8px" }, "系统配置与各 CLI 动态返回的模型已自动加载；此处仅用于补充未出现在本机配置中的额外模型 ID（每行一个，可留空）。"),
              ...extraNodes,
              el("button", { className: "primary", onClick: async () => {
                const roots = splitLines(rootsTa.value);
                const model_options = {};
                for (const cli of extraAgents) model_options[cli] = splitLines(mTas[cli].value);
                try {
                  const saved = await api("PUT", "/api/settings", {
                    roots, default_impl: di.value, default_verify: dv.value,
                    planner_timeout_sec: Number(plannerTimeoutInp.value) || 600,
                    notifications: notif.checked, model_options
                  });
                  D.settings = saved;
                  toast("全局设置已保存");
                } catch (e) { D.notifyError(e); }
              } }, "保存全局设置")
            ),
            el("div", { className: "form-section" },
              el("h3", null, "服务管理"),
              el("p", { className: "mono-sm" }, "重启或停止本地双轨同行（Tandem）Web 服务（若有正在运行的任务，将一并立即停止）。"),
              el("div", { className: "banner-actions" },
                el("button", { id: "btn-restart-service", onClick: async () => {
                  const ok = await confirmModal("重启 Tandem 服务", "确定要重启本地双轨同行（Tandem）Web 服务吗？正在运行的任务会被停止，几秒后页面将自动刷新。", "确认重启", true);
                  if (!ok) return;
                  try {
                    await api("POST", "/api/restart", {});
                    D.run.closeSSE();
                    toast("服务正在重启，等待新服务就绪…");
                    const started = Date.now();
                    let sawDown = false;
                    const pollRestart = async () => {
                      if (Date.now() - started > 15000) {
                        D.showConnBanner("error", "重启超时，请手动刷新页面或检查本地服务。", false);
                        return;
                      }
                      try {
                        const r = await fetch("/api/projects", { headers: { "X-Duet-Token": D.TOKEN } });
                        // 403 proves new server started with a fresh random token; 200 after downtime also means ready
                        if (r.status === 403 || (sawDown && r.ok)) { location.reload(); return; }
                      } catch (_) { sawDown = true; }
                      setTimeout(pollRestart, 350);
                    };
                    setTimeout(pollRestart, 400);
                  } catch (e) { D.notifyError(e); }
                } }, "重启服务"),
                el("button", { className: "danger", onClick: async () => {
                  const ok = await confirmModal("停止 Tandem 服务", "确定要停止本地双轨同行（Tandem）Web 服务吗？所有正在运行的任务也将被立即停止。", "确认停止", true);
                  if (!ok) return;
                  try {
                    await api("POST", "/api/shutdown", {});
                    D.run.closeSSE();
                    D.showConnBanner("error", "双轨同行（Tandem）本地服务已停止。如需继续使用，请重新启动服务后刷新页面。", false);
                    toast("服务已停止");
                  } catch (e) { D.notifyError(e); }
                } }, "停止服务")
              )
            )
          );
        };
        await renderGlobal(false);
      }
    } catch (e) { body.textContent = "加载失败：" + e.message; }
  }
  for (const b of $("settings-tabs").querySelectorAll("[data-stab]")) {
    b.addEventListener("click", () => { settingsTab = b.dataset.stab; loadSettingsView(); });
  }

  // Existing bookmarks for projects, plans and run open the unified workspace.
  async function applyRoute() {
    const seq = ++routeSeq;
    const hash = location.hash;
    closeMenus();
    D.setNavOpen(false);
    if (planDirty && !await guardUnsavedPlan()) {
      history.replaceState(null, "", activeHash);
      return;
    }
    const match = hash.match(/^#\/p\/([^/]+)\/(workspace|plans|run|history|settings|help)$/);
    let view = match ? match[2] : (["#/settings", "#/help"].includes(hash) ? hash.slice(2) : "workspace");
    const openEditor = view === "plans";
    if (openEditor || view === "run") view = "workspace";
    try {
      const data = await api("GET", "/api/projects");
      if (seq !== routeSeq) return;
      if (!versionNoticeShown && data.server_version && D.UI_VERSION && data.server_version !== D.UI_VERSION) {
        versionNoticeShown = true;
        D.showConnBanner("warn", "页面已更新，请刷新。如仍提示，请在「设置 → 全局设置」中重启服务（会停止运行中的任务）。", false);
      }
      projects = data.projects || [];
      autoPlans = Boolean(data.auto_plans);
      aiPlanning = Boolean(data.ai_planning);
      $("btn-ai-plan").hidden = !aiPlanning;
      $("btn-rescan-plan").hidden = !autoPlans;
      let recent = "";
      try { recent = localStorage.getItem(projectKey); } catch (_) {}
      const requested = match ? decodeURIComponent(match[1]) : (!hash ? D.DEFAULT_PID : "");
      const pid = [requested, D.pid, recent, data.default_pid, projects[0]?.id]
        .find(id => id && projects.some(p => p.id === id)) || "";
      if (requested && pid !== requested) {
        toast("该项目已不在列表中，已返回工作台。");
        view = "workspace";
      }
      if (pid) {
        try { localStorage.setItem(projectKey, pid); } catch (_) {}
      }
      activeHash = pid ? projectHash(pid, view) : (view === "workspace" ? "#/projects" : "#/" + view);
      if (hash !== activeHash) history.replaceState(null, "", activeHash);

      const changed = pid !== D.pid;
      for (const dialog of document.querySelectorAll("dialog[open]")) dialog.close();
      if ($("drawer").classList.contains("open")) $("drawer-close").click();
      if (changed) {
        D.run.closeSSE();
        curPlanName = planSavedText = planSignature = "";
        availablePlans = [];
        $("composer").value = "";
        document.querySelector('[data-mtab-btn="timeline"]').click();
      }
      ++planSeq;
      clearTimeout(planOutlineTimer);
      setPlanDirty(false);
      expandPlan(false);
      D.pid = pid;
      D.view = view;
      document.body.dataset.view = view;
      document.body.classList.toggle("no-project", !pid);
      $("view-crumb").textContent = view === "workspace" ? "" : VIEW_TITLES[view];
      $("agents-pair").hidden = $("status").hidden = !pid || view !== "workspace";
      renderProjects();
      D.clearErrorBanner && D.clearErrorBanner();
      if (view === "settings") syncSettingsTabs();
      for (const name of ["workspace", "history", "settings", "help"]) {
        $("view-" + name).hidden = name !== view || (name === "workspace" && !pid);
      }
      $("welcome").hidden = Boolean(pid || view !== "workspace");
      const sky = document.querySelector(".sky");
      if (sky) sky.hidden = $("welcome").hidden;
      for (const b of document.querySelectorAll("[data-nav]")) {
        const nv = b.dataset.nav;
        b.classList.toggle("active", nv === view);
        if (nv === view) b.setAttribute("aria-current", "page");
        else b.removeAttribute("aria-current");
        b.disabled = !pid && nv === "history";
      }
      if (pid) {
        if (view === "workspace") {
          workspace.inert = true;
          workspace.classList.add("loading");
        }
        await D.run.load(changed || !D.run.getState());
        if (seq !== routeSeq) return;
      } else {
        document.title = "双轨同行 · Tandem";
        $("bg-run-pill").hidden = true;
      }
      if (view === "workspace" && pid) {
        await loadPlansView();
        if (seq !== routeSeq) return;
        workspace.inert = false;
        workspace.classList.remove("loading");
        editPlan(openEditor);
      } else if (view === "history") await loadHistoryView();
      else if (view === "settings") await loadSettingsView();
      else if (view === "help") D.help.render();
    } catch (e) {
      if (seq !== routeSeq) return;
      D.notifyError(e);
      if (workspace.classList.contains("loading")) workspace.hidden = true;
      D.showConnBanner("error", "加载失败，" + e.message, false);
    }
  }
  for (const b of document.querySelectorAll("[data-nav]")) {
    b.addEventListener("click", () => {
      const nv = b.dataset.nav;
      D.setNavOpen(false);
      if (nv === D.view) return;
      D.go(D.pid ? projectHash(D.pid, nv) : (nv === "workspace" ? "#/projects" : "#/" + nv));
    });
  }
  window.addEventListener("hashchange", applyRoute);
  applyRoute();
})();
