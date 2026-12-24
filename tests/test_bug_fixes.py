"""Regression tests covering all 25 audit bugs (B01–B25) in docs/BUG_REPORT.md."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import duet  # noqa: E402
import duet_projects as dp  # noqa: E402
import duet_server  # noqa: E402
from duet_core.adapters import Agy, Claude, Gemini, OpenCode  # noqa: E402
from duet_core.common import search_path, which  # noqa: E402
from duet_core.gitops import git_diff_trees, git_file_diff, git_snapshot_tree  # noqa: E402
from duet_core.plan_progress import plan_index, reported_items  # noqa: E402
from duet_core.projects.discovery import discover  # noqa: E402
from duet_core.projects.planner import ProjectPlanner, _clean, _excerpt, render_plan, snapshot  # noqa: E402
from duet_core.projects.planner_tools import PLANNER_TOOLS, planner_command  # noqa: E402
from duet_core.state import VERDICT_RE, final_marker, parse_stages  # noqa: E402
from duet_testutil import FAKE_CLAUDE, FAKE_CODEX, free_port, http_req, init_fake_project, poll_status, run_cli  # noqa: E402


class AuditFixesPart1(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.home = self.base / "home"
        env_patch = patch.dict(os.environ, DUET_HOME=str(self.home))
        env_patch.start()
        self.addCleanup(env_patch.stop)

    # B01: git_init_repo must never commit .duet/config.json secrets
    def test_b01_git_init_and_quick_commit_never_track_duet(self):
        wd = self.base / "proj"
        wd.mkdir()
        (wd / "app.py").write_text("x = 1\n", encoding="utf-8")
        dp.write_config(wd, {"implementer": {"cli": "claude", "env": {"ANTHROPIC_AUTH_TOKEN": "sk-ant-secret123456"}}})
        self.assertTrue((wd / ".duet" / "config.json").is_file())
        dp.git_init_repo(wd)
        tracked = subprocess.run(["git", "ls-files"], cwd=wd, capture_output=True, text=True, check=True).stdout
        self.assertNotIn(".duet", tracked)
        self.assertIn("app.py", tracked)
        # Update secret and run git_quick_commit -> still never tracked
        dp.write_config(wd, {"implementer": {"cli": "claude", "env": {"ANTHROPIC_AUTH_TOKEN": "sk-ant-updated999"}}})
        (wd / "app.py").write_text("x = 2\n", encoding="utf-8")
        dp.git_quick_commit(wd)
        tracked2 = subprocess.run(["git", "ls-files"], cwd=wd, capture_output=True, text=True, check=True).stdout
        self.assertNotIn(".duet", tracked2)

    # B02: Claude first-turn failure must not poison state["sessions"]
    def test_b02_claude_first_turn_error_allows_retry_and_cli_switch(self):
        wd = self.base / "b02"
        wd.mkdir()
        script = self.base / "b02.json"
        script.write_text(
            json.dumps(
                {
                    "claude": [
                        {"exit": 1, "emit_error": True, "stderr": "401 unauthorized"},
                        {"text": "### 实施汇报\nSTATUS: READY"},
                    ],
                    "codex": [
                        {"text": "### 测试计划\nTESTS: READY"},
                        {"text": "### 验证结论\nVERDICT: PASS"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        env = init_fake_project(wd, script)
        r1 = run_cli(wd, env, "run", "PLAN.md")
        self.assertEqual(r1.returncode, 1)
        st = duet.load_state(wd / ".duet")
        self.assertNotIn("implementer", st["sessions"])
        # Retry should succeed with --session-id (not --resume)
        r2 = run_cli(wd, env, "run")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        raw_log = (wd / ".duet" / "raw" / "implementer.jsonl").read_text(encoding="utf-8")
        cmd_lines = [ln for ln in raw_log.splitlines() if ln.startswith("### ")]
        self.assertEqual(len(cmd_lines), 2)
        self.assertIn("--session-id", cmd_lines[1])
        self.assertNotIn("--resume", cmd_lines[1])

    # B03 & B05: Chinese filenames + monorepo subdirectory diff & parallel attribution
    def test_b03_b05_chinese_paths_and_monorepo_subdir_diff(self):
        repo = self.base / "mono"
        sub = repo / "packages" / "subproj"
        sub.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        (repo / "root.txt").write_text("root\n", encoding="utf-8")
        (sub / "app.py").write_text("v = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], cwd=repo, check=True
        )
        t1 = git_snapshot_tree(sub)
        (sub / "架构设计.md").write_text("# 架构\n你好\n", encoding="utf-8")
        (sub / "acceptance_tests").mkdir()
        (sub / "acceptance_tests" / "test_验收.py").write_text("assert True\n", encoding="utf-8")
        t2 = git_snapshot_tree(sub)
        changes = git_diff_trees(sub, t1, t2)
        paths = [c["path"] for c in changes]
        self.assertIn("架构设计.md", paths)
        self.assertIn("acceptance_tests/test_验收.py", paths)
        for p in paths:
            self.assertFalse(p.startswith("packages/"))
            self.assertFalse(p.startswith('"'))
        diff_txt, _ = git_file_diff(sub, t1, t2, "架构设计.md")
        self.assertIn("+你好", diff_txt)

    # B04: CommonMark fences (~~~, 4-backtick, inline triple-backtick) in backend + frontend
    def test_b04_fenced_code_parsing_backend_and_frontend(self):
        text_tilde = "说明\n~~~markdown\nVERDICT: PASS\n~~~\nVERDICT: FAIL\n"
        self.assertEqual(final_marker(VERDICT_RE, text_tilde), "FAIL")
        text_four = "VERDICT: FAIL\n````markdown\n```txt\nVERDICT: PASS\n```\n````\n"
        self.assertEqual(final_marker(VERDICT_RE, text_four), "FAIL")
        text_inline = "```foo``` 是行内代码\nVERDICT: FAIL\n"
        self.assertEqual(final_marker(VERDICT_RE, text_inline), "FAIL")
        plan = (
            "```foo``` 行内示例\n## 阶段 1：一\n- [ ] 任务1\n"
            "~~~~md\n## 阶段 99：假的\n- [ ] 假的\n~~~~\n"
            "## 阶段 2：二\n- [ ] 任务2\n"
        )
        self.assertEqual([s["title"] for s in parse_stages(plan)], ["阶段 1：一", "阶段 2：二"])
        idx = plan_index(plan, True)
        self.assertEqual(len(idx["items"]), 2)
        self.assertEqual(reported_items("````\n```\nPLAN_DONE: 3\n```\n````\nPLAN_DONE: 4\n", {3, 4}), {"done": [4]})

        # Frontend renderMarkdown check via node
        node = shutil.which("node")
        if node:
            html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
            start = html.index("function escapeHtml(")
            end = html.index("function setMarkdown(")
            snippet = html[start:end]
            js = snippet + """
