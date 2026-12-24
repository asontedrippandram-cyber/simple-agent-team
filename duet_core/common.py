"""常量、异常与通用小工具。"""

from __future__ import annotations

import os
import shutil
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
    for k in (
        "command",
        "CommandLine",
        "file_path",
        "FilePath",
        "TargetFile",
        "AbsolutePath",
        "Path",
        "path",
        "paths",
        "DirectoryPath",
        "SearchPath",
        "pattern",
        "Pattern",
        "Query",
        "query",
        "toolSummary",
        "description",
        "url",
        "Url",
    ):
        if inp.get(k):
            d = inp[k]
            break
    return " ".join(str(d).split())[:200]


def safe_is_dir(p: Path) -> bool:
    try:
        return p.is_dir()
    except OSError:
        return False


def safe_is_file(p: Path) -> bool:
    try:
        return p.is_file()
    except OSError:
        return False


def safe_exists(p: Path) -> bool:
    try:
        return p.exists()
    except OSError:
        return False


def search_path() -> str:
    """Include common user CLI install locations that macOS Finder's minimal PATH omits."""
    home = Path.home()
    folders = [p for p in os.get_exec_path() if os.path.isabs(p)]
    folders.extend(
        str(home / d)
        for d in (
            ".local/bin",
            "bin",
            ".npm-global/bin",
            ".opencode/bin",
            ".bun/bin",
            ".volta/bin",
            "Library/pnpm",
            ".local/share/pnpm",
        )
    )
    folders.extend(["/opt/homebrew/bin", "/usr/local/bin"])
    try:
        nvm_nodes = home / ".nvm/versions/node"
        if safe_is_dir(nvm_nodes):
            folders.extend(str(d) for d in sorted(nvm_nodes.glob("*/bin"), reverse=True))
    except OSError:
        pass
    return os.pathsep.join(dict.fromkeys(folders))


def which(bin_name: str, extra_path: str | None = None) -> str | None:
    """Resolve an executable path, consulting search_path() when no directory separator is given."""
    if not bin_name:
        return None
    if os.path.sep in bin_name or (os.path.altsep and os.path.altsep in bin_name):
        p = Path(bin_name).expanduser()
        try:
            if p.is_file() and os.access(p, os.X_OK):
                return os.path.abspath(str(p))
        except OSError:
            return None
        return None
    return shutil.which(bin_name, path=extra_path if extra_path is not None else search_path())
