// Read-only live CLI console window: streams real-time AI output, thinking, and tool calls via SSE.
(() => {
  "use strict";
  const D = window.Duet;
  const { $, el, setMarkdown, CN, fmtK, fmtHit, fmtClock } = D;

  const dlg = $("live-console-dialog");
  if (!dlg) return;

  const body = $("lc-body");
  const titleNode = $("lc-title");
  const titleSub = $("lc-sub");
  const statusDot = $("lc-status-dot");
  const statusLabel = $("lc-status-text");
  const timerNode = $("lc-timer");
  const countNode = $("lc-count");
  const jumpBtn = $("lc-jump-bottom");
  const expandBtn = $("lc-toggle-tools");
  const logBtn = $("lc-open-log");
  const closeBtn = $("lc-close");
  const roleBtns = Array.from(dlg.querySelectorAll("[data-lc-role]"));

  const TOOL_LABELS = {
    run_command: "执行命令",
    bash: "执行命令",
    shell: "执行命令",
    "$": "执行命令",
    read_file: "读取文件",
    view_file: "读取文件",
    read: "读取文件",
    write_file: "写入文件",
    write_to_file: "写入文件",
    write: "写入文件",
    edit_file: "编辑文件",
    replace_file_content: "编辑文件",
    multi_replace_file_content: "批量编辑",
    edit: "编辑文件",
    grep_search: "搜索内容",
    grep: "搜索内容",
    find_by_name: "查找文件",
    glob: "查找文件",
    list_dir: "列出目录",
    search_web: "搜索网页",
    invoke_subagent: "调用子代理",
    schedule: "设置定时等待",
  };

  let curRole = "implementer";
  let stream = null;
  let meta = null;
  let follow = true;
  let expandTools = false;
  let toolCount = 0;
  let hasStreamedText = false;
  let timerId = 0;
  let rafId = 0;
  let localSeq = 0;
  let segmentGen = 0;

  // Map by item.id for live delta accumulation & pairing tool_start -> tool_end
  const textBlocks = new Map();     // id -> { node, raw, dirty }
  const thinkBlocks = new Map();    // id -> { details, pre, raw }
  const toolBlocks = new Map();     // id -> { details, icon, dur, outWrap, paramsText }
  let activeTextId = null;

  function friendlyTool(name) {
    const raw = String(name || "tool");
    const low = raw.toLowerCase();
    if (TOOL_LABELS[low]) return TOOL_LABELS[low];
    if (low.startsWith("mcp_")) return raw.replace(/^mcp_[^_]+_/, "MCP · ");
    return raw;
  }

  function isNearBottom() {
    return body.scrollHeight - body.scrollTop - body.clientHeight < 48;
  }

  function scrollToBottom(force) {
    if (!force && !follow) return;
    body.scrollTop = body.scrollHeight;
    jumpBtn.hidden = true;
  }

  function flushMarkdown() {
    rafId = 0;
    for (const blk of textBlocks.values()) {
      if (!blk.dirty) continue;
      blk.dirty = false;
      setMarkdown(blk.node, blk.raw);
    }
    scrollToBottom(false);
  }

  function scheduleMarkdown() {
    if (!rafId) rafId = requestAnimationFrame(flushMarkdown);
  }

  function clearStreamingCursor() {
    if (activeTextId && textBlocks.has(activeTextId)) {
      textBlocks.get(activeTextId).node.classList.remove("streaming");
    }
    activeTextId = null;
  }

  function clearConsole() {
    body.textContent = "";
    textBlocks.clear();
    thinkBlocks.clear();
    toolBlocks.clear();
    activeTextId = null;
    toolCount = 0;
    hasStreamedText = false;
    localSeq = 0;
    segmentGen = 0;
    countNode.textContent = "";
    jumpBtn.hidden = true;
  }

  function removeEmptyState() {
    const empty = body.querySelector(".lc-empty");
    if (empty) empty.remove();
  }

  function showEmptyState(msg) {
    if (body.children.length) return;
    body.appendChild(el("div", { className: "lc-empty" }, msg));
  }

  function updateHeader() {
    for (const btn of roleBtns) {
      const active = btn.dataset.lcRole === curRole;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    }
    const active = Boolean(meta && meta.active);
    const replayed = Boolean(meta && meta.replayed);
    const finished = Boolean(meta && meta.finished_at);
    const failed = Boolean(finished && meta.ok === false);
    if (titleNode) titleNode.textContent = (CN[curRole] || curRole) + "实况";
    statusDot.dataset.state = active ? "live" : (failed ? "error" : ((finished || replayed) ? "replay" : "idle"));
    statusLabel.textContent = active
      ? "回显中"
      : (finished ? (failed ? "本轮已中止/出错" : "本轮已结束") : (replayed ? "最近一轮回放" : "等待开始"));
    const parts = [];
    if (meta?.label) parts.push(meta.label);
    if (meta?.cli) parts.push(meta.cli);
    if (meta?.model) parts.push(meta.model);
    if (meta?.effort) parts.push("思考:" + meta.effort);
    if (meta?.pid && active) parts.push("PID " + meta.pid);
    titleSub.textContent = parts.join(" · ") || (CN[curRole] || curRole);
    updateTimer();
  }

  function updateTimer() {
    if (meta && meta.active && meta.started_at) {
      const secs = Math.max(0, Date.now() / 1000 - meta.started_at);
      timerNode.textContent = fmtClock(secs);
    } else if (meta && meta.started_at && meta.finished_at) {
      timerNode.textContent = fmtClock(Math.max(0, meta.finished_at - meta.started_at));
    } else {
      timerNode.textContent = "";
    }
  }

  function updateCounts() {
    countNode.textContent = toolCount ? ("已调用工具 " + toolCount + " 次") : "";
  }

  function appendItem(it) {
    if (!it || !it.kind) return;
    removeEmptyState();
    const kind = it.kind;

    if (kind === "header") {
      clearStreamingCursor();
      body.appendChild(el("div", { className: "lc-divider" },
        el("span", null, [it.title, it.detail].filter(Boolean).join(" · "))));
      scrollToBottom(false);
      return;
    }

    if (kind === "prompt") {
      const det = el("details", { className: "lc-prompt" },
        el("summary", null, "› " + (it.title || "本轮指令") + "（点击展开）"),
        el("pre", { className: "lc-pre" }, it.text || "")
      );
      body.appendChild(det);
      scrollToBottom(false);
      return;
    }

    if (kind === "status") {
      body.appendChild(el("div", { className: "lc-status-line" }, "• " + (it.text || "")));
      scrollToBottom(false);
      return;
    }

    if (kind === "thinking" || kind === "thinking_delta") {
      const id = kind === "thinking_delta"
        ? (segmentGen + ":" + (it.id || ("think-" + (++localSeq))))
        : (it.id ? (segmentGen + ":" + it.id) : ("think-" + (++localSeq)));
      let blk = thinkBlocks.get(id);
      if (!blk) {
        const pre = el("pre", { className: "lc-think-body" }, "");
        const details = el("details", { className: "lc-thinking" },
          el("summary", null, "💭 思考过程"),
          pre
        );
        body.appendChild(details);
        blk = { details, pre, raw: "" };
        thinkBlocks.set(id, blk);
      }
      blk.raw = kind === "thinking_delta" ? (blk.raw + (it.text || "")) : (it.text || "");
      blk.pre.textContent = blk.raw;
      scrollToBottom(false);
      return;
    }

    if (kind === "text" || kind === "text_delta") {
      const txt = it.text || "";
      if (!txt) return;
      hasStreamedText = true;
      const id = kind === "text_delta"
        ? (segmentGen + ":" + (it.id || ("text-" + (++localSeq))))
        : (it.id && it.id !== "gm-msg" ? (segmentGen + ":" + it.id) : ("text-" + (++localSeq)));
      let blk = textBlocks.get(id);
      if (!blk) {
        clearStreamingCursor();
        const node = el("div", { className: "lc-text md-body" + (kind === "text_delta" ? " streaming" : "") });
        body.appendChild(node);
        blk = { node, raw: "", dirty: false };
        textBlocks.set(id, blk);
        if (kind === "text_delta") activeTextId = id;
      }
      blk.raw = kind === "text_delta" ? (blk.raw + txt) : txt;
      blk.dirty = true;
      scheduleMarkdown();
      return;
    }

    if (kind === "tool_start") {
      clearStreamingCursor();
      segmentGen++;
      toolCount++;
      updateCounts();
      const id = it.id || ("tool-" + (it.seq || toolCount));
      const icon = el("span", { className: "lc-tool-icon running" }, "●");
      const dur = el("span", { className: "lc-tool-dur" }, "执行中…");
      const outWrap = el("div", { className: "lc-tool-content" });
      if (it.text) {
        outWrap.appendChild(el("div", { className: "lc-tool-sec" },
          el("span", { className: "lc-tool-sec-lbl" }, "参数"),
          el("pre", { className: "lc-pre" }, it.text)
        ));
      }
      const details = el("details", { className: "lc-tool" },
        el("summary", null,
          icon,
          el("strong", { className: "lc-tool-name" }, friendlyTool(it.title)),
          it.detail ? el("span", { className: "lc-tool-detail" }, it.detail) : null,
          dur
        ),
        outWrap
      );
      if (expandTools) details.open = true;
      body.appendChild(details);
      toolBlocks.set(id, { details, icon, dur, outWrap });
      scrollToBottom(false);
      return;
    }

    if (kind === "tool_end") {
      clearStreamingCursor();
      segmentGen++;
      const id = it.id || "";
      let blk = id ? toolBlocks.get(id) : null;
      const ok = it.ok !== false;
      const durText = typeof it.duration === "number" ? (it.duration.toFixed(1) + "s") : (ok ? "完成" : "返回非零");
      if (!blk) {
        toolCount++;
        updateCounts();
        const icon = el("span", { className: "lc-tool-icon " + (ok ? "ok" : "warn") }, ok ? "✓" : "!");
        const dur = el("span", { className: "lc-tool-dur" }, durText);
        const outWrap = el("div", { className: "lc-tool-content" });
        const details = el("details", { className: "lc-tool" },
          el("summary", null,
            icon,
            el("strong", { className: "lc-tool-name" }, friendlyTool(it.title || "工具")),
            it.detail ? el("span", { className: "lc-tool-detail" }, it.detail) : null,
            dur
          ),
          outWrap
        );
        if (expandTools) details.open = true;
        body.appendChild(details);
        blk = { details, icon, dur, outWrap };
        if (id) toolBlocks.set(id, blk);
      } else {
        blk.icon.className = "lc-tool-icon " + (ok ? "ok" : "warn");
        blk.icon.textContent = ok ? "✓" : "!";
        blk.dur.textContent = durText;
      }
      if (it.text) {
        blk.outWrap.appendChild(el("div", { className: "lc-tool-sec" },
          el("span", { className: "lc-tool-sec-lbl" }, "输出"),
          el("pre", { className: "lc-pre" }, it.text)
        ));
      }
      scrollToBottom(false);
      return;
    }

    if (kind === "stderr") {
      clearStreamingCursor();
      body.appendChild(el("div", { className: "lc-stderr" },
        el("span", { className: "lc-stderr-tag" }, "stderr"),
        el("pre", { className: "lc-pre" }, it.text || "")
      ));
      scrollToBottom(false);
      return;
    }

    if (kind === "result") {
      clearStreamingCursor();
      if (it.text && !hasStreamedText) {
        const node = el("div", { className: "lc-text md-body" });
        setMarkdown(node, it.text);
        body.appendChild(node);
        hasStreamedText = true;
      }
      const parts = ["本轮已完成"];
      if (typeof it.duration === "number" && it.duration > 0) parts.push("耗时 " + fmtClock(it.duration));
      if (it.usage && it.usage.in) {
        parts.push("输入 " + fmtK(it.usage.in) + "（缓存 " + fmtHit(it.usage) + "）· 输出 " + fmtK(it.usage.out || 0));
      }
      body.appendChild(el("div", { className: "lc-result" }, "✔ " + parts.join(" · ")));
      scrollToBottom(false);
      return;
    }

    if (kind === "error") {
      clearStreamingCursor();
      body.appendChild(el("div", { className: "lc-error" }, "✖ " + (it.text || "执行异常")));
      scrollToBottom(false);
    }
  }

  function disconnect() {
    if (stream) {
      stream.close();
      stream = null;
    }
    if (timerId) {
      clearInterval(timerId);
      timerId = 0;
    }
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
  }

  function connect(role) {
    disconnect();
    curRole = role === "verifier" ? "verifier" : "implementer";
    meta = { role: curRole, active: false };
    follow = true;
    clearConsole();
    updateHeader();
    showEmptyState("正在连接" + (CN[curRole] || curRole) + "实况流…");

    if (!D.pid && !D.DEFAULT_PID) return;
    if (typeof EventSource === "undefined") {
      showEmptyState("当前浏览器不支持实时流推送。");
      return;
    }
    const url = D.apiBase() + "/stream?role=" + encodeURIComponent(curRole) + "&token=" + encodeURIComponent(D.TOKEN);
    const es = stream = new EventSource(url);
    es.addEventListener("meta", (e) => {
      if (es !== stream || !e.data) return;
      try {
        const next = JSON.parse(e.data);
        const newTurn = Boolean(next.active && meta && next.label && next.label !== meta.label);
        meta = next;
        if (newTurn) clearConsole();
        updateHeader();
        if (!body.children.length) {
          showEmptyState(meta.active
            ? "进程已启动，正在等待 AI 输出首条回显…"
            : (CN[curRole] || curRole) + "当前暂无运行中的回显记录。");
        }
        if (!meta.active) clearStreamingCursor();
      } catch (_) {}
    });
    es.addEventListener("item", (e) => {
      if (es !== stream || !e.data) return;
      try { appendItem(JSON.parse(e.data)); } catch (_) {}
    });
    es.addEventListener("reset", () => {
      if (es !== stream) return;
      clearConsole();
      showEmptyState("任务已归档，等待新建任务开始…");
    });
    es.onerror = () => {
      if (es !== stream) return;
      statusDot.dataset.state = "idle";
      statusLabel.textContent = "连接重连中…";
    };
    timerId = setInterval(updateTimer, 1000);
  }

  function open(role) {
    if (!D.pid && !D.DEFAULT_PID) return;
    const target = role === "verifier" ? "verifier" : "implementer";
    if (!dlg.open) dlg.showModal();
    connect(target);
  }

  function close() {
    disconnect();
    if (dlg.open) dlg.close();
  }

  body.addEventListener("scroll", () => {
    const near = isNearBottom();
    follow = near;
    jumpBtn.hidden = near;
  });
  jumpBtn.addEventListener("click", () => {
    follow = true;
    scrollToBottom(true);
  });
  expandBtn.addEventListener("click", () => {
    expandTools = !expandTools;
    expandBtn.textContent = expandTools ? "折叠工具详情" : "展开工具详情";
    for (const blk of toolBlocks.values()) blk.details.open = expandTools;
  });
  logBtn.addEventListener("click", () => {
    const r = curRole;
    close();
    if (D.run && D.run.openDrawerTab) D.run.openDrawerTab({ label: "log", role: r }, "log");
  });
  closeBtn.addEventListener("click", close);
  dlg.addEventListener("close", disconnect);
  dlg.addEventListener("click", (e) => { if (e.target === dlg) close(); });
  for (const btn of roleBtns) {
    btn.addEventListener("click", () => {
      if (btn.dataset.lcRole !== curRole) connect(btn.dataset.lcRole);
    });
  }

  D.liveConsole = { open, close };
})();
