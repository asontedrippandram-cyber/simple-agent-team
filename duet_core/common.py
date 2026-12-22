"""常量、异常与通用小工具。"""

from __future__ import annotations

import threading
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent  # 项目根目录（prompts/、ui/、topics/ 所在处）

ROLES = ("implementer", "verifier")

CN = {"implementer": "实施者", "verifier": "验证者"}

ALIAS = {
    "implementer": "implementer",
    "impl": "implementer",
    "a": "implementer",
    "verifier": "verifier",
    "verify": "verifier",
    "b": "verifier",
}

_lock = threading.RLock()


class DuetError(Exception):
    def __init__(self, msg: str, code: int = 1):
        super().__init__(msg)
        self.code = code


class LockError(DuetError):
    def __init__(self, msg: str, info: dict | None = None):
        super().__init__(msg, code=1)
        self.info = info or {}


class TurnError(Exception):
    pass


class Cancelled(Exception):
    pass


def out(*a):
    with _lock:
        print(*a, flush=True)


def die(msg, code=1):
    raise DuetError(str(msg), code=code)


def fmt_k(n):
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def fmt_usage(u):
    if not u:
        return "用量未知"
    hit = (u["cached"] / u["in"] * 100) if u["in"] else 0
    return f"输入 {fmt_k(u['in'])}（缓存命中 {hit:.0f}%）· 输出 {fmt_k(u['out'])}"


def extract_detail(inp) -> str:
    if not isinstance(inp, dict):
        return " ".join(str(inp or "").split())[:200]
    d = ""
    for k in ("command", "file_path", "path", "paths", "pattern", "description", "url"):
        if inp.get(k):
            d = inp[k]
            break
    return " ".join(str(d).split())[:200]
