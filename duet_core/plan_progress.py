"""Track checklists by their original Markdown line in the frozen implementation plan."""

from __future__ import annotations

import hashlib
import re

from .state import H2_RE, STAGE_HDR_RE, FenceTracker

_LIST = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+(?:\[([ xX])\]\s+)?(\S.*)")
_HEADING = re.compile(r"^(#{1,6})\s+(.+)")
_CHECK = re.compile(r"^(?:验收|验证|测试|checks?\b|verification\b|acceptance\b|tests?\b)", re.I)
_WORK = re.compile(r"^(?:下一步|待办|待完成|实施(?:步骤|计划|任务|清单)|开发任务|任务|工作项|todos?\b|tasks?\b|next steps?\b)", re.I)
_DONE = re.compile(r"^(?:已完成|已实现|completed|done)\s*[:：]?$", re.I)
_MARKER = re.compile(r"^PLAN_(ACTIVE|DONE|REOPEN)\s*[:：]\s*(\d{1,7}(?:\s*[,，]\s*\d{1,7})*)\s*$")


def revision(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def plan_index(text: str, multi: bool) -> dict:
    """Keep only real checklists and work/acceptance lists, excluding prose and examples."""
    stage, stage_no = (0 if multi else 1), 0
    headings, items = [], []
    section = ""
    fence = FenceTracker()
    for number, line in enumerate(text.split("\n"), 1):
        if fence.feed(line):
            continue
        if fence.active:
            continue
        if STAGE_HDR_RE.match(line):
            stage_no += 1
            stage = stage_no if multi else 1
            headings.append(number)
            section = "work"
            continue
        if multi and H2_RE.match(line):
            stage = 0
        heading = _HEADING.match(line)
        if heading:
            name = re.sub(r"^\d+(?:\.\d+)*[.、)）\s]+", "", heading[2].strip().strip("*"))
            if _DONE.match(name):
                section = "done"
            elif _CHECK.match(name):
                section = "check"
            elif _WORK.match(name):
                section = "work"
            else:
                section = ""
            continue
        item = _LIST.match(line)
        if not item or (item[1] is None and not section):
            continue
        items.append({
            "line": number, "stage": stage, "kind": "check" if section == "check" else "work",
            "checked": item[1] in ("X", "x") or (item[1] is None and section == "done"),
        })
    return {"revision": revision(text), "headings": headings, "items": items}


def progress_prompt(lines: list[str], index: dict, stage: int, role: str, kind: str) -> tuple[str, set[int]]:
    """List only applicable items. The agent never edits the source plan to mark progress."""
    if kind in ("say", "remind"):
        return "", set()
    rows, allowed = [], set()
    for item in index["items"]:
        if item["stage"] != stage or item["checked"]:
            continue
        if role == "implementer" and item["kind"] == "check":
            continue
        if kind == "tests" and item["kind"] != "check":
            continue
        n = item["line"]
        allowed.add(n)
        rows.append(f"{n} {lines[n - 1].strip()[:96]}")
        if len(rows) == 100:
            break
    if not rows:
        return "", set()
    note = (
        "\n\n【方案进度】以下数字为当前阶段的条目编号。不要为标记进度而修改方案文件或执行额外命令。"
        "若支持中途发消息，开始某项时可单独一行输出 PLAN_ACTIVE: 编号。"
    )
    if kind != "tests":
        action = "已经实施" if role == "implementer" else "已经独立验证通过"
        note += (
            f"在最终汇报的状态或结论行之前，单独一行用 PLAN_DONE: 编号,编号 列出本轮{action}的条目。"
            "需要返工的条目用 PLAN_REOPEN: 编号,编号。只列你本轮确认的条目，不要照抄其他角色的编号，无对应项可省略。"
        )
    return note + "保留原有汇报格式和规定的最后一行。\n" + "\n".join(rows) + "\n", allowed


def reported_items(text: str, allowed: set[int]) -> dict[str, list[int]]:
    """Only standalone, in-scope markers outside code fences are meaningful."""
    result = {}
    fence = FenceTracker()
    for line in text.splitlines():
        if fence.feed(line):
            continue
        if fence.active or len(line) > 600:
            continue
        match = _MARKER.fullmatch(line.strip())
        if match:
            field = match[1].lower()
            numbers = [int(n) for n in re.split("[,，]", match[2])]
            valid = [n for n in numbers if n in allowed]
            if valid:
                result[field] = list(dict.fromkeys([*result.get(field, []), *valid]))
    return result
