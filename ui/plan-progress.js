// Overlay execution evidence on the preview. Never rewrite the Markdown or its frozen task copy.
(() => {
  "use strict";
  const D = window.Duet, { $, el } = D;
  const preview = $("plan-preview"), summary = $("plan-progress"), jump = $("progress-current");
  const active = new Map(), results = new Map();
  const descriptions = {done:"已完成", active:"正在执行", submitted:"待验收", rework:"待修正", held:"已暂停", todo:"待执行"};
  let index, name, focus = null, frame = 0, follow = true;
  const rows = new Map(), labels = new Map();

  function refresh() {
    if (!frame) frame = requestAnimationFrame(render);
  }

  function record(ev) {
    if (ev.kind === "say") return;
    const slot = active.get(ev.role);
    switch (ev.type) {
      case "run_started":
      case "stage_started":
      case "waiting":
      case "blocked":
      case "run_finished":
      case "stopped":
      case "error":
        active.clear();
        break;
      case "turn_started":
        active.set(ev.role, {label:ev.label, kind:ev.kind, stage:ev.stage || 1});
        break;
      case "plan_focus":
        if (slot && slot.label === ev.label) slot.line = ev.line;
        break;
      case "activity":
        if (!slot || slot.line || !ev.detail || !/^(?:edit|write|read|multiedit)$/i.test(ev.tool)) return;
        slot.path = ev.detail;
        break;
      case "turn_failed":
        active.delete(ev.role);
        break;
      case "turn_finished": {
        active.delete(ev.role);
        if (ev.kind === "tests") break;
        const result = ev.plan_progress || {};
        const stage = ev.stage || 1;
        for (const line of result.done || []) {
          const prev = results.get(line);
          if (ev.role === "verifier") {
            results.set(line, {stage, state:"done"});
          } else if (!(prev && prev.stage === stage && prev.state === "done")) {
            results.set(line, {stage, state:"submitted"});
          }
        }
        for (const line of result.reopen || []) results.set(line, {stage, state:"rework"});
        break;
      }
      default: return;
    }
    refresh();
  }

  function reset() {
    active.clear();
    results.clear();
    focus = null;
    follow = true;
    refresh();
  }

  // An already running service still serves updated UI files. Use its stage log
  // and the displayed checklist until it can be restarted between tasks.
  function previewIndex() {
    const headings = [], items = [];
    let section = "", stage = 0;
    for (const [line, node] of rows) {
      const text = labels.get(line).trim();
      if (node.tagName === "H2" && /^(阶段|stage|phase)\s*\d+/i.test(text)) {
        stage = headings.push(line);
        section = "work";
      } else if (node.tagName !== "LI") {
        if (node.tagName === "H2") stage = 0;
        if (/^已完成$/.test(text)) section = "done";
        else if (/^(验收|验证|测试|tests?\b|checks?\b)/i.test(text)) section = "check";
        else section = /^(下一步|实施计划|待办|任务|tasks?\b)/i.test(text) ? "work" : "";
      } else {
        const box = node.querySelector(":scope > .md-check");
        if (!box && !section) continue;
        const checked = box ? box.textContent.includes("☑") : section === "done";
        items.push({line, stage, checked, kind:section === "check" ? "check" : "work"});
      }
    }
    if (headings.length < 2) for (const item of items) item.stage = 1;
    return {headings, items};
  }

  function bind(planName, next) {
    name = planName;
    rows.clear();
    labels.clear();
    for (const node of preview.querySelectorAll("[data-line]")) {
      const line = Number(node.dataset.line);
      rows.set(line, node);
      // Use the original text, without markers added later or the GFM checkbox.
      labels.set(line, node.textContent.replace(/^[☑☐]\s*/, ""));
    }
    index = next || (name ? previewIndex() : null);
    focus = null;
    follow = true;
    refresh();
  }

  function mark(node, state, caption = "", source = "") {
    if (!node || (node.dataset.progress === state && node.dataset.caption === caption && node.title === source)) return;
    node.dataset.progress = state;
    node.dataset.caption = caption;
    node.title = source;
    let marker = node.querySelector(":scope > .progress-mark");
    if (!marker) {
      marker = el("span", {className:"progress-mark"});
      node.prepend(marker);
    }
    marker.setAttribute("aria-label", caption || descriptions[state]);
  }

  function clearMarks() {
    for (const node of preview.querySelectorAll("[data-progress]")) {
      delete node.dataset.progress;
      delete node.dataset.caption;
      node.removeAttribute("title");
      node.querySelector(":scope > .progress-mark")?.remove();
    }
    focus = null;
  }

  // Move only the document pane, keeping the activity stream and the surrounding page still.
  function locate(force) {
    if (!focus || !preview.clientHeight) return;
    const box = preview.getBoundingClientRect(), target = focus.getBoundingClientRect();
    // Keep both roles visible when the parallel work and verification rows fit together.
    let bottom = target.bottom;
    for (const row of preview.querySelectorAll('li[data-progress="active"]')) {
      const end = row.getBoundingClientRect().bottom;
      if (end - target.top < box.height - 14) bottom = Math.max(bottom, end);
    }
    if (!force && target.top >= box.top && bottom <= box.bottom) return;
    const space = Math.max(0, box.height - (bottom - target.top) - 8);
    preview.scrollTop += target.top - box.top - Math.min(76, box.height / 4, space);
  }
  if (window.ResizeObserver) {
    new ResizeObserver(() => { if (follow) locate(false); }).observe(preview);
  }
  jump.addEventListener("click", () => { follow = true; locate(true); });
  function pauseFollow() { follow = false; }
  for (const event of ["wheel", "touchmove", "pointerdown", "keydown"]) {
    preview.addEventListener(event, pauseFollow, {passive:true});
  }

  function currentItems(items, stage, state) {
    const current = new Map();
    const candidates = items.filter(i => i.stage === stage && !i.checked && results.get(i.line)?.state !== "done");
    for (const [role, turn] of active) {
      if (turn.stage !== stage || turn.kind === "remind") continue;
      const coding = role === "implementer", testing = turn.kind === "tests";
      const label = coding ? "实施中" : testing ? "编写测试" : "验证中";
      let item = candidates.find(i => i.line === turn.line);
      const group = candidates.filter(i => i.kind === (coding ? "work" : "check"));
      if (!item && turn.path) {
        // Match one entire named file, never a shared directory or a loose keyword.
        const file = turn.path.startsWith(state.workdir + "/") ? turn.path.slice(state.workdir.length + 1) : turn.path;
        const matches = group.filter(i => file && labels.get(i.line)?.split(/[\s，。；：、"'()（）]+/).includes(file));
        if (matches.length === 1) item = matches[0];
      }
      if (!item && group.length === 1) item = group[0];
      if (item) current.set(item.line, label);
    }
    return current;
  }

  function render() {
    frame = 0;
    const st = D.run.getState();
    const task = Boolean(st?.plan && st.project_id === D.pid && st.plan === st.workdir + "/" + name);
    const compatible = task && (index?.revision ? st.plan_revision === index.revision : st.plan_edited === false);
    const editing = $("plan-panel").classList.contains("editing") || !$("plan-dirty-badge").hidden;
    if (!index || !name || editing) {
      summary.hidden = true;
      clearMarks();
      return;
    }
    const mismatch = task && !compatible;
    $("progress-bar").hidden = mismatch;
    $("progress-percent").hidden = mismatch;
    if (mismatch) {
      clearMarks();
      summary.hidden = false;
      jump.hidden = true;
      $("progress-total").textContent = "方案已修改，当前任务使用启动时的版本";
      $("progress-stage").textContent = "";
      return;
    }
    const headings = index.headings.map(line => rows.get(line));
    const stages = Math.max(1, headings.length);
    const items = stages > 1 ? index.items.filter(i => i.stage > 0 || i.checked) : index.items;
    const stage = compatible ? st.stage || 1 : 0;
    const status = compatible ? st.status : "idle";
    const passed = new Set(compatible ? (st.stage_log || []).map(entry => Number(entry.stage)) : []);
    if (status === "done") for (let i = 1; i <= stages; i++) passed.add(i);
    const running = status === "running" && !passed.has(stage);
    const current = running ? currentItems(items, stage, st) : new Map();
    let completed = 0, firstActive = null;
    for (const item of items) {
      const row = rows.get(item.line);
      const result = compatible && results.get(item.line);
      const reported = result?.stage === item.stage ? result.state : "";
      if (item.checked || passed.has(item.stage) || status === "done" || reported === "done") {
        completed++;
        mark(row, "done", "", item.checked ? "原方案已勾选或列为已完成" : "验证者已通过");
      } else if (current.has(item.line)) {
        mark(row, "active", current.get(item.line));
        if (!firstActive) firstActive = row;
      } else if (reported === "submitted") {
        mark(row, "submitted", "待验收", "实施者已报告完成，等待独立验证");
      } else if (reported === "rework") {
        mark(row, "rework", "待修正");
      } else mark(row, "todo");
    }
    if (!headings.length && compatible) {
      const next = Array.from(preview.querySelectorAll("h2")).find(h => /^下一步/.test(h.textContent.trim()));
      headings.push(next || preview.querySelector("h1,h2,p"));
    }
    const held = {waiting:"等待确认", blocked:"受阻", stopped:"已停止", error:"出错", max_rounds:"达到上限"};
    for (const [i, heading] of headings.entries()) {
      const n = i + 1;
      if (passed.has(n)) mark(heading, "done", "已通过");
      else if (n === stage && running) mark(heading, "active", "进行中");
      else if (n === stage && held[status]) mark(heading, "held", held[status]);
      else mark(heading, "todo");
    }

    // Prefer item counts when each stage has a checklist. Otherwise the verified stages are the unit.
    const countItems = items.length && (stages === 1 || headings.every((_, i) => items.some(x => x.stage === i + 1)));
    const total = countItems ? items.length : stages;
    const done = countItems ? completed : passed.size;
    const percent = Math.floor(100 * done / total);
    summary.hidden = !compatible && !items.length && stages === 1;
    $("progress-total").textContent = "已完成 " + done + " / " + total + (countItems ? " 项" : " 阶段");
    const stageSummary = countItems && stages > 1 ? "已通过 " + passed.size + " / " + stages + " 阶段" : "";
    $("progress-stage").textContent = running && !headings[stage - 1] && !firstActive ? "进行中" : stageSummary;
    $("progress-percent").textContent = percent + "%";
    $("progress-bar").value = percent;
    summary.dataset.complete = String(status === "done");
    const target = running ? firstActive || headings[stage - 1] : null;
    jump.hidden = !target;
    focus = target;
    if (follow && focus) locate(false);
  }

  D.planProgress = {bind, refresh, record, reset, pauseFollow};
})();
