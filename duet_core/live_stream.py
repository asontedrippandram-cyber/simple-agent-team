"""实时只读实况流：统一归一化各 CLI（agy/claude/codex/opencode/gemini）的流式回显并提供内存级 SSE 分发。"""

from __future__ import annotations

import json
import queue
import re
import shlex
import threading
import time
from pathlib import Path

from .common import ALIAS, extract_detail

MAX_ITEM_TEXT = 16000
MAX_BUFFER_ITEMS = 600
_RAW_HEADER_RE = re.compile(r"\n(?=### \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \$ )")
_EXIT_CODE_RE = re.compile(r"Command exited with code (-?\d+)")


def _clip(text, limit: int = MAX_ITEM_TEXT) -> str:
    s = str(text or "")
    if len(s) <= limit:
        return s
    return s[:limit] + f"\n…（输出较长，已截断，原始共 {len(s)} 字符）"


def _merge_delta_clipped(entry: dict, delta: str, limit: int = MAX_ITEM_TEXT) -> None:
    """Append delta cleanly without re-clipping a previous truncation suffix."""
    d = str(delta or "")
    if not d:
        return
    raw_len = int(entry.get("_raw_len") or len(entry.get("text") or ""))
    prefix = entry.get("_prefix")
    if prefix is None:
        cur = str(entry.get("text") or "")
        prefix = cur[:limit]
    new_raw_len = raw_len + len(d)
    if len(prefix) < limit:
        prefix = (prefix + d)[:limit]
    entry["_prefix"] = prefix
    entry["_raw_len"] = new_raw_len
    if new_raw_len > limit:
        entry["text"] = prefix + f"\n…（输出较长，已截断，原始共 {new_raw_len} 字符）"
    else:
        entry["text"] = prefix


def _public_item(rec: dict) -> dict:
    return {k: v for k, v in rec.items() if not k.startswith("_")}


def _fmt_params(params) -> str:
    if not isinstance(params, dict) or not params:
        return ""
    lines = []
    for k, v in list(params.items())[:8]:
        val = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
        if len(val) > 300:
            val = val[:300] + "…"
        lines.append(f"{k}: {val}")
    return "\n".join(lines)


def _extract_content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, str):
                parts.append(b)
            elif isinstance(b, dict):
                if b.get("text"):
                    parts.append(str(b["text"]))
                elif b.get("content"):
                    parts.append(_extract_content_text(b["content"]))
        return "\n".join(parts)
    if isinstance(content, dict):
        return str(content.get("text") or content.get("content") or json.dumps(content, ensure_ascii=False))
    return str(content or "")


def _agy_usage(u) -> dict | None:
    if not isinstance(u, dict) or not u:
        return None
    inp = u.get("input_tokens") or 0
    cr = u.get("cache_read_tokens") or 0
    out_t = u.get("output_tokens") or 0
    return {"in": inp if inp >= cr else inp + cr, "cached": cr, "out": out_t}


