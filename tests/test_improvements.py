"""针对 P0/P1/P2 稳定性、交互与渲染改进的回归测试。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import duet  # noqa: E402
import duet_projects as dp  # noqa: E402
import duet_server  # noqa: E402
from duet_testutil import (  # noqa: E402
    FAKES,
    SSECollector,
    fake_script,
    http_req,
    init_fake_project,
    planner_cli,
    poll_status,
)


class CoreStabilityFixesTest(unittest.TestCase):
    def test_final_marker_ignores_fenced_code_blocks(self):
        report = (
            "### 验证结论\n"
            "VERDICT: FAIL\n\n"
            "以下是示例输出，仅供参考：\n"
            "```text\n"
            "VERDICT: PASS\n"
            "```\n"
        )
        self.assertEqual(duet.final_marker(duet.VERDICT_RE, report), "FAIL")
        only_in_fence = "正文说明\n```\nVERDICT: PASS\n```\n"
        self.assertIsNone(duet.final_marker(duet.VERDICT_RE, only_in_fence))

    def test_global_default_impl_and_verify_applied_by_load_config(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "duet_home"
            proj = Path(td) / "proj"
            proj.mkdir()
            old = os.environ.get("DUET_HOME")
            os.environ["DUET_HOME"] = str(home)
            try:
                dp.save_settings({"default_impl": "codex", "default_verify": "gemini"})
                cfg = duet.load_config(proj / ".duet")
                self.assertEqual(cfg["implementer"]["cli"], "codex")
                self.assertEqual(cfg["verifier"]["cli"], "gemini")
                # Explicit project config still overrides global defaults
                dp.write_config(proj, {"implementer": {"cli": "claude"}})
                cfg2 = duet.load_config(proj / ".duet")
                self.assertEqual(cfg2["implementer"]["cli"], "claude")
                self.assertEqual(cfg2["verifier"]["cli"], "gemini")
            finally:
                if old is None:
                    os.environ.pop("DUET_HOME", None)
                else:
                    os.environ["DUET_HOME"] = old

    def test_streaming_adapter_nonzero_exit_with_partial_text_reports_error(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            dd = wd / ".duet"
            (dd / "raw").mkdir(parents=True)
            crash_bin = wd / "crash-opencode"
            crash_bin.write_text(
                '#!/bin/sh\necho \'{"type":"text","part":{"type":"text","text":"partial output"}}\'\n'
                "echo 'OOM killed' >&2\nexit 137\n",
                encoding="utf-8",
            )
            crash_bin.chmod(0o755)
            ag = duet.OpenCode("implementer", {"cli": "opencode", "bin": str(crash_bin), "args": []}, wd, dd, 30)
            res = ag.run("hi", None)
            self.assertEqual(res["text"], "partial output")
            self.assertIsNotNone(res["error"])
            self.assertIn("137", res["error"])

    def test_secret_env_does_not_mask_long_filesystem_paths(self):
        long_path = "/home/antigravity/asontedrippandram-cyber/simple-agent-team/venv/lib/python3.12"
        self.assertFalse(dp.is_secret_env("PYTHONPATH", long_path))
        self.assertFalse(dp.is_secret_env("BASE_URL", "https://api.example.com/v1/really/long/endpoint/path"))
        self.assertTrue(dp.is_secret_env("MY_VAR", "sk-1234567890abcdef"))
        self.assertTrue(dp.is_secret_env("OPENAI_API_KEY", "/short"))
        self.assertTrue(dp.is_secret_env("RAW_BLOB", "A" * 44))

    def test_preset_info_marks_standard_is_full_honestly(self):
        self.assertFalse(dp.PRESET_INFO["claude"]["standard_is_full"])
        self.assertFalse(dp.PRESET_INFO["codex"]["standard_is_full"])
        self.assertTrue(dp.PRESET_INFO["agy"]["standard_is_full"])
        self.assertTrue(dp.PRESET_INFO["opencode"]["standard_is_full"])
        self.assertTrue(dp.PRESET_INFO["gemini"]["standard_is_full"])

    def test_raw_log_tail_reads_large_files_safely(self):
        with tempfile.TemporaryDirectory() as td:
            dd = Path(td) / ".duet"
            (dd / "raw").mkdir(parents=True)
            p = dd / "raw" / "implementer.jsonl"
            # Write > 2 MiB file with a final block marker at the end
            with open(p, "wb") as f:
                f.write(b"x" * (2 * 1024 * 1024 + 4096))
                f.write(b"\n### 2026-12-22 10:00:00 $ claude\n[stderr]\nTAIL_ERROR_LINE_999\n")
            data = dp.read_raw_log(dd, "implementer", lines=50)
            self.assertTrue(data["truncated_file"])
            self.assertIn("TAIL_ERROR_LINE_999", data["text"])
            self.assertTrue(any("TAIL_ERROR_LINE_999" in ln for ln in data["error_lines"]))

    def test_parallel_bootstrap_filters_changes_and_warns_on_existing_test_edit(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            dp.git_init_repo(wd)
            (wd / "acceptance_tests").mkdir()
            (wd / "acceptance_tests" / "test_prev.py").write_text("# stage 1 test\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=wd, check=True)
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "s1"], cwd=wd, check=True)

            script = wd / "sc.json"
            script.write_text(
                json.dumps(
                    {
                        "claude": [
                            {
                                "text": "done\nSTATUS: READY",
                                "sleep": 0.05,
                                "write": {
                                    "src/app.py": "x = 1\n",
                                    "acceptance_tests/test_prev.py": "# tampered!\n",
                                },
                            }
                        ],
                        "codex": [
                            {
                                "text": "tests\nTESTS: READY",
                                "sleep": 0.05,
                                "write": {"acceptance_tests/test_new.py": "assert True\n"},
                            },
                            {"text": "ok\nVERDICT: PASS", "sleep": 0.02},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            env = init_fake_project(wd, script)
            with fake_script(env["DUET_FAKE_SCRIPT"], env["DUET_FAKE_STATE"]):
                cfg = duet.load_config(wd / ".duet")
                st = duet.new_state(wd / "PLAN.md")
                team = duet.Team(wd, cfg, st)
                rc = team.loop(3)
                self.assertEqual(rc, 0)
            evs = duet.read_events(wd / ".duet")
            impl_ev = next(e for e in evs if e["type"] == "turn_finished" and e["label"] == "R01-implementer")
            ver_ev = next(e for e in evs if e["type"] == "turn_finished" and e["label"] == "R00-verifier-tests")
            self.assertTrue(impl_ev.get("parallel"))
            self.assertEqual({c["path"] for c in impl_ev["changes"]}, {"src/app.py"})
            self.assertTrue(all(c["path"].startswith("acceptance_tests/") for c in ver_ev["changes"]))
            warnings = [e["message"] for e in evs if e["type"] == "warning"]
            self.assertTrue(any("test_prev.py" in w for w in warnings), warnings)
            to_ver = (wd / ".duet" / "rounds" / "R01-verifier.in.md").read_text(encoding="utf-8")
            self.assertIn("test_prev.py", to_ver)


class ServerAndAPIFixesTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = Path(self.td.name)
        self.duet_home = self.base / "home_duet"
        self.ws_root = self.base / "workspaces"
        self.ws_root.mkdir()
        self.wd = self.ws_root / "proj"
        self.wd.mkdir()
        init_fake_project(self.wd, FAKES / "scenario_pass.json")
        self._env_backup = {k: os.environ.get(k) for k in ("DUET_HOME", "DUET_FAKE_SCRIPT", "DUET_FAKE_STATE")}
        os.environ["DUET_HOME"] = str(self.duet_home)
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_pass.json")
        os.environ["DUET_FAKE_STATE"] = str(self.wd / ".duet-fake")
        dp.save_settings({"roots": [str(self.ws_root)]})

        self.srv = duet_server.create_server(self.wd, host="127.0.0.1", port=0, persist_default=True)
        self.port, self.token, self.pid = self.srv.actual_port, self.srv.token, self.srv.manager.default_pid
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()

    def tearDown(self):
        self.srv.manager.shutdown_all()
        self.srv.shutdown()
        self.srv.server_close()
        self.th.join(timeout=3)
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.td.cleanup()

    def _state(self) -> dict:
        return json.loads(http_req(self.port, "GET", f"/api/p/{self.pid}/state", token=self.token)[2])

    def test_favicon_plan_rename_delete_and_project_unregister(self):
        code, hdrs, raw = http_req(self.port, "GET", "/favicon.ico")
        self.assertEqual(code, 200)
        ct = next((v for k, v in hdrs.items() if k.lower() == "content-type"), "")
        self.assertIn("svg", ct)
        self.assertIn("<svg", raw)

        # Create, rename, delete plan
        self.assertEqual(
            http_req(self.port, "PUT", f"/api/p/{self.pid}/plan?name=plans/a.md", token=self.token, body={"text": "# A"})[0],
            200,
        )
        code, _, _ = http_req(
            self.port,
            "POST",
            f"/api/p/{self.pid}/plan/rename",
            token=self.token,
            body={"old_name": "plans/a.md", "new_name": "plans/b.md"},
        )
        self.assertEqual(code, 200)
        self.assertFalse((self.wd / "plans" / "a.md").exists())
        self.assertTrue((self.wd / "plans" / "b.md").is_file())
        self.assertEqual(http_req(self.port, "DELETE", f"/api/p/{self.pid}/plan?name=plans/b.md", token=self.token)[0], 200)
        self.assertFalse((self.wd / "plans" / "b.md").exists())

        # Create a second project and unregister it (files remain on disk)
        cli = planner_cli(self.base)
        dp.save_settings({"planner": cli.__enter__()})
        self.addCleanup(cli.__exit__, None, None, None)
        c2, _, r2 = http_req(
            self.port,
            "POST",
            "/api/projects",
            token=self.token,
            body={"name": "temp-proj", "init_git": False, "template": "blank"},
        )
        self.assertEqual(c2, 201)
        p2 = json.loads(r2)["project"]
        self.assertEqual(http_req(self.port, "DELETE", f"/api/projects/{p2['id']}", token=self.token)[0], 200)
        self.assertTrue(Path(p2["path"]).is_dir())
        plist = json.loads(http_req(self.port, "GET", "/api/projects", token=self.token)[2])["projects"]
        self.assertFalse(any(x["id"] == p2["id"] for x in plist))

    def test_run_config_survives_checks_update_and_history_5_tabs_and_batched_checks(self):
        dp.git_init_repo(self.wd)
        sc = self.wd / "sc_stop.json"
        sc.write_text(
            json.dumps(
                {
                    "claude": [
                        {"text": "impl\nSTATUS: READY", "sleep": 0.02, "write": {"mod.py": "v = 1\n"}},
                    ],
                    "codex": [
                        {"text": "tests\nTESTS: READY", "sleep": 0.02},
                        {"text": "ok\nVERDICT: PASS", "sleep": 0.02},
                    ],
                }
            ),
            encoding="utf-8",
        )
        os.environ["DUET_FAKE_SCRIPT"] = str(sc)

        # Start with explicit wizard model override + pause_mode=every
        code, _, _ = http_req(
            self.port,
            "POST",
            f"/api/p/{self.pid}/run",
            token=self.token,
            body={"plan": "PLAN.md", "impl_model": "wizard-model-x", "pause_mode": "every"},
        )
        self.assertEqual(code, 202)
        poll_status(self._state, "waiting")
        # Stop before bootstrap runs -> add_note in bootstrap phase must work!
        self.assertEqual(http_req(self.port, "POST", f"/api/p/{self.pid}/stop", token=self.token, body={})[0], 200)
        poll_status(self._state, "stopped")
        self.assertEqual(
            http_req(self.port, "POST", f"/api/p/{self.pid}/note", token=self.token, body={"text": "boot-extra"})[0], 200
        )

        # Updating checks in PUT /config must NOT erase wizard's persisted run_config
        check_cmd = f"{sys.executable} -c \"for i in range(60): print(f'LINE_{{i}}')\""
        self.assertEqual(
            http_req(
                self.port,
                "PUT",
                f"/api/p/{self.pid}/config",
                token=self.token,
                body={"checks": [{"name": "bulk", "command": check_cmd, "cwd": "."}]},
            )[0],
            200,
        )
        st_disk = json.loads((self.wd / ".duet" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(st_disk["run_config"]["implementer"]["model"], "wizard-model-x")

        # Continue -> completes (release two gates)
        self.assertEqual(http_req(self.port, "POST", f"/api/p/{self.pid}/continue", token=self.token, body={})[0], 202)
        poll_status(self._state, "waiting")
        self.assertEqual(http_req(self.port, "POST", f"/api/p/{self.pid}/continue", token=self.token, body={})[0], 202)
        poll_status(self._state, "waiting")
        self.assertEqual(http_req(self.port, "POST", f"/api/p/{self.pid}/continue", token=self.token, body={})[0], 202)
        st = poll_status(self._state, "done")
        self.assertEqual(st["agents"]["implementer"]["model"], "wizard-model-x")
        self.assertIn("boot-extra", (self.wd / ".duet" / "rounds" / "R01-implementer.in.md").read_text(encoding="utf-8"))

        # Check batching: 60 lines emitted as far fewer than 60 check_output events
        sse = SSECollector(self.port, self.token, path=f"/api/p/{self.pid}/events", since=st["last_seq"]).start()
        try:
            self.assertEqual(
                http_req(self.port, "POST", f"/api/p/{self.pid}/checks/bulk/run", token=self.token, body={})[0], 202
            )
            fin = sse.wait_for(lambda f: f.get("event") == "check_finished")
            self.assertEqual(fin["json"]["exit_code"], 0)
            out_evs = [f for f in sse.frames if f.get("event") == "check_output"]
            self.assertLess(len(out_evs), 20, f"Expected batched check_output events, got {len(out_evs)}")
        finally:
            sse.stop()

        # Changes returns after_tree, reusable in /diff
        ch = json.loads(http_req(self.port, "GET", f"/api/p/{self.pid}/changes?label=all", token=self.token)[2])
        self.assertTrue(ch.get("after_tree"))
        diff = json.loads(
            http_req(
                self.port,
                "GET",
                f"/api/p/{self.pid}/diff?label=all&path=mod.py&after={ch['after_tree']}",
                token=self.token,
            )[2]
        )
        self.assertIn("+v = 1", diff["diff"])

        # Archive & test all 5 history drawer endpoints
        self.assertEqual(http_req(self.port, "POST", f"/api/p/{self.pid}/reset", token=self.token, body={})[0], 200)
        hist = json.loads(http_req(self.port, "GET", f"/api/p/{self.pid}/history", token=self.token)[2])["items"]
        hid = hist[0]["id"]
        h_sess = json.loads(
            http_req(self.port, "GET", f"/api/p/{self.pid}/history/{hid}/session?role=implementer", token=self.token)[2]
        )
        self.assertGreaterEqual(len(h_sess["messages"]), 2)
        h_log = json.loads(
            http_req(self.port, "GET", f"/api/p/{self.pid}/history/{hid}/log?role=implementer", token=self.token)[2]
        )
        self.assertTrue(h_log["text"])
        h_ch = json.loads(
            http_req(self.port, "GET", f"/api/p/{self.pid}/history/{hid}/changes?label=all", token=self.token)[2]
        )
        self.assertTrue(any(c["path"] == "mod.py" for c in h_ch["changes"]))
        h_diff = json.loads(
            http_req(self.port, "GET", f"/api/p/{self.pid}/history/{hid}/diff?label=all&path=mod.py", token=self.token)[2]
        )
        self.assertIn("+v = 1", h_diff["diff"])


class UIEnhancementsTest(unittest.TestCase):
    def test_markdown_renderer_and_banner_enhancements(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        # Extract escapeHtml + formatInline + splitTableRow + parseTableAlign + renderMarkdown from index.html
        m = re.search(r"(function escapeHtml[\s\S]+?function setMarkdown)", html)
        self.assertIsNotNone(m)
        md_code = m.group(1).rsplit("function setMarkdown", 1)[0]
        js = (
            md_code
            + r"""