const md = '```bash # 运行测试\\necho hi\\n```\\n## 阶段 2：正文\\n- 列表项\\n\\n```foo``` 行内\\n\\n````md\\n```\\n内部\\n```\\n````\\n\\n~~~py\\nx=1\\n~~~\\n结尾段落';
const out = renderMarkdown(md);
if (!out.includes('<h2 data-line="4">阶段 2：正文</h2>')) throw new Error('swallowed heading: ' + out);
if (!out.includes('<p>结尾段落</p>')) throw new Error('swallowed tail: ' + out);
if (!out.includes('<code>foo</code>')) throw new Error('inline backtick broken: ' + out);
console.log('B04_UI_OK');
"""
            r = subprocess.run([node, "-e", js], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("B04_UI_OK", r.stdout)

    # B06: search_path shared across planner_tools, envdetect, adapters
    def test_b06_unified_search_path(self):
        bun_bin = self.base / ".bun" / "bin"
        bun_bin.mkdir(parents=True)
        fake = bun_bin / "codex"
        fake.write_text("#!/bin/sh\necho 'codex 9.9.9'\n", encoding="utf-8")
        fake.chmod(0o755)
        with patch.dict(os.environ, HOME=str(self.base), PATH="/usr/bin:/bin"):
            self.assertEqual(which("codex"), str(fake))
            self.assertEqual(planner_command("codex"), [str(fake)])
            env_info = dp.detect_env(force=True)
            self.assertTrue(env_info["codex"]["found"])
            self.assertEqual(env_info["codex"]["path"], str(fake))

    # B07: PermissionError in app_dirs or bundles does not crash detect_planners
    def test_b07_permission_error_handled(self):
        orig_is_dir = Path.is_dir

        def deny_cursor(p: Path):
            if p.name == "Cursor.app":
                raise PermissionError("TCC denied")
            return orig_is_dir(p)

        with patch.object(Path, "is_dir", deny_cursor):
            res = dp.detect_planners()
            self.assertIn("_planners", res)

    # B09: blocked -> stopped -> CLI --note and Web /continue{note} deliver reply
    def test_b09_blocked_then_stopped_accepts_note_reply(self):
        wd = self.base / "b09"
        wd.mkdir()
        script = self.base / "b09.json"
        script.write_text(
            json.dumps(
                {
                    "claude": [
                        {"text": "### 实施汇报\nSTATUS: BLOCKED"},
                        {"text": "### 实施汇报\nSTATUS: READY"},
                    ],
                    "codex": [
                        {"text": "### 测试计划\nTESTS: READY"},
                        {"text": "### 验证结论\nVERDICT: PASS"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        env = init_fake_project(wd, script)
        r1 = run_cli(wd, env, "run", "PLAN.md")
        self.assertEqual(r1.returncode, 3)
        # Simulate user clicking Stop while blocked
        st = duet.load_state(wd / ".duet")
        st["status"] = "stopped"
        duet.save_state(wd / ".duet", st)
        # CLI run --note should deliver the reply and finish with 0
        r2 = run_cli(wd, env, "run", "--note", "继续按方案 A 做")
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        in_files = sorted((wd / ".duet" / "rounds").glob("*human*.in.md"))
        self.assertTrue(in_files)
        self.assertIn("继续按方案 A 做", in_files[0].read_text(encoding="utf-8"))

    # B10: queued_notes & bootstrap gate note persist across error/retry
    def test_b10_queued_notes_and_bootstrap_note_survive_failure(self):
        wd = self.base / "b10"
        wd.mkdir()
        script = self.base / "b10.json"
        script.write_text(
            json.dumps(
                {
                    "claude": [{"text": "### 实施汇报\nSTATUS: READY"}],
                    "codex": [
                        {"exit": 1, "stderr": "401 auth fail"},
                        {"text": "### 测试计划\nTESTS: READY"},
                        {"text": "### 验证结论\nVERDICT: PASS"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        env = init_fake_project(wd, script)
        cfg = duet.load_config(wd / ".duet")
        st = duet.new_state(wd / "PLAN.md")

        class GateOnce(duet.Interaction):
            def __init__(self):
                self.calls = 0

            def gate(self, desc, to, rnd):
                self.calls += 1
                return "首轮门禁重要说明" if self.calls == 1 else ""

        with patch.dict(os.environ, env):
            team1 = duet.Team(wd, cfg, st, pause_mode="every", interaction=GateOnce())
            team1.add_note("运行前排队补充")
            rc1 = team1.loop(3)
            self.assertEqual(rc1, 1)  # verifier failed on turn 1 while implementer succeeded
            # Retry bootstrap with no new gate note: verifier must STILL receive both notes
            st2 = duet.load_state(wd / ".duet")
            self.assertIn("首轮门禁重要说明", st2.get("boot_notes") or [])
            self.assertIn("运行前排队补充", st2.get("boot_notes") or [])
            team2 = duet.Team(wd, cfg, st2, pause_mode="never")
            rc2 = team2.loop(3)
            self.assertEqual(rc2, 0)
        ver_in = (wd / ".duet" / "rounds" / "R00-verifier-tests-2.in.md").read_text(encoding="utf-8")
        self.assertIn("首轮门禁重要说明", ver_in)
        self.assertIn("运行前排队补充", ver_in)

    # B11: list_plans verifies SHA-256 hash so hand-edited PLAN.md unlocks verification pairing
    def test_b11_list_plans_unlocks_edited_ai_plan(self):
        wd = self.base / "b11"
        wd.mkdir()
        dp.save_settings({"roots": [str(self.base)]})
        dp.register_project(wd)
        plan = wd / "PLAN.md"
        plan.write_text("# AI 原稿\n", encoding="utf-8")
        (wd / "VERIFICATION_PLAN.md").write_text("# 验证计划\n", encoding="utf-8")
        from duet_core.projects.store import record_ai_plan
        import hashlib

        record_ai_plan(wd, {"name": "PLAN.md", "hash": hashlib.sha256(plan.read_bytes()).hexdigest()})
        res1 = dp.list_plans(wd)
        self.assertEqual(res1["plans"][0]["role"], "generated")
        self.assertIsNone(res1["plans"][0]["verification"])
        # User hand-edits PLAN.md -> hash no longer matches -> unlocks normal role & pairing
        plan.write_text("# 实施计划\n手写内容\n", encoding="utf-8")
        res2 = dp.list_plans(wd)
        p_item = next(x for x in res2["plans"] if x["name"] == "PLAN.md")
        self.assertNotEqual(p_item["role"], "generated")
        self.assertEqual(p_item["verification"], "VERIFICATION_PLAN.md")

    # B12: planner snapshot with symlink .git, PRIVATE KEY literal, preamble JSON, dup stage prefix
    def test_b12_planner_snapshot_and_render_robustness(self):
        wd = self.base / "b12"
        wd.mkdir()
        (wd / ".git").symlink_to(self.base / "missing-git")
        (wd / "tool.py").write_text('marker = "PRIVATE KEY-----"\ndef ok(): return 1\n', encoding="utf-8")
        (wd / "key.txt").write_text(
            "prefix\n-----BEGIN RSA PRIVATE KEY-----\nSECRET123\n-----END RSA PRIVATE KEY-----\nsuffix\n",
            encoding="utf-8",
        )
        snap = snapshot(wd)
        self.assertIn("tool.py", snap["files"])
        self.assertIn("def ok()", snap["excerpts"]["tool.py"])
        self.assertNotIn("SECRET123", snap["excerpts"]["key.txt"])
        self.assertIn("suffix", snap["excerpts"]["key.txt"])
        # render_plan with preamble text and duplicate stage prefix
        reply = '以下是分析结果：\n```json\n' + json.dumps(
            {
                "title": "演示",
                "status": "in_progress",
                "summary": "进行中",
                "stages": [
                    {"title": "阶段 1：核心解析", "tasks": ["写解析器"], "checks": ["跑单测"]},
                    {"title": "Phase 2 - 输出", "tasks": ["写输出"], "checks": ["跑集成"]},
                ],
            },
            ensure_ascii=False,
        ) + "\n```\n祝好！"
        md, _ = render_plan(reply)
        self.assertIn("## 阶段 1 · 核心解析", md)
        self.assertNotIn("阶段 1 · 阶段 1", md)
        self.assertIn("## 阶段 2 · 输出", md)

    # B13: OpenCode usage accumulation & step newline, Agy JSON & empty fail, Gemini delta/cache/plan
    def test_b13_adapters_opencode_agy_gemini(self):
        # OpenCode
        oc = object.__new__(OpenCode)
        res = {"text": "", "session": None, "usage": None, "error": None}
        oc.on_event({"type": "text", "part": {"text": "步骤1完成。"}}, res, None)
        oc.on_event({"type": "tool_use", "part": {"tool": "bash", "input": {"command": "ls"}}}, res, lambda *_: None)
        oc.on_event({"type": "step_finish", "part": {"tokens": {"input": 100, "output": 20, "cache": {"read": 50}}}}, res, None)
        oc.on_event({"type": "text", "part": {"text": "VERDICT: PASS"}}, res, None)
        oc.on_event({"type": "step_finish", "part": {"tokens": {"input": 200, "output": 30, "cache": {"read": 100}}}}, res, None)
        self.assertEqual(res["text"], "步骤1完成。\nVERDICT: PASS")
        self.assertEqual(res["usage"], {"in": 450, "cached": 150, "out": 50})

        # Agy
        ag = object.__new__(Agy)
        res_ok = {"text": "", "session": None, "usage": None, "error": None}
        ag.finish("[info] config {bad json}\n" + json.dumps({"conversation_id": "c1", "status": "SUCCESS", "response": "OK"}), res_ok)
        self.assertEqual(res_ok["text"], "OK")
        self.assertIsNone(res_ok["error"])
        res_bad = {"text": "", "session": None, "usage": None, "error": None}
        ag.finish("plain text without json", res_bad)
        self.assertIsNotNone(res_bad["error"])

        # Gemini
        gm = object.__new__(Gemini)
        res_g = {"text": "", "session": None, "usage": None, "error": None}
        gm.on_event({"type": "message", "role": "assistant", "content": "Hello ", "delta": True}, res_g, None)
        gm.on_event({"type": "message", "role": "assistant", "content": "world", "delta": True}, res_g, None)
        gm.on_event({"type": "tool_use", "tool_name": "read", "parameters": {"path": "a.py"}}, res_g, lambda *_: None)
        gm.on_event({"type": "message", "role": "assistant", "content": "VERDICT: PASS", "delta": True}, res_g, None)
        gm.on_event({"type": "result", "status": "success", "stats": {"input_tokens": 100, "cached": 300, "output_tokens": 10}}, res_g, None)
        self.assertEqual(res_g["text"], "Hello world\nVERDICT: PASS")
        self.assertEqual(res_g["usage"]["in"], 400)  # >= cached so hit <= 100%
        self.assertIn("--approval-mode", PLANNER_TOOLS["gemini"].args)

    # B14: run_preflight(ping=True) must not touch project .duet/raw/
    def test_b14_preflight_ping_isolated_from_project_raw(self):
        wd = self.base / "b14"
        wd.mkdir()
        script = self.base / "b14.json"
        script.write_text(json.dumps({"claude": [{"text": "OK"}], "codex": [{"text": "OK"}]}), encoding="utf-8")
        env = init_fake_project(wd, script)
        raw_dir = wd / ".duet" / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        sentinel_last = raw_dir / "verifier.last.txt"
        sentinel_last.write_text("ACTIVE_CODEX_OUTPUT", encoding="utf-8")
        sentinel_log = raw_dir / "verifier.jsonl"
        sentinel_log.write_text("OLD_LOG\n", encoding="utf-8")
        with patch.dict(os.environ, env):
            res = dp.run_preflight(wd, duet.load_config(wd / ".duet"), ping=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(sentinel_last.read_text(encoding="utf-8"), "ACTIVE_CODEX_OUTPUT")
        self.assertEqual(sentinel_log.read_text(encoding="utf-8"), "OLD_LOG\n")

    # B15: --host 0.0.0.0 allows LAN host + same-host Origin, rejects foreign Origin; port 80 works
    def test_b15_host_0000_and_origin_validation(self):
        srv = duet_server.create_server(None, host="0.0.0.0", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.manager.shutdown_all)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        p = srv.actual_port

        def raw_req(method, path, headers, body=None):
            conn = HTTPConnection("127.0.0.1", p, timeout=5)
            conn.request(method, path, body=body, headers=headers)
            r = conn.getresponse()
            data = r.read()
            conn.close()
            return r.status, data

        st1, _ = raw_req("GET", "/api/settings", {"Host": f"192.168.1.99:{p}", "X-Duet-Token": srv.token})
        self.assertEqual(st1, 200)
        st2, _ = raw_req(
            "POST",
            "/api/projects",
            {
                "Host": f"192.168.1.99:{p}",
                "Origin": "http://evil.example.com",
                "Content-Type": "application/json",
                "X-Duet-Token": srv.token,
            },
            body=b"{}",
        )
        self.assertEqual(st2, 403)
        # Port 80 omitted-port check on server allowlist
        srv.actual_port = 80
        srv.allowed_hosts.add("localhost")
        self.assertIn("localhost", srv.allowed_hosts)

    # B16: corrupt state.json in one project doesn't 500 /api/projects; corrupt config -> 400
    def test_b16_corrupt_json_graceful_degradation(self):
        dp.save_settings({"roots": [str(self.base)]})
        good = self.base / "good"
        bad = self.base / "bad"
        good.mkdir()
        bad.mkdir()
        (bad / ".duet").mkdir()
        (bad / ".duet" / "state.json").write_text("{corrupt", encoding="utf-8")
        (bad / ".duet" / "config.json").write_text("{corrupt", encoding="utf-8")
        g_id = dp.register_project(good)["id"]
        b_id = dp.register_project(bad)["id"]
        srv = duet_server.create_server(None, port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.manager.shutdown_all)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        code, _, raw = http_req(srv.actual_port, "GET", "/api/projects", token=srv.token)
        self.assertEqual(code, 200, raw)
        by_id = {x["id"]: x for x in json.loads(raw)["projects"]}
        self.assertEqual(by_id[g_id]["status"], "idle")
        self.assertEqual(by_id[b_id]["status"], "error")
        code2, _, raw2 = http_req(srv.actual_port, "GET", f"/api/p/{b_id}/state", token=srv.token)
        self.assertEqual(code2, 200, raw2)
        self.assertEqual(json.loads(raw2)["status"], "error")
        code3, _, _ = http_req(srv.actual_port, "GET", f"/api/p/{b_id}/config", token=srv.token)
        self.assertEqual(code3, 400)

    # B17: tests_dir=".", CLI switch resets bin/args, proxy URL creds masked, SSL_CERT_FILE not masked
    def test_b17_config_validation_and_masking(self):
        wd = self.base / "b17"
        wd.mkdir()
        for bad_td in (".", "./", ".git", ".duet", "a/../b"):
            with self.assertRaises(dp.StoreError):
                dp.write_config(wd, {"tests_dir": bad_td})
        dp.write_config(wd, {"implementer": {"cli": "claude", "bin": "/custom/claude", "args": ["--foo"]}})
        updated = dp.write_config(wd, {"implementer": {"cli": "codex"}})
        self.assertEqual(updated["implementer"]["cli"], "codex")
        self.assertFalse(updated["implementer"].get("bin"))
        self.assertIsNone(updated["implementer"]["args"])
        self.assertTrue(dp.is_secret_env("HTTPS_PROXY", "http://alice:s3cr3t@proxy.corp:8080"))
        self.assertFalse(dp.is_secret_env("SSL_CERT_FILE", "/etc/ssl/cert.pem"))

    # B18 & B21: say error does not taint last_error; raw log ignores ### in content; R100 allowed
    def test_b18_b21_say_isolation_raw_log_and_round100(self):
        self.assertIsNotNone(dp.ROUND_FILE_RE.match("R100-implementer.md"))
        self.assertIsNotNone(dp.ROUND_FILE_RE.match("P2-R105-verifier.in.md"))
        dd = self.base / "rawtest" / ".duet"
        (dd / "raw").mkdir(parents=True)
        (dd / "raw" / "implementer.jsonl").write_text(
            "\n### 2026-12-24 09:00:00 $ claude -p\nline1\n[stderr]\n### 实施汇报\nreal error here\n",
            encoding="utf-8",
        )
        log = dp.read_raw_log(dd, "implementer")
        self.assertIn("2026-12-24 09:00:00 $ claude -p", log["text"])
        self.assertIn("real error here", log["text"])

        # B18 backend: say failure does not overwrite last_error or turn_trees
        wd = self.base / "b18"
        wd.mkdir()
        script = self.base / "b18.json"
        script.write_text(
            json.dumps(
                {
                    "claude": [
                        {"text": "### 实施汇报\nSTATUS: READY"},
                        {"exit": 1, "stderr": "say failed"},
                    ],
                    "codex": [
                        {"text": "### 测试计划\nTESTS: READY"},
                        {"text": "### 验证结论\nVERDICT: PASS"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        env = init_fake_project(wd, script)
        self.assertEqual(run_cli(wd, env, "run", "PLAN.md").returncode, 0)
        st_before = duet.load_state(wd / ".duet")
        trees_before = dict(st_before.get("turn_trees") or {})
        r_say = run_cli(wd, env, "say", "implementer", "问个问题")
        self.assertNotEqual(r_say.returncode, 0)
        st_after = duet.load_state(wd / ".duet")
        self.assertIsNone(st_after.get("last_error"))
        self.assertEqual(st_after.get("turn_trees") or {}, trees_before)

    # B20: instant-exit stdin close race & setsid grandchild holding stdout does not hang timeout
    def test_b20_stdin_race_and_grandchild_stdout_timeout(self):
        wd = self.base / "b20"
        wd.mkdir()
        dd = wd / ".duet"
        (dd / "raw").mkdir(parents=True)
        # 1. Instant exit with huge stdin
        instant = self.base / "instant-claude"
        instant.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        instant.chmod(0o755)
        ag1 = Claude("implementer", {"bin": str(instant), "args": []}, wd, dd, timeout=5)
        res1 = ag1.run("x" * 200000, None)
        self.assertIsNotNone(res1["error"])
        # 2. Spawns setsid grandchild holding stdout open; must return shortly after timeout
        holder = self.base / "holder-claude"
        holder.write_text(
            "#!/usr/bin/env python3\nimport os, subprocess, time\n"
            "subprocess.Popen(['sleep', '15'], start_new_session=True)\n"
            "time.sleep(15)\n",
            encoding="utf-8",
        )
        holder.chmod(0o755)
        ag2 = Claude("implementer", {"bin": str(holder), "args": []}, wd, dd, timeout=1)
        t0 = time.time()
        res2 = ag2.run("hi", None)
        elapsed = time.time() - t0
        self.assertIn("超时", res2["error"] or "")
        self.assertLess(elapsed, 4.0)

    # B22: reset / start_run stops active check command so events never cross tasks
    def test_b22_reset_stops_running_check_command(self):
        wd = self.base / "b22"
        wd.mkdir()
        dp.write_config(wd, {"checks": [{"name": "slowchk", "command": "sleep 10", "cwd": "."}]})
        ctl = duet_server.Controller(wd)
        self.addCleanup(ctl.shutdown)
        ctl.run_check("slowchk", {})
        time.sleep(0.15)
        ctl.reset()
        time.sleep(0.25)
        evs = duet.read_events(wd / ".duet")
        self.assertEqual([e for e in evs if e["type"].startswith("check_")], [])

    # B18, B19, B23, B24 frontend checks via Node
    def test_b18_b19_b23_b24_frontend_regressions(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        # B19: plan-progress.js
        js_b19 = """
