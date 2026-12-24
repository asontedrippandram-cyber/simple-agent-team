"""只读视图：原始日志、会话往来、受阻报告尾部、改动与 diff、历史归档。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..common import ALIAS, ROLES, DuetError
from ..events import read_events
from ..gitops import git_diff_trees, git_file_diff, git_snapshot_tree
from ..locking import read_lock
from ..state import FenceTracker, load_state
from .store import HIST_ID_RE, ROUND_FILE_RE, StoreError, is_git_repo

MAX_RAW_LOG_READ_BYTES = 2 * 1024 * 1024
_GIT_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_RAW_HEADER_RE = re.compile(r"\n(?=### \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \$ )")

# ──────────────────────── 日志 / 会话 / 改动 / 历史 ────────────────────────


def _is_raw_error_line(ln: str, in_stderr: bool) -> bool:
    if in_stderr:
        return True
    s = ln.strip()
    if s.startswith("{"):
        try:
            ev = json.loads(s)
        except ValueError:
            ev = None
        if isinstance(ev, dict):
            if ev.get("event") == "result":
                r = ev.get("result") if isinstance(ev.get("result"), dict) else {}
                st = r.get("status")
                return bool(r.get("error") or (st is not None and st not in ("success", "SUCCESS")))
            if ev.get("event") == "step_update":
                su = ev.get("step_update") if isinstance(ev.get("step_update"), dict) else {}
                return su.get("state") in ("ERROR", "FAILED")
            if ev.get("event") == "init":
                return False
            if ev.get("type") in ("error", "turn.failed") or ev.get("is_error") or ev.get("error"):
                return True
            st = ev.get("status")
            if st is not None and st not in ("success", "SUCCESS"):
                return True
            return False
    return any(k in ln.lower() for k in ("error", "traceback", "exception", "failed", "退出码"))


def read_raw_log(dd: Path, role: str, lines: int = 400) -> dict:
    r = ALIAS.get(role or "")
    if not r:
        raise StoreError(400, f"未知角色：{role}")
    lines = max(1, min(int(lines or 400), 2000))
    p = dd / "raw" / f"{r}.jsonl"
    if not p.is_file():
        return {"role": r, "text": "", "error_lines": [], "total_lines": 0, "truncated_file": False}
    size = p.stat().st_size
    truncated_file = size > MAX_RAW_LOG_READ_BYTES
    with open(p, "rb") as f:
        if truncated_file:
            f.seek(size - MAX_RAW_LOG_READ_BYTES)
        raw_bytes = f.read()
    content = raw_bytes.decode("utf-8", errors="replace")
    if truncated_file:
        nl = content.find("\n")
        if nl >= 0:
            content = content[nl + 1 :]
    parts = _RAW_HEADER_RE.split(content)
    last_block = parts[-1] if parts else content
    all_lines = last_block.splitlines()
    tail = all_lines[-lines:]
    err_lines: list[str] = []
    in_stderr = False
    for ln in tail:
        if ln.strip() == "[stderr]":
            in_stderr = True
            err_lines.append(ln)
        elif _is_raw_error_line(ln, in_stderr):
            err_lines.append(ln)
    return {
        "role": r,
        "text": "\n".join(tail),
        "error_lines": err_lines,
        "total_lines": len(all_lines),
        "truncated_file": truncated_file,
    }


def read_session(dd: Path, role: str) -> dict:
    r = ALIAS.get(role or "")
    if not r:
        raise StoreError(400, f"未知角色：{role}")
    rdir = dd / "rounds"
    if not rdir.is_dir():
        return {"role": r, "messages": []}
    ordered_labels: list[str] = []
    seen = set()
    for ev in read_events(dd):
        if ev.get("type") in ("turn_started", "turn_finished") and ev.get("role") == r:
            lbl = ev.get("label")
            if lbl and lbl not in seen:
                seen.add(lbl)
                ordered_labels.append(lbl)
    # Fallback for any round files not in events.jsonl
    extra: list[tuple[float, str]] = []
    for p in rdir.glob("*.md"):
        name = p.name
        lbl = name[:-6] if name.endswith(".in.md") else name[:-3]
        if f"-{r}" in lbl and lbl not in seen:
            seen.add(lbl)
            extra.append((p.stat().st_mtime, lbl))
    extra.sort()
    ordered_labels.extend(lbl for _, lbl in extra)

    msgs = []
    for lbl in ordered_labels:
        in_p = rdir / f"{lbl}.in.md"
        out_p = rdir / f"{lbl}.md"
        if in_p.is_file():
            msgs.append({"label": lbl, "dir": "in", "text": in_p.read_text(encoding="utf-8", errors="replace")})
        if out_p.is_file():
            msgs.append({"label": lbl, "dir": "out", "text": out_p.read_text(encoding="utf-8", errors="replace")})
    return {"role": r, "messages": msgs}


_BLOCKED_SECTION_RE = re.compile(
    r"^\s{0,3}#{2,4}\s*(?:需要人类决策|待人类决策|需要人工决策|人工决策|人类决策|待人工确认)\s*$"
)
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,4}\s+\S")
_MARKER_LINE_RE = re.compile(r"^\s*[`*_>#\-\s]*(?:PLAN_DONE|PLAN_REOPEN|PLAN_ACTIVE|VERDICT|STATUS)\s*[:：]", re.I)
_DECISION_CUE_RE = re.compile(
    r"(?:提请人类|需要人类|需人类|必须由人类|人类决策|人类批复|待批复|请人类|人工决策|人工授权|授权项|待决策)"
)
_FILE_LINK_RE = re.compile(r"\[([^\]]+)\]\(file://[^)]+\)")
_REPLY_HINT_RE = re.compile(r"回复\s*[「“\"`]([^」”\"`\n]{1,24})[」”\"`]")
_HANDOFF_FENCE_RE = re.compile(r"(?:^|\n)[^\n]*健康交接[^\n]*\n\s*```[^\n]*\n[\s\S]*?\[WORKSPACE-HEALTH-HANDOFF\][\s\S]*?```", re.M)
_HANDOFF_BLOCK_ONLY_RE = re.compile(r"\n?\s*```[^\n]*\n[\s\S]*?\[WORKSPACE-HEALTH-HANDOFF\][\s\S]*?```", re.M)


def _latest_role_report(dd: Path, role: str | None) -> Path | None:
    if not role:
        return None
    rdir = dd / "rounds"
    if not rdir.is_dir():
        return None
    evs = [e for e in read_events(dd) if e.get("type") == "turn_finished" and e.get("role") == role]
    target = (rdir / evs[-1]["report"]) if evs and evs[-1].get("report") else None
    if not target or not target.is_file():
        cands = sorted(
            (p for p in rdir.glob(f"*-{role}*.md") if not p.name.endswith(".in.md")),
            key=lambda x: x.stat().st_mtime,
        )
        target = cands[-1] if cands else None
    return target if (target and target.is_file()) else None


def read_blocked_tail(dd: Path, role: str | None, max_lines: int = 20) -> str:
    target = _latest_role_report(dd, role)
    if not target:
        return ""
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-max_lines:])


_HANDOFF_HEADING_RE = re.compile(r"^\s{0,3}#{0,4}[^\n]*健康交接[^\n]*$")


def _strip_blocked_noise(text: str) -> str:
    """按独立代码块粒度剥离 [WORKSPACE-HEALTH-HANDOFF] 交接块，绝不跨围栏吞噬正文，并保留代码块内部行。"""
    lines = (text or "").splitlines()
    out_lines: list[str] = []
    fence = FenceTracker()
    fence_buf: list[str] = []
    for ln in lines:
        was_active = fence.active
        is_delim = fence.feed(ln)
        if not was_active and fence.active:
            fence_buf = [ln]
            continue
        if was_active:
            fence_buf.append(ln)
            if is_delim and not fence.active:
                block_txt = "\n".join(fence_buf)
                if "[WORKSPACE-HEALTH-HANDOFF]" in block_txt:
                    while out_lines and not out_lines[-1].strip():
                        out_lines.pop()
                    if out_lines and _HANDOFF_HEADING_RE.match(out_lines[-1]):
                        out_lines.pop()
                else:
                    out_lines.extend(fence_buf)
                fence_buf = []
            continue
        if not _MARKER_LINE_RE.match(ln):
            out_lines.append(ln)
    if fence_buf:
        block_txt = "\n".join(fence_buf)
        if "[WORKSPACE-HEALTH-HANDOFF]" not in block_txt:
            out_lines.extend(fence_buf)
    while out_lines and not out_lines[-1].strip():
        out_lines.pop()
    return "\n".join(out_lines)


def _extract_quick_replies(text: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for m in _REPLY_HINT_RE.finditer(text or ""):
        cand = m.group(1).strip()
        if cand and cand not in seen and len(cand) <= 20:
            seen.add(cand)
            out.append(cand)
            if len(out) >= 4:
                break
    return out


def _extract_decision_blocks(cleaned: str) -> str:
    """从传统验证/实施报告中定位含人类决策/授权关键词的条目块，跳过代码块围栏避免被 # 注释截断。"""
    lines = cleaned.splitlines()
    # 1. 优先提取显式「### 需要人类决策」章节（跟踪代码块围栏）
    scan_fence = FenceTracker()
    for i, ln in enumerate(lines):
        if scan_fence.feed(ln) or scan_fence.active:
            continue
        if _BLOCKED_SECTION_RE.match(ln):
            sec: list[str] = []
            sec_fence = FenceTracker()
            for j in range(i + 1, len(lines)):
                cur = lines[j]
                was_f = sec_fence.active
                is_d = sec_fence.feed(cur)
                if not was_f and not sec_fence.active and not is_d and _MD_HEADING_RE.match(cur):
                    break
                sec.append(cur)
            body = "\n".join(sec).strip()
            if body:
                return body

    # 2. 次选：定位带有决策/批复/授权关键词的列表块（保留其缩进子项），跳过外层「问题清单」容器以直达具体决策段
    bullet_re = re.compile(r"^(\s*)(?:[-*+]|\d+\.)\s+")
    container_re = re.compile(r"^\s*[-*+]\s*(?:问题清单|对实施者回应的评估)")
    candidates: list[tuple[int, int, str]] = []
    outer_fence = FenceTracker()
    i = 0
    while i < len(lines):
        if outer_fence.feed(lines[i]) or outer_fence.active:
            i += 1
            continue
        m = bullet_re.match(lines[i])
        if m and _DECISION_CUE_RE.search(lines[i]) and not container_re.match(lines[i]):
            base_indent = len(m.group(1).replace("\t", "  "))
            blk = [lines[i].lstrip()]
            blk_fence = FenceTracker()
            j = i + 1
            while j < len(lines):
                nxt = lines[j]
                was_f = blk_fence.active
                is_d = blk_fence.feed(nxt)
                if was_f or blk_fence.active or is_d:
                    blk.append(nxt)
                    j += 1
                    continue
                if not nxt.strip():
                    blk.append("")
                    j += 1
                    continue
                if _MD_HEADING_RE.match(nxt):
                    break
                nm = bullet_re.match(nxt)
                nxt_indent = len(nxt[: len(nxt) - len(nxt.lstrip())].replace("\t", "  "))
                if nxt_indent <= base_indent and (nm or not nxt.startswith(" ")):
                    break
                rel = nxt[min(len(nxt) - len(nxt.lstrip()), base_indent) :]
                blk.append(rel)
                j += 1
            text_blk = "\n".join(blk).strip()
            if text_blk:
                score = 0
                if "\n" in text_blk:
                    score += 3
                if re.search(r"(?:可选方案|待批复选项|最小授权项|请人类批复|提请人类|授权\s*1|方案\s*[AB1])", text_blk):
                    score += 4
                if _REPLY_HINT_RE.search(text_blk):
                    score += 2
                candidates.append((score, i, text_blk))
            i = j
            continue
        i += 1
    if candidates:
        candidates.sort(key=lambda x: (x[0], x[1]))
        return candidates[-1][2]

    # 3. 兜底：返回去噪后的最后 15 行非空正文
    meaningful = [ln for ln in lines if ln.strip() and not ln.strip().startswith("- 测试变更：")]
    return "\n".join(meaningful[-15:]).strip()


