"""方案文件管理：校验、阶段大纲体检、列表与读写。"""

from __future__ import annotations

import os
from pathlib import Path

from ..state import STAGE_HDR_RE, parse_stages
from .store import StoreError

# ──────────────────────── 方案管理 ────────────────────────


def _validate_plan_rel(workdir: Path, name: str) -> Path:
    if not name or not name.endswith(".md") or ".." in Path(name).parts or name.startswith(("/", "\\")):
        raise StoreError(400, "非法方案文件名（必须为项目内 .md 文件）")
    parts = Path(name).parts
    if any(p in (".git", ".duet") for p in parts):
        raise StoreError(400, "不能读写 .git 或 .duet 下的文件")
    target = (workdir / name).resolve()
    wd = workdir.resolve()
    if target != wd and wd not in target.parents:
        raise StoreError(400, "路径越界")
    return target


def plan_outline(text: str) -> dict:
    stages = parse_stages(text or "")
    warnings: list[str] = []
    # Count raw stage headers outside fences
    raw_hdrs, in_fence = 0, False
    for ln in (text or "").splitlines():
        if ln.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence and STAGE_HDR_RE.match(ln):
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
    if not any(k in low for k in ("测试", "验收", "test", "unittest", "pytest", "运行命令", "验证")):
        warnings.append("未发现测试/验收相关说明，建议补充验收标准或运行命令")
    return {
        "stages": [{"title": s["title"], "chars": len(s["text"])} for s in stages],
        "warnings": warnings,
    }


def list_plans(workdir: Path, active_plan: str | None = None) -> dict:
    wd = workdir.resolve()
    found: dict[str, Path] = {}
    for p in sorted(wd.glob("PLAN*.md")):
        if p.is_file():
            found[p.name] = p
    plans_dir = wd / "plans"
    if plans_dir.is_dir():
        for p in sorted(plans_dir.glob("*.md")):
            if p.is_file():
                found[f"plans/{p.name}"] = p
    if active_plan:
        ap = Path(active_plan)
        if ap.is_file():
            try:
                rel = str(ap.resolve().relative_to(wd)).replace(os.sep, "/")
                found.setdefault(rel, ap)
            except ValueError:
                pass
    items = []
    for rel, p in sorted(found.items()):
        txt = p.read_text(encoding="utf-8", errors="replace")
        st = p.stat()
        items.append(
            {
                "name": rel,
                "stages": len(parse_stages(txt)),
                "chars": len(txt),
                "mtime": st.st_mtime,
            }
        )
    other_md = sorted(p.name for p in wd.glob("*.md") if p.is_file() and p.name not in found)
    return {"plans": items, "other_md": other_md}


def read_plan(workdir: Path, name: str, active_running_plan: Path | None = None) -> dict:
    target = _validate_plan_rel(workdir, name)
    if not target.is_file():
        raise StoreError(404, f"方案文件不存在：{name}")
    text = target.read_text(encoding="utf-8", errors="replace")
    ro = bool(active_running_plan and active_running_plan.resolve() == target.resolve())
    return {"name": name, "text": text, "readonly": ro, **plan_outline(text)}


def write_plan(workdir: Path, name: str, text: str, active_running_plan: Path | None = None) -> dict:
    target = _validate_plan_rel(workdir, name)
    if active_running_plan and active_running_plan.resolve() == target.resolve():
        raise StoreError(409, "该方案正被运行中的任务使用，不可修改；如需改动请新建方案或新任务")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return {"name": name, **plan_outline(text)}


def delete_plan(workdir: Path, name: str, active_running_plan: Path | None = None) -> dict:
    target = _validate_plan_rel(workdir, name)
    if active_running_plan and active_running_plan.resolve() == target.resolve():
        raise StoreError(409, "该方案正被运行中的任务使用，不可删除")
    if not target.is_file():
        raise StoreError(404, f"方案文件不存在：{name}")
    target.unlink()
    return {"ok": True, "deleted": name}


def rename_plan(workdir: Path, old_name: str, new_name: str, active_running_plan: Path | None = None) -> dict:
    src = _validate_plan_rel(workdir, old_name)
    dst = _validate_plan_rel(workdir, new_name)
    if active_running_plan and active_running_plan.resolve() in (src.resolve(), dst.resolve()):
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
