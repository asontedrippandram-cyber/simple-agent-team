"""只读视图：原始日志、会话往来、受阻报告尾部、改动与 diff、历史归档。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..common import ALIAS, ROLES
from ..events import read_events
from ..gitops import git_diff_trees, git_file_diff, git_snapshot_tree
from ..state import load_state
from .store import HIST_ID_RE, ROUND_FILE_RE, StoreError, is_git_repo

MAX_RAW_LOG_READ_BYTES = 2 * 1024 * 1024
_GIT_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")

# ──────────────────────── 日志 / 会话 / 改动 / 历史 ────────────────────────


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
    parts = content.split("\n### ")
    last_block = ("### " + parts[-1]) if len(parts) > 1 else content
    all_lines = last_block.splitlines()
    tail = all_lines[-lines:]
    err_lines: list[str] = []
    in_stderr = False
    for ln in tail:
        if ln.strip() == "[stderr]":
            in_stderr = True
            err_lines.append(ln)
        elif in_stderr or any(k in ln.lower() for k in ("error", "traceback", "exception", "failed", "退出码")):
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


def read_blocked_tail(dd: Path, role: str | None, max_lines: int = 20) -> str:
    if not role:
        return ""
    rdir = dd / "rounds"
    if not rdir.is_dir():
        return ""
    evs = [e for e in read_events(dd) if e.get("type") == "turn_finished" and e.get("role") == role]
    target = (rdir / evs[-1]["report"]) if evs and evs[-1].get("report") else None
    if not target or not target.is_file():
        cands = sorted(
            (p for p in rdir.glob(f"*-{role}*.md") if not p.name.endswith(".in.md")),
            key=lambda x: x.stat().st_mtime,
        )
        target = cands[-1] if cands else None
    if not target or not target.is_file():
        return ""
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-max_lines:])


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
    arch = dd / "archive"
    if not arch.is_dir():
        return []
    items = []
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
        st = load_state(d)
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
    st = load_state(d) or {}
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