def read_blocked_info(dd: Path, role: str | None) -> dict | None:
    target = _latest_role_report(dd, role)
    if not target:
        return None
    raw = target.read_text(encoding="utf-8", errors="replace")
    cleaned = _strip_blocked_noise(raw)
    structured = any(_BLOCKED_SECTION_RE.match(ln) for ln in cleaned.splitlines())
    summary = _extract_decision_blocks(cleaned)
    # 浏览器无法从 http:// 打开 file:// 链接，精简为行内代码展示文件名，减少视觉噪音
    summary = _FILE_LINK_RE.sub(r"`\1`", summary)
    if len(summary) > 2400:
        summary = summary[:2400].rstrip() + "\n\n…（完整内容请点击「查看完整报告」）"
    quick_replies = _extract_quick_replies(summary)
    return {
        "summary": summary,
        "structured": structured,
        "quick_replies": quick_replies,
        "report_file": target.name,
    }


def read_changes(workdir: Path, st: dict | None, label: str = "all") -> dict:
    if not is_git_repo(workdir):
        return {"git": False, "label": label, "changes": []}
    if not st:
        return {"git": True, "label": label, "changes": []}
    trees = st.get("turn_trees") or {}
    if label and label != "all":
        entry = trees.get(label)
        if not entry:
            return {"git": True, "label": label, "changes": []}
        return {
            "git": True,
            "label": label,
            "changes": entry.get("changes") or [],
            "parallel": bool(entry.get("parallel")),
        }
    base = st.get("base_tree")
    if not base:
        return {"git": True, "label": "all", "changes": []}
    cur = git_snapshot_tree(workdir)
    if cur is None:
        return {"git": True, "label": "all", "changes": [], "snapshot_failed": True}
    return {"git": True, "label": "all", "changes": git_diff_trees(workdir, base, cur), "after_tree": cur}