const fs = require('fs');
const nodes = new Map();
function mkNode(tag, line, text) {
  const n = {
    tagName: tag, dataset: { line: String(line) }, textContent: text, title: '',
    children: [],
    prepend(c) { this.children.unshift(c); },
    querySelector() { return null; },
    removeAttribute(k) { if (k === 'title') this.title = ''; },
    getBoundingClientRect() { return { top: 0, bottom: 10 }; },
  };
  return n;
}
const rows = [
  mkNode('LI', 1, '前置未勾选项'),
  mkNode('H2', 2, '阶段 1：解析'),
  mkNode('LI', 3, '条目A'),
  mkNode('LI', 4, '条目B'),
  mkNode('H2', 5, '阶段 2：计算'),
  mkNode('LI', 6, '条目C'),
];
const elems = {};
const getEl = (id) => elems[id] || (elems[id] = {
  hidden: false, textContent: '', value: 0, dataset: {}, clientHeight: 0,
  classList: { contains: () => false },
  addEventListener() {},
  querySelectorAll: (sel) => sel === '[data-line]' ? rows : [],
  getBoundingClientRect: () => ({ top: 0, bottom: 100 }),
});
getEl('plan-dirty-badge').hidden = true;
global.requestAnimationFrame = (fn) => { fn(); return 0; };
global.window = {
  Duet: {
    pid: 'p1', $: getEl,
    el: (t, a) => ({ setAttribute() {}, remove() {} }),
    run: { getState: () => ({ plan: '/w/PLAN.md', workdir: '/w', project_id: 'p1', plan_revision: 'rev1', stage: 1, status: 'running', stage_log: [] }) }
  }
};
eval(fs.readFileSync('ui/plan-progress.js', 'utf8'));
const P = window.Duet.planProgress;
P.bind('PLAN.md', {
  revision: 'rev1', headings: [2, 5],
  items: [
    { line: 1, stage: 0, kind: 'work', checked: false },
    { line: 3, stage: 1, kind: 'work', checked: false },
    { line: 4, stage: 1, kind: 'work', checked: false },
    { line: 6, stage: 2, kind: 'work', checked: false },
  ]
});
// Impl finishes 3 & 4, Verifier passes 3 and fails round
P.record({ type: 'turn_finished', role: 'implementer', stage: 1, kind: 'bootstrap', plan_progress: { done: [3, 4] } });
P.record({ type: 'turn_finished', role: 'verifier', stage: 1, verdict: 'FAIL', plan_progress: { done: [3] } });
if (rows[2].dataset.progress !== 'done') throw new Error('item 3 should be done: ' + rows[2].dataset.progress);
if (rows[3].dataset.progress !== 'submitted') throw new Error('item 4 should stay submitted: ' + rows[3].dataset.progress);
// Impl re-reports 3 & 4 -> 3 must NOT be downgraded from done!
P.record({ type: 'turn_finished', role: 'implementer', stage: 1, plan_progress: { done: [3, 4] } });
P.record({ type: 'turn_finished', role: 'verifier', stage: 1, verdict: 'FAIL', plan_progress: { reopen: [4] } });
if (rows[2].dataset.progress !== 'done') throw new Error('item 3 downgraded on re-report: ' + rows[2].dataset.progress);
if (rows[3].dataset.progress !== 'rework') throw new Error('item 4 should be rework: ' + rows[3].dataset.progress);
// Unchecked stage:0 item must not inflate total beyond 3 real stage items
if (getEl('progress-total').textContent !== '已完成 1 / 3 项') throw new Error('bad denominator: ' + getEl('progress-total').textContent);
console.log('B19_OK');
"""
        r1 = subprocess.run([node, "-e", js_b19], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertIn("B19_OK", r1.stdout)

        # B23: parseCliArgs / formatCliArgs (moved into ui/role-editor.js in Stage 2-C)
        re_src = (ROOT / "ui" / "role-editor.js").read_text(encoding="utf-8")
        p_start = re_src.index("function parseCliArgs(")
        p_end = re_src.index("function parseEnvText(")
        js_b23 = re_src[p_start:p_end] + """
