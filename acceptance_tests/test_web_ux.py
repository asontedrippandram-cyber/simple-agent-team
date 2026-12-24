from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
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
    DUET_PY,
    FAKE_CLAUDE,
    FAKE_CODEX,
    FAKES,
    MULTI_STAGE_PLAN,
    SSECollector,
    free_port,
    http_req,
    planner_cli,
    poll_status,
    write_fake_config,
)


def project_events_path(pid: str) -> str:
    return f"/api/p/{pid}/events"


class WebUXAcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = Path(self.td.name)
        self.duet_home = self.base / "home_duet"
        self.ws_root = self.base / "workspaces"
        self.ws_root.mkdir(parents=True, exist_ok=True)
        self.wd = self.ws_root / "demo"
        self.wd.mkdir(parents=True, exist_ok=True)
        (self.wd / "PLAN.md").write_text("# Demo Plan\nImplement widget.\n## 验收\npython3 -m unittest\n", encoding="utf-8")
        write_fake_config(self.wd)

        self._env_backup = {k: os.environ.get(k) for k in ("DUET_HOME", "DUET_FAKE_SCRIPT", "DUET_FAKE_STATE")}
        os.environ["DUET_HOME"] = str(self.duet_home)
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_pass.json")
        os.environ["DUET_FAKE_STATE"] = str(self.wd / ".duet-fake")
        dp.save_settings({"roots": [str(self.ws_root)]})

        self.srv = duet_server.create_server(self.wd, host="127.0.0.1", port=0, persist_default=True)
        self.port = self.srv.actual_port
        self.token = self.srv.token
        self.pid = self.srv.manager.default_pid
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

    def _state(self, pid: str | None = None) -> dict:
        p = pid or self.pid
        code, _, raw = http_req(self.port, "GET", f"/api/p/{p}/state", token=self.token)
        self.assertEqual(code, 200, raw)
        return json.loads(raw)

    def _wait_status(self, target, pid: str | None = None, timeout: float = 12.0) -> dict:
        return poll_status(lambda: self._state(pid), target, timeout=timeout)

    def test_ac_w1_install_launcher_and_idempotent_start(self):
        lport = free_port()
        ldir = self.base / "apps"
        r = subprocess.run(
            [sys.executable, str(DUET_PY), "install-launcher", "--dir", str(ldir), "--port", str(lport)],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            check=True,
        )
        launcher = ldir / ("Duet.command" if sys.platform == "darwin" else "duet-launcher")
        self.assertTrue(launcher.is_file(), r.stdout)
        self.assertTrue(os.access(launcher, os.X_OK))

        env = os.environ.copy()
        env["DUET_NO_OPEN"] = "1"
        env["DUET_PORT"] = str(lport)
        env["DUET_HOME"] = str(self.duet_home)
        r1 = subprocess.run([str(launcher)], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertIn(f"http://127.0.0.1:{lport}/#/projects", r1.stdout)
        code, _, html1 = http_req(lport, "GET", "/")
        self.assertEqual(code, 200)
        tok1 = re.search(r'<meta name="duet-token" content="([^"]+)"', html1).group(1)

        try:
            # Second launch must reuse existing server (same token, no duplicate server)
            r2 = subprocess.run([str(launcher)], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn(f"http://127.0.0.1:{lport}/#/projects", r2.stdout)
            _, _, html2 = http_req(lport, "GET", "/")
            tok2 = re.search(r'<meta name="duet-token" content="([^"]+)"', html2).group(1)
            self.assertEqual(tok1, tok2)
        finally:
            http_req(lport, "POST", "/api/shutdown", token=tok1, body={})
            time.sleep(0.2)

    def test_ac_w2_create_project_with_git_and_cron_next_template(self):
        cli = planner_cli(self.base)
        dp.save_settings({"planner": cli.__enter__()})
        self.addCleanup(cli.__exit__, None, None, None)
        code, _, raw = http_req(
            self.port,
            "POST",
            "/api/projects",
            token=self.token,
            body={"name": "trial-x", "init_git": True, "template": "cron-next"},
        )
        self.assertEqual(code, 201, raw)
        proj = json.loads(raw)["project"]
        pdir = Path(proj["path"])
        self.assertTrue(pdir.is_dir())
        log = subprocess.run(["git", "log", "--oneline"], cwd=pdir, capture_output=True, text=True, check=True)
        self.assertEqual(len(log.stdout.strip().splitlines()), 1)
        self.assertEqual((pdir / "PLAN.md").read_bytes(), (ROOT / "topics" / "cron-next" / "PLAN.md").read_bytes())

        # Dir listing confined under allowed roots
        code, _, raw = http_req(self.port, "GET", "/api/fs/dirs", token=self.token)
        self.assertEqual(code, 200)
        names = [d["name"] for d in json.loads(raw)["dirs"]]
        self.assertIn("trial-x", names)
        self.assertEqual(http_req(self.port, "GET", "/api/fs/dirs?rel=..", token=self.token)[0], 400)

    def test_ac_w3_plans_filter_outline_and_running_readonly(self):
        (self.wd / "README.md").write_text("# Readme\nNot a plan.\n", encoding="utf-8")
        (self.wd / "plans").mkdir(exist_ok=True)
        (self.wd / "plans" / "feat.md").write_text(MULTI_STAGE_PLAN, encoding="utf-8")

        code, _, raw = http_req(self.port, "GET", f"/api/p/{self.pid}/plans", token=self.token)
        self.assertEqual(code, 200)
        pdata = json.loads(raw)
        plan_names = [x["name"] for x in pdata["plans"]]
        self.assertNotIn("README.md", plan_names)
        self.assertIn("PLAN.md", plan_names)
        self.assertIn("plans/feat.md", plan_names)

        # Outline matches duet.parse_stages exactly
        code, _, raw = http_req(
            self.port, "POST", f"/api/p/{self.pid}/plan/outline", token=self.token, body={"text": MULTI_STAGE_PLAN}
        )
        self.assertEqual(code, 200)
        out_titles = [s["title"] for s in json.loads(raw)["stages"]]
        expected_titles = [s["title"] for s in duet.parse_stages(MULTI_STAGE_PLAN)]
        self.assertEqual(out_titles, expected_titles)
        self.assertEqual(len(out_titles), 3)

        # Running plan cannot be edited (409)
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_slow.json")
        self.assertEqual(
            http_req(self.port, "POST", f"/api/p/{self.pid}/run", token=self.token, body={"plan": "PLAN.md"})[0], 202
        )
        self._wait_status("running")
        code, _, _ = http_req(
            self.port, "PUT", f"/api/p/{self.pid}/plan?name=PLAN.md", token=self.token, body={"text": "# Modified"}
        )
        self.assertEqual(code, 409)
        http_req(self.port, "POST", f"/api/p/{self.pid}/stop", token=self.token, body={})
        self._wait_status("stopped")
        code, _, _ = http_req(
            self.port,
            "PUT",
            f"/api/p/{self.pid}/plan?name=PLAN.md",
            token=self.token,
            body={"text": "# Updated\n## 验收\npytest\n"},
        )
        self.assertEqual(code, 200)

    def test_ac_w4_env_detection_and_preflight(self):
        # Point implementer.bin to nonexistent path
        cfg = dp.read_config(self.wd)
        cfg["implementer"]["bin"] = "/nonexistent/duet-missing-cli"
        dp.write_config(self.wd, {"implementer": cfg["implementer"]})

        code, _, raw = http_req(self.port, "GET", f"/api/env?pid={self.pid}&force=1", token=self.token)
        self.assertEqual(code, 200)
        env_res = json.loads(raw)
        self.assertFalse(env_res["claude"]["found"])
        self.assertTrue(env_res["codex"]["found"])
        self.assertIn("fake-codex", env_res["codex"]["version"])

        # Preflight detects non-git + missing CLI
        code, _, raw = http_req(self.port, "POST", f"/api/p/{self.pid}/preflight", token=self.token, body={})
        self.assertEqual(code, 200)
        pf = {c["id"]: c for c in json.loads(raw)["checks"]}
        self.assertEqual(pf["git"]["level"], "warn")
        self.assertEqual(pf["cli_implementer"]["level"], "error")

        # Init git + create dirty file -> preflight reports git ok & git_clean warn
        self.assertEqual(http_req(self.port, "POST", f"/api/p/{self.pid}/git-init", token=self.token, body={})[0], 200)
        (self.wd / "uncommitted.txt").write_text("dirty\n", encoding="utf-8")
        code, _, raw = http_req(self.port, "POST", f"/api/p/{self.pid}/preflight", token=self.token, body={})
        pf2 = {c["id"]: c for c in json.loads(raw)["checks"]}
        self.assertEqual(pf2["git"]["level"], "ok")
        self.assertEqual(pf2["git_clean"]["level"], "warn")

    def test_ac_w5_pause_mode_stage_3_stages(self):
        (self.wd / "PLAN.md").write_text(MULTI_STAGE_PLAN, encoding="utf-8")
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_stages.json")
        sse = SSECollector(self.port, self.token, path=project_events_path(self.pid)).start()
        try:
            code, _, _ = http_req(
                self.port, "POST", f"/api/p/{self.pid}/run", token=self.token, body={"plan": "PLAN.md", "pause_mode": "stage"}
            )
            self.assertEqual(code, 202)
            # 1st waiting: before stage 2
            st1 = self._wait_status("waiting")
            self.assertEqual(st1["stage"], 2)
            self.assertTrue(st1["waiting"]["stage_switch"])
            http_req(self.port, "POST", f"/api/p/{self.pid}/continue", token=self.token, body={})
            # Wait until stage 2 starts then passes -> 2nd waiting before stage 3
            sse.wait_for(lambda f: f.get("event") == "waiting" and f["json"].get("stage") == 3)
            st2 = self._wait_status("waiting")
            self.assertEqual(st2["stage"], 3)
            self.assertTrue(st2["waiting"]["stage_switch"])
            http_req(self.port, "POST", f"/api/p/{self.pid}/continue", token=self.token, body={})
            sse.wait_for(lambda f: f.get("event") == "run_finished" and f["json"].get("status") == "done")
            self._wait_status("done")

            evs = [f["json"] for f in sse.frames]
            wait_evs = [e for e in evs if e["type"] == "waiting"]
            self.assertEqual(len(wait_evs), 2)
            self.assertEqual([e["stage"] for e in wait_evs], [2, 3])
            st_started = {e["stage"]: e["seq"] for e in evs if e["type"] == "stage_started"}
            self.assertLess(wait_evs[0]["seq"], st_started[2])
            self.assertLess(wait_evs[1]["seq"], st_started[3])
        finally:
            sse.stop()

    def test_ac_w6_waiting_pending_preview_and_note(self):
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_pass.json")
        http_req(self.port, "POST", f"/api/p/{self.pid}/run", token=self.token, body={"plan": "PLAN.md", "pause_mode": "every"})
        self._wait_status("waiting")
        code, _, raw = http_req(self.port, "GET", f"/api/p/{self.pid}/pending", token=self.token)
        self.assertEqual(code, 200)
        boot_preview = json.loads(raw)["msg"]
        self.assertTrue(boot_preview)
        http_req(self.port, "POST", f"/api/p/{self.pid}/continue", token=self.token, body={"note": "首轮附加"})
        self._wait_status("waiting")
        boot_in = (self.wd / ".duet" / "rounds" / "R01-implementer.in.md").read_text(encoding="utf-8")
        self.assertTrue(boot_in.startswith(boot_preview))
        self.assertTrue(boot_in.strip().endswith("【人类补充】\n首轮附加"))

        # Second gate: handoff to verifier
        code, _, raw = http_req(self.port, "GET", f"/api/p/{self.pid}/pending", token=self.token)
        ver_preview = json.loads(raw)["msg"]
        http_req(self.port, "POST", f"/api/p/{self.pid}/continue", token=self.token, body={"note": "验证补充"})
        self._wait_status("done")
        ver_in = (self.wd / ".duet" / "rounds" / "R01-verifier.in.md").read_text(encoding="utf-8")
        self.assertTrue(ver_in.startswith(ver_preview))
        self.assertTrue(ver_in.strip().endswith("【人类补充】\n验证补充"))

    def test_ac_w7_blocked_tail_and_reply(self):
        long_lines = "\n".join(f"阻塞详情第 {i} 行" for i in range(1, 26))
        sc = self.wd / "blocked_long.json"
        sc.write_text(
            json.dumps(
                {
                    "claude": [
                        {"text": long_lines + "\nSTATUS: BLOCKED", "sleep": 0.02},
                        {"text": "已按回复完成\nSTATUS: READY", "sleep": 0.02},
                    ],
                    "codex": [{"text": "TESTS: READY", "sleep": 0.02}, {"text": "VERDICT: PASS", "sleep": 0.02}],
                }
            ),
            encoding="utf-8",
        )
        os.environ["DUET_FAKE_SCRIPT"] = str(sc)
        http_req(self.port, "POST", f"/api/p/{self.pid}/run", token=self.token, body={"plan": "PLAN.md"})
        st = self._wait_status("blocked")
        tail_lines = st["blocked_tail"].splitlines()
        self.assertEqual(len(tail_lines), 20)
        self.assertEqual(tail_lines[-1], "STATUS: BLOCKED")
        self.assertIn("阻塞详情第 25 行", st["blocked_tail"])
        self.assertNotIn("阻塞详情第 1 行", st["blocked_tail"])

        code, _, _ = http_req(self.port, "POST", f"/api/p/{self.pid}/reply", token=self.token, body={"text": "选方案A"})
        self.assertEqual(code, 202)
        self._wait_status("done")

    def test_ac_w8_error_log_viewer_and_retry(self):
        sc = self.wd / "fail_once.json"
        sc.write_text(
            json.dumps(
                {
                    "claude": [
                        {"text": "", "exit": 1, "stderr": "FATAL_STDERR_MARKER_777"},
                        {"text": "重试成功\nSTATUS: READY", "sleep": 0.02},
                    ],
                    "codex": [{"text": "TESTS: READY", "sleep": 0.02}, {"text": "VERDICT: PASS", "sleep": 0.02}],
                }
            ),
            encoding="utf-8",
        )
        os.environ["DUET_FAKE_SCRIPT"] = str(sc)
        http_req(self.port, "POST", f"/api/p/{self.pid}/run", token=self.token, body={"plan": "PLAN.md"})
        st = self._wait_status("error")
        self.assertIn("FATAL_STDERR_MARKER_777", st["error_log_tail"])
        code, _, raw = http_req(self.port, "GET", f"/api/p/{self.pid}/log?role=implementer", token=self.token)
        self.assertEqual(code, 200)
        log_data = json.loads(raw)
        self.assertIn("FATAL_STDERR_MARKER_777", log_data["text"])
        self.assertTrue(any("FATAL_STDERR_MARKER_777" in ln for ln in log_data["error_lines"]))

        # Retry via continue -> succeeds
        self.assertEqual(http_req(self.port, "POST", f"/api/p/{self.pid}/continue", token=self.token, body={})[0], 202)
        self._wait_status("done")

    def test_ac_w9_session_view_and_idle_say(self):
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_fail_then_pass.json")
        http_req(self.port, "POST", f"/api/p/{self.pid}/run", token=self.token, body={"plan": "PLAN.md"})
        self._wait_status("done")
        code, _, raw = http_req(self.port, "GET", f"/api/p/{self.pid}/session?role=verifier", token=self.token)
        self.assertEqual(code, 200)
        msgs = json.loads(raw)["messages"]
        self.assertEqual(len(msgs), 6)  # 3 in + 3 out (R00-tests, R01, R02)
        self.assertEqual([m["dir"] for m in msgs], ["in", "out", "in", "out", "in", "out"])

        # Idle say appends 1 in + 1 out
        self.assertEqual(
            http_req(
                self.port, "POST", f"/api/p/{self.pid}/say", token=self.token, body={"role": "verifier", "text": "解释下细节"}
            )[0],
            202,
        )
        deadline = time.time() + 5
        while time.time() < deadline:
            if (
                not self._state()["running"]
                and len(
                    json.loads(http_req(self.port, "GET", f"/api/p/{self.pid}/session?role=verifier", token=self.token)[2])[
                        "messages"
                    ]
                )
                == 8
            ):
                break
            time.sleep(0.05)
        msgs2 = json.loads(http_req(self.port, "GET", f"/api/p/{self.pid}/session?role=verifier", token=self.token)[2])[
            "messages"
        ]
        self.assertEqual(len(msgs2), 8)
        self.assertEqual(msgs2[-2]["text"], "解释下细节")

    def test_ac_w10_two_projects_concurrent_isolated(self):
        cli = planner_cli(self.base)
        dp.save_settings({"planner": cli.__enter__()})
        self.addCleanup(cli.__exit__, None, None, None)
        # Create second project
        code, _, raw = http_req(
            self.port, "POST", "/api/projects", token=self.token, body={"name": "proj-b", "init_git": False, "template": "blank"}
        )
        self.assertEqual(code, 201)
        pid_b = json.loads(raw)["project"]["id"]
        wd_b = Path(json.loads(raw)["project"]["path"])
        write_fake_config(wd_b)

        # Configure proj A to use slow script via custom bin wrapper? Even simpler: both share env,
        # use slow-then-pass on A vs fast pass? Wait: both inherit process env DUET_FAKE_SCRIPT!
        # Let's give proj_b a 1-line wrapper script setting its own DUET_FAKE_SCRIPT + DUET_FAKE_STATE!
        for role, target in (("claude", FAKE_CLAUDE), ("codex", FAKE_CODEX)):
            w = wd_b / f"wrap-{role}.sh"
            w.write_text(
                f"#!/bin/sh\nexport DUET_FAKE_SCRIPT='{FAKES / 'scenario_pass.json'}'\n"
                f"export DUET_FAKE_STATE='{wd_b / '.duet-fake'}'\nexec '{target}' \"$@\"\n",
                encoding="utf-8",
            )
            w.chmod(0o755)
        dp.write_config(
            wd_b,
            {
                "implementer": {"cli": "claude", "bin": str(wd_b / "wrap-claude.sh"), "args": []},
                "verifier": {"cli": "codex", "bin": str(wd_b / "wrap-codex.sh"), "args": []},
            },
        )
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_slow.json")

        sse_a = SSECollector(self.port, self.token, path=project_events_path(self.pid)).start()
        sse_b = SSECollector(self.port, self.token, path=project_events_path(pid_b)).start()
        try:
            self.assertEqual(
                http_req(self.port, "POST", f"/api/p/{self.pid}/run", token=self.token, body={"plan": "PLAN.md"})[0], 202
            )
            self._wait_status("running", pid=self.pid)
            self.assertIsNotNone(duet.read_lock(self.wd / ".duet"))

            self.assertEqual(
                http_req(self.port, "POST", f"/api/p/{pid_b}/run", token=self.token, body={"plan": "PLAN.md"})[0], 202
            )
            self._wait_status("done", pid=pid_b)
            # Project A is still running while Project B finished!
            self.assertEqual(self._state(self.pid)["status"], "running")
            self.assertFalse(any(f.get("event") == "run_finished" for f in sse_a.frames))
            self.assertTrue(any(f.get("event") == "run_finished" and f["json"]["status"] == "done" for f in sse_b.frames))
        finally:
            http_req(self.port, "POST", f"/api/p/{self.pid}/stop", token=self.token, body={})
            self._wait_status("stopped", pid=self.pid)
            sse_a.stop()
            sse_b.stop()

    def test_ac_w11_next_banner_states_and_single_primary_button(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        # Lightweight DOM harness in Node checking renderNextBanner() for all 8 statuses + stage_switch
        js = r"""
const { getEl } = require('./tests/ui_harness.js');
const cases = [
  {status: 'idle'},
  {status: 'running', queued_notes: ['n1']},
  {status: 'waiting', waiting: {desc: 'd', to: 'verifier', round: 1, stage_switch: false}},
  {status: 'waiting', stage: 2, waiting: {desc: 'sw', to: 'both', round: 1, stage_switch: true,
    prev_stage: {stage:1, title:'S1', rounds:2, report:'P1-R02-verifier.md'}}},
  {status: 'blocked', blocked_role: 'implementer', blocked_tail: 'reason'},
  {status: 'stopped', stage: 1, round: 1, pending: {role: 'verifier'}},
  {status: 'max_rounds', stage: 1, max_rounds: 2},
  {status: 'error', last_error: {role: 'implementer', message: 'boom'}, error_log_tail: 'err'},
  {status: 'done', round: 2, usage: {}, stage_log: []},
];
for (const c of cases) {
  window.Duet._testRenderBanner(c);
  const b = getEl('next-banner');
  if (b.getAttribute('data-status') !== c.status) throw new Error('status mismatch ' + c.status);
  if (b.countPrimary() !== 1) throw new Error('primary count != 1 for ' + JSON.stringify(c) + ': ' + b.countPrimary());
}
console.log('BANNER_MATRIX_OK');
"""
        r = subprocess.run([node, "-e", js], cwd=ROOT, capture_output=True, text=True, check=True)
        self.assertIn("BANNER_MATRIX_OK", r.stdout)

    def test_ac_w12_git_change_tracking_and_non_interference(self):
        dp.git_init_repo(self.wd)
        # Create a stash entry AND a staged file to verify neither is modified
        (self.wd / "stash_file.txt").write_text("stashed\n", encoding="utf-8")
        subprocess.run(["git", "add", "stash_file.txt"], cwd=self.wd, check=True)
        subprocess.run(
            ["git", "-c", "user.name=duet", "-c", "user.email=duet@local", "stash", "push", "-q"], cwd=self.wd, check=True
        )
        (self.wd / "staged_keep.txt").write_text("keep staged\n", encoding="utf-8")
        subprocess.run(["git", "add", "staged_keep.txt"], cwd=self.wd, check=True)

        branch_before = subprocess.run(["git", "branch", "--show-current"], cwd=self.wd, capture_output=True, text=True).stdout
        staged_before = subprocess.run(
            ["git", "diff", "--cached", "--name-only"], cwd=self.wd, capture_output=True, text=True
        ).stdout
        stash_before = subprocess.run(["git", "stash", "list"], cwd=self.wd, capture_output=True, text=True).stdout

        sc = self.wd / "write_two.json"
        sc.write_text(
            json.dumps(
                {
                    "claude": [
                        {
                            "text": "wrote 2 files\nSTATUS: READY",
                            "sleep": 0.02,
                            "write": {"src/a.py": "print('a')\n", "src/b.py": "print('b')\n"},
                        }
                    ],
                    "codex": [{"text": "TESTS: READY", "sleep": 0.02}, {"text": "VERDICT: PASS", "sleep": 0.02}],
                }
            ),
            encoding="utf-8",
        )
        os.environ["DUET_FAKE_SCRIPT"] = str(sc)

        http_req(self.port, "POST", f"/api/p/{self.pid}/run", token=self.token, body={"plan": "PLAN.md"})
        self._wait_status("done")

        evs = duet.read_events(self.wd / ".duet")
        impl_ev = next(e for e in evs if e["type"] == "turn_finished" and e["label"] == "R01-implementer")
        ch_paths = {c["path"] for c in impl_ev.get("changes") or []}
        self.assertIn("src/a.py", ch_paths)
        self.assertIn("src/b.py", ch_paths)

        code, _, raw = http_req(self.port, "GET", f"/api/p/{self.pid}/diff?label=R01-implementer&path=src/a.py", token=self.token)
        self.assertEqual(code, 200)
        self.assertIn("+print('a')", json.loads(raw)["diff"])

        # Branch, staging area, stash list completely untouched!
        self.assertEqual(
            subprocess.run(["git", "branch", "--show-current"], cwd=self.wd, capture_output=True, text=True).stdout, branch_before
        )
        self.assertEqual(
            subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=self.wd, capture_output=True, text=True).stdout,
            staged_before,
        )
        self.assertEqual(
            subprocess.run(["git", "stash", "list"], cwd=self.wd, capture_output=True, text=True).stdout, stash_before
        )

    def test_ac_w13_archive_and_history_readonly_replay(self):
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_pass.json")
        http_req(self.port, "POST", f"/api/p/{self.pid}/run", token=self.token, body={"plan": "PLAN.md"})
        self._wait_status("done")
        pre_turns = [e for e in duet.read_events(self.wd / ".duet") if e["type"] == "turn_finished"]
        self.assertEqual(len(pre_turns), 3)

        self.assertEqual(http_req(self.port, "POST", f"/api/p/{self.pid}/reset", token=self.token, body={})[0], 200)
        code, _, raw = http_req(self.port, "GET", f"/api/p/{self.pid}/history", token=self.token)
        self.assertEqual(code, 200)
        items = json.loads(raw)["items"]
        self.assertEqual(len(items), 1)
        hid = items[0]["id"]

        hst = json.loads(http_req(self.port, "GET", f"/api/p/{self.pid}/history/{hid}/state", token=self.token)[2])
        self.assertEqual(hst["status"], "done")
        hevs = json.loads(http_req(self.port, "GET", f"/api/p/{self.pid}/history/{hid}/events", token=self.token)[2])["events"]
        self.assertEqual(len([e for e in hevs if e["type"] == "turn_finished"]), len(pre_turns))
        hfile = json.loads(
            http_req(self.port, "GET", f"/api/p/{self.pid}/history/{hid}/file?name=R01-verifier.md", token=self.token)[2]
        )
        self.assertIn("VERDICT: PASS", hfile["text"])

    def test_ac_w14_config_update_validation_and_effect(self):
        for bad in ({"turn_timeout_sec": 0}, {"turn_timeout_sec": "abc"}, {"max_rounds": -1}, {"tests_dir": "../oops"}):
            code, _, _ = http_req(self.port, "PUT", f"/api/p/{self.pid}/config", token=self.token, body=bad)
            self.assertEqual(code, 400, bad)

        code, _, raw = http_req(self.port, "PUT", f"/api/p/{self.pid}/config", token=self.token, body={"turn_timeout_sec": 120})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["turn_timeout_sec"], 120)
        disk_cfg = json.loads((self.wd / ".duet" / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(disk_cfg["turn_timeout_sec"], 120)

        # Next run picks up 120s timeout
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_slow.json")
        http_req(self.port, "POST", f"/api/p/{self.pid}/run", token=self.token, body={"plan": "PLAN.md"})
        self._wait_status("running")
        self.assertEqual(self.srv.controller._team.agents["implementer"].timeout, 120)
        # Also test P2 queued note withdrawal (DELETE /notes/<idx>)
        self.assertEqual(
            http_req(self.port, "POST", f"/api/p/{self.pid}/note", token=self.token, body={"text": "tmp-note"})[0], 200
        )
        self.assertEqual(self._state()["queued_notes"], ["tmp-note"])
        self.assertEqual(http_req(self.port, "DELETE", f"/api/p/{self.pid}/notes/0", token=self.token)[0], 200)
        self.assertEqual(self._state()["queued_notes"], [])
        http_req(self.port, "POST", f"/api/p/{self.pid}/stop", token=self.token, body={})
        self._wait_status("stopped")

    def test_ac_w15_saved_check_commands_only_and_isolated(self):
        code, _, _ = http_req(
            self.port,
            "PUT",
            f"/api/p/{self.pid}/config",
            token=self.token,
            body={"checks": [{"name": "smoke", "command": f"{sys.executable} -c \"print('HUMAN_CHECK_OK_99')\"", "cwd": "."}]},
        )
        self.assertEqual(code, 200)
        # Arbitrary command string -> 400
        self.assertEqual(
            http_req(self.port, "POST", f"/api/p/{self.pid}/checks/smoke/run", token=self.token, body={"command": "echo nope"})[
                0
            ],
            400,
        )
        # Unknown check -> 400
        self.assertEqual(http_req(self.port, "POST", f"/api/p/{self.pid}/checks/missing/run", token=self.token, body={})[0], 400)

        sse = SSECollector(self.port, self.token, path=project_events_path(self.pid)).start()
        try:
            self.assertEqual(
                http_req(self.port, "POST", f"/api/p/{self.pid}/checks/smoke/run", token=self.token, body={})[0], 202
            )
            fin = sse.wait_for(lambda f: f.get("event") == "check_finished")
            self.assertEqual(fin["json"]["exit_code"], 0)
            self.assertIn("HUMAN_CHECK_OK_99", fin["json"]["output"])
        finally:
            sse.stop()

        # Run a task afterwards and ensure check output never enters any .in.md
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_pass.json")
        http_req(self.port, "POST", f"/api/p/{self.pid}/run", token=self.token, body={"plan": "PLAN.md"})
        self._wait_status("done")
        for p in (self.wd / ".duet" / "rounds").glob("*.in.md"):
            self.assertNotIn("HUMAN_CHECK_OK_99", p.read_text(encoding="utf-8"))

    def test_ac_w16_prompts_edit_reset_and_isolation(self):
        code, _, raw = http_req(self.port, "GET", f"/api/p/{self.pid}/prompts", token=self.token)
        self.assertEqual(code, 200)
        self.assertEqual(len(json.loads(raw)["prompts"]), 6)

        # Edit to_verifier.md and run
        custom = "CUSTOM_PROMPT_TAG_555\n{{where}}\n{{report}}\n{{notes}}\n请验证。"
        code, _, raw = http_req(
            self.port, "PUT", f"/api/p/{self.pid}/prompts/to_verifier.md", token=self.token, body={"text": custom}
        )
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(raw)["custom"])

        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_pass.json")
        http_req(self.port, "POST", f"/api/p/{self.pid}/run", token=self.token, body={"plan": "PLAN.md"})
        self._wait_status("done")
        r01_impl_before = (self.wd / ".duet" / "rounds" / "R01-implementer.in.md").read_bytes()
        r01_ver = (self.wd / ".duet" / "rounds" / "R01-verifier.in.md").read_text(encoding="utf-8")
        self.assertIn("CUSTOM_PROMPT_TAG_555", r01_ver)

        # Editing implementer.md afterwards does not alter already-sent message
        http_req(self.port, "PUT", f"/api/p/{self.pid}/prompts/implementer.md", token=self.token, body={"text": "CHANGED_LATER"})
        self.assertEqual((self.wd / ".duet" / "rounds" / "R01-implementer.in.md").read_bytes(), r01_impl_before)

        # Restore default
        code, _, raw = http_req(self.port, "DELETE", f"/api/p/{self.pid}/prompts/to_verifier.md", token=self.token)
        self.assertEqual(code, 200)
        self.assertFalse(json.loads(raw)["custom"])
        self.assertNotIn("CUSTOM_PROMPT_TAG_555", json.loads(raw)["text"])

    def test_model_selection_catalog_and_role_env_routing(self):
        # 1. Global settings has NO hardcoded model_options; user additions merge immediately into /api/env
        code, _, raw = http_req(self.port, "GET", "/api/settings", token=self.token)
        self.assertEqual(code, 200)
        s = json.loads(raw)
        self.assertEqual(s["model_options"], {})
        code, _, raw = http_req(
            self.port,
            "PUT",
            "/api/settings",
            token=self.token,
            body={
                "model_options": {"claude": ["deepseek-reasoner", "magpie/deepseek-v3"], "codex": ["gpt-5.4", "deepseek-chat"]}
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw)["model_options"]["claude"], ["deepseek-reasoner", "magpie/deepseek-v3"])

        # /api/env returns dynamic _agents + _all_adapters and merges user extra models immediately
        code, _, raw = http_req(self.port, "GET", f"/api/env?pid={self.pid}", token=self.token)
        self.assertEqual(code, 200)
        env_data = json.loads(raw)
        self.assertIn("_agents", env_data)
        self.assertIn("_all_adapters", env_data)
        self.assertIn("opencode", env_data["_all_adapters"])
        claude_ids = [m["id"] for m in env_data["claude"]["models"]]
        self.assertIn("magpie/deepseek-v3", claude_ids)

        # 2. Per-role env & explicit model passed to CLI subprocess without leaking to .in.md
        env_probe = self.wd / "env_probe.txt"
        wrapper = self.wd / "env-claude.sh"
        wrapper.write_text(
            f"#!/bin/sh\nprintf '%s|%s' \"$MAGPIE_ROUTE\" \"$*\" > '{env_probe}'\nexec '{FAKE_CLAUDE}' \"$@\"\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        code, _, raw = http_req(
            self.port,
            "PUT",
            f"/api/p/{self.pid}/config",
            token=self.token,
            body={
                "implementer": {
                    "cli": "claude",
                    "bin": str(wrapper),
                    "model": "deepseek-chat",
                    "args": [],
                    "env": {"MAGPIE_ROUTE": "deepseek-v3"},
                },
                "verifier": {"cli": "codex", "bin": str(FAKE_CODEX), "model": "deepseek-reasoner", "args": []},
            },
        )
        self.assertEqual(code, 200, raw)
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_pass.json")
        # Override implementer model explicitly via impl_model in /run
        code, _, _ = http_req(
            self.port,
            "POST",
            f"/api/p/{self.pid}/run",
            token=self.token,
            body={
                "plan": "PLAN.md",
                "impl": "claude",
                "impl_model": "magpie/deepseek-v3",
                "verify": "codex",
                "verify_model": "deepseek-reasoner",
            },
        )
        self.assertEqual(code, 202)
        st = self._wait_status("done")
        self.assertEqual(st["agents"]["implementer"]["model"], "magpie/deepseek-v3")
        self.assertEqual(st["agents"]["verifier"]["model"], "deepseek-reasoner")
        probed = env_probe.read_text(encoding="utf-8")
        self.assertTrue(probed.startswith("deepseek-v3|"))
        self.assertIn("--model magpie/deepseek-v3", probed)
        # Model recorded in recent_models, env never leaked to .in.md
        s2 = json.loads(http_req(self.port, "GET", "/api/settings", token=self.token)[2])
        self.assertIn("magpie/deepseek-v3", s2["recent_models"]["claude"])
        for p in (self.wd / ".duet" / "rounds").glob("*.in.md"):
            self.assertNotIn("MAGPIE_ROUTE", p.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
