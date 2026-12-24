"""Automatic project plan matching, snapshots and execution with fake agents."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import duet  # noqa: E402
import duet_projects as dp  # noqa: E402
import duet_server  # noqa: E402
from duet_testutil import (  # noqa: E402
    FAKES,
    fake_project_config,
    fake_script,
    init_fake_project,
    poll_status,
    run_cli,
    write_fake_config,
)


class MatchingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.wd = self.root / "example"
        self.wd.mkdir()

    def doc(self, name, text="Plan contents"):
        path = self.wd / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_auto_create_opens_existing_without_writing_or_git_init(self):
        main = self.doc("docs/项目实施计划.md", "原始方案")
        self.doc("docs/验证计划.md")
        with patch.dict(os.environ, DUET_HOME=str(self.root / "home")):
            dp.save_settings({"roots": [str(self.root)]})
            project = dp.create_project({"name": "example", "template": "auto", "init_git": True})
            self.assertEqual(project["path"], str(self.wd))
            self.assertEqual(list(self.wd.iterdir()), [self.wd / "docs"])
            self.assertEqual(main.read_text(), "原始方案")
            matches = dp.list_plans(self.wd)
            self.assertEqual(matches["default_plan"], "docs/项目实施计划.md")
            self.assertEqual(matches["plans"][0]["verification"], "docs/验证计划.md")
            with self.assertRaises(dp.StoreError):
                dp.create_project({"name": "example", "template": "blank"})
            dp.create_project({"name": "新项目", "template": "auto", "init_git": False})
            self.assertEqual(dp.list_plans(self.root / "新项目")["plans"], [])

    def test_pairs_topics_and_avoids_guessing(self):
        self.doc("docs/release/01-支付-实施计划.md")
        self.doc("docs/release/02-支付-验收方案.md")
        self.doc("docs/release/退款-验证计划.md")
        self.assertEqual(dp.list_plans(self.wd)["plans"][0]["verification"], "docs/release/02-支付-验收方案.md")
        self.doc("docs/release/支付-测试计划.md")
        self.assertIsNone(dp.list_plans(self.wd)["plans"][0]["verification"])
        self.doc("docs/release/退款-实施计划.md")
        self.assertIsNone(dp.list_plans(self.wd)["default_plan"])
        self.doc("PLAN.md")
        self.assertEqual(dp.list_plans(self.wd)["default_plan"], "PLAN.md")

    def test_legacy_and_bilingual_names(self):
        self.doc("PLANlegacy.md")
        self.doc("文档/实施.md")
        self.doc("文档/验证.md")
        data = dp.list_plans(self.wd)
        self.assertEqual(data["default_plan"], "文档/实施.md")
        self.assertEqual(data["plans"][0]["verification"], "文档/验证.md")
        self.assertIn("PLANlegacy.md", [p["name"] for p in data["plans"]])
        self.doc("项目实施与验证计划.md")
        data = dp.list_plans(self.wd)
        self.assertEqual(data["default_plan"], "项目实施与验证计划.md")
        self.assertIsNone(data["plans"][0]["verification"])

    def test_explicit_headings_and_combined_plan(self):
        self.doc("docs/alpha.md", "# Implementation plan\nDo it")
        self.doc("docs/beta.md", "## 验证计划\n验证")
        data = dp.list_plans(self.wd)
        self.assertEqual(data["default_plan"], "docs/alpha.md")
        self.assertEqual(data["plans"][0]["verification"], "docs/beta.md")
        self.doc("文档/路线图.md", "# Roadmap\n## 实施计划\nX\n## 验证计划\nY")
        data = dp.list_plans(self.wd)
        self.assertEqual(data["default_plan"], "文档/路线图.md")
        self.assertIsNone(data["plans"][0]["verification"])

    def test_excludes_unrelated_docs_private_folders_and_symlinks(self):
        self.doc("README.md", "请查看实施计划.md")
        self.doc("docs/notes.md", "~~~md\n# Implementation Plan\n~~~")
        self.doc("AGENTS.md", "## 实施计划\n## 验证计划")
        self.doc(".duet/plan.md")
        self.doc("docs/.git/PLAN.md")
        self.doc("node_modules/other/PLAN.md")
        outside = self.root / "verification-plan.md"
        outside.write_text("not a project plan")
        (self.wd / "PLAN.md").symlink_to(outside)
        (self.wd / "plans").symlink_to(self.root, target_is_directory=True)
        data = dp.list_plans(self.wd)
        self.assertEqual(data["plans"], [])
        self.assertEqual(data["other_md"], ["AGENTS.md", "README.md"])
        for name in ("../verification-plan.md", "PLAN.md", ".duet/plan.md"):
            with self.assertRaises(dp.StoreError):
                dp.verification_path(self.wd, self.wd / "main.md", name)

    def test_stages_follow_implementation_and_both_roles_get_frozen_text(self):
        main = self.doc("IMPLEMENTATION_PLAN.md", "## Stage 1\nA\n## Stage 2\nB")
        check = self.doc("test-plan.md", "## Stage 1\nCheck A\n## Stage 2\nCheck B")
        st = duet.new_state(main, verification=check)
        self.assertEqual(st["stages"], ["Stage 1", "Stage 2"])
        check.write_text("other version")
        team = duet.Team(self.wd, fake_project_config(), st)
        self.assertEqual(len(team.stages_data), 2)
        self.assertEqual(team.stages_data[1]["text"], "## Stage 2\nB")
        for message in team.build_bootstrap_msgs().values():
            self.assertIn("Check B", message)
            self.assertNotIn("other version", message)
        self.assertIn("Check B", (self.wd / ".duet/plan.md").read_text())

    def test_server_protects_both_files_and_detects_source_edits(self):
        main, check = self.doc("implementation.md"), self.doc("verification.md")
        write_fake_config(self.wd)
        ctl = duet_server.Controller(self.wd)
        with fake_script(FAKES / "scenario_slow.json", self.wd / ".duet-fake"):
            try:
                ctl.start_run({"plan": main.name, "verification_plan": check.name})
                poll_status(ctl.get_state, "running")
                self.assertFalse(ctl.get_state()["plan_edited"])
                locked = ctl.active_running_plan()
                for path in (main, check):
                    self.assertTrue(dp.read_plan(self.wd, path.name, locked)["readonly"])
                    with self.assertRaises(dp.StoreError):
                        dp.write_plan(self.wd, path.name, "overwrite", locked)
                check.write_text("changed externally")
                self.assertTrue(ctl.get_state()["plan_edited"])
            finally:
                ctl.shutdown()

    def test_cli_autodetect_and_explicit_override(self):
        env = init_fake_project(self.wd, FAKES / "scenario_pass.json")
        (self.wd / "PLAN.md").rename(self.wd / "implementation-plan.md")
        self.doc("VERIFICATION_PLAN.md", "check widget")
        result = run_cli(self.wd, env, "run")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("check widget", duet.load_state(self.wd / ".duet")["plan_text"])
        result = run_cli(self.wd, env, "run", "implementation-plan.md", "--fresh")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertNotIn("verification_plan", duet.load_state(self.wd / ".duet"))
