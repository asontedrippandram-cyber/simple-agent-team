from __future__ import annotations

import html.parser
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UI_HTML = ROOT / "ui" / "index.html"
for p in (ROOT, ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import duet  # noqa: E402
import duet_server  # noqa: E402
from duet_testutil import (  # noqa: E402
    DUET_PY,
    FAKES,
    ISOLATED_DUET_HOME,
    MULTI_STAGE_PLAN,
    SSECollector,
    fake_script,
    http_req,
    init_fake_project,
    poll_status,
    run_cli,
)


class EngineAcceptanceTest(unittest.TestCase):
    def test_ac_e1_cli_regression(self):
        # 1. fail_then_pass flow + status + say + reset
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            env = init_fake_project(wd, FAKES / "scenario_fail_then_pass.json")
            r = run_cli(wd, env, "run", "PLAN.md")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            st = json.loads((wd / ".duet" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(st["status"], "done")
            self.assertEqual(st["round"], 2)

            r_st = run_cli(wd, env, "status")
            self.assertEqual(r_st.returncode, 0)
            self.assertIn("claude --resume", r_st.stdout)
            self.assertIn("codex resume", r_st.stdout)

            r_say = run_cli(wd, env, "say", "verifier", "补充说明一下")
            self.assertEqual(r_say.returncode, 0)

            r_rst = run_cli(wd, env, "reset")
            self.assertEqual(r_rst.returncode, 0)
            self.assertFalse((wd / ".duet" / "state.json").exists())
            self.assertFalse((wd / ".duet" / "events.jsonl").exists())

        # 2. max_rounds exit code 2, then resume with --rounds 3 -> exit 0
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            env = init_fake_project(wd, FAKES / "scenario_fail_then_pass.json")
            r1 = run_cli(wd, env, "run", "PLAN.md", "--rounds", "1")
            self.assertEqual(r1.returncode, 2, r1.stdout + r1.stderr)
            r2 = run_cli(wd, env, "run", "--rounds", "3")
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)

        # 3. blocked exit code 3, then resume with --note -> exit 0
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            env = init_fake_project(wd, FAKES / "scenario_blocked.json")
            r1 = run_cli(wd, env, "run", "PLAN.md")
            self.assertEqual(r1.returncode, 3, r1.stdout + r1.stderr)
            r2 = run_cli(wd, env, "run", "--note", "统一使用 UTC")
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            in_md = (wd / ".duet" / "rounds" / "R01-implementer-human.in.md").read_text(encoding="utf-8")
            self.assertTrue(in_md.startswith("【人类回复】\n统一使用 UTC"))

        # 4. error exit code 1
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            bad_script = wd / "err.json"
            bad_script.write_text(
                json.dumps(
                    {
                        "claude": [{"text": "", "exit": 1, "stderr": "boom"}],
                        "codex": [{"text": "TESTS: READY"}],
                    }
                ),
                encoding="utf-8",
            )
            env = init_fake_project(wd, bad_script)
            r = run_cli(wd, env, "run", "PLAN.md")
            self.assertEqual(r.returncode, 1)
            st = json.loads((wd / ".duet" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(st["status"], "error")

    def test_ac_e2_events_jsonl(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            env = init_fake_project(wd, FAKES / "scenario_fail_then_pass.json")
            r = run_cli(wd, env, "run", "PLAN.md")
            self.assertEqual(r.returncode, 0)
            evs1 = duet.read_events(wd / ".duet")
            seqs1 = [e["seq"] for e in evs1]
            self.assertEqual(seqs1, list(range(1, len(evs1) + 1)))
            started = [e["label"] for e in evs1 if e["type"] == "turn_started"]
            finished = [e["label"] for e in evs1 if e["type"] == "turn_finished"]
            self.assertEqual(sorted(started), sorted(finished))
            self.assertEqual(len(started), 5)  # R00, R01-impl, R01-ver, R02-impl, R02-ver

            # Second process continues seq monotonically
            r2 = run_cli(wd, env, "say", "verifier", "check")
            self.assertEqual(r2.returncode, 0)
            evs2 = duet.read_events(wd / ".duet")
            self.assertEqual([e["seq"] for e in evs2], list(range(1, len(evs2) + 1)))
            self.assertGreater(len(evs2), len(evs1))

            # Reset archives events.jsonl and starts next run at seq 1
            self.assertEqual(run_cli(wd, env, "reset").returncode, 0)
            self.assertFalse((wd / ".duet" / "events.jsonl").exists())
            arch = list((wd / ".duet" / "archive").glob("*/events.jsonl"))
            self.assertEqual(len(arch), 1)
            # Reset fake counter and run again
            for p in (wd / ".duet-fake").glob("*"):
                p.unlink()
            self.assertEqual(run_cli(wd, env, "run", "PLAN.md").returncode, 0)
            evs3 = duet.read_events(wd / ".duet")
            self.assertEqual(evs3[0]["seq"], 1)

    def test_ac_e3_message_invariance_cli_vs_gui(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            script = FAKES / "scenario_fail_then_pass.json"
            env = init_fake_project(wd, script)
            self.assertEqual(run_cli(wd, env, "run", "PLAN.md").returncode, 0)
            cli_ins = {p.name: p.read_bytes() for p in sorted((wd / ".duet" / "rounds").glob("*.in.md"))}
            self.assertGreaterEqual(len(cli_ins), 5)

            # Wipe runtime artifacts & fake state, run exact same path via GUI API
            duet.archive(wd / ".duet", quiet=True)
            for p in (wd / ".duet-fake").glob("*"):
                p.unlink()

            old = {}
            for k in ("DUET_FAKE_SCRIPT", "DUET_FAKE_STATE"):
                old[k] = os.environ.get(k)
                os.environ[k] = env[k]
            srv = duet_server.create_server(wd, host="127.0.0.1", port=0)
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                code, _, _ = http_req(srv.actual_port, "POST", "/api/run", token=srv.token, body={"plan": "PLAN.md"})
                self.assertEqual(code, 202)
                poll_status(lambda: json.loads(http_req(srv.actual_port, "GET", "/api/state", token=srv.token)[2]), "done")
                gui_ins = {p.name: p.read_bytes() for p in sorted((wd / ".duet" / "rounds").glob("*.in.md"))}
                self.assertEqual(set(cli_ins.keys()), set(gui_ins.keys()))
                for name in cli_ins:
                    self.assertEqual(cli_ins[name], gui_ins[name], f"Mismatch in {name}")
                    text = gui_ins[name].decode("utf-8")
                    self.assertNotIn("http://", text)
                    self.assertNotIn("X-Duet-Token", text)
                    self.assertNotRegex(text, r"\b20\d{2}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\b")
            finally:
                srv.shutdown()
                srv.controller.shutdown()
                srv.server_close()
                th.join(timeout=2)
                for k, v in old.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_ac_e5_in_md_equals_cli_stdin(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            env = init_fake_project(wd, FAKES / "scenario_pass.json")
            self.assertEqual(run_cli(wd, env, "run", "PLAN.md").returncode, 0)
            rounds = wd / ".duet" / "rounds"
            fstate = wd / ".duet-fake"
            self.assertEqual(
                (rounds / "R01-implementer.in.md").read_text(encoding="utf-8"),
                (fstate / "claude-0.prompt.txt").read_text(encoding="utf-8"),
            )
            self.assertEqual(
                (rounds / "R00-verifier-tests.in.md").read_text(encoding="utf-8"),
                (fstate / "codex-0.prompt.txt").read_text(encoding="utf-8"),
            )
            self.assertEqual(
                (rounds / "R01-verifier.in.md").read_text(encoding="utf-8"),
                (fstate / "codex-1.prompt.txt").read_text(encoding="utf-8"),
            )

    def test_ac_e6_multi_stage_cli(self):
        # 1. Full 3-stage run via CLI
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            env = init_fake_project(wd, FAKES / "scenario_stages.json", plan_text=MULTI_STAGE_PLAN)
            r = run_cli(wd, env, "run", "PLAN.md")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            st = json.loads((wd / ".duet" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(st["status"], "done")
            self.assertEqual(len(st["stages"]), 3)
            self.assertEqual(len(st["stage_log"]), 3)
            self.assertEqual([x["rounds"] for x in st["stage_log"]], [2, 1, 2])

            rounds = wd / ".duet" / "rounds"
            files = {p.name for p in rounds.glob("*.md")}
            for expected in (
                "P1-R00-verifier-tests.md",
                "P1-R01-implementer.md",
                "P1-R01-verifier.md",
                "P1-R02-implementer.md",
                "P1-R02-verifier.md",
                "P2-R00-verifier-tests.md",
                "P2-R01-implementer.md",
                "P2-R01-verifier.md",
                "P3-R00-verifier-tests.md",
                "P3-R01-implementer.md",
                "P3-R02-verifier.md",
            ):
                self.assertIn(expected, files)

            # Check stage 2 startup message contains stage 2 body, NOT full plan, and zero leftover {{
            p2_in = (rounds / "P2-R01-implementer.in.md").read_text(encoding="utf-8")
            self.assertIn("UNIQUE_STAGE2_BODY_222", p2_in)
            self.assertNotIn("UNIQUE_OVERVIEW_MARKER_000", p2_in)
            self.assertNotIn("UNIQUE_STAGE1_BODY_111", p2_in)
            self.assertNotIn("UNIQUE_STAGE3_BODY_333", p2_in)
            self.assertNotIn("UNIQUE_OUT_OF_SCOPE_999", p2_in)
            for p in rounds.glob("*.in.md"):
                self.assertNotIn("{{", p.read_text(encoding="utf-8"), p.name)

            # Session ID reused across stages (raw logs show --resume / exec resume with stage 1 sid)
            raw_impl = (wd / ".duet" / "raw" / "implementer.jsonl").read_text(encoding="utf-8")
            sid = st["sessions"]["implementer"]
            self.assertIn(f"--session-id {sid}", raw_impl)
            self.assertIn(f"--resume {sid}", raw_impl)
            raw_ver = (wd / ".duet" / "raw" / "verifier.jsonl").read_text(encoding="utf-8")
            vsid = st["sessions"]["verifier"]
            self.assertIn("exec resume", raw_ver)
            self.assertIn(vsid, raw_ver)

            # Gate check in events.jsonl: no stage k+1 turn_started before stage_passed(k)
            evs = duet.read_events(wd / ".duet")
            passed_seq = {e["stage"]: e["seq"] for e in evs if e["type"] == "stage_passed"}
            for e in evs:
                if e["type"] == "turn_started" and e["stage"] > 1:
                    self.assertGreater(e["seq"], passed_seq[e["stage"] - 1])

            # status shows stages
            r_st = run_cli(wd, env, "status")
            self.assertEqual(r_st.returncode, 0)
            self.assertIn("阶段 3/3", r_st.stdout)

        # 2. --rounds 1 stops in stage 1 (exit 2), --rounds 3 resumes from stage 1 and completes all 3 stages
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            env = init_fake_project(wd, FAKES / "scenario_stages.json", plan_text=MULTI_STAGE_PLAN)
            r1 = run_cli(wd, env, "run", "PLAN.md", "--rounds", "1")
            self.assertEqual(r1.returncode, 2, r1.stdout + r1.stderr)
            st1 = json.loads((wd / ".duet" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(st1["status"], "max_rounds")
            self.assertEqual(st1["stage"], 1)
            self.assertEqual(st1["stage_log"], [])
            self.assertFalse(any((wd / ".duet" / "rounds").glob("P2-*")))

            r2 = run_cli(wd, env, "run", "--rounds", "3")
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            st2 = json.loads((wd / ".duet" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(st2["status"], "done")
            self.assertEqual(len(st2["stage_log"]), 3)

        # 3. Single-stage plan has no P-prefix and no leftover {{
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            env = init_fake_project(wd, FAKES / "scenario_pass.json")
            self.assertEqual(run_cli(wd, env, "run", "PLAN.md").returncode, 0)
            rounds = wd / ".duet" / "rounds"
            self.assertFalse(any(rounds.glob("P*-*")))
            for p in rounds.glob("*.in.md"):
                self.assertNotIn("{{", p.read_text(encoding="utf-8"), p.name)


class ServerAndControlAcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.wd = Path(self.td.name)
        self.env = init_fake_project(self.wd, FAKES / "scenario_fail_then_pass.json")
        cm = fake_script(self.env["DUET_FAKE_SCRIPT"], self.env["DUET_FAKE_STATE"])
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        self.srv = duet_server.create_server(self.wd, host="127.0.0.1", port=0)
        self.port = self.srv.actual_port
        self.token = self.srv.token
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()

    def tearDown(self):
        self.srv.controller.shutdown()
        self.srv.shutdown()
        self.srv.server_close()
        self.th.join(timeout=3)
        self.td.cleanup()

    def _state(self) -> dict:
        code, _, raw = http_req(self.port, "GET", "/api/state", token=self.token)
        self.assertEqual(code, 200)
        return json.loads(raw)

    def _wait_status(self, target, timeout=10.0) -> dict:
        return poll_status(self._state, target, timeout=timeout)

    def test_ac_s1_serve_cli_startup(self):
        # 子进程继承隔离的 DUET_HOME：serve 注册的是临时项目，不得写进用户真实的 ~/.duet/projects.json
        self.assertNotIn(str(Path.home() / ".duet"), str(ISOLATED_DUET_HOME))
        proc = subprocess.Popen(
            [sys.executable, str(DUET_PY), "-C", str(self.wd), "serve", "--port", "0", "--no-open"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=os.environ.copy(),
        )
        try:
            line = proc.stdout.readline().strip()
            m = re.search(r"http://127\.0\.0\.1:(\d+)/", line)
            self.assertIsNotNone(m, f"Unexpected serve output: {line!r}")
            port = int(m.group(1))
            code, _, html = http_req(port, "GET", "/")
            self.assertEqual(code, 200)
            self.assertIn('<meta name="duet-token"', html)
            registry = json.loads((ISOLATED_DUET_HOME / "projects.json").read_text(encoding="utf-8"))
            self.assertTrue(any(Path(x["path"]).resolve() == self.wd.resolve() for x in registry), registry)
        finally:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=5)
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()

    def test_ac_s2_state_fields(self):
        st = self._state()
        expected_keys = {
            "workdir",
            "plan",
            "plans",
            "phase",
            "status",
            "stage",
            "stages",
            "stage_log",
            "round",
            "max_rounds",
            "pause_each",
            "pending",
            "waiting",
            "blocked_role",
            "agents",
            "sessions",
            "resume_cmds",
            "usage",
            "rounds_files",
            "running",
            "lock",
            "last_seq",
        }
        self.assertTrue(expected_keys.issubset(st.keys()))
        self.assertEqual(st["status"], "idle")
        self.assertEqual(st["stage"], 1)
        self.assertEqual(st["stages"], [])
        self.assertEqual(st["stage_log"], [])
        self.assertEqual(st["plans"], ["PLAN.md"])
        self.assertIsInstance(st["round"], int)
        self.assertIsInstance(st["max_rounds"], int)
        self.assertIsInstance(st["pause_each"], bool)
        self.assertIsInstance(st["running"], bool)
        self.assertIsInstance(st["last_seq"], int)
        self.assertIn("cli", st["agents"]["implementer"])
        self.assertIn("model", st["agents"]["implementer"])

    def test_ac_s3_and_ac_c1_sse_order_and_fail_then_pass(self):
        sse = SSECollector(self.port, self.token, since=0).start()
        try:
            code, _, _ = http_req(self.port, "POST", "/api/run", token=self.token, body={"plan": "PLAN.md"})
            self.assertEqual(code, 202)
            sse.wait_for(lambda f: f.get("event") == "run_finished")
            st = self._wait_status("done")
            self.assertEqual(st["status"], "done")

            disk_evs = duet.read_events(self.wd / ".duet")
            sse_evs = [f["json"] for f in sse.frames]
            self.assertEqual([(e["seq"], e["type"]) for e in sse_evs], [(e["seq"], e["type"]) for e in disk_evs])
            verdicts = [e["verdict"] for e in sse_evs if e["type"] == "turn_finished" and e.get("verdict")]
            self.assertEqual(verdicts, ["FAIL", "PASS"])
            # Verify SSE frame structure
            for raw in sse.raw_frames:
                self.assertTrue(any(ln.startswith("id: ") for ln in raw))
                self.assertTrue(any(ln.startswith("event: ") for ln in raw))
                self.assertTrue(any(ln.startswith("data: ") for ln in raw))
        finally:
            sse.stop()

    def test_ac_s4_sse_resume_no_dup_no_gap(self):
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_pass.json")
        code, _, _ = http_req(self.port, "POST", "/api/run", token=self.token, body={"plan": "PLAN.md"})
        self.assertEqual(code, 202)
        self._wait_status("done")
        all1 = duet.read_events(self.wd / ".duet")
        mid = len(all1) // 2

        c1 = SSECollector(self.port, self.token, since=mid).start()
        try:
            c1.wait_for(lambda f: f["json"]["seq"] == all1[-1]["seq"])
            seqs1 = [f["json"]["seq"] for f in c1.frames]
            self.assertEqual(seqs1, list(range(mid + 1, all1[-1]["seq"] + 1)))
        finally:
            c1.stop()

        # Reconnect with Last-Event-ID (and since=0 in URL — Last-Event-ID must win!)
        c2 = SSECollector(self.port, self.token, since=0, last_event_id=str(all1[-1]["seq"])).start()
        try:
            time.sleep(0.1)
            code, _, _ = http_req(self.port, "POST", "/api/say", token=self.token, body={"role": "verifier", "text": "hello"})
            self.assertEqual(code, 202)
            c2.wait_for(lambda f: f.get("event") == "turn_finished")
            seqs2 = [f["json"]["seq"] for f in c2.frames]
            self.assertEqual(seqs2[0], all1[-1]["seq"] + 1)
            self.assertEqual(seqs2, list(range(seqs2[0], seqs2[-1] + 1)))
        finally:
            c2.stop()

    def test_ac_s5_security(self):
        # Missing / wrong token
        self.assertEqual(http_req(self.port, "GET", "/api/state")[0], 403)
        self.assertEqual(http_req(self.port, "GET", "/api/state", token="wrong")[0], 403)
        self.assertEqual(http_req(self.port, "GET", "/api/events?token=wrong")[0], 403)
        # Wrong Host
        self.assertEqual(http_req(self.port, "GET", "/api/state", token=self.token, host="evil.com:8765")[0], 403)
        # Wrong Content-Type on POST
        self.assertEqual(
            http_req(self.port, "POST", "/api/reset", token=self.token, body="{}", headers={"Content-Type": "text/plain"})[0], 415
        )
        # Path traversal & invalid filenames on /api/file
        for bad in ("../state.json", "../pending.md", "/etc/passwd", "a/b.md", "foo.json", "foo.md", "", "..md"):
            code, _, _ = http_req(self.port, "GET", f"/api/file?name={bad}", token=self.token)
            self.assertEqual(code, 400, bad)
        # Valid non-existent file (single & multi-stage patterns) -> 404
        self.assertEqual(http_req(self.port, "GET", "/api/file?name=R99-implementer.md", token=self.token)[0], 404)
        self.assertEqual(http_req(self.port, "GET", "/api/file?name=P2-R01-implementer.in.md", token=self.token)[0], 404)

    def test_ac_c2_pause_each_and_continue_note(self):
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_pass.json")
        code, _, _ = http_req(self.port, "POST", "/api/run", token=self.token, body={"plan": "PLAN.md", "pause_each": True})
        self.assertEqual(code, 202)
        st = self._wait_status("waiting")
        self.assertIsNotNone(st["waiting"])
        # Gate 1: bootstrap
        code, _, _ = http_req(self.port, "POST", "/api/continue", token=self.token, body={"note": "X"})
        self.assertEqual(code, 202)
        # Gate 2: handoff to verifier
        self._wait_status("waiting")
        boot_in = (self.wd / ".duet" / "rounds" / "R01-implementer.in.md").read_text(encoding="utf-8")
        self.assertTrue(boot_in.strip().endswith("【人类补充】\nX"))
        code, _, _ = http_req(self.port, "POST", "/api/continue", token=self.token, body={"note": "Y"})
        self.assertEqual(code, 202)
        self._wait_status("done")
        ver_in = (self.wd / ".duet" / "rounds" / "R01-verifier.in.md").read_text(encoding="utf-8")
        self.assertTrue(ver_in.strip().endswith("【人类补充】\nY"))

    def test_ac_c3_and_ac_e4_slow_stop_mutex_and_continue(self):
        # Fast bootstrap, then slow verifier so we can test stopping in loop phase with pending intact
        mixed = self.wd / "slow_verifier.json"
        mixed.write_text(
            json.dumps(
                {
                    "claude": [{"text": "impl\nSTATUS: READY", "sleep": 0.02, "tools": ["Write a.py"]}],
                    "codex": [
                        {"text": "tests\nTESTS: READY", "sleep": 0.02, "tools": ["edit acceptance_tests/t.py"]},
                        {"text": "verdict\nVERDICT: PASS", "sleep": 30, "tools": ["$ sleep 30"]},
                    ],
                }
            ),
            encoding="utf-8",
        )
        os.environ["DUET_FAKE_SCRIPT"] = str(mixed)
        self.env["DUET_FAKE_SCRIPT"] = str(mixed)

        sse = SSECollector(self.port, self.token, since=0).start()
        try:
            code, _, _ = http_req(self.port, "POST", "/api/run", token=self.token, body={"plan": "PLAN.md"})
            self.assertEqual(code, 202)
            # Wait until R01-verifier actually emits its tool (so subprocess + sleep child are running)
            sse.wait_for(lambda f: f.get("event") == "activity" and f["json"].get("label") == "R01-verifier")

            # AC-E4: while GUI is running, second CLI run exits 1 and second POST /api/run returns 409
            r_cli = run_cli(self.wd, self.env, "run")
            self.assertEqual(r_cli.returncode, 1)
            self.assertIn("已有运行实例", r_cli.stdout + r_cli.stderr)
            self.assertEqual(http_req(self.port, "POST", "/api/run", token=self.token, body={"plan": "PLAN.md"})[0], 409)
            # AC-C6 (busy part): /api/say while running -> 409
            self.assertEqual(
                http_req(self.port, "POST", "/api/say", token=self.token, body={"role": "verifier", "text": "busy?"})[0], 409
            )

            # Capture running verifier pgid before stop
            ag = self.srv.controller._team.agents["verifier"]
            with ag._proc_lock:
                pgid = ag.proc.pid if ag.proc else None
            self.assertIsNotNone(pgid)

            pre_in = (self.wd / ".duet" / "rounds" / "R01-verifier.in.md").read_bytes()
            t0 = time.time()
            code, _, _ = http_req(self.port, "POST", "/api/stop", token=self.token, body={})
            self.assertEqual(code, 200)
            st = self._wait_status("stopped", timeout=3.0)
            self.assertLess(time.time() - t0, 3.0)
            self.assertEqual(st["round"], 1)
            self.assertEqual(st["pending"]["role"], "verifier")
            self.assertFalse((self.wd / ".duet" / "rounds" / "R01-verifier.md").exists())
            with self.assertRaises(ProcessLookupError):
                os.killpg(pgid, 0)

            # Now continue with fast verifier step -> resends exact same pending message as R01-verifier-2
            fast = self.wd / "fast_finish.json"
            fast.write_text(
                json.dumps(
                    {
                        "claude": [{"text": "STATUS: READY"}],
                        "codex": [{"text": "### 验证结论\nVERDICT: PASS", "sleep": 0.02}],
                    }
                ),
                encoding="utf-8",
            )
            os.environ["DUET_FAKE_SCRIPT"] = str(fast)
            code, _, _ = http_req(self.port, "POST", "/api/continue", token=self.token, body={})
            self.assertEqual(code, 202)
            st = self._wait_status("done")
            self.assertEqual(st["round"], 1)
            retry_in = (self.wd / ".duet" / "rounds" / "R01-verifier-2.in.md").read_bytes()
            self.assertEqual(pre_in, retry_in)
        finally:
            sse.stop()

    def test_ac_c4_blocked_and_reply(self):
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_blocked.json")
        code, _, _ = http_req(self.port, "POST", "/api/run", token=self.token, body={"plan": "PLAN.md"})
        self.assertEqual(code, 202)
        st = self._wait_status("blocked")
        self.assertEqual(st["blocked_role"], "implementer")
        code, _, _ = http_req(self.port, "POST", "/api/reply", token=self.token, body={"text": "使用 UTC"})
        self.assertEqual(code, 202)
        self._wait_status("done")
        in_md = (self.wd / ".duet" / "rounds" / "R01-implementer-human.in.md").read_text(encoding="utf-8")
        self.assertTrue(in_md.startswith("【人类回复】\n使用 UTC"))

    def test_ac_c5_and_ac_c6_max_rounds_continue_and_idle_say(self):
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_fail_then_pass.json")
        code, _, _ = http_req(self.port, "POST", "/api/run", token=self.token, body={"plan": "PLAN.md", "rounds": 1})
        self.assertEqual(code, 202)
        st = self._wait_status("max_rounds")
        pending_before = json.loads((self.wd / ".duet" / "state.json").read_text(encoding="utf-8"))["pending"]
        self.assertIsNotNone(pending_before)

        # AC-C6: idle say pushes event and does NOT modify pending
        sse = SSECollector(self.port, self.token, since=st["last_seq"]).start()
        try:
            code, _, _ = http_req(
                self.port, "POST", "/api/say", token=self.token, body={"role": "verifier", "text": "详细说说失败原因"}
            )
            self.assertEqual(code, 202)
            ev = sse.wait_for(lambda f: f.get("event") == "turn_finished")
            self.assertIn("-say", ev["json"]["label"])
        finally:
            sse.stop()
        # Wait briefly for say worker to release lock
        deadline = time.time() + 3
        while time.time() < deadline and self._state()["running"]:
            time.sleep(0.05)
        pending_after = json.loads((self.wd / ".duet" / "state.json").read_text(encoding="utf-8"))["pending"]
        self.assertEqual(pending_before, pending_after)

        # AC-C5: continue with rounds=3 finishes as done
        code, _, _ = http_req(self.port, "POST", "/api/continue", token=self.token, body={"rounds": 3})
        self.assertEqual(code, 202)
        st = self._wait_status("done")
        self.assertEqual(st["status"], "done")

    def test_ac_c7_multi_stage_gui_api(self):
        (self.wd / "PLAN.md").write_text(MULTI_STAGE_PLAN, encoding="utf-8")
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_stages.json")

        # Part 1: rounds=1 fails in stage 1 -> max_rounds with stage == 1
        sse = SSECollector(self.port, self.token, since=0).start()
        try:
            code, _, _ = http_req(self.port, "POST", "/api/run", token=self.token, body={"plan": "PLAN.md", "rounds": 1})
            self.assertEqual(code, 202)
            st1 = self._wait_status("max_rounds")
            self.assertEqual(st1["stage"], 1)
            self.assertEqual(len(st1["stages"]), 3)
            self.assertEqual(st1["stage_log"], [])

            # Part 2: continue with rounds=3 completes all 3 stages
            code, _, _ = http_req(self.port, "POST", "/api/continue", token=self.token, body={"rounds": 3})
            self.assertEqual(code, 202)
            sse.wait_for(lambda f: f.get("event") == "run_finished" and f["json"].get("status") == "done")
            st = self._wait_status("done")
            self.assertEqual(len(st["stage_log"]), 3)
            self.assertTrue(any(f.startswith("P1-") for f in st["rounds_files"]))
            self.assertTrue(any(f.startswith("P2-") for f in st["rounds_files"]))
            self.assertTrue(any(f.startswith("P3-") for f in st["rounds_files"]))

            # Verify event sequence & stage gate invariant
            evs = [f["json"] for f in sse.frames]
            stage_ev_seq = [(e["type"], e.get("stage")) for e in evs if e["type"] in ("stage_started", "stage_passed")]
            self.assertEqual(
                stage_ev_seq,
                [
                    ("stage_started", 1),
                    ("stage_passed", 1),
                    ("stage_started", 2),
                    ("stage_passed", 2),
                    ("stage_started", 3),
                    ("stage_passed", 3),
                ],
            )
            passed_seq = {e["stage"]: e["seq"] for e in evs if e["type"] == "stage_passed"}
            for e in evs:
                if e["type"] == "turn_started" and e["stage"] > 1:
                    self.assertGreater(e["seq"], passed_seq[e["stage"] - 1])

            # /api/file works for P2- prefixed files
            code, _, raw = http_req(self.port, "GET", "/api/file?name=P2-R01-implementer.in.md", token=self.token)
            self.assertEqual(code, 200)
            self.assertIn("UNIQUE_STAGE2_BODY_222", json.loads(raw)["text"])
        finally:
            sse.stop()


class UIStaticAcceptanceTest(unittest.TestCase):
    def _all_ui_text(self) -> str:
        parts = [UI_HTML.read_text(encoding="utf-8")]
        for js in sorted((ROOT / "ui").glob("*.js")):
            parts.append(js.read_text(encoding="utf-8"))
        return "\n".join(parts)

    def test_ac_u1_no_external_urls(self):
        all_txt = self._all_ui_text()
        self.assertNotIn("http://", all_txt)
        self.assertNotIn("https://", all_txt)

    def test_ac_u2_required_ids(self):
        class IdParser(html.parser.HTMLParser):
            def __init__(self):
                super().__init__()
                self.attrs = {}

            def handle_starttag(self, tag, attrs):
                d = dict(attrs)
                if "id" in d:
                    self.attrs[d["id"]] = d

        p = IdParser()
        p.feed(UI_HTML.read_text(encoding="utf-8"))
        required = [
            "status",
            "round",
            "stages",
            "next-banner",
            "btn-start",
            "btn-continue",
            "btn-pause",
            "btn-stop",
            "btn-reset",
            "btn-takeover",
            "timeline",
            "live-implementer",
            "live-verifier",
            "composer",
            "composer-send",
            "drawer",
            "start-dialog",
        ]
        for rid in required:
            self.assertIn(rid, p.attrs, f"Missing id={rid}")
        self.assertIn("data-status", p.attrs["status"])
        self.assertIn("data-mode", p.attrs["composer"])

    def test_ac_u9_stages_bar_static_check(self):
        all_txt = self._all_ui_text()
        self.assertIn('id="stages"', UI_HTML.read_text(encoding="utf-8"))
        self.assertIn('"data-stage"', all_txt)
        self.assertIn('"data-state"', all_txt)
        for st_val in ('"passed"', '"current"', '"todo"'):
            self.assertIn(st_val, all_txt)

    def test_ac_u7_xss_escaping_static_check(self):
        all_txt = self._all_ui_text()
        inner_uses = re.findall(r"\.innerHTML\s*=\s*([^\n;]+)", all_txt)
        self.assertEqual(len(inner_uses), 1, f"Unexpected innerHTML assignments: {inner_uses}")
        self.assertIn("renderMarkdown(", inner_uses[0])
        m = re.search(r"function renderMarkdown\([^)]*\)\s*\{([^}]+)", UI_HTML.read_text(encoding="utf-8"))
        self.assertIsNotNone(m)
        first_stmt = m.group(1).strip().splitlines()[0]
        self.assertIn("escapeHtml(", first_stmt)


if __name__ == "__main__":
    unittest.main()
