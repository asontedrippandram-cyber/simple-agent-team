#!/usr/bin/env python3
"""
假 agent：模拟 claude -p (stream-json) 和 codex exec (--json) 的无头协议，
用于在无需消耗真实 token 的情况下进行端到端测试和演示。
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path


def detect_cli(argv0: str) -> str:
    name = os.path.basename(argv0).lower()
    if "claude" in name:
        return "claude"
    if "codex" in name:
        return "codex"
    env_cli = os.environ.get("DUET_FAKE_CLI", "").lower()
    if env_cli in ("claude", "codex"):
        return env_cli
    sys.stderr.write(f"fake_agent: 无法从 argv[0]={argv0!r} 识别角色（需包含 claude 或 codex）\n")
    sys.exit(2)


def next_call_index(state_dir: Path, cli: str) -> int:
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / f"{cli}.lock"
    count_path = state_dir / f"{cli}.count"
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            idx = int(count_path.read_text(encoding="utf-8").strip()) if count_path.exists() else 0
        except ValueError:
            idx = 0
        count_path.write_text(str(idx + 1), encoding="utf-8")
        return idx


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def parse_claude_args(argv: list[str]) -> str:
    sid = ""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--session-id", "--resume") and i + 1 < len(argv):
            sid = argv[i + 1]
            i += 2
            continue
        i += 1
    return sid or str(uuid.uuid4())


def parse_codex_args(argv: list[str]) -> tuple[str, str]:
    out_path = ""
    resuming = "resume" in argv
    positionals: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-o", "--output", "-m", "--model", "-c", "--config", "--effort") and i + 1 < len(argv):
            if a in ("-o", "--output"):
                out_path = argv[i + 1]
            i += 2
            continue
        if a.startswith("-") and a != "-":
            i += 1
            continue
        positionals.append(a)
        i += 1
    sid = ""
    if resuming:
        filtered = [p for p in positionals if p not in ("exec", "resume", "-")]
        if filtered:
            sid = filtered[-1]
    return sid or f"thread-{uuid.uuid4()}", out_path


def emit_tool(cli: str, item) -> None:
    if isinstance(item, dict):
        name = str(item.get("name") or item.get("tool") or "Bash")
        detail = str(item.get("detail") or item.get("command") or item.get("path") or "")
    else:
        s = str(item).strip()
        name, _, detail = s.partition(" ")
    if cli == "claude":
        low = name.lower()
        if low in ("bash", "shell", "run", "$"):
            inp = {"command": detail}
        elif low in ("read", "write", "edit"):
            inp = {"file_path": detail}
        elif low in ("grep", "glob"):
            inp = {"pattern": detail}
        else:
            inp = {"description": detail} if detail else {}
        emit(
            {
                "type": "assistant",
                "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]},
            }
        )
    else:
        low = name.lower()
        if low in ("edit", "write"):
            emit(
                {
                    "type": "item.completed",
                    "item": {"type": "file_change", "changes": [{"path": detail or name}]},
                }
            )
        else:
            cmd = detail if low in ("$", "bash", "shell", "run") and detail else (f"{name} {detail}".strip() if detail else name)
            emit({"type": "item.started", "item": {"type": "command_execution", "command": cmd}})
            emit({"type": "item.completed", "item": {"type": "command_execution", "command": cmd, "exit_code": 0}})


def do_sleep(sec: float) -> None:
    if sec <= 0:
        return
    sleep_bin = shutil.which("sleep")
    if sec >= 1.0 and sleep_bin:
        proc = subprocess.Popen([sleep_bin, f"{sec:.3f}"])
        try:
            proc.wait()
        except BaseException:
            try:
                proc.kill()
            except OSError:
                pass
            raise
    else:
        time.sleep(sec)


def main() -> None:
    if "--version" in sys.argv[1:] or "-V" in sys.argv[1:]:
        print(f"fake-{detect_cli(sys.argv[0])} 1.0.0")
        return
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    cli = detect_cli(sys.argv[0])
    script_path = os.environ.get("DUET_FAKE_SCRIPT")
    if not script_path:
        sys.stderr.write("fake_agent: 缺少环境变量 DUET_FAKE_SCRIPT\n")
        sys.exit(2)
    script = json.loads(Path(script_path).read_text(encoding="utf-8"))
    steps = script.get(cli) or []
    if not steps:
        sys.stderr.write(f"fake_agent: 剧本中缺少 {cli} 步骤\n")
        sys.exit(2)

    state_dir = Path(os.environ.get("DUET_FAKE_STATE") or ".duet-fake")
    idx = next_call_index(state_dir, cli)
    step = steps[min(idx, len(steps) - 1)]

    prompt = sys.stdin.read()
    (state_dir / f"{cli}-{idx}.prompt.txt").write_text(prompt, encoding="utf-8")

    sid = ""
    out_path = ""
    if cli == "claude":
        sid = parse_claude_args(sys.argv[1:])
        emit({"type": "system", "subtype": "init", "session_id": sid})
    else:
        sid, out_path = parse_codex_args(sys.argv[1:])
        emit({"type": "thread.started", "thread_id": sid})

    if step.get("focus"):
        message = f"PLAN_ACTIVE: {step['focus']}"
        if cli == "claude":
            emit({"type": "assistant", "message": {"content": [{"type": "text", "text": message}]}})
        else:
            emit({"type": "item.completed", "item": {"type": "agent_message", "text": message}})

    tools = step.get("tools") or []
    for t in tools:
        emit_tool(cli, t)

    writes = step.get("write") or {}
    for rel, content in writes.items():
        p = Path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    do_sleep(float(step.get("sleep") or 0))

    exit_code = int(step.get("exit", 0))
    text = step.get("text", "")
    if exit_code != 0:
        err_msg = step.get("stderr") or text or f"fake {cli} error (exit {exit_code})"
        sys.stderr.write(err_msg + "\n")
        sys.stderr.flush()
        if step.get("emit_error"):
            if cli == "claude":
                emit({"type": "result", "subtype": "error", "is_error": True, "result": err_msg, "session_id": sid})
            else:
                emit({"type": "error", "message": err_msg})
        sys.exit(exit_code)

    default_in = 12000 + idx * 3000
    default_cached = int(default_in * 0.8) if idx > 0 else 0
    usage = step.get("usage") or {"in": default_in, "cached": default_cached, "out": 350}
    total_in = int(usage.get("in", 0))
    cached = int(usage.get("cached", 0))
    out_tok = int(usage.get("out", 0))

    if cli == "claude":
        emit(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": text,
                "session_id": sid,
                "usage": {
                    "input_tokens": max(0, total_in - cached),
                    "cache_read_input_tokens": cached,
                    "cache_creation_input_tokens": 0,
                    "output_tokens": out_tok,
                },
            }
        )
    else:
        emit({"type": "item.completed", "item": {"type": "agent_message", "text": text}})
        emit(
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": total_in,
                    "cached_input_tokens": cached,
                    "output_tokens": out_tok,
                },
            }
        )
        if out_path:
            Path(out_path).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