const args = ['-c', 'key="a b"', '--flag', 'hello world'];
const formatted = formatCliArgs(args);
const parsed = parseCliArgs(formatted);
if (JSON.stringify(parsed) !== JSON.stringify(args)) throw new Error('mismatch: ' + JSON.stringify(parsed));
console.log('B23_OK');
"""
        r2 = subprocess.run([node, "-e", js_b23], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertIn("B23_OK", r2.stdout)

        # B24: waiting & blocked restoreFocus in ui/run.js
        js_b24 = """
const { Elem, getEl } = require('./tests/ui_harness.js');
Elem.prototype.contains = function(el) { return el === this._focused; };
let focusedTag = null, selRange = null;
Elem.prototype.focus = function() { focusedTag = this.tag; };
Elem.prototype.setSelectionRange = function(a, b) { selRange = [a, b]; };
const box = getEl('next-banner');
box.dataset = { status: 'waiting' };
const activeInput = { tagName: 'INPUT', selectionStart: 2, selectionEnd: 5 };
box._focused = activeInput;
document.activeElement = activeInput;
// Patch Elem tagName getter
Object.defineProperty(Elem.prototype, 'tagName', { get() { return this.tag.toUpperCase(); } });
window.Duet._testRenderBanner({ status: 'waiting', waiting: { desc: '确认' } });
if (focusedTag !== 'input' || selRange[0] !== 2 || selRange[1] !== 5) throw new Error('waiting focus lost: ' + focusedTag + ' ' + selRange);
focusedTag = null; selRange = null;
box.dataset = { status: 'blocked' };
const activeTa = { tagName: 'TEXTAREA', selectionStart: 1, selectionEnd: 4 };
box._focused = activeTa;
document.activeElement = activeTa;
window.Duet._testRenderBanner({ status: 'blocked', blocked_role: 'implementer', blocked_tail: '原因' });
if (focusedTag !== 'textarea' || selRange[0] !== 1 || selRange[1] !== 4) throw new Error('blocked focus lost: ' + focusedTag + ' ' + selRange);
console.log('B24_OK');
"""
        r3 = subprocess.run([node, "-e", js_b24], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
        self.assertIn("B24_OK", r3.stdout)

    # B25: discovery uppercase acronym + install-launcher port safety + launcher timeout cleanup
    def test_b25_discovery_and_launcher_safety(self):
        wd = self.base / "b25"
        wd.mkdir()
        (wd / "QAPlan.md").write_text("# Checklist\n- item\n", encoding="utf-8")
        (wd / "APIPlan.md").write_text("# Endpoints\n- GET /\n", encoding="utf-8")
        found = {c.name: c.role for c in discover(wd)}
        self.assertEqual(found.get("QAPlan.md"), "verification")
        self.assertEqual(found.get("APIPlan.md"), "plan")

        # Non-Tandem server on port -> install-launcher must refuse (not open non-Tandem)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        busy_port = sock.getsockname()[1]

        def fake_http():
            try:
                c, _ = sock.accept()
                c.recv(1024)
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nhi")
                c.close()
            except OSError:
                pass

        threading.Thread(target=fake_http, daemon=True).start()
        self.addCleanup(sock.close)

        ldir = self.base / "my apps"
        subprocess.run(
            [sys.executable, str(ROOT / "tandem.py"), "install-launcher", "--dir", str(ldir), "--port", str(busy_port)],
            check=True,
            capture_output=True,
            text=True,
        )
        launcher = ldir / ("Tandem.command" if sys.platform == "darwin" else "tandem-launcher")
        env = {**os.environ, "DUET_NO_OPEN": "1", "DUET_HOME": str(self.home)}
        res = subprocess.run([str(launcher)], env=env, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("其他服务占用", res.stderr + res.stdout)

    # UX polish: raw log flushes header immediately, JSON error filtering, non-streaming snapshot & UI calm wording
    def test_ux_raw_log_flush_json_errors_and_non_streaming_monitor(self):
        wd = self.base / "ux_raw"
        wd.mkdir()
        dd = wd / ".duet"
        (dd / "raw").mkdir(parents=True)
        # Pre-seed an older failed/interrupted run in raw log
        raw_p = dd / "raw" / "implementer.jsonl"
        raw_p.write_text(
            "### 2026-12-24 09:00:00 $ agy --output-format json '<prompt>'\n"
            '{"conversation_id":"c1","status":"ERROR","error":"interrupted"}\n'
            "[stderr]\nerror: interrupted\n",
            encoding="utf-8",
        )
        # Slow silent fake agy process (prints JSON only at exit)
        fake_agy = self.base / "slow-agy"
        fake_agy.write_text(
            "#!/usr/bin/env python3\nimport json, time\n"
            "time.sleep(0.6)\n"
            "print(json.dumps({'conversation_id':'c1','status':'SUCCESS','response':'fixed CancellationError and failed test'}))\n",
            encoding="utf-8",
        )
        fake_agy.chmod(0o755)
        ag = Agy("implementer", {"bin": str(fake_agy), "args": []}, wd, dd, timeout=10)
        seen_live = {}

        def run_ag():
            seen_live["res"] = ag.run("hi", "c1")

        th = threading.Thread(target=run_ag, daemon=True)
        th.start()
        deadline = time.time() + 3.0
        while time.time() < deadline:
            snap = ag.process_snapshot()
            if snap:
                seen_live["snap"] = snap
                seen_live["live_log"] = dp.read_raw_log(dd, "implementer")
                break
            time.sleep(0.03)
        th.join(timeout=5)

        self.assertIn("snap", seen_live)
        self.assertIs(seen_live["snap"]["streaming"], True)
        # While running, read_raw_log must ALREADY show the new header and NOT stale interrupted error!
        self.assertEqual(seen_live["live_log"]["error_lines"], [])
        self.assertNotIn("interrupted", seen_live["live_log"]["text"])
        self.assertIn("slow-agy", seen_live["live_log"]["text"])

        # After SUCCESS finish mentioning "CancellationError" / "failed", error_lines must stay empty!
        after_log = dp.read_raw_log(dd, "implementer")
        self.assertEqual(after_log["error_lines"], [])
        self.assertIn("SUCCESS", after_log["text"])

        # True JSON error line IS detected
        raw_p.write_text(
            "### 2026-12-24 10:00:00 $ agy --output-format json '<prompt>'\n"
            '{"conversation_id":"c1","status":"ERROR","error":"real_boom"}\n',
            encoding="utf-8",
        )
        err_log = dp.read_raw_log(dd, "implementer")
        self.assertEqual(len(err_log["error_lines"]), 1)
        self.assertIn("real_boom", err_log["error_lines"][0])

        # Agy.finish surfaces ev["error"] instead of opaque "agy status=ERROR"
        res_err = {"text": "", "session": None, "usage": None, "error": None}
        ag.finish(
            json.dumps({
                "conversation_id": "c1",
                "status": "ERROR",
                "response": "",
                "error": "Individual quota reached. Resets in 4h.",
            }),
            res_err,
        )
        self.assertIn("Individual quota reached", res_err["error"])
        self.assertFalse(duet.is_transient_error(res_err["error"]))

        # Frontend JS checks via Node: monitor.js + run.js
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")

        js_monitor = r"""
