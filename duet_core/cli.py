"""命令行子命令：init / run / say / status / reset / serve / install-launcher。"""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
import sys
from pathlib import Path

from .adapters import CLI_DEFAULT_ARGS
from .common import ALIAS, CN, ROLES, TOOL_DIR, DuetError, TurnError, die, fmt_usage, out
from .engine import Team, archive
from .events import ConsoleInteraction, ConsoleSink, EventBus, print_sessions
from .gitops import exclude_from_git
from .locking import RunLock, read_lock
from .state import DEFAULT_CONFIG, load_config, load_state, new_state, read_note, resolve_plan

# 是否安静模式（不显示工具调用与报告预览），由 main() 根据命令行参数设置
QUIET = False


def _cli_prog() -> str:
    name = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else ""
    return name if name in ("tandem.py", "duet.py") else "tandem.py"


def cmd_init(args, wd: Path, dd: Path):
    (dd / "prompts").mkdir(parents=True, exist_ok=True)
    cfg = dd / "config.json"
    if not cfg.exists():
        c = json.loads(json.dumps(DEFAULT_CONFIG))
        c["_comment"] = "cli 可选 claude/codex/agy/opencode/gemini；args 为 null 时使用内置默认权限参数：" + json.dumps(
            CLI_DEFAULT_ARGS, ensure_ascii=False
        )
        cfg.write_text(json.dumps(c, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for p in (TOOL_DIR / "prompts").glob("*.md"):
        tgt = dd / "prompts" / p.name
        if not tgt.exists():
            shutil.copy(p, tgt)
    exclude_from_git(wd)
    out(f"✔ 已生成 {cfg} 与 {dd / 'prompts'}/（可按需修改，修改提示词最好在任务开始前进行）")


def cmd_run(args, wd: Path, dd: Path):
    with RunLock(dd, "cli"):
        st = load_state(dd)
        if args.fresh or st is None:
            if not args.plan:
                die(f"请指定方案文件：{_cli_prog()} run PLAN.md")
            plan = resolve_plan(wd, args.plan)
            if not plan.exists():
                die(f"方案文件不存在：{plan}")
            if st is not None:
                archive(dd)
            st = new_state(plan)
        elif args.plan and resolve_plan(wd, args.plan) != Path(st["plan"]).resolve():
            die(f"已有进行中的任务（方案 {st['plan']}）。继续请省略方案参数；重新开始请加 --fresh")
        dd.mkdir(exist_ok=True)
        exclude_from_git(wd)
        cfg = load_config(dd, args)
        bus = EventBus(dd)
        bus.subscribe(ConsoleSink(wd, quiet=QUIET))
        pause_mode = "every" if args.pause else ("stage" if getattr(args, "pause_at_stage", False) else "never")
        team = Team(wd, cfg, st, pause_mode=pause_mode, bus=bus, interaction=ConsoleInteraction())
        note = read_note(args.note)
        if note:
            if st["status"] == "blocked":
                team.set_pending(st["blocked_role"], f"【人类回复】\n{note}\n", st["round"], kind="human")
            elif st["phase"] == "bootstrap":
                st["boot_note"] = note
            elif st.get("pending"):
                st["pending"]["msg"] += f"\n【人类补充】\n{note}\n"
        if st["status"] in ("max_rounds", "stopped", "error", "waiting"):
            if st.get("pending") is None and st.get("blocked_role") and st["phase"] != "bootstrap":
                st["status"] = "blocked"
            else:
                st["status"] = "running"
            st["waiting"] = None
        team.save()
        return team.loop(int(args.rounds or cfg["max_rounds"]))


def cmd_say(args, wd: Path, dd: Path):
    with RunLock(dd, "cli"):
        st = load_state(dd) or die("还没有进行中的任务")
        role = ALIAS.get(args.role) or die(f"未知角色 {args.role}")
        bus = EventBus(dd)
        bus.subscribe(ConsoleSink(wd, quiet=QUIET))
        team = Team(wd, load_config(dd, args), st, bus=bus)
        if not st["sessions"].get(role):
            die(f"{CN[role]} 还没有会话")
        try:
            text, _ = team.turn(
                role, read_note(args.message), f"{team.prefix()}R{st['round']:02d}-{role}-say", rnd=st["round"], kind="say"
            )
        except TurnError as e:
            bus.emit("error", message=str(e))
            die(str(e))
        if QUIET or len(text.splitlines()) > 14:
            print("\n" + text)
        return 0


def cmd_status(args, wd: Path, dd: Path):
    st = load_state(dd)
    if not st:
        out(f"还没有任务。开始：{_cli_prog()} run PLAN.md")
        return 0
    stages = st.get("stages") or []
    if len(stages) >= 2:
        cur = int(st.get("stage") or 1)
        cur_title = stages[cur - 1] if 1 <= cur <= len(stages) else ""
        progress = f"阶段 {cur}/{len(stages)}（{cur_title}）· {st['phase']} · 状态：{st['status']} · 第 {st['round']} 轮"
        out(f"方案：{st['plan']}\n进度：{progress}")
        if st.get("stage_log"):
            passed = " / ".join(f"阶段 {x['stage']}({x['rounds']}轮)" for x in st["stage_log"])
            out(f"已通过：{passed}")
    else:
        out(f"方案：{st['plan']}\n阶段：{st['phase']} · 状态：{st['status']} · 第 {st['round']} 轮")
    p = st.get("pending")
    if p:
        out(f"下一步：转交给{CN[p['role']]}（第 {p['round']} 轮，{p['kind']}）→ .duet/pending.md")
    for r in ROLES:
        u = st["usage"].get(r)
        if u:
            out(f"{CN[r]}（{st['agents'].get(r)}）：{fmt_usage(u)} · {u['turns']} 次调用")
    rounds = sorted(x for x in (dd / "rounds").glob("*.md") if not x.name.endswith(".in.md"))
    if rounds:
        out("报告：" + "  ".join(x.name for x in rounds[-6:]))
    print_sessions(st)
    return 0


def cmd_reset(args, wd: Path, dd: Path):
    info = read_lock(dd)
    if info:
        die(f"已有运行实例（{info.get('mode', '?')}, pid={info.get('pid')}），无法重置")
    archive(dd)
    out("✔ 已重置（配置与提示词保留）")
    return 0


def cmd_serve(args, wd: Path, dd: Path):
    if str(TOOL_DIR) not in sys.path:
        sys.path.insert(0, str(TOOL_DIR))
    import duet_server

    default_wd = None if getattr(args, "home", False) else wd
    return duet_server.serve(default_wd, host=args.host, port=args.port, open_browser=not args.no_open)


def cmd_install_launcher(args, wd: Path, dd: Path):
    port = int(getattr(args, "port", 8765) or 8765)
    py = shlex.quote(sys.executable)
    is_duet_alias = _cli_prog() == "duet.py"
    entry_file = "duet.py" if is_duet_alias else "tandem.py"
    entry_script = shlex.quote(str(TOOL_DIR / entry_file))
    script_body = f"""#!/usr/bin/env bash
set -euo pipefail
PORT="${{DUET_PORT:-{port}}}"
HOST="127.0.0.1"
URL="http://${{HOST}}:${{PORT}}/#/projects"
LOG_DIR="${{DUET_HOME:-$HOME/.duet}}"
mkdir -p "$LOG_DIR"

is_up() {{
  {py} -c "import socket,sys; s=socket.socket(); s.settimeout(0.4); r=s.connect_ex(('127.0.0.1', int('$PORT'))); s.close(); \
    sys.exit(0 if r==0 else 1)"
}}

if ! is_up; then
  nohup {py} {entry_script} serve --home --host "$HOST" --port "$PORT" --no-open >> "$LOG_DIR/server.log" 2>&1 </dev/null &
  for _ in $(seq 1 50); do
    is_up && break
    sleep 0.1
  done
fi

if [ "${{DUET_NO_OPEN:-0}}" = "1" ]; then
  echo "$URL"
elif command -v open >/dev/null 2>&1; then
  open "$URL"
elif command -v xdg-open >/dev/null 2>&1; then
  xdg-open "$URL"
else
  echo "$URL"
fi
"""
    if sys.platform == "darwin":
        target_dir = Path(args.dir).expanduser().resolve() if args.dir else (Path.home() / "Applications")
        target_dir.mkdir(parents=True, exist_ok=True)
        launcher = target_dir / ("Duet.command" if is_duet_alias else "Tandem.command")
        launcher.write_text(script_body, encoding="utf-8")
        launcher.chmod(0o755)
        out(f"✔ 已生成 macOS 启动器：{launcher}（可直接双击打开）")
        return 0
    bin_dir = Path(args.dir).expanduser().resolve() if args.dir else (Path.home() / ".local" / "bin")
    bin_dir.mkdir(parents=True, exist_ok=True)
    launcher = bin_dir / ("duet-launcher" if is_duet_alias else "tandem-launcher")
    launcher.write_text(script_body, encoding="utf-8")
    launcher.chmod(0o755)
    desktop_dir = Path.home() / ".local" / "share" / "applications"
    desktop_dir.mkdir(parents=True, exist_ok=True)
    desktop = desktop_dir / ("duet.desktop" if is_duet_alias else "tandem.desktop")
    app_name = "Duet" if is_duet_alias else "双轨同行 (Tandem)"
    desktop.write_text(
        f"[Desktop Entry]\nType=Application\nName={app_name}\nExec={launcher}\nTerminal=false\nCategories=Development;\n",
        encoding="utf-8",
    )
    out(f"✔ 已生成启动器：{launcher} 与 {desktop}")
    return 0


def main():
    global QUIET
    ap = argparse.ArgumentParser(prog=_cli_prog(), description="双轨同行 (Tandem) — 极简双 agent 协作：实施者 × 验证者")
    ap.add_argument("-C", "--workdir", default=".", help="项目目录（默认当前目录）")
    ap.add_argument("-q", "--quiet", action="store_true", help="不显示工具调用与报告预览")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def agent_opts(p):
        p.add_argument("--impl", help="实施者 CLI：claude / codex / agy / opencode / gemini，可带模型：codex:gpt-5")
        p.add_argument("--verify", help="验证者 CLI，同上")

    sub.add_parser("init", help="在项目中生成 .duet/config.json 与可编辑的提示词")
    p = sub.add_parser("run", help="开始或继续协作")
    p.add_argument("plan", nargs="?", help="方案文件（首次运行必填）")
    p.add_argument("--rounds", type=int, help="实施轮次上限（覆盖配置）")
    p.add_argument("--pause", action="store_true", help="每次转交前暂停，可确认或追加说明")
    p.add_argument("--pause-at-stage", action="store_true", help="仅在阶段切换处暂停")
    p.add_argument("--note", help="人类补充：受阻时作为回复；否则附加到下一条待发消息。@file 读文件")
    p.add_argument("--fresh", action="store_true", help="归档旧记录并重新开始")
    agent_opts(p)
    p = sub.add_parser("say", help="直接给某个角色发一条消息（不改变流程），如提问或补充")
    p.add_argument("role", help="implementer|impl|a / verifier|verify|b")
    p.add_argument("message", help="消息内容，@file 读文件")
    agent_opts(p)
    sub.add_parser("status", help="查看进度、用量与会话 ID")
    sub.add_parser("reset", help="归档当前任务记录")
    p = sub.add_parser("serve", help="启动本地 Web 界面")
    p.add_argument("--port", type=int, default=8765, help="监听端口（0 为随机端口，默认 8765）")
    p.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    p.add_argument("--no-open", action="store_true", help="启动后不自动打开浏览器")
    p.add_argument("--home", action="store_true", help="打开项目列表视图（不绑定单个项目）")
    p = sub.add_parser("install-launcher", help="生成可双击的桌面启动器（Tandem.command / .desktop）")
    p.add_argument("--dir", help="启动器保存目录（默认 macOS ~/Applications，Linux ~/.local/bin）")
    p.add_argument("--port", type=int, default=8765, help="默认端口（默认 8765）")

    args = ap.parse_args()
    QUIET = args.quiet
    wd = Path(args.workdir).resolve()
    try:
        if args.cmd not in ("install-launcher",) and not (args.cmd == "serve" and args.home) and not wd.is_dir():
            die(f"目录不存在：{wd}")
        dd = wd / ".duet"
        fn = {
            "init": cmd_init,
            "run": cmd_run,
            "say": cmd_say,
            "status": cmd_status,
            "reset": cmd_reset,
            "serve": cmd_serve,
            "install-launcher": cmd_install_launcher,
        }[args.cmd]
        sys.exit(fn(args, wd, dd) or 0)
    except DuetError as e:
        out(f"✖ {e}")
        sys.exit(e.code)
