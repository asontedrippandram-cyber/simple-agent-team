#!/usr/bin/env python3
"""duet_server — duet 本地多项目 Web 服务端（HTTP JSON API + SSE + Controller），零外部依赖。"""

from __future__ import annotations

import json
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlparse

import duet
import duet_projects as dp

ROUND_FILE_RE = dp.ROUND_FILE_RE
STATIC_ASSET_RE = re.compile(r"^[A-Za-z0-9_-]+\.(js|css)$")
MAX_BODY_BYTES = 4 * 1024 * 1024
PING_INTERVAL_SEC = 15.0
CHECK_TIMEOUT_SEC = 600
CHECK_FLUSH_INTERVAL = 0.1
CHECK_FLUSH_LINES = 25
FAVICON_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    b'<rect width="64" height="64" rx="16" fill="#d97757"/>'
    b'<path d="M22.5 13.5 H44 L41.8 18.8 H20.2 Z" fill="#f5d2c0" opacity=".92"/>'
    b'<path d="M18.8 22.4 H32.2 L30.2 27.6 H16.5 Z" fill="#f5d2c0" opacity=".92"/>'
    b'<path d="M9.5 49.5 L23 37.6 C26.6 34.4 28.2 29.8 30.2 24.4 C32.6 17.6 37 13.5 45.2 13.5 '
    b'L43 18.8 C38.6 18.8 36 21.4 34 26.8 C31.7 33 29.8 38.2 25.4 42 L13.2 53 Z" fill="#faf9f5"/>'
    b'<path d="M17.5 53 L28.4 43.3 C32.4 39.7 34.2 35 36.2 29.6 C38 24.6 40.6 22.4 46.5 22.4 '
    b'H50.8 L48.6 27.6 H46.5 C43.3 27.6 41.8 28.9 40.3 32.9 C38 39 36 43.8 31.4 47.9 L25.6 53 Z" '
    b'fill="#f5d2c0" opacity=".95"/>'
    b'<circle cx="51.2" cy="16.1" r="3.1" fill="#faf9f5"/>'
    b"</svg>"
)


def _q1(qs: dict, key: str, default: str = "") -> str:
    """取查询串里某个参数的第一个值，没有则用默认值。"""
    return (qs.get(key) or [default])[0]


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


class SSEHub:
    def __init__(self) -> None:
        self._lock, self._clients = threading.Lock(), set()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=2048)
        with self._lock:
            self._clients.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._clients.discard(q)

    def broadcast(self, item) -> None:
        with self._lock:
            clients = list(self._clients)
        for q in clients:
            try:
                q.put_nowait(item)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(item)
                except queue.Empty:
                    pass


class WebInteraction(duet.Interaction):
    def __init__(self) -> None:
        self._cond, self._cancelled = threading.Condition(), False
        self._pending: dict[str, tuple[bool, str | None]] = {"gate": (False, None), "blocked": (False, None)}

    def _wait(self, kind: str) -> str | None:
        with self._cond:
            while not self._pending[kind][0] and not self._cancelled:
                self._cond.wait(timeout=0.5)
            if self._cancelled:
                return None
            val = self._pending[kind][1]
            self._pending[kind] = (False, None)
            return val

    def _resolve(self, kind: str, val: str) -> bool:
        with self._cond:
            if self._pending[kind][0] or self._cancelled:
                return False
            self._pending[kind] = (True, val)
            self._cond.notify_all()
            return True

    def gate(self, desc: str, to: str, rnd: int) -> str | None:
        return self._wait("gate")

    def blocked(self, role: str) -> str | None:
        return self._wait("blocked")

    def resume_gate(self, note: str = "") -> bool:
        return self._resolve("gate", note)

    def resume_blocked(self, text: str) -> bool:
        return self._resolve("blocked", text)

    def cancel(self) -> None:
        with self._cond:
            self._cancelled = True
            self._cond.notify_all()


def _parse_rounds(val) -> int | None:
    if val is None:
        return None
    try:
        n = int(val)
    except (ValueError, TypeError):
        raise ApiError(400, "轮次上限必须为整数") from None
    if n <= 0:
        raise ApiError(400, "轮次上限必须大于 0")
    return n


def _resolve_pause_mode(body: dict, fallback: str = "never") -> str:
    pm = body.get("pause_mode")
    if pm is not None:
        if pm not in ("never", "stage", "every"):
            raise ApiError(400, f"无效的暂停策略：{pm}")
        return pm
    if "pause_each" in body:
        return "every" if bool(body["pause_each"]) else "never"
    return fallback


def _append_note(st: dict, text: str) -> bool:
    if st["phase"] == "bootstrap":
        st["boot_note"] = (st["boot_note"] + "\n" + text).strip() if st.get("boot_note") else text
        return True
    if st.get("pending"):
        st["pending"]["msg"] += f"\n【人类补充】\n{text}\n"
        return True
    return False


def _extract_run_config(cfg: dict) -> dict:
    """提取任务级角色配置（cli/model/args）写入 state.json，不含密钥 env。"""
    return {
        r: {
            "cli": cfg[r]["cli"],
            "model": cfg[r].get("model") or "",
            "args": list(cfg[r]["args"]) if isinstance(cfg[r].get("args"), list) else None,
        }
        for r in duet.ROLES
    }


def _apply_run_config(cfg: dict, st: dict | None) -> dict:
    """将任务启动时保存的 run_config 叠回当前磁盘配置，保留磁盘中的 env 与 bin。"""
    rc = st.get("run_config") if isinstance(st, dict) else None
    if not isinstance(rc, dict):
        return cfg
    for r in duet.ROLES:
        spec = rc.get(r)
        if not isinstance(spec, dict):
            continue
        cli = spec.get("cli")
        if cli in duet.ADAPTERS:
            if cli != cfg[r]["cli"]:
                cfg[r]["cli"] = cli
                cfg[r].pop("bin", None)
            if "model" in spec:
                cfg[r]["model"] = str(spec["model"] or "")
            if "args" in spec:
                a = spec["args"]
                cfg[r]["args"] = list(a) if isinstance(a, list) else None
    return cfg


