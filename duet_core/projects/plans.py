"""方案文件管理：校验、阶段大纲体检、列表与读写。"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Union

from ..plan_progress import plan_index
from ..state import STAGE_HDR_RE, FenceTracker, parse_stages
from .discovery import Candidate, companion, discover
from .store import StoreError, planning_record

# ──────────────────────── 方案管理 ────────────────────────


def _validate_plan_rel(workdir: Path, name: str) -> Path:
    if not name or not name.lower().endswith(".md") or ".." in Path(name).parts or name.startswith(("/", "\\")):
        raise StoreError(400, "非法方案文件名（必须为项目内 .md 文件）")
    target = (workdir / name).resolve()
    wd = workdir.resolve()
    if target != wd and wd not in target.parents:
        raise StoreError(400, "路径越界")
    parts = Path(name).parts + target.relative_to(wd).parts
    if any(p.casefold() in (".git", ".duet") for p in parts):
        raise StoreError(400, "不能读写 .git 或 .duet 下的文件")
    return target


def plan_outline(text: str) -> dict:
    stages = parse_stages(text or "")
    warnings: list[str] = []
    # Count raw stage headers outside fences
    raw_hdrs, fence = 0, FenceTracker()
    for ln in (text or "").splitlines():
        if fence.feed(ln):
            continue
        if not fence.active and STAGE_HDR_RE.match(ln):
            raw_hdrs += 1
    if raw_hdrs == 1:
        warnings.append("仅识别到 1 个阶段标题，将按单阶段运行")
    for s in stages:
        body_lines = [ln for ln in s["text"].splitlines()[1:] if ln.strip()]
        if not body_lines:
            warnings.append(f"阶段「{s['title']}」正文为空")
    if len(text or "") > 30000:
        warnings.append("方案超过 30k 字符，首条消息会很长")
    low = (text or "").lower()
    verification_warning = None
    if not any(k in low for k in ("测试", "验收", "test", "unittest", "pytest", "运行命令", "验证")):
        verification_warning = "未发现测试/验收相关说明，建议补充验收标准或运行命令"
        warnings.append(verification_warning)
    return {
        "stages": [{"title": s["title"], "chars": len(s["text"])} for s in stages],
        "progress": plan_index(text or "", bool(stages)),
        "warnings": warnings,
        "verification_warning": verification_warning,
    }


def list_plans(workdir: Path, active_plan: str | None = None) -> dict:
    wd = workdir.resolve()
    candidates = discover(wd)
    if active_plan:
        try:
            name = Path(active_plan).resolve().relative_to(wd).as_posix()
            if not any(c.name == name for c in candidates):
                _validate_plan_rel(wd, name)
                candidates.append(Candidate(name, "plan", ""))
        except (ValueError, StoreError, OSError):
            pass
    items = []
    readable = []
    for c in candidates:
        try:
            p = _validate_plan_rel(wd, c.name)
            if not p.is_file():
                continue
            st = p.stat()
            txt = p.read_text(encoding="utf-8", errors="replace")
        except (OSError, StoreError):
            continue
        items.append({
            "name": c.name,
            "role": c.role,
            "stages": len(parse_stages(txt)),
            "chars": len(txt),
            "mtime": st.st_mtime,
        })
        readable.append(c)
    for item, candidate in zip(items, readable):
        item["verification"] = companion(candidate, readable)
    names = {p["name"] for p in items}
    default = None
    if readable and (len(readable) == 1 or readable[0].rank < readable[1].rank):
        default = readable[0].name
    rec = planning_record(wd)
    generated = rec.get("name")
    gen_hash = rec.get("hash") or ""
    gen_intact = False
    if generated in names and gen_hash:
        try:
            gp = wd / generated
            if gp.is_file() and not gp.is_symlink() and gp.stat().st_size <= 400000:
                gen_intact = hashlib.sha256(gp.read_bytes()).hexdigest() == gen_hash
        except OSError:
            gen_intact = False
    if gen_intact:
        default = generated
        for item in items:
            if item["name"] == generated:
                item.update(role="generated", verification=None)
        items.sort(key=lambda item: item["name"] != generated)
    other = sorted(p.name for p in wd.iterdir() if p.suffix.lower() == ".md" and not p.name.startswith(".")
                   and not p.is_symlink() and p.is_file() and p.name not in names)
    return {"plans": items, "other_md": other, "default_plan": default}


def verification_path(workdir: Path, primary: Path, name: str) -> Path:
    target = _validate_plan_rel(workdir, name)
    if not target.is_file():
        raise StoreError(400, f"验证计划不存在：{name}")
    if target == primary.resolve():
        raise StoreError(400, "实施方案与关联的验证计划不能是同一文件")
    return target


ActivePlans = Union[Path, tuple[Path, ...], None]


def _locked(active: ActivePlans, target: Path) -> bool:
    paths = (active,) if isinstance(active, Path) else active or ()
    return any(path.resolve() == target for path in paths)


def read_plan(workdir: Path, name: str, active_running_plan: ActivePlans = None) -> dict:
    target = _validate_plan_rel(workdir, name)
    if not target.is_file():
        raise StoreError(404, f"方案文件不存在：{name}")
    text = target.read_text(encoding="utf-8", errors="replace")
    ro = _locked(active_running_plan, target)
    return {"name": name, "text": text, "readonly": ro, **plan_outline(text)}


def write_plan(workdir: Path, name: str, text: str, active_running_plan: ActivePlans = None) -> dict:
    target = _validate_plan_rel(workdir, name)
    if _locked(active_running_plan, target):
        raise StoreError(409, "该方案正被运行中的任务使用，不可修改；如需改动请新建方案或新任务")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return {"name": name, **plan_outline(text)}


def delete_plan(workdir: Path, name: str, active_running_plan: ActivePlans = None) -> dict:
    target = _validate_plan_rel(workdir, name)
    if _locked(active_running_plan, target):
        raise StoreError(409, "该方案正被运行中的任务使用，不可删除")
    if not target.is_file():
        raise StoreError(404, f"方案文件不存在：{name}")
    target.unlink()
    return {"ok": True, "deleted": name}


def rename_plan(workdir: Path, old_name: str, new_name: str, active_running_plan: ActivePlans = None) -> dict:
    src = _validate_plan_rel(workdir, old_name)
    dst = _validate_plan_rel(workdir, new_name)
    if _locked(active_running_plan, src) or _locked(active_running_plan, dst):
        raise StoreError(409, "方案正被运行中的任务使用，不可重命名")
    if not src.is_file():
        raise StoreError(404, f"方案文件不存在：{old_name}")
    if src.resolve() == dst.resolve():
        return {"ok": True, "name": new_name}
    if dst.exists():
        raise StoreError(409, f"目标方案已存在：{new_name}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    return {"ok": True, "old_name": old_name, "name": new_name}
