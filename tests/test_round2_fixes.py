"""Regression tests for docs/BUG_REPORT_ROUND2.md (R2-01 through R2-18)."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import duet  # noqa: E402
import duet_projects as dp  # noqa: E402
import duet_server  # noqa: E402
from duet_core.adapters import Codex, OpenCode  # noqa: E402
from duet_core.live_stream import (  # noqa: E402
    LiveStreamBroker,
    _detect_cli_from_header,
    normalize_event,
    replay_raw_log_items,
)
from duet_testutil import FAKES, http_req, poll_status, write_fake_config  # noqa: E402
from test_ui_glossary import scan_ui_glossary  # noqa: E402


class Round2FixesTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = Path(self.td.name).resolve()
        self.duet_home = self.base / "home_duet"
        self.ws_root = self.base / "workspaces"
        self.ws_root.mkdir(parents=True)
        self._env_backup = {k: os.environ.get(k) for k in ("DUET_HOME", "DUET_FAKE_SCRIPT", "DUET_FAKE_STATE")}
        os.environ["DUET_HOME"] = str(self.duet_home)
        dp.save_settings({"roots": [str(self.ws_root)]})

    def tearDown(self):
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.td.cleanup()

    def test_r2_01_monorepo_git_isolation(self):
        mono = self.ws_root / "mono"
        mono.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=mono, check=True)
        (mono / "root_init.txt").write_text("root\n", encoding="utf-8")
        subprocess.run(["git", "add", "root_init.txt"], cwd=mono, check=True)
        subprocess.run(
            ["git", "-c", "user.name=u", "-c", "user.email=u@x", "commit", "-qm", "root init"],
            cwd=mono,
            check=True,
        )
        # Untracked secret in parent root + sibling project with .duet/config.json secret
        (mono / "parent_secret.txt").write_text("SECRET_PARENT\n", encoding="utf-8")
        sub_a = mono / "sub_a"
        sub_b = mono / "sub_b"
        sub_a.mkdir()
        sub_b.mkdir()
        (sub_a / "a.py").write_text("a = 1\n", encoding="utf-8")
        (sub_b / "wip.py").write_text("b = 1\n", encoding="utf-8")
        (sub_b / ".duet").mkdir()
        (sub_b / ".duet" / "config.json").write_text('{"secret":"TOP_SECRET_KEY"}', encoding="utf-8")

        # 1) git_init_repo on new subdir creates its OWN .git and never commits into parent repo
        new_pkg = mono / "new_pkg"
        new_pkg.mkdir()
        (new_pkg / "PLAN.md").write_text("# New\n", encoding="utf-8")
        dp.git_init_repo(new_pkg)
        self.assertTrue((new_pkg / ".git").exists())
        parent_log = subprocess.run(["git", "log", "--oneline"], cwd=mono, capture_output=True, text=True, check=True).stdout
        self.assertEqual(len(parent_log.strip().splitlines()), 1)

        # 2) git_quick_commit on sub_a commits ONLY sub_a/ and never sub_b or parent_secret.txt
        res = dp.git_quick_commit(sub_a, "checkpoint sub_a")
        self.assertTrue(res["committed"])
        committed_files = subprocess.run(
            ["git", "show", "--name-only", "--pretty=format:"], cwd=mono, capture_output=True, text=True, check=True
        ).stdout.splitlines()
        self.assertIn("sub_a/a.py", committed_files)
        self.assertNotIn("parent_secret.txt", committed_files)
        self.assertNotIn("sub_b/wip.py", committed_files)
        self.assertFalse(any(".duet" in f for f in committed_files), committed_files)

    def test_r2_02_resolve_dir_and_roots_sandbox(self):
        # Home child should suggest itself, NEVER $HOME
        home = Path.home().resolve()
        r_child = dp.resolve_dir(str(home / "nonexistent-proj-xyz-999"))
        self.assertEqual(r_child["suggested_root"], str(home / "nonexistent-proj-xyz-999"))
        self.assertNotEqual(r_child["suggested_root"], str(home))

        # Top-level dir under / should not suggest /
        r_opt = dp.resolve_dir("/opt")
        self.assertNotEqual(r_opt["suggested_root"], "/")

        # Sensitive home dir is protected
        r_ssh = dp.resolve_dir(str(home / ".ssh"))
        self.assertTrue(r_ssh["protected"])

        # save_settings rejects $HOME and /
        for bad_root in ("/", str(home), str(duet.TOOL_DIR), str(self.duet_home)):
            with self.assertRaises(dp.StoreError):
                dp.save_settings({"roots": [bad_root]})

    def test_r2_03_runtime_config_preset_isolation_and_external_lock(self):
        wd = self.ws_root / "r203"
        wd.mkdir()
        (wd / "PLAN.md").write_text("# Plan\n## 验收\npytest\n", encoding="utf-8")
        write_fake_config(wd)
        # Set disk implementer to claude + full + env secret
        dp.write_config(
            wd,
            {
                "implementer": {
                    "cli": "claude",
                    "permission_preset": "full",
                    "env": {"ANTHROPIC_AUTH_TOKEN": "sk-secret-1234567890"},
                }
            },
        )
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_pass.json")
        os.environ["DUET_FAKE_STATE"] = str(wd / ".duet-fake")

        srv = duet_server.create_server(wd, host="127.0.0.1", port=0, persist_default=True)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.manager.shutdown_all)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port, tok, pid = srv.actual_port, srv.token, srv.manager.default_pid

        # Start task overriding implementer to codex + standard
        code, _, raw = http_req(
            port,
            "POST",
            f"/api/p/{pid}/run",
            token=tok,
            body={
                "plan": "PLAN.md",
                "impl": "codex",
                "impl_preset": "standard",
                "pause_mode": "every",
            },
        )
        self.assertEqual(code, 202, raw)
        st = poll_status(lambda: json.loads(http_req(port, "GET", f"/api/p/{pid}/state", token=tok)[2]), "waiting", timeout=10)
        self.assertEqual(st["agents"]["implementer"]["cli"], "codex")
        self.assertEqual(st["agents"]["implementer"]["permission_preset"], "standard")

        # Switching CLI in write_config without explicit env must NOT copy old CLI's env
        cfg_after = dp.write_config(wd, {"implementer": {"cli": "codex", "permission_preset": "standard", "effort": "high"}})
        self.assertEqual(cfg_after["implementer"].get("env"), {})

        http_req(port, "POST", f"/api/p/{pid}/stop", token=tok, body={})
        poll_status(lambda: json.loads(http_req(port, "GET", f"/api/p/{pid}/state", token=tok)[2]), "stopped", timeout=10)

        # External RunLock active -> POST /roles and role PUT /config must return 409
        with duet.RunLock(wd / ".duet", "cli"):
            c1, _, _ = http_req(port, "POST", f"/api/p/{pid}/roles", token=tok, body={"implementer": {"cli": "codex"}})
            c2, _, _ = http_req(port, "PUT", f"/api/p/{pid}/config", token=tok, body={"implementer": {"cli": "codex"}})
            self.assertEqual(c1, 409)
            self.assertEqual(c2, 409)

    def test_r2_04_reply_blocked_attaches_live_broker(self):
        wd = self.ws_root / "r204"
        wd.mkdir()
        (wd / "PLAN.md").write_text("# Plan\n## 验收\npytest\n", encoding="utf-8")
        write_fake_config(wd)
        sc = wd / "blocked_sc.json"
        sc.write_text(
            json.dumps(
                {
                    "claude": [
                        {"text": "需要决策\nSTATUS: BLOCKED", "sleep": 0.02},
                        {"text": "恢复完成\nSTATUS: READY", "sleep": 0.02},
                    ],
                    "codex": [{"text": "TESTS: READY", "sleep": 0.02}, {"text": "VERDICT: PASS", "sleep": 0.02}],
                }
            ),
            encoding="utf-8",
        )
        os.environ["DUET_FAKE_SCRIPT"] = str(sc)
        os.environ["DUET_FAKE_STATE"] = str(wd / ".duet-fake")

        # Run to blocked, then create a fresh server (offline recovery path!)
        srv1 = duet_server.create_server(wd, host="127.0.0.1", port=0, persist_default=True)
        threading.Thread(target=srv1.serve_forever, daemon=True).start()
        try:
            http_req(srv1.actual_port, "POST", f"/api/p/{srv1.manager.default_pid}/run", token=srv1.token, body={"plan": "PLAN.md"})
            poll_status(
                lambda: json.loads(http_req(srv1.actual_port, "GET", f"/api/p/{srv1.manager.default_pid}/state", token=srv1.token)[2]),
                "blocked",
                timeout=10,
            )
            http_req(srv1.actual_port, "POST", f"/api/p/{srv1.manager.default_pid}/stop", token=srv1.token, body={})
        finally:
            srv1.manager.shutdown_all()
            srv1.shutdown()
            srv1.server_close()

        srv2 = duet_server.create_server(wd, host="127.0.0.1", port=0, persist_default=True)
        self.addCleanup(srv2.server_close)
        self.addCleanup(srv2.manager.shutdown_all)
        self.addCleanup(srv2.shutdown)
        threading.Thread(target=srv2.serve_forever, daemon=True).start()
        ctl = srv2.manager.get(srv2.manager.default_pid)
        _, _, q = ctl.live_streams.subscribe("implementer")
        self.addCleanup(lambda: ctl.live_streams.unsubscribe("implementer", q))

        code, _, raw = http_req(
            srv2.actual_port,
            "POST",
            f"/api/p/{srv2.manager.default_pid}/reply",
            token=srv2.token,
            body={"text": "同意方案 1"},
        )
        self.assertEqual(code, 202, raw)
        poll_status(
            lambda: json.loads(http_req(srv2.actual_port, "GET", f"/api/p/{srv2.manager.default_pid}/state", token=srv2.token)[2]),
            "done",
            timeout=10,
        )
        packets = []
        while not q.empty():
            packets.append(q.get_nowait())
        self.assertTrue(any(ev == "item" for ev, _ in packets if isinstance(ev, str)), "No live stream frames received after offline reply_blocked")

    def test_r2_05_agent_run_not_starved_by_grandchild_and_respects_stop_event(self):
        wd = self.ws_root / "r205"
        wd.mkdir()
        dd = wd / ".duet"
        (dd / "raw").mkdir(parents=True)
        spammer = self.base / "spam_cli.py"
        spammer.write_text(
            "#!/usr/bin/env python3\n"
            "import os, subprocess, sys, time\n"
            "# Spawn a detached setsid grandchild that prints every 0.05s to inherited stdout\n"
            "subprocess.Popen([sys.executable, '-c', 'import time,sys\\nfor _ in range(100): print(\"beat\", flush=True); time.sleep(0.05)'], start_new_session=True)\n"
            "time.sleep(20)\n",
            encoding="utf-8",
        )
        spammer.chmod(0o755)
        ag = duet.ADAPTERS["claude"]("implementer", {"bin": str(spammer), "model": "", "args": []}, wd, dd, timeout=1)

        # 1) stop_event raises Cancelled promptly despite busy grandchild stdout
        ev = threading.Event()
        threading.Timer(0.25, ev.set).start()
        t0 = time.monotonic()
        with self.assertRaises(duet.Cancelled):
            ag.run("hello", None, stop_event=ev)
        self.assertLess(time.monotonic() - t0, 3.0)

        # 2) timeout terminates promptly despite busy grandchild stdout
        t1 = time.monotonic()
        res2 = ag.run("hello", None)
        self.assertLess(time.monotonic() - t1, 3.5)
        self.assertIn("超时", res2.get("error") or "")

    def test_r2_06_r2_07_r2_15_r2_17_live_stream_and_console(self):
        # R2-07: OpenCode step_finish does not emit result, end_turn emits real duration & usage
        self.assertEqual(normalize_event("opencode", {"type": "step_finish"}), [])
        broker = LiveStreamBroker()
        broker.begin_turn("implementer", label="R01-implementer", cli="opencode", model="m")
        for ev in ({"type": "text", "part": {"id": "p1", "type": "text", "text": "hi"}}, {"type": "step_finish"}):
            for it in normalize_event("opencode", ev):
                broker.publish("implementer", it)
        broker.end_turn("implementer", ok=True, secs=4.2, usage={"in": 100, "cached": 50, "out": 20})
        meta, items, q = broker.subscribe("implementer")
        res_items = [x for x in items if x.get("kind") == "result"]
        self.assertEqual(len(res_items), 1)
        self.assertEqual(res_items[0]["duration"], 4.2)
        self.assertEqual(res_items[0]["usage"]["in"], 100)
        broker.unsubscribe("implementer", q)

        # R2-07: _detect_cli_from_header inspects argv[0] only
        hdr = "### 2026-12-24 12:00:00 $ /usr/local/bin/opencode run --format json --model anthropic/claude --auto hi"
        self.assertEqual(_detect_cli_from_header(hdr), "opencode")

        # R2-07: long streaming delta clipping does not duplicate truncation notices
        broker2 = LiveStreamBroker()
        broker2.begin_turn("implementer", label="R01", cli="agy")
        for _ in range(25):
            broker2.publish("implementer", {"kind": "text_delta", "id": "t1", "text": "A" * 1000})
        _, items2, q2 = broker2.subscribe("implementer")
        txt = [x for x in items2 if x.get("kind") == "text_delta"][0]["text"]
        self.assertEqual(txt.count("已截断"), 1)
        self.assertIn("25000", txt)
        broker2.unsubscribe("implementer", q2)

        # R2-06: replay_raw_log_items assigns monotonic seq
        dd = self.base / "replay_dd"
        (dd / "raw").mkdir(parents=True)
        (dd / "raw" / "implementer.jsonl").write_text(
            "### 2026-12-24 12:00:00 $ /usr/bin/claude -p hi\n"
            + json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "part 1"}]}}) + "\n"
            + json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "part 2"}]}}) + "\n",
            encoding="utf-8",
        )
        replayed = replay_raw_log_items(dd, "implementer")
        seqs = [x["seq"] for x in replayed]
        self.assertEqual(seqs, sorted(set(seqs)))

        # R2-15: close_all delivers None even when subscriber queue is completely full
        broker3 = LiveStreamBroker()
        _, _, q_full = broker3.subscribe("implementer")
        for i in range(1024):
            q_full.put_nowait(("item", {"seq": i}))
        self.assertTrue(q_full.full())
        broker3.close_all()
        drained = []
        while not q_full.empty():
            drained.append(q_full.get_nowait())
        self.assertIsNone(drained[-1])

        # R2-06 + R2-17: Frontend live-console.js multi-part blocks & finished header state
        node = shutil.which("node")
        if node:
            js = r"""
