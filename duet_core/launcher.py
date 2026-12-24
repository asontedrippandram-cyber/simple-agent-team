"""macOS 根目录启动器。只管理当前安装和数据目录的多项目控制台。"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from duet_server import home_instance_id

from .adapters import _kill_proc_group
from .common import TOOL_DIR, search_path

HOST = "127.0.0.1"


ACTIVE_STATUSES = ("running", "waiting", "blocked")


def _console_active_projects(conn: HTTPConnection, token: bytes) -> list[dict]:
    try:
        conn.request("GET", "/api/projects", headers={"X-Duet-Token": token.decode("ascii")})
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status != 200:
            return []
        data = json.loads(raw.decode("utf-8", errors="replace"))
        items = data.get("projects") if isinstance(data, dict) else []
        if not isinstance(items, list):
            return []
        return [
            p for p in items
            if isinstance(p, dict) and (p.get("running") or p.get("status") in ACTIVE_STATUSES)
        ]
    except (HTTPException, OSError, ValueError):
        return []


def _format_active_projects(active: list[dict]) -> str:
    cn = {"running": "运行中", "waiting": "等待确认", "blocked": "等待回复"}
    return "\n".join(
        f"  - {p.get('name') or p.get('path') or p.get('id')}（{cn.get(p.get('status'), p.get('status') or '运行中')}）"
        for p in active
    )


def inspect_console(port: int) -> tuple[bool, list[dict]]:
    """探测同实例 Tandem 是否运行，并返回当前处于运行/等待/受阻状态的项目列表。"""
    with closing(HTTPConnection(HOST, port, timeout=2)) as conn:
        try:
            conn.connect()
        except ConnectionRefusedError:
            return False, []
        conn.request("GET", "/")
        response = conn.getresponse()
        if response.status != 200 or response.getheader("X-Tandem-Home") != home_instance_id():
            raise SystemExit(f"端口 {port} 已被其他服务占用，未执行操作。")
        page = response.read()
        token = re.search(rb'<meta name="duet-token" content="([0-9a-f]+)"', page)
        if not token:
            return True, []
        return True, _console_active_projects(conn, token[1])


def check_console(port: int, *, shutdown: bool = False) -> bool:
    """端口空闲时返回 False，其他服务占用时拒绝操作。"""
    with closing(HTTPConnection(HOST, port, timeout=2)) as conn:
        try:
            conn.connect()
        except ConnectionRefusedError:
            return False
        conn.request("GET", "/")
        response = conn.getresponse()
        if response.status != 200 or response.getheader("X-Tandem-Home") != home_instance_id():
            raise SystemExit(f"端口 {port} 已被其他服务占用，未执行操作。")
        page = response.read()
        if not shutdown:
            return True
        # 与网页的「停止服务」使用同一接口，在刚校验过的连接上提交。
        token = re.search(rb'<meta name="duet-token" content="([0-9a-f]+)"', page)
        if not token:
            raise SystemExit("无法确认 Tandem 控制台，未执行操作。")
        headers = {"X-Duet-Token": token[1], "Content-Type": "application/json"}
        conn.request("POST", "/api/shutdown", b"{}", headers)
        reply = conn.getresponse()
        reply.read()
        if reply.status != 200:
            raise SystemExit("Tandem 拒绝了停止请求。")
        return True


def _open_url(url: str) -> None:
    if os.environ.get("DUET_NO_OPEN") == "1":
        print(url, flush=True)
        return
    opener = shutil.which("open") if sys.platform == "darwin" else (shutil.which("xdg-open") or shutil.which("open"))
    if opener:
        subprocess.run([opener, url], check=True)
    else:
        print(url, flush=True)


def _spawn_console(port: int) -> None:
    entry = os.environ.get("DUET_ENTRY") or "tandem.py"
    if entry not in ("tandem.py", "duet.py"):
        entry = "tandem.py"
    cmd = [sys.executable, "-B", str(TOOL_DIR / entry), "serve", "--home"]
    log_dir = Path(os.environ.get("DUET_HOME") or (Path.home() / ".duet")).expanduser()
    log_dir.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PATH": search_path()}
    with open(log_dir / "server.log", "a", encoding="utf-8") as logf:
        proc = subprocess.Popen(
            [*cmd, "--host", HOST, "--port", str(port), "--no-open"],
            stdin=subprocess.DEVNULL,
            stdout=logf,
            stderr=logf,
            env=env,
            start_new_session=True,
        )
    deadline = time.monotonic() + 10
    try:
        while not check_console(port):
            if proc.poll() is not None:
                raise SystemExit(f"Tandem 启动失败，请在项目目录运行 python3 {entry} serve --home 查看原因。")
            if time.monotonic() > deadline:
                raise SystemExit("等待 Tandem 启动超时，请稍后重试。")
            time.sleep(0.1)
    except BaseException:
        _kill_proc_group(proc, pgid=proc.pid, grace=0.2)
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        raise


def start(port: int) -> None:
    if check_console(port):
        print("检测到本机 Tandem 正在运行，停止现有服务和任务后重新启动。", flush=True)
        stop(port)
    _spawn_console(port)
    url = f"http://{HOST}:{port}/#/projects"
    print(f"已启动，访问 {url}", flush=True)
    _open_url(url)


def restart(port: int) -> None:
    running, active = inspect_console(port)
    if running:
        if active:
            print("检测到以下运行中的任务：", flush=True)
            print(_format_active_projects(active), flush=True)
            if not sys.stdin.isatty():
                raise SystemExit("存在运行中的任务且标准输入不是交互终端，已拒绝重启。请在交互终端运行或先停止任务。")
            try:
                ans = input("重启服务会停止上述任务，输入 y 确认继续，其他任意输入取消：")
            except EOFError:
                raise SystemExit("已取消重启。") from None
            if ans.strip().lower() != "y":
                print("已取消重启。", flush=True)
                return
        stop(port, list_active=False)
    _spawn_console(port)
    url = f"http://{HOST}:{port}/#/projects"
    print(f"已启动，访问 {url}", flush=True)
    _open_url(url)


def ensure(port: int) -> None:
    """复用已有同实例 Tandem 服务，不存在时再启动；被其他服务占用时拒绝操作。"""
    url = f"http://{HOST}:{port}/#/projects"
    if not check_console(port):
        _spawn_console(port)
        print(f"已启动，访问 {url}", flush=True)
    else:
        print(f"Tandem 已在运行，访问 {url}", flush=True)
    _open_url(url)


def stop(port: int, *, list_active: bool = True) -> None:
    if list_active:
        running, active = inspect_console(port)
        if not running:
            print("Tandem 服务未运行。")
            return
        if active:
            print("即将停止以下运行中的任务：", flush=True)
            print(_format_active_projects(active), flush=True)
    if not check_console(port, shutdown=True):
        print("Tandem 服务未运行。")
        return
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        time.sleep(0.2)
        try:
            socket.create_connection((HOST, port), timeout=1).close()
        except ConnectionRefusedError:
            print("Tandem 服务已停止。")
            return
    raise SystemExit(f"已请求停止，端口 {port} 尚未释放，请稍后检查。")


def main() -> None:
    port = os.environ.get("DUET_PORT") or "8765"
    if not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise SystemExit("DUET_PORT 必须是 1 到 65535 之间的端口号。")
    # 连续双击时串行执行，不保留 PID 或临时锁文件。
    with open(__file__, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        {"start": start, "stop": stop, "ensure": ensure, "restart": restart}[sys.argv[1]](int(port))


if __name__ == "__main__":
    try:
        main()
    except (HTTPException, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Tandem 服务操作失败（{exc}）。")