def read_diff(workdir: Path, st: dict | None, label: str, rel_path: str, after_tree: str | None = None) -> dict:
    if not rel_path or rel_path.startswith(("/", "\\")) or ".." in Path(rel_path).parts:
        raise StoreError(400, "非法文件路径")
    if not is_git_repo(workdir) or not st:
        return {"label": label, "path": rel_path, "diff": "", "truncated": False}
    if label and label != "all":
        entry = (st.get("turn_trees") or {}).get(label)
        if not entry:
            raise StoreError(404, f"找不到轮次 {label} 的快照")
        before, after = entry.get("before"), entry.get("after")
    else:
        before = st.get("base_tree")
        if after_tree and _GIT_SHA_RE.match(after_tree):
            after = after_tree
        else:
            after = git_snapshot_tree(workdir)
    diff_txt, trunc = git_file_diff(workdir, before, after, rel_path, max_lines=2000)
    return {"label": label or "all", "path": rel_path, "diff": diff_txt, "truncated": trunc}


def _archive_dir(dd: Path, hid: str) -> Path:
    if not hid or not HIST_ID_RE.match(hid):
        raise StoreError(400, "非法历史记录 ID")
    base = (dd / "archive").resolve()
    target = (base / hid).resolve()
    if target.parent != base or not target.is_dir():
        raise StoreError(404, "历史记录不存在")
    return target


