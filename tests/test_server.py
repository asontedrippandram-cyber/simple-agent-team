from __future__ import annotations

import json
import os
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

import duet_server  # noqa: E402
from duet_testutil import FAKES, SSECollector, fake_script, http_req, init_fake_project, poll_status  # noqa: E402

req = http_req


class WebInteractionTest(unittest.TestCase):
    def test_gate_and_pre_signal_race_free(self):
        ia = duet_server.WebInteraction()
        # Pre-signaling before gate() is called must not lose the signal
        self.assertTrue(ia.resume_gate("extra"))
        self.assertFalse(ia.resume_gate("dup"))
        self.assertEqual(ia.gate("desc", "verifier", 1), "extra")

    def test_blocked_and_cancel(self):
        ia = duet_server.WebInteraction()
        res = []
        th = threading.Thread(target=lambda: res.append(ia.blocked("implementer")), daemon=True)
        th.start()
        time.sleep(0.05)
        ia.cancel()
        th.join(timeout=2)
        self.assertEqual(res, [None])


class ServerUnitTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.wd = Path(self.td.name)
        cm = fake_script(FAKES / "scenario_fail_then_pass.json", self.wd / ".duet-fake")
        cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        init_fake_project(self.wd, FAKES / "scenario_fail_then_pass.json", plan_text="# Plan\nDo X.\n")

        self.server = duet_server.create_server(self.wd, host="127.0.0.1", port=0)
        self.port = self.server.actual_port
        self.token = self.server.token
        self.th = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.th.start()

    def tearDown(self):
        self.server.controller.shutdown()
        self.server.shutdown()
        self.server.server_close()
        self.th.join(timeout=2)
        self.td.cleanup()

    def _state(self) -> dict:
        code, _, raw = req(self.port, "GET", "/api/state", token=self.token)
        self.assertEqual(code, 200)
        return json.loads(raw)

    def _wait_status(self, expected, timeout=10.0):
        return poll_status(self._state, expected, timeout=timeout)

    def test_idle_conflicts_and_bad_requests(self):
        # Missing plan
        code, _, _ = req(self.port, "POST", "/api/run", token=self.token, body={})
        self.assertEqual(code, 400)
        # Nonexistent plan
        code, _, _ = req(self.port, "POST", "/api/run", token=self.token, body={"plan": "NOPE.md"})
        self.assertEqual(code, 400)
        # Conflicts when idle
        for ep, body in (
            ("/api/continue", {}),
            ("/api/pause", {}),
            ("/api/stop", {}),
            ("/api/note", {"text": "hi"}),
            ("/api/reply", {"text": "hi"}),
        ):
            code, _, _ = req(self.port, "POST", ep, token=self.token, body=body)
            self.assertEqual(code, 409, ep)
        # Bad say (no session / bad role)
        code, _, _ = req(self.port, "POST", "/api/say", token=self.token, body={"role": "unknown", "text": "hi"})
        self.assertEqual(code, 400)
        code, _, _ = req(self.port, "POST", "/api/say", token=self.token, body={"role": "verifier", "text": "hi"})
        self.assertEqual(code, 400)
        # Bad Origin
        code, _, _ = req(self.port, "POST", "/api/reset", token=self.token, body={}, headers={"Origin": "http://evil.example"})
        self.assertEqual(code, 403)
        # Bad JSON
        code, _, _ = req(
            self.port, "POST", "/api/reset", token=self.token, body="{bad", headers={"Content-Type": "application/json"}
        )
        self.assertEqual(code, 400)

    def test_live_monitor_samples_only_active_processes_without_persisting_heartbeats(self):
        script = self.wd / "long-turn.json"
        script.write_text(json.dumps({
            "claude": [{"sleep": 30, "tools": ["Read main.py"]}],
            "codex": [{"sleep": 30, "tools": ["$ run_tests"]}],
        }))
        os.environ["DUET_FAKE_SCRIPT"] = str(script)
        stream = SSECollector(self.port, self.token, monitor=True).start()
        self.addCleanup(stream.stop)
        idle = stream.wait_for(lambda f: f["event"] == "runtime")
        self.assertNotIn("id", idle)
        self.assertEqual(idle["json"]["processes"], {})
        self.assertEqual(req(self.port, "POST", "/api/run", token=self.token, body={"plan": "PLAN.md"})[0], 202)
        event = stream.wait_for(lambda f: f["event"] == "activity" and f["json"]["tool"] == "exit 0")
        self.assertEqual(event["json"]["detail"], "run_tests")
        live = stream.wait_for(lambda f: f["event"] == "runtime" and len(f["json"]["processes"]) == 2
                               and all(p["lines"] for p in f["json"]["processes"].values()))
        self.assertNotIn("id", live)
        self.assertTrue(live["json"]["managed"])
        for record in live["json"]["processes"].values():
            self.assertEqual(set(record), {"pid", "started_at", "output_at", "lines", "timeout", "streaming"})
            self.assertGreater(record["pid"], 0)
            self.assertGreaterEqual(record["output_at"], record["started_at"])
            self.assertIsInstance(record["streaming"], bool)
        self.assertEqual(req(self.port, "POST", "/api/stop", token=self.token, body={})[0], 200)
        self._wait_status("stopped")
        stream.wait_for(lambda f: f["event"] == "runtime" and f["json"]["ts"] > live["json"]["ts"]
                        and not f["json"]["processes"])
        saved = [json.loads(line) for line in (self.wd / ".duet/events.jsonl").read_text().splitlines()]
        self.assertFalse(any(ev["type"] == "runtime" for ev in saved))
        self.assertEqual([ev["seq"] for ev in saved], list(range(1, len(saved) + 1)))

    def test_one_shot_pause_and_note_and_reset(self):
        # Slow first step slightly so pause can land during bootstrap
        script = self.wd / "pause_script.json"
        script.write_text(
            json.dumps(
                {
                    "claude": [{"text": "impl\nSTATUS: READY", "sleep": 0.4, "tools": ["Write a.py"]}],
                    "codex": [
                        {"text": "tests\nTESTS: READY", "sleep": 0.4, "tools": ["edit acceptance_tests/t.py"]},
                        {"text": "ok\nVERDICT: PASS", "sleep": 0.05},
                    ],
                }
            ),
            encoding="utf-8",
        )
        os.environ["DUET_FAKE_SCRIPT"] = str(script)

        code, _, _ = req(self.port, "POST", "/api/run", token=self.token, body={"plan": "PLAN.md"})
        self.assertEqual(code, 202)
        self._wait_status("running")
        code, _, _ = req(self.port, "POST", "/api/pause", token=self.token, body={})
        self.assertEqual(code, 200)
        st = self._wait_status("waiting")
        self.assertEqual(st["waiting"]["to"], "verifier")

        code, _, _ = req(self.port, "POST", "/api/note", token=self.token, body={"text": "note-from-api"})
        self.assertEqual(code, 200)
        code, _, _ = req(self.port, "POST", "/api/continue", token=self.token, body={})
        self.assertEqual(code, 202)
        st = self._wait_status("done")
        self.assertEqual(st["status"], "done")
        sent = (self.wd / ".duet" / "rounds" / "R01-verifier.in.md").read_text(encoding="utf-8")
        self.assertIn("【人类补充】\nnote-from-api", sent)

        # Continue when done -> 409
        code, _, _ = req(self.port, "POST", "/api/continue", token=self.token, body={})
        self.assertEqual(code, 409)
        # Reset works when idle/done
        code, _, _ = req(self.port, "POST", "/api/reset", token=self.token, body={})
        self.assertEqual(code, 200)
        st = self._wait_status("idle")
        self.assertEqual(st["last_seq"], 0)


if __name__ == "__main__":
    unittest.main()
