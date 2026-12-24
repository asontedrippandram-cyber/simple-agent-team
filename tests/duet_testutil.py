"""测试公共工具：隔离的 DUET_HOME、假项目、假 agent 环境、命令行调用、HTTP 请求与 SSE 采集。

所有测试模块都应从这里取辅助代码，避免在多个文件里各写一份。
"""

from __future__ import annotations

import atexit
import contextlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DUET_PY = ROOT / "duet.py"
FAKES = ROOT / "tests" / "fakes"
FAKE_CLAUDE = FAKES / "fake-claude"
FAKE_CODEX = FAKES / "fake-codex"
UI_HTML = ROOT / "ui" / "index.html"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MULTI_STAGE_PLAN = """# 多阶段示例方案

## 0. 通用约定
UNIQUE_OVERVIEW_MARKER_000

## 阶段 1：解析模块
UNIQUE_STAGE1_BODY_111
### 1-A 细则
实现基础解析。

## 阶段 2：计算模块
UNIQUE_STAGE2_BODY_222
### 2-A 细则
实现下次触发计算。

## 阶段 3：命令行
UNIQUE_STAGE3_BODY_333
### 3-A 细则
实现命令行入口。

## 不在范围内
UNIQUE_OUT_OF_SCOPE_999
"""


def _isolate_duet_home() -> Path:
    """把 DUET_HOME 指到临时目录：测试绝不读写用户真实的 ~/.duet（项目注册表、全局设置）。"""
    if os.environ.get("DUET_HOME"):
        return Path(os.environ["DUET_HOME"])
    home = Path(tempfile.mkdtemp(prefix="duet-test-home-"))
    os.environ["DUET_HOME"] = str(home)
    atexit.register(shutil.rmtree, home, ignore_errors=True)
    return home


ISOLATED_DUET_HOME = _isolate_duet_home()


# ───────────────────────── 假项目与假 agent 环境 ─────────────────────────


@contextlib.contextmanager
def planner_cli(directory: Path):
    """Expose only the synthetic planner to tests requesting a project analysis."""
    bins = directory / "test-cli"
    bins.mkdir()
    (bins / "codex").symlink_to(FAKE_CODEX)
    (bins / "claude").symlink_to(FAKE_CLAUDE)
    old_path = os.environ["PATH"]
    os.environ["PATH"] = str(bins) + os.pathsep + old_path
    try:
        yield {"cli": "codex", "model": "qa-planner"}
    finally:
        os.environ["PATH"] = old_path


def fake_project_config(**overrides) -> dict:
    cfg = {
        "implementer": {"cli": "claude", "bin": str(FAKE_CLAUDE), "model": "", "args": []},
        "verifier": {"cli": "codex", "bin": str(FAKE_CODEX), "model": "", "args": []},
        "max_rounds": 5,
        "tests_dir": "acceptance_tests",
        "inline_limit": 12000,
        "turn_timeout_sec": 60,
    }
    cfg.update(overrides)
    return cfg


def write_fake_config(wd: Path, **overrides) -> None:
    dd = wd / ".duet"
    dd.mkdir(parents=True, exist_ok=True)
    (dd / "config.json").write_text(json.dumps(fake_project_config(**overrides)), encoding="utf-8")


def init_fake_project(wd: Path, script: Path, fake_state: Path | None = None, plan_text: str | None = None) -> dict:
    """写入方案与假 agent 配置，返回供子进程使用的环境变量。"""
    (wd / "PLAN.md").write_text(plan_text or "# Test Plan\nBuild demo widget.\n", encoding="utf-8")
    write_fake_config(wd)
    env = os.environ.copy()
    env["DUET_FAKE_SCRIPT"] = str(script)
    env["DUET_FAKE_STATE"] = str(fake_state or (wd / ".duet-fake"))
    return env


