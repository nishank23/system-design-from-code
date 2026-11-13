#!/usr/bin/env python3
"""Run one query through `claude -p` with a test skill and show everything Claude did.

Usage: probe.py <description-file> "<query>" [max-turns] [model]

Prints the text Claude wrote and every tool call, so you can see why a skill
did or did not trigger.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from run_trigger_eval import EXTRA_ARGS, make_project

desc_file, query = sys.argv[1], sys.argv[2]
max_turns = sys.argv[3] if len(sys.argv) > 3 else "8"
model = sys.argv[4] if len(sys.argv) > 4 else "claude-opus-5-5"
project = make_project(Path(desc_file).read_text())
env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
try:
    out = subprocess.run(
        ["claude", "-p", query, "--output-format", "stream-json", "--verbose",
         "--model", model, "--max-turns", max_turns, *EXTRA_ARGS],
        cwd=project, env=env, capture_output=True, text=True, timeout=300,
    ).stdout
finally:
    shutil.rmtree(project, ignore_errors=True)
for line in out.splitlines():
    try:
        e = json.loads(line)
    except json.JSONDecodeError:
        continue
    if e.get("type") == "assistant":
        for c in e["message"]["content"]:
            if c.get("type") == "tool_use":
                print("TOOL", c["name"], json.dumps(c["input"])[:150])
            elif c.get("type") == "text":
                print("TEXT", c["text"][:300].replace("\n", " "))
    elif e.get("type") == "result":
        print("RESULT", e.get("subtype"), "turns:", e.get("num_turns"))
