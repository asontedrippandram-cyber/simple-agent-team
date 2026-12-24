"""Find project plans without creating or modifying project files."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ..state import FenceTracker

_DOC_DIRS = {"doc", "docs", "plan", "plans", "documentation", "文档", "项目文档", "计划", "方案", "规划"}
_SKIP_DIRS = {"node_modules", "vendor", "build", "dist", "archive", "archives", "归档", "备份", "__pycache__"}
_PLAN = re.compile(r"(?<![a-z])plans?(?![a-z])|计划|方案")
_IMPL = re.compile(r"(?<![a-z])(?:implementation|implement|impl|development|execution)(?![a-z])|实施|实现|开发|执行")
_VERIFY = re.compile(r"(?<![a-z])(?:verification|verify|validation|testing|tests?|acceptance|qa)(?![a-z])|验证|测试|验收")
_SEPARATOR = re.compile(r"[\W_]+", re.UNICODE)


@dataclass(frozen=True)
class Candidate:
    name: str
    role: str
    topic: str

    @property
    def rank(self) -> tuple[int, int]:
        if self.name.casefold() == "plan.md":
            return (0, 0)
        priority = {"combined": 1, "implementation": 2, "plan": 3, "verification": 4}
        return (priority[self.role], self.name.count("/"))


def _role(title: str) -> str:
    title = title.casefold()
    has_plan = _PLAN.search(title)
    impl, verify = _IMPL.search(title), _VERIFY.search(title)
    if not has_plan and not re.fullmatch(r"implementation|verification|validation|(?:项目)?(?:实施|验证|验收)", title):
        return ""
    if impl and verify:
        return "combined"
    if impl:
        return "implementation"
    if verify:
        return "verification"
    return "plan"


def _topic(stem: str) -> str:
    # Pair e.g. 01-支付-实施计划 and 02-支付-验证计划, never 支付 and 退款.
    value = re.sub(r"^\d+[\W_]+", "", stem.casefold())
    for pattern in (_PLAN, _IMPL, _VERIFY):
        value = pattern.sub("", value)
    value = _SEPARATOR.sub("", value)
    return "" if value in {"项目", "project"} else value


def _heading_match(path: Path) -> tuple[str, str]:
    # Look for explicit headings, not mentions in prose or Markdown examples.
    if path.stem.casefold() in {"agents", "changelog", "contributing", "claude"}:
        return "", ""
    with path.open("rb") as f:
        prefix = f.read(16384).decode("utf-8-sig", errors="replace")
    roles = {}
    fence = FenceTracker()
    for line in prefix.splitlines():
        if fence.feed(line):
            continue
        if not fence.active and (m := re.match(r"^#{1,2}\s+(.{1,100})$", line)):
            label = m[1].strip()
            if _PLAN.search(label.casefold()):
                roles.setdefault(_role(label), _topic(label))
    if "combined" in roles or {"implementation", "verification"} <= roles.keys():
        return "combined", ""
    if path.stem.casefold() == "readme":
        return "", ""
    return next(((r, roles[r]) for r in ("implementation", "verification") if r in roles), ("", ""))


def discover(wd: Path) -> list[Candidate]:
    """Scan the root and at most three directory levels under documentation roots."""
    candidates = []
    queue = [(wd, 0)]
    probes = 0
    for directory, depth in queue:
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            continue
        for path in entries:
            if path.name.startswith(".") or path.is_symlink():
                continue
            key = path.name.casefold()
            if path.is_dir():
                allowed = key in _DOC_DIRS if not depth else key not in _SKIP_DIRS
                if allowed and depth < 3 and len(queue) < 128:
                    queue.append((path, depth + 1))
                continue
            if path.suffix.lower() != ".md" or not path.is_file():
                continue
            name = path.relative_to(wd).as_posix()
            stem = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1-\2", path.stem)
            stem = re.sub(r"([a-z])([A-Z])", r"\1-\2", stem)
            role = _role(stem)
            topic = _topic(stem)
            if not role and probes < 256:
                probes += 1
                try:
                    role, topic = _heading_match(path)
                except OSError:
                    continue
            if not role and (path.parent == wd / "plans" or (not depth and path.name.startswith("PLAN"))):
                role, topic = "plan", _topic(path.stem)
            if role:
                candidates.append(Candidate(name, role, topic))
    return sorted(candidates, key=lambda p: (p.rank, p.name))


def companion(primary: Candidate, candidates: list[Candidate]) -> str | None:
    if primary.role not in ("implementation", "plan"):
        return None
    matches = [p for p in candidates if p.role == "verification" and p.topic == primary.topic]
    local = [p for p in matches if Path(p.name).parent == Path(primary.name).parent]
    if len(local) == 1:
        return local[0].name
    if len(matches) == 1 and sum(p.topic == primary.topic and p.role != "verification" for p in candidates) == 1:
        return matches[0].name
    return None