const md = [
  '# 标题',
  '> 引用说明',
  '- 一级',
  '  - 二级子项',
  '| 字段 | 范围 |',
  '| --- | ---: |',
  '| 分钟 | 0-59 |',
  '---',
  '普通 ~~删除~~ 和 *斜体* 以及 <script>alert(1)</script>',
].join('\n');
const out = renderMarkdown(md);
if (!out.includes('<table>') || !out.includes('>字段</th>') || !out.includes('<td style="text-align:right">0-59</td>')) {
  throw new Error('Table rendering failed: ' + out);
}
if (!out.includes('<blockquote>')) throw new Error('Blockquote failed');
if (!out.includes('<hr>')) throw new Error('HR failed');
if (!out.includes('<del>删除</del>')) throw new Error('Strikethrough failed');
if (!out.includes('<em>斜体</em>')) throw new Error('Italic failed');
if (out.includes('<script>')) throw new Error('XSS NOT escaped!');
const ulCount = (out.match(/<ul>/g) || []).length;
if (ulCount < 2) throw new Error('Nested list flattened: ' + out);

// Verify running draft persistence & waiting dual-role pending switcher in run.js
const { getEl } = require('./tests/ui_harness.js');
const D = window.Duet;
D._testRenderBanner({ status: 'running', queued_notes: [] });
const nb = getEl('next-banner');
if (nb.countPrimary() !== 1) throw new Error('running primary count != 1');
D._testSetPending({ role: 'both', msg: 'IMPL_MSG', verifier_msg: 'VER_MSG' });
D._testRenderBanner({
  status: 'waiting',
  waiting: {
    desc: 'stage switch', to: 'both', round: 1, stage_switch: true,
    prev_stage: { stage: 1, title: 'S1', rounds: 1 },
  },
});
if (nb.countPrimary() !== 1) throw new Error('waiting dual-preview primary count != 1');
if (!nb.textContent.includes('IMPL_MSG')) throw new Error('impl preview missing');
const btns = [];
(function walk(n) {
  for (const c of n.children) {
    if (typeof c !== 'object') continue;
    if (c.tag === 'button') btns.push(c);
    walk(c);
  }
})(nb);
const verBtn = btns.find((b) => b.textContent === '发给验证者');
if (!verBtn) throw new Error('verifier preview toggle missing');
verBtn.handlers.click();
if (!nb.textContent.includes('VER_MSG')) throw new Error('verifier preview did not switch');
console.log('UI_ENHANCEMENTS_OK');
"""
        )
        r = subprocess.run([node, "-e", js], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("UI_ENHANCEMENTS_OK", r.stdout)

    def test_tandem_entrypoint_launcher_and_branding(self):
        tandem_py = ROOT / "tandem.py"
        self.assertTrue(tandem_py.is_file())
        r = subprocess.run([sys.executable, str(tandem_py), "--help"], capture_output=True, text=True, check=True)
        self.assertIn("tandem.py", r.stdout)
        self.assertIn("双轨同行", r.stdout)

        with tempfile.TemporaryDirectory() as td:
            ldir = Path(td) / "apps"
            subprocess.run(
                [sys.executable, str(tandem_py), "install-launcher", "--dir", str(ldir), "--port", "9876"],
                capture_output=True,
                text=True,
                check=True,
            )
            launcher = ldir / ("Tandem.command" if sys.platform == "darwin" else "tandem-launcher")
            self.assertTrue(launcher.is_file())
            self.assertIn("tandem.py", launcher.read_text(encoding="utf-8"))

        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn("双轨同行", html)
        self.assertIn("Tandem", html)
        for asset in ("tandem-logo.svg", "tandem-logo-2d.jpg", "tandem-logo-3d.jpg", "tandem-logo-3d-dark.jpg"):
            self.assertTrue((ROOT / "assets" / asset).is_file(), asset)


if __name__ == "__main__":
    unittest.main()