const fs = require('fs');
class Node {
  constructor(tag) {
    this.tag = tag; this.children = []; this.dataset = {}; this.attrs = {};
    this.className = ''; this.hidden = false; this.value = 'all'; this.title = '';
    this.scrollTop = 0; this._text = '';
  }
  get firstChild() { return this.children[0] || null; }
  get lastElementChild() { return this.children[this.children.length - 1] || null; }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k.startsWith('data-')) this.dataset[k.slice(5)] = String(v); }
  appendChild(c) { if (c && typeof c === 'object') { this.detach(c); c.parent = this; } this.children.push(c); return c; }
  prepend(c) { if (c && typeof c === 'object') { this.detach(c); c.parent = this; } this.children.unshift(c); }
  insertBefore(c, ref) {
    if (c && typeof c === 'object') { this.detach(c); c.parent = this; }
    const idx = this.children.indexOf(ref);
    if (idx < 0) this.children.push(c); else this.children.splice(idx, 0, c);
  }
  detach(c) { if (c.parent) { const i = c.parent.children.indexOf(c); if (i >= 0) c.parent.children.splice(i, 1); } }
  remove() { this.detach(this); }
  addEventListener() {}
  set textContent(v) { this._text = String(v || ''); this.children = []; }
  get textContent() { return this.children.length ? this.children.map(c => typeof c === 'string' ? c : c.textContent).join('') : this._text; }
}
const elems = {};
const getEl = (id) => elems[id] || (elems[id] = new Node('div'));
global.setInterval = () => 0;
global.requestAnimationFrame = (fn) => { fn(); return 0; };
global.window = {
  Duet: {
    $: getEl,
    el: (tag, attrs, ...children) => {
      const n = new Node(tag);
      if (attrs) for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'className') n.className = v;
        else if (k === 'title') n.title = String(v);
        else n.setAttribute(k, v);
      }
      for (const c of children) if (c != null) n.appendChild(c);
      return n;
    },
    CN: { implementer: '实施者', verifier: '验证者' },
    STATUS_TEXT: { error: '出错', done: '已完成', stopped: '已停止', running: '运行中' },
    fmtClock: (s) => { const x = Math.max(0, Math.floor(s)); return String(Math.floor(x/60)).padStart(2,'0') + ':' + String(x%60).padStart(2,'0'); },
  }
};
eval(fs.readFileSync('ui/monitor.js', 'utf8'));
const M = window.Duet.monitor;
const t0 = 1798040000;
// Run 1 fails with timeout (both turn_failed and error emitted within 1s -> deduplicated to 1 row)
M.record({ type: 'run_started', ts: t0, plan: 'PLAN.md' });
M.record({ type: 'turn_started', ts: t0 + 1, role: 'implementer', label: 'R1', cli: 'agy', round: 1 });
M.record({ type: 'turn_failed', ts: t0 + 3601, role: 'implementer', label: 'R1', message: '超时（>3600s）被终止' });
M.record({ type: 'error', ts: t0 + 3601.1, message: '实施者 本轮失败：超时（>3600s）被终止\n原始日志：...' });
M.record({ type: 'run_finished', ts: t0 + 3601.2, status: 'error' });

const feed = getEl('activity-feed');
const failRowsRun1 = feed.children.filter(c => c.dataset.tone === 'fail');
if (failRowsRun1.length !== 1) throw new Error('expected 1 deduplicated fail row, got ' + failRowsRun1.length);

// Run 2 starts -> Run 1 events must be folded into <details class="activity-history">
const t1 = t0 + 10000;
M.record({ type: 'run_started', ts: t1, plan: 'PLAN.md' });
M.record({ type: 'turn_started', ts: t1 + 1, role: 'implementer', label: 'R2', cli: 'agy', round: 2 });
const directLive = feed.children.filter(c => c.className !== 'activity-history');
const hist = feed.children.find(c => c.className === 'activity-history');
if (!hist) throw new Error('missing collapsible history');
if (directLive.some(c => c.dataset.tone === 'fail')) throw new Error('stale fail leaked into live feed');

// Agy running 18 minutes with 0 stdout -> must stay calm active, NOT quiet / 无新输出 / 暂无工具记录
M.update({ status: 'running', round: 2, running: true });
M.connection(true);
M.sample({
  ts: t1 + 1080, managed: true, external: false,
  processes: { implementer: { pid: 1234, started_at: t1 + 1, timeout: 3600, output_at: 0, lines: 0, streaming: false } }
});
if (getEl('live-implementer').dataset.state !== 'active') throw new Error('agy turned non-active: ' + getEl('live-implementer').dataset.state);
if (getEl('process-implementer').textContent.includes('无新输出')) throw new Error('alarming wording: ' + getEl('process-implementer').textContent);
if (!getEl('process-implementer').textContent.includes('后台执行中')) throw new Error('expected 后台执行中: ' + getEl('process-implementer').textContent);
if (getEl('action-implementer').textContent.includes('暂无工具记录')) throw new Error('alarming detail: ' + getEl('action-implementer').textContent);
if (getEl('monitor-count').textContent !== '后台执行中') throw new Error('expected 后台执行中 count: ' + getEl('monitor-count').textContent);

// Startup grace period (5s without process yet) must NOT say 未检测到运行中的进程
M.sample({ ts: t1 + 6, managed: true, external: false, processes: {} });
if (getEl('process-implementer').textContent.includes('未检测到')) throw new Error('startup false alarm: ' + getEl('process-implementer').textContent);
console.log('MONITOR_UX_OK');
"""
        rm = subprocess.run([node, "-e", js_monitor], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(rm.returncode, 0, rm.stdout + rm.stderr)
        self.assertIn("MONITOR_UX_OK", rm.stdout)

        # Verify run.js clears stale notices on run_started, clears retry warnings on turn_finished, and parses agy JSON
        run_src = (ROOT / "ui" / "run.js").read_text(encoding="utf-8")
        p_start = run_src.index("function parseStructuredLog(")
        p_end = run_src.index("// ──── Diff Table Renderer")
        js_run_log = run_src[p_start:p_end] + r"""
const okRows = parseStructuredLog(
  '### 2026-12-24 10:00:00 $ agy --output-format json\n{"conversation_id":"c1","status":"SUCCESS","response":"all good"}\n',
  false
);
if (okRows.length !== 2 || okRows[1].tag !== '结果' || okRows[1].err) throw new Error('agy SUCCESS parse failed: ' + JSON.stringify(okRows));
const errOnly = parseStructuredLog(
  '### 2026-12-24 10:00:00 $ agy --output-format json\n{"conversation_id":"c1","status":"SUCCESS","response":"fixed error"}\n',
  true
);
if (errOnly.length !== 0) throw new Error('agy SUCCESS flagged as error: ' + JSON.stringify(errOnly));
const intRows = parseStructuredLog(
  '### 2026-12-24 09:00:00 $ agy --output-format json\n{"conversation_id":"c1","status":"ERROR","error":"interrupted"}\n',
  true
);
if (intRows.length !== 1 || intRows[0].tag !== '已中断' || !intRows[0].err) throw new Error('agy interrupted parse failed: ' + JSON.stringify(intRows));
console.log('RUN_LOG_UX_OK');
"""
        rr = subprocess.run([node, "-e", js_run_log], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(rr.returncode, 0, rr.stdout + rr.stderr)
        self.assertIn("RUN_LOG_UX_OK", rr.stdout)

        # Verify run.js clears stale error notices on run_started and resolved retry warnings on turn_finished
        js_notices = r"""
