"""配置、方案解析、提示词模板与任务状态文件（.duet/state.json、pending.md）。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .adapters import ADAPTERS
from .common import CN, ROLES, TOOL_DIR, _lock, die

DEFAULT_CONFIG = {
    "implementer": {"cli": "claude", "model": "", "args": None},
    "verifier": {"cli": "codex", "model": "", "args": None},
    "max_rounds": 5,
    "tests_dir": "acceptance_tests",
    "inline_limit": 12000,
    "turn_timeout_sec": 3600,
    "cli_retries": 2,
    "retry_delay_sec": 3,
}

STATUS_RE = re.compile(r"STATUS\s*[:：]\s*\**\s*(READY|BLOCKED)", re.I)

VERDICT_RE = re.compile(r"VERDICT\s*[:：]\s*\**\s*(PASS|FAIL|BLOCKED)", re.I)

TESTS_RE = re.compile(r"TESTS\s*[:：]\s*\**\s*READY", re.I)

STAGE_HDR_RE = re.compile(r"^##(?!#)\s*(?:阶段|phase|stage)\s*(\d+)\s*[:：.、\-—]?\s*(.*)$", re.I)

H2_RE = re.compile(r"^##(?!#)")

REMIND_MSG = (
    "编排器未能在你的上一条回复中找到结论行。请仅按「验证结论」格式重新给出结论，"
    "最后一行必须是 `VERDICT: PASS`、`VERDICT: FAIL` 或 `VERDICT: BLOCKED` 之一。"
)


def last_match(rx, text):
    m = rx.findall(text or "")
    return m[-1].upper() if m else None


# 结论行允许带 Markdown 装饰，如 `**VERDICT: PASS**`、"- VERDICT: FAIL"、"> VERDICT: BLOCKED"
_LINE_PREFIX = r"^\s*[`*_>#\-\s]*"


def final_marker(rx, text):
    """取报告真正的结论行，而不是全文最后一次出现的标记。

    查找顺序：最后一个非空行（标记在行首）→ 自下而上第一个行首标记 → 最后一个非空行中的任意位置
    → 全文最后一次出现。这样，结尾的展望性文字（如"相信下一轮会得到 VERDICT: PASS"）不会盖过
    上方真正的 `VERDICT: FAIL`。
    """
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return None
    start_rx = re.compile(_LINE_PREFIX + rx.pattern, rx.flags)
    for ln in reversed(lines):
        m = start_rx.search(ln)
        if m:
            return m.group(1).upper()
    found = rx.findall(lines[-1])
    if found:
        return found[-1].upper()
    return last_match(rx, text)


# ───────────────────────────── 配置与状态 ─────────────────────────────


def load_config(duet_dir: Path, args=None):
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    f = duet_dir / "config.json"
    if f.exists():
        user = json.loads(f.read_text(encoding="utf-8"))
        for k, v in user.items():
            if k in ROLES and isinstance(v, dict):
                cfg[k].update(v)
            elif not k.startswith("_"):
                cfg[k] = v
    for role, opt in (("implementer", getattr(args, "impl", None)), ("verifier", getattr(args, "verify", None))):
        if opt:  # 形如 claude 或 codex:gpt-5（加冒号且留空如 claude: 表示清除模型用默认）
            cli, sep, model = opt.partition(":")
            if cli != cfg[role]["cli"]:
                cfg[role] = {"cli": cli, "model": "", "args": None}
            if sep:
                cfg[role]["model"] = model
    for role in ROLES:
        if cfg[role]["cli"] not in ADAPTERS:
            die(f"不支持的 cli: {cfg[role]['cli']}（可选 {', '.join(ADAPTERS)}）")
    return cfg


def prompt_file(duet_dir: Path, name):
    for p in (duet_dir / "prompts" / name, TOOL_DIR / "prompts" / name):
        if p.exists():
            return p.read_text(encoding="utf-8")
    die(f"缺少提示词模板 {name}")


def render(tpl, **kw):
    return (
        re.sub(
            r"\{\{(\w+)\}\}",
            lambda m: str(kw[m.group(1)]) if m.group(1) in kw else m.group(0),
            tpl,
        ).strip()
        + "\n"
    )


def parse_stages(plan_text: str) -> list[dict]:
    stages: list[dict] = []
    in_fence = False
    cur_title: str | None = None
    buf: list[str] = []
    for line in plan_text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            if cur_title is not None:
                buf.append(line)
            continue
        if not in_fence and STAGE_HDR_RE.match(line):
            if cur_title is not None:
                stages.append({"title": cur_title, "text": "\n".join(buf).strip()})
            cur_title = line.lstrip("#").strip()
            buf = [line]
        elif not in_fence and H2_RE.match(line) and cur_title is not None:
            stages.append({"title": cur_title, "text": "\n".join(buf).strip()})
            cur_title, buf = None, []
        elif cur_title is not None:
            buf.append(line)
    if cur_title is not None:
        stages.append({"title": cur_title, "text": "\n".join(buf).strip()})
    return stages if len(stages) >= 2 else []


def resolve_plan(wd: Path, plan_arg: str) -> Path:
    p = Path(plan_arg)
    return p.resolve() if p.is_absolute() else (wd / p).resolve()


# ───────────────────────────── 命令 ─────────────────────────────


def new_state(plan: Path, plan_text: str | None = None):
    """新建任务状态。方案正文在此刻冻结进 state（plan_text），之后续跑不再读取方案文件。"""
    text = plan.read_text(encoding="utf-8") if plan_text is None else plan_text
    stages = [s["title"] for s in parse_stages(text)]
    return {
        "plan": str(plan),
        "plan_text": text,
        "phase": "bootstrap",
        "status": "running",
        "round": 0,
        "stage": 1,
        "stages": stages,
        "stage_log": [],
        "agents": {},
        "models": {},
        "sessions": {},
        "boot": {},
        "pending": None,
        "waiting": None,
        "blocked_role": None,
        "usage": {},
    }


def load_state(dd: Path):
    f = dd / "state.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def save_state(dd: Path, st: dict):
    with _lock:
        dd.mkdir(parents=True, exist_ok=True)
        tmp = dd / "state.json.tmp"
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(dd / "state.json")
        p = st.get("pending")
        pf = dd / "pending.md"
        if p:
            pf.write_text(f"<!-- → {CN[p['role']]} · 第 {p['round']} 轮 -->\n{p['msg']}", encoding="utf-8")
        elif pf.exists():
            pf.unlink()


def read_note(s):
    if s and s.startswith("@"):
        return Path(s[1:]).read_text(encoding="utf-8").strip()
    return s
