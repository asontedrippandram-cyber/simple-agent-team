// Durable engine events describe work. Transient samples only describe live subprocesses.
(() => {
  "use strict";
  const D = window.Duet;
  const { $, el, CN, STATUS_TEXT, fmtClock } = D;
  const roles = ["implementer", "verifier"];
  const feed = $("activity-feed"), filter = $("activity-filter"), latest = $("feed-latest");
  const clock = new Intl.DateTimeFormat("zh-CN", {hour:"2-digit", minute:"2-digit", second:"2-digit", hourCycle:"h23"});
  const toolNames = {
    "$":"执行命令", bash:"执行命令", shell:"执行命令", read:"读取", write:"写入", edit:"编辑",
    grep:"搜索内容", glob:"查找文件", websearch:"搜索网页", webfetch:"读取网页"
  };
  let state = null, slots = {}, started = 0, calls = 0, connected = false;
  let sample = null, offset = 0, frame = 0;
  let historyBox = null, historySummary = null, historyList = null, historyCount = 0;
  let lastFailMsg = "", lastFailTs = 0;

  function isNonStreaming(start, proc) {
    return Boolean(proc && proc.streaming === false);
  }

  function setText(id, value) {
    const node = $(id);
    if (node.textContent !== value) node.textContent = value;
  }

  function task(ev) {
    if (ev.kind === "tests") return "编写测试";
    if (ev.kind === "say") return "回答追问";
    if (ev.kind === "remind") return "补充结论";
    if (ev.kind === "human") return "处理回复";
    return ev.role === "verifier" ? "验证结果" : ev.round > 1 ? "修正问题" : "实施方案";
  }

  function outcome(ev) {
    return {PASS:"验证通过", FAIL:"需修改", READY:"已就绪", BLOCKED:"受阻"}[ev.verdict || ev.status]
      || (ev.kind === "tests" ? "已提交测试报告" : "已提交报告");
  }

  function describe(ev) {
    const tool = String(ev.tool || "");
    const exit = /^exit (-?\d+)$/.exec(tool);
    const name = exit ? (exit[1] === "0" ? "命令完成" : "命令返回 " + exit[1]) : toolNames[tool.toLowerCase()] || tool || "工具调用";
    return {name, detail:String(ev.detail || ""), counted:!exit && tool !== "编排器",
      tone:exit && exit[1] === "0" ? "pass" : ""};
  }

  // Don't promote possible credentials from commands or diagnostic messages to the overview.
  function summary(text) {
    const s = String(text || "").replace(/\s+/g, " ").trim();
    return /(?:api[_-]?key|token|password|passwd|authorization|bearer|secret|private[_-]?key)\b|(?:sk-|gh[pousr]_)[\w-]{12,}/i.test(s)
      ? "可能包含敏感信息，已隐藏详情" : s.slice(0, 250);
  }

  function applyFilter() {
    const val = filter.value;
    for (const row of feed.children) {
      if (row === historyBox) continue;
      row.hidden = val !== "all" && row.dataset.role !== val;
    }
    if (historyBox && historyList) {
      let visible = 0;
      for (const row of historyList.children) {
        row.hidden = val !== "all" && row.dataset.role !== val;
        if (!row.hidden) visible++;
      }
      historyBox.hidden = visible === 0;
    }
  }

  function archiveFeedToHistory() {
    const prior = Array.from(feed.children).filter(node => node !== historyBox);
    if (!prior.length) return;
    if (!historyBox) {
      historySummary = el("summary", null);
      historyList = el("div", {className:"activity-history-list"});
      historyBox = el("details", {className:"activity-history"}, historySummary, historyList);
      feed.appendChild(historyBox);
    }
    const anchor = historyList.firstChild;
    for (const row of prior) {
      if (anchor) historyList.insertBefore(row, anchor);
      else historyList.appendChild(row);
    }
    historyCount += prior.length;
    while (historyList.children.length > 350) {
      historyList.lastElementChild.remove();
      historyCount--;
    }
    historySummary.textContent = "较早运行的记录（" + historyCount + " 条）";
    applyFilter();
  }

  function add(ev, name, detail = "", tone = "", role = ev.role) {
    const stamp = ev.ts ? new Date(ev.ts * 1000) : null;
    const row = el("div", {className:"activity-row", "data-role":role || "system", "data-tone":tone},
      el("time", {title:stamp?.toLocaleString()}, stamp ? clock.format(stamp) : "—"),
      el("span", {className:"event-role"}, CN[role] || "系统"),
      el("div", {className:"event-action"}, el("strong", null, name), detail ? el("span", null, summary(detail)) : null));
    row.hidden = filter.value !== "all" && role !== filter.value;
    const following = feed.scrollTop < 8;
    feed.prepend(row);
    const liveRows = Array.from(feed.children).filter(node => node !== historyBox);
    while (liveRows.length > 350) liveRows.pop().remove();
    if (following) feed.scrollTop = 0;
  }

  filter.addEventListener("change", () => {
    applyFilter();
    feed.scrollTop = 0;
  });
  feed.addEventListener("scroll", () => { latest.hidden = feed.scrollTop < 70; });
  latest.addEventListener("click", () => { feed.scrollTop = 0; });

  function record(ev) {
    const role = ev.role, slot = slots[role];
    switch (ev.type) {
      case "run_started":
        archiveFeedToHistory();
        slots = {};
        started = ev.ts;
        calls = 0;
        lastFailMsg = "";
        lastFailTs = 0;
        add(ev, "开始运行", ev.plan);
        break;
      case "stage_started":
        slots = {};
        add(ev, "阶段 " + ev.stage + " 开始", ev.title);
        break;
      case "stage_passed":
        add(ev, "阶段 " + ev.stage + " 通过", ev.title, "pass");
        break;
      case "turn_started":
        slots[role] = {start:ev, calls:0};
        add(ev, "开始" + task(ev), "第 " + (ev.round || 1) + " 轮 · "
          + [ev.cli, ev.model, ev.effort ? ("思考:" + ev.effort) : ""].filter(Boolean).join(" / "));
        break;
      case "config_updated": {
        const parts = [];
        for (const [r, info] of Object.entries(ev.roles || {})) {
          if (!info) continue;
          const desc = [info.cli, info.model, info.effort ? ("思考:" + info.effort) : ""].filter(Boolean).join(" / ");
          parts.push((CN[r] || r) + " → " + desc + (info.in_flight ? "（下一轮生效）" : ""));
        }
        if (parts.length) add(ev, "已调整角色配置", parts.join("；"));
        break;
      }
      case "activity": {
        const action = describe(ev);
        if (action.counted) calls++;
        if (slot && slot.start.label === ev.label) {
          slot.action = action;
          if (action.counted) slot.calls++;
        }
        add(ev, action.name, action.detail, action.tone);
        break;
      }
      case "turn_failed":
      case "turn_finished": {
        if (slot && slot.start.label === ev.label) slot.finish = ev;
        if (ev.type === "turn_failed") {
          lastFailMsg = String(ev.message || "").trim();
          lastFailTs = ev.ts || 0;
          add(ev, "本轮未完成", ev.message, "fail");
        } else {
          const files = (ev.changes || []).length;
          add(ev, outcome(ev), "耗时 " + fmtClock(ev.secs) + (files ? " · 改动 " + files + " 个文件" : ""),
            ev.verdict === "FAIL" ? "fail" : ev.verdict === "PASS" ? "pass" : "");
        }
        break;
      }
      case "handoff": add(ev, "转交" + (CN[ev.to] || ev.to), "第 " + ev.round + " 轮"); break;
      case "waiting": add(ev, "等待确认", ev.desc, "warn"); break;
      case "blocked": add(ev, "等待人工回复", "", "warn"); break;
      case "warning":
        if (slot && ev.retry) slot.retry = ev;
        add(ev, ev.retry ? "临时波动，自动重试（第 " + ev.retry + " 次）" : "提醒",
          ev.retry ? "将自动继续，无需干预" : ev.message, "warn");
        break;
      case "error": {
        const dup = Boolean(lastFailMsg) && Math.abs((ev.ts || 0) - lastFailTs) < 3
          && String(ev.message || "").includes(lastFailMsg);
        if (!dup) add(ev, "运行中断", ev.message, "fail");
        break;
      }
      case "run_finished":
        add(ev, ev.status === "error" ? "任务已暂停（可点击继续重试）" : (STATUS_TEXT[ev.status] || "运行结束"),
          "", ev.status === "done" ? "pass" : "");
        break;
      case "check_started": add(ev, "开始检查", ev.name); break;
      case "check_finished": add(ev, "检查结束", ev.name + " · 退出码 " + ev.exit_code); break;
    }
    if (!frame) frame = requestAnimationFrame(render);
  }

  function renderRole(role, now, stale) {
    const slot = slots[role], node = $("live-" + role);
    const start = slot?.start, end = slot?.finish, retry = slot?.retry;
    const proc = !stale && sample?.processes[role];
    let phase = "待命", status = "等待转交", detail = "", tone = "idle", timer = "", title = "";
    if (start) {
      timer = fmtClock((end?.ts || now) - start.ts);
      if (slot.action) detail = "最近 · " + slot.action.name + " " + summary(slot.action.detail);
      if (end) {
        const failed = end.type === "turn_failed";
        phase = failed ? "调用失败" : outcome(end);
        tone = failed || end.verdict === "FAIL" ? "fail" : "done";
        status = failed ? summary(end.message) : "本轮调用工具 " + slot.calls + " 次";
      } else {
        phase = task(start);
        tone = "active";
        if (stale) {
          status = "等待同步进程状态";
          tone = "quiet";
        } else if (retry && (!proc || proc.started_at < retry.ts)) {
          const wait = Math.ceil(retry.ts + retry.retry_delay - now);
          status = wait > 0 ? wait + " 秒后自动重试" : "等待重试进程";
          tone = "quiet";
        } else if (proc && proc.started_at >= start.ts) {
          const nonStreaming = isNonStreaming(start, proc);
          const age = Math.max(0, Math.floor(now - (proc.output_at || proc.started_at)));
          if (nonStreaming && !proc.output_at) {
            status = "进程 " + proc.pid + " · 后台执行中";
            title = "当前工具（" + (start.cli || "agy") + "）在本轮完成后一次性返回结果，超时上限 " + fmtClock(proc.timeout);
          } else {
            const recent = proc.output_at
              ? (age < 2 ? "刚刚输出" : age < 60 ? age + " 秒前输出" : age < 180 ? "执行中" : "仍在执行（" + fmtClock(age) + " 暂无新输出）")
              : (age < 180 ? "执行中" : "仍在执行（已运行 " + fmtClock(age) + "）");
            status = "进程 " + proc.pid + " · " + recent;
            title = "本次进程已输出 " + proc.lines + " 行，超时上限 " + fmtClock(proc.timeout);
            if (age >= 300) tone = "quiet";
          }
        } else if (state.lock && !state.running) {
          status = "外部运行 · 仅同步事件";
          tone = "idle";
        } else {
          const delayed = sample.ts > start.ts + 15;
          tone = "idle";
          status = delayed ? "正在准备执行环境…" : "正在启动…";
        }
        if (!detail) detail = isNonStreaming(start, proc) ? "整轮结束后汇总输出（期间不逐条推送进度）" : "等待首条动态…";
      }
    }
    node.dataset.state = tone;
    setText("phase-" + role, phase);
    setText("timer-" + role, timer);
    setText("process-" + role, status);
    $("process-" + role).title = title || status;
    setText("action-" + role, detail);
    $("action-" + role).title = detail;
  }

  function render() {
    frame = 0;
    const panel = $("run-monitor");
    panel.hidden = state?.status !== "running";
    if (panel.hidden) return;
    const now = Date.now() / 1000 + offset;
    const stale = !connected || !sample || now - sample.ts > 8;
    const active = roles.filter(r => slots[r] && !slots[r].finish);
    const phase = !connected ? "正在连接" : stale ? "正在同步状态" : active.length === 2 ? "双角色并行"
      : active.length ? CN[active[0]] + "执行中" : state.pending?.role ? "等待转交" : "准备下一步";
    const allNonStreaming = active.length > 0
      && active.every(r => isNonStreaming(slots[r]?.start, !stale && sample?.processes?.[r]));
    const curStage = Number(state.stage || 1);
    let activeRound = 0;
    for (const r of roles) {
      const sl = slots[r];
      if (sl && sl.start && !sl.finish && sl.start.kind !== "say") {
        const stg = Number(sl.start.stage || curStage);
        if (stg === curStage) activeRound = Math.max(activeRound, Number(sl.start.round || 1));
      }
    }
    const dispRound = activeRound || Number(state.round || 1);
    setText("monitor-phase", phase);
    setText("monitor-elapsed", started ? "本次 " + fmtClock(now - started) : "");
    setText("monitor-round", "第 " + dispRound + " 轮");
    setText("monitor-count", (calls === 0 && allNonStreaming) ? "后台执行中" : "工具调用 " + calls + " 次");
    for (const role of roles) renderRole(role, now, stale);
  }

  function reset() {
    slots = {};
    started = calls = offset = 0;
    state = sample = null;
    connected = false;
    historyBox = historySummary = historyList = null;
    historyCount = 0;
    lastFailMsg = "";
    lastFailTs = 0;
    feed.textContent = "";
    filter.value = "all";
    latest.hidden = true;
    for (const role of roles) renderRole(role, 0, true);
    for (const id of ["monitor-phase", "monitor-count", "monitor-elapsed", "monitor-round"]) setText(id, "");
    render();
  }
  setInterval(() => { if (state?.status === "running") render(); }, 1000);
  D.monitor = {
    reset, record,
    update(next) { state = next; render(); },
    connection(open) { connected = open; sample = null; render(); },
    sample(data) { sample = data; offset = data.ts - Date.now() / 1000; render(); }
  };
})();