def list_history(dd: Path) -> list[dict]:
    items: list[dict] = []
    # Stage 3-C + R2-14: include finished/stopped/error/max_rounds current task (normalizing unlocked running/waiting -> stopped)
    try:
        cur_st = load_state(dd)
    except (DuetError, OSError, ValueError):
        cur_st = None
    lock = read_lock(dd)
    if cur_st and lock is None:
        eff_status = cur_st.get("status")
        if eff_status in ("running", "waiting"):
            eff_status = "stopped"
        if eff_status in ("done", "stopped", "error", "max_rounds"):
            cur_evs = read_events(dd)
            state_file = dd / "state.json"
            fallback_ts = state_file.stat().st_mtime if state_file.is_file() else 0.0
            items.append(
                {
                    "id": "current",
                    "current": True,
                    "plan": cur_st.get("plan"),
                    "status": eff_status,
                    "stage": int(cur_st.get("stage") or 1),
                    "stages": list(cur_st.get("stages") or []),
                    "stage_log": list(cur_st.get("stage_log") or []),
                    "round": int(cur_st.get("round") or 0),
                    "agents": dict(cur_st.get("agents") or {}),
                    "models": dict(cur_st.get("models") or {}),
                    "usage": dict(cur_st.get("usage") or {}),
                    "started": cur_evs[0]["ts"] if cur_evs else fallback_ts,
                    "finished": cur_evs[-1]["ts"] if cur_evs else fallback_ts,
                }
            )
    arch = dd / "archive"
    if not arch.is_dir():
        return items
    for d in sorted(arch.iterdir(), key=lambda x: x.name, reverse=True):
        if not d.is_dir() or not HIST_ID_RE.match(d.name):
            continue
        sf = d / "summary.json"
        if sf.is_file():
            try:
                items.append(json.loads(sf.read_text(encoding="utf-8")))
                continue
            except (OSError, ValueError):
                pass
        try:
            st = load_state(d)
        except (DuetError, OSError, ValueError):
            st = None
        evs = read_events(d)
        items.append(
            {
                "id": d.name,
                "plan": st.get("plan") if st else None,
                "status": st.get("status") if st else "unknown",
                "stage": int(st.get("stage") or 1) if st else 1,
                "stages": list(st.get("stages") or []) if st else [],
                "stage_log": list(st.get("stage_log") or []) if st else [],
                "round": int(st.get("round") or 0) if st else 0,
                "agents": dict(st.get("agents") or {}) if st else {},
                "models": dict(st.get("models") or {}) if st else {},
                "usage": dict(st.get("usage") or {}) if st else {},
                "started": evs[0]["ts"] if evs else d.stat().st_mtime,
                "finished": evs[-1]["ts"] if evs else d.stat().st_mtime,
            }
        )
    return items


