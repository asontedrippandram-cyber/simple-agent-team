"""Project-analysis tools. Discovery, configuration and invocation share this registry."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from ..adapters import ADAPTERS, Agent
from ..common import safe_is_file, search_path


class TextPlanner(Agent):
    """Single-turn tools that send the final answer to stdout."""

    def __init__(self, *args, prefix, **kwargs):
        super().__init__(*args, **kwargs)
        self.prefix = prefix

    def command(self, session, prompt):
        cmd = [*self.prefix, *self.args]
        if self.model:
            cmd.extend(["--model", self.model])
        if self.cli == "zcode":
            return [*cmd, "-p", prompt], None, False
        return cmd, None, True

    def finish(self, stdout_text, res):
        res["text"] = stdout_text.strip()


@dataclass(frozen=True)
class Tool:
    label: str
    args: tuple[str, ...]
    configured_model: bool = False
    aliases: tuple[str, ...] = ()


# Never inherit the unattended implementation role's editing/approval flags.
PLANNER_TOOLS = {
    "codex": Tool("Codex", ("--ephemeral", "--sandbox", "read-only", "-c", 'approval_policy="never"')),
    "claude": Tool("Claude Code", ("--tools", "", "--strict-mcp-config", "--no-session-persistence")),
    "agy": Tool("Antigravity", ("--sandbox", "--mode", "plan", "--disable-slash-commands")),
    "opencode": Tool("OpenCode", ("--agent", "plan"), aliases=("opencode2",)),
    "gemini": Tool("Gemini CLI", ("--approval-mode", "plan")),
    "zcode": Tool("ZCode", ("--mode", "plan", "--no-color", "--no-browser-state"), configured_model=True),
    "codebuddy": Tool(
        "CodeBuddy · WorkBuddy",
        ("--print", "--output-format", "text", "--tools", "", "--strict-mcp-config", "--no-session-persistence"),
        aliases=("cbc",),
    ),
    "dsh": Tool(
        "DeepSeek Harness", ("headless", "--permission-mode", "read-only", "--approval-policy", "never", "-"),
        configured_model=True,
    ),
}

# These two CLIs do not expose a model override for single-turn commands.
CONFIGURED_MODEL = "@configured"
BUNDLES = {
    "dsh": "DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh",
    "codebuddy": "WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/dist/codebuddy-lite-wb.mjs",
    "zcode": "ZCode.app/Contents/Resources/glm/zcode.cjs",
}


def app_dirs():
    return (Path.home() / "Applications", Path("/Applications"))


def planner_command(cli: str) -> list[str]:
    tool = PLANNER_TOOLS[cli]
    path = search_path()
    for name in (cli, *tool.aliases):
        executable = shutil.which(name, path=path)
        if executable:
            return [executable]
    if cli in BUNDLES:
        for root in app_dirs():
            entry = root / BUNDLES[cli]
            if not safe_is_file(entry):
                continue
            if entry.suffix in (".mjs", ".cjs"):
                node = shutil.which("node", path=path)
                if node:
                    return [node, str(entry)]
            elif os.access(entry, os.X_OK):
                return [str(entry)]
    return []


def create_planner(cli: str, model: str, temp: Path, timeout: int = 600) -> Agent:
    tool = PLANNER_TOOLS[cli]
    prefix = planner_command(cli)
    if not prefix:
        raise FileNotFoundError(f"找不到 {tool.label}，请重新扫描本机 AI 工具")
    spec = {
        "bin": prefix[0], "model": "" if tool.configured_model else model,
        "args": list(tool.args), "env": {"PATH": search_path()},
    }
    timeout = max(1, int(timeout or 600))
    if cli in ADAPTERS:
        return ADAPTERS[cli]("planner", spec, temp, temp, timeout)
    agent = TextPlanner("planner", spec, temp, temp, timeout, prefix=prefix)
    agent.cli = cli
    return agent
