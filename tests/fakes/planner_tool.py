#!/usr/bin/env python3
"""Small CLI protocol fixtures for project analysis, without model calls."""

import json
import os
import sys
from pathlib import Path

cli = Path(sys.argv[0]).name
args = sys.argv[1:]
if "--version" in args:
    print("1.0.0")
elif "--help" in args:
    print("--prompt --permission-mode --print --model <model> Currently supported: (auto, qa-model)")
elif args == ["models"]:
    print("test-agy\tQA Antigravity" if cli == "agy" else "qa/test")
else:
    text = json.loads(Path(os.environ["DUET_FAKE_SCRIPT"]).read_text())["codex"][0]["text"]
    output = Path(os.environ["DUET_FAKE_STATE"])
    via_stdin = cli in ("dsh", "codebuddy")
    prompt = sys.stdin.read() if via_stdin else args.pop()
    if not via_stdin:
        assert len(prompt.encode("utf8")) < 61000
    (output / (cli + ".txt")).write_text(prompt)
    (output / (cli + ".json")).write_text(json.dumps(args))
    if cli == "agy":
        print(json.dumps({"response": text, "status": "SUCCESS"}))
    elif cli == "opencode":
        print(json.dumps({"type": "text", "part": {"text": text}}))
    elif cli == "gemini":
        print(json.dumps({"type": "result", "response": text, "status": "success"}))
    else:
        print(text)
