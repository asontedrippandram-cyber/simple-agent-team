"""agent 适配器：只调用各 CLI 的无头模式，并用它们原生的会话续接（resume）。"""

from __future__ import annotations

import codecs
import json
import os
import re
import selectors
import shlex
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path

from .common import Cancelled, die, extract_detail, search_path, which
from .live_stream import normalize_event

# 各 CLI 的默认权限参数（可在 .duet/config.json 的 args 中覆盖）
CLI_DEFAULT_ARGS = {
    "claude": ["--permission-mode", "acceptEdits", "--allowedTools", "Bash"],
    "codex": ["-c", 'approval_policy="never"', "-c", 'sandbox_mode="workspace-write"'],
    "agy": ["--dangerously-skip-permissions"],
    "opencode": ["--auto"],
    "gemini": ["--yolo"],
}

RESUME_HINT = {
    "claude": "claude --resume {sid}",
    "codex": "codex resume {sid}",
    "agy": "agy --conversation {sid}",
    "opencode": "opencode --session {sid}",
    "gemini": "gemini --resume {sid}",
}

# ───────────────────────────── agent 适配器 ─────────────────────────────


def _kill_proc_group(p: subprocess.Popen | None, pgid: int | None = None, grace: float = 0.25) -> None:
    gid = pgid
    if gid is None and p is not None:
        try:
            gid = os.getpgid(p.pid)
        except OSError:
            gid = p.pid
    if not gid:
        return
    try:
        os.killpg(gid, signal.SIGTERM)
    except (ProcessLookupError, OSError):
        return
    if p is not None and grace > 0:
        deadline = time.time() + grace
        while time.time() < deadline:
            if p.poll() is not None:
                break
            time.sleep(0.02)
    try:
        os.killpg(gid, signal.SIGKILL)
    except (ProcessLookupError, OSError):
        pass


def _progress_messages(ev: dict):
    """Use only visible assistant messages, never tool arguments, tool results or reasoning."""
    kind = ev.get("type")
    if kind == "assistant" and isinstance(ev.get("message"), dict):
        for part in ev["message"].get("content") or []:
            if isinstance(part, dict) and part.get("type") == "text":
                yield part.get("text")
    elif kind == "item.completed" and isinstance(ev.get("item"), dict) and ev["item"].get("type") == "agent_message":
        yield ev["item"].get("text")
    elif kind == "message" and ev.get("role") == "assistant":
        yield ev.get("content")
    elif kind == "text":
        part = ev.get("part") if isinstance(ev.get("part"), dict) else {}
        yield part.get("text") or ev.get("text")
    elif ev.get("event") == "step_update":
        su = ev.get("step_update") if isinstance(ev.get("step_update"), dict) else {}
        if su.get("step_type") == "agent_response" and su.get("text_delta"):
            yield su.get("text_delta")
    elif ev.get("event") == "result":
        r = ev.get("result") if isinstance(ev.get("result"), dict) else {}
        if r.get("response"):
            yield r.get("response")


