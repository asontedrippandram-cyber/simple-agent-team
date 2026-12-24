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
from .common import CN, ROLES, Cancelled, TurnError, die, out
from .events import ConsoleInteraction, EventBus, Interaction, read_events
from .gitops import git_diff_trees, git_snapshot_tree, snapshot
from .plan_progress import plan_index, progress_prompt, reported_items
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
        live_broker=None,
    ):
        self._lock = threading.RLock()
        self.wd, self.cfg, self.st = workdir, cfg, state
        self.live_broker = live_broker
        if pause_mode in ("never", "stage", "every"):
            self.pause_mode = pause_mode
        else:
            self.pause_mode = "every" if pause else "never"
        self._pause_once = False
        self._stop_event = threading.Event()
        state.setdefault("queued_notes", [])
        self.max_rounds = int(cfg["max_rounds"])
        self.dd = workdir / ".duet"
        for sub in ("rounds", "raw"):
            (self.dd / sub).mkdir(parents=True, exist_ok=True)
        self.bus = bus or EventBus(self.dd)
        self.interaction = interaction or ConsoleInteraction()
        self.agents = {r: ADAPTERS[cfg[r]["cli"]](r, cfg[r], workdir, self.dd, int(cfg["turn_timeout_sec"])) for r in ROLES}
        self._running_agents: dict[str, object] = {}
        models = state.setdefault("models", {})
        efforts = state.setdefault("efforts", {})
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
        implementation = self.plan_text[:state.get("implementation_chars")]
        self.plan_lines = implementation.split("\n")
        self.plan_index = plan_index(implementation, self.multi_stage)
        if self.plan_text:
            # 冻结副本：发给 agent 的方案路径指向它，续跑时不受方案文件后续编辑的影响
            (self.dd / "plan.md").write_text(self.plan_text, encoding="utf-8")
        if state["stages"] and self.plan_text:
            # A separate verification document can contain its own stage headings.
            self.stages_data = parse_stages(self.plan_text[:state.get("implementation_chars")])
            if len(self.stages_data) < len(state["stages"]):
                die(
                    f"方案与任务开始时不一致：任务记录了 {len(state['stages'])} 个阶段，冻结的方案里只解析出 "
                    f"{len(self.stages_data)} 个。请恢复方案后重试，或用 --fresh 重新开始"
                )
        for r in ROLES:  # 支持中途动态切换 CLI：清掉旧 CLI 专属会话并在下一次调用自动注入交接上下文
            prev = state["agents"].get(r)
            if prev and prev != cfg[r]["cli"]:
                if state["sessions"].get(r) or state.get("phase") == "loop" or r in (state.get("boot") or {}):
                    state["sessions"][r] = None
                    state.setdefault("rehydrate_roles", {})[r] = {"from_cli": prev, "to_cli": cfg[r]["cli"]}
            state["agents"][r] = cfg[r]["cli"]
            models[r] = cfg[r].get("model") or ""
            efforts[r] = str(cfg[r].get("effort") or "").strip()

    def snapshot_state(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self.st))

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
        with self._lock:
            self.st.setdefault("queued_notes", []).append(text)
            self.save()

    def pending_notes(self) -> list[str]:
        with self._lock:
            return list(self.st.get("queued_notes") or [])

    def remove_note(self, idx: int) -> bool:
        with self._lock:
            notes = self.st.setdefault("queued_notes", [])
            if 0 <= idx < len(notes):
                notes.pop(idx)
                self.save()
                return True
            return False

    def _drain_notes_list(self) -> list[str]:
        with self._lock:
            notes = list(self.st.get("queued_notes") or [])
            if notes:
                self.st["queued_notes"] = []
        return notes

    def _drain_notes(self) -> str:
        return "".join(f"\n【人类补充】\n{n}\n" for n in self._drain_notes_list())

    def cancel(self) -> None:
        self._stop_event.set()
        with self._lock:
            seen = list(self.agents.values()) + list(self._running_agents.values())
        for ag in dict.fromkeys(seen):
            ag.cancel()
        self.interaction.cancel()

    def active_process_snapshots(self) -> dict:
        with self._lock:
            targets = {r: (self._running_agents.get(r) or self.agents[r]) for r in ROLES}
        out_snaps = {}
        for r, ag in targets.items():
            snap = ag.process_snapshot()
            if snap:
                out_snaps[r] = snap
        return out_snaps

    def update_role_config(self, role: str, spec: dict) -> dict:
        """在运行/暂停中动态热更新某个角色的 CLI、模型、思考等级或权限参数，于该角色下一次调用生效。"""
        if role not in ROLES:
            die(f"未知角色：{role}")
        cli = str(spec.get("cli") or "").strip()
        if cli not in ADAPTERS:
            die(f"不支持的 cli: {cli}")
        full_spec = json.loads(json.dumps(spec))
        full_spec["cli"] = cli
        full_spec["model"] = str(full_spec.get("model") or "").strip()
        full_spec["effort"] = str(full_spec.get("effort") or "").strip()
        new_ag = ADAPTERS[cli](role, full_spec, self.wd, self.dd, int(self.cfg["turn_timeout_sec"]))
        with self._lock:
            prev_cli = self.st["agents"].get(role) or self.cfg[role]["cli"]
            cli_changed = cli != prev_cli
            in_flight = role in self._running_agents
            self.cfg[role] = full_spec
            self.agents[role] = new_ag
            self.st["agents"][role] = cli
            self.st.setdefault("models", {})[role] = new_ag.model
            self.st.setdefault("efforts", {})[role] = new_ag.effort
            rc = self.st.setdefault("run_config", {})
            rc[role] = {
                "cli": cli,
                "model": new_ag.model,
                "effort": new_ag.effort,
                "args": list(full_spec["args"]) if isinstance(full_spec.get("args"), list) else None,
            }
            if cli_changed:
                cur_sid = self.st["sessions"].get(role)
                by_cli = self.st.setdefault("sessions_by_cli", {}).setdefault(role, {})
                if cur_sid and prev_cli:
                    by_cli[prev_cli] = cur_sid
                restored_sid = by_cli.get(cli)
                if restored_sid:
                    # A -> B -> A round-trip: restore original CLI session without bogus handoff
                    self.st["sessions"][role] = restored_sid
                    (self.st.get("rehydrate_roles") or {}).pop(role, None)
                else:
                    had_history = bool(
                        cur_sid
                        or by_cli
                        or self.st.get("phase") == "loop"
                        or role in (self.st.get("boot") or {})
                        or in_flight
                    )
                    self.st["sessions"][role] = None
                    if had_history:
                        self.st.setdefault("rehydrate_roles", {})[role] = {"from_cli": prev_cli, "to_cli": cli}
            self.save()
        return {
            "role": role,
            "cli": cli,
            "model": new_ag.model,
            "effort": new_ag.effort,
            "cli_changed": cli_changed,
            "in_flight": in_flight,
        }

    def _build_rehydrate_prefix(self, role: str, info: dict, kind: str = "handoff") -> str:
        """跨 CLI 切换时，为新接棒的 Agent 构造精炼的角色规则与进度交接上下文。"""
        tpl = prompt_file(self.dd, f"{role}.md")
        cut = tpl.find("## 方案")
        rules_part = tpl[:cut].strip() if cut > 0 else tpl.strip()
        if role == "verifier" and kind == "tests":
            t_start = tpl.find("## 现在开始：建测试轮")
            if t_start > 0:
                rules_part = rules_part + "\n\n" + tpl[t_start:].strip()
        rules_rendered = render(
            rules_part,
            tests_dir=self.cfg["tests_dir"],
            plan_path=self.rel(self.dd / "plan.md"),
            plan="",
            stage_note="",
        ).strip()
        with self._lock:
            stage_log = list(self.st.get("stage_log") or [])
            stage_num = self.stage_num
            stage_total = self.stage_total
            stage_title = self.stage_title
            rnd = int(self.st.get("round") or 0)
        lines = [
            f"【角色交接上下文：你已接替原 {info.get('from_cli') or '旧 Agent'} 担任「{CN[role]}」继续协作】",
            "仓库中已保留此前所有代码、测试与提交记录。请勿从头推翻已完成工作。",
            f"- 冻结方案文件：`{self.rel(self.dd / 'plan.md')}`（可按需直接阅读）",
        ]
        if self.multi_stage:
            lines.append(f"- 当前阶段：阶段 {stage_num}/{stage_total}（{stage_title}），当前轮次：第 {max(1, rnd)} 轮")
            if stage_log:
                passed_txt = "；".join(f"阶段 {x['stage']}「{x['title']}」（{x['rounds']} 轮通过）" for x in stage_log)
                lines.append(f"- 已通过阶段：{passed_txt}")
            if 0 <= stage_num - 1 < len(self.stages_data):
                st_txt = self.stages_data[stage_num - 1]["text"].strip()
                if len(st_txt) <= 4000:
                    lines.append("\n### 当前阶段方案内容\n" + st_txt)
        else:
            lines.append(f"- 当前轮次：第 {max(1, rnd)} 轮")
        rdir = self.dd / "rounds"
        if rdir.is_dir():
            recent = sorted(
                (p for p in rdir.glob("*.md") if p.is_file() and not p.name.endswith(".in.md")),
                key=lambda p: p.stat().st_mtime,
            )[-3:]
            if recent:
                rels = "、".join(f"`{self.rel(p)}`" for p in recent)
                lines.append(f"- 最近轮次记录（按需查阅）：{rels}")
        return (
            rules_rendered
            + "\n\n---\n"
            + "\n".join(lines)
            + "\n---\n\n请基于以上角色规范与交接上下文，直接处理下方当前消息：\n\n"
        )

    # ---- 持久化
    def save(self):
        with self._lock:
            save_state(self.dd, self.st)

    def rel(self, p):
        return os.path.relpath(p, self.wd)

    def _next_label(self, base: str) -> str:
        with self._lock:
            rounds = self.dd / "rounds"
            cand = base
            n = 2
            while (rounds / f"{cand}.md").exists() or (rounds / f"{cand}.in.md").exists():
                cand = f"{base}-{n}"
                n += 1
            return cand

    # ---- 单轮调用
    def _call_agent(self, ag, role, msg, sent_name, on_act, on_progress, on_live=None):
        """调用 agent；疑似临时故障时自动重试（次数见 cfg["cli_retries"]），每次重试都使用进入本轮时的会话。"""
        retries = max(0, int(self.cfg.get("cli_retries", 2)))
        base_delay = max(0.0, float(self.cfg.get("retry_delay_sec", 3)))
        with self._lock:
            session = self.st["sessions"].get(role)
        attempts = []
        for attempt in range(retries + 1):
            if self._stop_event.is_set():
                raise Cancelled()
            res = ag.run(
                msg, session, on_activity=on_act, on_progress=on_progress,
                stop_event=self._stop_event, full_text_path=self.dd / "rounds" / sent_name,
                on_live=on_live,
            )
            attempts.append(res)
            err = res["error"]
            if not err or attempt >= retries or not is_transient_error(err):
                break
            delay = base_delay * (attempt + 1)
            self.bus.emit(
                "warning", role=role, stage=self.stage_num, round=max(1, int(self.st.get("round") or 1)),
                retry=attempt + 1, retry_delay=delay,
                message=(f"{CN[role]}的调用失败，{delay:g} 秒后自动重试（第 {attempt + 1}/{retries} 次）：{err[:200]}")
            )
            if self._stop_event.wait(delay):
                raise Cancelled()
        return attempts

    def turn(self, role, msg, label, rnd=None, kind="handoff", parallel: bool = False):
        if self._stop_event.is_set():
            raise Cancelled()
        with self._lock:
            ag = self.agents[role]
            self._running_agents[role] = ag
            turn_rnd = self.st["round"] if rnd is None else rnd
            is_stage1_bootstrap = self.st.get("phase") == "bootstrap" and self.stage_num == 1
            rehydrate_info = (
                dict((self.st.get("rehydrate_roles") or {}).get(role) or {})
                if (kind != "say" and not is_stage1_bootstrap and not self.st["sessions"].get(role))
                else {}
            )
        turn_ok = False
        turn_err = ""
        turn_usage = None
        t0 = time.time()
        try:
            actual_label = self._next_label(label)
            sent_name = f"{actual_label}.in.md"
            if rehydrate_info:
                msg = self._build_rehydrate_prefix(role, rehydrate_info, kind=kind) + msg
            note, allowed = progress_prompt(self.plan_lines, self.plan_index, self.stage_num, role, kind)
            msg += note
            (self.dd / "rounds" / sent_name).write_text(msg, encoding="utf-8")
            if self.live_broker is not None:
                self.live_broker.begin_turn(
                    role,
                    label=actual_label,
                    cli=ag.cli,
                    model=ag.model,
                    effort=ag.effort,
                    prompt=msg,
                )
            self.bus.emit(
                "turn_started",
                label=actual_label,
                role=role,
                cli=ag.cli,
                model=ag.model,
                effort=ag.effort,
                stage=self.stage_num,
                round=turn_rnd,
                kind=kind,
            )
            t0 = time.time()

            def on_act(tool, detail):
                self.bus.emit("activity", label=actual_label, role=role, tool=tool, detail=detail[:200])

            def on_progress(message):
                active = reported_items(message, allowed).get("active")
                if active:
                    self.bus.emit("plan_focus", role=role, label=actual_label, stage=self.stage_num, line=active[-1])

            on_live = (lambda item: self.live_broker.publish(role, item)) if self.live_broker is not None else None
            is_say = kind == "say"
            before_tree = None if is_say else git_snapshot_tree(self.wd)
            attempts = self._call_agent(ag, role, msg, sent_name, on_act, on_progress if allowed else None, on_live=on_live)
            res = attempts[-1]
            turn_usage = res.get("usage")
            after_tree = git_snapshot_tree(self.wd) if before_tree else None
            raw_changes = git_diff_trees(self.wd, before_tree, after_tree) if (before_tree and after_tree) else []
            changes = raw_changes
            if parallel and raw_changes:
                # 并行首轮两角色共享工作区，按职责目录过滤避免把对方同期改动混入本轮卡片
                tprefix = Path(self.cfg["tests_dir"]).as_posix().strip("/") + "/"
                if role == "implementer":
                    changes = [c for c in raw_changes if not c["path"].startswith(tprefix)]
                elif role == "verifier":
                    changes = [c for c in raw_changes if c["path"].startswith(tprefix)]
            with self._lock:
                for a in attempts:
                    if (
                        a["session"]
                        and self.st["agents"].get(role) == ag.cli
                        and (not a["error"] or self.st["sessions"].get(role))
                    ):
                        self.st["sessions"][role] = a["session"]
                        self.st.setdefault("sessions_by_cli", {}).setdefault(role, {})[ag.cli] = a["session"]
                    if a["usage"]:
                        tot = self.st["usage"].setdefault(role, {"in": 0, "cached": 0, "out": 0, "turns": 0})
                        for k in ("in", "cached", "out"):
                            tot[k] += a["usage"][k]
                        tot["turns"] += 1
                if not is_say and before_tree and after_tree:
                    self.st.setdefault("turn_trees", {})[actual_label] = {
                        "before": before_tree,
                        "after": after_tree,
                        "changes": changes,
                        "parallel": bool(parallel),
                    }
                self.save()
            if res["error"]:
                turn_err = str(res["error"])
                if not is_say:
                    with self._lock:
                        self.st["last_error"] = {"role": role, "label": actual_label, "message": res["error"]}
                        self.save()
                self.bus.emit("turn_failed", role=role, label=actual_label, message=str(res["error"])[:200])
                raise TurnError(f"{CN[role]} 本轮失败：{res['error']}\n  原始日志：{self.rel(res['raw'])}")
            turn_ok = True
            if not is_say:
                with self._lock:
                    self.st["last_error"] = None
                    if rehydrate_info and self.st["agents"].get(role) == ag.cli:
                        rr = self.st.get("rehydrate_roles")
                        if isinstance(rr, dict):
                            rr.pop(role, None)
                            if not rr:
                                self.st.pop("rehydrate_roles", None)
                    self.save()
        finally:
            if self.live_broker is not None:
                self.live_broker.end_turn(role, ok=turn_ok, error=turn_err, secs=round(time.time() - t0, 2), usage=turn_usage)
            with self._lock:
                if self._running_agents.get(role) is ag:
                    self._running_agents.pop(role, None)
        text = res["text"].strip() or "(空回复)"
        report_name = f"{actual_label}.md"
        path = self.dd / "rounds" / report_name
        path.write_text(text + "\n", encoding="utf-8")
        with self._lock, open(self.dd / "transcript.md", "a", encoding="utf-8") as f:
            f.write(f"\n\n## {actual_label} → {CN[role]}\n\n{msg}\n\n## {actual_label} ← {CN[role]}\n\n{text}\n")
        lines = text.splitlines()
        turn_status = final_marker(STATUS_RE, text) if role == "implementer" else None
        turn_verdict = final_marker(VERDICT_RE, text) if (role == "verifier" and kind != "tests") else None
        progress = {}
        if allowed and kind != "tests" and (turn_status or turn_verdict):
            progress = reported_items(text, allowed)
            progress.pop("active", None)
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
            plan_progress=progress,
            preview="\n".join(lines[:14]),
            total_lines=len(lines),
            kind=kind,
            changes=changes,
            parallel=bool(parallel),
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
        with self._lock:
            self.st["pending"] = {"role": role, "msg": msg, "round": rnd, "kind": kind}
            self.st["status"] = "running"
            self.st["blocked_role"] = None
            self.st["waiting"] = None
            self.save()
        self.bus.emit("handoff", to=role, round=rnd, kind=kind)

    def block(self, role):
        with self._lock:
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
                with self._lock:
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
                    with self._lock:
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
            with self._lock:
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
        with self._lock:
            self.st["status"] = "waiting"
            self.st["waiting"] = waiting_info
            self.save()
        self.bus.emit("waiting", **waiting_info)
        ans = self.interaction.gate(desc, to, rnd)
        if self._stop_event.is_set():
            raise Cancelled()
        if ans is None:
            with self._lock:
                self.st["waiting"] = None
                self.st["status"] = "stopped"
                self.save()
            return None
        with self._lock:
            self.st["waiting"] = None
            self.st["status"] = "running"
            self.save()
        return ans

    def build_bootstrap_msgs(self) -> dict[str, str]:
        with self._lock:
            boot_note = self.st.get("boot_note")
            boot_notes = list(self.st.get("boot_notes") or [])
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
        if boot_note:
            msgs = {r: m + f"\n【人类补充】\n{boot_note}\n" for r, m in msgs.items()}
        for bn in boot_notes:
            msgs = {r: m + f"\n【人类补充】\n{bn}\n" for r, m in msgs.items()}
        return msgs

    def bootstrap(self):
        st = self.st
        with self._lock:
            todo = [r for r in ROLES if r not in st["boot"]]
            prev_stage = (st.get("stage_log") or [None])[-1] if (self.multi_stage and self.stage_num >= 2) else None
        note = ""
        if todo:
            is_switch = self.multi_stage and self.stage_num >= 2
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
        extra_list = self._drain_notes_list()
        if note:
            extra_list.append(note)
        announce_stage = False
        with self._lock:
            if extra_list:
                st.setdefault("boot_notes", []).extend(extra_list)
            if int(st.get("round") or 0) < 1:
                st["round"] = 1
            if self.multi_stage and st.get("_announced_stage") != self.stage_num:
                st["_announced_stage"] = self.stage_num
                announce_stage = True
            self.save()
        if announce_stage:
            self.bus.emit("stage_started", stage=self.stage_num, total=self.stage_total, title=self.stage_title)
        msgs = self.build_bootstrap_msgs()
        pfx = self.prefix()
        labels = {"implementer": f"{pfx}R01-implementer", "verifier": f"{pfx}R00-verifier-tests"}
        kinds = {"implementer": "bootstrap", "verifier": "tests"}
        rnds = {"implementer": 1, "verifier": 0}
        tdir = self.wd / self.cfg["tests_dir"]
        before_existing_tests = snapshot(tdir)
        is_parallel = len(todo) > 1
        errors = []

        def work(r):
            try:
                _, path = self.turn(r, msgs[r], labels[r], rnd=rnds[r], kind=kinds[r], parallel=is_parallel)
                with self._lock:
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
            self.bus.emit(
                "warning", stage=self.stage_num, round=1,
                message="验证者的建测试汇报中没有 `TESTS: READY`，请留意其测试计划。",
            )
        boot_notes = ""
        if before_existing_tests and "implementer" in todo:
            after_tests = snapshot(tdir)
            modified_existing = sorted(k for k in before_existing_tests if after_tests.get(k) != before_existing_tests[k])
            if modified_existing:
                self.bus.emit(
                    "warning",
                    stage=self.stage_num,
                    round=1,
                    message=(
                        f"首轮期间既有验收测试文件（{self.cfg['tests_dir']}/）发生变更："
                        f"{', '.join(modified_existing[:8])}；请留意是否被实施者改动"
                    ),
                )
                boot_notes = (
                    "⚠ 提示：本阶段首轮期间，既有验收测试文件发生变更："
                    + ", ".join(modified_existing[:20])
                    + "。若非你本人按方案调整，请检查是否被实施者改动。\n"
                )
        with self._lock:
            st.pop("boot_note", None)
            st.pop("boot_notes", None)
            st.update(phase="loop", round=1)
            ipath = Path(st["boot"]["implementer"])
            self.save()
        self.after_impl(ipath.read_text(encoding="utf-8"), ipath, 1, boot_notes)
        return True

    def loop(self, max_rounds):
        st = self.st
        self.max_rounds = int(max_rounds)
        with self._lock:
            st["max_rounds"] = self.max_rounds
            st["pause_mode"] = self.pause_mode
            st["pause_each"] = self.pause_each
            st["last_error"] = None
            if not st.get("base_tree"):
                bt = git_snapshot_tree(self.wd)
                if bt:
                    st["base_tree"] = bt
            self.save()
            plan_rel = self.rel(st["plan"])
            stages_list = list(st.get("stages") or [])
        self.bus.emit(
            "run_started",
            plan=plan_rel,
            implementer=self.cfg["implementer"]["cli"],
            verifier=self.cfg["verifier"]["cli"],
            max_rounds=self.max_rounds,
            pause_each=self.pause_each,
            pause_mode=self.pause_mode,
            stage=self.stage_num,
            stages=stages_list,
        )
        try:
            while True:
                if self._stop_event.is_set():
                    raise Cancelled()
                with self._lock:
                    cur_status = st["status"]
                    cur_round = st["round"]
                    cur_usage = json.loads(json.dumps(st["usage"]))
                    cur_phase = st["phase"]
                    cur_blocked = st.get("blocked_role")
                if cur_status == "done":
                    self.bus.emit("run_finished", status="done", round=cur_round, usage=cur_usage)
                    return 0
                if cur_status == "blocked":
                    r = cur_blocked
                    self.bus.emit("blocked", role=r)
                    ans = self.interaction.blocked(r)
                    if self._stop_event.is_set():
                        raise Cancelled()
                    if not ans:
                        self.bus.emit("run_finished", status="blocked", round=cur_round, usage=cur_usage)
                        return 3
                    self.set_pending(r, f"【人类回复】\n{ans}\n", cur_round, kind="human")
                    continue
                if cur_phase == "bootstrap":
                    if not self.bootstrap():
                        with self._lock:
                            r_now, u_now = st["round"], json.loads(json.dumps(st["usage"]))
                        self.bus.emit("run_finished", status="stopped", round=r_now, usage=u_now)
                        return 0
                    continue
                with self._lock:
                    p = dict(st["pending"])
                if p["role"] == "implementer" and p["round"] > self.max_rounds:
                    with self._lock:
                        st["status"] = "max_rounds"
                        st["waiting"] = None
                        self.save()
                        r_now, u_now = st["round"], json.loads(json.dumps(st["usage"]))
                    self.bus.emit("run_finished", status="max_rounds", round=r_now, usage=u_now)
                    return 2
                note = self.gate(f"转交给{CN[p['role']]}（{self.where(p['round'])}）", to=p["role"], rnd=p["round"])
                if note is None:
                    with self._lock:
                        r_now, u_now = st["round"], json.loads(json.dumps(st["usage"]))
                    self.bus.emit("run_finished", status="stopped", round=r_now, usage=u_now)
                    return 0
                extra = self._drain_notes()
                added = extra + (f"\n【人类补充】\n{note}\n" if note else "")
                with self._lock:
                    if added:
                        st["pending"]["msg"] += added
                        self.save()
                    p = dict(st["pending"])
                msg = p["msg"]
                role, rnd = p["role"], p["round"]
                label = f"{self.prefix()}R{rnd:02d}-{role}" + ("" if p["kind"] == "handoff" else f"-{p['kind']}")
                tdir = self.wd / self.cfg["tests_dir"]
                before = snapshot(tdir) if role == "implementer" else None
                text, path = self.turn(role, msg, label, rnd=rnd, kind=p["kind"])
                with self._lock:
                    st["round"] = rnd
                    self.save()
                if role == "implementer":
                    after = snapshot(tdir)
                    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
                    notes = ""
                    if changed:
                        self.bus.emit(
                            "warning", stage=self.stage_num, round=rnd,
                            message=f"实施者改动了测试目录 {self.cfg['tests_dir']}/：{', '.join(changed[:8])}",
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
            with self._lock:
                st["status"] = "stopped"
                st["waiting"] = None
                self.save()
                r_now, u_now = st["round"], json.loads(json.dumps(st["usage"]))
            self.bus.emit("stopped", reason="user")
            self.bus.emit("run_finished", status="stopped", round=r_now, usage=u_now)
            return 0
        except TurnError as e:
            with self._lock:
                st["status"] = "error"
                st["waiting"] = None
                self.save()
                r_now, u_now = st["round"], json.loads(json.dumps(st["usage"]))
            self.bus.emit("error", stage=self.stage_num, round=max(1, int(r_now or 1)), message=str(e))
            self.bus.emit("run_finished", status="error", round=r_now, usage=u_now)
            return 1
        except KeyboardInterrupt:
            self.cancel()
            with self._lock:
                st["status"] = "stopped"
                st["waiting"] = None
                self.save()
                r_now, u_now = st["round"], json.loads(json.dumps(st["usage"]))
            self.bus.emit("stopped", reason="interrupt")
            self.bus.emit("run_finished", status="stopped", round=r_now, usage=u_now)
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
