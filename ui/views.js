(() => {
  "use strict";
  const D = window.Duet;
  const { $, el, api, setMarkdown, toast, fmtK, fmtHit, CN, STATUS_TEXT } = D;

  let curPlanName = "", planOutlineTimer = null, wizStep = 1, wizEnv = null;
  let settingsTab = "project", openDirState = { root: "", rel: "", path: "" };

  // ──── Projects View (#/projects) ────
  async function loadProjectsView() {
    const list = $("projects-list");
    list.textContent = "加载中…";
    try {
      const data = await api("GET", "/api/projects");
      list.textContent = "";
      const items = data.projects || [];
      if (!items.length) {
        list.appendChild(el("div", { className: "empty-hint" }, "还没有项目。点击「新建项目」或「打开已有目录」。"));
        return;
      }
      for (const p of items) {
        const st = p.status || "idle";
        const meta = (p.stages && p.stages.length >= 2)
          ? ("阶段 " + p.stage + "/" + p.stages.length + " · 第 " + p.round + "/" + p.max_rounds + " 轮")
          : ("第 " + p.round + "/" + p.max_rounds + " 轮");
        const acts = el("div", { className: "banner-actions", style: "margin-top:auto" },
          el("button", { className: "primary sm", onClick: () => D.go("#/p/" + p.id + "/run") }, "运行台"),
          el("button", { className: "sm", onClick: () => D.go("#/p/" + p.id + "/plans") }, "方案")
        );
        if (!p.is_git) {
          acts.appendChild(el("button", { className: "sm", onClick: async () => {
            try { await api("POST", "/api/p/" + encodeURIComponent(p.id) + "/git-init", {}); toast("已初始化 git"); loadProjectsView(); }
            catch (e) { toast(e.message); }
          } }, "初始化 git"));
        }
        list.appendChild(el("div", { className: "panel-card" },
          el("div", { className: "card-top" },
            el("strong", null, p.name),
            el("span", { className: "pill", "data-status": st }, STATUS_TEXT[st] || st)
          ),
          el("div", { className: "mono-sm" }, p.path),
          el("div", { className: "mono-sm" }, (p.plan ? p.plan.split("/").pop() + " · " : "") + meta + (p.is_git ? "" : " · 非 git 目录")),
          acts
        ));
      }
    } catch (e) { list.textContent = "加载失败：" + e.message; }
  }

  $("btn-new-project").addEventListener("click", async () => {
    try {
      const s = await api("GET", "/api/settings");
      const sel = $("np-root"); sel.textContent = "";
      for (const r of (s.roots || [])) sel.appendChild(el("option", { value: r }, r));
      $("np-name").value = ""; $("np-git").checked = true; $("np-template").value = "cron-next";
      $("new-project-dialog").showModal();
    } catch (e) { toast(e.message); }
  });
  $("np-cancel").addEventListener("click", () => $("new-project-dialog").close());
  $("new-project-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("POST", "/api/projects", {
        root: $("np-root").value, name: $("np-name").value.trim(),
        template: $("np-template").value, init_git: $("np-git").checked
      });
      $("new-project-dialog").close();
      toast("项目已创建");
      D.go("#/p/" + res.project.id + "/plans");
    } catch (err) { toast(err.message); }
  });

  async function renderOpenDir(root, rel) {
    const data = await api("GET", "/api/fs/dirs?root=" + encodeURIComponent(root || "") + "&rel=" + encodeURIComponent(rel || ""));
    openDirState = { root: data.root, rel: data.rel, path: data.path };
    const rsel = $("od-root"); rsel.textContent = "";
    for (const r of (data.roots || [])) rsel.appendChild(el("option", { value: r }, r));
    rsel.value = data.root;
    $("od-crumb").textContent = data.path;
    const box = $("od-list"); box.textContent = "";
    if (data.rel) {
      const up = data.rel.split("/").slice(0, -1).join("/");
      box.appendChild(el("button", { className: "menu-btn", onClick: () => renderOpenDir(data.root, up) }, ".. （返回上级）"));
    }
    for (const d of (data.dirs || [])) {
      const nextRel = data.rel ? (data.rel + "/" + d.name) : d.name;
      box.appendChild(el("div", { className: "banner-row", style: "padding:3px 4px" },
        el("button", { className: "menu-btn", style: "flex:1", onClick: () => renderOpenDir(data.root, nextRel) },
          d.name + (d.is_git ? " [git]" : "")),
        el("button", { className: "sm", onClick: async () => {
          const r = await api("POST", "/api/projects", { path: d.path });
          $("open-dir-dialog").close(); D.go("#/p/" + r.project.id + "/run");
        } }, "选择")
      ));
    }
    if (!(data.dirs || []).length) box.appendChild(el("div", { className: "empty-hint" }, "该目录下没有子目录"));
  }
  $("btn-open-dir").addEventListener("click", async () => {
    try { await renderOpenDir("", ""); $("open-dir-dialog").showModal(); } catch (e) { toast(e.message); }
  });
  $("od-root").addEventListener("change", () => renderOpenDir($("od-root").value, ""));
  $("od-cancel").addEventListener("click", () => $("open-dir-dialog").close());
  $("od-open-cur").addEventListener("click", async () => {
    try {
      const r = await api("POST", "/api/projects", { path: openDirState.path });
      $("open-dir-dialog").close(); D.go("#/p/" + r.project.id + "/run");
    } catch (e) { toast(e.message); }
  });

  // ──── Plans View (#/p/<pid>/plans) ────
  function renderOutline(data) {
    const ol = $("plan-outline-list"), wl = $("plan-warnings");
    ol.textContent = ""; wl.textContent = "";
    const stages = (data && data.stages) || [];
    if (stages.length >= 2) {
      ol.appendChild(el("div", { style: "font-weight:600;margin-bottom:4px" }, "识别到 " + stages.length + " 个阶段："));
      stages.forEach((s, i) => ol.appendChild(el("div", { style: "padding:3px 0" }, (i + 1) + ". " + s.title + "（" + s.chars + " 字）")));
    } else {
      ol.textContent = "单阶段方案（未包含 ≥2 个 ## 阶段 N 标题）";
    }
    const warns = (data && data.warnings) || [];
    if (!warns.length) wl.appendChild(el("div", { className: "pf-ok mono-sm" }, "✓ 未发现问题"));
    for (const w of warns) wl.appendChild(el("div", { className: "event-note warning" }, "⚠ " + w));
  }

  async function selectPlan(name) {
    curPlanName = name;
    const data = await api("GET", D.apiBase() + "/plan?name=" + encodeURIComponent(name));
    $("plan-cur-name").textContent = data.name;
    $("plan-editor").value = data.text || "";
    $("plan-editor").readOnly = Boolean(data.readonly);
    $("plan-ro-badge").hidden = !data.readonly;
    $("btn-save-plan").disabled = Boolean(data.readonly);
    setMarkdown($("plan-preview"), data.text || "");
    renderOutline(data);
    for (const b of $("plans-list").querySelectorAll(".plan-item")) b.classList.toggle("active", b.dataset.plan === name);
  }

  async function loadPlansView() {
    if (!D.pid) { D.go("#/projects"); return; }
    const data = await api("GET", D.apiBase() + "/plans");
    const box = $("plans-list"); box.textContent = "";
    const plans = data.plans || [];
    for (const p of plans) {
      box.appendChild(el("button", { className: "plan-item" + (p.name === curPlanName ? " active" : ""), "data-plan": p.name, onClick: () => selectPlan(p.name) },
        el("strong", null, p.name),
        el("span", { className: "mono-sm" }, (p.stages >= 2 ? (p.stages + " 阶段 · ") : "单阶段 · ") + p.chars + " 字")
      ));
    }
    const obox = $("other-md-box"), olist = $("other-md-list");
    olist.textContent = "";
    if ((data.other_md || []).length) {
      obox.hidden = false;
      for (const f of data.other_md) {
        olist.appendChild(el("button", { className: "menu-btn sm", onClick: async () => {
          const src = await api("GET", D.apiBase() + "/plan?name=" + encodeURIComponent(f));
          const target = "plans/" + f;
          await api("PUT", D.apiBase() + "/plan?name=" + encodeURIComponent(target), { text: src.text });
          toast("已导入为 " + target); curPlanName = target; await loadPlansView();
        } }, "导入 " + f));
      }
    } else obox.hidden = true;
    if (plans.length) {
      const target = plans.some((x) => x.name === curPlanName) ? curPlanName : plans[0].name;
      await selectPlan(target);
    } else {
      curPlanName = ""; $("plan-cur-name").textContent = "暂无方案（点击「新建」）";
      $("plan-editor").value = ""; setMarkdown($("plan-preview"), ""); renderOutline({ stages: [], warnings: [] });
    }
  }

  async function saveCurrentPlan() {
    if (!curPlanName) { toast("请先新建或选择一个方案"); return; }
    try {
      const res = await api("PUT", D.apiBase() + "/plan?name=" + encodeURIComponent(curPlanName), { text: $("plan-editor").value });
      renderOutline(res); toast("已保存 " + curPlanName);
      await loadPlansView();
    } catch (e) { toast(e.message); }
  }

  $("plan-editor").addEventListener("input", () => {
    const txt = $("plan-editor").value;
    setMarkdown($("plan-preview"), txt);
    clearTimeout(planOutlineTimer);
    planOutlineTimer = setTimeout(async () => {
      try { renderOutline(await api("POST", D.apiBase() + "/plan/outline", { text: txt })); } catch (_) {}
    }, 250);
  });
  $("plan-editor").addEventListener("keydown", (e) => {
    if (e.key.toLowerCase() === "s" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); saveCurrentPlan(); }
  });
  $("btn-save-plan").addEventListener("click", saveCurrentPlan);
  $("btn-run-this-plan").addEventListener("click", () => D.openWizard(curPlanName));
  $("btn-new-plan").addEventListener("click", async () => {
    const raw = prompt("请输入新方案名称（将保存至 plans/<名称>.md）：", "feature");
    if (!raw || !raw.trim()) return;
    const clean = raw.trim().replace(/\.md$/i, "");
    const name = "plans/" + clean + ".md";
    const tpl = "# " + clean + "\n\n## 阶段 1：核心实现\n描述第一阶段目标与接口。\n\n## 阶段 2：完善与验证\n描述验收测试与运行命令：`python3 -m unittest`\n";
    try { await api("PUT", D.apiBase() + "/plan?name=" + encodeURIComponent(name), { text: tpl }); curPlanName = name; await loadPlansView(); toast("已新建 " + name); }
    catch (e) { toast(e.message); }
  });
  const dz = $("plan-drop-zone");
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("dragover"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", async (e) => {
    e.preventDefault(); dz.classList.remove("dragover");
    const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (!file || !file.name.endsWith(".md")) { toast("请拖入 .md 文件"); return; }
    const text = await file.text();
    const target = "plans/" + file.name;
    try { await api("PUT", D.apiBase() + "/plan?name=" + encodeURIComponent(target), { text }); curPlanName = target; await loadPlansView(); toast("已导入 " + target); }
    catch (err) { toast(err.message); }
  });

  // ──── 3-Step Start Wizard (#start-dialog) ────
  function setWizStep(n) {
    wizStep = n;
    for (const s of document.querySelectorAll("[data-wstep]")) s.classList.toggle("active", Number(s.dataset.wstep) === n);
    for (const p of document.querySelectorAll("[data-wpanel]")) p.hidden = Number(p.dataset.wpanel) !== n;
    $("wiz-prev").hidden = n === 1;
    $("wiz-next").hidden = n === 3;
    $("wiz-submit").hidden = n !== 3;
    if (n === 3) { updateWizSummary(); runWizPreflight(false); }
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

  function readModelPicker(selEl, customEl) {
    return selEl.value === "__custom__" ? customEl.value.trim() : selEl.value.trim();
  }

  function updateWizSummary() {
    const plan = $("dlg-plan").hidden ? $("dlg-plan-custom").value.trim() : $("dlg-plan").value;
    const ic = $("dlg-impl-cli").value, im = readModelPicker($("dlg-impl-model-sel"), $("dlg-impl-model"));
    const vc = $("dlg-verify-cli").value, vm = readModelPicker($("dlg-verify-model-sel"), $("dlg-verify-model"));
    const pm = (document.querySelector('input[name="pause_mode"]:checked') || {}).value || "never";
    const flag = pm === "every" ? " --pause" : (pm === "stage" ? " --pause-at-stage" : "");
    $("wiz-cmd-summary").textContent = "duet.py run " + plan + " --impl " + (im ? ic + ":" + im : ic)
      + " --verify " + (vm ? vc + ":" + vm : vc) + " --rounds " + ($("dlg-rounds").value || 5) + flag;
  }

  async function runWizPreflight(ping) {
    const box = $("wiz-preflight"); box.textContent = ping ? "正在执行连通性测试…" : "预检中…";
    const ic = $("dlg-impl-cli").value, im = readModelPicker($("dlg-impl-model-sel"), $("dlg-impl-model"));
    const vc = $("dlg-verify-cli").value, vm = readModelPicker($("dlg-verify-model-sel"), $("dlg-verify-model"));
    try {
      const res = await api("POST", D.apiBase() + "/preflight", {
        impl: ic, impl_model: im, verify: vc, verify_model: vm, ping: Boolean(ping)
      });
      box.textContent = "";
      for (const c of (res.checks || [])) {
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
    } catch (e) { box.textContent = "预检失败：" + e.message; }
  }

  function checkWizSameModel() {
    const ic = $("dlg-impl-cli").value, vc = $("dlg-verify-cli").value;
    const im = readModelPicker($("dlg-impl-model-sel"), $("dlg-impl-model"));
    const vm = readModelPicker($("dlg-verify-model-sel"), $("dlg-verify-model"));
    $("wiz-same-cli-warn").hidden = !(ic === vc && im === vm);
  }

  function applyWizEnv(env, implCli, implModel, verCli, verModel) {
    wizEnv = env;
    $("wiz-env-summary").textContent = envSummaryText(env);
    fillCliSelect($("dlg-impl-cli"), env, implCli, false);
    fillCliSelect($("dlg-verify-cli"), env, verCli, false);
    bindModelPicker($("dlg-impl-model-sel"), $("dlg-impl-model"), env, $("dlg-impl-cli").value, implModel, checkWizSameModel);
    bindModelPicker($("dlg-verify-model-sel"), $("dlg-verify-model"), env, $("dlg-verify-cli").value, verModel, checkWizSameModel);
    $("dlg-impl-cli").onchange = () => {
      bindModelPicker($("dlg-impl-model-sel"), $("dlg-impl-model"), wizEnv, $("dlg-impl-cli").value, "", checkWizSameModel);
      checkWizSameModel();
    };
    $("dlg-verify-cli").onchange = () => {
      bindModelPicker($("dlg-verify-model-sel"), $("dlg-verify-model"), wizEnv, $("dlg-verify-cli").value, "", checkWizSameModel);
      checkWizSameModel();
    };
    checkWizSameModel();
  }

  async function openWizard(preferredPlan) {
    if (!D.pid && !D.DEFAULT_PID) { toast("请先选择项目"); return; }
    try {
      const [plansData, cfg, env] = await Promise.all([
        api("GET", D.apiBase() + "/plans"),
        api("GET", D.apiBase() + "/config"),
        api("GET", "/api/env?pid=" + encodeURIComponent(D.pid || "")),
      ]);
      const sel = $("dlg-plan"), custom = $("dlg-plan-custom");
      sel.textContent = "";
      const plans = (plansData.plans || []).map((x) => x.name);
      if (plans.length) {
        sel.hidden = false; custom.hidden = true;
        for (const p of plans) sel.appendChild(el("option", { value: p }, p));
        if (preferredPlan && plans.includes(preferredPlan)) sel.value = preferredPlan;
      } else {
        sel.hidden = true; custom.hidden = false; custom.value = preferredPlan || "PLAN.md";
      }
      const updatePlanOutline = async () => {
        const nm = sel.hidden ? custom.value.trim() : sel.value;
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
      await updatePlanOutline();

      applyWizEnv(env, cfg.implementer.cli, cfg.implementer.model || "", cfg.verifier.cli, cfg.verifier.model || "");
      $("dlg-impl-preset").value = cfg.implementer.permission_preset || "standard";
      $("dlg-verify-preset").value = cfg.verifier.permission_preset || "standard";
      $("dlg-impl-args").hidden = $("dlg-impl-preset").value !== "custom";
      $("dlg-verify-args").hidden = $("dlg-verify-preset").value !== "custom";
      $("dlg-impl-args").value = Array.isArray(cfg.implementer.args) ? cfg.implementer.args.join(" ") : "";
      $("dlg-verify-args").value = Array.isArray(cfg.verifier.args) ? cfg.verifier.args.join(" ") : "";
      $("dlg-rounds").value = cfg.max_rounds || 5;

      setWizStep(1);
      $("start-dialog").showModal();
    } catch (e) { toast(e.message); }
  }
  D.openWizard = openWizard;

  $("btn-wiz-redetect").addEventListener("click", async () => {
    const btn = $("btn-wiz-redetect");
    btn.disabled = true; btn.textContent = "检测中…";
    try {
      const curIC = $("dlg-impl-cli").value, curIM = readModelPicker($("dlg-impl-model-sel"), $("dlg-impl-model"));
      const curVC = $("dlg-verify-cli").value, curVM = readModelPicker($("dlg-verify-model-sel"), $("dlg-verify-model"));
      const env = await api("GET", "/api/env?force=1&pid=" + encodeURIComponent(D.pid || ""));
      applyWizEnv(env, curIC, curIM, curVC, curVM);
      toast("已刷新本机 Agent 与模型列表");
    } catch (e) { toast(e.message); }
    finally { btn.disabled = false; btn.textContent = "重新检测"; }
  });

  $("dlg-impl-preset").addEventListener("change", () => { $("dlg-impl-args").hidden = $("dlg-impl-preset").value !== "custom"; });
  $("dlg-verify-preset").addEventListener("change", () => { $("dlg-verify-args").hidden = $("dlg-verify-preset").value !== "custom"; });
  $("dlg-cancel").addEventListener("click", () => $("start-dialog").close());
  $("wiz-prev").addEventListener("click", () => setWizStep(Math.max(1, wizStep - 1)));
  $("wiz-next").addEventListener("click", () => setWizStep(Math.min(3, wizStep + 1)));
  $("btn-wiz-ping").addEventListener("click", () => runWizPreflight(true));
  $("start-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (typeof Notification !== "undefined" && Notification.permission === "default") {
      try { Notification.requestPermission(); } catch (_) {}
    }
    const plan = $("dlg-plan").hidden ? $("dlg-plan-custom").value.trim() : $("dlg-plan").value;
    const ic = $("dlg-impl-cli").value, im = readModelPicker($("dlg-impl-model-sel"), $("dlg-impl-model"));
    const vc = $("dlg-verify-cli").value, vm = readModelPicker($("dlg-verify-model-sel"), $("dlg-verify-model"));
    const ip = $("dlg-impl-preset").value, vp = $("dlg-verify-preset").value;
    if ((ip === "full" || vp === "full") && !confirm("已选择「完全放开」权限，agent 可不经审批执行所有操作，确定继续吗？")) return;
    const body = {
      plan, rounds: Number($("dlg-rounds").value) || 5,
      impl: ic, impl_model: im, verify: vc, verify_model: vm,
      impl_preset: ip, verify_preset: vp,
      pause_mode: (document.querySelector('input[name="pause_mode"]:checked') || {}).value || "never",
    };
    if (ip === "custom") body.impl_args = $("dlg-impl-args").value.trim() ? $("dlg-impl-args").value.trim().split(/\s+/) : [];
    if (vp === "custom") body.verify_args = $("dlg-verify-args").value.trim() ? $("dlg-verify-args").value.trim().split(/\s+/) : [];
    $("start-dialog").close();
    try {
      await api("POST", D.apiBase() + "/run", body);
      D.go("#/p/" + D.pid + "/run");
      await D.run.load(true);
      toast("新任务已启动");
    } catch (err) { toast(err.message); }
  });

  // ──── History View (#/p/<pid>/history) ────
  async function openHistoryDetail(hid) {
    const root = $("history-root"); root.textContent = "加载归档…";
    try {
      const [hst, hevs] = await Promise.all([
        api("GET", D.apiBase() + "/history/" + encodeURIComponent(hid) + "/state"),
        api("GET", D.apiBase() + "/history/" + encodeURIComponent(hid) + "/events"),
      ]);
      root.textContent = "";
      root.appendChild(el("div", { className: "view-head" },
        el("h2", null, "历史回看 · " + hid),
        el("div", { className: "banner-actions" },
          el("button", { onClick: () => loadHistoryView() }, "← 返回列表"),
          el("button", { className: "primary", onClick: () => D.openWizard(hst.plan ? hst.plan.split("/").pop() : "") }, "以此为模板新建任务")
        )
      ));
      const u = hst.usage || {};
      root.appendChild(el("div", { className: "panel-card", style: "margin-bottom:14px" },
        el("div", { className: "banner-row" },
          el("strong", null, (hst.plan ? hst.plan.split("/").pop() : "未知方案") + " · 第 " + hst.round + " 轮"),
          el("span", { className: "pill", "data-status": hst.status }, STATUS_TEXT[hst.status] || hst.status)
        ),
        el("div", { className: "mono-sm" }, "实施命中 " + fmtHit(u.implementer) + " · 验证命中 " + fmtHit(u.verifier))
      ));
      const cards = [];
      for (const ev of (hevs.events || [])) {
        if (ev.type === "turn_finished") cards.push({ ...ev, state: "done" });
      }
      const openHistFile = async (c) => {
        $("drawer").classList.add("open"); $("drawer").setAttribute("aria-hidden", "false");
        $("drawer-title").textContent = "[历史 " + hid + "] " + c.label;
        $("drawer-toolbar").hidden = true;
        const body = $("drawer-body"); body.textContent = "加载中…";
        try {
          const f = await api("GET", D.apiBase() + "/history/" + encodeURIComponent(hid) + "/file?name=" + encodeURIComponent(c.report || c.label + ".md"));
          setMarkdown(body, f.text || "");
        } catch (e) { body.textContent = e.message; }
      };
      for (const grp of D.run.buildRoundGroups(cards, openHistFile)) root.appendChild(grp);
      if (!cards.length) root.appendChild(el("div", { className: "empty-hint" }, "该归档中没有轮次事件记录。"));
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
        grid.appendChild(el("div", { className: "panel-card" },
          el("div", { className: "card-top" },
            el("strong", null, it.id),
            el("span", { className: "pill", "data-status": it.status }, STATUS_TEXT[it.status] || it.status)
          ),
          el("div", { className: "mono-sm" }, (it.plan ? it.plan.split("/").pop() : "—") + " · 阶段 " + (it.stage || 1) + " · 第 " + (it.round || 0) + " 轮"),
          el("div", { className: "mono-sm" }, "实施 " + fmtK((u.implementer || {}).in) + " (" + fmtHit(u.implementer) + ") · 验证 " + fmtK((u.verifier || {}).in) + " (" + fmtHit(u.verifier) + ")"),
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
          bindModelPicker(modelSel, modelCustom, env, cli.value, cfg[r].model || "");
          cli.onchange = () => bindModelPicker(modelSel, modelCustom, env, cli.value, "");
          const bin = el("input", { type: "text", value: cfg[r].bin || "", placeholder: "留空使用 PATH 中的默认 CLI" });
          const preset = el("select", null,
            el("option", { value: "standard" }, "标准（推荐）"),
            el("option", { value: "full" }, "完全放开"),
            el("option", { value: "custom" }, "自定义参数")
          );
          preset.value = cfg[r].permission_preset || "standard";
          const argsInp = el("input", { type: "text", value: Array.isArray(cfg[r].args) ? cfg[r].args.join(" ") : "", placeholder: "空格分隔参数" });
          argsInp.hidden = preset.value !== "custom";
          preset.onchange = () => { argsInp.hidden = preset.value !== "custom"; };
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
                el("div", { className: "form-row" }, el("label", null, "权限档位"), preset),
                el("div", { className: "form-row" }, el("label", null, "可执行文件路径 (bin)"), bin)
              ),
              el("div", { className: "form-row" }, argsInp),
              el("div", { className: "form-row" }, el("label", null, "环境变量覆写（可选，用于 Magpie 等多模型路由）"), envTa, envHint)
            ),
            refreshEnv: (nextEnv) => {
              const cVal = cli.value, mVal = readModelPicker(modelSel, modelCustom);
              fillCliSelect(cli, nextEnv, cVal, true);
              bindModelPicker(modelSel, modelCustom, nextEnv, cli.value, mVal);
            },
            val: () => {
              const obj = {
                cli: cli.value,
                model: readModelPicker(modelSel, modelCustom),
                permission_preset: preset.value,
                bin: bin.value.trim(),
                env: parseEnvText(envTa.value),
              };
              if (preset.value === "custom") obj.args = argsInp.value.trim() ? argsInp.value.trim().split(/\s+/) : [];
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
        const mr = el("input", { type: "number", value: cfg.max_rounds || 5 });
        const tmin = el("input", { type: "number", value: Math.max(1, Math.round((cfg.turn_timeout_sec || 3600) / 60)) });
        const tdir = el("input", { type: "text", value: cfg.tests_dir || "acceptance_tests" });
        const ilim = el("input", { type: "number", value: cfg.inline_limit || 12000 });
        const saveBtn = el("button", { className: "primary", onClick: async () => {
          try {
            await api("PUT", D.apiBase() + "/config", {
              implementer: implB.val(), verifier: verB.val(),
              max_rounds: Number(mr.value), turn_timeout_sec: Number(tmin.value) * 60,
              tests_dir: tdir.value.trim(), inline_limit: Number(ilim.value)
            });
            toast("项目配置已保存（下一次调用生效）");
          } catch (e) { toast(e.message); }
        } }, "保存项目配置");
        body.append(
          el("div", { className: "form-section" }, el("div", { className: "banner-row" }, envBarText, redetectBtn)),
          implB.node, verB.node,
          el("div", { className: "form-section" },
            el("h3", null, "执行参数"),
            el("div", { className: "form-grid" },
              el("div", { className: "form-row" }, el("label", null, "每阶段默认轮次上限"), mr),
              el("div", { className: "form-row" }, el("label", null, "单轮超时（分钟）"), tmin)
            ),
            el("div", { className: "form-grid" },
              el("div", { className: "form-row" }, el("label", null, "验收测试目录 (tests_dir)"), tdir),
              el("div", { className: "form-row" }, el("label", null, "报告内联字符上限"), ilim)
            ),
            saveBtn
          )
        );
      } else if (settingsTab === "prompts") {
        const data = await api("GET", D.apiBase() + "/prompts");
        body.textContent = "";
        body.appendChild(el("div", { className: "mono-sm", style: "margin-bottom:10px" }, "提示：首条消息发出后，修改模板仅影响后续转交和阶段消息。"));
        for (const p of (data.prompts || [])) {
          const ta = el("textarea", { rows: "7", style: "width:100%;font-family:var(--font-mono);font-size:12.5px" }, p.text);
          ta.value = p.text;
          body.appendChild(el("div", { className: "form-section" },
            el("div", { className: "banner-row", style: "margin-bottom:8px" },
              el("strong", null, p.name + (p.custom ? "（已自定义）" : "（内置默认）")),
              el("div", { className: "banner-actions" },
                el("button", { className: "sm", disabled: !p.custom, onClick: async () => {
                  await api("DELETE", D.apiBase() + "/prompts/" + encodeURIComponent(p.name));
                  toast("已恢复默认"); loadSettingsView();
                } }, "恢复默认"),
                el("button", { className: "primary sm", onClick: async () => {
                  await api("PUT", D.apiBase() + "/prompts/" + encodeURIComponent(p.name), { text: ta.value });
                  toast("已保存 " + p.name); loadSettingsView();
                } }, "保存")
              )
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
          const di = el("select"); fillCliSelect(di, env, s.default_impl || installed[0] || "claude", false);
          const dv = el("select"); fillCliSelect(dv, env, s.default_verify || installed[1] || installed[0] || "codex", false);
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
          body.append(
            el("div", { className: "form-section" },
              el("div", { className: "banner-row" }, el("h3", { style: "margin:0" }, "本机已检测到的 Agent 与系统配置模型"), redetectBtn),
              detCards,
              otherHint
            ),
            el("div", { className: "form-section" },
              el("h3", null, "全局设置"),
              el("div", { className: "form-row" }, el("label", null, "允许的项目根目录（每行一个）"), rootsTa),
              el("div", { className: "form-grid" },
                el("div", { className: "form-row" }, el("label", null, "默认实施者 CLI"), di),
                el("div", { className: "form-row" }, el("label", null, "默认验证者 CLI"), dv)
              ),
              el("label", { className: "check-row" }, notif, "开启桌面系统通知"),
              el("h3", { style: "margin-top:16px" }, "额外追加模型（可选）"),
              el("div", { className: "mono-sm", style: "margin-bottom:8px" }, "系统配置与各 CLI 动态返回的模型已自动加载；此处仅用于补充未出现在本机配置中的额外模型 ID（每行一个，可留空）。"),
              ...extraNodes,
              el("button", { className: "primary", onClick: async () => {
                const roots = splitLines(rootsTa.value);
                const model_options = {};
                for (const cli of extraAgents) model_options[cli] = splitLines(mTas[cli].value);
                try { await api("PUT", "/api/settings", { roots, default_impl: di.value, default_verify: dv.value, notifications: notif.checked, model_options }); toast("全局设置已保存"); }
                catch (e) { toast(e.message); }
              } }, "保存全局设置")
            ),
            el("div", { className: "form-section" },
              el("h3", null, "服务管理"),
              el("p", { className: "mono-sm" }, "停止本地 duet Web 服务（若有正在运行的任务，将一并立即停止）。"),
              el("button", { className: "danger", onClick: async () => {
                if (!confirm("确定要停止 duet 本地服务吗？")) return;
                try { await api("POST", "/api/shutdown", {}); toast("服务正在停止…"); } catch (e) { toast(e.message); }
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

  // ──── Hash Router ────
  async function applyRoute() {
    let h = location.hash || "";
    if (!h) h = D.DEFAULT_PID ? ("#/p/" + D.DEFAULT_PID + "/run") : "#/projects";
    let view = "projects", pid = D.pid;
    const m = h.match(/^#\/p\/([^/]+)\/(plans|run|history|settings|help)$/);
    if (m) { pid = decodeURIComponent(m[1]); view = m[2]; }
    else if (h === "#/settings") { view = "settings"; }
    else if (h === "#/help") { view = "help"; }
    else { view = "projects"; }

    const pidChanged = pid !== D.pid;
    D.pid = pid;
    D.view = view;
    if (pidChanged) D.run.closeSSE();

    for (const v of ["projects", "plans", "run", "history", "settings", "help"]) $("view-" + v).hidden = v !== view;
    for (const b of document.querySelectorAll("[data-nav]")) {
      const nv = b.dataset.nav;
      b.classList.toggle("active", nv === view);
      b.disabled = !D.pid && ["plans", "run", "history"].includes(nv);
    }

    if (view === "projects") await loadProjectsView();
    else if (view === "plans") { await D.run.load(pidChanged); await loadPlansView(); }
    else if (view === "run") await D.run.load(pidChanged || !D.run.getState());
    else if (view === "history") { await D.run.load(pidChanged); await loadHistoryView(); }
    else if (view === "settings") { if (D.pid) await D.run.load(pidChanged); await loadSettingsView(); }
    else if (view === "help") { if (D.pid && pidChanged) await D.run.load(true); if (D.help) D.help.render(); }
  }

  for (const b of document.querySelectorAll("[data-nav]")) {
    b.addEventListener("click", () => {
      const nv = b.dataset.nav;
      if (nv === "projects") D.go("#/projects");
      else if (nv === "help") D.go(D.pid ? ("#/p/" + D.pid + "/help") : "#/help");
      else if (nv === "settings" && !D.pid) D.go("#/settings");
      else if (D.pid) D.go("#/p/" + D.pid + "/" + nv);
    });
  }
  $("project-name").addEventListener("click", () => D.go("#/projects"));
  window.addEventListener("hashchange", applyRoute);
  applyRoute();
})();