def read_history_state(dd: Path, hid: str) -> dict:
    d = _archive_dir(dd, hid)
    try:
        st = load_state(d) or {}
    except (DuetError, OSError, ValueError):
        st = {}
    rdir = d / "rounds"
    rfiles = sorted(p.name for p in rdir.glob("*.md") if p.is_file() and not p.name.endswith(".in.md")) if rdir.is_dir() else []
    return {
        "id": hid,
        "plan": st.get("plan"),
        "status": st.get("status", "unknown"),
        "stage": int(st.get("stage") or 1),
        "stages": list(st.get("stages") or []),
        "stage_log": list(st.get("stage_log") or []),
        "round": int(st.get("round") or 0),
        "max_rounds": int(st.get("max_rounds") or 5),
        "agents": {r: {"cli": (st.get("agents") or {}).get(r, ""), "model": (st.get("models") or {}).get(r, "")} for r in ROLES},
        "usage": dict(st.get("usage") or {}),
        "rounds_files": rfiles,
    }


def read_history_events(dd: Path, hid: str) -> list[dict]:
    return read_events(_archive_dir(dd, hid))


def read_history_file(dd: Path, hid: str, name: str) -> dict:
    d = _archive_dir(dd, hid)
    if not name or ".." in name or "/" in name or "\\" in name or not ROUND_FILE_RE.match(name):
        raise StoreError(400, "非法文件名")
    rdir = (d / "rounds").resolve()
    target = (rdir / name).resolve()
    if target.parent != rdir or not target.is_file():
        raise StoreError(404, "文件不存在")
    return {"name": name, "text": target.read_text(encoding="utf-8", errors="replace")}


def read_history_session(dd: Path, hid: str, role: str) -> dict:
    return read_session(_archive_dir(dd, hid), role)


def read_history_log(dd: Path, hid: str, role: str, lines: int = 400) -> dict:
    return read_raw_log(_archive_dir(dd, hid), role, lines=lines)


def read_history_changes(workdir: Path, dd: Path, hid: str, label: str = "all") -> dict:
    d = _archive_dir(dd, hid)
    st = load_state(d)
    if not is_git_repo(workdir):
        return {"git": False, "label": label, "changes": []}
    if not st:
        return {"git": True, "label": label, "changes": []}
    trees = st.get("turn_trees") or {}
    if label and label != "all":
        entry = trees.get(label)
        if not entry:
            return {"git": True, "label": label, "changes": []}
        return {"git": True, "label": label, "changes": entry.get("changes") or [], "parallel": bool(entry.get("parallel"))}
    base = st.get("base_tree")
    # 历史任务取最后一轮的 after 快照作为终点，不混入归档之后的新改动
    last_after = None
    for ev in reversed(read_events(d)):
        if ev.get("type") == "turn_finished" and ev.get("label") in trees:
            last_after = trees[ev["label"]].get("after")
            if last_after:
                break
    if not base or not last_after:
        return {"git": True, "label": "all", "changes": []}
    return {"git": True, "label": "all", "changes": git_diff_trees(workdir, base, last_after), "after_tree": last_after}


def read_history_diff(workdir: Path, dd: Path, hid: str, label: str, rel_path: str) -> dict:
    d = _archive_dir(dd, hid)
    st = load_state(d)
    if not rel_path or rel_path.startswith(("/", "\\")) or ".." in Path(rel_path).parts:
        raise StoreError(400, "非法文件路径")
    if not is_git_repo(workdir) or not st:
        return {"label": label, "path": rel_path, "diff": "", "truncated": False}
    trees = st.get("turn_trees") or {}
    if label and label != "all":
        entry = trees.get(label)
        if not entry:
            raise StoreError(404, f"找不到轮次 {label} 的快照")
        before, after = entry.get("before"), entry.get("after")
    else:
        before = st.get("base_tree")
        after = None
        for ev in reversed(read_events(d)):
            if ev.get("type") == "turn_finished" and ev.get("label") in trees:
                after = trees[ev["label"]].get("after")
                if after:
                    break
    diff_txt, trunc = git_file_diff(workdir, before, after, rel_path, max_lines=2000)
    return {"label": label or "all", "path": rel_path, "diff": diff_txt, "truncated": trunc}
