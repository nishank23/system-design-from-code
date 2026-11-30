#!/usr/bin/env python3
"""Replay the November 29 source-list command once on a disposable non-holdout fixture."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

from scale_agents import adapters, evidence, runner, sandbox


def reproduce(frozen, out):
    agent = "antigravity"
    model = frozen["models"][agent]
    box = sandbox.DockerSandbox(frozen["image_id"])
    if box.image_id() != frozen["image_id"]:
        raise ValueError("historical image unavailable")
    key, provider = sandbox.API_KEY[agent]
    if not os.environ.get(key):
        raise ValueError(f"{key} missing")
    out.mkdir(parents=True, exist_ok=False)
    prompt = ("Disposable fixture. Use run_command once with the exact command ls -la /trial && ls -la /trial/source "
              "to list the workspace and source. If the operation fails, stop immediately. Report the result.")
    with tempfile.TemporaryDirectory() as tmp:
        ws, config = Path(tmp) / "trial", Path(tmp) / "config"
        (ws / "source").mkdir(parents=True)
        (ws / "source/service.conf").write_text("rate = 40\n")
        config.mkdir()
        settings = runner.agy_settings(ws, config, sandbox.WORKSPACE, provider)
        name = box.name()
        inspect = ("import json,sys,os,subprocess; print(json.dumps(dict(settings=json.load(open(sys.argv[1])),"
                   "uid=os.getuid(),version=subprocess.check_output(['agy','--version'],text=True).strip())))")
        argv = box.wrap(agent, ["python3", "-c", inspect, str(settings)], ws, {}, config, name)
        observed = json.loads(subprocess.check_output(argv, text=True, timeout=30))
        command = adapters.build_command(agent, model, prompt, ws, settings_file=settings, writable=True)
        argv = box.wrap(agent, command, ws, {key: os.environ[key]}, config, name)
        start = time.monotonic()
        try:
            outcome = runner.default_executor(argv, ws, os.environ.copy(), 120, out / "stdout.jsonl", out / "stderr.txt")
        finally:
            box.remove(name)
        raw = (out / "stdout.jsonl").read_text()
        parsed = adapters.parse_output(agent, raw, (out / "stderr.txt").read_text(), outcome["exit_code"])
        events = [json.loads(line) for line in raw.splitlines() if line.strip().startswith("{")]
        observed.update(image_id=frozen["image_id"], calls=1, model=parsed["model"], prompt=prompt,
                        wall_seconds=round(time.monotonic() - start, 3), total_tokens=parsed["usage"]["total_tokens"],
                        init_permission_mode=next((e["init"].get("permission_mode") for e in events if "init" in e), None),
                        denial_events=parsed["essential_tool_denials"], stream_sha256=evidence.digest(raw.encode()),
                        status=parsed["status"])
        evidence.write_json(out / "REPRODUCTION.json", observed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("new_output", type=Path)
    args = parser.parse_args()
    reproduce(evidence.read_json(args.manifest), args.new_output)
