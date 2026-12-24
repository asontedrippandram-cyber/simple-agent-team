"""Project analysis via local fake CLIs, without sending project data to a provider."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import duet  # noqa: E402
import duet_projects as dp  # noqa: E402
import duet_server  # noqa: E402
from duet_core.projects.planner import ProjectPlanner, render_plan, snapshot  # noqa: E402
from duet_core.projects.planner_tools import BUNDLES, CONFIGURED_MODEL, PLANNER_TOOLS, planner_command  # noqa: E402
from duet_testutil import http_req, planner_cli  # noqa: E402

REPLY = {
    "title": "完善搜索",
    "status": "in_progress",
    "summary": "app.py 已有查询，仍缺少高亮",
    "completed": ["app.py 已实现查询"],
    "uncertain": ["尚无测试通过的记录"],
    "stages": [
        {"title": "结果高亮", "tasks": ["在视图添加高亮"], "checks": ["运行搜索测试并确认高亮"]},
        {"title": "空状态", "tasks": ["增加无结果提示"], "checks": ["用空结果验证提示"]},
    ],
}


class AiPlanningTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.root = self.base / "projects"
        self.wd = self.root / "demo"
        self.wd.mkdir(parents=True)
        self.calls = self.base / "calls"
        self.script = self.base / "fake.json"
        env = patch.dict(os.environ, DUET_HOME=str(self.base / "home"), DUET_FAKE_SCRIPT=str(self.script),
                         DUET_FAKE_STATE=str(self.calls))
        env.start()
        self.addCleanup(env.stop)
        bins = planner_cli(self.base)
        self.config = bins.__enter__()
        self.addCleanup(bins.__exit__, None, None, None)
        self.reply(json.dumps(REPLY, ensure_ascii=False))
        dp.save_settings({"roots": [str(self.root)]})

    def reply(self, text):
        step = {"text": text, "write": {"unwanted.txt": "isolated CLI cwd"}}
        self.script.write_text(json.dumps({"claude": [step], "codex": [step]}))

    def server(self):
        srv = duet_server.create_server(None, port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.manager.shutdown_all)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def post(body, endpoint="/api/projects"):
            status, _, data = http_req(srv.actual_port, "POST", endpoint, token=srv.token, body=body)
            return status, json.loads(data)
        return post

    def test_required_for_create_and_open(self):
        post = self.server()
        # Stage 1-B: POST /api/projects only registers/creates immediately without running AI analysis
        code, data = post({"name": "tpl-proj", "template": "blank", "init_git": False})
        self.assertEqual(code, 201, data)
        self.assertEqual(data["planning"]["status"], "template")
        self.assertTrue((self.root / "tpl-proj" / "PLAN.md").is_file())
        code, data = post({"path": str(self.wd)})
        self.assertEqual(code, 200, data)
        self.assertEqual(data["planning"]["status"], "skipped")
        code, data = post({"name": "plain-empty", "template": "auto", "init_git": False})
        self.assertEqual(code, 201, data)
        self.assertEqual(data["planning"]["status"], "skipped")
        # Explicit AI planning via /plan/generate still requires a configured planner
        pid = dp.register_project(self.wd)["id"]
        code, data = post({"goal": "分析"}, f"/api/p/{pid}/plan/generate")
        self.assertEqual(code, 400)
        self.assertIn("模型", data["error"])
        for value in (None, {}, {"cli": "codex", "model": ""}, {"cli": "unknown", "model": "x"}):
            with self.assertRaises(dp.StoreError):
                dp.save_settings({"planner": value})

    def test_real_cli_protocol_progress_resume_and_cache(self):
        dp.save_settings({"planner": self.config})
        post = self.server()
        plan = self.wd / "PLAN.md"
        plan.write_text("# 搜索\n- [x] 查询\n- [ ] 高亮")
        (self.wd / "app.py").write_text("def find(): pass")
        (self.wd / "test_search.py").write_text("def test_find(): pass")
        (self.wd / "验证计划.md").write_text("空状态验收")
        (self.wd / ".duet").mkdir()
        state = self.wd / ".duet/state.json"
        state.write_text(json.dumps({"stage": 2, "stage_log": ["stage1 PASS"], "status": "stopped", "sessions": {"x": "omitme"}}))
        original = state.read_bytes()
        code, data = post({"name": "demo", "template": "auto"})
        self.assertEqual(code, 201)
        pid = data["project"]["id"]
        gen_url = f"/api/p/{pid}/plan/generate"
        code, gen = post({"force": False}, gen_url)
        self.assertEqual(code, 200, gen)
        self.assertEqual(gen["status"], "generated", gen)
        name = gen["name"]
        self.assertEqual(name, "plans/AI-PLAN.md")
        text = (self.wd / name).read_text()
        self.assertIn("进行中", text)
        self.assertEqual([s["title"] for s in duet.parse_stages(text)], ["阶段 1 · 结果高亮", "阶段 2 · 空状态"])
        self.assertEqual(dp.list_plans(self.wd)["default_plan"], name)
        self.assertIsNone(dp.list_plans(self.wd)["plans"][0]["verification"])
        self.assertTrue(plan.read_text().startswith("# 搜索"))
        self.assertEqual(state.read_bytes(), original)
        self.assertFalse((self.wd / "unwanted.txt").exists())
        prompt = (self.calls / "codex-0.prompt.txt").read_text()
        for evidence in ["def find()", "test_find", "stage1 PASS", "空状态验收", "[ ] 高亮"]:
            self.assertIn(evidence, prompt)
        self.assertNotIn("omitme", prompt)
        self.assertEqual(post({"force": False}, gen_url)[1]["status"], "reused")
        self.assertFalse((self.calls / "codex-1.prompt.txt").exists())
        (self.wd / "app.py").write_text("def find(): return 1")
        self.assertEqual(post({"force": False}, gen_url)[1]["name"], name)
        self.assertIn("return 1", (self.calls / "codex-1.prompt.txt").read_text())

    def test_goal_and_empty_folder_and_claude(self):
        dp.save_settings({"planner": {"cli": "claude", "model": "qa"}})
        post = self.server()
        code, data = post({"name": "empty", "init_git": False})
        self.assertEqual(code, 201)
        path = "/api/p/" + data["project"]["id"] + "/plan/generate"
        code, empty_res = post({"force": False}, path)
        self.assertEqual(code, 200)
        self.assertEqual(empty_res["status"], "empty")
        self.assertFalse(self.calls.exists())
        self.reply(json.dumps({**REPLY, "status": "not_started", "completed": []}))
        result = post({"goal": "启动搜索项目", "force": False}, path)[1]
        self.assertEqual(result["progress"], "待启动")
        self.assertEqual(result["name"], "PLAN.md")
        self.assertIn("启动搜索项目", (self.calls / "claude-0.prompt.txt").read_text())
        self.assertEqual(post({"force": False}, path)[1]["status"], "reused")

    def test_invalid_output_lock_and_user_changes(self):
        dp.register_project(self.wd)
        (self.wd / "README.md").write_text("待实施的项目")
        planner = ProjectPlanner(self.wd)
        with duet.RunLock(self.wd / ".duet", "cli"), self.assertRaises(dp.StoreError):
            planner.generate(self.config)
        self.assertFalse(self.calls.exists())
        name = planner.generate(self.config)["name"]
        (self.wd / name).write_text("用户整理后的版本")
        other = planner.generate(self.config)["name"]
        self.assertNotEqual(name, other)
        self.assertEqual((self.wd / name).read_text(), "用户整理后的版本")
        before = (self.wd / other).read_bytes()
        self.reply("没有结构化结果")
        with self.assertRaises(dp.StoreError):
            planner.generate(self.config, force=True)
        self.assertEqual((self.wd / other).read_bytes(), before)
        self.assertFalse((self.wd / ".duet/run.lock").exists())

    def test_context_uses_git_and_excludes_secrets_and_build_outputs(self):
        subprocess.run(["git", "init", "-q"], cwd=self.wd, check=True)
        (self.wd / "app.py").write_text("def run(): pass\nAPI_KEY='hidden-1'")
        dp.git_init_repo(self.wd)
        (self.wd / "app.py").write_text("def run(): return 1\nAPI_KEY='hidden-1'")
        (self.wd / ".gitignore").write_text("personal.md\n")
        for name in ("personal.md", ".env", "tokens.txt", "secret.py", "vendor/a.js", "node_modules/q/app.js", ".git/inside.md"):
            path = self.wd / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("hidden-2")
        (self.wd / "link.md").symlink_to(self.wd / ".env")
        data = snapshot(self.wd)
        self.assertIn("app.py", data["git_changes"])
        self.assertIn("init", data["commits"])
        self.assertNotIn("hidden-", json.dumps(data))

    def test_discover_save_and_invoke_each_planning_tool(self):
        bins = self.base / "test-cli"
        self.calls.mkdir()
        fake = ROOT / "tests/fakes/planner_tool.py"
        for cli in PLANNER_TOOLS.keys() - {"codex", "claude"}:
            (bins / cli).symlink_to(fake)
        (bins / "opencode2").symlink_to(fake)
        dp.register_project(self.wd)
        (self.wd / "README.md").write_text("分析现有进度" * 2000)
        for idx in range(5):
            (self.wd / f"example{idx}.py").write_text("待验收的代码" * 500)
        planner = ProjectPlanner(self.wd)
        empty_apps = self.base / "NoApps"
        with patch.dict(os.environ, HOME=str(self.base)), \
                patch("duet_core.projects.planner_tools.app_dirs", return_value=(empty_apps,)), \
                patch("duet_core.projects.envdetect.app_dirs", return_value=(empty_apps,)):
            scan = dp.detect_planners()
            self.assertCountEqual(scan["_planners"], PLANNER_TOOLS)
            self.assertNotIn("opencode2", scan["_planners"])
            self.assertEqual(scan["agy"]["models"][0]["id"], "test-agy")
            self.assertEqual(scan["opencode"]["models"][0]["id"], "qa/test")
            self.assertEqual(scan["codebuddy"]["models"][1]["id"], "qa-model")
            for cli in scan["_planners"]:
                model = CONFIGURED_MODEL if scan[cli]["configured_model"] else "qa-model"
                config = dp.save_settings({"planner": {"cli": cli, "model": model}})["planner"]
                result = planner.generate(config, force=True)
                self.assertEqual(result["status"], "generated", cli)
                self.assertEqual(result["name"], "PLAN.md")
                if cli not in ("codex", "claude"):
                    args = json.loads((self.calls / (cli + ".json")).read_text())
                    self.assertNotIn("--auto", args)
                    self.assertNotIn("--yolo", args)
                    self.assertNotIn("--dangerously-skip-permissions", args)
                    self.assertEqual("--model" in args, not scan[cli]["configured_model"])
                    self.assertNotIn(CONFIGURED_MODEL, args)
                    self.assertIn("分析现有进度", (self.calls / (cli + ".txt")).read_text())

    def test_scanner_resolves_bundles_user_paths_and_removal(self):
        apps = self.base / "Local Applications"
        bins = self.base / ".local/bin"
        bins.mkdir(parents=True)
        fake = ROOT / "tests/fakes/planner_tool.py"
        with patch.dict(os.environ, HOME=str(self.base), PATH="/usr/bin:/bin"), \
                patch("duet_core.projects.planner_tools.app_dirs", return_value=(apps,)):
            (bins / "node").symlink_to(fake)
            for cli in ("dsh", "codebuddy"):
                target = apps / BUNDLES[cli]
                target.parent.mkdir(parents=True)
                target.symlink_to(fake)
                self.assertEqual(planner_command(cli)[-1], str(target))
            self.assertEqual(planner_command("codebuddy")[0], str(bins / "node"))
            self.assertEqual(planner_command("dsh"), [str(apps / BUNDLES["dsh"])])
            with self.assertRaises(dp.StoreError):
                dp.validate_planner({"cli": "dsh", "model": "ignored-id"})
            (bins / "opencode2").symlink_to(fake)
            self.assertEqual(planner_command("opencode"), [str(bins / "opencode2")])
            (bins / "opencode2").unlink()
            self.assertFalse(planner_command("opencode"))
            with self.assertRaises(dp.StoreError):
                dp.validate_planner({"cli": "opencode", "model": "qa"})

    def test_format_validation(self):
        for obj in ({}, {**REPLY, "stages": []}, {**REPLY, "stages": [{"title": "missing checks"}]}):
            with self.assertRaises(dp.StoreError):
                render_plan(json.dumps(obj))