def _apply_wizard_role_overrides(cfg: dict, body: dict) -> None:
    """将启动向导 / 预检提交的显式 CLI、模型、权限档位与自定义参数叠加到 cfg。"""
    for r, ck, mk, pk, ak in (
        ("implementer", "impl", "impl_model", "impl_preset", "impl_args"),
        ("verifier", "verify", "verify_model", "verify_preset", "verify_args"),
    ):
        if body.get(ck):
            cli, sep, model = str(body[ck]).partition(":")
            if cli in duet.ADAPTERS:
                if cli != cfg[r]["cli"]:
                    cfg[r] = {"cli": cli, "model": model, "args": None}
                elif sep:
                    cfg[r]["model"] = model
        if mk in body:
            cfg[r]["model"] = str(body[mk] or "").strip()
        preset = body.get(pk)
        if preset in ("standard", "full"):
            cfg[r]["args"] = dp.PERMISSION_PRESETS[cfg[r]["cli"]][preset]
        elif preset == "custom" and isinstance(body.get(ak), list):
            cfg[r]["args"] = [str(x) for x in body[ak]]


class Controller:
    """管理单个项目目录的引擎线程、检查命令、状态查询与控制指令。"""

    def __init__(self, workdir: Path, project_id: str = "") -> None:
        self.wd = workdir.resolve()
        self.dd = self.wd / ".duet"
        self.project_id = project_id or dp.project_id_for(self.wd)
        self.bus = duet.EventBus(self.dd)
        self.hub = SSEHub()
        self.bus.subscribe(self.hub.broadcast)
        self._lock = threading.RLock()
        self._thread = self._team = self._interaction = self._mode = None
        self._check_thread: threading.Thread | None = None
        self._check_proc: subprocess.Popen | None = None
        self._check_name: str | None = None

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def active_running_plan(self) -> Path | None:
        with self._lock:
            if self.is_running() and self._team:
                st = self._team.snapshot_state()
                if st.get("plan"):
                    return Path(st["plan"]).resolve()
        return None

    def _load_cfg(self, args=None, check_bins: bool = False, st: dict | None = None) -> dict:
        try:
            cfg = duet.load_config(self.dd, args)
        except duet.DuetError as e:
            if check_bins:
                raise ApiError(400, str(e)) from e
            return json.loads(json.dumps(duet.DEFAULT_CONFIG))
        if args is None and st is not None:
            _apply_run_config(cfg, st)
        if check_bins:
            for r in duet.ROLES:
                b = cfg[r].get("bin") or cfg[r]["cli"]
                if not shutil.which(b):
                    raise ApiError(400, f"找不到 {b}，请先安装或在 config 中设置 bin")
        return cfg

    def _with_lock(self, fn):
        try:
            rl = duet.RunLock(self.dd, "gui").acquire()
        except duet.LockError as e:
            raise ApiError(409, str(e)) from e
        try:
            return fn(rl)
        except duet.DuetError as e:
            rl.release()
            raise ApiError(400, str(e)) from e
        except Exception:
            rl.release()
            raise

    def _snapshot_state(self) -> tuple[dict | None, bool, str, list[str]]:
        with self._lock:
            running = self.is_running()
            team = self._team if running else None
            if team is not None:
                st = team.snapshot_state()
                return st, True, team.pause_mode, team.pending_notes()
            st = duet.load_state(self.dd)
            pm = (st.get("pause_mode") or ("every" if st.get("pause_each") else "never")) if st else "never"
            return st, False, pm, []

    def get_state(self) -> dict:
        self.bus.sync()
        st, running, pause_mode, queued_notes = self._snapshot_state()
        cfg = self._load_cfg(st=st)
        lock_raw = duet.read_lock(self.dd)
        lock = {"pid": lock_raw["pid"], "mode": lock_raw["mode"]} if lock_raw else None
        rdir = self.dd / "rounds"
        rounds_files = (
            sorted(p.name for p in rdir.glob("*.md") if p.is_file() and not p.name.endswith(".in.md")) if rdir.is_dir() else []
        )
        status = st.get("status", "idle") if st else "idle"
        if st and not running and lock is None and status in ("running", "waiting"):
            status = "stopped"
        raw_p = st.get("pending") if st else None
        pending = {"role": raw_p["role"], "round": raw_p["round"], "kind": raw_p["kind"]} if isinstance(raw_p, dict) else None
        sessions = dict(st.get("sessions") or {}) if st else {}
        agents = {
            r: {
                "cli": (st["agents"].get(r) if st and st.get("agents") else None) or cfg[r]["cli"],
                "model": (
                    st["models"].get(r)
                    if st and isinstance(st.get("models"), dict) and r in st["models"]
                    else cfg[r].get("model") or ""
                ),
            }
            for r in duet.ROLES
        }
        resume_cmds = {
            r: duet.RESUME_HINT[agents[r]["cli"]].format(sid=sessions[r])
            for r in duet.ROLES
            if sessions.get(r) and agents[r]["cli"] in duet.RESUME_HINT
        }
        blocked_role = st.get("blocked_role") if (st and status == "blocked") else None
        blocked_tail = dp.read_blocked_tail(self.dd, blocked_role, max_lines=20) if blocked_role else ""
        # 方案在任务开始后是否被编辑过：续跑使用的是冻结版本（state.plan_text）
        plan_edited = False
        if st and st.get("plan_text") is not None and st.get("plan"):
            try:
                plan_edited = Path(st["plan"]).read_text(encoding="utf-8") != st["plan_text"]
            except OSError:
                plan_edited = True
        last_error = st.get("last_error") if (st and status == "error") else None
        err_log_tail = ""
        if status == "error":
            err_role = (last_error or {}).get("role") or "implementer"
            err_log_tail = dp.read_raw_log(self.dd, err_role, lines=30)["text"]
        with self._lock:
            chk_running = self._check_name if (self._check_thread and self._check_thread.is_alive()) else None
        return {
            "project_id": self.project_id,
            "project_name": self.wd.name,
            "workdir": str(self.wd),
            "is_git": dp.is_git_repo(self.wd),
            "plan": st.get("plan") if st else None,
            "plan_edited": plan_edited,
            "plans": sorted(p.name for p in self.wd.glob("*.md") if p.is_file()),
            "phase": st.get("phase", "bootstrap") if st else "bootstrap",
            "status": status,
            "stage": int(st.get("stage") or 1) if st else 1,
            "stages": list(st.get("stages") or []) if st else [],
            "stage_log": list(st.get("stage_log") or []) if st else [],
            "round": int(st.get("round", 0)) if st else 0,
            "max_rounds": int((st.get("max_rounds") if st else None) or cfg["max_rounds"]),
            "pause_each": pause_mode == "every",
            "pause_mode": pause_mode,
            "pending": pending,
            "queued_notes": queued_notes,
            "waiting": st.get("waiting") if (st and status == "waiting") else None,
            "blocked_role": blocked_role,
            "blocked_tail": blocked_tail,
            "last_error": last_error,
            "error_log_tail": err_log_tail,
            "agents": agents,
            "sessions": sessions,
            "resume_cmds": resume_cmds,
            "usage": dict(st.get("usage") or {}) if st else {},
            "rounds_files": rounds_files,
            "checks": cfg.get("checks") if isinstance(cfg.get("checks"), list) else [],
            "check_running": chk_running,
            "running": running,
            "lock": lock,
            "last_seq": self.bus.last_seq,
        }

    def get_pending(self) -> dict:
        st, running, _, notes = self._snapshot_state()
        if not st:
            return {"role": None, "stage": 1, "round": 0, "kind": None, "msg": "", "notes": []}
        stage = int(st.get("stage") or 1)
        p = st.get("pending")
        if isinstance(p, dict):
            return {"role": p["role"], "stage": stage, "round": p["round"], "kind": p["kind"], "msg": p["msg"], "notes": notes}
        if st.get("phase") == "bootstrap":
            with self._lock:
                team = self._team if running else None
            if team is not None:
                msgs = team.build_bootstrap_msgs()
            else:
                cfg = self._load_cfg(st=st)
                try:
                    t = duet.Team(self.wd, cfg, json.loads(json.dumps(st)), bus=self.bus)
                    msgs = t.build_bootstrap_msgs()
                except duet.DuetError:
                    msgs = {"implementer": "", "verifier": ""}
            return {
                "role": "both",
                "stage": stage,
                "round": 1,
                "kind": "bootstrap",
                "msg": msgs.get("implementer", ""),
                "verifier_msg": msgs.get("verifier", ""),
                "notes": notes,
            }
        return {"role": None, "stage": stage, "round": int(st.get("round") or 0), "kind": None, "msg": "", "notes": notes}

    def _spawn(self, mode: str, team: duet.Team, ia: WebInteraction | None, rl: duet.RunLock, fn) -> None:
        self._team, self._interaction, self._mode = team, ia, mode

        def worker() -> None:
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                if mode == "loop":
                    with team._lock:
                        team.st["status"], team.st["waiting"] = "error", None
                        team.st["last_error"] = {"role": "implementer", "label": "", "message": str(e)}
                        team.save()
                        r_now, u_now = team.st["round"], json.loads(json.dumps(team.st["usage"]))
                self.bus.emit("error", message=str(e))
                if mode == "loop":
                    self.bus.emit("run_finished", status="error", round=r_now, usage=u_now)
            finally:
                rl.release()
                with self._lock:
                    self._team = self._interaction = self._mode = self._thread = None

        self._thread = threading.Thread(target=worker, name=f"duet-{self.project_id}-{mode}", daemon=True)
        self._thread.start()

    def _launch_loop(self, rl: duet.RunLock, cfg: dict, st: dict, max_rounds: int, pause_mode: str) -> None:
        ia = WebInteraction()
        team = duet.Team(self.wd, cfg, st, pause_mode=pause_mode, bus=self.bus, interaction=ia)
        with team._lock:
            if st["status"] in ("max_rounds", "stopped", "error", "waiting"):
                still_blocked = st.get("pending") is None and st.get("blocked_role") and st["phase"] != "bootstrap"
                st["status"] = "blocked" if still_blocked else "running"
                st["waiting"] = None
            st["max_rounds"], st["pause_mode"], st["pause_each"] = max_rounds, pause_mode, (pause_mode == "every")
            st["run_config"] = _extract_run_config(cfg)
            team.save()
        for r in duet.ROLES:
            if cfg[r].get("model"):
                dp.record_recent_model(cfg[r]["cli"], cfg[r]["model"])
        self._spawn("loop", team, ia, rl, lambda: team.loop(max_rounds))

    def start_run(self, body: dict) -> None:
        with self._lock:
            if self.is_running():
                raise ApiError(409, "任务正在运行中")
            plan_arg = body.get("plan")
            rounds = _parse_rounds(body.get("rounds"))
            pause_mode = _resolve_pause_mode(body, fallback="never")
            args = SimpleNamespace(impl=body.get("impl") or None, verify=body.get("verify") or None)

            def action(rl):
                cfg = self._load_cfg(args, check_bins=False)
                _apply_wizard_role_overrides(cfg, body)
                for r in duet.ROLES:
                    b = cfg[r].get("bin") or cfg[r]["cli"]
                    if not shutil.which(b):
                        raise ApiError(400, f"找不到 {b}，请先安装或在 config 中设置 bin")
                st = duet.load_state(self.dd)
                if not plan_arg:
                    raise ApiError(400, "请指定方案文件")
                plan_path = duet.resolve_plan(self.wd, str(plan_arg))
                if not plan_path.is_file():
                    raise ApiError(400, f"方案文件不存在：{plan_arg}")
                if st is not None:
                    duet.archive(self.dd, quiet=True)
                    self.bus.reset()
                    self.hub.broadcast(("_reset",))
                st = duet.new_state(plan_path)
                self.dd.mkdir(exist_ok=True)
                duet.exclude_from_git(self.wd)
                self._launch_loop(rl, cfg, st, rounds or int(cfg["max_rounds"]), pause_mode)

            self._with_lock(action)

    def continue_run(self, body: dict) -> None:
        with self._lock:
            note, rounds = str(body.get("note") or "").strip(), _parse_rounds(body.get("rounds"))
            if self.is_running():
                if self._mode == "loop" and self._team and self._interaction:
                    cur_st = self._team.snapshot_state()
                    if cur_st.get("status") == "waiting":
                        if rounds is not None:
                            with self._team._lock:
                                self._team.max_rounds = self._team.st["max_rounds"] = rounds
                                self._team.save()
                        if not self._interaction.resume_gate(note):
                            raise ApiError(409, "正在恢复运行中")
                        return
                raise ApiError(409, "当前状态不能继续")
            st = duet.load_state(self.dd)
            if not st:
                raise ApiError(409, "尚未开始任务，请先启动")
            status = st.get("status", "idle")
            if status in ("running", "waiting") and duet.read_lock(self.dd) is None:
                status = "stopped"
            if status not in ("stopped", "max_rounds", "error"):
                raise ApiError(409, f"当前状态（{status}）不能继续")

            def action(rl):
                cfg = self._load_cfg(check_bins=True, st=st)
                if note:
                    _append_note(st, note)
                pm = st.get("pause_mode") or ("every" if st.get("pause_each") else "never")
                self._launch_loop(rl, cfg, st, rounds or int(st.get("max_rounds") or cfg["max_rounds"]), pm)

            self._with_lock(action)

    def pause_run(self) -> None:
        with self._lock:
            if not self.is_running() or self._mode != "loop" or not self._team:
                raise ApiError(409, "当前未在运行")
            if self._team.snapshot_state().get("status") != "running":
                raise ApiError(409, "当前未在运行")
            self._team.request_pause()

    def stop_run(self) -> None:
        with self._lock:
            if not self.is_running() or not self._team:
                raise ApiError(409, "当前未在运行")
            team = self._team
        team.cancel()

    def add_note(self, body: dict) -> None:
        text = str(body.get("text") or "").strip()
        if not text:
            raise ApiError(400, "内容不能为空")
        with self._lock:
            if self.is_running() and self._team and self._mode == "loop":
                status = self._team.snapshot_state().get("status")
                if status == "waiting":
                    with self._team._lock:
                        if not _append_note(self._team.st, text):
                            raise ApiError(409, "没有待发消息")
                        self._team.save()
                    return
                if status == "running":
                    self._team.add_note(text)
                    return
                raise ApiError(409, "当前状态无法附加消息")
            st = duet.load_state(self.dd)
            if st and _append_note(st, text):
                duet.save_state(self.dd, st)
                return
            raise ApiError(409, "没有待发消息")

    def remove_note(self, idx: int) -> None:
        with self._lock:
            if not self.is_running() or not self._team or self._mode != "loop":
                raise ApiError(409, "当前没有排队中的补充说明")
            if not self._team.remove_note(idx):
                raise ApiError(404, "指定的补充说明不存在")

    def reply_blocked(self, body: dict) -> None:
        text = str(body.get("text") or "").strip()
        if not text:
            raise ApiError(400, "回复内容不能为空")
        with self._lock:
            if self.is_running():
                if (
                    self._mode == "loop"
                    and self._team
                    and self._interaction
                    and self._team.snapshot_state().get("status") == "blocked"
                ):
                    if not self._interaction.resume_blocked(text):
                        raise ApiError(409, "正在处理回复中")
                    return
                raise ApiError(409, "当前不在受阻状态")
            st = duet.load_state(self.dd)
            if not st or st.get("status") != "blocked" or not st.get("blocked_role"):
                raise ApiError(409, "当前不在受阻状态")

            def action(rl):
                cfg = self._load_cfg(check_bins=True, st=st)
                pm = st.get("pause_mode") or ("every" if st.get("pause_each") else "never")
                ia = WebInteraction()
                team = duet.Team(self.wd, cfg, st, pause_mode=pm, bus=self.bus, interaction=ia)
                team.set_pending(st["blocked_role"], f"【人类回复】\n{text}\n", st["round"], kind="human")
                self._spawn("loop", team, ia, rl, lambda: team.loop(int(st.get("max_rounds") or cfg["max_rounds"])))

            self._with_lock(action)

    def say(self, body: dict) -> None:
        with self._lock:
            if self.is_running():
                raise ApiError(409, "任务正在运行中")
            role = duet.ALIAS.get(str(body.get("role") or ""))
            if not role:
                raise ApiError(400, f"未知角色：{body.get('role')}")
            text = str(body.get("text") or "").strip()
            if not text:
                raise ApiError(400, "消息内容不能为空")
            st = duet.load_state(self.dd)
            if not st or not st.get("sessions", {}).get(role):
                raise ApiError(400, f"{duet.CN[role]} 还没有会话")

            def action(rl):
                team = duet.Team(self.wd, self._load_cfg(check_bins=True, st=st), st, bus=self.bus)

                def run_say():
                    try:
                        team.turn(role, text, f"{team.prefix()}R{st['round']:02d}-{role}-say", rnd=st["round"], kind="say")
                    except duet.Cancelled:
                        self.bus.emit("stopped", reason="user")
                    except duet.TurnError as e:
                        self.bus.emit("error", message=str(e))

                self._spawn("say", team, None, rl, run_say)

            self._with_lock(action)

    def reset(self) -> None:
        with self._lock:
            if self.is_running():
                raise ApiError(409, "任务正在运行中，无法重置")
            info = duet.read_lock(self.dd)
            if info:
                raise ApiError(409, f"已有运行实例（{info.get('mode', '?')}, pid={info.get('pid')}）")
            duet.archive(self.dd, quiet=True)
            self.bus.reset()
            self.hub.broadcast(("_reset",))

    def update_config(self, body: dict) -> dict:
        new_cfg = dp.write_config(self.wd, body)
        roles_edited = [r for r in duet.ROLES if r in body]
        with self._lock:
            if self._team is not None:
                self._team.cfg["turn_timeout_sec"] = new_cfg["turn_timeout_sec"]
                self._team.cfg["inline_limit"] = new_cfg["inline_limit"]
                self._team.cfg["cli_retries"] = new_cfg["cli_retries"]
                self._team.cfg["retry_delay_sec"] = new_cfg["retry_delay_sec"]
                for ag in self._team.agents.values():
                    ag.timeout = int(new_cfg["turn_timeout_sec"])
            elif roles_edited:
                # 仅在用户主动修改角色设置时清除旧任务的 run_config，使其在重试/续跑时生效；
                # 仅修改 checks 或超时等其他配置时，保留向导启动时的模型与权限覆写
                st = duet.load_state(self.dd)
                if st and isinstance(st.get("run_config"), dict):
                    for r in roles_edited:
                        st["run_config"].pop(r, None)
                    if not st["run_config"]:
                        st.pop("run_config", None)
                    duet.save_state(self.dd, st)
        return new_cfg

    def run_check(self, name: str, body: dict) -> None:
        if "command" in body:
            raise ApiError(400, "不允许提交任意命令，只能运行项目设置中已保存的检查命令")
        cfg = dp.read_config(self.wd)
        item = next((c for c in (cfg.get("checks") or []) if c.get("name") == name), None)
        if not item:
            raise ApiError(400, f"未找到已保存的检查命令：{name}")
        cwd_raw = item.get("cwd") or "."
        cwd = Path(cwd_raw).expanduser().resolve() if os.path.isabs(cwd_raw) else (self.wd / cwd_raw).resolve()
        if not cwd.is_dir():
            raise ApiError(400, f"检查命令工作目录不存在：{cwd}")
        with self._lock:
            if self._check_thread and self._check_thread.is_alive():
                raise ApiError(409, f"已有检查命令在运行中：{self._check_name}")
            self._check_name = name

            def worker() -> None:
                t0 = time.time()
                self.bus.emit("check_started", name=name, command=item["command"])
                out_lines: list[str] = []
                batch: list[str] = []
                last_flush = time.time()
                rc = -1

                def flush_batch() -> None:
                    nonlocal last_flush
                    if batch:
                        self.bus.emit("check_output", name=name, line="\n".join(batch))
                        batch.clear()
                        last_flush = time.time()

                try:
                    p = subprocess.Popen(
                        item["command"],
                        shell=True,
                        cwd=cwd,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        bufsize=1,
                        start_new_session=True,
                    )
                    with self._lock:
                        self._check_proc = p
                    timer = threading.Timer(CHECK_TIMEOUT_SEC, lambda: duet._kill_proc_group(p, pgid=p.pid, grace=0.2))
                    timer.daemon = True
                    timer.start()
                    try:
                        for ln in p.stdout:
                            s = ln.rstrip("\r\n")
                            out_lines.append(s)
                            batch.append(s[:400])
                            if len(batch) >= CHECK_FLUSH_LINES or (time.time() - last_flush) >= CHECK_FLUSH_INTERVAL:
                                flush_batch()
                        flush_batch()
                        rc = p.wait()
                    finally:
                        timer.cancel()
                        if p.stdout:
                            try:
                                p.stdout.close()
                            except OSError:
                                pass
                except Exception as e:  # noqa: BLE001
                    out_lines.append(str(e))
                    batch.append(str(e)[:400])
                    flush_batch()
                finally:
                    with self._lock:
                        self._check_proc = None
                        self._check_name = None
                    self.bus.emit(
                        "check_finished",
                        name=name,
                        exit_code=rc,
                        secs=round(time.time() - t0, 2),
                        output="\n".join(out_lines[-200:]),
                    )

            th = threading.Thread(target=worker, name=f"duet-check-{self.project_id}", daemon=True)
            self._check_thread = th
            th.start()

    def read_round_file(self, name: str) -> dict:
        if not name or ".." in name or "/" in name or "\\" in name or not ROUND_FILE_RE.match(name):
            raise ApiError(400, "非法文件名")
        rdir = (self.dd / "rounds").resolve()
        target = (rdir / name).resolve()
        if target.parent != rdir:
            raise ApiError(400, "非法文件名")
        if not target.is_file():
            raise ApiError(404, "文件不存在")
        return {"name": name, "text": target.read_text(encoding="utf-8", errors="replace")}

    def shutdown(self) -> None:
        self.hub.broadcast(None)
        with self._lock:
            team, th, cp = self._team, self._thread, self._check_proc
        if team is not None:
            team.cancel()
        if cp is not None:
            duet._kill_proc_group(cp, pgid=cp.pid, grace=0.2)
        if th is not None and th.is_alive():
            th.join(timeout=3)