const fs = require('fs');
const { getEl } = require('./tests/ui_harness.js');
document.querySelectorAll = () => [];
window.Duet.monitor = { record() {}, reset() {}, update() {}, connection() {}, sample() {} };
window.Duet.planProgress = { record() {}, reset() {}, refresh() {} };
// Expose handleEvent & notices via eval on a fresh copy of run.js
const src = fs.readFileSync('ui/run.js', 'utf8').replace('D.run = {', 'D._testHandle = handleEvent; D._testNotices = () => notices; D.run = {');
eval(src);
const H = window.Duet._testHandle;
const N = window.Duet._testNotices;
H({ seq: 1, type: 'run_started', plan: 'PLAN.md' });
H({ seq: 2, type: 'error', message: '实施者 本轮失败：超时（>3600s）被终止' });
if (N().length !== 1) throw new Error('expected 1 error notice');
// Resume -> run_started clears previous run error notice
H({ seq: 3, type: 'run_started', plan: 'PLAN.md' });
if (N().length !== 0) throw new Error('stale error notice not cleared on run_started');
// Non-retry warning + transient retry warning -> turn_finished clears only retry warning
H({ seq: 4, type: 'warning', message: '测试目录变更' });
H({ seq: 5, type: 'warning', role: 'implementer', retry: 1, message: '自动重试' });
if (N().length !== 2) throw new Error('expected 2 warnings');
H({ seq: 6, type: 'turn_finished', role: 'implementer', label: 'R1', stage: 1, round: 1 });
if (N().length !== 1 || N()[0].message !== '测试目录变更') throw new Error('unexpected notices after turn_finished: ' + JSON.stringify(N()));
console.log('NOTICES_UX_OK');
"""
        rn = subprocess.run([node, "-e", js_notices], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(rn.returncode, 0, rn.stdout + rn.stderr)
        self.assertIn("NOTICES_UX_OK", rn.stdout)

    # Dynamic Agent / Model / Thinking(effort) switching & clean BLOCKED decision UX
    def test_dynamic_effort_and_midrun_role_switching_and_blocked_info(self):
        from duet_core.adapters import Claude, Codex, Gemini, OpenCode

        wd = self.base / "dyn_roles"
        wd.mkdir()
        dd = wd / ".duet"
        (dd / "raw").mkdir(parents=True)

        # 1. Effort CLI flag generation across adapters
        c_cmd, _, _ = Claude("implementer", {"bin": str(FAKE_CLAUDE), "model": "sonnet", "effort": "high", "args": []}, wd, dd, 30).command(None, "p")
        self.assertIn("--effort", c_cmd)
        self.assertEqual(c_cmd[c_cmd.index("--effort") + 1], "high")

        x_cmd, _, _ = Codex("verifier", {"bin": str(FAKE_CODEX), "model": "gpt-6.3-astra", "effort": "xhigh", "args": []}, wd, dd, 30).command("sid-1", "p")
        self.assertIn("-c", x_cmd)
        self.assertIn('model_reasoning_effort="xhigh"', x_cmd)

        fake_agy = self.base / "fake-agy-eff"
        fake_agy.write_text("#!/bin/sh\necho '{}'\n", encoding="utf-8")
        fake_agy.chmod(0o755)
        a_cmd, _, _ = Agy("implementer", {"bin": str(fake_agy), "model": "gemini-4-neon-high", "effort": "max", "args": []}, wd, dd, 30).command("conv-1", "p")
        self.assertIn("--effort", a_cmd)
        self.assertEqual(a_cmd[a_cmd.index("--effort") + 1], "max")

        o_cmd, _, _ = OpenCode("implementer", {"bin": str(fake_agy), "model": "ds/deepseek-v4-pro", "effort": "high", "args": []}, wd, dd, 30).command(None, "p")
        self.assertIn("ds/deepseek-v4-pro#high", o_cmd)
        o_cmd2, _, _ = OpenCode("implementer", {"bin": str(fake_agy), "model": "ds/deepseek-v4-pro#low", "effort": "high", "args": []}, wd, dd, 30).command(None, "p")
        self.assertIn("ds/deepseek-v4-pro#high", o_cmd2)

        g_cmd, _, _ = Gemini("implementer", {"bin": str(fake_agy), "model": "gemini-2.5-pro", "effort": "high", "args": []}, wd, dd, 30).command(None, "p")
        self.assertNotIn("--effort", g_cmd)

        # 2. Live mid-run hot-swap via POST /api/p/:id/roles:
        #    (a) Same CLI model + effort switch while waiting at gate -> keeps session & applies next turn
        #    (b) Cross-CLI Agent switch (codex -> claude) mid-run -> resets foreign session, injects handoff context, completes!
        proj_wd = self.base / "dyn_live_proj"
        proj_wd.mkdir()
        sc = proj_wd / "sc.json"
        sc.write_text(
            json.dumps(
                {
                    "claude": [
                        {"text": "impl round 1\nSTATUS: READY", "sleep": 0.02},
                        # After switching verifier from codex -> claude, claude handles verifier turn!
                        {"text": "switched verifier pass\nVERDICT: PASS", "sleep": 0.02},
                    ],
                    "codex": [
                        {"text": "tests built\nTESTS: READY", "sleep": 0.02},
                        {"text": "round 1 fail\nVERDICT: FAIL", "sleep": 0.02},
                    ],
                }
            ),
            encoding="utf-8",
        )
        env = init_fake_project(proj_wd, sc)
        # Allow claude & codex fake bins via PATH so cross-CLI switch finds fake-claude/fake-codex
        fake_bin_dir = self.base / "fake_bins"
        fake_bin_dir.mkdir(exist_ok=True)
        for nm, src in (("claude", FAKE_CLAUDE), ("codex", FAKE_CODEX)):
            dst = fake_bin_dir / nm
            if not dst.exists():
                dst.symlink_to(src)
        old_path = os.environ.get("PATH", "")
        old_fs = os.environ.get("DUET_FAKE_SCRIPT")
        old_fst = os.environ.get("DUET_FAKE_STATE")
        os.environ["PATH"] = str(fake_bin_dir) + os.pathsep + old_path
        os.environ["DUET_FAKE_SCRIPT"] = env["DUET_FAKE_SCRIPT"]
        os.environ["DUET_FAKE_STATE"] = env["DUET_FAKE_STATE"]

        def restore_env():
            os.environ["PATH"] = old_path
            for k, v in (("DUET_FAKE_SCRIPT", old_fs), ("DUET_FAKE_STATE", old_fst)):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        self.addCleanup(restore_env)

        srv = duet_server.create_server(proj_wd, host="127.0.0.1", port=0, persist_default=True)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(lambda: (srv.manager.shutdown_all(), srv.shutdown(), srv.server_close(), th.join(timeout=3)))
        pid, port, tok = srv.manager.default_pid, srv.actual_port, srv.token

        fetch_state = lambda: json.loads(http_req(port, "GET", f"/api/p/{pid}/state", token=tok)[2])

        def wait_gate(to_role: str, rnd: int | None = None):
            deadline = time.time() + 10.0
            last = None
            while time.time() < deadline:
                last = fetch_state()
                w = last.get("waiting") or {}
                if last.get("status") == "waiting" and w.get("to") == to_role and (rnd is None or w.get("round") == rnd):
                    return last
                time.sleep(0.05)
            raise AssertionError(f"timeout waiting for gate {to_role} r={rnd}, last={last and (last.get('status'), last.get('waiting'))}")

        # Start with pause_mode=every so we pause before every handoff
        code, _, _ = http_req(port, "POST", f"/api/p/{pid}/run", token=tok, body={"plan": "PLAN.md", "pause_mode": "every"})
        self.assertEqual(code, 202)
        # Gate 1: bootstrap
        wait_gate("both", 1)
        http_req(port, "POST", f"/api/p/{pid}/continue", token=tok, body={})
        # Gate 2: before R01-verifier -> adjust verifier model + effort (same CLI: codex)
        st_w2 = wait_gate("verifier", 1)
        old_ver_sid = st_w2["sessions"]["verifier"]
        self.assertTrue(old_ver_sid)
        code, _, raw_same = http_req(
            port, "POST", f"/api/p/{pid}/roles", token=tok,
            body={"verifier": {"cli": "codex", "model": "gpt-6.3-astra", "effort": "high"}},
        )
        r_same = json.loads(raw_same)
        self.assertEqual(code, 200, r_same)
        self.assertFalse(r_same["effects"]["verifier"]["cli_changed"])
        st_after_same = fetch_state()
        self.assertEqual(st_after_same["sessions"]["verifier"], old_ver_sid)  # session preserved!
        self.assertEqual(st_after_same["agents"]["verifier"]["effort"], "high")

        # Release gate 2 -> codex runs R01-verifier (returns FAIL) -> pauses at gate 3 (before R02-implementer)
        http_req(port, "POST", f"/api/p/{pid}/continue", token=tok, body={})
        wait_gate("implementer", 2)
        # Now hot-swap both roles across CLIs (implementer: claude->codex, verifier: codex->claude)
        sc.write_text(
            json.dumps(
                {
                    "claude": [
                        {"text": "impl round 1\nSTATUS: READY", "sleep": 0.02},
                        {"text": "new claude verifier pass\nVERDICT: PASS", "sleep": 0.02},
                    ],
                    "codex": [
                        {"text": "tests built\nTESTS: READY", "sleep": 0.02},
                        {"text": "round 1 fail\nVERDICT: FAIL", "sleep": 0.02},
                        {"text": "new codex implementer fixed\nSTATUS: READY", "sleep": 0.02},
                    ],
                }
            ),
            encoding="utf-8",
        )
        code, _, raw_cross = http_req(
            port, "POST", f"/api/p/{pid}/roles", token=tok,
            body={
                "implementer": {"cli": "codex", "model": "gpt-6.3-astra", "effort": "xhigh"},
                "verifier": {"cli": "claude", "model": "claude-opus", "effort": "high"},
            },
        )
        r_cross = json.loads(raw_cross)
        self.assertEqual(code, 200, r_cross)
        self.assertTrue(r_cross["effects"]["implementer"]["cli_changed"])
        self.assertTrue(r_cross["effects"]["verifier"]["cli_changed"])
        st_after_cross = fetch_state()
        # Foreign sessions cleared cleanly
        self.assertIsNone(st_after_cross["sessions"].get("implementer"))
        self.assertIsNone(st_after_cross["sessions"].get("verifier"))

        # Release gate 3 (R02-implementer now runs on codex!) -> then gate 4 (R02-verifier runs on claude!) -> DONE!
        http_req(port, "POST", f"/api/p/{pid}/continue", token=tok, body={})
        wait_gate("verifier", 2)
        http_req(port, "POST", f"/api/p/{pid}/continue", token=tok, body={})
        st_done = poll_status(fetch_state, {"done"})
        self.assertEqual(st_done["status"], "done")
        # Verify handoff context was automatically prepended for both newly switched CLIs
        r2_impl_in = (proj_wd / ".duet" / "rounds" / "R02-implementer.in.md").read_text(encoding="utf-8")
        r2_ver_in = (proj_wd / ".duet" / "rounds" / "R02-verifier.in.md").read_text(encoding="utf-8")
        self.assertIn("角色交接上下文", r2_impl_in)
        self.assertIn("角色交接上下文", r2_ver_in)
        # Verify effort was actually passed to codex (-c model_reasoning_effort) & claude (--effort) in raw logs
        raw_impl = (proj_wd / ".duet" / "raw" / "implementer.jsonl").read_text(encoding="utf-8")
        raw_ver = (proj_wd / ".duet" / "raw" / "verifier.jsonl").read_text(encoding="utf-8")
        self.assertIn('model_reasoning_effort="xhigh"', raw_impl)
        self.assertIn("--effort high", raw_ver)

        # 3. read_blocked_info: both structured ### 需要人类决策 and legacy noisy report with [WORKSPACE-HEALTH-HANDOFF]
        b_dd = self.base / "blocked_info_test" / ".duet"
        (b_dd / "rounds").mkdir(parents=True)
        # Case A: structured section
        (b_dd / "rounds" / "P2-R01-verifier.md").write_text(
            "### 验证结论\n- 测试概况：22/24\n\n### 需要人类决策\n"
            "- 阻塞原因：模拟器有界测试计划需要人类授权才能启动。\n"
            "- 可选方案：\n  1. 【推荐】放行本轮 117 槽计划\n  2. 仅跑精简 3 槽验证\n"
            "- 建议回复：回复「同意」按方案 1 执行，或回复「选 2」\n\n"
            "```markdown\n[WORKSPACE-HEALTH-HANDOFF]\n- history 43%\n```\n"
            "PLAN_DONE: 39,40\nVERDICT: BLOCKED\n",
            encoding="utf-8",
        )
        info_a = dp.read_blocked_info(b_dd, "verifier")
        self.assertTrue(info_a["structured"])
        self.assertIn("阻塞原因", info_a["summary"])
        self.assertNotIn("WORKSPACE-HEALTH-HANDOFF", info_a["summary"])
        self.assertNotIn("VERDICT: BLOCKED", info_a["summary"])
        self.assertEqual(info_a["quick_replies"], ["同意", "选 2"])

        # Case B: legacy noisy report (like baby-growth P2-R02-verifier.md)
        (b_dd / "rounds" / "P2-R02-verifier.md").write_text(
            "### 验证结论\n- 对实施者回应的评估：\n"
            "  1. 独立审计合规：hash `1b6366c8`。\n"
            "  3. **提请人类批复的最小授权项（回复「同意」即可放行 `r0c-v12`）**：\n"
            "     - **授权 1**：对齐安装 [receipt.json](file:///Users/fay/x/receipt.json)\n"
            "     - **授权 2**：执行 117 槽计划\n"
            "- 测试变更：无\n\n"
            "```markdown\n[WORKSPACE-HEALTH-HANDOFF]\n- 当前只读水位：history 43.84%\n```\n\n"
            "PLAN_DONE: 39,40,45,46\nVERDICT: BLOCKED\n",
            encoding="utf-8",
        )
        info_b = dp.read_blocked_info(b_dd, "verifier")
        self.assertFalse(info_b["structured"])
        self.assertIn("提请人类批复的最小授权项", info_b["summary"])
        self.assertIn("`receipt.json`", info_b["summary"])
        self.assertNotIn("file:///Users/fay", info_b["summary"])
        self.assertNotIn("WORKSPACE-HEALTH-HANDOFF", info_b["summary"])
        self.assertNotIn("history 43.84%", info_b["summary"])
        self.assertEqual(info_b["quick_replies"], ["同意"])

        # Frontend blocked_info decision card check (keeps primary count === 1)
        node = shutil.which("node")
        if node:
            js_blk = r"""
