"""Plan progress belongs to a frozen Markdown revision and a concrete stage."""

import json
import tempfile
import unittest
from pathlib import Path

from duet_core.adapters import _progress_messages
from duet_core.plan_progress import plan_index, progress_prompt, reported_items, revision
from duet_core.projects.planner import render_plan
from duet_core.projects.plans import plan_outline
from duet_testutil import init_fake_project, run_cli


class PlanProgressTest(unittest.TestCase):
    def test_generated_plan_tracks_completed_tasks_but_not_uncertainties(self):
        text, _ = render_plan(json.dumps({
            "title": "搜索", "status": "in_progress", "summary": "已有接口",
            "completed": ["API"], "uncertain": ["移动端"],
            "stages": [
                {"title": "界面", "tasks": ["空状态", "高亮"], "checks": ["可点击"]},
                {"title": "性能", "tasks": ["分页"], "checks": ["测试分页"]},
            ],
        }))
        index = plan_outline(text)["progress"]
        lines = text.splitlines()
        self.assertEqual([lines[n - 1] for n in index["headings"]], ["## 阶段 1 · 界面", "## 阶段 2 · 性能"])
        self.assertEqual([(lines[i["line"] - 1], i["stage"], i["kind"], i["checked"]) for i in index["items"]], [
            ("- API", 0, "work", True), ("- 空状态", 1, "work", False), ("- 高亮", 1, "work", False),
            ("- 可点击", 1, "check", False), ("- 分页", 2, "work", False), ("- 测试分页", 2, "check", False),
        ])

    def test_single_plan_fences_and_explicit_checks(self):
        text = ("# 项目\n- 背景说明\n- [x] 需求\n  * [ ] 步骤\n1. [X] 完成\n"
                "\x60\x60\x60md\n## 阶段 2\n- [ ] 示例\n\x60\x60\x60\n## 下一步 · 用户界面\n- 主题\n### 验收标准\n1. 检查颜色")
        index = plan_outline(text)["progress"]
        self.assertEqual(index["headings"], [])
        self.assertEqual([(i["line"], i["checked"]) for i in index["items"]],
                         [(3, True), (4, False), (5, True), (11, False), (13, False)])
        self.assertEqual(index["revision"], revision(text))
        self.assertNotEqual(index["revision"], revision(text + "\n"))

    def test_scope_respects_stage_role_and_turn(self):
        text = "## Stage 1\n- [x] old\n- first\n### Tests\n- verify\n## Stage 2\n- second"
        index = plan_index(text, True)

        def prompt(role, kind):
            return progress_prompt(text.splitlines(), index, 1, role, kind)

        note, allowed = prompt("implementer", "impl")
        self.assertEqual(allowed, {3})
        self.assertIn("3 - first", note)
        self.assertNotIn("second", note)
        self.assertEqual(prompt("verifier", "tests")[1], {5})
        self.assertEqual(prompt("verifier", "verify")[1], {3, 5})
        self.assertEqual(prompt("verifier", "remind"), ("", set()))
        self.assertEqual(prompt("implementer", "say"), ("", set()))

    def test_non_markers_and_out_of_range_numbers_are_ignored(self):
        text = ("PLAN_ACTIVE: 3\nPLAN_DONE： 3，5,999\n> PLAN_DONE: 4\n例子 PLAN_DONE: 4\n"
                "\x60\x60\x60\nPLAN_DONE: 4\n\x60\x60\x60\nPLAN_REOPEN: 4\nPLAN_ACTIVE: 9999\nPLAN_REOPEN: 3? ")
        self.assertEqual(reported_items(text, {3, 4, 5}), {"active": [3], "done": [3, 5], "reopen": [4]})

    def test_repeated_progress_reports_are_combined(self):
        self.assertEqual(reported_items("PLAN_DONE: 1\nPLAN_DONE: 1,2", {1, 2}), {"done": [1, 2]})

    def test_only_assistant_messages_can_change_focus(self):
        line = "PLAN_ACTIVE: 8"
        for event in [
            {"type": "assistant", "message": {"content": [{"type": "text", "text": line}]}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": line}},
            {"type": "message", "role": "assistant", "content": line},
            {"type": "text", "part": {"text": line}},
        ]:
            self.assertEqual(list(_progress_messages(event)), [line])
        for event in [
            {"type": "message", "role": "user", "content": line},
            {"type": "item.completed", "item": {"type": "command_execution", "text": line}},
            {"type": "assistant", "message": {"content": [{"type": "thinking", "text": line}]}},
        ]:
            self.assertEqual(list(_progress_messages(event)), [])


    def test_run_persists_only_eligible_markers_and_keeps_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            wd = Path(tmp)
            plan = "# Search\n- [x] done\n- [ ] work\n### 验收标准\n- test"
            script = wd / "scenario.json"
            script.write_text(json.dumps({
                "claude": [{"focus": 3, "text": "PLAN_DONE: 2,3,5\nSTATUS: READY"}],
                "codex": [
                    {"focus": 3, "text": "PLAN_DONE: 5\nTESTS: READY"},
                    {"focus": 5, "text": "PLAN_DONE: 3,5\nVERDICT: PASS"},
                ],
            }), encoding="utf-8")
            env = init_fake_project(wd, script, plan_text=plan)
            proc = run_cli(wd, env, "run", "PLAN.md")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual((wd / "PLAN.md").read_text(encoding="utf-8"), plan)
            log = (wd / ".duet/events.jsonl").read_text(encoding="utf-8")
            events = [json.loads(line) for line in log.splitlines()]
            self.assertEqual([e["line"] for e in events if e["type"] == "plan_focus"], [3, 5])
            turns = [e for e in events if e["type"] == "turn_finished"]
            submitted = next(e for e in turns if e["role"] == "implementer")
            self.assertEqual(submitted["plan_progress"], {"done": [3]})
            self.assertFalse(next(e for e in turns if e["kind"] == "tests")["plan_progress"])
            self.assertEqual(turns[-1]["plan_progress"], {"done": [3, 5]})
