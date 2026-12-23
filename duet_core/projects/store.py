"""项目注册表与全局设置（~/.duet）、新建项目、目录浏览与任务前的检查点提交。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from ..adapters import ADAPTERS
from ..common import TOOL_DIR
from ..gitops import exclude_from_git

ROUND_FILE_RE = re.compile(r"^(P\d+-)?R\d{2}-[a-z-]+(-\d+)?(\.in)?\.md$")

PROJ_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

HIST_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}(?:-\d+)?$")

CHECK_NAME_RE = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff._ -]{0,47}$")

BLANK_PLAN = (
    "# 方案标题\n\n"
    "## 目标\n描述要实现的功能与接口。\n\n"
    "## 验收标准与运行命令\n- 运行命令：`python3 -m unittest discover -s acceptance_tests`\n"
)

MULTISTAGE_PLAN = (
    "# 多阶段方案标题\n\n## 0. 通用约定\n模块路径与约束。\n\n"
    "## 阶段 1：核心结构\n实现核心数据结构与基础功能。\n\n"
    "## 阶段 2：完整逻辑与命令行\n补全边界条件与测试运行命令：`python3 -m unittest`\n"
)

_store_lock = threading.RLock()


class StoreError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def duet_home() -> Path:
    base = os.environ.get("DUET_HOME")
    p = Path(base).expanduser() if base else (Path.home() / ".duet")
    p.mkdir(parents=True, exist_ok=True)
    return p.resolve()


def _atomic_write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def project_id_for(path: Path) -> str:
    return hashlib.sha1(str(path.resolve()).encode("utf-8")).hexdigest()[:10]


def load_settings() -> dict:
    with _store_lock:
        f = duet_home() / "settings.json"
        default = {
            "roots": [str((Path.home() / "workspaces").expanduser())],
            "default_impl": "claude",
            "default_verify": "codex",
            "notifications": True,
            "recent_models": {},
            "model_options": {},
        }
        if not f.exists():
            return default
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default
        if not isinstance(data, dict):
            return default
        default.update({k: v for k, v in data.items() if k in default})
        if not isinstance(default["roots"], list) or not default["roots"]:
            default["roots"] = [str((Path.home() / "workspaces").expanduser())]
        if not isinstance(default["recent_models"], dict):
            default["recent_models"] = {}
        if not isinstance(default["model_options"], dict):
            default["model_options"] = {}
        return default


def save_settings(body: dict) -> dict:
    with _store_lock:
        cur = load_settings()
        if "roots" in body:
            roots = body["roots"]
            if not isinstance(roots, list) or not roots or not all(isinstance(r, str) and r.strip() for r in roots):
                raise StoreError(400, "项目根目录列表必须为非空字符串数组")
            cur["roots"] = [str(Path(r.strip()).expanduser().resolve()) for r in roots]
        for k in ("default_impl", "default_verify"):
            if k in body:
                if body[k] not in ADAPTERS:
                    raise StoreError(400, f"不支持的默认 CLI：{body[k]}")
                cur[k] = body[k]
        if "notifications" in body:
            cur["notifications"] = bool(body["notifications"])
        if "model_options" in body:
            mo = body["model_options"]
            if not isinstance(mo, dict):
                raise StoreError(400, "model_options 必须为对象")
            for cli, lst in mo.items():
                if cli not in ADAPTERS:
                    continue
                if not isinstance(lst, list) or not all(isinstance(x, str) for x in lst):
                    raise StoreError(400, f"model_options.{cli} 必须为字符串数组")
                seen, clean = set(), []
                for x in lst:
                    s = x.strip()
                    if s and s not in seen:
                        seen.add(s)
                        clean.append(s)
                cur["model_options"][cli] = clean
        _atomic_write_json(duet_home() / "settings.json", cur)
        return cur


def record_recent_model(cli: str, model: str) -> None:
    if not cli or not model:
        return
    with _store_lock:
        st = load_settings()
        lst = [m for m in st["recent_models"].get(cli, []) if m != model]
        lst.insert(0, model)
        st["recent_models"][cli] = lst[:8]
        _atomic_write_json(duet_home() / "settings.json", st)


def allowed_roots() -> list[Path]:
    return [Path(r).expanduser().resolve() for r in load_settings()["roots"]]


def is_under_roots(target: Path, roots: list[Path]) -> bool:
    t = target.resolve()
    return any(t == r or r in t.parents for r in roots)


def load_projects() -> list[dict]:
    with _store_lock:
        f = duet_home() / "projects.json"
        if not f.exists():
            return []
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            return [x for x in data if isinstance(x, dict) and x.get("path")] if isinstance(data, list) else []
        except (OSError, ValueError):
            return []


def _save_projects(items: list[dict]) -> None:
    with _store_lock:
        _atomic_write_json(duet_home() / "projects.json", items)


def register_project(path: Path, allow_outside_roots: bool = False) -> dict:
    p = path.expanduser().resolve()
    if not p.is_dir():
        raise StoreError(400, f"目录不存在：{p}")
    if not allow_outside_roots and not is_under_roots(p, allowed_roots()):
        raise StoreError(403, "目录不在已允许的项目根目录之下")
    pid = project_id_for(p)
    now = time.time()
    with _store_lock:
        items = load_projects()
        found = next((x for x in items if x["id"] == pid or Path(x["path"]).resolve() == p), None)
        if found:
            found["id"], found["path"], found["name"], found["last_opened"] = pid, str(p), p.name, now
            entry = found
        else:
            entry = {"id": pid, "path": str(p), "name": p.name, "last_opened": now}
            items.insert(0, entry)
        items.sort(key=lambda x: x.get("last_opened", 0), reverse=True)
        _save_projects(items)
        return dict(entry)


def unregister_project(pid: str) -> bool:
    """从项目注册表移除指定项目（不删除磁盘上的任何文件）。"""
    with _store_lock:
        items = load_projects()
        kept = [x for x in items if x.get("id") != pid]
        if len(kept) == len(items):
            return False
        _save_projects(kept)
        return True


def is_git_repo(workdir: Path) -> bool:
    try:
        r = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=workdir, capture_output=True, text=True, timeout=3)
        return r.returncode == 0 and r.stdout.strip() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def create_project(body: dict) -> dict:
    name = str(body.get("name") or "").strip()
    if not name or not PROJ_NAME_RE.match(name) or ".." in name:
        raise StoreError(400, "项目名称非法（仅支持字母、数字、点、下划线和短横线）")
    roots = allowed_roots()
    root_arg = body.get("root")
    if root_arg:
        root = Path(str(root_arg)).expanduser().resolve()
        if root not in roots:
            raise StoreError(403, "指定的根目录不在允许列表中")
    else:
        root = roots[0]
    root.mkdir(parents=True, exist_ok=True)
    target = (root / name).resolve()
    if target.parent != root:
        raise StoreError(400, "非法项目路径")
    if target.exists():
        raise StoreError(409, f"目录已存在：{name}")
    target.mkdir(parents=True, exist_ok=False)

    tpl = str(body.get("template") or "").strip()
    if tpl == "cron-next":
        src = TOOL_DIR / "topics" / "cron-next" / "PLAN.md"
        if not src.is_file():
            raise StoreError(500, "缺少内置模板 topics/cron-next/PLAN.md")
        shutil.copyfile(src, target / "PLAN.md")
    elif tpl == "blank":
        (target / "PLAN.md").write_text(BLANK_PLAN, encoding="utf-8")
    elif tpl == "multistage":
        (target / "PLAN.md").write_text(MULTISTAGE_PLAN, encoding="utf-8")
    elif tpl:
        raise StoreError(400, f"未知模板：{tpl}")

    if body.get("init_git", True):
        git_init_repo(target)
    return register_project(target, allow_outside_roots=True)


def git_init_repo(workdir: Path) -> dict:
    if not is_git_repo(workdir):
        subprocess.run(["git", "init", "-q"], cwd=workdir, check=True, capture_output=True, timeout=10)
    if not any(p.name != ".git" for p in workdir.iterdir()):
        (workdir / ".gitkeep").write_text("", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=workdir, check=True, capture_output=True, timeout=10)
    r = subprocess.run(
        ["git", "-c", "user.name=duet", "-c", "user.email=duet@local", "commit", "-qm", "init"],
        cwd=workdir,
        capture_output=True,
        text=True,
        timeout=10,
    )
    exclude_from_git(workdir)
    return {"ok": True, "git": True, "committed": r.returncode == 0}


def _git_commit(workdir: Path, message: str) -> tuple[bool, str]:
    """用仓库配置的提交者身份提交；仅在仓库没有配置身份时才退回 duet 的占位身份。"""
    r = subprocess.run(["git", "commit", "-qm", message], cwd=workdir, capture_output=True, text=True, timeout=20)
    combined = r.stdout + r.stderr
    if r.returncode != 0 and ("tell me who you are" in combined.lower() or "empty ident" in combined.lower()):
        r = subprocess.run(
            ["git", "-c", "user.name=duet", "-c", "user.email=duet@local", "commit", "-qm", message],
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=20,
        )
        combined = r.stdout + r.stderr
    return r.returncode == 0, combined.strip()


def git_quick_commit(workdir: Path, message: str = "checkpoint before duet") -> dict:
    """任务开始前的检查点提交。

    已暂存的改动先单独成一个提交（保留用户的拆分意图与提交者身份），其余改动再作为检查点提交；
    两步都不会留下未提交的内容。
    """
    if not is_git_repo(workdir):
        raise StoreError(400, "当前目录不是 git 仓库")
    exclude_from_git(workdir)
    commits, details = 0, []
    staged = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=workdir, capture_output=True, text=True, timeout=10)
    if staged.returncode != 0:
        ok, detail = _git_commit(workdir, "checkpoint: staged changes before duet")
        if ok:
            commits += 1
        elif "nothing to commit" not in detail.lower():
            details.append(detail)
    dirty = subprocess.run(
        ["git", "status", "--porcelain"], cwd=workdir, capture_output=True, text=True, timeout=10
    ).stdout.strip()
    if dirty:
        subprocess.run(["git", "add", "-A"], cwd=workdir, check=True, capture_output=True, timeout=10)
        ok, detail = _git_commit(workdir, message)
        if ok:
            commits += 1
        else:
            details.append(detail)
    return {"ok": True, "committed": commits > 0, "commits": commits, "detail": "\n".join(details)}


def list_dirs(root_arg: str = "", rel: str = "") -> dict:
    roots = allowed_roots()
    if root_arg:
        root = Path(root_arg).expanduser().resolve()
        if root not in roots:
            raise StoreError(403, "根目录不在允许列表中")
    else:
        root = roots[0]
    if ".." in rel.split("/") or rel.startswith("/"):
        raise StoreError(400, "非法相对路径")
    cur = (root / rel).resolve() if rel else root
    if not is_under_roots(cur, [root]):
        raise StoreError(403, "路径越界")
    dirs = []
    if cur.is_dir():
        for p in sorted(cur.iterdir(), key=lambda x: x.name.lower()):
            if p.is_dir() and not p.name.startswith("."):
                dirs.append({"name": p.name, "path": str(p), "is_git": (p / ".git").exists()})
    return {"root": str(root), "rel": rel, "path": str(cur), "roots": [str(r) for r in roots], "dirs": dirs}
