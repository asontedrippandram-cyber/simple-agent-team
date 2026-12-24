// Unified role editor component reused across #roles-dialog, #start-dialog, and Project Settings.
(() => {
  "use strict";
  const D = window.Duet;
  const { el, CN } = D;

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

  const PRESET_LABELS = {
    standard: "标准权限",
    full: "完全放开",
    custom: "自定义参数",
  };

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
    let txt = parts.length
      ? ("本机已检测到 " + parts.length + " 个 Agent：" + parts.join(" · "))
      : "未在 PATH 检测到已安装的受支持 Agent";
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
      selEl.appendChild(el("option", { value: "" }, "跟随默认（当前 CLI 不可单独调）"));
      selEl.value = "";
      selEl.onchange = null;
      return;
    }
    selEl.disabled = false;
    selEl.appendChild(el("option", { value: "" }, defEff ? ("跟随默认 (" + defEff + ")") : "跟随默认"));
    const seen = new Set();
    for (const lv of levels) {
      if (!lv || seen.has(lv)) continue;
      seen.add(lv);
      selEl.appendChild(el("option", { value: lv }, EFFORT_LABELS[lv] || lv));
    }
    if (cur && !seen.has(cur)) {
      selEl.appendChild(el("option", { value: cur }, EFFORT_LABELS[cur] || cur));
    }
    selEl.value = cur;
    selEl.onchange = () => { if (onChange) onChange(); };
  }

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

  function parseEnvText(txt) {
    const out = {};
    for (const raw of (txt || "").split("\n")) {
      const ln = raw.trim();
      if (!ln || ln.startsWith("#")) continue;
      const eq = ln.indexOf("=");
      if (eq > 0) out[ln.slice(0, eq).trim()] = ln.slice(eq + 1).trim();
    }
    return out;
  }

  function formatRoleSummary(role, spec) {
    const label = role === "implementer" ? "实施" : "验证";
    const parts = [spec.cli || "—", spec.model || "默认模型"];
    if (spec.effort) parts.push("思考:" + spec.effort);
    parts.push(PRESET_LABELS[spec.permission_preset || "standard"] || "标准权限");
    return label + " " + parts.join(" · ");
  }

  function formatPairSummary(implVal, verVal) {
    return formatRoleSummary("implementer", implVal) + " ⟷ " + formatRoleSummary("verifier", verVal);
  }

  function updatePairWarnings(sameWarnEl, permWarnEl, env, implVal, verVal) {
    if (sameWarnEl) {
      const same = Boolean(implVal.cli && implVal.cli === verVal.cli && (implVal.model || "") === (verVal.model || ""));
      sameWarnEl.textContent = "实施者与验证者使用了相同的 CLI 和模型，建议搭配不同模型以降低偏差相关性。";
      sameWarnEl.hidden = !same;
    }
    if (permWarnEl) {
      const fullRoles = [];
      if (isFullPermissionEffective(env, implVal.cli, implVal.permission_preset || "standard")) {
        fullRoles.push("实施者 (" + implVal.cli + ")");
      }
      if (isFullPermissionEffective(env, verVal.cli, verVal.permission_preset || "standard")) {
        fullRoles.push("验证者 (" + verVal.cli + ")");
      }
      if (fullRoles.length) {
        permWarnEl.textContent = "⚠ " + fullRoles.join("、") + " 将以完全放开权限运行（不经审批直接执行命令与修改文件），建议仅在独立 git 仓库中使用。";
        permWarnEl.hidden = false;
      } else {
        permWarnEl.hidden = true;
      }
    }
  }

  function mount(container, opts) {
    const role = opts.role === "verifier" ? "verifier" : "implementer";
    let env = opts.env || {};
    const val = opts.value || {};
    const advanced = Boolean(opts.advanced);
    const onChange = typeof opts.onChange === "function" ? opts.onChange : null;

    container.textContent = "";
    const badgeEl = el("span", { className: "mono-sm" }, opts.badgeText || "");
    const cliSel = el("select", { "aria-label": CN[role] + " Agent (CLI)" });
    const modelSel = el("select", { "aria-label": CN[role] + " 模型" });
    const modelCustom = el("input", { type: "text", placeholder: "输入自定义模型 ID", hidden: true, style: "margin-top:6px" });
    const effortSel = el("select", { "aria-label": CN[role] + " 思考等级" });
    const presetSel = el("select", { "aria-label": CN[role] + " 权限档位" },
      el("option", { value: "standard" }, "标准（推荐）"),
      el("option", { value: "full" }, "完全放开"),
      el("option", { value: "custom" }, "自定义参数")
    );
    presetSel.value = val.permission_preset || "standard";
    const presetHint = el("div", { className: "mono-sm role-hint" });
    const argsInp = el("input", {
      type: "text",
      value: formatCliArgs(val.args),
      placeholder: "自定义参数（支持引号包裹含空格参数，留空表示不传额外权限参数）",
      style: "margin-top:4px",
    });
    const roleHint = el("div", { className: "mono-sm role-hint", hidden: !opts.hintText }, opts.hintText || "");

    let binInp = null, envTa = null;

    const notify = () => { if (onChange) onChange(apiObj.getValue()); };

    const syncEffort = (keep) => {
      const m = readModelPicker(modelSel, modelCustom);
      const cur = keep !== undefined ? keep : (effortSel.value || "");
      bindEffortPicker(effortSel, env, cliSel.value, m, cur, notify);
    };
    const syncPresetUI = () => {
      argsInp.hidden = presetSel.value !== "custom";
      presetHint.textContent = presetHintText(env, cliSel.value, presetSel.value);
    };

    fillCliSelect(cliSel, env, val.cli || (role === "implementer" ? "claude" : "codex"), advanced);
    bindModelPicker(modelSel, modelCustom, env, cliSel.value, val.model || "", () => { syncEffort(); notify(); });
    syncEffort(val.effort || "");
    syncPresetUI();

    cliSel.onchange = () => {
      bindModelPicker(modelSel, modelCustom, env, cliSel.value, "", () => { syncEffort(); notify(); });
      syncEffort("");
      syncPresetUI();
      notify();
    };
    presetSel.onchange = () => { syncPresetUI(); notify(); };
    argsInp.oninput = notify;

    const card = el("div", { className: "role-card", "data-role": role },
      el("div", { className: "role-card-head" }, el("strong", null, CN[role]), badgeEl),
      el("div", { className: "form-row" }, el("label", null, "Agent (CLI)"), cliSel),
      el("div", { className: "form-row" }, el("label", null, "模型"), modelSel, modelCustom),
      el("div", { className: "form-row" }, el("label", null, "思考等级"), effortSel),
      el("div", { className: "form-row" }, el("label", null, "权限档位"), presetSel, presetHint, argsInp),
      roleHint
    );

    if (advanced) {
      binInp = el("input", { type: "text", value: val.bin || "", placeholder: "留空使用 PATH 中的默认 CLI" });
      binInp.oninput = notify;
      envTa = el("textarea", {
        rows: "2",
        style: "width:100%;font-family:var(--font-mono);font-size:12px",
        placeholder: "可选，每行 KEY=VALUE（如代理路由环境变量）",
      });
      const curEnv = val.env || {};
      envTa.value = Object.entries(curEnv).map(([k, v]) => k + "=" + (v === "__DUET_SECRET__" ? "••••••••" : v)).join("\n");
      envTa.oninput = notify;
      const envHint = Object.values(curEnv).some((v) => v === "__DUET_SECRET__")
        ? el("div", { className: "mono-sm" }, "显示为 •••••••• 的是已保存的密钥：保持不动即保留原值，输入新值即覆盖。")
        : null;
      card.append(
        el("div", { className: "form-row" }, el("label", null, "可执行文件路径 (bin)"), binInp),
        el("div", { className: "form-row" }, el("label", null, "环境变量覆写（可选）"), envTa, envHint)
      );
    }

    container.appendChild(card);

    const apiObj = {
      getValue() {
        const obj = {
          cli: cliSel.value,
          model: readModelPicker(modelSel, modelCustom),
          effort: effortSel.value.trim(),
          permission_preset: presetSel.value,
        };
        if (presetSel.value === "custom") obj.args = parseCliArgs(argsInp.value);
        if (advanced) {
          obj.bin = binInp ? binInp.value.trim() : "";
          obj.env = envTa ? parseEnvText(envTa.value) : {};
        }
        return obj;
      },
      setEnv(nextEnv) {
        const cur = apiObj.getValue();
        env = nextEnv || {};
        fillCliSelect(cliSel, env, cur.cli, advanced);
        bindModelPicker(modelSel, modelCustom, env, cliSel.value, cur.model, () => { syncEffort(); notify(); });
        syncEffort(cur.effort);
        syncPresetUI();
        notify();
      },
      setBadge(txt) { badgeEl.textContent = txt || ""; },
      setHint(txt) { roleHint.textContent = txt || ""; roleHint.hidden = !txt; },
      focusModel() { modelSel.focus(); },
      isFullPermission() { return isFullPermissionEffective(env, cliSel.value, presetSel.value); },
    };
    return apiObj;
  }

  D.RoleEditor = {
    mount,
    detectedAgents,
    envSummaryText,
    fillCliSelect,
    bindModelPicker,
    readModelPicker,
    bindEffortPicker,
    presetHintText,
    isFullPermissionEffective,
    parseCliArgs,
    formatCliArgs,
    formatRoleSummary,
    formatPairSummary,
    updatePairWarnings,
  };
})();
