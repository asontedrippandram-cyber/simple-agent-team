from __future__ import annotations

import json
import os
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
from duet_testutil import FAKE_CLAUDE, FAKE_CODEX, FAKES, fake_script  # noqa: E402


class FakeAgentTest(unittest.TestCase):
    def test_fake_claude_and_codex_protocol(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            script = tmp / "script.json"
            script.write_text(
                json.dumps(
                    {
                        "claude": [
                            {
                                "text": "step0\nSTATUS: READY",
                                "tools": ["Write a.py", "Bash pytest"],
                                "write": {"a.py": "x = 1\n"},
                                "usage": {"in": 2000, "cached": 500, "out": 100},
                            },
                            {"text": "step1\nSTATUS: READY", "tools": ["Edit a.py"]},
                        ],
                        "codex": [
                            {"text": "plan\nTESTS: READY", "tools": ["edit acceptance_tests/t.py"]},
                            {
                                "text": "verdict\nVERDICT: PASS",
                                "tools": ["$ pytest"],
                                "usage": {"in": 3000, "cached": 2400, "out": 120},
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["DUET_FAKE_SCRIPT"] = str(script)
            env["DUET_FAKE_STATE"] = str(tmp / "fstate")

            # Claude call 1 & 2 (with --resume)
            p1 = subprocess.run(
                [str(FAKE_CLAUDE), "-p", "--output-format", "stream-json", "--verbose", "--session-id", "sid-1"],
                input="hello claude",
                text=True,
                capture_output=True,
                cwd=tmp,
                env=env,
                check=True,
            )
            evs = [json.loads(ln) for ln in p1.stdout.splitlines() if ln.strip()]
            self.assertEqual(evs[0]["type"], "system")
            self.assertEqual(evs[-1]["type"], "result")
            self.assertEqual(evs[-1]["result"], "step0\nSTATUS: READY")
            self.assertEqual(evs[-1]["session_id"], "sid-1")
            self.assertEqual((tmp / "a.py").read_text(encoding="utf-8"), "x = 1\n")

            p2 = subprocess.run(
                [str(FAKE_CLAUDE), "-p", "--output-format", "stream-json", "--resume", "sid-1"],
                input="second",
                text=True,
                capture_output=True,
                cwd=tmp,
                env=env,
                check=True,
            )
            evs2 = [json.loads(ln) for ln in p2.stdout.splitlines() if ln.strip()]
            self.assertEqual(evs2[-1]["result"], "step1\nSTATUS: READY")
            self.assertEqual(evs2[-1]["session_id"], "sid-1")

            # Codex call 1 & 2 (with -o and resume)
            out1 = tmp / "out1.txt"
            c1 = subprocess.run(
                [str(FAKE_CODEX), "exec", "--json", "-o", str(out1), "-"],
                input="hello codex",
                text=True,
                capture_output=True,
                cwd=tmp,
                env=env,
                check=True,
            )
            cevs = [json.loads(ln) for ln in c1.stdout.splitlines() if ln.strip()]
            tid = cevs[0]["thread_id"]
            self.assertEqual(out1.read_text(encoding="utf-8"), "plan\nTESTS: READY")

            out2 = tmp / "out2.txt"
            c2 = subprocess.run(
                [str(FAKE_CODEX), "exec", "resume", "--json", "-o", str(out2), tid, "-"],
                input="verify now",
                text=True,
                capture_output=True,
                cwd=tmp,
                env=env,
                check=True,
            )
            cevs2 = [json.loads(ln) for ln in c2.stdout.splitlines() if ln.strip()]
            self.assertEqual(cevs2[0]["thread_id"], tid)
            self.assertEqual(out2.read_text(encoding="utf-8"), "verdict\nVERDICT: PASS")


class EventBusAndLockTest(unittest.TestCase):
    def test_event_bus_seq_persists_and_resets(self):
        with tempfile.TemporaryDirectory() as td:
            dd = Path(td) / ".duet"
            seen = []
            b1 = duet.EventBus(dd)
            b1.subscribe(seen.append)
            e1 = b1.emit("warning", message="w1")
            e2 = b1.emit("warning", message="w2")
            self.assertEqual([e1["seq"], e2["seq"]], [1, 2])
            self.assertEqual(len(seen), 2)

            b2 = duet.EventBus(dd)
            e3 = b2.emit("warning", message="w3")
            self.assertEqual(e3["seq"], 3)

            duet.archive(dd, quiet=True)
            b2.reset()
            e4 = b2.emit("warning", message="w4")
            self.assertEqual(e4["seq"], 1)

    def test_run_lock_mutex_and_stale_takeover(self):
        with tempfile.TemporaryDirectory() as td:
            dd = Path(td) / ".duet"
            with duet.RunLock(dd, "cli"):
                info = duet.read_lock(dd)
                self.assertEqual(info["pid"], os.getpid())
                self.assertEqual(info["mode"], "cli")
                with self.assertRaises(duet.LockError):
                    duet.RunLock(dd, "gui").acquire()
            self.assertIsNone(duet.read_lock(dd))

            # Stale lock takeover using a guaranteed dead PID
            dead = subprocess.Popen([sys.executable, "-c", "pass"])
            dead.wait()
            dd.mkdir(parents=True, exist_ok=True)
            (dd / "run.lock").write_text(json.dumps({"pid": dead.pid, "mode": "cli", "started": 1.0}), encoding="utf-8")
            self.assertIsNone(duet.read_lock(dd))
            with duet.RunLock(dd, "gui"):
                self.assertEqual(duet.read_lock(dd)["mode"], "gui")


class AgentCancelTest(unittest.TestCase):
    def test_cancel_kills_process_group(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            dd = tmp / ".duet"
            (dd / "raw").mkdir(parents=True, exist_ok=True)
            with fake_script(FAKES / "scenario_slow.json", tmp / ".duet-fake"):
                ag = duet.Claude("implementer", {"cli": "claude", "bin": str(FAKE_CLAUDE), "args": []}, tmp, dd, 60)
                started = threading.Event()
                pgid_box = []
                exc_box = []

                def on_act(_tool, _detail):
                    with ag._proc_lock:
                        if ag.proc:
                            pgid_box.append(ag.proc.pid)
                    started.set()

                def worker():
                    try:
                        ag.run("prompt", None, on_activity=on_act)
                    except BaseException as e:  # noqa: BLE001
                        exc_box.append(e)

                th = threading.Thread(target=worker, daemon=True)
                th.start()
                self.assertTrue(started.wait(timeout=5), "fake agent did not emit initial tool")
                t0 = time.time()
                ag.cancel()
                th.join(timeout=3)
                elapsed = time.time() - t0
                self.assertFalse(th.is_alive())
                self.assertLess(elapsed, 3.0)
                self.assertEqual(len(exc_box), 1)
                self.assertIsInstance(exc_box[0], duet.Cancelled)
                self.assertTrue(pgid_box)
                with self.assertRaises(ProcessLookupError):
                    os.killpg(pgid_box[0], 0)


class StageParserTest(unittest.TestCase):
    def test_parse_stages_cn_en_and_fences(self):
        plan = """# Title
## 0. Overview
Common intro.
## 阶段 1：解析
Details 1.
### 1-A Sub
```markdown
## 阶段 99：code fence should be ignored
```
## Stage 2 - Compute
Details 2.
## Phase 3: CLI
Details 3.
## 不在范围内
Out of scope text.
"""
        stages = duet.parse_stages(plan)
        self.assertEqual(len(stages), 3)
        self.assertEqual(stages[0]["title"], "阶段 1：解析")
        self.assertIn("code fence should be ignored", stages[0]["text"])
        self.assertEqual(stages[1]["title"], "Stage 2 - Compute")
        self.assertEqual(stages[2]["title"], "Phase 3: CLI")
        self.assertNotIn("Out of scope text", stages[2]["text"])

    def test_single_stage_returns_empty(self):
        self.assertEqual(duet.parse_stages("# Plan\n## 阶段 1：唯一\nOnly one.\n"), [])
        self.assertEqual(duet.parse_stages("# Plan\n## Intro\nPlain plan.\n"), [])

    def test_parse_cron_next_plan(self):
        cron_plan = (ROOT / "topics" / "cron-next" / "PLAN.md").read_text(encoding="utf-8")
        stages = duet.parse_stages(cron_plan)
        self.assertEqual(len(stages), 3)
        self.assertIn("阶段 1", stages[0]["title"])
        self.assertIn("阶段 2", stages[1]["title"])
        self.assertIn("阶段 3", stages[2]["title"])
        self.assertNotIn("不在范围内", stages[2]["text"])


class DynamicDiscoveryAndAdaptersTest(unittest.TestCase):
    def test_discover_models_from_system_configs_without_leaking_secrets(self):
        from unittest import mock

        import duet_projects as dp

        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            wd = Path(td) / "proj"
            (home / ".claude").mkdir(parents=True)
            (home / ".codex").mkdir(parents=True)
            (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
            (home / ".config" / "opencode").mkdir(parents=True)
            (wd / ".claude").mkdir(parents=True)

            # Claude config with Magpie modelPicker + secret token that must NOT leak
            (home / ".claude" / "settings.json").write_text(
                json.dumps(
                    {
                        "model": "deepseek/deepseek-flash[1m]",
                        "modelPicker": {
                            "options": [
                                {"model": "deepseek/deepseek-flash[1m]", "label": "DeepSeek Flash", "description": "via magpie"},
                                {"model": "kimi/k2", "label": "Kimi K2", "description": "via magpie"},
                            ]
                        },
                        "modelSettings": {"custom/local-1": {}},
                        "env": {
                            "ANTHROPIC_AUTH_TOKEN": "sk-super-secret-token-xyz",
                            "CLAUDE_CODE_MODEL_CAPABILITIES": "deepseek/v4=1m;qwen/coder=256k",
                        },
                    }
                ),
                encoding="utf-8",
            )

            # Codex config.toml + models_cache.json
            (home / ".codex" / "config.toml").write_text(
                'model = "gpt-6.1-terra"\n\n[profiles.fast]\nmodel = "gpt-6.0-mini"\n',
                encoding="utf-8",
            )
            (home / ".codex" / "models_cache.json").write_text(
                json.dumps(
                    {
                        "models": [
                            {
                                "slug": "gpt-6.3-astra",
                                "display_name": "GPT 6.3 Astra",
                                "visibility": "list",
                                "description": "Flagship",
                            },
                            {"slug": "internal-hidden", "display_name": "Hidden", "visibility": "hide"},
                        ]
                    }
                ),
                encoding="utf-8",
            )

            # Agy settings + mock agy binary
            (home / ".gemini" / "antigravity-cli" / "settings.json").write_text(
                json.dumps({"model": "Gemini Neon (XHigh)"}), encoding="utf-8"
            )
            mock_agy = Path(td) / "mock-agy"
            mock_agy.write_text(
                "#!/bin/sh\nprintf 'neon_xhigh\\tGemini Neon (XHigh)\\ncarbon_high\\tGemini Carbon (High)\\n'\n", encoding="utf-8"
            )
            mock_agy.chmod(0o755)

            # OpenCode config + mock opencode binary
            (home / ".config" / "opencode" / "opencode.json").write_text(
                json.dumps(
                    {
                        "model": "ds/deepseek-v4",
                        "provider": {
                            "ds": {
                                "options": {"apiKey": "sk-opencode-secret"},
                                "models": {"deepseek-flash": {"name": "DS Flash"}},
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            mock_oc = Path(td) / "mock-opencode"
            mock_oc.write_text("#!/bin/sh\nprintf 'ds/deepseek-v4\\nopencode/kimi-k2\\n'\n", encoding="utf-8")
            mock_oc.chmod(0o755)

            with mock.patch("pathlib.Path.home", return_value=home):
                c_def, c_models = dp.discover_models_claude(wd)
                self.assertEqual(c_def, "deepseek/deepseek-flash[1m]")
                c_ids = [m["id"] for m in c_models]
                self.assertIn("deepseek/deepseek-flash[1m]", c_ids)
                self.assertIn("kimi/k2", c_ids)
                self.assertIn("custom/local-1", c_ids)
                self.assertIn("deepseek/v4", c_ids)
                self.assertNotIn("sk-super-secret-token-xyz", json.dumps(c_models))

                x_def, x_models = dp.discover_models_codex(wd)
                self.assertEqual(x_def, "gpt-6.1-terra")
                x_ids = [m["id"] for m in x_models]
                self.assertIn("gpt-6.1-terra", x_ids)
                self.assertIn("gpt-6.0-mini", x_ids)
                self.assertIn("gpt-6.3-astra", x_ids)
                self.assertNotIn("internal-hidden", x_ids)

                a_def, a_models = dp.discover_models_agy(str(mock_agy))
                self.assertEqual(a_def, "Gemini Neon (XHigh)")
                # Must not duplicate default_model when label already matches an agy models entry
                self.assertEqual([m["id"] for m in a_models], ["neon_xhigh", "carbon_high"])
                self.assertEqual(a_models[0]["detail"], "默认配置")

                o_def, o_models = dp.discover_models_opencode(str(mock_oc))
                self.assertEqual(o_def, "ds/deepseek-v4")
                o_ids = [m["id"] for m in o_models]
                self.assertIn("ds/deepseek-v4", o_ids)
                self.assertIn("ds/deepseek-flash", o_ids)
                self.assertIn("opencode/kimi-k2", o_ids)
                self.assertNotIn("sk-opencode-secret", json.dumps(o_models))

    def test_opencode_and_gemini_adapters_cmd_and_events(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            dd = wd / ".duet"
            dd.mkdir()
            fake_bin = wd / "fake-bin"
            fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_bin.chmod(0o755)
            oc = duet.OpenCode(
                "implementer",
                {"cli": "opencode", "bin": str(fake_bin), "model": "ds/deepseek-v4", "args": ["--auto"]},
                wd,
                dd,
                30,
            )
            cmd, sid, use_stdin = oc.command("ses_1", "hello")
            self.assertEqual(
                cmd,
                [str(fake_bin), "run", "--format", "json", "--session", "ses_1", "--model", "ds/deepseek-v4", "--auto", "hello"],
            )
            self.assertFalse(use_stdin)
            res = {"session": None, "text": "", "usage": None, "error": None}
            acts = []
            oc.on_event(
                {
                    "type": "tool_use",
                    "sessionID": "ses_2",
                    "part": {"type": "tool", "tool": "bash", "state": {"input": {"command": "pytest"}}},
                },
                res,
                lambda t, d: acts.append((t, d)),
            )
            oc.on_event(
                {"type": "text", "sessionID": "ses_2", "part": {"type": "text", "text": "Done\nSTATUS: READY"}}, res, None
            )
            oc.on_event(
                {"type": "step_finish", "part": {"tokens": {"input": 100, "output": 20, "cache": {"read": 80}}}}, res, None
            )
            oc.finish("", res)
            self.assertEqual(res["session"], "ses_2")
            self.assertEqual(acts, [("bash", "pytest")])
            self.assertIn("STATUS: READY", res["text"])
            self.assertEqual(res["usage"], {"in": 180, "cached": 80, "out": 20})

            gm = duet.Gemini(
                "verifier", {"cli": "gemini", "bin": str(fake_bin), "model": "gemini-2.5-pro", "args": ["--yolo"]}, wd, dd, 30
            )
            gcmd, _, gstdin = gm.command("gs_1", "check")
            self.assertEqual(
                gcmd,
                [
                    str(fake_bin),
                    "--output-format",
                    "stream-json",
                    "--resume",
                    "gs_1",
                    "--model",
                    "gemini-2.5-pro",
                    "--yolo",
                    "-p",
                    "check",
                ],
            )
            self.assertFalse(gstdin)
            gres = {"session": None, "text": "", "usage": None, "error": None}
            gm.on_event({"type": "init", "session_id": "gs_2"}, gres, None)
            gm.on_event({"type": "message", "role": "assistant", "content": "VERDICT: PASS"}, gres, None)
            gm.on_event(
                {"type": "result", "status": "success", "stats": {"input_tokens": 50, "cached": 10, "output_tokens": 5}},
                gres,
                None,
            )
            gm.finish("", gres)
            self.assertEqual(gres["session"], "gs_2")
            self.assertEqual(gres["text"], "VERDICT: PASS")
            self.assertEqual(gres["usage"], {"in": 50, "cached": 10, "out": 5})


class FinalMarkerTest(unittest.TestCase):
    def test_chatter_after_conclusion_does_not_override_it(self):
        # 真实结论是 FAIL，结尾的展望提到了 PASS：必须判 FAIL
        report = "### 验证结论\nVERDICT: FAIL\n\n- 接口 X 返回 500\n\n修复这些问题后，相信下一轮会得到 VERDICT: PASS"
        self.assertEqual(duet.final_marker(duet.VERDICT_RE, report), "FAIL")
        self.assertEqual(duet.last_match(duet.VERDICT_RE, report), "PASS")  # 旧逻辑的问题所在

    def test_last_line_with_markdown_decoration(self):
        for line, want in (
            ("VERDICT: PASS", "PASS"),
            ("**VERDICT: PASS**", "PASS"),
            ("`VERDICT: FAIL`", "FAIL"),
            ("- **VERDICT: BLOCKED**", "BLOCKED"),
            ("> VERDICT: PASS", "PASS"),
        ):
            self.assertEqual(duet.final_marker(duet.VERDICT_RE, "正文\n\n" + line), want, line)

    def test_trailing_lines_without_marker_fall_back_to_conclusion(self):
        self.assertEqual(duet.final_marker(duet.VERDICT_RE, "VERDICT: PASS\n\n---\n报告结束"), "PASS")

    def test_marker_only_mid_line(self):
        self.assertEqual(duet.final_marker(duet.VERDICT_RE, "验证结论：VERDICT: PASS"), "PASS")
        self.assertEqual(duet.final_marker(duet.VERDICT_RE, "本轮判定为 VERDICT: FAIL，详见附件"), "FAIL")

    def test_no_marker(self):
        self.assertIsNone(duet.final_marker(duet.VERDICT_RE, "没有任何结论"))
        self.assertIsNone(duet.final_marker(duet.STATUS_RE, ""))

    def test_status_quoted_in_closing_remark_is_ignored(self):
        text = "已完成全部改动。\nSTATUS: READY\n\n注：如遇阻塞我会改为 STATUS: BLOCKED。"
        self.assertEqual(duet.final_marker(duet.STATUS_RE, text), "READY")


class TransientErrorTest(unittest.TestCase):
    def test_classification(self):
        transient = [
            "HTTP 429 Too Many Requests",
            "rate limit exceeded, please retry",
            "upstream connect error: 503",
            "fetch failed: ECONNRESET",
            "Request timed out.",
            "socket hang up",
            "502 Bad Gateway",
        ]
        fatal = [
            "401 Unauthorized: invalid api key",
            "credit balance is too low",
            "HTTP 403 forbidden",
            "Please log in",
            "exceeded your quota",
        ]
        other = ["超时（>60s）被终止", "claude 退出码 1: boom", ""]
        for msg in transient:
            self.assertTrue(duet.is_transient_error(msg), msg)
        for msg in fatal + other:
            self.assertFalse(duet.is_transient_error(msg), msg)


class EventBusExternalWriterTest(unittest.TestCase):
    def test_picks_up_external_appends_and_replaced_file(self):
        with tempfile.TemporaryDirectory() as td:
            dd = Path(td) / ".duet"
            bus = duet.EventBus(dd)
            self.assertEqual(bus.emit("warning", message="a")["seq"], 1)
            # 另一个进程（例如命令行续跑）在同一个文件上追加了事件
            with open(dd / "events.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"seq": 40, "ts": 0, "type": "warning", "message": "ext"}) + "\n")
            self.assertEqual(bus.sync(), 40)
            self.assertEqual(bus.emit("warning", message="b")["seq"], 41)
            # 归档后文件被移走：新文件从 1 重新计数，无需显式 reset
            duet.archive(dd, quiet=True)
            self.assertEqual(bus.emit("warning", message="c")["seq"], 1)

    def test_emit_cost_does_not_scale_with_log_size(self):
        with tempfile.TemporaryDirectory() as td:
            dd = Path(td) / ".duet"
            dd.mkdir(parents=True)
            with open(dd / "events.jsonl", "w", encoding="utf-8") as f:
                for i in range(5000):
                    f.write(json.dumps({"seq": i + 1, "ts": 0, "type": "activity", "detail": "x" * 200}) + "\n")
            bus = duet.EventBus(dd)
            t0 = time.time()
            for _ in range(1000):
                bus.emit("activity", detail="y")
            self.assertLess(time.time() - t0, 5.0)


class LongPromptTest(unittest.TestCase):
    def test_argv_adapter_switches_to_file_pointer_for_long_messages(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            dd = wd / ".duet"
            (dd / "rounds").mkdir(parents=True)
            (dd / "raw").mkdir()
            argv_out = wd / "argv.txt"
            fake_bin = wd / "fake-opencode"
            fake_bin.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{argv_out}"\n', encoding="utf-8")
            fake_bin.chmod(0o755)
            ag = duet.OpenCode("implementer", {"cli": "opencode", "bin": str(fake_bin), "args": []}, wd, dd, 30)
            long_msg = "方案" * 40000  # 约 240 KB，超过 Linux 的单参数上限
            full = dd / "rounds" / "R01-implementer.in.md"
            full.write_text(long_msg, encoding="utf-8")
            acts = []
            ag.run(long_msg, None, on_activity=lambda t, d: acts.append((t, d)), full_text_path=full)
            argv = argv_out.read_text(encoding="utf-8").splitlines()
            self.assertTrue(all(len(a.encode("utf-8")) < 500 for a in argv), argv[-1][:80])
            self.assertIn(".duet/rounds/R01-implementer.in.md", argv[-1])
            self.assertEqual(acts[0][0], "编排器")
            # 短消息仍然直接作为参数传递
            ag.run("short message", None, full_text_path=full)
            self.assertEqual(argv_out.read_text(encoding="utf-8").splitlines()[-1], "short message")


if __name__ == "__main__":
    unittest.main()