class Agent:
    cli = ""
    streams_output = True

    def __init__(self, role, spec, workdir: Path, duet_dir: Path, timeout: int):
        self.role, self.workdir, self.duet_dir, self.timeout = role, workdir, duet_dir, timeout
        self.bin = spec.get("bin") or self.cli
        self.model = spec.get("model") or ""
        self.effort = str(spec.get("effort") or "").strip()
        self.env = {str(k): str(v) for k, v in (spec.get("env") or {}).items()} if isinstance(spec.get("env"), dict) else {}
        args = spec.get("args")
        self.args = list(CLI_DEFAULT_ARGS.get(self.cli, [])) if args is None else list(args)
        self._proc_lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self._started_at = self._output_at = 0.0
        self._output_lines = 0
        self._pgid: int | None = None
        self._cancelled = False
        resolved = which(self.bin)
        if not resolved:
            die(f"找不到 {self.bin}，请先安装或在 config 中设置 bin")
        self.bin = resolved

    def command(self, session, prompt):  # -> (cmd, session, prompt_via_stdin)
        raise NotImplementedError

    def on_event(self, ev, res, on_activity):
        pass

    def finish(self, stdout_text, res):
        pass

    def cancel(self) -> None:
        with self._proc_lock:
            self._cancelled = True
            p = self.proc
            pgid = self._pgid
        if p is not None or pgid is not None:
            _kill_proc_group(p, pgid=pgid, grace=0.25)

    def reset_cancel(self) -> None:
        with self._proc_lock:
            self._cancelled = False

    def process_snapshot(self) -> dict | None:
        """Only expose metadata about a live invocation, never its input or raw output."""
        with self._proc_lock:
            if self.proc is None or self.proc.poll() is not None:
                return None
            return {
                "pid": self.proc.pid, "started_at": self._started_at, "timeout": self.timeout,
                "output_at": self._output_at, "lines": self._output_lines,
                "streaming": self.streams_output,
            }

    def run(
        self, prompt, session, on_activity=None, stop_event: threading.Event | None = None,
        full_text_path: Path | None = None, on_progress=None, on_live=None,
    ):
        cmd, session, via_stdin = self.command(session, prompt)
        if not via_stdin and full_text_path is not None and len(prompt.encode("utf-8")) > MAX_ARG_PROMPT_BYTES:
            # 经命令行参数传整份消息可能超出系统的单参数长度上限（Linux 为 128 KiB）：
            # 改为让 agent 读取已落盘的完整消息文件，然后用短消息重新拼命令
            rel = os.path.relpath(full_text_path, self.workdir)
            prompt = (
                f"（本条消息较长，完整内容已保存到文件 {rel}，这是编排器发给你的消息，不是其他角色的日志。"
                "请先读取该文件，然后严格按其中的指令执行。）"
            )
            cmd, session, _ = self.command(session, prompt)
            if on_activity:
                on_activity("编排器", f"消息过长，已改为让 agent 读取文件 {rel}")
        res = {"text": "", "session": session, "usage": None, "error": None}
        raw_path = self.duet_dir / "raw" / f"{self.role}.jsonl"
        shown = cmd if via_stdin else cmd[:-1] + ["<prompt>"]
        lines, errs, killed = [], [], []
        with self._proc_lock:
            if self._cancelled or (stop_event and stop_event.is_set()):
                raise Cancelled()
        with open(raw_path, "a", encoding="utf-8") as raw:
            raw.write(f"\n### {time.strftime('%Y-%m-%d %H:%M:%S')} $ {shlex.join(shown)}\n")
            raw.flush()
            proc_env = os.environ.copy()
            proc_env["PATH"] = search_path()
            if self.env:
                proc_env.update(self.env)
            p = subprocess.Popen(
                cmd,
                cwd=self.workdir,
                env=proc_env,
                stdin=subprocess.PIPE if via_stdin else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            with self._proc_lock:
                self.proc = p
                self._started_at = time.time()
                self._output_at = 0.0
                self._output_lines = 0
                self._pgid = p.pid
                already_cancelled = self._cancelled or bool(stop_event and stop_event.is_set())
            if already_cancelled:
                _kill_proc_group(p, pgid=p.pid, grace=0.1)
                p.wait()
                for s in (p.stdin, p.stdout, p.stderr):
                    if s:
                        try:
                            s.close()
                        except OSError:
                            pass
                with self._proc_lock:
                    self.proc = None
                    self._pgid = None
                raise Cancelled()

            def read_stderr():
                try:
                    raw_err = p.stderr.read()
                    if raw_err:
                        errs.append(raw_err.decode("utf-8", errors="replace"))
                except (OSError, ValueError):
                    pass

            te = threading.Thread(target=read_stderr, daemon=True)
            te.start()
            t_feed = None
            if via_stdin:
                prompt_bytes = prompt.encode("utf-8")

                def feed():
                    try:
                        p.stdin.write(prompt_bytes)
                        p.stdin.flush()
                    except (BrokenPipeError, OSError, ValueError):
                        pass
                    finally:
                        try:
                            p.stdin.close()
                        except (OSError, ValueError):
                            pass

                t_feed = threading.Thread(target=feed, daemon=True)
                t_feed.start()
            timer = threading.Timer(self.timeout, lambda: (killed.append(1), _kill_proc_group(p, pgid=p.pid, grace=0.1)))
            timer.daemon = True
            timer.start()

            def handle_line(line: str) -> None:
                with self._proc_lock:
                    self._output_at = time.time()
                    self._output_lines += 1
                raw.write(line)
                raw.flush()
                lines.append(line)
                s = line.strip()
                if s.startswith("{"):
                    try:
                        ev = json.loads(s)
                    except ValueError:
                        if on_live and s:
                            on_live({"kind": "text", "text": line})
                        return
                    if isinstance(ev, dict):
                        self.on_event(ev, res, on_activity)
                        if on_live:
                            for live_item in normalize_event(self.cli, ev):
                                on_live(live_item)
                        if on_progress and "PLAN_ACTIVE" in line:
                            for message in _progress_messages(ev):
                                if isinstance(message, str):
                                    on_progress(message)
                elif on_live and s:
                    on_live({"kind": "text", "text": line})

            sel = selectors.DefaultSelector()
            stdout_fd = p.stdout.fileno()
            sel.register(stdout_fd, selectors.EVENT_READ)
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            buf = ""
            try:
                post_exit_drains = 0
                while True:
                    with self._proc_lock:
                        stopped_now = self._cancelled or bool(stop_event and stop_event.is_set())
                    if stopped_now and p.poll() is None:
                        _kill_proc_group(p, pgid=p.pid, grace=0.1)
                    if killed or stopped_now:
                        break
                    exited = p.poll() is not None
                    ready = sel.select(timeout=0.0 if exited else 0.2)
                    if ready:
                        chunk = os.read(stdout_fd, 65536)
                        if not chunk:
                            break
                        buf += decoder.decode(chunk)
                        while "\n" in buf:
                            ln, buf = buf.split("\n", 1)
                            handle_line(ln + "\n")
                        if exited:
                            post_exit_drains += 1
                            if post_exit_drains >= 8:
                                break
                        continue
                    if exited:
                        break
                tail = buf + decoder.decode(b"", final=True)
                if tail:
                    handle_line(tail)
                if p.poll() is None:
                    try:
                        p.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        _kill_proc_group(p, pgid=p.pid, grace=0.1)
                        try:
                            p.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            pass
            except BaseException:
                _kill_proc_group(p, pgid=p.pid, grace=0.1)
                try:
                    p.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
                raise
            finally:
                sel.close()
                try:
                    p.stdout.close()
                except OSError:
                    pass
                timer.cancel()
                with self._proc_lock:
                    was_cancelled = self._cancelled or bool(stop_event and stop_event.is_set())
                    pgid = self._pgid
                    self.proc = None
                    self._pgid = None
                if t_feed is not None:
                    t_feed.join(timeout=1)
                te.join(timeout=1.5)
                # Only close streams that are not owned by a still-blocked daemon thread
                close_list = [p.stdout]
                if not te.is_alive():
                    close_list.append(p.stderr)
                if not via_stdin and p.stdin:
                    close_list.append(p.stdin)
                for s in close_list:
                    if s:
                        try:
                            s.close()
                        except (OSError, ValueError):
                            pass
            if errs:
                err_txt = "".join(errs)
                raw.write("[stderr]\n" + err_txt)
                raw.flush()
                if on_live:
                    on_live({"kind": "stderr", "text": err_txt[-8000:]})
        if was_cancelled:
            _kill_proc_group(p, pgid=pgid, grace=0.05)
            raise Cancelled()
        self.finish("".join(lines), res)
        completed = bool(res.pop("_completed", False))
        if killed:
            res["error"] = f"超时（>{self.timeout}s）被终止"
        elif p.returncode != 0 and not res["error"] and not (completed and res["text"]):
            tail_err = "".join(errs)[-600:].strip()
            res["error"] = f"{self.cli} 退出码 {p.returncode}" + (
                f": {tail_err}" if tail_err else "（进程异常退出，输出可能不完整）"
            )
        res["raw"] = str(raw_path)
        return res


class Claude(Agent):
    cli = "claude"

    def command(self, session, prompt):
        cmd = [self.bin, "-p", "--output-format", "stream-json", "--verbose"]
        if session:
            self._pending_session = None
            cmd += ["--resume", session]
        else:
            self._pending_session = str(uuid.uuid4())
            cmd += ["--session-id", self._pending_session]
        if self.model:
            cmd += ["--model", self.model]
        if self.effort:
            cmd += ["--effort", self.effort]
        return cmd + self.args, session, True

    def on_event(self, ev, res, on_activity):
        t = ev.get("type")
        if t == "assistant":
            for b in (ev.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use" and on_activity:
                    on_activity(b.get("name", ""), extract_detail(b.get("input") or {}))
        elif t == "result":
            res["text"] = ev.get("result") or ""
            if ev.get("is_error"):
                res["error"] = ev.get("result") or ev.get("subtype") or "claude 报告错误"
            else:
                res["_completed"] = True
                res["session"] = ev.get("session_id") or res["session"] or getattr(self, "_pending_session", None)
            u = ev.get("usage") or {}
            i, cr, cc = (u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            res["usage"] = {"in": i + cr + cc, "cached": cr, "out": u.get("output_tokens") or 0}


class Codex(Agent):
    cli = "codex"

    def command(self, session, prompt):
        self.last = self.duet_dir / "raw" / f"{self.role}.last.txt"
        if self.last.exists():
            self.last.unlink()
        cmd = [self.bin, "exec"] + (["resume"] if session else []) + ["--json", "--skip-git-repo-check", "-o", str(self.last)]
        if self.model:
            cmd += ["-m", self.model]
        if self.effort:
            cmd += ["-c", f'model_reasoning_effort="{self.effort}"']
        cmd += self.args
        if session:
            cmd.append(session)
        return cmd + ["-"], session, True

    def on_event(self, ev, res, on_activity):
        t = ev.get("type")
        if t == "thread.started":
            res["session"] = ev.get("thread_id") or res["session"]
        elif t in ("item.started", "item.completed"):
            it = ev.get("item") or {}
            k = it.get("type")
            if k == "agent_message" and t == "item.completed":
                res["text"] = it.get("text") or ""
            elif k == "command_execution" and t == "item.started" and on_activity:
                on_activity("$", extract_detail({"command": it.get("command", "")}))
            elif k == "command_execution" and t == "item.completed" and on_activity and isinstance(it.get("exit_code"), int):
                on_activity(f"exit {it['exit_code']}", extract_detail({"command": it.get("command", "")}))
            elif k == "file_change" and t == "item.completed" and on_activity:
                paths = ", ".join(c.get("path", "") for c in it.get("changes") or [])
                on_activity("edit", extract_detail({"paths": paths}))
        elif t == "turn.completed":
            u = ev.get("usage") or {}
            res["usage"] = {
                "in": u.get("input_tokens") or 0,
                "cached": u.get("cached_input_tokens") or 0,
                "out": u.get("output_tokens") or 0,
            }
            res["error"] = None
            res["_completed"] = True
        elif t in ("turn.failed", "error"):
            res["error"] = str(ev.get("error") or ev.get("message") or ev)

    def finish(self, stdout_text, res):
        if self.last.exists():
            txt = self.last.read_text(encoding="utf-8", errors="replace").strip()
            if txt:
                res["text"] = txt


class Agy(Agent):
    cli = "agy"
    streams_output = True

    def command(self, session, prompt):
        cmd = [self.bin, "--output-format", "stream-json"]
        if session:
            cmd += ["--conversation", session]
        if self.model:
            cmd += ["--model", self.model]
        if self.effort:
            cmd += ["--effort", self.effort]
        return cmd + self.args + ["-p=" + prompt], session, False

    def _apply_result(self, r: dict, res: dict) -> None:
        res["session"] = r.get("conversation_id") or res["session"]
        chunks_txt = "".join(res.get("_chunks") or []).strip()
        resp = (r.get("response") or "").strip()
        res["text"] = resp or chunks_txt
        if r.get("status") not in (None, "SUCCESS"):
            detail = str(r.get("error") or "").strip()
            res["error"] = f"agy: {detail}" if detail else f"agy status={r.get('status')}"
        elif res["text"]:
            res["_completed"] = True
        u = r.get("usage") or {}
        if isinstance(u, dict) and u:
            inp, cr = u.get("input_tokens") or 0, u.get("cache_read_tokens") or 0
            res["usage"] = {"in": inp if inp >= cr else inp + cr, "cached": cr, "out": u.get("output_tokens") or 0}

    def on_event(self, ev, res, on_activity):
        etype = ev.get("event")
        if etype == "init":
            if ev.get("conversation_id"):
                res["session"] = ev["conversation_id"]
        elif etype == "step_update":
            su = ev.get("step_update") if isinstance(ev.get("step_update"), dict) else {}
            if su.get("conversation_id") and not res["session"]:
                res["session"] = su["conversation_id"]
            st_type = su.get("step_type")
            if st_type == "tool" and su.get("state") == "ACTIVE" and on_activity:
                ti = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                tname = str(su.get("tool_name") or ti.get("name") or "tool")
                on_activity(tname, extract_detail(ti.get("parameters") or {}))
            elif st_type == "agent_response" and su.get("text_delta"):
                res.setdefault("_chunks", []).append(str(su["text_delta"]))
        elif etype == "result":
            r = ev.get("result") if isinstance(ev.get("result"), dict) else ev
            self._apply_result(r, res)

    def finish(self, stdout_text, res):
        chunks_txt = "".join(res.pop("_chunks", None) or []).strip()
        if res.get("_completed") or res.get("error"):
            return
        ev = None
        dec = json.JSONDecoder()
        # Scan backwards for the last valid JSON object (supports both stream-json result and legacy --output-format json)
        end_trimmed = len(stdout_text.rstrip())
        pos = end_trimmed
        while True:
            idx = stdout_text.rfind("{", 0, pos)
            if idx < 0:
                break
            try:
                obj, end = dec.raw_decode(stdout_text, idx)
                if isinstance(obj, dict):
                    if obj.get("event") == "result" and isinstance(obj.get("result"), dict):
                        ev = obj["result"]
                        break
                    if any(k in obj for k in ("response", "status", "conversation_id")):
                        if ev is None or end >= end_trimmed:
                            ev = obj
                        if end >= end_trimmed:
                            break
            except ValueError:
                pass
            pos = idx
        if ev is None:
            if chunks_txt:
                res["text"] = chunks_txt
                res["_completed"] = True
                return
            res["error"] = res["error"] or "无法解析 agy 输出（未返回有效 JSON）"
            return
        self._apply_result(ev, res)
        if not res["text"] and chunks_txt and not res["error"]:
            res["text"] = chunks_txt
            res["_completed"] = True


class OpenCode(Agent):
    cli = "opencode"

    def command(self, session, prompt):
        cmd = [self.bin, "run", "--format", "json"]
        if session:
            cmd += ["--session", session]
        eff_model = self.model
        if not eff_model and self.effort:
            try:
                from .projects.envdetect import discover_models_opencode

                def_m, _ = discover_models_opencode(self.bin)
                eff_model = def_m or ""
            except Exception:
                eff_model = ""
        if eff_model:
            base = eff_model.split("#", 1)[0]
            model_arg = f"{base}#{self.effort}" if self.effort else eff_model
            cmd += ["--model", model_arg]
        return cmd + self.args + [prompt], session, False

    def on_event(self, ev, res, on_activity):
        sid = ev.get("sessionID") or ev.get("session_id")
        if sid:
            res["session"] = sid
        t = ev.get("type")
        part = ev.get("part") if isinstance(ev.get("part"), dict) else ev
        if t == "text" or part.get("type") == "text":
            txt = part.get("text") or ev.get("text") or ""
            if txt:
                chunks = res.setdefault("_chunks", [])
                if res.pop("_need_nl", False) and chunks and not chunks[-1].endswith("\n") and not txt.startswith("\n"):
                    chunks.append("\n")
                chunks.append(txt)
                res["text"] = "".join(chunks).strip()
        elif t == "tool_use" or part.get("type") == "tool":
            if res.get("_chunks"):
                res["_need_nl"] = True
            if on_activity:
                name = part.get("tool") or part.get("name") or ev.get("tool") or "tool"
                state = part.get("state") if isinstance(part.get("state"), dict) else {}
                inp = state.get("input") or part.get("input") or {}
                on_activity(str(name), extract_detail(inp))
        elif t == "step_finish" or part.get("type") == "step-finish":
            if res.get("_chunks"):
                res["_need_nl"] = True
            res["_completed"] = True
            tok = part.get("tokens") or ev.get("tokens") or {}
            if isinstance(tok, dict) and tok:
                cache = tok.get("cache") if isinstance(tok.get("cache"), dict) else {}
                inp, cr, out_t = tok.get("input") or 0, cache.get("read") or 0, tok.get("output") or 0
                cur = res["usage"] or {"in": 0, "cached": 0, "out": 0}
                res["usage"] = {
                    "in": cur["in"] + inp + cr,
                    "cached": cur["cached"] + cr,
                    "out": cur["out"] + out_t,
                }
        elif t == "error":
            res["error"] = str(ev.get("error") or ev.get("message") or ev)

    def finish(self, stdout_text, res):
        res.pop("_chunks", None)
        res.pop("_need_nl", None)
        if not res["text"] and not res["error"]:
            plain = [ln for ln in stdout_text.splitlines() if ln.strip() and not ln.lstrip().startswith("{")]
            if plain:
                res["text"] = "\n".join(plain).strip()


class Gemini(Agent):
    cli = "gemini"

    def command(self, session, prompt):
        cmd = [self.bin, "--output-format", "stream-json"]
        if session:
            cmd += ["--resume", session]
        if self.model:
            cmd += ["--model", self.model]
        return cmd + self.args + ["-p", prompt], session, False

    def on_event(self, ev, res, on_activity):
        t = ev.get("type")
        if t == "init":
            res["session"] = ev.get("session_id") or res["session"]
        elif t == "tool_use":
            if res.get("_chunks"):
                res["_need_nl"] = True
            if on_activity:
                on_activity(
                    str(ev.get("tool_name") or ev.get("name") or "tool"),
                    extract_detail(ev.get("parameters") or ev.get("input") or {}),
                )
        elif t == "message" and ev.get("role") == "assistant":
            txt = ev.get("content") or ""
            if txt:
                chunks = res.setdefault("_chunks", [])
                need_nl = res.pop("_need_nl", False) or (ev.get("delta") is False)
                if need_nl and chunks and not chunks[-1].endswith("\n") and not txt.startswith("\n"):
                    chunks.append("\n")
                chunks.append(txt)
                res["text"] = "".join(chunks).strip()
        elif t == "result":
            if ev.get("response"):
                res["text"] = str(ev["response"]).strip()
            if ev.get("status") not in (None, "success", "SUCCESS"):
                res["error"] = str(ev.get("error") or f"gemini status={ev.get('status')}")
            else:
                res["_completed"] = True
            st = ev.get("stats") or ev.get("usage") or {}
            if isinstance(st, dict) and st:
                inp = st.get("input_tokens") or st.get("total_tokens") or 0
                cr = st.get("cached") or st.get("cached_tokens") or 0
                res["usage"] = {"in": inp if inp >= cr else inp + cr, "cached": cr, "out": st.get("output_tokens") or 0}

    def finish(self, stdout_text, res):
        res.pop("_chunks", None)
        res.pop("_need_nl", None)


ADAPTERS = {"claude": Claude, "codex": Codex, "agy": Agy, "opencode": OpenCode, "gemini": Gemini}

# 经命令行参数传递的消息超过此字节数时，改为让 agent 读取文件（Linux 单参数上限为 128 KiB）
MAX_ARG_PROMPT_BYTES = 60000

# 看起来是临时故障的报错（限流、连接中断、服务端 5xx）→ 自动重试
TRANSIENT_ERROR_RE = re.compile(
    r"(?:^|\D)(?:429|500|502|503|504)(?:\D|$)|rate[\s_-]?limit|too many requests|overloaded|ECONNRESET|"
    r"ECONNREFUSED|ETIMEDOUT|ENOTFOUND|EAI_AGAIN|socket hang up|connection (?:reset|refused|closed)|"
    r"timed[\s-]?out|temporar\w* (?:unavailable|down|failure)|service unavailable|internal server error|"
    r"bad gateway|gateway timeout|network (?:error|request failed)|fetch failed|upstream connect",
    re.I,
)

# 明确不是临时故障的报错（认证、额度、计费）→ 不重试，直接转人工
FATAL_ERROR_RE = re.compile(
    r"(?:^|\D)(?:401|403)(?:\D|$)|unauthori[sz]ed|forbidden|invalid[ _-]?(?:api[ _-]?)?key|authenticat|"
    r"credit|billing|quota|insufficient|balance|payment|log ?in",
    re.I,
)


def is_transient_error(msg: str) -> bool:
    msg = msg or ""
    if FATAL_ERROR_RE.search(msg):
        return False
    return bool(TRANSIENT_ERROR_RE.search(msg))