def normalize_event(cli: str, ev: dict) -> list[dict]:
    """将任意适配器的单条 JSON 事件归一化为 0..N 条只读实况展示项。"""
    if not isinstance(ev, dict):
        return []
    out: list[dict] = []

    # ── agy (stream-json & legacy single-json) ──
    if cli == "agy" or ev.get("event") in ("init", "step_update", "result"):
        etype = ev.get("event")
        if etype == "init":
            init = ev.get("init") if isinstance(ev.get("init"), dict) else {}
            model = init.get("model") or ""
            sid = ev.get("conversation_id") or ""
            parts = ["已连接会话"]
            if model:
                parts.append(f"模型 {model}")
            if sid:
                parts.append(sid[:8])
            out.append({"kind": "status", "text": " · ".join(parts)})
            return out
        if etype == "step_update":
            su = ev.get("step_update") if isinstance(ev.get("step_update"), dict) else {}
            st_type = su.get("step_type") or ""
            state = su.get("state") or ""
            idx = su.get("step_index")
            if st_type == "tool":
                ti = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                tname = str(su.get("tool_name") or ti.get("name") or "tool")
                params = ti.get("parameters") if isinstance(ti.get("parameters"), dict) else {}
                det = extract_detail(params)
                tid = f"step-{idx}" if idx is not None else ""
                if state == "ACTIVE":
                    out.append({
                        "kind": "tool_start",
                        "id": tid,
                        "title": tname,
                        "detail": det,
                        "text": _fmt_params(params),
                    })
                elif state in ("DONE", "ERROR", "FAILED", "CANCELLED"):
                    raw_out = str(ti.get("output") or "")
                    ok = state == "DONE"
                    m_ec = _EXIT_CODE_RE.search(raw_out)
                    if m_ec and m_ec.group(1) != "0":
                        ok = False
                    out.append({
                        "kind": "tool_end",
                        "id": tid,
                        "title": tname,
                        "detail": det,
                        "text": _clip(raw_out),
                        "ok": ok,
                        "duration": su.get("duration_seconds"),
                    })
            elif st_type == "agent_response":
                think = su.get("thinking_delta") or su.get("thought_delta") or su.get("thinking")
                if think:
                    out.append({"kind": "thinking_delta", "id": f"think-{idx}", "text": str(think)})
                delta = su.get("text_delta")
                if delta:
                    out.append({"kind": "text_delta", "id": f"text-{idx}", "text": str(delta)})
            return out
        if etype == "result":
            r = ev.get("result") if isinstance(ev.get("result"), dict) else ev
            status = r.get("status")
            if status not in (None, "SUCCESS"):
                detail = str(r.get("error") or f"agy status={status}").strip()
                out.append({"kind": "error", "text": detail, "duration": r.get("duration_seconds")})
            else:
                out.append({
                    "kind": "result",
                    "text": _clip(r.get("response") or ""),
                    "duration": r.get("duration_seconds"),
                    "usage": _agy_usage(r.get("usage")),
                })
            return out
        if cli == "agy" and any(k in ev for k in ("response", "status", "conversation_id")):
            status = ev.get("status")
            if status not in (None, "SUCCESS"):
                detail = str(ev.get("error") or f"agy status={status}").strip()
                out.append({"kind": "error", "text": detail, "duration": ev.get("duration_seconds")})
            else:
                resp = str(ev.get("response") or "").strip()
                if resp:
                    out.append({"kind": "text", "text": _clip(resp)})
                out.append({
                    "kind": "result",
                    "text": "",
                    "duration": ev.get("duration_seconds"),
                    "usage": _agy_usage(ev.get("usage")),
                })
            return out

    t = ev.get("type") or ""

    # ── claude (stream-json --verbose) ──
    if cli == "claude":
        if t == "system" and ev.get("subtype") == "init":
            m = ev.get("model") or ""
            out.append({"kind": "status", "text": f"会话已连接{(' · ' + m) if m else ''}"})
        elif t == "assistant":
            for b in (ev.get("message") or {}).get("content") or []:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt == "thinking":
                    txt = b.get("thinking") or b.get("text") or ""
                    if txt:
                        out.append({"kind": "thinking", "text": _clip(txt)})
                elif bt == "text":
                    txt = b.get("text") or ""
                    if txt:
                        out.append({"kind": "text", "text": _clip(txt)})
                elif bt == "tool_use":
                    inp = b.get("input") or {}
                    out.append({
                        "kind": "tool_start",
                        "id": str(b.get("id") or ""),
                        "title": str(b.get("name") or "tool"),
                        "detail": extract_detail(inp),
                        "text": _fmt_params(inp),
                    })
        elif t == "user":
            for b in (ev.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    out.append({
                        "kind": "tool_end",
                        "id": str(b.get("tool_use_id") or ""),
                        "ok": not bool(b.get("is_error")),
                        "text": _clip(_extract_content_text(b.get("content"))),
                    })
        elif t == "result":
            u = ev.get("usage") or {}
            i, cr, cc = (u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            usage = {"in": i + cr + cc, "cached": cr, "out": u.get("output_tokens") or 0} if u else None
            if ev.get("is_error"):
                out.append({"kind": "error", "text": _clip(ev.get("result") or ev.get("subtype") or "执行失败")})
            else:
                out.append({"kind": "result", "text": _clip(ev.get("result") or ""), "usage": usage})
        return out

    # ── codex (exec --json) ──
    if cli == "codex":
        if t == "thread.started":
            tid = str(ev.get("thread_id") or "")
            out.append({"kind": "status", "text": f"会话已建立{(' · ' + tid[:12]) if tid else ''}"})
        elif t in ("item.started", "item.completed"):
            it = ev.get("item") if isinstance(ev.get("item"), dict) else {}
            k = it.get("type") or ""
            iid = str(it.get("id") or "")
            if k == "reasoning" and it.get("text"):
                out.append({"kind": "thinking", "id": iid, "text": _clip(it.get("text"))})
            elif k == "agent_message" and it.get("text"):
                out.append({"kind": "text", "id": iid, "text": _clip(it.get("text"))})
            elif k == "command_execution":
                cmd_s = str(it.get("command") or "")
                if t == "item.started":
                    out.append({"kind": "tool_start", "id": iid, "title": "执行命令", "detail": extract_detail({"command": cmd_s}), "text": cmd_s})
                else:
                    ec = it.get("exit_code")
                    out.append({
                        "kind": "tool_end",
                        "id": iid,
                        "title": "执行命令",
                        "detail": extract_detail({"command": cmd_s}),
                        "ok": ec == 0 if isinstance(ec, int) else True,
                        "text": _clip(it.get("aggregated_output") or ""),
                    })
            elif k == "file_change" and t == "item.completed":
                paths = ", ".join(c.get("path", "") for c in it.get("changes") or [])
                out.append({"kind": "tool_end", "id": iid, "title": "文件改动", "detail": paths, "ok": True, "text": paths})
        elif t == "turn.completed":
            u = ev.get("usage") or {}
            usage = {
                "in": u.get("input_tokens") or 0,
                "cached": u.get("cached_input_tokens") or 0,
                "out": u.get("output_tokens") or 0,
            } if u else None
            out.append({"kind": "result", "text": "", "usage": usage})
        elif t in ("turn.failed", "error"):
            out.append({"kind": "error", "text": _clip(ev.get("error") or ev.get("message") or ev)})
        return out

    # ── opencode (run --format json) ──
    if cli == "opencode":
        part = ev.get("part") if isinstance(ev.get("part"), dict) else ev
        pt = part.get("type") or t
        if t == "text" or pt == "text":
            txt = part.get("text") or ev.get("text") or ""
            if txt:
                out.append({"kind": "text_delta", "id": str(part.get("id") or "oc-text"), "text": str(txt)})
        elif pt in ("reasoning", "thinking"):
            txt = part.get("text") or ev.get("text") or ""
            if txt:
                out.append({"kind": "thinking_delta", "id": str(part.get("id") or "oc-think"), "text": str(txt)})
        elif t == "tool_use" or pt == "tool":
            name = str(part.get("tool") or part.get("name") or ev.get("tool") or "tool")
            state = part.get("state") if isinstance(part.get("state"), dict) else {}
            inp = state.get("input") or part.get("input") or {}
            det = extract_detail(inp)
            tid = str(part.get("callID") or part.get("id") or "")
            if state.get("status") in ("completed", "error") or "output" in state:
                out.append({
                    "kind": "tool_end",
                    "id": tid,
                    "title": name,
                    "detail": det,
                    "ok": state.get("status") != "error",
                    "text": _clip(state.get("output") or state.get("error") or ""),
                })
            else:
                out.append({"kind": "tool_start", "id": tid, "title": name, "detail": det, "text": _fmt_params(inp)})
        elif t == "step_finish" or pt == "step-finish":
            # OpenCode emits step_finish after every intermediate tool step; end_turn provides the real final result.
            return out
        elif t == "error":
            out.append({"kind": "error", "text": _clip(ev.get("error") or ev.get("message") or ev)})
        return out

    # ── gemini (stream-json) ──
    if cli == "gemini":
        if t == "init":
            out.append({"kind": "status", "text": "会话已连接"})
        elif t == "message" and ev.get("role") == "assistant":
            txt = ev.get("content") or ""
            if txt:
                kind = "text_delta" if ev.get("delta") else "text"
                out.append({"kind": kind, "id": "gm-msg", "text": str(txt)})
        elif t == "tool_use":
            inp = ev.get("parameters") or ev.get("input") or {}
            out.append({
                "kind": "tool_start",
                "id": str(ev.get("tool_id") or ev.get("id") or ""),
                "title": str(ev.get("tool_name") or ev.get("name") or "tool"),
                "detail": extract_detail(inp),
                "text": _fmt_params(inp),
            })
        elif t == "tool_result":
            out.append({
                "kind": "tool_end",
                "id": str(ev.get("tool_id") or ev.get("id") or ""),
                "ok": ev.get("status") != "error",
                "text": _clip(ev.get("output") or ""),
            })
        elif t == "result":
            if ev.get("status") not in (None, "success", "SUCCESS"):
                out.append({"kind": "error", "text": _clip(ev.get("error") or f"gemini status={ev.get('status')}")})
            else:
                out.append({"kind": "result", "text": _clip(ev.get("response") or "")})
        return out

    return out


def _detect_cli_from_header(header_line: str) -> str:
    # Only inspect argv[0] after "$ " so flags like "--model anthropic/claude" never misclassify the CLI.
    _, sep, cmd_part = header_line.partition("$ ")
    target = cmd_part.strip() if sep else header_line.strip()
    if not target:
        return ""
    try:
        tokens = shlex.split(target)
    except ValueError:
        tokens = target.split()
    if not tokens:
        return ""
    exe = Path(tokens[0]).name.lower()
    if exe.endswith((".exe", ".sh", ".py", ".cmd", ".bat")):
        exe = exe.rsplit(".", 1)[0]
    for cli in ("agy", "claude", "codex", "opencode", "gemini"):
        if exe == cli or exe.endswith(f"-{cli}") or exe.endswith(f"_{cli}"):
            return cli
    return ""


def replay_raw_log_items(dd: Path, role: str, fallback_cli: str = "") -> list[dict]:
    """从 .duet/raw/<role>.jsonl 尾部最近一次调用解析出统一的实况回放条目。"""
    r = ALIAS.get(role or "")
    if not r:
        return []
    p = dd / "raw" / f"{r}.jsonl"
    if not p.is_file():
        return []
    max_bytes = 2 * 1024 * 1024
    size = p.stat().st_size
    try:
        with open(p, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
            content = f.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    if size > max_bytes:
        nl = content.find("\n")
        if nl >= 0:
            content = content[nl + 1 :]
    parts = _RAW_HEADER_RE.split(content)
    block = parts[-1] if parts else content
    lines = block.splitlines()
    cli = fallback_cli
    items: list[dict] = []
    seq = 0
    in_stderr = False
    stderr_buf: list[str] = []

    def push(item: dict) -> None:
        nonlocal seq
        seq += 1
        # 合并同 id 连续 delta，避免回放包含上千个零碎 token
        if (
            item.get("kind") in ("text_delta", "thinking_delta")
            and items
            and items[-1].get("kind") == item.get("kind")
            and items[-1].get("id") == item.get("id")
        ):
            _merge_delta_clipped(items[-1], item.get("text", ""))
            items[-1]["seq"] = seq
            return
        rec = {"seq": seq, **item}
        items.append(rec)
        if len(items) > MAX_BUFFER_ITEMS:
            del items[0]

    for raw_ln in lines:
        ln = raw_ln.strip()
        if not ln:
            continue
        if ln.startswith("### "):
            in_stderr = False
            cli = _detect_cli_from_header(ln) or cli
            push({"kind": "status", "text": ln[4:]})
            continue
        if ln == "[stderr]":
            in_stderr = True
            continue
        if in_stderr:
            stderr_buf.append(raw_ln)
            continue
        if ln.startswith("{"):
            try:
                ev = json.loads(ln)
            except ValueError:
                push({"kind": "text", "text": raw_ln})
                continue
            for it in normalize_event(cli, ev):
                push(it)
        else:
            push({"kind": "text", "text": raw_ln})

    if stderr_buf:
        push({"kind": "stderr", "text": _clip("\n".join(stderr_buf), 8000)})
    return [_public_item(x) for x in items]


class LiveStreamBroker:
    """每个项目维护实施者与验证者的内存态只读实况缓冲与 SSE 订阅者。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._roles: dict[str, dict] = {
            r: {"meta": {"role": r, "active": False}, "items": [], "seq": 0, "subs": set()}
            for r in ("implementer", "verifier")
        }

    def begin_turn(
        self,
        role: str,
        *,
        label: str,
        cli: str,
        model: str = "",
        effort: str = "",
        prompt: str = "",
    ) -> None:
        with self._lock:
            st = self._roles.get(role)
            if not st:
                return
            st["seq"] += 1
            meta = {
                "role": role,
                "active": True,
                "label": label,
                "cli": cli,
                "model": model,
                "effort": effort,
                "started_at": time.time(),
            }
            st["meta"] = meta
            st["items"] = []
            self._broadcast_locked(st, ("meta", dict(meta)))
            self._append_locked(st, {"kind": "header", "title": label, "detail": " / ".join(x for x in (cli, model, f"思考:{effort}" if effort else "") if x)})
            if prompt:
                self._append_locked(st, {"kind": "prompt", "title": "本轮发送给 AI 的指令", "text": _clip(prompt, 12000)})

    def publish(self, role: str, item: dict) -> None:
        with self._lock:
            st = self._roles.get(role)
            if not st:
                return
            self._append_locked(st, item)

    def end_turn(self, role: str, *, ok: bool = True, error: str = "", secs: float = 0.0, usage: dict | None = None) -> None:
        with self._lock:
            st = self._roles.get(role)
            if not st:
                return
            if error:
                has_err = any(x.get("kind") == "error" for x in st["items"][-3:])
                if not has_err:
                    self._append_locked(st, {"kind": "error", "text": _clip(error, 4000)})
            elif ok:
                has_res = any(x.get("kind") == "result" for x in st["items"][-3:])
                if not has_res:
                    self._append_locked(st, {"kind": "result", "text": "", "duration": secs, "usage": usage})
            st["meta"] = {**st["meta"], "active": False, "finished_at": time.time(), "ok": ok}
            self._broadcast_locked(st, ("meta", dict(st["meta"])))

    def reset(self) -> None:
        with self._lock:
            for r, st in self._roles.items():
                st["meta"] = {"role": r, "active": False}
                st["items"] = []
                self._broadcast_locked(st, ("reset", {"role": r}))

    def _append_locked(self, st: dict, item: dict) -> None:
        st["seq"] += 1
        rec = {"seq": st["seq"], "ts": time.time(), **item}
        # 实时广播原始增量；环形缓冲内对同 id 的相邻 delta 合并，防止长轮次占内存
        self._broadcast_locked(st, ("item", rec))
        buf = st["items"]
        if (
            rec.get("kind") in ("text_delta", "thinking_delta")
            and buf
            and buf[-1].get("kind") == rec.get("kind")
            and buf[-1].get("id") == rec.get("id")
        ):
            _merge_delta_clipped(buf[-1], rec.get("text", ""))
            buf[-1]["seq"] = rec["seq"]
            buf[-1]["ts"] = rec["ts"]
            return
        buf.append(dict(rec))
        if len(buf) > MAX_BUFFER_ITEMS:
            del buf[0]

    def _broadcast_locked(self, st: dict, packet: tuple[str, dict]) -> None:
        for q in list(st["subs"]):
            try:
                q.put_nowait(packet)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(packet)
                except queue.Empty:
                    pass

    def subscribe(self, role: str) -> tuple[dict, list[dict], queue.Queue]:
        q: queue.Queue = queue.Queue(maxsize=1024)
        with self._lock:
            st = self._roles[role]
            st["subs"].add(q)
            return dict(st["meta"]), [_public_item(x) for x in st["items"]], q

    def unsubscribe(self, role: str, q: queue.Queue) -> None:
        with self._lock:
            st = self._roles.get(role)
            if st:
                st["subs"].discard(q)

    def close_all(self) -> None:
        with self._lock:
            for st in self._roles.values():
                for q in list(st["subs"]):
                    while True:
                        try:
                            q.put_nowait(None)
                            break
                        except queue.Full:
                            try:
                                q.get_nowait()
                            except queue.Empty:
                                break
                st["subs"].clear()
