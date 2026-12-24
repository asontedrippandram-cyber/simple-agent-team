"""Acceptance tests for docs/UX_OPTIMIZATION_PLAN.md (Stages 1–4)."""

from __future__ import annotations

import html.parser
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
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import duet_projects as dp  # noqa: E402
import duet_server  # noqa: E402
from duet_core.projects.planner import ProjectPlanner  # noqa: E402
from duet_testutil import FAKES, free_port, http_req, poll_status, write_fake_config  # noqa: E402
from test_ui_glossary import scan_ui_glossary  # noqa: E402

UI_DIR = ROOT / "ui"
UI_HTML = UI_DIR / "index.html"


def _all_ui_files() -> list[Path]:
    return sorted([*UI_DIR.glob("*.html"), *UI_DIR.glob("*.js")])


class Stage1AcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = Path(self.td.name).resolve()
        self.duet_home = self.base / "home_duet"
        self.ws_root = self.base / "workspaces"
        self.wd = self.ws_root / "demo"
        self.wd.mkdir(parents=True)
        (self.wd / "PLAN.md").write_text("# Demo\nImplement feature.\n## 验收\npython3 -m unittest\n", encoding="utf-8")
        write_fake_config(self.wd)
        self._env_backup = {k: os.environ.get(k) for k in ("DUET_HOME", "DUET_FAKE_SCRIPT", "DUET_FAKE_STATE", "DUET_PORT", "DUET_NO_OPEN")}
        os.environ["DUET_HOME"] = str(self.duet_home)
        os.environ["DUET_FAKE_SCRIPT"] = str(FAKES / "scenario_slow.json")
        os.environ["DUET_FAKE_STATE"] = str(self.wd / ".duet-fake")
        dp.save_settings({"roots": [str(self.ws_root)]})

    def tearDown(self):
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.td.cleanup()

    def test_1a_start_command_ensure_and_restart_non_tty_refusal(self):
        start_txt = (ROOT / "start.command").read_text(encoding="utf-8")
        self.assertIn("duet_core.launcher ensure", start_txt)
        restart_txt = (ROOT / "restart.command").read_text(encoding="utf-8")
        self.assertIn("duet_core.launcher restart", restart_txt)
        self.assertTrue(os.access(ROOT / "restart.command", os.X_OK))

        port = free_port()
        env = os.environ.copy()
        env["DUET_PORT"] = str(port)
        env["DUET_NO_OPEN"] = "1"
        env["DUET_HOME"] = str(self.duet_home)

        # Start server via start.command
        r1 = subprocess.run([str(ROOT / "start.command")], env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=15)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        code, _, html1 = http_req(port, "GET", "/")
        self.assertEqual(code, 200)
        tok1 = re.search(r'<meta name="duet-token" content="([^"]+)"', html1).group(1)

        try:
            # Register project and start a slow task
            code, _, raw = http_req(port, "POST", "/api/projects", token=tok1, body={"path": str(self.wd)})
            self.assertEqual(code, 200, raw)
            pid = json.loads(raw)["project"]["id"]
            code, _, raw = http_req(port, "POST", f"/api/p/{pid}/run", token=tok1, body={"plan": "PLAN.md"})
            self.assertEqual(code, 202, raw)
            poll_status(lambda: json.loads(http_req(port, "GET", f"/api/p/{pid}/state", token=tok1)[2]), "running", timeout=10)

            # Re-running start.command must keep BOTH server (same token) and running task alive
            r2 = subprocess.run([str(ROOT / "start.command")], env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=15)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            _, _, html2 = http_req(port, "GET", "/")
            tok2 = re.search(r'<meta name="duet-token" content="([^"]+)"', html2).group(1)
            self.assertEqual(tok1, tok2)
            st = json.loads(http_req(port, "GET", f"/api/p/{pid}/state", token=tok1)[2])
            self.assertEqual(st["status"], "running")

            # launcher restart with non-TTY stdin MUST refuse with non-zero exit code and keep task alive
            r3 = subprocess.run(
                [sys.executable, "-B", "-m", "duet_core.launcher", "restart", "--port", str(port)],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=15,
            )
            self.assertNotEqual(r3.returncode, 0, r3.stdout + r3.stderr)
            st2 = json.loads(http_req(port, "GET", f"/api/p/{pid}/state", token=tok1)[2])
            self.assertEqual(st2["status"], "running")

            http_req(port, "POST", f"/api/p/{pid}/stop", token=tok1, body={})
            poll_status(lambda: json.loads(http_req(port, "GET", f"/api/p/{pid}/state", token=tok1)[2]), "stopped", timeout=10)
        finally:
            http_req(port, "POST", "/api/shutdown", token=tok1, body={})
            time.sleep(0.3)

    def test_1a_no_legacy_version_or_script_strings_in_ui(self):
        banned = ("start.command", "重启服务并刷新页面", "当前服务版本较早")
        for f in _all_ui_files():
            txt = f.read_text(encoding="utf-8")
            for b in banned:
                self.assertNotIn(b, txt, f"Found banned legacy string {b!r} in {f.name}")

    def test_1b_analysis_busy_cancel_timeout_and_stderr_detail(self):
        # Static check: no cancel preventDefault on #analysis-busy
        views_txt = (UI_DIR / "views.js").read_text(encoding="utf-8")
        self.assertNotRegex(views_txt, r'analysis-busy"\)\.addEventListener\(\s*["\']cancel["\'][^}]*preventDefault')

        # Create sleeping / failing fake planner CLI
        fake_bin = self.base / "fake_bins"
        fake_bin.mkdir()
        sleep_cli = fake_bin / "claude"
        sleep_cli.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys, time\n"
            "if '--version' in sys.argv:\n"
            "    print('fake-claude 1.0')\n"
            "    sys.exit(0)\n"
            "mode = os.environ.get('TEST_PLANNER_MODE', 'sleep')\n"
            "if mode == 'sleep':\n"
            "    time.sleep(30)\n"
            "elif mode == 'fail':\n"
            "    sys.stderr.write('line 1\\nFINAL_STDERR_MARKER_42\\n')\n"
            "    sys.stderr.flush()\n"
            "    sys.exit(1)\n",
            encoding="utf-8",
        )
        sleep_cli.chmod(0o755)

        srv = duet_server.create_server(self.wd, host="127.0.0.1", port=0, persist_default=True)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.manager.shutdown_all)
        self.addCleanup(srv.shutdown)
        port, token, pid = srv.actual_port, srv.token, srv.manager.default_pid

        with patch.dict(os.environ, PATH=f"{fake_bin}:{os.environ.get('PATH', '')}", TEST_PLANNER_MODE="sleep"):
            dp.save_settings({"planner": {"cli": "claude", "model": "qa-model"}})
            # 1) Cancel endpoint terminates sleeping planner within 2s and keeps project
            gen_res: dict = {}

            def _run_gen():
                code, _, raw = http_req(port, "POST", f"/api/p/{pid}/plan/generate", token=token, body={"force": True})
                gen_res["code"] = code
                gen_res["data"] = json.loads(raw)

            t = threading.Thread(target=_run_gen, daemon=True)
            t.start()
            time.sleep(0.35)
            t0 = time.monotonic()
            c_code, _, c_raw = http_req(port, "POST", f"/api/p/{pid}/plan/cancel", token=token, body={})
            self.assertEqual(c_code, 200, c_raw)
            self.assertEqual(json.loads(c_raw)["status"], "cancelled")
            t.join(timeout=2.0)
            self.assertFalse(t.is_alive(), "Planner did not exit within 2s after /plan/cancel")
            self.assertLess(time.monotonic() - t0, 2.0)
            self.assertEqual(gen_res.get("data", {}).get("status"), "cancelled")
            # Project still in list
            projs = json.loads(http_req(port, "GET", "/api/projects", token=token)[2])["projects"]
            self.assertTrue(any(p["id"] == pid for p in projs))

            # 2) Timeout returns error containing "超时"
            planner = ProjectPlanner(self.wd)
            with self.assertRaises(dp.StoreError) as cm_to:
                planner.generate({"cli": "claude", "model": "qa-model"}, force=True, timeout_sec=1)
            self.assertIn("超时", cm_to.exception.message)

        # 3) Failure includes last stderr line
        with patch.dict(os.environ, PATH=f"{fake_bin}:{os.environ.get('PATH', '')}", TEST_PLANNER_MODE="fail"):
            code, _, raw = http_req(port, "POST", f"/api/p/{pid}/plan/generate", token=token, body={"force": True})
            self.assertGreaterEqual(code, 400)
            payload = json.loads(raw)
            combined = (payload.get("error") or "") + "\n" + (payload.get("detail") or "")
            self.assertIn("FINAL_STDERR_MARKER_42", combined)

    def test_1c_ime_composing_and_banner_dom_identity(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        js = r"""
const { getEl } = require('./tests/ui_harness.js');
const D = window.Duet;
let postCalls = 0;
D.api = async (m, url) => { if (m === 'POST') postCalls++; return {}; };

const runSt = { status: 'running', stage: 1, round: 1, queued_notes: [] };
D._testRenderBanner(runSt);
const findTag = (root, tag) => {
  for (const c of root.children || []) {
    if (typeof c !== 'object') continue;
    if (c.tag === tag) return c;
    const hit = findTag(c, tag);
    if (hit) return hit;
  }
  return null;
};
const inp1 = findTag(getEl('next-banner'), 'input');
if (!inp1) throw new Error('running input missing');
inp1.value = '正在输入';

// Dispatch IME composing Enter -> must NOT submit
inp1.dispatchEvent({ type: 'keydown', key: 'Enter', isComposing: true, keyCode: 229, preventDefault() {} });
if (postCalls !== 0) throw new Error('IME Enter submitted unexpectedly');

// Re-render with identical state -> input node MUST be the exact same object
D._testRenderBanner({ ...runSt, queued_notes: [] });
const inp2 = findTag(getEl('next-banner'), 'input');
if (inp1 !== inp2) throw new Error('Banner rebuilt DOM on identical state');

// State change MUST re-render
D._testRenderBanner({ status: 'waiting', stage: 1, round: 1, waiting: { desc: '确认', to: 'verifier' } });
if (getEl('next-banner').getAttribute('data-status') !== 'waiting') throw new Error('State change did not rerender');
console.log('STAGE1C_OK');
"""
        r = subprocess.run([node, "-e", js], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("STAGE1C_OK", r.stdout)

    def test_1d_monitor_round_tracks_active_turn_round(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        js = r"""
const fs = require('fs');
const { getEl } = require('./tests/ui_harness.js');
global.requestAnimationFrame = (fn) => { fn(); return 0; };
eval(fs.readFileSync('ui/monitor.js', 'utf8'));
const M = window.Duet.monitor;
M.connection(true);
M.update({ status: 'running', stage: 3, round: 1, stages: ['S1', 'S2', 'S3'] });
M.record({ type: 'stage_started', stage: 3, title: 'S3', ts: 100 });
M.record({ type: 'turn_started', stage: 3, round: 1, role: 'implementer', label: 'P3-R01-implementer', ts: 101 });
M.record({ type: 'turn_finished', stage: 3, round: 1, role: 'implementer', label: 'P3-R01-implementer', status: 'READY', secs: 2, ts: 103 });
M.record({ type: 'turn_started', stage: 3, round: 1, role: 'verifier', label: 'P3-R01-verifier', ts: 104 });
M.record({ type: 'turn_finished', stage: 3, round: 1, role: 'verifier', label: 'P3-R01-verifier', verdict: 'FAIL', secs: 2, ts: 106 });
// Round 2 implementer starts while state.round is still stale at 1
M.record({ type: 'turn_started', stage: 3, round: 2, role: 'implementer', label: 'P3-R02-implementer', ts: 107 });
const txt = getEl('monitor-round').textContent;
if (txt !== '第 2 轮') throw new Error('Expected 第 2 轮, got ' + txt);
console.log('STAGE1D_OK');
"""
        r = subprocess.run([node, "-e", js], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("STAGE1D_OK", r.stdout)


class Stage2AcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = Path(self.td.name).resolve()
        self.duet_home = self.base / "home_duet"
        self.ws_root = self.base / "workspaces"
        self.wd = self.ws_root / "inside"
        self.wd.mkdir(parents=True)
        (self.wd / "PLAN.md").write_text("# Inside\n", encoding="utf-8")
        self.outside_parent = self.base / "other_work"
        self.outside_dir = self.outside_parent / "outside_proj"
        self.outside_dir.mkdir(parents=True)
        (self.outside_dir / "PLAN.md").write_text("# Outside\n", encoding="utf-8")

        self._env_backup = os.environ.get("DUET_HOME")
        os.environ["DUET_HOME"] = str(self.duet_home)
        dp.save_settings({"roots": [str(self.ws_root)]})

        self.srv = duet_server.create_server(self.wd, host="127.0.0.1", port=0, persist_default=True)
        self.port = self.srv.actual_port
        self.token = self.srv.token
        self.pid = self.srv.manager.default_pid
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.manager.shutdown_all()
        self.srv.shutdown()
        self.srv.server_close()
        if self._env_backup is None:
            os.environ.pop("DUET_HOME", None)
        else:
            os.environ["DUET_HOME"] = self._env_backup
        self.td.cleanup()

    def test_2a_resolve_dir_add_root_and_pick_unavailable(self):
        from urllib.parse import quote

        # 1) Inside root
        code, _, raw = http_req(self.port, "GET", f"/api/fs/resolve?path={quote(str(self.wd))}", token=self.token)
        self.assertEqual(code, 200)
        r_in = json.loads(raw)
        self.assertTrue(r_in["exists"] and r_in["is_dir"] and r_in["under_roots"] and r_in["has_plan"])
        self.assertFalse(r_in["protected"])

        # 2) Outside root
        code, _, raw = http_req(self.port, "GET", f"/api/fs/resolve?path={quote(str(self.outside_dir))}", token=self.token)
        self.assertEqual(code, 200)
        r_out = json.loads(raw)
        self.assertTrue(r_out["exists"] and r_out["is_dir"] and not r_out["under_roots"])
        self.assertEqual(r_out["suggested_root"], str(self.outside_parent))
        self.assertFalse(r_out["protected"])

        # 3) Nonexistent path
        missing = self.base / "no_such_dir"
        r_miss = json.loads(http_req(self.port, "GET", f"/api/fs/resolve?path={quote(str(missing))}", token=self.token)[2])
        self.assertFalse(r_miss["exists"])

        # 4) Protected directory (Path.home() and '~')
        r_home = json.loads(http_req(self.port, "GET", "/api/fs/resolve?path=~", token=self.token)[2])
        self.assertEqual(r_home["path"], str(Path.home().resolve()))
        self.assertTrue(r_home["protected"])
        self.assertTrue(r_home["protected_reason"])

        # 5) Add suggested_root + register project
        cur_roots = json.loads(http_req(self.port, "GET", "/api/settings", token=self.token)[2])["roots"]
        code, _, raw = http_req(
            self.port, "PUT", "/api/settings", token=self.token, body={"roots": [*cur_roots, r_out["suggested_root"]]}
        )
        self.assertEqual(code, 200, raw)
        self.assertIn(r_out["suggested_root"], json.loads(raw)["roots"])
        code, _, raw = http_req(self.port, "POST", "/api/projects", token=self.token, body={"path": str(self.outside_dir)})
        self.assertEqual(code, 200, raw)
        self.assertEqual(json.loads(raw)["project"]["path"], str(self.outside_dir))

        # 6) GET /api/fs/pick when osascript/zenity unavailable -> available: false
        with patch.dict(os.environ, PATH=str(self.base / "empty_path")):
            code, _, raw = http_req(self.port, "GET", "/api/fs/pick", token=self.token)
            self.assertEqual(code, 200)
            self.assertFalse(json.loads(raw)["available"])

    def test_2b_and_2c_static_structure_and_role_editor(self):
        html_txt = UI_HTML.read_text(encoding="utf-8")
        views_txt = (UI_DIR / "views.js").read_text(encoding="utf-8")

        # 2-B: #btn-open-dir & #open-dir-dialog gone; .rail-head has 1 button; #od-list inside #new-project-dialog
        self.assertNotIn('id="btn-open-dir"', html_txt)
        self.assertNotIn('id="open-dir-dialog"', html_txt)
        rail_m = re.search(r'<div class="rail-head">(.*?)</div>', html_txt, re.S)
        self.assertIsNotNone(rail_m)
        self.assertEqual(len(re.findall(r"<button\b", rail_m.group(1))), 1)
        np_m = re.search(r'<dialog id="new-project-dialog"[^>]*>(.*?)</dialog>', html_txt, re.S)
        self.assertIsNotNone(np_m)
        self.assertIn('id="od-list"', np_m.group(1))
        self.assertIn('id="np-path-input"', np_m.group(1))

        # 2-C: #start-dialog has no data-wstep; legacy dlg-impl-* & rd-impl-* removed; RoleEditor.mount used 3 times; preflight in #more-popover
        self.assertNotIn("data-wstep", html_txt)
        self.assertTrue((UI_DIR / "role-editor.js").is_file())
        self.assertNotIn('id="dlg-impl-cli"', html_txt)
        self.assertNotIn('id="rd-impl-cli"', html_txt)
        mounts = re.findall(r"D\.RoleEditor\.mount\(", views_txt)
        self.assertGreaterEqual(len(mounts), 6, "Expected RoleEditor.mount for both roles in all 3 places (6 calls)")
        more_m = re.search(r'<div id="more-popover"[^>]*>(.*?)</div>', html_txt, re.S)
        self.assertIsNotNone(more_m)
        self.assertIn("预检", more_m.group(1))


class Stage3AcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = Path(self.td.name).resolve()
        self.duet_home = self.base / "home_duet"
        self.ws_root = self.base / "workspaces"
        self.wd = self.ws_root / "demo"
        self.wd.mkdir(parents=True)
        (self.wd / "PLAN.md").write_text("# Demo\nImplement.\n## 验收\npython3 -m unittest\n", encoding="utf-8")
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
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.manager.shutdown_all()
        self.srv.shutdown()
        self.srv.server_close()
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.td.cleanup()

    def test_3a_and_3b_and_3d_static_checks(self):
        html_txt = UI_HTML.read_text(encoding="utf-8")
        css_txt = (UI_DIR / "workspace.css").read_text(encoding="utf-8")

        # 3-A: removed entrypoints and exactly 5 buttons in #more-popover
        self.assertNotIn('id="btn-open-live"', html_txt)
        self.assertNotIn('id="btn-open-log"', html_txt)
        self.assertNotIn("role-log", html_txt)
        more_m = re.search(r'<div id="more-popover"[^>]*>(.*?)</div>', html_txt, re.S)
        self.assertIsNotNone(more_m)
        self.assertEqual(len(re.findall(r"<button\b", more_m.group(1))), 5)

        # 3-B: zero deprecated glossary terms
        self.assertEqual(scan_ui_glossary(_all_ui_files()), [])

        # 3-D: .sky not in <header> and hidden in header via CSS; drawer width min(720px, 60vw)
        header_m = re.search(r"<header>(.*?)</header>", html_txt, re.S)
        self.assertIsNotNone(header_m)
        self.assertNotIn('class="swift-only sky"', header_m.group(1))
        self.assertIn("header .sky { display: none", css_txt)
        self.assertIn("min(720px, 60vw)", html_txt)

    def test_3c_history_includes_current_finished_task(self):
        code, _, _ = http_req(self.port, "POST", f"/api/p/{self.pid}/run", token=self.token, body={"plan": "PLAN.md"})
        self.assertEqual(code, 202)
        poll_status(lambda: json.loads(http_req(self.port, "GET", f"/api/p/{self.pid}/state", token=self.token)[2]), "done", timeout=12)

        # Before archiving: first history item has current=True
        items1 = json.loads(http_req(self.port, "GET", f"/api/p/{self.pid}/history", token=self.token)[2])["items"]
        self.assertGreaterEqual(len(items1), 1)
        self.assertTrue(items1[0].get("current"))
        self.assertEqual(items1[0]["status"], "done")

        # After archiving: current disappears and archived count grows by 1
        self.assertEqual(http_req(self.port, "POST", f"/api/p/{self.pid}/reset", token=self.token, body={})[0], 200)
        items2 = json.loads(http_req(self.port, "GET", f"/api/p/{self.pid}/history", token=self.token)[2])["items"]
        self.assertEqual(len(items2), 1)
        self.assertFalse(items2[0].get("current"))
        self.assertEqual(items2[0]["status"], "done")

    def test_3d_plan_editor_cancel_dirty_vs_clean(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        js = r"""
const fs = require('fs');
const viewsSrc = fs.readFileSync('ui/views.js', 'utf8');
// Verify cancelEditPlan logic directly via isolated function extraction
let editing = true, planDirty = false, planSavedText = 'original', confirmCalls = 0, confirmResult = true;
const editor = { value: 'original', hidden: false, focus() {} };
const preview = { textContent: '' };
const setMarkdown = (el, t) => { el.textContent = t; };
const setPlanDirty = (d) => { planDirty = d; };
const editPlan = (on) => { editing = Boolean(on); editor.hidden = !editing; };
const confirmModal = async () => { confirmCalls++; return confirmResult; };
const $ = (id) => id === 'plan-editor' ? editor : preview;

const m = viewsSrc.match(/async function cancelEditPlan\(\) \{[\s\S]*?\n  \}/);
if (!m) throw new Error('cancelEditPlan not found');
eval(m[0]);

(async () => {
  // Clean cancel: exits immediately without confirm
  await cancelEditPlan();
  if (editing !== false || confirmCalls !== 0) throw new Error('Clean cancel failed');

  // Dirty cancel (user declines): stays editing
  editing = true; editor.hidden = false; planDirty = true; editor.value = 'modified'; confirmResult = false;
  await cancelEditPlan();
  if (editing !== true || confirmCalls !== 1 || editor.value !== 'modified') throw new Error('Dirty cancel decline failed');

  // Dirty cancel (user confirms): restores saved text and exits
  confirmResult = true;
  await cancelEditPlan();
  if (editing !== false || confirmCalls !== 2 || editor.value !== 'original' || planDirty !== false) throw new Error('Dirty cancel confirm failed');
  console.log('STAGE3D_CANCEL_OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
        r = subprocess.run([node, "-e", js], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("STAGE3D_CANCEL_OK", r.stdout)


class Stage4AcceptanceTest(unittest.TestCase):
    def test_4a_idle_dot_color_and_progress_rounding(self):
        ws_css = (UI_DIR / "workspace.css").read_text(encoding="utf-8")
        html_txt = UI_HTML.read_text(encoding="utf-8")
        # Idle dot rules must NOT use --fail-*
        for pat in (r'\[data-status="idle"\][^{]*\{[^}]*--fail-', r'\[data-state="idle"\][^{]*\{[^}]*--fail-'):
            self.assertIsNone(re.search(pat, ws_css + "\n" + html_txt))
        # plan-progress.js uses Math.round (2/3 -> 67%)
        pp_txt = (UI_DIR / "plan-progress.js").read_text(encoding="utf-8")
        self.assertIn("Math.round(100 * done / total)", pp_txt)
        self.assertNotIn("Math.floor(100 * done / total)", pp_txt)

    def test_4b_no_catch_error_toasts_and_notify_error_behavior(self):
        # Static scan: zero direct toast(e.message) / toast(err.message) calls in ui/
        for f in _all_ui_files():
            txt = f.read_text(encoding="utf-8")
            hits = re.findall(r"toast\([^)]*\b(?:e|err)\.message\b", txt)
            self.assertEqual(hits, [], f"Direct error toast in {f.name}: {hits}")

        # DOM harness check for D.notifyError with and without near
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        js = r"""
const { getEl } = require('./tests/ui_harness.js');
const D = window.Duet;
const nearEl = getEl('np-error');
nearEl.hidden = true;
D.notifyError(new Error('表单错误'), { near: 'np-error' });
if (nearEl.hidden !== false || nearEl.textContent !== '表单错误') throw new Error('near notifyError failed');

const banner = getEl('error-banner');
banner.hidden = true;
D.notifyError(new Error('全局错误'));
if (banner.hidden !== false || getEl('error-banner-msg').textContent !== '全局错误') throw new Error('global notifyError failed');
console.log('STAGE4B_OK');
"""
        r = subprocess.run([node, "-e", js], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("STAGE4B_OK", r.stdout)

    def test_4c_readme_and_dev_docs(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("会先停止当前服务及其任务", readme)
        self.assertIn("restart.command", readme)
        dev_doc = ROOT / "docs" / "DEV.md"
        self.assertTrue(dev_doc.is_file())
        dev_txt = dev_doc.read_text(encoding="utf-8")
        self.assertIn("10 GB", dev_txt)
        self.assertIn("web-qa", dev_txt)


if __name__ == "__main__":
    unittest.main()
