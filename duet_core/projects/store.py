"""项目注册表与全局设置（~/.duet）、新建项目、目录浏览与任务前的检查点提交。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from ..adapters import ADAPTERS
from ..common import TOOL_DIR, safe_exists, safe_is_dir
from ..gitops import exclude_from_git
from ..locking import read_lock
from .planner_tools import CONFIGURED_MODEL, PLANNER_TOOLS, planner_command

ROUND_FILE_RE = re.compile(r"^(P\d+-)?R\d{2,}-[a-z-]+(-\d+)?(\.in)?\.md$")

PROJ_NAME_RE = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff._-]{0,63}$")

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
    def __init__(self, status: int, message: str, detail: str = ""):
        super().__init__(message)
        self.status, self.message, self.detail = status, message, detail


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
            "planner": None,
            "planner_timeout_sec": 600,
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


def validate_planner(value) -> dict:
    cli = value.get("cli") if isinstance(value, dict) else None
    if not isinstance(cli, str) or cli not in PLANNER_TOOLS:
        raise StoreError(400, "请先在全局设置中配置项目分析模型")
    model = value.get("model")
    if not isinstance(model, str) or not re.fullmatch(r"[^\s\x00-\x1f-][^\s\x00-\x1f]{0,199}", model.strip()):
        raise StoreError(400, "请指定项目分析使用的模型 ID")
    if PLANNER_TOOLS[cli].configured_model != (model.strip() == CONFIGURED_MODEL):
        raise StoreError(400, "模型选项与当前工具不匹配，请重新选择")
    if not planner_command(cli):
        raise StoreError(400, f"找不到 {PLANNER_TOOLS[cli].label}，请重新扫描并选择本机 AI 工具")
    return {"cli": cli, "model": model.strip()}


def save_settings(body: dict) -> dict:
    with _store_lock:
        cur = load_settings()
        if "roots" in body:
            roots = body["roots"]
            if not isinstance(roots, list) or not roots or not all(isinstance(r, str) and r.strip() for r in roots):
                raise StoreError(400, "项目根目录列表必须为非空字符串数组")
            resolved_roots: list[str] = []
            for r in roots:
                rp = Path(r.strip()).expanduser().resolve()
                reason = _protected_root_reason(rp)
                if reason:
                    raise StoreError(400, f"不允许将受保护目录加入允许的项目根目录：{rp}（{reason}）")
                s = str(rp)
                if s not in resolved_roots:
                    resolved_roots.append(s)
            cur["roots"] = resolved_roots
        for k in ("default_impl", "default_verify"):
            if k in body:
                if body[k] not in ADAPTERS:
                    raise StoreError(400, f"不支持的默认 CLI：{body[k]}")
                cur[k] = body[k]
        if "planner" in body:
            cur["planner"] = validate_planner(body["planner"])
        if "planner_timeout_sec" in body:
            val = body["planner_timeout_sec"]
            if isinstance(val, bool) or not isinstance(val, int) or not (60 <= val <= 3600):
                raise StoreError(400, "AI 分析超时（秒）必须为 60~3600 的整数")
            cur["planner_timeout_sec"] = val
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


def planning_record(wd: Path) -> dict:
    pid = project_id_for(wd)
    return next((p.get("ai_plan") or {} for p in load_projects() if p.get("id") == pid), {})


def record_ai_plan(wd: Path, record: dict) -> None:
    with _store_lock:
        items = load_projects()
        for entry in items:
            if entry.get("id") == project_id_for(wd):
                entry["ai_plan"] = record
                _save_projects(items)
                return


def project_directory_id(path: Path) -> str:
    """Bind the confirmation to the directory shown in the project list."""
    try:
        st = path.stat()
    except OSError:
        return ""
    return f"{st.st_dev}:{st.st_ino}"


def _move_to_trash(path: Path) -> None:
    # Only native trash operations. Never fall back to recursive deletion.
    command = ["/usr/bin/trash"] if sys.platform == "darwin" else ["/usr/bin/gio", "trash"]
    try:
        subprocess.run([*command, str(path)], check=True, capture_output=True, timeout=30)
    except FileNotFoundError as e:
        raise StoreError(501, "本机缺少系统废纸篓工具，可取消勾选，仅从列表移除项目。") from e
    except (OSError, subprocess.SubprocessError) as e:
        raise StoreError(409, "无法将工程移到废纸篓，请检查目录权限和占用情况。") from e
    if path.exists() or path.is_symlink():
        raise StoreError(409, "原目录仍然存在，已保留项目记录。")


def _trash_project(path: Path, pid: str, directory_id: str, others: list[Path]) -> None:
    if (not path.is_dir() or path.resolve() != path or project_id_for(path) != pid
            or not directory_id or project_directory_id(path) != directory_id):
        raise StoreError(409, "工程目录已变更，请刷新页面后重新确认。")
    roots = allowed_roots()
    home = Path.home().resolve()
    protected = [*roots, home, TOOL_DIR.resolve(), duet_home()]
    if (not is_under_roots(path, roots) or path.is_mount()
            or (path.parent == home and path.name in _SENSITIVE_HOME_DIRS)
            or any(path == p or path in p.parents for p in protected)):
        raise StoreError(403, "该目录受保护或超出允许的项目范围，只能从列表移除。")
    if any(path == p or path in p.parents for p in others):
        raise StoreError(409, "该目录还包含其他已登记项目，只能从列表移除。")
    _move_to_trash(path)


def unregister_project(pid: str, *, directory_id: str | None = None,
                       extra_paths: dict[str, Path] | None = None) -> bool:
    """Default to registry removal only. Resolve disk targets exclusively on the server."""
    with _store_lock:
        items = load_projects()
        extra = extra_paths or {}
        entry = next((x for x in items if x.get("id") == pid), None)
        if not entry and pid not in extra:
            return False
        path = Path(entry["path"]) if entry else extra[pid]
        if read_lock(path / ".duet"):
            raise StoreError(409, "项目正在运行，请先停止任务。")
        kept = [x for x in items if x.get("id") != pid]
        if directory_id is not None:
            others = [Path(x["path"]).resolve() for x in kept]
            others.extend(p for key, p in extra.items() if key != pid)
            _trash_project(path, pid, directory_id, others)
        if entry:
            try:
                _save_projects(kept)
            except OSError as e:
                msg = "工程已移到废纸篓，但项目列表保存失败。" if directory_id else "项目列表保存失败。"
                raise StoreError(500, msg) from e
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
        raise StoreError(400, "项目名称非法（仅支持汉字、字母、数字、点、下划线和短横线）")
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
    tpl = str(body.get("template") or "").strip()
    if target.exists():
        if tpl == "auto" and target.is_dir() and not (root / name).is_symlink():
            # Existing directories must never get a template, git add or initial commit.
            return register_project(target)
        raise StoreError(409, f"目录已存在：{name}")
    target.mkdir(parents=True, exist_ok=False)

    if tpl == "cron-next":
        src = TOOL_DIR / "topics" / "cron-next" / "PLAN.md"
        if not src.is_file():
            raise StoreError(500, "缺少内置模板 topics/cron-next/PLAN.md")
        shutil.copyfile(src, target / "PLAN.md")
    elif tpl == "blank":
        (target / "PLAN.md").write_text(BLANK_PLAN, encoding="utf-8")
    elif tpl == "multistage":
        (target / "PLAN.md").write_text(MULTISTAGE_PLAN, encoding="utf-8")
    elif tpl and tpl != "auto":
        raise StoreError(400, f"未知模板：{tpl}")

    if body.get("init_git", True):
        git_init_repo(target)
    return register_project(target, allow_outside_roots=True)


def _git_err(e: Exception) -> StoreError:
    if isinstance(e, subprocess.CalledProcessError):
        detail = ((e.stderr or "") + "\n" + (e.stdout or "")).strip()
        return StoreError(500, f"Git 操作失败：{detail or e}")
    if isinstance(e, subprocess.TimeoutExpired):
        return StoreError(500, "Git 操作超时，请检查是否存在 .git/index.lock 或缓慢的 git hook")
    return StoreError(500, f"Git 操作失败：{e}")


def git_init_repo(workdir: Path) -> dict:
    workdir = workdir.resolve()
    try:
        # 仅当当前目录自身已有 .git 时复用；位于父仓库子目录时新建独立仓库，避免越界提交父仓库
        if not safe_exists(workdir / ".git"):
            subprocess.run(["git", "init", "-q"], cwd=workdir, check=True, capture_output=True, text=True, timeout=10)
        exclude_from_git(workdir)
        if not any(p.name not in (".git", ".duet") for p in workdir.iterdir()):
            (workdir / ".gitkeep").write_text("", encoding="utf-8")
        subprocess.run(["git", "add", "-A", "--", "."], cwd=workdir, check=True, capture_output=True, text=True, timeout=10)
        subprocess.run(
            ["git", "rm", "-rf", "--cached", "--ignore-unmatch", "--", ".duet", ":(glob)**/.duet/**"],
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=10,
        )
        r = subprocess.run(
            ["git", "-c", "user.name=duet", "-c", "user.email=duet@local", "commit", "-qm", "init"],
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise _git_err(e) from e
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
    """任务开始前的检查点提交（仅限当前项目目录，不越界提交父仓或兄弟项目）。

    已暂存的改动先单独成一个提交（保留用户的拆分意图与提交者身份），其余改动再作为检查点提交；
    始终剔除任意层级的 .duet 目录。
    """
    workdir = workdir.resolve()
    if not is_git_repo(workdir):
        raise StoreError(400, "当前目录不是 git 仓库")
    exclude_from_git(workdir)
    commits, details = 0, []
    try:
        top_r = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=workdir, capture_output=True, text=True, timeout=10
        )
        toplevel = Path(top_r.stdout.strip()).resolve() if top_r.returncode == 0 and top_r.stdout.strip() else workdir
        in_subdir = toplevel != workdir
        if in_subdir:
            outside = subprocess.run(
                ["git", "diff", "--cached", "--name-only", "--", ":(top)", ":(exclude)."],
                cwd=workdir,
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout.strip()
            if outside:
                raise StoreError(409, "父级 Git 仓库的其他目录存在已暂存改动，为避免误提交请先手动处理暂存区")
        subprocess.run(
            ["git", "rm", "-rf", "--cached", "--ignore-unmatch", "--", ".duet", ":(glob)**/.duet/**"],
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=10,
        )
        staged = subprocess.run(
            ["git", "diff", "--cached", "--quiet", "--", "."], cwd=workdir, capture_output=True, text=True, timeout=10
        )
        if staged.returncode != 0:
            ok, detail = _git_commit(workdir, "checkpoint: staged changes before duet")
            if ok:
                commits += 1
            elif "nothing to commit" not in detail.lower():
                details.append(detail)
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--", "."], cwd=workdir, capture_output=True, text=True, timeout=10
        ).stdout.strip()
        if dirty:
            subprocess.run(["git", "add", "-A", "--", "."], cwd=workdir, check=True, capture_output=True, text=True, timeout=10)
            subprocess.run(
                ["git", "rm", "-rf", "--cached", "--ignore-unmatch", "--", ".duet", ":(glob)**/.duet/**"],
                cwd=workdir,
                capture_output=True,
                text=True,
                timeout=10,
            )
            still_staged = subprocess.run(
                ["git", "diff", "--cached", "--quiet", "--", "."], cwd=workdir, capture_output=True, text=True, timeout=10
            )
            if still_staged.returncode != 0:
                ok, detail = _git_commit(workdir, message)
                if ok:
                    commits += 1
                elif "nothing to commit" not in detail.lower():
                    details.append(detail)
    except StoreError:
        raise
    except (OSError, subprocess.SubprocessError) as e:
        raise _git_err(e) from e
    return {"ok": True, "committed": commits > 0, "commits": commits, "detail": "\n".join(details)}


_SENSITIVE_HOME_DIRS = frozenset(
    {".ssh", ".gnupg", ".aws", ".kube", ".config", "Library", "Desktop", "Documents", "Downloads", "Applications", "Pictures", "Movies", "Music"}
)


def _protected_root_reason(path: Path) -> str:
    p = path.resolve()
    if p == Path("/") or p.parent == p or (p.is_mount() and p.parent == p):
        return "系统根目录受保护"
    home = Path.home().resolve()
    if p == home or p == home.parent:
        return "用户主目录及上层目录受保护"
    tool_dir = TOOL_DIR.resolve()
    if p == tool_dir or tool_dir in p.parents:
        return "Tandem 工具目录受保护"
    data_dir = duet_home()
    if p == data_dir or data_dir in p.parents:
        return "Tandem 数据目录受保护"
    return ""


def _protected_reason(path: Path) -> str:
    p = path.resolve()
    root_reason = _protected_root_reason(p)
    if root_reason:
        return f"{root_reason}，不能作为项目打开"
    home = Path.home().resolve()
    if p.parent == home and p.name in _SENSITIVE_HOME_DIRS:
        return "该系统/敏感主目录子目录受保护，请选择具体的项目目录"
    for entry in load_projects():
        rp = Path(entry["path"]).resolve()
        if rp != p and p in rp.parents:
            return "该目录包含其他已登记的项目，请选择具体的子目录"
    return ""


def resolve_dir(raw_path: str) -> dict:
    raw = str(raw_path or "").strip()
    if not raw:
        raise StoreError(400, "请输入目录路径")
    try:
        p = Path(raw).expanduser().resolve()
    except OSError as e:
        raise StoreError(403, f"无法访问路径：{e}") from e
    exists = safe_exists(p)
    is_dir = safe_is_dir(p)
    roots = allowed_roots()
    under = is_under_roots(p, roots)
    parent = p.parent
    suggested_root = str(p) if (parent == p or _protected_root_reason(parent)) else str(parent)
    prot_reason = _protected_reason(p)
    protected = bool(prot_reason)
    has_plan = False
    plan_name = ""
    git = False
    if is_dir and not protected:
        git = is_git_repo(p)
        try:
            from .plans import list_plans

            info = list_plans(p)
            plans = info.get("plans") or []
            has_plan = bool(plans)
            plan_name = str(info.get("default_plan") or (plans[0]["name"] if plans else ""))
        except (StoreError, OSError):
            pass
    return {
        "path": str(p),
        "exists": exists,
        "is_dir": is_dir,
        "under_roots": under,
        "suggested_root": suggested_root,
        "is_git": git,
        "has_plan": has_plan,
        "plan_name": plan_name,
        "protected": protected,
        "protected_reason": prot_reason,
    }


def picker_available() -> bool:
    if sys.platform == "darwin":
        return bool(shutil.which("osascript"))
    if sys.platform.startswith("linux"):
        return bool(shutil.which("zenity"))
    return False


def pick_directory() -> dict:
    if sys.platform == "darwin" and shutil.which("osascript"):
        cmd = ["osascript", "-e", 'POSIX path of (choose folder with prompt "选择项目目录")']
    elif sys.platform.startswith("linux") and shutil.which("zenity"):
        cmd = ["zenity", "--file-selection", "--directory", "--title=选择项目目录"]
    else:
        raise StoreError(501, "当前环境不支持系统目录选择框，请直接粘贴路径或逐层浏览")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired as e:
        raise StoreError(408, "目录选择已超时") from e
    except OSError as e:
        raise StoreError(500, f"无法打开系统目录选择框：{e}") from e
    if r.returncode != 0:
        return {"cancelled": True}
    chosen = (r.stdout or "").strip()
    if not chosen:
        return {"cancelled": True}
    if len(chosen) > 1 and chosen.endswith("/"):
        chosen = chosen.rstrip("/")
    return {"path": chosen, "cancelled": False}


def list_dirs(root_arg: str = "", rel: str = "", show_hidden: bool = False) -> dict:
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
    error = ""
    try:
        for p in sorted(cur.iterdir(), key=lambda x: x.name.lower()):
            if (not show_hidden and p.name.startswith(".")) or not p.is_dir():
                continue
            target = p.resolve() if p.is_symlink() else p
            if target == p or is_under_roots(target, [root]):
                dirs.append({"name": p.name, "path": str(target), "is_git": (target / ".git").exists()})
    except (FileNotFoundError, NotADirectoryError):
        error = "目录不存在，请选择其他目录。"
    except OSError:
        error = "无法读取目录，请检查访问权限。"
    return {"root": str(root), "rel": rel, "path": str(cur), "roots": [str(r) for r in roots],
            "dirs": dirs, "unavailable": error, "show_hidden": bool(show_hidden)}
