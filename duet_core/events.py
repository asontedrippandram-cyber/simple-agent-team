"""事件总线（events.jsonl + 订阅者）、控制台输出与人机交互接口。"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

from .adapters import RESUME_HINT
from .common import CN, ROLES, fmt_usage, out
from .state import load_state

# ───────────────────────────── 事件总线 & 交互 ─────────────────────────────


def read_events(dd: Path, after_seq: int = 0) -> list[dict]:
    p = dd / "events.jsonl"
    if not p.exists():
        return []
    evs: list[dict] = []
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    ev = json.loads(s)
                except ValueError:
                    continue
                if isinstance(ev, dict) and isinstance(ev.get("seq"), int) and ev["seq"] > after_seq:
                    evs.append(ev)
    except OSError:
        return []
    return evs


def last_event_seq(dd: Path) -> int:
    return max((ev["seq"] for ev in read_events(dd)), default=0)


def _events_stamp(dd: Path):
    """events.jsonl 的身份标记；文件不存在时为 None。"""
    try:
        st = os.stat(dd / "events.jsonl")
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


class EventBus:
    def __init__(self, dd: Path):
        self.dd = dd
        self._lock = threading.RLock()
        self._sinks: list = []
        self._seq = last_event_seq(dd)
        self._stamp = _events_stamp(dd)

    @property
    def last_seq(self) -> int:
        with self._lock:
            return self._seq

    def _sync_if_changed(self) -> None:
        """仅当 events.jsonl 被本实例以外的进程改动过（如命令行续跑、归档）时才重新读盘。"""
        stamp = _events_stamp(self.dd)
        if stamp == self._stamp:
            return
        disk = last_event_seq(self.dd)
        if stamp is None or self._stamp is None or stamp[0] != self._stamp[0]:
            self._seq = disk  # 文件被删除或替换：以磁盘为准
        else:
            self._seq = max(self._seq, disk)
        self._stamp = _events_stamp(self.dd)

    def sync(self) -> int:
        with self._lock:
            self._sync_if_changed()
            return self._seq

    def reset(self) -> None:
        with self._lock:
            self._seq = last_event_seq(self.dd)
            self._stamp = _events_stamp(self.dd)

    def subscribe(self, sink) -> None:
        with self._lock:
            if sink not in self._sinks:
                self._sinks.append(sink)

    def unsubscribe(self, sink) -> None:
        with self._lock:
            if sink in self._sinks:
                self._sinks.remove(sink)

    def emit(self, ev_type: str, **fields) -> dict:
        with self._lock:
            self._sync_if_changed()
            self._seq += 1
            ev = {"seq": self._seq, "ts": time.time(), "type": ev_type, **fields}
            self.dd.mkdir(parents=True, exist_ok=True)
            with open(self.dd / "events.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
                f.flush()
            self._stamp = _events_stamp(self.dd)
            sinks = list(self._sinks)
            for s in sinks:
                try:
                    s(ev)
                except Exception:
                    pass
            return ev


class ConsoleSink:
    def __init__(self, workdir: Path, quiet: bool = False):
        self.wd = workdir
        self.dd = workdir / ".duet"
        self.quiet = quiet
        self._max_rounds = 0
        self._stages_total = 0

    def __call__(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "run_started":
            self._max_rounds = ev.get("max_rounds") or 0
            self._stages_total = len(ev.get("stages") or [])
            st_info = f" · 共 {self._stages_total} 阶段（当前阶段 {ev.get('stage', 1)}）" if self._stages_total >= 2 else ""
            out(
                f"duet · 方案 {ev['plan']} · 实施者={ev['implementer']} · "
                f"验证者={ev['verifier']} · 轮次上限 {ev['max_rounds']}{st_info}"
            )
        elif t == "stage_started":
            self._stages_total = ev.get("total") or self._stages_total
            out(f"\n══ {ev['title']}（{ev['stage']}/{ev['total']}）══")
        elif t == "stage_passed":
            nxt = " → 进入下一阶段" if self._stages_total and ev["stage"] < self._stages_total else ""
            out(f"\n✅ 「{ev['title']}」验证通过（{ev['rounds']} 轮）{nxt}")
        elif t == "turn_started":
            m = f":{ev['model']}" if ev.get("model") else ""
            out(f"\n▶ {ev['label']} → {CN[ev['role']]}（{ev['cli']}{m}）处理中…")
        elif t == "activity":
            if not self.quiet:
                out(f"   [{ev['label']}] · {ev['tool']} {str(ev.get('detail', ''))[:110]}")
        elif t == "turn_finished":
            role = ev["role"]
            block = [f"✔ {ev['label']} {CN[role]}完成 · {ev['secs']:.0f}s · {fmt_usage(ev.get('usage'))}"]
            if not self.quiet:
                head = (ev.get("preview") or "").splitlines()
                block += [f"   │ {ln}" for ln in head]
                total = ev.get("total_lines") or len(head)
                if total > len(head):
                    block.append(f"   │ …（共 {total} 行）")
            rep_rel = os.path.relpath(self.dd / "rounds" / ev["report"], self.wd)
            block.append(f"   报告：{rep_rel}")
            out("\n".join(block))
        elif t == "warning":
            out(f"⚠ {ev['message']}")
        elif t == "waiting":
            out(f"\n⏸  下一步：{ev['desc']}（待发消息见 .duet/pending.md）")
        elif t == "blocked":
            out(f"\n⛔ {CN[ev['role']]} 表示受阻，需要人类介入。最近报告见 .duet/rounds/ 。")
        elif t == "stopped":
            out("\n⏸ 已中断。状态已保存，重新运行 duet.py run 继续。")
        elif t == "error":
            out(f"\n✖ {ev['message']}\n   状态已保存，修复后重新运行 duet.py run 即可从这一步继续。")
        elif t == "run_finished":
            status = ev.get("status")
            if status in ("done", "max_rounds"):
                if status == "max_rounds":
                    mr = self._max_rounds or ev.get("round", 0)
                    out(f"\n⏹ 已达轮次上限 {mr}，验证仍未通过。下一条待发消息已保存在 .duet/pending.md")
                    out(f"   继续：duet.py run --rounds {mr + 2}")
                st = load_state(self.dd) or {
                    "status": status,
                    "round": ev.get("round", 0),
                    "usage": ev.get("usage") or {},
                    "sessions": {},
                    "agents": {},
                }
                title = {"done": "✅ 验证通过", "max_rounds": "⏹ 达到轮次上限", "blocked": "⛔ 受阻"}.get(status, status)
                out(f"\n{title} · 共 {ev.get('round', 0)} 轮")
                for slog in st.get("stage_log") or []:
                    out(f"   阶段 {slog['stage']}：{slog['title']} · {slog['rounds']} 轮")
                if st.get("final_report"):
                    out(f"   最终验证结论：{os.path.relpath(st['final_report'], self.wd)}")
                usage = ev.get("usage") or {}
                for r in ROLES:
                    u = usage.get(r)
                    line = f"   {CN[r]}：{fmt_usage(u)} · {u['turns']} 次调用" if u else f"   {CN[r]}：无用量数据"
                    out(line)
                print_sessions(st)


class Interaction:
    def gate(self, desc: str, to: str, rnd: int) -> str | None:
        return ""

    def blocked(self, role: str) -> str | None:
        return None

    def cancel(self) -> None:
        pass


class ConsoleInteraction(Interaction):
    def gate(self, desc: str, to: str, rnd: int) -> str | None:
        if not sys.stdin.isatty():
            return ""
        ans = input("   [回车]继续 · 输入文字=附加补充说明 · q=暂停退出 > ").strip()
        if ans.lower() == "q":
            return None
        return ans

    def blocked(self, role: str) -> str | None:
        if not sys.stdin.isatty():
            out(f'   处理后运行：duet.py run --note "给{CN[role]}的回复"')
            return None
        ans = input(f"   请输入给{CN[role]}的回复（直接回车=退出）> ").strip()
        return ans or None


def print_sessions(st):
    for r in ROLES:
        sid, cli = st["sessions"].get(r), st["agents"].get(r)
        if sid and cli:
            out(f"   接管{CN[r]}会话：{RESUME_HINT[cli].format(sid=sid)}")