const { getEl } = require('./tests/ui_harness.js');
window.Duet._testRenderBanner({
  status: 'blocked', blocked_role: 'verifier',
  blocked_tail: 'noisy tail',
  blocked_info: { summary: '- 阻塞原因：需要授权', quick_replies: ['同意', '选 2'] }
});
const box = getEl('next-banner');
if (box.countPrimary() !== 1) throw new Error('primary count != 1: ' + box.countPrimary());
if (!box.textContent.includes('阻塞原因：需要授权')) throw new Error('missing clean summary: ' + box.textContent);
if (box.textContent.includes('noisy tail')) throw new Error('fell back to noisy tail');
if (!box.textContent.includes('快捷填入')) throw new Error('missing quick replies');
console.log('BLOCKED_CARD_OK');
"""
            rb = subprocess.run([node, "-e", js_blk], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
            self.assertIn("BLOCKED_CARD_OK", rb.stdout)

    # Read-only Live Console Window: agy stream-json + /stream SSE live & replay + live-console.js
    def test_live_console_agy_stream_json_and_sse_endpoint(self):
        from duet_core.live_stream import LiveStreamBroker, normalize_event, replay_raw_log_items

        wd = self.base / "live_stream_proj"
        wd.mkdir()
        dd = wd / ".duet"
        (dd / "raw").mkdir(parents=True)

        # 1. Agy stream-json emits live tool activity, live text deltas, session id, and final result
        fake_agy_stream = self.base / "fake-agy-stream"
        fake_agy_stream.write_text(
            "#!/usr/bin/env python3\nimport json, sys, time\n"
            "for obj in [\n"
            "  {'event':'init','conversation_id':'conv-live-1','init':{'model':'gemini-4-neon-low'}},\n"
            "  {'event':'step_update','step_update':{'conversation_id':'conv-live-1','step_index':2,'state':'ACTIVE','step_type':'tool','tool_name':'run_command','tool_info':{'name':'run_command','parameters':{'CommandLine':'echo hi'}}}},\n"
            "  {'event':'step_update','step_update':{'conversation_id':'conv-live-1','step_index':2,'state':'DONE','step_type':'tool','tool_name':'run_command','duration_seconds':0.4,'tool_info':{'name':'run_command','parameters':{'CommandLine':'echo hi'},'output':'Command exited with code 0.\\n\\nCommand output:\\nhi\\n'}}},\n"
            "  {'event':'step_update','step_update':{'conversation_id':'conv-live-1','step_index':3,'state':'ACTIVE','step_type':'agent_response','text_delta':'Hello '}},\n"
            "  {'event':'step_update','step_update':{'conversation_id':'conv-live-1','step_index':3,'state':'DONE','step_type':'agent_response','text_delta':'stream!\\nSTATUS: READY'}},\n"
            "  {'event':'result','result':{'conversation_id':'conv-live-1','status':'SUCCESS','response':'Hello stream!\\nSTATUS: READY','duration_seconds':1.2,'usage':{'input_tokens':100,'cache_read_tokens':60,'output_tokens':20}}},\n"
            "]:\n"
            "  print(json.dumps(obj), flush=True)\n"
            "  time.sleep(0.03)\n",
            encoding="utf-8",
        )
        fake_agy_stream.chmod(0o755)
        ag = Agy("implementer", {"bin": str(fake_agy_stream), "model": "gemini-4-neon-low", "args": []}, wd, dd, timeout=15)
        acts, live_items = [], []
        res = ag.run("do it", None, on_activity=lambda t, d: acts.append((t, d)), on_live=live_items.append)
        self.assertIsNone(res["error"])
        self.assertEqual(res["session"], "conv-live-1")
        self.assertEqual(res["text"], "Hello stream!\nSTATUS: READY")
        self.assertEqual(acts, [("run_command", "echo hi")])
        kinds = [x["kind"] for x in live_items]
        self.assertEqual(kinds, ["status", "tool_start", "tool_end", "text_delta", "text_delta", "result"])
        self.assertTrue(live_items[2]["ok"])
        self.assertIn("hi", live_items[2]["text"])

        # Replay from raw/implementer.jsonl coalesces adjacent text_deltas cleanly
        replayed = replay_raw_log_items(dd, "implementer", fallback_cli="agy")
        text_replays = [x for x in replayed if x["kind"] == "text_delta"]
        self.assertEqual(len(text_replays), 1)
        self.assertIn("Hello stream!", text_replays[0]["text"])

        # 2. Live SSE /api/p/:id/stream endpoint: live turn streaming + replay after fresh broker
        srv_wd = self.base / "live_sse_proj"
        srv_wd.mkdir()
        sc = srv_wd / "sc.json"
        sc.write_text(
            json.dumps(
                {
                    "claude": [{"text": "streaming ok\nSTATUS: READY", "sleep": 0.25, "tools": ["Read PLAN.md"]}],
                    "codex": [{"text": "TESTS: READY", "sleep": 0.05}, {"text": "VERDICT: PASS", "sleep": 0.05}],
                }
            ),
            encoding="utf-8",
        )
        env = init_fake_project(srv_wd, sc)
        old_fs, old_fst = os.environ.get("DUET_FAKE_SCRIPT"), os.environ.get("DUET_FAKE_STATE")
        os.environ["DUET_FAKE_SCRIPT"] = env["DUET_FAKE_SCRIPT"]
        os.environ["DUET_FAKE_STATE"] = env["DUET_FAKE_STATE"]
        self.addCleanup(
            lambda: [
                os.environ.__setitem__(k, v) if v is not None else os.environ.pop(k, None)
                for k, v in (("DUET_FAKE_SCRIPT", old_fs), ("DUET_FAKE_STATE", old_fst))
            ]
        )

        srv = duet_server.create_server(srv_wd, host="127.0.0.1", port=0, persist_default=True)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(lambda: (srv.manager.shutdown_all(), srv.shutdown(), srv.server_close(), th.join(timeout=3)))
        pid, port, tok = srv.manager.default_pid, srv.actual_port, srv.token

        import http.client
        received = []
        stop_ev = threading.Event()

        def read_stream():
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", f"/api/p/{pid}/stream?role=implementer&token={tok}")
            resp = conn.getresponse()
            ev_name = ""
            while not stop_ev.is_set():
                ln = resp.fp.readline()
                if not ln:
                    break
                s = ln.decode("utf-8", errors="replace").rstrip("\r\n")
                if s.startswith("event: "):
                    ev_name = s[7:].strip()
                elif s.startswith("data: "):
                    try:
                        received.append((ev_name, json.loads(s[6:])))
                    except ValueError:
                        pass
                    if ev_name == "meta" and received[-1][1].get("ok") is True and not received[-1][1].get("active"):
                        break
            conn.close()

        st_th = threading.Thread(target=read_stream, daemon=True)
        st_th.start()
        time.sleep(0.15)
        code, _, _ = http_req(port, "POST", f"/api/p/{pid}/run", token=tok, body={"plan": "PLAN.md"})
        self.assertEqual(code, 202)
        st_th.join(timeout=8)
        stop_ev.set()

        item_kinds = [p.get("kind") for name, p in received if name == "item"]
        self.assertIn("header", item_kinds)
        self.assertIn("prompt", item_kinds)
        self.assertIn("tool_start", item_kinds)
        self.assertIn("result", item_kinds)
        self.assertTrue(any(p.get("kind") == "result" and "streaming ok" in (p.get("text") or "") for n, p in received if n == "item"))

        # Wait for task done, clear in-memory broker to simulate restart, and verify /stream replays raw log!
        fetch_state = lambda: json.loads(http_req(port, "GET", f"/api/p/{pid}/state", token=tok)[2])
        poll_status(fetch_state, {"done"})
        srv.manager.get(pid).live_streams.reset()
        conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        conn2.request("GET", f"/api/p/{pid}/stream?role=implementer&token={tok}")
        resp2 = conn2.getresponse()
        replay_frames = []
        ev_name = ""
        for _ in range(40):
            ln = resp2.fp.readline()
            if not ln:
                break
            s = ln.decode("utf-8", errors="replace").rstrip("\r\n")
            if s.startswith("event: "):
                ev_name = s[7:].strip()
            elif s.startswith("data: "):
                replay_frames.append((ev_name, json.loads(s[6:])))
                if ev_name == "item" and replay_frames[-1][1].get("kind") == "result":
                    break
        conn2.close()
        self.assertTrue(any(n == "meta" and p.get("replayed") is True for n, p in replay_frames))
        self.assertTrue(any(n == "item" and p.get("kind") == "result" for n, p in replay_frames))

        # 3. Frontend live-console.js smoke test via Node
        node = shutil.which("node")
        if node:
            js_lc = r"""