class ProjectManager:
    """按项目 ID 管理多项目 Controller 实例，支持并发运行。"""

    def __init__(self, default_workdir: Path | None = None, persist_default: bool = False) -> None:
        self._lock = threading.RLock()
        self._controllers: dict[str, Controller] = {}
        self._extra_paths: dict[str, Path] = {}
        self.default_pid: str | None = None
        if default_workdir is not None:
            p = default_workdir.resolve()
            pid = dp.project_id_for(p)
            self._extra_paths[pid] = p
            self.default_pid = pid
            if persist_default:
                try:
                    dp.register_project(p, allow_outside_roots=True)
                except dp.StoreError:
                    pass

    def _find_path(self, pid: str) -> Path | None:
        if pid in self._extra_paths:
            return self._extra_paths[pid]
        for item in dp.load_projects():
            if item.get("id") == pid:
                p = Path(item["path"]).resolve()
                return p if p.is_dir() else None
        return None

    def get(self, pid: str | None = None) -> Controller:
        target_pid = pid or self.default_pid
        if not target_pid:
            raise ApiError(404, "未选择项目")
        with self._lock:
            ctl = self._controllers.get(target_pid)
            if ctl is not None:
                return ctl
            p = self._find_path(target_pid)
            if p is None or not p.is_dir():
                raise ApiError(404, f"项目不存在：{target_pid}")
            ctl = Controller(p, project_id=target_pid)
            self._controllers[target_pid] = ctl
            return ctl

    def list_projects(self) -> list[dict]:
        seen: dict[str, dict] = {}
        for item in dp.load_projects():
            p = Path(item["path"]).resolve()
            if p.is_dir():
                seen[item["id"]] = dict(item)
        for pid, p in self._extra_paths.items():
            if pid not in seen and p.is_dir():
                seen[pid] = {"id": pid, "path": str(p), "name": p.name, "last_opened": time.time()}
        out_list = []
        for pid, item in seen.items():
            p = Path(item["path"])
            with self._lock:
                ctl = self._controllers.get(pid)
            if ctl is not None:
                st = ctl.get_state()
                summary = {
                    "status": st["status"],
                    "round": st["round"],
                    "max_rounds": st["max_rounds"],
                    "stage": st["stage"],
                    "stages": st["stages"],
                    "plan": st["plan"],
                    "running": st["running"],
                    "is_git": st["is_git"],
                }
            else:
                raw_st = duet.load_state(p / ".duet")
                lock = duet.read_lock(p / ".duet")
                s = raw_st.get("status", "idle") if raw_st else "idle"
                if raw_st and lock is None and s in ("running", "waiting"):
                    s = "stopped"
                summary = {
                    "status": s,
                    "round": int(raw_st.get("round") or 0) if raw_st else 0,
                    "max_rounds": int(raw_st.get("max_rounds") or 5) if raw_st else 5,
                    "stage": int(raw_st.get("stage") or 1) if raw_st else 1,
                    "stages": list(raw_st.get("stages") or []) if raw_st else [],
                    "plan": raw_st.get("plan") if raw_st else None,
                    "running": lock is not None,
                    "is_git": dp.is_git_repo(p),
                }
            out_list.append({**item, **summary})
        out_list.sort(key=lambda x: x.get("last_opened", 0), reverse=True)
        return out_list

    def any_running(self) -> list[str]:
        with self._lock:
            return [pid for pid, ctl in self._controllers.items() if ctl.is_running()]

    def remove(self, pid: str) -> None:
        with self._lock:
            ctl = self._controllers.get(pid)
            if ctl is not None and ctl.is_running():
                raise ApiError(409, "项目正在运行中，请先停止再移除")
            removed_reg = dp.unregister_project(pid)
            removed_extra = self._extra_paths.pop(pid, None) is not None
            if not removed_reg and not removed_extra and ctl is None:
                raise ApiError(404, f"项目不存在：{pid}")
            if ctl is not None:
                ctl.hub.broadcast(None)
                self._controllers.pop(pid, None)
            if self.default_pid == pid:
                self.default_pid = None

    def shutdown_all(self) -> None:
        with self._lock:
            ctls = list(self._controllers.values())
        for ctl in ctls:
            ctl.shutdown()


class DuetHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr, handler_cls, manager: ProjectManager, token: str, bind_host: str):
        super().__init__(addr, handler_cls)
        self.manager, self.token, self.bind_host = manager, token, bind_host
        p = self.actual_port = self.server_address[1]
        self.allowed_hosts = {f"127.0.0.1:{p}", f"localhost:{p}"}
        self.allowed_origins = {f"http://127.0.0.1:{p}", f"http://localhost:{p}"}
        if bind_host not in ("127.0.0.1", "localhost", "0.0.0.0", ""):
            self.allowed_hosts.add(f"{bind_host.lower()}:{p}")
            self.allowed_origins.add(f"http://{bind_host.lower()}:{p}")

    @property
    def controller(self) -> Controller:
        return self.manager.get(None)


class DuetHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args) -> None:
        pass

    def _send(self, status: int, ct: str, raw: bytes) -> None:
        self.send_response(status)
        for k, v in (
            ("Content-Type", ct),
            ("Content-Length", str(len(raw))),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
        ):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _json(self, status: int, data) -> None:
        self._send(status, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def _check_host(self) -> bool:
        if (self.headers.get("Host") or "").strip().lower() not in self.server.allowed_hosts:
            self._json(403, {"error": "非法 Host 请求头"})
            return False
        return True

    def _check_token(self, qtok: str = "") -> bool:
        tok = self.headers.get("X-Duet-Token") or qtok
        if not tok or not secrets.compare_digest(tok, self.server.token):
            self._json(403, {"error": "鉴权失败：缺少或无效的 token"})
            return False
        return True

    def _check_origin(self) -> bool:
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin and origin not in self.server.allowed_origins:
            self._json(403, {"error": "非法 Origin 请求头"})
            return False
        return True

    def _read_json(self) -> dict | None:
        if not self._check_origin():
            return None
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            self._json(415, {"error": "请求必须使用 Content-Type: application/json"})
            return None
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._json(400, {"error": "无效的 Content-Length"})
            return None
        if length < 0 or length > MAX_BODY_BYTES:
            self._json(413, {"error": "请求体过大"})
            return None
        if length == 0:
            return {}
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._json(400, {"error": "请求体不是合法 JSON"})
            return None
        if not isinstance(data, dict):
            self._json(400, {"error": "请求体必须是 JSON 对象"})
            return None
        return data

    def _split_project_route(self, path: str) -> tuple[str | None, str]:
        m = re.match(r"^/api/p/([A-Za-z0-9_-]+)(/.*)$", path)
        if m:
            return m.group(1), m.group(2)
        if path.startswith("/api/"):
            return None, path[4:]
        return None, ""

    def do_GET(self) -> None:
        if not self._check_host():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query, keep_blank_values=True)

        if path == "/":
            hp = duet.TOOL_DIR / "ui" / "index.html"
            if not hp.is_file():
                self._json(500, {"error": "缺少 ui/index.html"})
                return
            txt = hp.read_text(encoding="utf-8").replace("__DUET_TOKEN__", self.server.token)
            txt = txt.replace("__DEFAULT_PID__", self.server.manager.default_pid or "")
            self._send(200, "text/html; charset=utf-8", txt.encode("utf-8"))
            return
        if path == "/favicon.ico":
            self._send(200, "image/svg+xml", FAVICON_SVG)
            return
        if path.startswith("/ui/"):
            fname = path[4:]
            if not STATIC_ASSET_RE.match(fname):
                self._json(404, {"error": "资源不存在"})
                return
            ap = duet.TOOL_DIR / "ui" / fname
            if not ap.is_file():
                self._json(404, {"error": "资源不存在"})
                return
            ct = "application/javascript; charset=utf-8" if fname.endswith(".js") else "text/css; charset=utf-8"
            self._send(200, ct, ap.read_bytes())
            return

        if not path.startswith("/api/"):
            self._json(404, {"error": "页面不存在"})
            return

        pid, sub = self._split_project_route(path)
        if sub == "/events":
            if self._check_token(_q1(qs, "token")):
                try:
                    ctl = self.server.manager.get(pid)
                except ApiError as e:
                    self._json(e.status, {"error": e.message})
                    return
                self._serve_sse(ctl, qs)
            return

        if not self._check_token():
            return
        try:
            if path == "/api/projects":
                self._json(
                    200,
                    {
                        "projects": self.server.manager.list_projects(),
                        "default_pid": self.server.manager.default_pid,
                        "roots": dp.load_settings()["roots"],
                    },
                )
            elif path == "/api/fs/dirs":
                self._json(200, dp.list_dirs(_q1(qs, "root"), _q1(qs, "rel")))
            elif path == "/api/env":
                cfg, wd = None, None
                if _q1(qs, "pid"):
                    wd = self.server.manager.get(_q1(qs, "pid")).wd
                    cfg = dp.read_config(wd)
                elif self.server.manager.default_pid:
                    wd = self.server.manager.get(None).wd
                    cfg = dp.read_config(wd)
                self._json(200, dp.detect_env(cfg=cfg, force=(_q1(qs, "force") == "1"), workdir=wd))
            elif path == "/api/settings":
                self._json(200, dp.load_settings())
            else:
                ctl = self.server.manager.get(pid)
                self._handle_project_get(ctl, sub, qs)
        except (ApiError, dp.StoreError) as e:
            self._json(e.status, {"error": e.message})

    def _handle_project_get(self, ctl: Controller, sub: str, qs: dict) -> None:
        if sub == "/state":
            self._json(200, ctl.get_state())
        elif sub == "/file":
            self._json(200, ctl.read_round_file(_q1(qs, "name")))
        elif sub == "/pending":
            self._json(200, ctl.get_pending())
        elif sub == "/log":
            try:
                lines = int(_q1(qs, "lines", "400"))
            except ValueError:
                raise ApiError(400, "lines 必须为整数") from None
            self._json(200, dp.read_raw_log(ctl.dd, _q1(qs, "role", "implementer"), lines=lines))
        elif sub == "/session":
            self._json(200, dp.read_session(ctl.dd, _q1(qs, "role", "implementer")))
        elif sub == "/plans":
            st = duet.load_state(ctl.dd)
            self._json(200, dp.list_plans(ctl.wd, active_plan=st.get("plan") if st else None))
        elif sub == "/plan":
            self._json(200, dp.read_plan(ctl.wd, _q1(qs, "name"), ctl.active_running_plan()))
        elif sub == "/config":
            self._json(200, dp.read_config(ctl.wd))
        elif sub == "/changes":
            st, _, _, _ = ctl._snapshot_state()
            self._json(200, dp.read_changes(ctl.wd, st, _q1(qs, "label", "all")))
        elif sub == "/diff":
            st, _, _, _ = ctl._snapshot_state()
            self._json(
                200,
                dp.read_diff(ctl.wd, st, _q1(qs, "label", "all"), _q1(qs, "path"), after_tree=_q1(qs, "after") or None),
            )
        elif sub == "/history":
            self._json(200, {"items": dp.list_history(ctl.dd)})
        elif sub == "/prompts":
            self._json(200, {"prompts": dp.list_prompts(ctl.wd)})
        elif sub.startswith("/prompts/"):
            self._json(200, dp.read_prompt(ctl.wd, unquote(sub[len("/prompts/") :])))
        else:
            m = re.match(r"^/history/([^/]+)/(state|events|file|session|log|changes|diff)$", sub)
            if m:
                hid, what = m.group(1), m.group(2)
                if what == "state":
                    self._json(200, dp.read_history_state(ctl.dd, hid))
                elif what == "events":
                    self._json(200, {"events": dp.read_history_events(ctl.dd, hid)})
                elif what == "file":
                    self._json(200, dp.read_history_file(ctl.dd, hid, _q1(qs, "name")))
                elif what == "session":
                    self._json(200, dp.read_history_session(ctl.dd, hid, _q1(qs, "role", "implementer")))
                elif what == "log":
                    try:
                        lines = int(_q1(qs, "lines", "400"))
                    except ValueError:
                        raise ApiError(400, "lines 必须为整数") from None
                    self._json(200, dp.read_history_log(ctl.dd, hid, _q1(qs, "role", "implementer"), lines=lines))
                elif what == "changes":
                    self._json(200, dp.read_history_changes(ctl.wd, ctl.dd, hid, _q1(qs, "label", "all")))
                else:
                    self._json(200, dp.read_history_diff(ctl.wd, ctl.dd, hid, _q1(qs, "label", "all"), _q1(qs, "path")))
                return
            self._json(404, {"error": "未知接口"})

    def do_POST(self) -> None:
        if not self._check_host():
            return
        path = urlparse(self.path).path
        if not path.startswith("/api/"):
            self._json(404, {"error": "未知接口"})
            return
        if not self._check_token():
            return
        body = self._read_json()
        if body is None:
            return
        try:
            if path == "/api/projects":
                if body.get("path"):
                    entry = dp.register_project(Path(str(body["path"])))
                    self._json(200, {"project": entry})
                else:
                    entry = dp.create_project(body)
                    self._json(201, {"project": entry})
                return
            if path == "/api/shutdown":
                self._json(200, {"ok": True, "stopping": self.server.manager.any_running()})

                def _stop():
                    time.sleep(0.05)
                    self.server.manager.shutdown_all()
                    self.server.shutdown()

                threading.Thread(target=_stop, daemon=True).start()
                return
            pid, sub = self._split_project_route(path)
            ctl = self.server.manager.get(pid)
            self._handle_project_post(ctl, sub, body)
        except (ApiError, dp.StoreError) as e:
            self._json(e.status, {"error": e.message})

    def _handle_project_post(self, ctl: Controller, sub: str, body: dict) -> None:
        if sub == "/plan/outline":
            self._json(200, dp.plan_outline(str(body.get("text") or "")))
            return
        if sub == "/plan/rename":
            res = dp.rename_plan(
                ctl.wd,
                str(body.get("old_name") or ""),
                str(body.get("new_name") or ""),
                ctl.active_running_plan(),
            )
            self._json(200, res)
            return
        if sub == "/preflight":
            cfg = ctl._load_cfg(check_bins=False)
            _apply_wizard_role_overrides(cfg, body)
            self._json(200, dp.run_preflight(ctl.wd, cfg, ping=bool(body.get("ping", False))))
            return
        if sub == "/git-init":
            self._json(200, dp.git_init_repo(ctl.wd))
            return
        if sub == "/git-commit":
            self._json(200, dp.git_quick_commit(ctl.wd, str(body.get("message") or "checkpoint before duet")))
            return
        m = re.match(r"^/checks/([^/]+)/run$", sub)
        if m:
            ctl.run_check(unquote(m.group(1)), body)
            self._json(202, {"ok": True})
            return
        routes = {
            "/run": (202, lambda: ctl.start_run(body)),
            "/continue": (202, lambda: ctl.continue_run(body)),
            "/pause": (200, ctl.pause_run),
            "/stop": (200, ctl.stop_run),
            "/note": (200, lambda: ctl.add_note(body)),
            "/reply": (202, lambda: ctl.reply_blocked(body)),
            "/say": (202, lambda: ctl.say(body)),
            "/reset": (200, ctl.reset),
        }
        route = routes.get(sub)
        if not route:
            self._json(404, {"error": "未知接口"})
            return
        route[1]()
        self._json(route[0], {"ok": True})

    def do_PUT(self) -> None:
        if not self._check_host():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query, keep_blank_values=True)
        if not path.startswith("/api/"):
            self._json(404, {"error": "未知接口"})
            return
        if not self._check_token():
            return
        body = self._read_json()
        if body is None:
            return
        try:
            if path == "/api/settings":
                self._json(200, dp.save_settings(body))
                return
            pid, sub = self._split_project_route(path)
            ctl = self.server.manager.get(pid)
            if sub == "/plan":
                name = _q1(qs, "name") or str(body.get("name") or "")
                self._json(200, dp.write_plan(ctl.wd, name, str(body.get("text") or ""), ctl.active_running_plan()))
            elif sub == "/config":
                self._json(200, ctl.update_config(body))
            elif sub.startswith("/prompts/"):
                pname = unquote(sub[len("/prompts/") :])
                if body.get("reset"):
                    self._json(200, dp.reset_prompt(ctl.wd, pname))
                else:
                    self._json(200, dp.write_prompt(ctl.wd, pname, str(body.get("text") or "")))
            else:
                self._json(404, {"error": "未知接口"})
        except (ApiError, dp.StoreError) as e:
            self._json(e.status, {"error": e.message})

    def do_DELETE(self) -> None:
        if not self._check_host():
            return
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query, keep_blank_values=True)
        if not path.startswith("/api/"):
            self._json(404, {"error": "未知接口"})
            return
        if not self._check_token() or not self._check_origin():
            return
        try:
            m_proj = re.match(r"^/api/projects/([A-Za-z0-9_-]+)$", path)
            if m_proj:
                self.server.manager.remove(m_proj.group(1))
                self._json(200, {"ok": True})
                return
            pid, sub = self._split_project_route(path)
            ctl = self.server.manager.get(pid)
            if sub == "/plan":
                name = _q1(qs, "name")
                self._json(200, dp.delete_plan(ctl.wd, name, ctl.active_running_plan()))
                return
            m = re.match(r"^/notes/(\d+)$", sub)
            if m:
                ctl.remove_note(int(m.group(1)))
                self._json(200, {"ok": True})
                return
            if sub.startswith("/prompts/"):
                pname = unquote(sub[len("/prompts/") :])
                self._json(200, dp.reset_prompt(ctl.wd, pname))
                return
            self._json(404, {"error": "未知接口"})
        except (ApiError, dp.StoreError) as e:
            self._json(e.status, {"error": e.message})

    def _serve_sse(self, ctl: Controller, qs: dict) -> None:
        last_id = self.headers.get("Last-Event-ID")
        after_seq = (
            int(last_id.strip())
            if last_id and last_id.strip().isdigit()
            else (int(qs["since"][0].strip()) if "since" in qs and qs["since"][0].strip().isdigit() else 0)
        )
        q = ctl.hub.subscribe()
        try:
            history = duet.read_events(ctl.dd, after_seq=after_seq)
            self.send_response(200)
            for k, v in (
                ("Content-Type", "text/event-stream; charset=utf-8"),
                ("Cache-Control", "no-cache"),
                ("Connection", "keep-alive"),
                ("X-Accel-Buffering", "no"),
            ):
                self.send_header(k, v)
            self.end_headers()
            sent_seq = after_seq

            def send_ev(ev: dict) -> None:
                self.wfile.write(f"id: {ev['seq']}\nevent: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()

            for ev in history:
                if ev["seq"] > sent_seq:
                    send_ev(ev)
                    sent_seq = ev["seq"]
            while True:
                try:
                    item = q.get(timeout=PING_INTERVAL_SEC)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                if item is None:
                    break
                if item == ("_reset",):
                    # 事件序号从 1 重新计数：通知浏览器清空本地状态，否则其他标签页会忽略所有新事件
                    sent_seq = 0
                    self.wfile.write(b'id: 0\nevent: reset\ndata: {"seq": 0, "type": "reset"}\n\n')
                    self.wfile.flush()
                    continue
                if item["seq"] > sent_seq:
                    send_ev(item)
                    sent_seq = item["seq"]
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            ctl.hub.unsubscribe(q)
            self.close_connection = True


def create_server(
    workdir: Path | None = None, host: str = "127.0.0.1", port: int = 8765, persist_default: bool = False
) -> DuetHTTPServer:
    mgr = ProjectManager(workdir, persist_default=persist_default)
    return DuetHTTPServer((host, port), DuetHandler, mgr, secrets.token_hex(16), host)


def serve(workdir: Path | None = None, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> int:
    if host not in ("127.0.0.1", "localhost"):
        duet.out(f"⚠ 警告：正在监听非本机地址 {host}！agent 拥有本机执行权限，暴露到网络存在严重安全风险。")
    server = create_server(workdir, host=host, port=port, persist_default=(workdir is not None))
    base_url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{server.actual_port}/"
    open_url = base_url + ("#/projects" if workdir is None else "")
    duet.out(f"双轨同行 · Tandem Web: {base_url}")
    if open_browser:
        threading.Thread(target=lambda: webbrowser.open(open_url), daemon=True).start()
    if threading.current_thread() is threading.main_thread():
        signal.signal(
            signal.SIGTERM,
            lambda *_: (server.manager.shutdown_all(), threading.Thread(target=server.shutdown, daemon=True).start()),
        )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.manager.shutdown_all()
        server.server_close()
    return 0
