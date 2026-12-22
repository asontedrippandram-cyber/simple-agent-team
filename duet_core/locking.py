"""运行互斥锁：同一项目的命令行与 Web 界面不能同时驱动引擎。"""

from __future__ import annotations

import atexit
import json
import os
import threading
import time
from pathlib import Path

from .common import LockError

# ───────────────────────────── 运行锁 ─────────────────────────────


def pid_alive(pid) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def read_lock(dd: Path) -> dict | None:
    p = dd / "run.lock"
    if not p.exists():
        return None
    try:
        info = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(info, dict) and pid_alive(info.get("pid")):
        return info
    return None


class RunLock:
    def __init__(self, dd: Path, mode: str):
        self.dd = dd
        self.path = dd / "run.lock"
        self.mode = mode
        self.started = time.time()
        self.acquired = False
        self._lock = threading.Lock()

    def acquire(self) -> RunLock:
        self.dd.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"pid": os.getpid(), "mode": self.mode, "started": self.started})
        for _ in range(5):
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                try:
                    os.write(fd, payload.encode("utf-8"))
                finally:
                    os.close(fd)
                self.acquired = True
                atexit.register(self.release)
                return self
            except FileExistsError:
                info = None
                for attempt in range(2):
                    try:
                        raw = self.path.read_text(encoding="utf-8").strip()
                        if raw:
                            info = json.loads(raw)
                            break
                    except (OSError, ValueError):
                        pass
                    if attempt == 0:
                        time.sleep(0.03)
                if isinstance(info, dict) and pid_alive(info.get("pid")):
                    mode = info.get("mode", "unknown")
                    pid = info.get("pid")
                    raise LockError(f"已有运行实例（{mode}, pid={pid}）", info) from None
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as e:
                    raise LockError(f"无法接管陈旧锁：{e}") from e
        raise LockError("获取运行锁失败，请重试")

    def release(self) -> None:
        with self._lock:
            if not self.acquired:
                return
            self.acquired = False
        try:
            atexit.unregister(self.release)
        except Exception:
            pass
        try:
            if self.path.exists():
                cur = json.loads(self.path.read_text(encoding="utf-8"))
                if cur.get("pid") == os.getpid() and cur.get("started") == self.started:
                    self.path.unlink()
        except (OSError, ValueError):
            pass

    def __enter__(self) -> RunLock:
        return self.acquire()

    def __exit__(self, *_exc) -> None:
        self.release()
