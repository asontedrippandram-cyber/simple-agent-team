(() => {
  "use strict";
  const D = window.Duet;
  const { $, el, api, setMarkdown, toast, confirmModal, fmtK, fmtHit, fmtDur, fmtHistId, CN, STATUS_TEXT, VIEW_TITLES } = D;

  let curPlanName = "", planSavedText = "", planDirty = false, planOutlineTimer = null;
  let wizStep = 1, wizEnv = null;
  let settingsTab = "project", openDirState = { root: "", rel: "", path: "" };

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
    if (!projects.length) list.appendChild(el("button", {className:"menu-btn", onClick: () => $("btn-open-dir").click()}, "打开已有目录"));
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
    } catch (e) { toast(e.message); }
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
  for (const [id, action] of Object.entries({
    "project-add": "new-project", "project-open": "open-dir",
    "welcome-new-project": "new-project", "welcome-open-dir": "open-dir"
  })) $(id).addEventListener("click", () => $("btn-" + action).click());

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
    const selected = () => ({cli: cli.value, model:readModelPicker(model, custom)});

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
          showError("当前服务版本较早。请在任务结束后双击 start.command 并刷新页面。");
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
          bindModelPicker(model, custom, env, cli.value, value || "", () => { error.hidden = true; });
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
      } catch (err) { if (plannerDialog.open) showError(err.message); else toast(err.message); }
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
    } catch (e) { toast(e.message); }
  }
  function modelName() { return plannerName(planner); }

  function showAnalysis() {
    $("analysis-detail").textContent = modelName() + " 将结合现有计划、代码、测试和 Git 记录，整理已完成事项与下一步验收要求。";
    $("analysis-busy").showModal();
  }
  $("analysis-busy").addEventListener("cancel", e => e.preventDefault());

  function applyAnalysis(pid, result, goal) {
    analysisErrors.delete(pid);
    if (result?.status === "error") {
      analysisErrors.set(pid, {message:result.message, goal});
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
  }

  async function addProject(body, dialog) {
    const error = $(dialog === "new-project-dialog" ? "np-error" : "od-error");
    error.hidden = true;
    const hasPlanner = Boolean(aiPlanning && planner?.model);
    if (hasPlanner && (body.path || body.template === "auto")) showAnalysis();
    try {
      const {project, planning} = await api("POST", "/api/projects", body);
      $(dialog).close();
      applyAnalysis(project.id, planning, body.goal);
      setPlanDirty(false);
      if (D.pid === project.id && D.view === "workspace") {
        await loadPlansView();
      } else D.go(projectHash(project.id));
    } catch (err) {
      error.textContent = err.message;
      error.hidden = false;
    } finally { $("analysis-busy").close(); }
  }

  async function regenerate(goal = "") {
    const pid = D.pid;
    showAnalysis();
    try {
      const result = await api("POST", D.apiBase() + "/plan/generate", {goal});
      applyAnalysis(pid, result, goal);
      if (pid === D.pid) await loadPlansView();
    } catch (e) {
      analysisErrors.set(pid, {message:e.message, goal});
      displayAnalysis();
    } finally { $("analysis-busy").close(); }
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

  let selectedDir = null;

  function setProjectDirectory(dir) {
    selectedDir = dir;
    $("np-error").hidden = true;
    const existing = Boolean(dir), auto = existing || $("np-template").selectedIndex === 0;
    const hasPlanner = Boolean(aiPlanning && planner?.model);
    $("np-mode-new").setAttribute("aria-pressed", String(!existing));
    $("np-mode-existing").setAttribute("aria-pressed", String(existing));
    $("np-create-fields").hidden = $("np-git-row").hidden = existing;
    $("np-name").disabled = existing;
    $("np-existing-fields").hidden = !existing;
    $("np-directory-name").textContent = dir?.path.split("/").pop() || "";
    $("np-directory").textContent = dir?.path || "";
    $("np-goal-row").hidden = !hasPlanner || !auto;
    $("np-auto-hint").hidden = !auto;
    $("np-auto-hint").textContent = hasPlanner
      ? modelName() + " 将分析项目进度并生成方案。" + (existing ? "保留原文件，不初始化 Git。" : "")
      : (aiPlanning
        ? (existing
          ? "未配置 AI 项目分析模型：将直接添加目录并自动识别已有方案，不初始化 Git。"
          : "未配置 AI 项目分析模型：可选择下方内置模板，或先建空目录后再在「设置」中配置 AI 分析。")
        : "请在任务结束后重启服务并刷新页面，以启用 AI 项目分析。");
    $("np-submit").textContent = existing ? (hasPlanner ? "添加并分析" : "添加并打开") : "创建并打开";
  }
  $("np-template").addEventListener("change", () => setProjectDirectory(null));
  $("np-mode-new").addEventListener("click", () => setProjectDirectory(null));
  for (const id of ["np-mode-existing", "np-repick"]) {
    $(id).addEventListener("click", () => openDirectoryPicker(selectedDir?.root || $("np-root").value, selectedDir?.rel || ""));
  }

  $("btn-new-project").addEventListener("click", async () => {
    if (!await guardUnsavedPlan()) return;
    try {
      const s = await api("GET", "/api/settings");
      planner = s.planner;
      const hasPlanner = Boolean(aiPlanning && planner?.model);
      const sel = $("np-root"); sel.textContent = "";
      for (const r of (s.roots || [])) sel.appendChild(el("option", { value: r }, r));
      $("np-name").value = ""; $("np-git").checked = true;
      const initial = $("np-template").options[0];
      initial.value = hasPlanner ? "auto" : "";
      initial.textContent = hasPlanner ? "AI 分析进度并生成方案" : "不创建方案文件（空白目录）";
      $("np-template").selectedIndex = 0;
      $("np-goal").value = "";
      setProjectDirectory(null);
      $("new-project-dialog").showModal();
    } catch (e) { toast(e.message); }
  });
  $("np-cancel").addEventListener("click", () => $("new-project-dialog").close());
  $("new-project-form").addEventListener("submit", async e => {
    e.preventDefault();
    const goal = $("np-goal").value.trim();
    await addProject(selectedDir ? {path:selectedDir.path, goal} : {
      root: $("np-root").value, name: $("np-name").value.trim(), goal,
      template: $("np-template").value, init_git: $("np-git").checked
    }, "new-project-dialog");
  });

  const dirDialog = $("open-dir-dialog");
  let dirRequest = 0;

  function selectDirectory(dir) {
    if (!$("new-project-dialog").open) return addProject({path:dir.path}, "open-dir-dialog");
    dirDialog.close();
    setProjectDirectory(dir);
    $($("np-goal-row").hidden ? "np-submit" : "np-goal").focus();
  }
  async function renderOpenDir(root, rel) {
    const seq = ++dirRequest;
    const box = $("od-list");
    $("od-error").hidden = true;
    $("od-open-cur").disabled = true;
    $("od-crumb").textContent = "";
    box.textContent = "正在读取目录…";
    let data;
    try {
      data = await api("GET", "/api/fs/dirs?root=" + encodeURIComponent(root) + "&rel=" + encodeURIComponent(rel));
    } catch (e) {
      if (seq === dirRequest) box.textContent = e.message;
      return;
    }
    if (seq !== dirRequest) return;
    openDirState = { root:data.root, rel:data.rel, path:data.path };
    $("od-open-cur").disabled = Boolean(data.unavailable);
    const rsel = $("od-root"); rsel.textContent = "";
    for (const r of (data.roots || [])) rsel.appendChild(el("option", {value:r}, r));
    rsel.value = data.root;
    $("od-crumb").textContent = data.path;
    box.textContent = "";
    box.scrollTop = 0;
    if (data.rel) {
      const up = data.rel.split("/").slice(0, -1).join("/");
      box.appendChild(el("button", {className:"menu-btn", onClick: () => renderOpenDir(data.root, up)}, "↑ 返回上级"));
    }
    for (const d of (data.dirs || [])) {
      const nextRel = data.rel ? (data.rel + "/" + d.name) : d.name;
      box.appendChild(el("div", {className:"banner-row"},
        el("button", {className:"menu-btn", onClick: () => renderOpenDir(data.root, nextRel)},
          d.name + (d.is_git ? " [git]" : "")),
        el("button", {className:"sm", onClick: () => selectDirectory({root:data.root, rel:nextRel, path:d.path})}, "选择")
      ));
    }
    if (data.unavailable || !data.dirs?.length) {
      box.appendChild(el("div", {className:"empty-hint"}, data.unavailable || "该目录下没有子目录"));
    }
  }
  function openDirectoryPicker(root, rel) {
    const picking = $("new-project-dialog").open;
    const hasPlanner = Boolean(aiPlanning && planner?.model);
    $("od-title").textContent = picking ? "选择已有目录" : "打开已有目录";
    $("od-open-cur").textContent = picking ? "选择当前目录" : "打开当前目录";
    $("od-ai-hint").hidden = !picking && !aiPlanning;
    $("od-ai-hint").textContent = picking
      ? "点击目录名进入下一级，选好后返回新建项目窗口确认。"
      : (hasPlanner
        ? modelName() + " 将分析所选项目的代码和文档，生成后续方案。"
        : "未配置 AI 分析模型：将直接打开目录并识别已有方案（可在全局设置中配置 AI 分析模型）。");
    dirDialog.showModal();
    renderOpenDir(root, rel);
  }
  $("btn-open-dir").addEventListener("click", async () => {
    if (!await guardUnsavedPlan()) return;
    try {
      const s = await api("GET", "/api/settings");
      planner = s.planner;
      openDirectoryPicker("", "");
    } catch (e) { toast(e.message); }
  });
  $("od-root").addEventListener("change", () => renderOpenDir($("od-root").value, ""));
  $("od-cancel").addEventListener("click", () => dirDialog.close());
  $("od-open-cur").addEventListener("click", () => selectDirectory(openDirState));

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
    } catch (e) { toast(e.message); }
  });

  function refreshPlans() {
    if (!D.pid || D.view !== "workspace" || planDirty || editing || workspace.inert ||
        workspace.hasAttribute("aria-busy") || document.querySelector("dialog[open]") || D.run.getState()?.running) return;
    loadPlansView(true).catch(e => toast(e.message));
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
    catch (e) { toast(e.message); }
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
    $("btn-save-plan").hidden = !editing && !planDirty;
    if (editing) $("plan-editor").focus();
    D.planProgress.refresh();
  }
  $("btn-edit-plan").addEventListener("click", () => editPlan(!editing));
  $("btn-expand-plan").addEventListener("click", () => expandPlan(!workspace.classList.contains("plan-expanded")));
  $("btn-plan-create").addEventListener("click", () => $("btn-new-plan").click());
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
    selectPlan(currentTaskPlan(D.run.getState())).catch(err => toast(err.message));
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
      box.appendChild(el("button", { className: "plan-item" + (p.name === curPlanName ? " active" : ""), "data-plan": p.name, onClick: () => selectPlan(p.name).catch(e => toast(e.message)) },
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
          } catch (e) { toast(e.message); }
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
        : (autoPlans ? "放入实施计划和验证计划后，返回工作台即可自动识别。" : "请在任务结束后重启服务并刷新页面，以启用自动匹配。");
      $("btn-choose-plan").hidden = !ambiguous;
      $("btn-ai-empty").hidden = !aiPlanning || ambiguous;
      $("btn-new-plan-empty").hidden = ambiguous || aiPlanning;
      if (aiPlanning && !ambiguous) $("plan-empty-tip").textContent = "放入项目文件或用一句话描述目标，AI 会生成实施和验证计划。";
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
    } catch (e) { toast(e.message); return false; }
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
    } catch (e) { toast(e.message); }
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
    } catch (err) { toast(err.message); }
  }

  // ──── 3-Step Start Wizard (#start-dialog) ────
  function presetHintText(env, cli, preset) {
    const info = (env && env._presets && env._presets[cli]) || null;
    if (!info) return "";
    if (preset === "standard") {
      const flags = (info.standard_args || []).join(" ");
      return info.standard_is_full
        ? ("⚠ 该 CLI 无头模式默认即全放开权限：" + flags)
        : ("默认参数：" + (flags || "（无）"));
    }
    if (preset === "full") return "⚠ 完全放开参数：" + (info.full_args || []).join(" ");
    return "使用下方自定义参数（留空表示不传任何额外权限参数）";
  }

  function isFullPermissionEffective(env, cli, preset) {
    if (preset === "full") return true;
    const info = (env && env._presets && env._presets[cli]) || null;
    return Boolean(preset === "standard" && info && info.standard_is_full);
  }

  function setWizStep(n) {
    wizStep = n;
    for (const s of document.querySelectorAll("[data-wstep]")) s.classList.toggle("active", Number(s.dataset.wstep) === n);
    for (const p of document.querySelectorAll("[data-wpanel]")) p.hidden = Number(p.dataset.wpanel) !== n;
    $("wiz-prev").hidden = n === 1;
    $("wiz-next").hidden = n === 3;
    $("wiz-submit").hidden = n !== 3;
    $("wiz-submit-error").hidden = true;
    if (n === 3) {
      const role = wizardRolePayload();
      const plan = $("dlg-plan").hidden ? $("dlg-plan-custom").value.trim() : $("dlg-plan").value;
      const verification = $("dlg-verification").value;
      $("launch-summary").textContent = plan + (verification ? " + " + verification : "") + "  ·  " + role.impl + " → " + role.verify;
      updateWizSummary();
      runWizPreflight(false);
    }
  }

  function detectedAgents(env, keepCli) {
    const installed = (env && Array.isArray(env._agents) ? env._agents : []).slice();
    const all = (env && Array.isArray(env._all_adapters) && env._all_adapters.length)
      ? env._all_adapters.slice()
      : Object.keys(env || {}).filter((k) => !k.startsWith("_"));
    const list = installed.length ? installed : all;
    if (keepCli && !list.includes(keepCli)) list.push(keepCli);
    return list;
  }

  function envSummaryText(env) {
    const installed = (env && Array.isArray(env._agents)) ? env._agents : [];
    const parts = installed.map((c) => {
      const info = env[c] || {};
      const n = Array.isArray(info.models) ? info.models.length : 0;
      return c + (n ? " (" + n + " 模型)" : "");
    });
    let txt = parts.length ? ("本机已检测到 " + parts.length + " 个 Agent：" + parts.join(" · ")) : "未在 PATH 检测到已安装的受支持 Agent";
    const others = (env && Array.isArray(env._other_detected)) ? env._other_detected : [];
    if (others.length) txt += "（另检测到未内置适配的 CLI：" + others.map((o) => o.id).join(", ") + "）";
    return txt;
  }

  function fillCliSelect(selectEl, env, curCli, includeUninstalledOptgroup) {
    selectEl.textContent = "";
    const installed = (env && Array.isArray(env._agents)) ? env._agents : [];
    const all = (env && Array.isArray(env._all_adapters) && env._all_adapters.length)
      ? env._all_adapters
      : detectedAgents(env, curCli);
    const primary = detectedAgents(env, curCli);
    for (const cli of primary) {
      const info = (env && env[cli]) || { found: false };
      const ver = info.version ? (" (" + info.version + ")") : "";
      const n = Array.isArray(info.models) ? info.models.length : 0;
      const mHint = info.found && n ? (" · " + n + " 模型") : "";
      const label = info.found ? (cli + ver + mHint + " ✓") : (cli + "（未安装）");
      const opt = el("option", { value: cli }, label);
      opt.disabled = !info.found && cli !== curCli && !includeUninstalledOptgroup;
      selectEl.appendChild(opt);
    }
    if (includeUninstalledOptgroup) {
      const missing = all.filter((c) => !primary.includes(c));
      if (missing.length) {
        const grp = el("optgroup", { label: "未在 PATH 检测到（可填写自定义 bin）" });
        for (const cli of missing) grp.appendChild(el("option", { value: cli }, cli + "（未检测到）"));
        selectEl.appendChild(grp);
      }
    }
    if (curCli && (primary.includes(curCli) || (includeUninstalledOptgroup && all.includes(curCli)))) {
      selectEl.value = curCli;
    } else if (installed.length) {
      selectEl.value = installed[0];
    } else if (primary.length) {
      selectEl.value = primary[0];
    }
  }

  function formatModelOption(m) {
    const id = m.id || "";
    const lbl = (m.label && m.label !== id) ? (m.label + " [" + id + "]") : id;
    return m.detail ? (lbl + " — " + m.detail) : lbl;
  }

  function bindModelPicker(selEl, customEl, env, cli, curModel, onChange) {
    const info = (env && env[cli]) || {};
    const models = Array.isArray(info.models) ? info.models : [];
    const defM = String(info.default_model || "").trim();
    selEl.textContent = "";
    selEl.appendChild(el("option", { value: "" },
      defM ? ("跟随系统默认 (" + defM + ")") : "跟随 CLI / 路由默认"));
    const ids = new Set();
    for (const m of models) {
      if (!m || !m.id || ids.has(m.id)) continue;
      ids.add(m.id);
      selEl.appendChild(el("option", { value: m.id }, formatModelOption(m)));
    }
    selEl.appendChild(el("option", { value: "__custom__" }, "自定义模型名…"));
    const cur = String(curModel || "").trim();
    if (!cur) { selEl.value = ""; customEl.value = ""; customEl.hidden = true; }
    else if (ids.has(cur)) { selEl.value = cur; customEl.value = cur; customEl.hidden = true; }
    else { selEl.value = "__custom__"; customEl.value = cur; customEl.hidden = false; }
    selEl.onchange = () => {
      if (selEl.value === "__custom__") { customEl.hidden = false; customEl.focus(); }
      else { customEl.hidden = true; customEl.value = selEl.value; }
      if (onChange) onChange();
    };
    customEl.oninput = () => { if (onChange) onChange(); };
  }

  const EFFORT_LABELS = {
    none: "无思考 (none)",
    minimal: "极简 (minimal)",
    low: "低 (low)",
    medium: "中 (medium)",
    high: "高 (high)",
    xhigh: "超高 (xhigh)",
    max: "最高 (max)",
    ultra: "极致 (ultra)",
    persistent: "持久 (persistent)",
  };

  function resolveEffortOptions(env, cli, modelId) {
    const info = (env && env[cli]) || {};
    const models = Array.isArray(info.models) ? info.models : [];
    const hit = modelId ? models.find((m) => m && m.id === modelId) : null;
    const levels = (hit && Array.isArray(hit.efforts) && hit.efforts.length)
      ? hit.efforts
      : (Array.isArray(info.effort_levels) ? info.effort_levels : []);
    const defEff = (hit && hit.default_effort) || "";
    return { levels, defEff };
  }

  function bindEffortPicker(selEl, env, cli, modelId, curEffort, onChange) {
    if (!selEl) return;
    const { levels, defEff } = resolveEffortOptions(env, cli, modelId);
    const cur = String(curEffort || "").trim();
    selEl.textContent = "";
    if (!levels.length && !cur) {
      selEl.disabled = true;
      selEl.appendChild(el("option", { value: "" }, "思考等级：跟随默认（当前 CLI 不可单独调）"));
      selEl.value = "";
      selEl.onchange = null;
      return;
    }
    selEl.disabled = false;
    selEl.appendChild(el("option", { value: "" }, defEff ? ("思考等级：跟随默认 (" + defEff + ")") : "思考等级：跟随默认"));
    const seen = new Set();
    for (const lv of levels) {
      if (!lv || seen.has(lv)) continue;
      seen.add(lv);
      selEl.appendChild(el("option", { value: lv }, "思考等级：" + (EFFORT_LABELS[lv] || lv)));
    }
    if (cur && !seen.has(cur)) {
      selEl.appendChild(el("option", { value: cur }, "思考等级：" + (EFFORT_LABELS[cur] || cur)));
    }
    selEl.value = cur;
    selEl.onchange = () => { if (onChange) onChange(); };
  }

  function readModelPicker(selEl, customEl) {
    return selEl.value === "__custom__" ? customEl.value.trim() : selEl.value.trim();
  }

  function updateWizWarnings() {
    const ic = $("dlg-impl-cli").value, vc = $("dlg-verify-cli").value;
    const im = readModelPicker($("dlg-impl-model-sel"), $("dlg-impl-model"));
    const vm = readModelPicker($("dlg-verify-model-sel"), $("dlg-verify-model"));
    const ip = $("dlg-impl-preset").value, vp = $("dlg-verify-preset").value;
    $("wiz-impl-preset-hint").textContent = presetHintText(wizEnv, ic, ip);
    $("wiz-verify-preset-hint").textContent = presetHintText(wizEnv, vc, vp);
    $("wiz-same-cli-warn").hidden = !(ic === vc && im === vm);

    const fullRoles = [];
    if (isFullPermissionEffective(wizEnv, ic, ip)) fullRoles.push("实施者 (" + ic + ")");
    if (isFullPermissionEffective(wizEnv, vc, vp)) fullRoles.push("验证者 (" + vc + ")");
    if (fullRoles.length) {
      $("wiz-perm-warn").textContent = "⚠ " + fullRoles.join("、") + " 将以完全放开权限运行（不经审批直接执行命令与修改文件），建议仅在独立 git 仓库中使用。";
      $("wiz-perm-warn").hidden = false;
    } else {
      $("wiz-perm-warn").hidden = true;
    }
  }

  function updateWizSummary() {
    const plan = $("dlg-plan").hidden ? $("dlg-plan-custom").value.trim() : $("dlg-plan").value;
    const ic = $("dlg-impl-cli").value, im = readModelPicker($("dlg-impl-model-sel"), $("dlg-impl-model"));
    const vc = $("dlg-verify-cli").value, vm = readModelPicker($("dlg-verify-model-sel"), $("dlg-verify-model"));
    const pm = (document.querySelector('input[name="pause_mode"]:checked') || {}).value || "never";
    const flag = pm === "every" ? " --pause" : (pm === "stage" ? " --pause-at-stage" : "");
    const quote = path => /^[a-z0-9_.\/-]+$/i.test(path) ? path : "'" + path.replace(/'/g, "'\\''") + "'";
    const verification = $("dlg-verification").value;
    $("wiz-cmd-summary").textContent = "tandem.py run " + quote(plan)
      + (verification ? " --verification-plan " + quote(verification) : "") + " --impl " + (im ? ic + ":" + im : ic)
      + " --verify " + (vm ? vc + ":" + vm : vc) + " --rounds " + ($("dlg-rounds").value || 5) + flag;
  }

  function parseCliArgs(raw) {
    const s = String(raw || "").trim();
    if (!s) return [];
    const args = [];
    let cur = "", quote = "", hasTok = false;
    for (let i = 0; i < s.length; i++) {
      const ch = s[i];
      if (quote === "'") {
        if (ch === "'") quote = "";
        else cur += ch;
      } else if (quote === '"') {
        if (ch === '"') quote = "";
        else if (ch === "\\" && i + 1 < s.length && (s[i + 1] === '"' || s[i + 1] === "\\")) cur += s[++i];
        else cur += ch;
      } else if (ch === "'" || ch === '"') {
        quote = ch;
        hasTok = true;
      } else if (ch === "\\" && i + 1 < s.length) {
        cur += s[++i];
        hasTok = true;
      } else if (/\s/.test(ch)) {
        if (hasTok) { args.push(cur); cur = ""; hasTok = false; }
      } else {
        cur += ch;
        hasTok = true;
      }
    }
    if (hasTok) args.push(cur);
    return args;
  }

  function formatCliArgs(arr) {
    if (!Array.isArray(arr)) return "";
    return arr.map((item) => {
      const s = String(item);
      if (s === "") return '""';
      if (!/[\s"'\\]/.test(s)) return s;
      if (!s.includes("'")) return "'" + s + "'";
      return '"' + s.replace(/\\/g, "\\\\").replace(/"/g, '\\"') + '"';
    }).join(" ");
  }

  function wizardRolePayload() {
    const ic = $("dlg-impl-cli").value, im = readModelPicker($("dlg-impl-model-sel"), $("dlg-impl-model"));
    const vc = $("dlg-verify-cli").value, vm = readModelPicker($("dlg-verify-model-sel"), $("dlg-verify-model"));
    const ie = $("dlg-impl-effort") ? $("dlg-impl-effort").value.trim() : "";
    const ve = $("dlg-verify-effort") ? $("dlg-verify-effort").value.trim() : "";
    const ip = $("dlg-impl-preset").value, vp = $("dlg-verify-preset").value;
    const body = {
      impl: ic, impl_model: im, impl_effort: ie,
      verify: vc, verify_model: vm, verify_effort: ve,
      impl_preset: ip, verify_preset: vp
    };
    if (ip === "custom") body.impl_args = parseCliArgs($("dlg-impl-args").value);
    if (vp === "custom") body.verify_args = parseCliArgs($("dlg-verify-args").value);
    return body;
  }

  async function runWizPreflight(ping) {
    const box = $("wiz-preflight"); box.textContent = ping ? "正在执行连通性测试…" : "预检中…";
    try {
      const res = await api("POST", D.apiBase() + "/preflight", { ...wizardRolePayload(), ping: Boolean(ping) });
      box.textContent = "";
      let errCount = 0;
      for (const c of (res.checks || [])) {
        if (c.level === "error") errCount++;
        const icon = c.level === "ok" ? "✓" : (c.level === "warn" ? "⚠" : "✖");
        const row = el("div", { className: "preflight-item" },
          el("span", { className: "pf-" + c.level }, icon + " " + c.label + "：" + c.detail)
        );
        if (c.id === "git" && c.level !== "ok") {
          row.appendChild(el("button", { type: "button", className: "sm", onClick: async () => {
            await api("POST", D.apiBase() + "/git-init", {}); toast("已初始化 git"); runWizPreflight(false);
          } }, "初始化 git"));
        }
        if (c.id === "git_clean" && c.level !== "ok") {
          row.appendChild(el("button", { type: "button", className: "sm", onClick: async () => {
            try {
              const r = await api("POST", D.apiBase() + "/git-commit", {});
              toast(r && r.committed ? "已提交当前改动" : ((r && r.detail) || "没有可提交的改动"));
            } catch (e) { toast(e.message); }
            runWizPreflight(false);
          } }, "先提交一次"));
        }
        box.appendChild(row);
      }
      if (errCount > 0) {
        $("wiz-submit-error").textContent = "预检发现 " + errCount + " 项阻塞错误，请先在「上一步」或「项目设置」修正后再启动。";
        $("wiz-submit-error").hidden = false;
      } else {
        $("wiz-submit-error").hidden = true;
      }
    } catch (e) { box.textContent = "预检失败：" + e.message; }
  }

  function applyWizEnv(env, implCli, implModel, verCli, verModel, implEffort, verEffort) {
    wizEnv = env;
    $("wiz-env-summary").textContent = envSummaryText(env);
    fillCliSelect($("dlg-impl-cli"), env, implCli, false);
    fillCliSelect($("dlg-verify-cli"), env, verCli, false);
    const syncImplEffort = (keep) => {
      const m = readModelPicker($("dlg-impl-model-sel"), $("dlg-impl-model"));
      const cur = keep !== undefined ? keep : ($("dlg-impl-effort")?.value || "");
      bindEffortPicker($("dlg-impl-effort"), wizEnv, $("dlg-impl-cli").value, m, cur, updateWizWarnings);
    };
    const syncVerEffort = (keep) => {
      const m = readModelPicker($("dlg-verify-model-sel"), $("dlg-verify-model"));
      const cur = keep !== undefined ? keep : ($("dlg-verify-effort")?.value || "");
      bindEffortPicker($("dlg-verify-effort"), wizEnv, $("dlg-verify-cli").value, m, cur, updateWizWarnings);
    };
    bindModelPicker($("dlg-impl-model-sel"), $("dlg-impl-model"), env, $("dlg-impl-cli").value, implModel, () => { syncImplEffort(); updateWizWarnings(); });
    bindModelPicker($("dlg-verify-model-sel"), $("dlg-verify-model"), env, $("dlg-verify-cli").value, verModel, () => { syncVerEffort(); updateWizWarnings(); });
    syncImplEffort(implEffort || "");
    syncVerEffort(verEffort || "");
    $("dlg-impl-cli").onchange = () => {
      bindModelPicker($("dlg-impl-model-sel"), $("dlg-impl-model"), wizEnv, $("dlg-impl-cli").value, "", () => { syncImplEffort(); updateWizWarnings(); });
      syncImplEffort("");
      updateWizWarnings();
    };
    $("dlg-verify-cli").onchange = () => {
      bindModelPicker($("dlg-verify-model-sel"), $("dlg-verify-model"), wizEnv, $("dlg-verify-cli").value, "", () => { syncVerEffort(); updateWizWarnings(); });
      syncVerEffort("");
      updateWizWarnings();
    };
    updateWizWarnings();
  }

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
      const curState = D.run.getState();
      const hasOldTask = Boolean(curState && curState.status && curState.status !== "idle");
      $("wiz-submit").textContent = hasOldTask ? "归档旧记录并开始" : "开始任务";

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
      const updatePlanOutline = async () => {
        const nm = sel.hidden ? custom.value.trim() : sel.value;
        const verify = $("dlg-verification");
        fillVerification(verify, $("wiz-verification-row"), plansData.plans || [], nm);
        if (!nm) { $("wiz-outline").textContent = ""; return; }
        try {
          const p = await api("GET", D.apiBase() + "/plan?name=" + encodeURIComponent(nm));
          $("wiz-outline").textContent = (p.stages && p.stages.length >= 2)
            ? ("识别到 " + p.stages.length + " 个阶段：" + p.stages.map((s) => s.title).join(" → "))
            : "单阶段方案";
          const radio = document.querySelector('input[name="pause_mode"][value="' + (p.stages && p.stages.length >= 2 ? "stage" : "never") + '"]');
          if (radio) radio.checked = true;
        } catch (_) { $("wiz-outline").textContent = ""; }
      };
      sel.onchange = updatePlanOutline;
      custom.oninput = updatePlanOutline;
      await updatePlanOutline();

      applyWizEnv(
        env,
        cfg.implementer.cli, cfg.implementer.model || "",
        cfg.verifier.cli, cfg.verifier.model || "",
        cfg.implementer.effort || "", cfg.verifier.effort || ""
      );
      $("dlg-impl-preset").value = cfg.implementer.permission_preset || "standard";
      $("dlg-verify-preset").value = cfg.verifier.permission_preset || "standard";
      $("dlg-impl-args").hidden = $("dlg-impl-preset").value !== "custom";
      $("dlg-verify-args").hidden = $("dlg-verify-preset").value !== "custom";
      $("dlg-impl-args").value = formatCliArgs(cfg.implementer.args);
      $("dlg-verify-args").value = formatCliArgs(cfg.verifier.args);
      $("dlg-rounds").value = cfg.max_rounds || 5;
      updateWizWarnings();

      if (pid !== D.pid || seq !== routeSeq) return;
      setWizStep(preferredPlan && plans.includes(preferredPlan) ? 2 : 1);
      $("start-dialog").showModal();
    } catch (e) { toast(e.message); }
    finally { workspace.removeAttribute("aria-busy"); }
  }
  D.openWizard = openWizard;

  $("btn-wiz-redetect").addEventListener("click", async () => {
    const btn = $("btn-wiz-redetect");
    btn.disabled = true; btn.textContent = "检测中…";
    try {
      const curIC = $("dlg-impl-cli").value, curIM = readModelPicker($("dlg-impl-model-sel"), $("dlg-impl-model"));
      const curVC = $("dlg-verify-cli").value, curVM = readModelPicker($("dlg-verify-model-sel"), $("dlg-verify-model"));
      const curIE = $("dlg-impl-effort")?.value || "", curVE = $("dlg-verify-effort")?.value || "";
      const env = await api("GET", "/api/env?force=1&pid=" + encodeURIComponent(D.pid || ""));
      applyWizEnv(env, curIC, curIM, curVC, curVM, curIE, curVE);
      toast("已刷新本机 Agent 与模型列表");
    } catch (e) { toast(e.message); }
    finally { btn.disabled = false; btn.textContent = "重新检测"; }
  });

  $("dlg-impl-preset").addEventListener("change", () => { $("dlg-impl-args").hidden = $("dlg-impl-preset").value !== "custom"; updateWizWarnings(); });
  $("dlg-verify-preset").addEventListener("change", () => { $("dlg-verify-args").hidden = $("dlg-verify-preset").value !== "custom"; updateWizWarnings(); });
  $("dlg-rounds").addEventListener("input", updateWizSummary);
  for (const r of document.querySelectorAll('input[name="pause_mode"]')) r.addEventListener("change", updateWizSummary);
  $("dlg-cancel").addEventListener("click", () => $("start-dialog").close());
  for (const step of document.querySelectorAll("[data-wstep]")) {
    step.addEventListener("click", () => setWizStep(Number(step.dataset.wstep)));
  }
  $("wiz-prev").addEventListener("click", () => setWizStep(Math.max(1, wizStep - 1)));
  $("wiz-next").addEventListener("click", () => setWizStep(Math.min(3, wizStep + 1)));
  $("btn-wiz-ping").addEventListener("click", () => runWizPreflight(true));
  $("start-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (D.settings.notifications !== false && typeof Notification !== "undefined" && Notification.permission === "default") {
      try { Notification.requestPermission(); } catch (_) {}
    }
    const plan = $("dlg-plan").hidden ? $("dlg-plan-custom").value.trim() : $("dlg-plan").value;
    const roleBody = wizardRolePayload();
    if (isFullPermissionEffective(wizEnv, roleBody.impl, roleBody.impl_preset) || isFullPermissionEffective(wizEnv, roleBody.verify, roleBody.verify_preset)) {
      const ok = await confirmModal(
        "确认完全放开权限",
        "所选 Agent 将以完全放开权限运行（不经审批直接执行命令与修改文件）。建议仅在独立 git 仓库中使用，确定启动吗？",
        "确认并启动",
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
    const subBtn = $("wiz-submit");
    subBtn.disabled = true;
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
      toast("新任务已启动");
    } catch (err) {
      $("wiz-submit-error").textContent = "启动失败：" + err.message;
      $("wiz-submit-error").hidden = false;
    } finally {
      subBtn.disabled = false;
    }
  });

  // ──── Runtime Quick Role / Model / Thinking Switcher (#roles-dialog) ────
  let rdEnv = null, rdOrig = null;

  function updateRolesHints() {
    const st = D.run.getState();
    const isRunning = Boolean(st && st.status === "running");
    const sessions = (st && st.sessions) || {};
    for (const [r, pfx] of [["implementer", "rd-impl"], ["verifier", "rd-verify"]]) {
      const cli = $(pfx + "-cli").value;
      const orig = (rdOrig && rdOrig[r]) || {};
      const hint = $(pfx + "-hint");
      const badge = $(pfx + "-badge");
      const cliChanged = Boolean(orig.cli && orig.cli !== cli);
      const hasSession = Boolean(sessions[r] || (st && st.status && st.status !== "idle"));
      if (badge) badge.textContent = isRunning ? "运行中可调" : (sessions[r] ? "已有会话" : "");
      if (!hint) continue;
      if (cliChanged && hasSession) {
        hint.textContent = isRunning
          ? "跨 Agent 切换：当前轮完成后生效，将自动携带方案与历史进度为新 Agent 建立会话。"
          : "跨 Agent 切换：将自动携带方案与历史进度建立新会话，无需重跑已完成阶段。";
      } else if (isRunning) {
        hint.textContent = "同 Agent 调整：保留现有会话上下文，该角色下一次调用生效（如需立即切换请先点停止再继续）。";
      } else if (sessions[r]) {
        hint.textContent = "同 Agent 调整：保留现有会话上下文，点「继续 / 重试」后立即生效。";
      } else {
        hint.textContent = "保存后将同步更新项目配置，并用于下一次调用。";
      }
    }
  }

  function applyRolesEnv(env, impl, ver) {
    rdEnv = env;
    $("rd-env-summary").textContent = envSummaryText(env);
    const bindOne = (pfx, spec) => {
      const cliEl = $(pfx + "-cli"), mSel = $(pfx + "-model-sel"), mCus = $(pfx + "-model"), eSel = $(pfx + "-effort");
      fillCliSelect(cliEl, env, spec.cli, false);
      const syncEff = (keep) => {
        const m = readModelPicker(mSel, mCus);
        const cur = keep !== undefined ? keep : (eSel?.value || "");
        bindEffortPicker(eSel, rdEnv, cliEl.value, m, cur, updateRolesHints);
      };
      bindModelPicker(mSel, mCus, env, cliEl.value, spec.model || "", () => { syncEff(); updateRolesHints(); });
      syncEff(spec.effort || "");
      cliEl.onchange = () => {
        bindModelPicker(mSel, mCus, rdEnv, cliEl.value, "", () => { syncEff(); updateRolesHints(); });
        syncEff("");
        updateRolesHints();
      };
    };
    bindOne("rd-impl", impl);
    bindOne("rd-verify", ver);
    updateRolesHints();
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
      const curImpl = (st && st.agents && st.agents.implementer) || cfg.implementer || { cli: "claude", model: "", effort: "" };
      const curVer = (st && st.agents && st.agents.verifier) || cfg.verifier || { cli: "codex", model: "", effort: "" };
      rdOrig = { implementer: { ...curImpl }, verifier: { ...curVer } };
      applyRolesEnv(env, curImpl, curVer);
      dlg.showModal();
      if (focusRole === "verifier") $("rd-verify-model-sel").focus();
      else if (focusRole === "implementer") $("rd-impl-model-sel").focus();
    } catch (e) { toast("无法打开角色调整：" + e.message); }
  }
  D.openRolesDialog = openRolesDialog;

  if ($("rd-cancel")) $("rd-cancel").addEventListener("click", () => $("roles-dialog").close());
  if ($("btn-rd-redetect")) $("btn-rd-redetect").addEventListener("click", async () => {
    const btn = $("btn-rd-redetect");
    btn.disabled = true; btn.textContent = "检测中…";
    try {
      const curI = { cli: $("rd-impl-cli").value, model: readModelPicker($("rd-impl-model-sel"), $("rd-impl-model")), effort: $("rd-impl-effort").value };
      const curV = { cli: $("rd-verify-cli").value, model: readModelPicker($("rd-verify-model-sel"), $("rd-verify-model")), effort: $("rd-verify-effort").value };
      const env = await api("GET", "/api/env?force=1&pid=" + encodeURIComponent(D.pid || ""));
      applyRolesEnv(env, curI, curV);
      toast("已刷新本机 Agent 与模型列表");
    } catch (e) { toast(e.message); }
    finally { btn.disabled = false; btn.textContent = "重新检测"; }
  });
  if ($("roles-form")) $("roles-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const saveBtn = $("rd-save"), errBox = $("rd-error");
    saveBtn.disabled = true; errBox.hidden = true;
    try {
      const payload = {
        implementer: {
          cli: $("rd-impl-cli").value,
          model: readModelPicker($("rd-impl-model-sel"), $("rd-impl-model")),
          effort: $("rd-impl-effort").value.trim(),
        },
        verifier: {
          cli: $("rd-verify-cli").value,
          model: readModelPicker($("rd-verify-model-sel"), $("rd-verify-model")),
          effort: $("rd-verify-effort").value.trim(),
        },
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
            el("button", { className: "sm", onClick: () => openHistCard({ label: "log", role: "implementer" }, "log") }, "查看日志"),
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
      if (!items.length) { root.appendChild(el("div", { className: "empty-hint" }, "尚无归档记录。")); return; }
      const grid = el("div", { className: "grid-cards" });
      for (const it of items) {
        const u = it.usage || {};
        const dur = (it.started && it.finished && it.finished >= it.started) ? (" · 耗时 " + fmtDur(it.finished - it.started)) : "";
        const pair = fmtAgentPair(it.agents, it.models);
        const stageInfo = (it.stages && it.stages.length >= 2)
          ? (" · " + (it.stage_log ? it.stage_log.length : 0) + "/" + it.stages.length + " 阶段")
          : (" · 第 " + (it.round || 0) + " 轮");
        grid.appendChild(el("div", { className: "panel-card" },
          el("div", { className: "card-top" },
            el("strong", { title: it.id }, fmtHistId(it.id)),
            el("span", { className: "pill", "data-status": it.status }, STATUS_TEXT[it.status] || it.status)
          ),
          el("div", { className: "mono-sm" }, (it.plan ? it.plan.split("/").pop() : "—") + stageInfo + dur),
          pair ? el("div", { className: "mono-sm" }, pair) : null,
          el("div", { className: "mono-sm" }, "实施 " + fmtK((u.implementer || {}).in) + "（缓存 " + fmtHit(u.implementer) + "） · 验证 " + fmtK((u.verifier || {}).in) + "（缓存 " + fmtHit(u.verifier) + "）"),
          el("div", { className: "banner-actions" },
            el("button", { className: "primary sm", onClick: () => openHistoryDetail(it.id) }, "只读回看")
          )
        ));
      }
      root.appendChild(grid);
    } catch (e) { root.textContent = "加载失败：" + e.message; }
  }

  // ──── Settings View (#/p/<pid>/settings & #/settings) ────
  async function loadSettingsView() {
    const body = $("settings-body"); body.textContent = "加载中…";
    for (const b of $("settings-tabs").querySelectorAll("[data-stab]")) {
      b.classList.toggle("active", b.dataset.stab === settingsTab);
      b.hidden = !D.pid && b.dataset.stab !== "global";
    }
    if (!D.pid) settingsTab = "global";

    try {
      if (settingsTab === "project") {
        let [cfg, env] = await Promise.all([
          api("GET", D.apiBase() + "/config"),
          api("GET", "/api/env?pid=" + encodeURIComponent(D.pid || "")),
        ]);
        body.textContent = "";
        const parseEnvText = (txt) => {
          const out = {};
          for (const raw of (txt || "").split("\n")) {
            const ln = raw.trim();
            if (!ln || ln.startsWith("#")) continue;
            const eq = ln.indexOf("=");
            if (eq > 0) out[ln.slice(0, eq).trim()] = ln.slice(eq + 1).trim();
          }
          return out;
        };
        const envBarText = el("span", { className: "mono-sm" }, envSummaryText(env));
        const roleBlock = (r) => {
          const cli = el("select");
          fillCliSelect(cli, env, cfg[r].cli, true);
          const modelSel = el("select");
          const modelCustom = el("input", { type: "text", placeholder: "输入自定义模型 ID" });
          const effortSel = el("select");
          const syncEffort = (keep) => {
            const m = readModelPicker(modelSel, modelCustom);
            const cur = keep !== undefined ? keep : (effortSel.value || "");
            bindEffortPicker(effortSel, env, cli.value, m, cur);
          };
          bindModelPicker(modelSel, modelCustom, env, cli.value, cfg[r].model || "", () => syncEffort());
          syncEffort(cfg[r].effort || "");
          const bin = el("input", { type: "text", value: cfg[r].bin || "", placeholder: "留空使用 PATH 中的默认 CLI" });
          const preset = el("select", null,
            el("option", { value: "standard" }, "标准（推荐）"),
            el("option", { value: "full" }, "完全放开"),
            el("option", { value: "custom" }, "自定义参数")
          );
          preset.value = cfg[r].permission_preset || "standard";
          const presetHint = el("div", { className: "mono-sm" });
          const argsInp = el("input", { type: "text", value: formatCliArgs(cfg[r].args), placeholder: "支持引号包裹含空格的参数（留空表示不传额外权限参数）" });
          const syncPresetUI = () => {
            argsInp.hidden = preset.value !== "custom";
            presetHint.textContent = presetHintText(env, cli.value, preset.value);
          };
          syncPresetUI();
          cli.onchange = () => {
            bindModelPicker(modelSel, modelCustom, env, cli.value, "", () => syncEffort());
            syncEffort("");
            syncPresetUI();
          };
          preset.onchange = syncPresetUI;
          const envTa = el("textarea", { rows: "2", style: "width:100%;font-family:var(--font-mono);font-size:12px", placeholder: "可选，每行 KEY=VALUE（如 Magpie / 代理路由环境变量）" });
          const curEnv = cfg[r].env || {};
          // 含密钥的变量由服务端打码返回（__DUET_SECRET__）；原样提交即保留已保存的值
          envTa.value = Object.entries(curEnv).map(([k, v]) => k + "=" + (v === "__DUET_SECRET__" ? "••••••••" : v)).join("\n");
          const envHint = Object.values(curEnv).some((v) => v === "__DUET_SECRET__")
            ? el("div", { className: "mono-sm" }, "显示为 •••••••• 的是已保存的密钥：保持不动即保留原值，输入新值即覆盖。")
            : null;
          return {
            node: el("div", { className: "form-section" },
              el("h3", null, CN[r] + "配置"),
              el("div", { className: "form-grid" },
                el("div", { className: "form-row" }, el("label", null, "CLI（动态检测本机已安装）"), cli),
                el("div", { className: "form-row" }, el("label", null, "模型选择（动态读取系统配置）"), modelSel)
              ),
              el("div", { className: "form-row" }, modelCustom),
              el("div", { className: "form-grid" },
                el("div", { className: "form-row" }, el("label", null, "思考等级"), effortSel),
                el("div", { className: "form-row" }, el("label", null, "权限档位"), preset, presetHint)
              ),
              el("div", { className: "form-row" }, el("label", null, "可执行文件路径 (bin)"), bin),
              el("div", { className: "form-row" }, argsInp),
              el("div", { className: "form-row" }, el("label", null, "环境变量覆写（可选，用于 Magpie 等多模型路由）"), envTa, envHint)
            ),
            refreshEnv: (nextEnv) => {
              env = nextEnv;
              const cVal = cli.value, mVal = readModelPicker(modelSel, modelCustom), eVal = effortSel.value;
              fillCliSelect(cli, nextEnv, cVal, true);
              bindModelPicker(modelSel, modelCustom, nextEnv, cli.value, mVal, () => syncEffort());
              syncEffort(eVal);
              syncPresetUI();
            },
            val: () => {
              const obj = {
                cli: cli.value,
                model: readModelPicker(modelSel, modelCustom),
                effort: effortSel.value.trim(),
                permission_preset: preset.value,
                bin: bin.value.trim(),
                env: parseEnvText(envTa.value),
              };
              if (preset.value === "custom") obj.args = parseCliArgs(argsInp.value);
              return obj;
            }
          };
        };
        const implB = roleBlock("implementer"), verB = roleBlock("verifier");
        const redetectBtn = el("button", { className: "sm", onClick: async () => {
          redetectBtn.disabled = true; redetectBtn.textContent = "检测中…";
          try {
            env = await api("GET", "/api/env?force=1&pid=" + encodeURIComponent(D.pid || ""));
            envBarText.textContent = envSummaryText(env);
            implB.refreshEnv(env); verB.refreshEnv(env);
            toast("已重新检测本机 Agent 与模型");
          } catch (e) { toast(e.message); }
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
        const saveBtn = el("button", { className: "primary", onClick: async () => {
          try {
            const minVal = Number(tmin.value);
            const timeoutSec = minVal === initTimeoutMin ? origTimeoutSec : Math.round(minVal * 60);
            await api("PUT", D.apiBase() + "/config", {
              implementer: implB.val(), verifier: verB.val(),
              max_rounds: Number(mr.value), turn_timeout_sec: timeoutSec,
              tests_dir: tdir.value.trim(), inline_limit: Number(ilim.value),
              cli_retries: Number(retriesInp.value), retry_delay_sec: Number(delayInp.value)
            });
            toast("项目配置已保存（下一次调用生效）");
          } catch (e) { toast(e.message); }
        } }, "保存项目配置");
        body.append(
          el("div", { className: "form-section" }, el("div", { className: "banner-row" }, envBarText, redetectBtn)),
          implB.node, verB.node,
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
            } catch (e) { toast(e.message); }
          } }, "恢复默认");
          const saveBtn = el("button", { className: "primary sm", onClick: async () => {
            try {
              const res = await api("PUT", D.apiBase() + "/prompts/" + encodeURIComponent(p.name), { text: ta.value });
              savedVal = res.text; dirtyTag.hidden = true;
              titleEl.textContent = p.name + "（已自定义）";
              resetBtn.disabled = false;
              toast("已保存 " + p.name);
            } catch (e) { toast(e.message); }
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
              catch (e) { toast(e.message); }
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
            catch (e) { toast(e.message); redetectBtn.disabled = false; redetectBtn.textContent = "重新检测"; }
          } }, "重新检测");

          const rootsTa = el("textarea", { rows: "3", style: "width:100%;font-family:var(--font-mono)" });
          rootsTa.value = (s.roots || []).join("\n");
          const di = el("select"); fillCliSelect(di, env, s.default_impl || installed[0] || "claude", true);
          const dv = el("select"); fillCliSelect(dv, env, s.default_verify || installed[1] || installed[0] || "codex", true);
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
            el("p", {className:"planner-copy"}, s.planner ? "当前使用 " + plannerName(s.planner) : "添加项目前请先配置模型。打开配置窗口会自动扫描本机 AI 工具。")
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
              el("label", { className: "check-row" }, notif, "开启桌面系统通知（等待放行 / 受阻 / 完成 / 出错时提醒）"),
              el("h3", { style: "margin-top:16px" }, "额外追加模型（可选）"),
              el("div", { className: "mono-sm", style: "margin-bottom:8px" }, "系统配置与各 CLI 动态返回的模型已自动加载；此处仅用于补充未出现在本机配置中的额外模型 ID（每行一个，可留空）。"),
              ...extraNodes,
              el("button", { className: "primary", onClick: async () => {
                const roots = splitLines(rootsTa.value);
                const model_options = {};
                for (const cli of extraAgents) model_options[cli] = splitLines(mTas[cli].value);
                try {
                  const saved = await api("PUT", "/api/settings", { roots, default_impl: di.value, default_verify: dv.value, notifications: notif.checked, model_options });
                  D.settings = saved;
                  toast("全局设置已保存");
                } catch (e) { toast(e.message); }
              } }, "保存全局设置")
            ),
            el("div", { className: "form-section" },
              el("h3", null, "服务管理"),
              el("p", { className: "mono-sm" }, "停止本地双轨同行（Tandem）Web 服务（若有正在运行的任务，将一并立即停止）。"),
              el("button", { className: "danger", onClick: async () => {
                const ok = await confirmModal("停止 Tandem 服务", "确定要停止本地双轨同行（Tandem）Web 服务吗？所有正在运行的任务也将被立即停止。", "确认停止", true);
                if (!ok) return;
                try {
                  await api("POST", "/api/shutdown", {});
                  D.run.closeSSE();
                  D.showConnBanner("error", "双轨同行（Tandem）本地服务已停止。如需继续使用，请重新启动服务后刷新页面。", false);
                  toast("服务已停止");
                } catch (e) { toast(e.message); }
              } }, "停止服务")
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
      for (const name of ["workspace", "history", "settings", "help"]) {
        $("view-" + name).hidden = name !== view || (name === "workspace" && !pid);
      }
      $("welcome").hidden = Boolean(pid || view !== "workspace");
      const sky = document.querySelector(".sky");
      if ($("welcome").hidden) document.querySelector("header").appendChild(sky);
      else $("welcome").prepend(sky);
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
      toast(e.message);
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