@contextlib.contextmanager
def fake_script(script: Path | None, fake_state: Path | None = None):
    """临时设置本进程的假 agent 剧本（供与测试同进程的 duet_server 使用），退出时恢复原值。"""
    keys = ("DUET_FAKE_SCRIPT", "DUET_FAKE_STATE")
    old = {k: os.environ.get(k) for k in keys}
    if script is not None:
        os.environ["DUET_FAKE_SCRIPT"] = str(script)
    if fake_state is not None:
        os.environ["DUET_FAKE_STATE"] = str(fake_state)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def run_cli(wd: Path, env: dict, *args: str, timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(DUET_PY), "-C", str(wd), *args],
        cwd=wd,
        env=env,
        text=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
    )


# ───────────────────────── HTTP 与 SSE ─────────────────────────


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def http_req(
    port: int,
    method: str,
    path: str,
    token: str | None = None,
    body=None,
    headers: dict | None = None,
    host: str | None = None,
    timeout: float = 10,
) -> tuple[int, dict, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        hdrs = {}
        if host is not None:
            hdrs["Host"] = host
        if token is not None:
            hdrs["X-Duet-Token"] = token
        payload = None
        if body is not None:
            if isinstance(body, (dict, list)):
                payload = json.dumps(body).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json")
            else:
                payload = body.encode("utf-8") if isinstance(body, str) else body
        if headers:
            hdrs.update(headers)
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read().decode("utf-8", errors="replace")
    finally:
        conn.close()


def poll_status(fetch, expected, timeout: float = 10.0) -> dict:
    """反复调用 fetch() 取状态字典，直到 status 进入 expected（单个值或集合）。"""
    targets = tuple(expected) if isinstance(expected, (set, frozenset, tuple, list)) else (expected,)
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fetch()
        if last.get("status") in targets:
            return last
        time.sleep(0.05)
    raise AssertionError(f"等待状态 {targets} 超时，当前为 {last and last.get('status')}")


class SSECollector:
    """后台读取 SSE 帧直到 stop() 或目标事件出现。

    path 默认是单项目路由 /api/events；多项目路由传 path="/api/p/<pid>/events"。
    """

    def __init__(self, port: int, token: str, since: int = 0, last_event_id: str | None = None,
                 path: str = "/api/events", monitor: bool = False):
        self.monitor = monitor
        self.port, self.token, self.since, self.last_event_id = port, token, since, last_event_id
        self.path = path
        self.frames: list[dict] = []
        self.raw_frames: list[list[str]] = []
        self._stop = threading.Event()
        self._cond = threading.Condition()
        self._conn = None
        self._th = threading.Thread(target=self._run, daemon=True)

    def start(self) -> SSECollector:
        self._th.start()
        return self

    def _run(self) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self._conn = conn
        hdrs = {}
        if self.last_event_id is not None:
            hdrs["Last-Event-ID"] = self.last_event_id
        try:
            extra = "&monitor=1" if self.monitor else ""
            conn.request("GET", f"{self.path}?token={self.token}&since={self.since}{extra}", headers=hdrs)
            resp = conn.getresponse()
            if resp.status != 200:
                return
            buf: list[str] = []
            while not self._stop.is_set():
                line = resp.readline()
                if not line:
                    break
                s = line.decode("utf-8", errors="replace").rstrip("\r\n")
                if s.startswith(":"):
                    continue
                if s == "":
                    if buf:
                        frame = {}
                        for ln in buf:
                            if ":" in ln:
                                k, _, v = ln.partition(":")
                                frame[k.strip()] = v.lstrip(" ")
                        if "data" in frame:
                            frame["json"] = json.loads(frame["data"])
                        with self._cond:
                            self.raw_frames.append(list(buf))
                            self.frames.append(frame)
                            self._cond.notify_all()
                        buf.clear()
                else:
                    buf.append(s)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def wait_for(self, pred, timeout: float = 10.0) -> dict:
        deadline = time.time() + timeout
        with self._cond:
            while time.time() < deadline:
                for f in self.frames:
                    if pred(f):
                        return f
                self._cond.wait(timeout=0.1)
        raise AssertionError(f"SSE wait timed out; received {len(self.frames)} frames: {[f.get('event') for f in self.frames]}")

    def stop(self) -> None:
        self._stop.set()
        if self._conn:
            try:
                if self._conn.sock:
                    try:
                        self._conn.sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    self._conn.sock.close()
                self._conn.close()
            except Exception:
                pass
        self._th.join(timeout=2)