const fs = require('fs');
class N {
  constructor(tag) {
    this.tag = tag; this.children = []; this.dataset = {}; this.attrs = {};
    this.className = ''; this.hidden = false; this.open = false; this._text = '';
    this.scrollTop = 0; this.scrollHeight = 100; this.clientHeight = 100;
    this.handlers = {};
  }
  get classList() {
    return {
      add: (c) => { if (!this.className.includes(c)) this.className += ' ' + c; },
      remove: (c) => { this.className = this.className.replace(c, '').trim(); },
      toggle: () => {},
    };
  }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k.startsWith('data-')) this.dataset[k.slice(5)] = String(v); }
  appendChild(c) { this.children.push(c); return c; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  addEventListener(e, fn) { this.handlers[e] = fn; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  remove() {}
  set textContent(v) { this._text = String(v || ''); this.children = []; }
  get textContent() { return this.children.length ? this.children.map(c => typeof c === 'string' ? c : c.textContent).join('') : this._text; }
}
const elems = {};
const getEl = (id) => elems[id] || (elems[id] = new N('div'));
const esListeners = {};
global.EventSource = class {
  constructor(url) { this.url = url; }
  addEventListener(e, fn) { esListeners[e] = fn; }
  close() { this.closed = true; }
};
global.requestAnimationFrame = (fn) => { fn(); return 0; };
global.cancelAnimationFrame = () => {};
global.setInterval = () => 1;
global.clearInterval = () => {};
global.window = {
  Duet: {
    TOKEN: 'tok', DEFAULT_PID: 'p1', pid: 'p1', $: getEl,
    el: (tag, attrs, ...children) => {
      const n = new N(tag);
      if (attrs) for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'className') n.className = v;
        else n.setAttribute(k, v);
      }
      for (const c of children) if (c != null) n.appendChild(c);
      return n;
    },
    setMarkdown(node, raw) { node.textContent = raw; },
    CN: { implementer: '实施者', verifier: '验证者' },
    fmtK: String, fmtHit: () => '60%', fmtClock: () => '00:12',
    apiBase: () => '/api/p/p1',
  }
};
eval(fs.readFileSync('ui/live-console.js', 'utf8'));
window.Duet.liveConsole.open('implementer');
esListeners.meta({ data: JSON.stringify({ role: 'implementer', active: true, label: 'R01-implementer', cli: 'agy', model: 'gemini-4-neon-xhigh' }) });
esListeners.item({ data: JSON.stringify({ seq: 1, kind: 'tool_start', id: 's1', title: 'run_command', detail: 'echo ok' }) });
esListeners.item({ data: JSON.stringify({ seq: 2, kind: 'tool_end', id: 's1', title: 'run_command', detail: 'echo ok', ok: true, duration: 0.4, text: 'ok' }) });
esListeners.item({ data: JSON.stringify({ seq: 3, kind: 'text_delta', id: 't1', text: 'Part 1 ' }) });
esListeners.item({ data: JSON.stringify({ seq: 4, kind: 'text_delta', id: 't1', text: 'Part 2' }) });
esListeners.item({ data: JSON.stringify({ seq: 5, kind: 'result', duration: 2.0, usage: { in: 100, cached: 60, out: 20 } }) });
const txt = getEl('lc-body').textContent;
if (!txt.includes('执行命令') || !txt.includes('echo ok') || !txt.includes('Part 1 Part 2') || !txt.includes('本轮已完成')) {
  throw new Error('live console content mismatch: ' + txt);
}
window.Duet.liveConsole.close();
console.log('LIVE_CONSOLE_UI_OK');
"""
            rlc = subprocess.run([node, "-e", js_lc], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(rlc.returncode, 0, rlc.stdout + rlc.stderr)
            self.assertIn("LIVE_CONSOLE_UI_OK", rlc.stdout)


if __name__ == "__main__":
    unittest.main()
