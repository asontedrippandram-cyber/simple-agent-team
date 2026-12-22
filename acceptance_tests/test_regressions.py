"""针对评审中发现的问题补充的回归测试（完整流程级别）。"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import duet  # noqa: E402
import duet_projects as dp  # noqa: E402
import duet_server  # noqa: E402
from duet_core.projects import envdetect, store  # noqa: E402
from duet_testutil import (  # noqa: E402
    FAKES,
    SSECollector,
    fake_script,
    http_req,
    init_fake_project,
    poll_status,
    run_cli,
)


def write_script(wd: Path, steps: dict) -> Path:
    path = wd / "script.json"
    path.write_text(json.dumps(steps), encoding="utf-8")
    return path


def patch_config(wd: Path, **values) -> None:
    cfg_path = wd / ".duet" / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg.update(values)
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")


def read_state(wd: Path) -> dict:
    return json.loads((wd / ".duet" / "state.json").read_text(encoding="utf-8"))


def read_events(wd: Path) -> list[dict]:
    return duet.read_events(wd / ".duet")


def fake_call_count(wd: Path, cli: str) -> int:
    return int((wd / ".duet-fake" / f"{cli}.count").read_text(encoding="utf-8"))


def git(wd: Path, *args: str, env: dict | None = None) -> str:
    return subprocess.run(["git", *args], cwd=wd, capture_output=True, text=True, check=True, env=env).stdout.strip()


class EngineRegressionTest(unittest.TestCase):
    def test_plan_is_frozen_when_task_starts(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            env = init_fake_project(wd, FAKES / "scenario_blocked.json")
            r = run_cli(wd, env, "run", "PLAN.md")
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            frozen = read_state(wd)["plan_text"]
            self.assertEqual(frozen, (wd / "PLAN.md").read_text(encoding="utf-8"))
            self.assertEqual((wd / ".duet" / "plan.md").read_text(encoding="utf-8"), frozen)
            self.assertIn(
                "## 方案（.duet/plan.md）", (wd / ".duet" / "rounds" / "R01-implementer.in.md").read_text(encoding="utf-8")
            )

            # 任务停下后改写方案文件，再续跑：状态里的方案仍是任务开始时的版本
            (wd / "PLAN.md").write_text("# 完全不同的新方案\n", encoding="utf-8")
            r2 = run_cli(wd, env, "run", "--note", "按原方案继续")
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            self.assertEqual(read_state(wd)["plan_text"], frozen)

    def test_transient_cli_failure_is_retried_automatically(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            script = write_script(
                wd,
                {
                    "claude": [
                        {"text": "", "exit": 1, "stderr": "HTTP 429 Too Many Requests"},
                        {"text": "ok\nSTATUS: READY", "sleep": 0.02},
                    ],
                    "codex": [{"text": "TESTS: READY", "sleep": 0.02}, {"text": "VERDICT: PASS", "sleep": 0.02}],
                },
            )
            env = init_fake_project(wd, script)
            patch_config(wd, retry_delay_sec=0)
            r = run_cli(wd, env, "run", "PLAN.md")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(read_state(wd)["status"], "done")
            warnings = [e["message"] for e in read_events(wd) if e["type"] == "warning"]
            self.assertTrue(any("自动重试" in m and "429" in m for m in warnings), warnings)
            self.assertEqual(fake_call_count(wd, "claude"), 2)
            self.assertNotIn("自动重试", "".join(p.read_text(encoding="utf-8") for p in (wd / ".duet" / "rounds").glob("*.md")))

    def test_fatal_cli_failure_is_not_retried(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            script = write_script(
                wd,
                {
                    "claude": [
                        {"text": "", "exit": 1, "stderr": "401 Unauthorized: invalid api key"},
                        {"text": "never reached\nSTATUS: READY"},
                    ],
                    "codex": [{"text": "TESTS: READY"}],
                },
            )
            env = init_fake_project(wd, script)
            patch_config(wd, retry_delay_sec=0)
            r = run_cli(wd, env, "run", "PLAN.md")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual(read_state(wd)["status"], "error")
            self.assertEqual(fake_call_count(wd, "claude"), 1)
            self.assertFalse(any("自动重试" in e.get("message", "") for e in read_events(wd)))

    def test_turn_timeout_marks_error(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            script = write_script(
                wd,
                {
                    "claude": [{"text": "slow\nSTATUS: READY", "sleep": 20}],
                    "codex": [{"text": "TESTS: READY"}],
                },
            )
            env = init_fake_project(wd, script)
            patch_config(wd, turn_timeout_sec=1)
            t0 = time.time()
            r = run_cli(wd, env, "run", "PLAN.md")
            self.assertLess(time.time() - t0, 15)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            st = read_state(wd)
            self.assertEqual(st["status"], "error")
            self.assertIn("超时", st["last_error"]["message"])

    def test_fresh_archives_previous_task(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            env = init_fake_project(wd, FAKES / "scenario_pass.json")
            self.assertEqual(run_cli(wd, env, "run", "PLAN.md").returncode, 0)
            first_plan = (wd / ".duet" / "rounds" / "R01-implementer.in.md").read_bytes()
            r = run_cli(wd, env, "run", "PLAN.md", "--fresh")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("旧记录已归档到", r.stdout)
            archives = list((wd / ".duet" / "archive").iterdir())
            self.assertEqual(len(archives), 1)
            self.assertEqual(json.loads((archives[0] / "state.json").read_text(encoding="utf-8"))["status"], "done")
            self.assertTrue((archives[0] / "events.jsonl").is_file())
            self.assertTrue((archives[0] / "plan.md").is_file())
            self.assertEqual(read_state(wd)["status"], "done")
            self.assertEqual([e["seq"] for e in read_events(wd)], list(range(1, len(read_events(wd)) + 1)))
            # 新任务重新从第 1 轮开始，而不是续用旧会话
            self.assertEqual((wd / ".duet" / "rounds" / "R01-implementer.in.md").read_bytes(), first_plan)
            self.assertEqual(fake_call_count(wd, "claude"), 2)


class GitCheckpointTest(unittest.TestCase):
    def _init_repo(self, wd: Path) -> None:
        git(wd, "init", "-q")
        git(wd, "config", "user.name", "Alice")
        git(wd, "config", "user.email", "alice@example.com")
        git(wd, "commit", "-q", "--allow-empty", "-m", "init")

    def test_staged_changes_become_their_own_commit_with_user_identity(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            self._init_repo(wd)
            (wd / "a.txt").write_text("a\n", encoding="utf-8")
            git(wd, "add", "a.txt")
            (wd / "b.txt").write_text("b\n", encoding="utf-8")
            (wd / ".duet").mkdir()
            (wd / ".duet" / "state.json").write_text("{}", encoding="utf-8")

            res = dp.git_quick_commit(wd)
            self.assertTrue(res["committed"], res)
            self.assertEqual(res["commits"], 2)
            log = git(wd, "log", "--reverse", "--format=%an|%s").splitlines()
            self.assertEqual(log, ["Alice|init", "Alice|checkpoint: staged changes before duet", "Alice|checkpoint before duet"])
            # 原本刻意分开暂存的改动单独成一个提交
            self.assertEqual(git(wd, "show", "--name-only", "--format=", "HEAD~1").split(), ["a.txt"])
            self.assertEqual(git(wd, "show", "--name-only", "--format=", "HEAD").split(), ["b.txt"])
            self.assertEqual(git(wd, "status", "--porcelain"), "")

    def test_placeholder_identity_only_when_git_has_no_identity(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            git(wd, "init", "-q")
            (wd / "a.txt").write_text("a\n", encoding="utf-8")
            real_run = subprocess.run
            commits = []

            def fake_run(cmd, **kw):
                if cmd[0] == "git" and "commit" in cmd:
                    commits.append(cmd)
                    if len(commits) == 1:  # 模拟仓库既无配置身份、也推断不出系统身份
                        return subprocess.CompletedProcess(cmd, 128, "", "Please tell me who you are")
                return real_run(cmd, **kw)

            with mock.patch.object(store.subprocess, "run", fake_run):
                res = dp.git_quick_commit(wd)
            self.assertEqual(res["commits"], 1)
            self.assertEqual(len(commits), 2)
            self.assertIn("user.name=duet", commits[1])


class EnvMaskTest(unittest.TestCase):
    def test_secret_env_values_are_masked_and_preserved_on_save(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            dp.write_config(
                wd,
                {
                    "implementer": {
                        "cli": "claude",
                        "env": {"ANTHROPIC_AUTH_TOKEN": "sk-secret-123", "MAGPIE_ROUTE": "deepseek-v3"},
                    }
                },
            )
            served = dp.read_config(wd)["implementer"]["env"]
            self.assertEqual(served, {"ANTHROPIC_AUTH_TOKEN": dp.ENV_MASK, "MAGPIE_ROUTE": "deepseek-v3"})

            def on_disk() -> dict:
                return json.loads((wd / ".duet" / "config.json").read_text(encoding="utf-8"))["implementer"]["env"]

            self.assertEqual(on_disk()["ANTHROPIC_AUTH_TOKEN"], "sk-secret-123")
            # 把接口返回的配置原样提交：密钥保留，其他值更新
            dp.write_config(wd, {"implementer": {"cli": "claude", "env": {**served, "MAGPIE_ROUTE": "kimi"}}})
            self.assertEqual(on_disk(), {"ANTHROPIC_AUTH_TOKEN": "sk-secret-123", "MAGPIE_ROUTE": "kimi"})
            # 界面把占位符显示成圆点后原样提交：同样保留
            dp.write_config(wd, {"implementer": {"cli": "claude", "env": {"ANTHROPIC_AUTH_TOKEN": "••••••••"}}})
            self.assertEqual(on_disk()["ANTHROPIC_AUTH_TOKEN"], "sk-secret-123")
            # 删除这一行即删除变量
            dp.write_config(wd, {"implementer": {"cli": "claude", "env": {}}})
            self.assertNotIn("env", json.loads((wd / ".duet" / "config.json").read_text(encoding="utf-8"))["implementer"])
            # 占位符没有对应的已保存值
            with self.assertRaises(dp.StoreError):
                dp.write_config(wd, {"verifier": {"cli": "codex", "env": {"SOME_API_KEY": dp.ENV_MASK}}})


class EnvCacheTest(unittest.TestCase):
    def test_project_scoped_detection_is_cached_until_forced(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            dp.detect_env(workdir=wd, force=True)
            calls = []
            real = envdetect._probe_binary

            def counting(name):
                calls.append(name)
                return real(name)

            with mock.patch.object(envdetect, "_probe_binary", counting):
                dp.detect_env(workdir=wd)
                dp.detect_env(workdir=wd, cfg=duet.DEFAULT_CONFIG)
                self.assertEqual(calls, [], "带项目目录的检测应命中缓存")
                dp.detect_env(workdir=wd, force=True)
                self.assertTrue(calls, "force=1 应重新探测")
                calls.clear()
                dp.detect_env(workdir=wd / "another-project")
                self.assertTrue(calls, "不同项目不应共用缓存")


class SSEResetTest(unittest.TestCase):
    def test_reset_is_announced_to_sse_clients_and_seq_restarts(self):
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            env = init_fake_project(wd, FAKES / "scenario_pass.json")
            with fake_script(env["DUET_FAKE_SCRIPT"], env["DUET_FAKE_STATE"]):
                srv = duet_server.create_server(wd, host="127.0.0.1", port=0)
                port, token = srv.actual_port, srv.token
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                sse = SSECollector(port, token, since=0).start()
                try:

                    def state() -> dict:
                        return json.loads(http_req(port, "GET", "/api/state", token=token)[2])

                    self.assertEqual(http_req(port, "POST", "/api/run", token=token, body={"plan": "PLAN.md"})[0], 202)
                    poll_status(state, "done")
                    self.assertEqual(http_req(port, "POST", "/api/reset", token=token, body={})[0], 200)
                    sse.wait_for(lambda f: f.get("event") == "reset")
                    self.assertEqual(http_req(port, "POST", "/api/run", token=token, body={"plan": "PLAN.md"})[0], 202)
                    poll_status(state, "done")
                    finished = [f for f in sse.frames if f.get("event") == "run_finished" and f["json"].get("status") == "done"]
                    self.assertEqual(len(finished), 2)
                    idx = next(i for i, f in enumerate(sse.frames) if f.get("event") == "reset")
                    seqs = [f["json"]["seq"] for f in sse.frames[idx + 1 :]]
                    self.assertEqual(seqs, list(range(1, len(seqs) + 1)))
                    reset_data = sse.frames[idx]["json"]
                    self.assertEqual((reset_data["seq"], reset_data["type"]), (0, "reset"))
                finally:
                    sse.stop()
                    srv.controller.shutdown()
                    srv.shutdown()
                    srv.server_close()
                    th.join(timeout=3)


class UIBannerDraftTest(unittest.TestCase):
    def test_typing_survives_banner_rerender(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        js = r"""
