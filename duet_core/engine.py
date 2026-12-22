"""协作流程引擎：首轮并行（实施 ∥ 建测试），之后汇报 → 验证 → 修复，直到 PASS；多阶段方案带阶段门禁。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

from .adapters import ADAPTERS, is_transient_error
from .common import CN, ROLES, Cancelled, TurnError, _lock, die, out
from .events import ConsoleInteraction, EventBus, Interaction, read_events
from .gitops import git_diff_trees, git_snapshot_tree, snapshot
from .state import (
    REMIND_MSG,
    STATUS_RE,
    TESTS_RE,
    VERDICT_RE,
    final_marker,
    load_state,
    parse_stages,
    prompt_file,
    render,
    save_state,
)


class Team:
    def __init__(
        self,
        workdir: Path,
        cfg,
        state,
        pause=False,
        pause_mode: str | None = None,
        bus: EventBus | None = None,
        interaction: Interaction | None = None,
    ):
        self.wd, self.cfg, self.st = workdir, cfg, state
        if pause_mode in ("never", "stage", "every"):
            self.pause_mode = pause_mode
        else:
            self.pause_mode = "every" if pause else "never"
        self._pause_once = False
        self._stop_event = threading.Event()
        self._queued_notes: list[str] = []
        self.max_rounds = int(cfg["max_rounds"])
        self.dd = workdir / ".duet"
        for sub in ("rounds", "raw"):
            (self.dd / sub).mkdir(parents=True, exist_ok=True)
        self.bus = bus or EventBus(self.dd)
        self.interaction = interaction or ConsoleInteraction()
        self.agents = {r: ADAPTERS[cfg[r]["cli"]](r, cfg[r], workdir, self.dd, int(cfg["turn_timeout_sec"])) for r in ROLES}
        models = state.setdefault("models", {})
        state.setdefault("stage", 1)
        state.setdefault("stages", [])
        state.setdefault("stage_log", [])
        self.stages_data: list[dict] = []
        plan_path = Path(state["plan"]) if state.get("plan") else None
        plan_text = state.get("plan_text")
        if plan_text is None and plan_path and plan_path.is_file():
            # 旧版状态没有冻结方案：以当前文件为准补上
            plan_text = plan_path.read_text(encoding="utf-8")
            state["plan_text"] = plan_text
        self.plan_text = plan_text or ""
        if self.plan_text:
            # 冻结副本：发给 agent 的方案路径指向它，续跑时不受方案文件后续编辑的影响
            (self.dd / "plan.md").write_text(self.plan_text, encoding="utf-8")
        if state["stages"] and self.plan_text:
            self.stages_data = parse_stages(self.plan_text)
            if len(self.stages_data) < len(state["stages"]):
                die(
                    f"方案与任务开始时不一致：任务记录了 {len(state['stages'])} 个阶段，冻结的方案里只解析出 "
                    f"{len(self.stages_data)} 个。请恢复方案后重试，或用 --fresh 重新开始"
                )
        for r in ROLES:  # 会话属于某个 CLI，中途换 CLI 需要重新开始
            prev = state["agents"].get(r)
            if prev and prev != cfg[r]["cli"] and state["sessions"].get(r):
                die(f"{CN[r]} 的会话来自 {prev}，现配置为 {cfg[r]['cli']}；请用 --fresh 重新开始")
            state["agents"][r] = cfg[r]["cli"]
            models[r] = cfg[r].get("model") or ""

    @property
    def multi_stage(self) -> bool:
        return len(self.st.get("stages") or []) >= 2

    @property
    def stage_num(self) -> int:
        return int(self.st.get("stage") or 1)

    @property
    def stage_total(self) -> int:
        return len(self.st.get("stages") or [])

    @property
    def stage_title(self) -> str:
        stages = self.st.get("stages") or []
        idx = self.stage_num - 1
        return stages[idx] if 0 <= idx < len(stages) else ""

    def prefix(self) -> str:
        return f"P{self.stage_num}-" if self.multi_stage else ""

    def where(self, rnd: int) -> str:
        return f"阶段 {self.stage_num}/{self.stage_total} · 第 {rnd} 轮" if self.multi_stage else f"第 {rnd} 轮"

    @property
    def pause_each(self) -> bool:
        return self.pause_mode == "every"

    def request_pause(self) -> None:
        self._pause_once = True

    def add_note(self, text: str) -> None:
        with _lock:
            self._queued_notes.append(text)

    def pending_notes(self) -> list[str]:
        with _lock:
            return list(self._queued_notes)

    def remove_note(self, idx: int) -> bool:
        with _lock:
            if 0 <= idx < len(self._queued_notes):
                self._queued_notes.pop(idx)
                return True
            return False

    def _drain_notes(self) -> str:
        with _lock:
            notes = list(self._queued_notes)
            self._queued_notes.clear()
        return "".join(f"\n【人类补充】\n{n}\n" for n in notes)

    def cancel(self) -> None:
        self._stop_event.set()
        for ag in self.agents.values():
            ag.cancel()
        self.interaction.cancel()

    # ---- 持久化
    def save(self):
        save_state(self.dd, self.st)

    def rel(self, p):
        return os.path.relpath(p, self.wd)

    def _next_label(self, base: str) -> str:
        with _lock:
            rounds = self.dd / "rounds"
            cand = base
            n = 2
            while (rounds / f"{cand}.md").exists() or (rounds / f"{cand}.in.md").exists():
                cand = f"{base}-{n}"
                n += 1
            return cand

    # ---- 单轮调用
    def _call_agent(self, ag, role, msg, sent_name, on_act):
        """调用 agent；疑似临时故障时自动重试（次数见 cfg["cli_retries"]），每次重试都使用进入本轮时的会话。"""
        retries = max(0, int(self.cfg.get("cli_retries", 2)))
        base_delay = max(0.0, float(self.cfg.get("retry_delay_sec", 3)))
        session = self.st["sessions"].get(role)
        attempts = []
        for attempt in range(retries + 1):
            if self._stop_event.is_set():
                raise Cancelled()
            res = ag.run(
                msg, session, on_activity=on_act, stop_event=self._stop_event, full_text_path=self.dd / "rounds" / sent_name
            )
            attempts.append(res)
            err = res["error"]
            if not err or attempt >= retries or not is_transient_error(err):
                break
            delay = base_delay * (attempt + 1)
            self.bus.emit(
                "warning", message=(f"{CN[role]}的调用失败，{delay:g} 秒后自动重试（第 {attempt + 1}/{retries} 次）：{err[:200]}")
            )
            if self._stop_event.wait(delay):
                raise Cancelled()
        return attempts

    def turn(self, role, msg, label, rnd=None, kind="handoff"):
        if self._stop_event.is_set():
            raise Cancelled()
        ag = self.agents[role]
        actual_label = self._next_label(label)
        sent_name = f"{actual_label}.in.md"
        (self.dd / "rounds" / sent_name).write_text(msg, encoding="utf-8")
        turn_rnd = self.st["round"] if rnd is None else rnd
        self.bus.emit(
            "turn_started",
            label=actual_label,
            role=role,
            cli=ag.cli,
            model=ag.model,
            stage=self.stage_num,
            round=turn_rnd,
            kind=kind,
        )
        t0 = time.time()

        def on_act(tool, detail):
            self.bus.emit("activity", label=actual_label, role=role, tool=tool, detail=detail[:200])

        before_tree = git_snapshot_tree(self.wd)
        attempts = self._call_agent(ag, role, msg, sent_name, on_act)
        res = attempts[-1]
        after_tree = git_snapshot_tree(self.wd) if before_tree else None
        changes = git_diff_trees(self.wd, before_tree, after_tree) if (before_tree and after_tree) else []
        with _lock:
            for a in attempts:
                if a["session"]:
                    self.st["sessions"][role] = a["session"]
                if a["usage"]:
                    tot = self.st["usage"].setdefault(role, {"in": 0, "cached": 0, "out": 0, "turns": 0})
                    for k in ("in", "cached", "out"):
                        tot[k] += a["usage"][k]
                    tot["turns"] += 1
            if before_tree and after_tree:
                self.st.setdefault("turn_trees", {})[actual_label] = {
                    "before": before_tree,
                    "after": after_tree,
                    "changes": changes,
                }
            self.save()
        if res["error"]:
            with _lock:
                self.st["last_error"] = {"role": role, "label": actual_label, "message": res["error"]}
                self.save()
            raise TurnError(f"{CN[role]} 本轮失败：{res['error']}\n  原始日志：{self.rel(res['raw'])}")
        with _lock:
            self.st["last_error"] = None
            self.save()
        text = res["text"].strip() or "(空回复)"
        report_name = f"{actual_label}.md"
        path = self.dd / "rounds" / report_name
        path.write_text(text + "\n", encoding="utf-8")
        with _lock, open(self.dd / "transcript.md", "a", encoding="utf-8") as f:
            f.write(f"\n\n## {actual_label} → {CN[role]}\n\n{msg}\n\n## {actual_label} ← {CN[role]}\n\n{text}\n")
        lines = text.splitlines()
        turn_status = final_marker(STATUS_RE, text) if role == "implementer" else None
        turn_verdict = final_marker(VERDICT_RE, text) if (role == "verifier" and kind != "tests") else None
        self.bus.emit(
            "turn_finished",
            label=actual_label,
            role=role,
            stage=self.stage_num,
            round=turn_rnd,
            secs=round(time.time() - t0, 2),
            usage=res["usage"],
            report=report_name,
            sent=sent_name,
            status=turn_status,
            verdict=turn_verdict,
            preview="\n".join(lines[:14]),
            total_lines=len(lines),
            kind=kind,
            changes=changes,
        )
        return text, path

    # ---- 流程
    def inline(self, text, path):
        lim = int(self.cfg["inline_limit"])
        if len(text) <= lim:
            return text
        return f"（报告较长，完整内容见文件 `{self.rel(path)}`，请直接阅读该文件。以下为开头部分）\n\n" + text[:2000] + "\n…"

    def set_pending(self, role, msg, rnd, kind="handoff"):
        extra = self._drain_notes()
        if extra:
            msg = msg + extra
        self.st["pending"] = {"role": role, "msg": msg, "round": rnd, "kind": kind}
        self.st["status"] = "running"
        self.st["blocked_role"] = None
        self.st["waiting"] = None
        self.save()
        self.bus.emit("handoff", to=role, round=rnd, kind=kind)

    def block(self, role):
        self.st.update(status="blocked", blocked_role=role, pending=None, waiting=None)
        self.save()

    def after_impl(self, text, path, rnd, notes=""):
        if final_marker(STATUS_RE, text) == "BLOCKED":
            return self.block("implementer")
        self.set_pending(
            "verifier",
            render(
                prompt_file(self.dd, "to_verifier.md"),
                round=rnd,
                where=self.where(rnd),
                report=self.inline(text, path),
                notes=notes,
            ),
            rnd,
        )

    def after_verify(self, text, path, rnd, reminded):
        v = final_marker(VERDICT_RE, text)
        if v == "PASS":
            if self.multi_stage:
                rep_rel = self.rel(path)
                self.st.setdefault("stage_log", []).append(
                    {
                        "stage": self.stage_num,
                        "title": self.stage_title,
                        "rounds": rnd,
                        "report": rep_rel,
                    }
                )
                self.bus.emit("stage_passed", stage=self.stage_num, title=self.stage_title, rounds=rnd, report=rep_rel)
                if self.stage_num < self.stage_total:
                    self.st.update(
                        stage=self.stage_num + 1,
                        phase="bootstrap",
                        round=0,
                        boot={},
                        pending=None,
                        waiting=None,
                        status="running",
                    )
                    self.save()
                    return
            self.st.update(status="done", pending=None, waiting=None, final_report=str(path))
            self.save()
        elif v == "FAIL":
            self.set_pending(
                "implementer",
                render(
                    prompt_file(self.dd, "to_implementer.md"),
                    round=rnd,
                    where=self.where(rnd),
                    next_round=rnd + 1,
                    report=self.inline(text, path),
                ),
                rnd + 1,
            )
        elif v == "BLOCKED" or reminded:
            self.block("verifier")
        else:
            self.set_pending("verifier", REMIND_MSG, rnd, kind="remind")

    def gate(self, desc: str, to: str, rnd: int, is_stage_switch: bool = False, prev_stage: dict | None = None):
        """--pause / --pause-at-stage 或一次性暂停：转交前让人类确认/补充。返回补充文字，或 None 表示退出。"""
        if self._stop_event.is_set():
            raise Cancelled()
        should_pause = self.pause_mode == "every" or self._pause_once or (self.pause_mode == "stage" and is_stage_switch)
        if not should_pause:
            return ""
        self._pause_once = False
        if isinstance(self.interaction, ConsoleInteraction) and not sys.stdin.isatty():
            return ""
        waiting_info = {
            "desc": desc,
            "to": to,
            "round": rnd,
            "stage": self.stage_num,
            "stage_switch": is_stage_switch,
            "prev_stage": prev_stage,
        }
        self.st["status"] = "waiting"
        self.st["waiting"] = waiting_info
        self.save()
        self.bus.emit("waiting", **waiting_info)
        ans = self.interaction.gate(desc, to, rnd)
        if self._stop_event.is_set():
            raise Cancelled()
        if ans is None:
            self.st["waiting"] = None
            self.st["status"] = "stopped"
            self.save()
            return None
        self.st["waiting"] = None
        self.st["status"] = "running"
        self.save()
        return ans

    def build_bootstrap_msgs(self) -> dict[str, str]:
        st = self.st
        if self.multi_stage and self.stage_num >= 2:
            stage_obj = self.stages_data[self.stage_num - 1]
            kw = dict(
                stage_title=stage_obj["title"],
                stage_no=self.stage_num,
                stage_total=self.stage_total,
                stage_text=stage_obj["text"],
            )
            msgs = {r: render(prompt_file(self.dd, f"stage_{r}.md"), **kw) for r in ROLES}
        else:
            plan = self.plan_text.strip()
            stage_notes = {"implementer": "", "verifier": ""}
            if self.multi_stage:
                stage_notes["implementer"] = (
                    f"本方案分 {self.stage_total} 个阶段，逐阶段推进：每个阶段须经验证者给出 PASS 才进入下一阶段。"
                    f"现在只做「{self.stage_title}」，不要提前实现后续阶段。\n\n"
                )
                stage_notes["verifier"] = (
                    f"本方案分 {self.stage_total} 个阶段，逐阶段推进：每个阶段须经你给出 PASS 才进入下一阶段。"
                    f"现在只为「{self.stage_title}」编写验收测试，不要为后续阶段写测试；"
                    "建议测试文件按阶段命名（如 test_stage1_*.py）。\n\n"
                )
            msgs = {
                r: render(
                    prompt_file(self.dd, f"{r}.md"),
                    plan=plan,
                    tests_dir=self.cfg["tests_dir"],
                    plan_path=self.rel(self.dd / "plan.md"),
                    stage_note=stage_notes[r],
                )
                for r in ROLES
            }
        if st.get("boot_note"):
            msgs = {r: m + f"\n【人类补充】\n{st['boot_note']}\n" for r, m in msgs.items()}
        return msgs

    def bootstrap(self):
        st = self.st
        todo = [r for r in ROLES if r not in st["boot"]]
        note = ""
        if todo:
            is_switch = self.multi_stage and self.stage_num >= 2
            prev_stage = (st.get("stage_log") or [None])[-1] if is_switch else None
            if is_switch and prev_stage:
                desc = (
                    f"「{prev_stage['title']}」已通过（{prev_stage['rounds']} 轮）→ "
                    f"进入「{self.stage_title}」第 1 轮：实施者开发 ∥ 验证者独立编写验收测试"
                )
            elif self.multi_stage:
                desc = f"「{self.stage_title}」第 1 轮：实施者开发 ∥ 验证者独立编写验收测试"
            else:
                desc = "第 1 轮：实施者开发 ∥ 验证者独立编写验收测试"
            note = self.gate(desc, to="both", rnd=1, is_stage_switch=is_switch, prev_stage=prev_stage)
            if note is None:
                return False
        if self.multi_stage and st.get("_announced_stage") != self.stage_num:
            st["_announced_stage"] = self.stage_num
            self.save()
            self.bus.emit("stage_started", stage=self.stage_num, total=self.stage_total, title=self.stage_title)
        msgs = self.build_bootstrap_msgs()
        extra = self._drain_notes()
        if extra:
            msgs = {r: m + extra for r, m in msgs.items()}
        if note:
            msgs = {r: m + f"\n【人类补充】\n{note}\n" for r, m in msgs.items()}
        pfx = self.prefix()
        labels = {"implementer": f"{pfx}R01-implementer", "verifier": f"{pfx}R00-verifier-tests"}
        kinds = {"implementer": "bootstrap", "verifier": "tests"}
        rnds = {"implementer": 1, "verifier": 0}
        errors = []

        def work(r):
            try:
                _, path = self.turn(r, msgs[r], labels[r], rnd=rnds[r], kind=kinds[r])
                with _lock:
                    st["boot"][r] = str(path)
                    self.save()
            except BaseException as e:  # noqa: BLE001
                errors.append(e)

        ths = [threading.Thread(target=work, args=(r,), daemon=True) for r in todo]
        for t in ths:
            t.start()
        for t in ths:
            while t.is_alive():
                t.join(0.2)
        if self._stop_event.is_set() or any(isinstance(e, Cancelled) for e in errors):
            raise Cancelled()
        if errors:
            raise errors[0]
        vtext = Path(st["boot"]["verifier"]).read_text(encoding="utf-8")
        if not TESTS_RE.search(vtext):
            self.bus.emit("warning", message="验证者的建测试汇报中没有 `TESTS: READY`，请留意其测试计划。")
        st.pop("boot_note", None)
        st.update(phase="loop", round=1)
        ipath = Path(st["boot"]["implementer"])
        self.after_impl(ipath.read_text(encoding="utf-8"), ipath, 1)
        return True

    def loop(self, max_rounds):
        st = self.st
        self.max_rounds = int(max_rounds)
        st["max_rounds"] = self.max_rounds
        st["pause_mode"] = self.pause_mode
        st["pause_each"] = self.pause_each
        if not st.get("base_tree"):
            bt = git_snapshot_tree(self.wd)
            if bt:
                st["base_tree"] = bt
        self.save()
        self.bus.emit(
            "run_started",
            plan=self.rel(st["plan"]),
            implementer=self.cfg["implementer"]["cli"],
            verifier=self.cfg["verifier"]["cli"],
            max_rounds=self.max_rounds,
            pause_each=self.pause_each,
            pause_mode=self.pause_mode,
            stage=self.stage_num,
            stages=list(st.get("stages") or []),
        )
        try:
            while True:
                if self._stop_event.is_set():
                    raise Cancelled()
                if st["status"] == "done":
                    self.bus.emit("run_finished", status="done", round=st["round"], usage=st["usage"])
                    return 0
                if st["status"] == "blocked":
                    r = st["blocked_role"]
                    self.bus.emit("blocked", role=r)
                    ans = self.interaction.blocked(r)
                    if self._stop_event.is_set():
                        raise Cancelled()
                    if not ans:
                        self.bus.emit("run_finished", status="blocked", round=st["round"], usage=st["usage"])
                        return 3
                    self.set_pending(r, f"【人类回复】\n{ans}\n", st["round"], kind="human")
                    continue
                if st["phase"] == "bootstrap":
                    if not self.bootstrap():
                        self.bus.emit("run_finished", status="stopped", round=st["round"], usage=st["usage"])
                        return 0
                    continue
                p = st["pending"]
                if p["role"] == "implementer" and p["round"] > self.max_rounds:
                    st["status"] = "max_rounds"
                    st["waiting"] = None
                    self.save()
                    self.bus.emit("run_finished", status="max_rounds", round=st["round"], usage=st["usage"])
                    return 2
                note = self.gate(f"转交给{CN[p['role']]}（{self.where(p['round'])}）", to=p["role"], rnd=p["round"])
                if note is None:
                    self.bus.emit("run_finished", status="stopped", round=st["round"], usage=st["usage"])
                    return 0
                p = st["pending"]
                extra = self._drain_notes()
                msg = p["msg"] + extra + (f"\n【人类补充】\n{note}\n" if note else "")
                role, rnd = p["role"], p["round"]
                label = f"{self.prefix()}R{rnd:02d}-{role}" + ("" if p["kind"] == "handoff" else f"-{p['kind']}")
                tdir = self.wd / self.cfg["tests_dir"]
                before = snapshot(tdir) if role == "implementer" else None
                text, path = self.turn(role, msg, label, rnd=rnd, kind=p["kind"])
                st["round"] = rnd
                if role == "implementer":
                    after = snapshot(tdir)
                    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
                    notes = ""
                    if changed:
                        self.bus.emit(
                            "warning", message=f"实施者改动了测试目录 {self.cfg['tests_dir']}/：{', '.join(changed[:8])}"
                        )
                        notes = (
                            "⚠ 编排器检测到实施者本轮改动了验收测试目录中的文件："
                            + ", ".join(changed[:20])
                            + "。请审查这些改动是否合理。\n"
                        )
                    self.after_impl(text, path, rnd, notes)
                else:
                    self.after_verify(text, path, rnd, reminded=p["kind"] == "remind")
        except Cancelled:
            st["status"] = "stopped"
            st["waiting"] = None
            self.save()
            self.bus.emit("stopped", reason="user")
            self.bus.emit("run_finished", status="stopped", round=st["round"], usage=st["usage"])
            return 0
        except TurnError as e:
            st["status"] = "error"
            st["waiting"] = None
            self.save()
            self.bus.emit("error", message=str(e))
            self.bus.emit("run_finished", status="error", round=st["round"], usage=st["usage"])
            return 1
        except KeyboardInterrupt:
            self.cancel()
            st["status"] = "stopped"
            st["waiting"] = None
            self.save()
            self.bus.emit("stopped", reason="interrupt")
            self.bus.emit("run_finished", status="stopped", round=st["round"], usage=st["usage"])
            return 130


def archive(dd: Path, quiet: bool = False):
    if not dd.exists():
        return
    names = ["state.json", "pending.md", "transcript.md", "events.jsonl", "plan.md", "rounds", "raw"]
    if not any((dd / n).exists() for n in names):
        return
    st = load_state(dd)
    evs = read_events(dd)
    dst = dd / "archive" / time.strftime("%Y%m%d-%H%M%S")
    n = 2
    base = dst
    while dst.exists():
        dst = Path(f"{base}-{n}")
        n += 1
    dst.mkdir(parents=True, exist_ok=True)
    for name in names:
        if (dd / name).exists():
            shutil.move(str(dd / name), str(dst / name))
    summary = {
        "id": dst.name,
        "plan": st.get("plan") if st else None,
        "status": st.get("status") if st else "unknown",
        "stage": int(st.get("stage") or 1) if st else 1,
        "stages": list(st.get("stages") or []) if st else [],
        "stage_log": list(st.get("stage_log") or []) if st else [],
        "round": int(st.get("round") or 0) if st else 0,
        "agents": dict(st.get("agents") or {}) if st else {},
        "models": dict(st.get("models") or {}) if st else {},
        "usage": dict(st.get("usage") or {}) if st else {},
        "started": evs[0]["ts"] if evs else time.time(),
        "finished": evs[-1]["ts"] if evs else time.time(),
    }
    (dst / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if not quiet:
        out(f"   旧记录已归档到 {dst}")
