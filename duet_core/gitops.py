"""改动追踪用的 git 操作：快照与 diff 都通过临时索引完成，不修改用户的分支、暂存区或 stash。"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path


def exclude_from_git(workdir: Path):
    """把 .duet/ 加进 .git/info/exclude（仅本地生效，不改动仓库文件）。"""
    workdir = workdir.resolve()
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--show-toplevel", "--git-path", "info/exclude"],
            cwd=workdir,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split("\n")
        root, top = r[0].strip(), r[1].strip()
    except (OSError, subprocess.CalledProcessError, IndexError):
        return
    ex = (workdir / top) if not os.path.isabs(top) else Path(top)
    rel = os.path.relpath(workdir / ".duet", root)
    line = "/" + rel.replace(os.sep, "/") + "/"
    old = ex.read_text() if ex.exists() else ""
    if line not in old.split("\n"):
        ex.parent.mkdir(parents=True, exist_ok=True)
        ex.write_text(old + ("" if old.endswith("\n") or not old else "\n") + line + "\n")


def snapshot(d: Path):
    if not d.is_dir():
        return {}
    snap = {}
    for p in d.rglob("*"):
        if p.is_file() and "__pycache__" not in p.parts and ".pytest_cache" not in p.parts:
            st = p.stat()
            snap[str(p.relative_to(d))] = (st.st_mtime_ns, st.st_size)
    return snap


def git_snapshot_tree(workdir: Path) -> str | None:
    """用临时 GIT_INDEX_FILE 快照工作区（含未跟踪文件，排除 .duet），不修改用户分支/暂存区/stash。"""
    try:
        r = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=workdir, capture_output=True, text=True, timeout=5)
        if r.returncode != 0 or r.stdout.strip() != "true":
            return None
    except (OSError, subprocess.SubprocessError):
        return None
    fd, tmp_idx = tempfile.mkstemp(prefix="duet-idx-")
    os.close(fd)
    os.unlink(tmp_idx)
    env = os.environ.copy()
    env["GIT_INDEX_FILE"] = tmp_idx
    try:
        subprocess.run(["git", "add", "-A", "--", "."], cwd=workdir, env=env, capture_output=True, check=True, timeout=15)
        subprocess.run(
            ["git", "rm", "-rf", "--cached", "--ignore-unmatch", ".duet", ".duet-fake", "__pycache__", ".pytest_cache"],
            cwd=workdir,
            env=env,
            capture_output=True,
            timeout=10,
        )
        wt = subprocess.run(["git", "write-tree"], cwd=workdir, env=env, capture_output=True, text=True, check=True, timeout=10)
        return wt.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        if os.path.exists(tmp_idx):
            try:
                os.unlink(tmp_idx)
            except OSError:
                pass


def git_diff_trees(workdir: Path, before: str | None, after: str | None) -> list[dict]:
    if not before or not after or before == after:
        return []
    try:
        st_r = subprocess.run(
            ["git", "-c", "core.quotepath=false", "diff-tree", "-r", "--relative", "--name-status", "--no-renames", before, after],
            cwd=workdir,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        ns_r = subprocess.run(
            ["git", "-c", "core.quotepath=false", "diff-tree", "-r", "--relative", "--numstat", "--no-renames", before, after],
            cwd=workdir,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    statuses: dict[str, str] = {}
    for ln in st_r.stdout.splitlines():
        parts = ln.split("\t", 1)
        if len(parts) == 2:
            statuses[parts[1]] = parts[0].strip()
    out_list: list[dict] = []
    for ln in ns_r.stdout.splitlines():
        parts = ln.split("\t")
        if len(parts) < 3:
            continue
        add_s, del_s, p = parts[0], parts[1], parts[2]
        if p.startswith(".duet/") or p.startswith(".duet-fake/") or "/__pycache__/" in p or p.startswith("__pycache__/"):
            continue
        out_list.append(
            {
                "path": p,
                "status": statuses.get(p, "M"),
                "added": int(add_s) if add_s.isdigit() else 0,
                "deleted": int(del_s) if del_s.isdigit() else 0,
            }
        )
    return out_list


def git_file_diff(workdir: Path, before: str | None, after: str | None, rel_path: str, max_lines: int = 2000) -> tuple[str, bool]:
    if not before or not after or not rel_path:
        return "", False
    try:
        r = subprocess.run(
            ["git", "-c", "core.quotepath=false", "diff", "--relative", "--no-renames", before, after, "--", rel_path],
            cwd=workdir,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
        )
        lines = r.stdout.splitlines()
        if len(lines) > max_lines:
            return "\n".join(lines[:max_lines]), True
        return r.stdout, False
    except (OSError, subprocess.SubprocessError):
        return "", False