const { Elem, getEl } = require('./tests/ui_harness.js');
const D = window.Duet;
const waiting = {status: 'waiting', checks: [], waiting: {desc: 'd', to: 'verifier', round: 1, stage_switch: false}};
const banner = () => getEl('next-banner');
const lastInput = (tag) => {
  const rows = banner().children.filter((c) => typeof c === 'object');
  const inline = rows[rows.length - 1];
  const input = inline.children[inline.children.length - 1];
  if (!(input instanceof Elem) || input.tag !== tag) throw new Error(tag + ' not found');
  return input;
};
D._testSetPending({role: 'verifier', msg: 'preview'});
D._testRenderBanner(waiting);
lastInput('input').handlers.input({ target: { value: 'my draft note' } });
// 状态刷新导致的重绘不能清空输入
D._testRenderBanner(waiting);
if (lastInput('input').value !== 'my draft note') throw new Error('draft lost after rerender');
// 点击「展开待发消息」只是重绘，同样不能清空输入
const buttons = [];
(function walk(n) {
  for (const c of n.children) {
    if (typeof c !== 'object') continue;
    if (c.tag === 'button') buttons.push(c);
    walk(c);
  }
})(banner());
const toggle = buttons.find((b) => b.textContent.includes('展开待发消息'));
if (!toggle) throw new Error('toggle button not found');
toggle.handlers.click();
if (lastInput('input').value !== 'my draft note') throw new Error('draft lost after toggling pending preview');
// 离开等待状态后草稿才清空
D._testRenderBanner({status: 'stopped', stage: 1, round: 1, pending: {role: 'verifier'}});
D._testRenderBanner(waiting);
if (lastInput('input').value !== '') throw new Error('draft should be cleared after leaving waiting');
// 受阻回复框同理
D._testRenderBanner({status: 'blocked', blocked_role: 'implementer', blocked_tail: 'x'});
lastInput('textarea').handlers.input({ target: { value: 'my reply' } });
D._testRenderBanner({status: 'blocked', blocked_role: 'implementer', blocked_tail: 'x'});
if (lastInput('textarea').value !== 'my reply') throw new Error('reply draft lost');
// 方案被改动的提示只出现在可以「继续」的状态
D._testRenderBanner({status: 'stopped', stage: 1, round: 1, pending: {role: 'verifier'}, plan_edited: true});
if (!banner().textContent.includes('方案文件在任务开始后被修改')) throw new Error('plan_edited hint missing');
D._testRenderBanner({status: 'done', round: 1, usage: {}, stage_log: [], plan_edited: true});
if (banner().textContent.includes('方案文件在任务开始后被修改')) throw new Error('plan_edited hint shown for done');
console.log('BANNER_DRAFT_OK');
"""
        r = subprocess.run([node, "-e", js], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("BANNER_DRAFT_OK", r.stdout)


if __name__ == "__main__":
    unittest.main()