const fs = require('fs');
const { Elem, getEl } = require('./tests/ui_harness.js');
global.requestAnimationFrame = (fn) => { fn(); return 0; };
global.cancelAnimationFrame = () => {};
global.clearInterval = () => {};
// Wire minimal EventSource stub to drive live-console.js
let esListeners = {};
global.EventSource = class {
  addEventListener(t, fn) { esListeners[t] = fn; }
  close() {}
};
const dlg = getEl('live-console-dialog');
dlg.querySelectorAll = () => [];
dlg.showModal = () => { dlg.open = true; };
dlg.close = () => { dlg.open = false; };
eval(fs.readFileSync('ui/live-console.js', 'utf8'));
window.Duet.liveConsole.open('implementer');
// R2-17: finished turn (active=false, replayed=false, finished_at set)
esListeners.meta({ data: JSON.stringify({ role: 'implementer', active: false, replayed: false, finished_at: 1000, ok: true }) });
if (getEl('lc-status-text').textContent !== '本轮已结束') throw new Error('bad finished label: ' + getEl('lc-status-text').textContent);
esListeners.meta({ data: JSON.stringify({ role: 'implementer', active: false, replayed: false, finished_at: 1000, ok: false }) });
if (getEl('lc-status-text').textContent !== '本轮已中止/出错') throw new Error('bad failed label: ' + getEl('lc-status-text').textContent);
// R2-06: Gemini gm-msg before & after tool_start creates 2 distinct blocks
esListeners.item({ data: JSON.stringify({ kind: 'text', id: 'gm-msg', text: 'before tool' }) });
esListeners.item({ data: JSON.stringify({ kind: 'tool_start', id: 't1', title: 'read' }) });
esListeners.item({ data: JSON.stringify({ kind: 'text', id: 'gm-msg', text: 'after tool' }) });
const texts = getEl('lc-body').children.filter(c => c.className && c.className.includes('lc-text'));
if (texts.length !== 2 || texts[0].textContent !== 'before tool' || texts[1].textContent !== 'after tool') {
  throw new Error('gm-msg overwritten: ' + texts.map(t => t.textContent).join('|'));
}
console.log('LIVE_CONSOLE_R2_OK');
"""
            r = subprocess.run([node, "-e", js], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("LIVE_CONSOLE_R2_OK", r.stdout)

    def test_r2_08_codex_and_opencode_effort(self):
        dd = self.base / "r208_dd"
        (dd / "raw").mkdir(parents=True)
        xcmd, _, _ = Codex("verifier", {"bin": "codex", "model": "gpt-5", "effort": "high", "args": []}, self.base, dd, 30).command(None, "p")
        self.assertNotIn("--effort", xcmd)
        self.assertIn('model_reasoning_effort="high"', xcmd)

        ocmd_rep, _, _ = OpenCode("implementer", {"bin": "opencode", "model": "openai/gpt-5#low", "effort": "max", "args": []}, self.base, dd, 30).command(None, "p")
        self.assertIn("openai/gpt-5#max", ocmd_rep)

        with patch("duet_core.projects.envdetect.discover_models_opencode", return_value=("anthropic/claude-sonnet", [])):
            ocmd_def, _, _ = OpenCode("implementer", {"bin": "opencode", "model": "", "effort": "high", "args": []}, self.base, dd, 30).command(None, "p")
            self.assertIn("anthropic/claude-sonnet#high", ocmd_def)

    def test_r2_09_restart_metadata_and_busy_detection(self):
        wd = self.ws_root / "r209"
        wd.mkdir()
        mgr = duet_server.ProjectManager(wd, persist_default=False)
        self.assertEqual(mgr.default_workdir, wd.resolve())
        ctl = mgr.get(mgr.default_pid)
        self.assertFalse(ctl.is_busy())
        # Holding planner lock must mark project busy & in any_running()
        with ctl.planner.lock:
            self.assertTrue(ctl.is_busy())
            self.assertIn(mgr.default_pid, mgr.any_running())
            projs = mgr.list_projects()
            self.assertTrue(projs[0]["running"])

    def test_r2_10_blocked_info_fenced_code_and_handoff(self):
        dd = self.base / "r210_dd"
        (dd / "rounds").mkdir(parents=True)
        (dd / "rounds" / "R01-verifier.md").write_text(
            "先看测试输出：\n"
            "```text\nFAILED test_foo\n```\n\n"
            "### 需要人类决策\n"
            "- 阻塞原因：需要确认是否执行迁移命令。\n"
            "```bash\n"
            "# 第一步：初始化环境\n"
            "python3 migrate.py --apply\n"
            "```\n"
            "- 建议回复：回复「允许执行」或回复「跳过」\n\n"
            "### 工作区健康交接\n"
            "```text\n"
            "[WORKSPACE-HEALTH-HANDOFF]\n"
            "disk_free=10G\n"
            "```\n"
            "VERDICT: BLOCKED\n",
            encoding="utf-8",
        )
        info = dp.read_blocked_info(dd, "verifier")
        self.assertTrue(info["structured"])
        self.assertIn("需要确认是否执行迁移命令", info["summary"])
        self.assertIn("python3 migrate.py --apply", info["summary"])
        self.assertNotIn("WORKSPACE-HEALTH-HANDOFF", info["summary"])
        self.assertIn("允许执行", info["quick_replies"])

    def test_r2_11_cross_cli_roundtrip_and_tests_template(self):
        wd = self.ws_root / "r211"
        wd.mkdir()
        (wd / "PLAN.md").write_text("# Plan\n## 阶段 1：A\nfoo\n## 阶段 2：B\nbar\n", encoding="utf-8")
        write_fake_config(wd)
        dd = wd / ".duet"
        cfg = duet.load_config(dd)
        st = {
            "plan": str(wd / "PLAN.md"),
            "plan_text": (wd / "PLAN.md").read_text(encoding="utf-8"),
            "status": "stopped",
            "phase": "loop",
            "stage": 2,
            "stages": ["阶段 1：A", "阶段 2：B"],
            "stage_log": [{"stage": 1, "title": "阶段 1：A", "rounds": 1, "report": "P1-R01-verifier.md"}],
            "round": 1,
            "max_rounds": 5,
            "agents": {"implementer": "claude", "verifier": "codex"},
            "models": {"implementer": "", "verifier": ""},
            "efforts": {"implementer": "", "verifier": ""},
            "sessions": {"implementer": "sid-claude-1", "verifier": "sid-codex-1"},
            "boot": {"implementer": "P1-R01-implementer.md", "verifier": "P1-R00-verifier-tests.md"},
            "usage": {},
        }
        duet.save_state(dd, st)
        team = duet.Team(wd, cfg, st)

        # A -> B -> A restores original A session and removes rehydrate_roles
        team.update_role_config("implementer", {"cli": "codex", "bin": cfg["verifier"]["bin"], "model": "", "effort": "", "args": []})
        self.assertIsNone(team.st["sessions"]["implementer"])
        self.assertIn("implementer", team.st.get("rehydrate_roles") or {})
        team.update_role_config("implementer", {"cli": "claude", "bin": cfg["implementer"]["bin"], "model": "", "effort": "", "args": []})
        self.assertEqual(team.st["sessions"]["implementer"], "sid-claude-1")
        self.assertNotIn("implementer", team.st.get("rehydrate_roles") or {})

        # Stage 2+ verifier switch with kind="tests" includes ### 测试计划 + TESTS: READY
        prefix = team._build_rehydrate_prefix("verifier", {"from_cli": "codex", "to_cli": "claude"}, kind="tests")
        self.assertIn("### 测试计划", prefix)
        self.assertIn("TESTS: READY", prefix)

    def test_r2_12_and_r2_13_frontend_preflight_and_path_unlock(self):
        html_txt = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        views_txt = (ROOT / "ui" / "views.js").read_text(encoding="utf-8")
        # R2-12 Option 1: explicit ping button, auto runs ping=false, disables wiz-submit on errCount > 0, full preflight payload
        self.assertIn('id="btn-wiz-ping"', html_txt)
        self.assertIn("runWizPreflight(false)", views_txt)
        self.assertIn('$("wiz-submit").disabled = errCount > 0', views_txt)
        self.assertIn("impl_effort: effImpl.effort", views_txt)
        # R2-13: input handler resets resolvedDir when path text diverges
        self.assertIn("val !== resolvedDir.path", views_txt)

    def test_r2_14_history_normalizes_unlocked_running_state(self):
        dd = self.base / "r214_dd"
        dd.mkdir()
        duet.save_state(dd, {"status": "running", "plan": "PLAN.md", "round": 2, "stage": 1, "stages": [], "stage_log": [], "agents": {}, "models": {}, "usage": {}})
        # Without lock -> normalized to stopped and included in history
        items = dp.list_history(dd)
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["current"])
        self.assertEqual(items[0]["status"], "stopped")
        # With live lock -> NOT included as finished history
        with duet.RunLock(dd, "cli"):
            self.assertEqual(dp.list_history(dd), [])

    def test_r2_16_cli_effort_flags(self):
        dd = self.base / "r216_dd"
        dd.mkdir()
        args = SimpleNamespace(impl="claude:sonnet", verify="codex:gpt-5", impl_effort="high", verify_effort="xhigh")
        cfg = duet.load_config(dd, args)
        self.assertEqual(cfg["implementer"]["effort"], "high")
        self.assertEqual(cfg["verifier"]["effort"], "xhigh")

    def test_r2_18_glossary_scanner_handles_regex_literal_with_quotes(self):
        p = self.base / "regex_case.js"
        p.write_text(
            'function f(s) { if (!/[\\s"\'\\\\]/.test(s)) return s; return "放行"; }\n',
            encoding="utf-8",
        )
        hits = scan_ui_glossary([p])
        self.assertTrue(any(rule == "放行" for _, _, rule, _ in hits), f"Missed deprecated term after regex literal: {hits}")


if __name__ == "__main__":
    unittest.main()
