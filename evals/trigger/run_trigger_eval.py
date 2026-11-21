#!/usr/bin/env python3
"""Score Claude Code skill routing with synthetic project files and a positive control."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
from selectors import DefaultSelector, EVENT_READ
import shutil
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
SKILL = "system-design-from-code"


def stream_events(stdout, deadline):
    """Read complete NDJSON records without blocking past the trial deadline."""
    pending = b""
    with DefaultSelector() as selector:
        selector.register(stdout, EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise TimeoutError("Claude stream timed out")
            chunk = os.read(stdout.fileno(), 8192)
            pending += chunk
            lines = pending.split(b"\n")
            pending = lines.pop()
            if not chunk and pending:
                lines.append(pending)
            for line in lines:
                if line.strip():
                    yield json.loads(line)
            if not chunk:
                return


def observe(events):
    """Count the target Skill call only after its matching tool result succeeds."""
    tools = []
    calls = set()
    ready = False
    answered = False
    for event in events:
        kind = event["type"]
        subtype = event.get("subtype")
        if kind == "system" and subtype == "init":
            ready = SKILL in event.get("skills", []) and "Skill" in event.get("tools", [])
            if not ready:
                return {"status": "error", "reason": "Target skill or Skill tool missing from Claude init"}
        elif kind in {"assistant", "user"}:
            content = event.get("message", {}).get("content", [])
            if not isinstance(content, list):
                continue
            answered |= kind == "assistant"
            for block in content:
                if kind == "assistant" and block["type"] == "tool_use":
                    tools.append(block["name"])
                    if block["name"] == "Skill" and block.get("input", {}).get("skill") == SKILL:
                        calls.add(block["id"])
                elif kind == "user" and block["type"] == "tool_result" and block["tool_use_id"] in calls:
                    if block.get("is_error"):
                        return {"status": "error", "reason": "Claude rejected the target Skill call", "tools": tools}
                    if ready:
                        return {"status": "hit", "tools": tools}
        elif kind == "result":
            if ready and answered and not calls and not event.get("is_error") and subtype == "success":
                return {"status": "miss", "tools": tools, "termination": subtype}
            if ready and answered and not calls and subtype == "error_max_turns":
                return {"status": "miss", "tools": tools, "termination": subtype}
            reason = event.get("result") or event.get("errors") or subtype
            return {"status": "error", "reason": f"Claude returned {reason!s}"[:600], "tools": tools}
    return {"status": "error", "reason": "Claude closed its stream without a terminal result", "tools": tools}


def run_once(project, query, model, max_turns, timeout):
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    command = [
        "claude", "-p", "--output-format", "stream-json", "--verbose",
        "--model", model, "--max-turns", str(max_turns), "--setting-sources", "project",
        "--strict-mcp-config", "--no-session-persistence", "--tools", "Skill,Read,Glob,Grep",
        "--", query,
    ]
    deadline = time.monotonic() + timeout
    try:
        with tempfile.TemporaryFile() as stderr, subprocess.Popen(
            command, cwd=project, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr
        ) as process:
            try:
                result = observe(stream_events(process.stdout, deadline))
                if result["status"] == "miss":
                    code = process.wait(timeout=max(0, deadline - time.monotonic()))
                    expected_turn_limit = result["termination"] == "error_max_turns" and code == 1
                    if code != 0 and not expected_turn_limit:
                        return {"status": "error", "reason": f"Claude exited {code} after its terminal result"}
                if result["status"] == "error":
                    stderr.seek(0)
                    diagnostic = stderr.read(600).decode(errors="replace").strip()
                    if diagnostic:
                        result["stderr"] = diagnostic
                return result
            finally:
                if process.poll() is None:
                    process.kill()
    except (OSError, ValueError, KeyError, TimeoutError, subprocess.TimeoutExpired) as error:
        return {"status": "error", "reason": str(error)[:600]}


def prepare_project(root, description):
    shutil.copytree(HERE / "fixture", root, dirs_exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    skill = root / ".claude" / "skills" / SKILL / "SKILL.md"
    skill.parent.mkdir(parents=True)
    body = "\n  ".join(description.strip().splitlines())
    skill.write_text(
        f"---\nname: {SKILL}\ndescription: |\n  {body}\n---\n\n"
        "# Trigger evaluation stub\n\nThis project skill is a fixture for measuring routing.\n",
        encoding="utf-8",
    )


def run_cases(project, cases, args):
    rows = [{**case, "trials": [None] * args.runs} for case in cases]
    with ThreadPoolExecutor(args.workers) as pool:
        jobs = {
            pool.submit(run_once, project, row["query"], args.model, args.max_turns, args.timeout): (index, trial)
            for index, row in enumerate(rows)
            for trial in range(args.runs)
        }
        for job in as_completed(jobs):
            if job.cancelled():
                continue
            index, trial = jobs[job]
            outcome = job.result()
            rows[index]["trials"][trial] = outcome
            if outcome["status"] == "error":
                for pending in jobs:
                    pending.cancel()
    return rows


def summarize(rows):
    if any(trial is None or trial["status"] == "error" for row in rows for trial in row["trials"]):
        return None
    positives, negatives = [], []
    for row in rows:
        hits = sum(trial["status"] == "hit" for trial in row["trials"])
        row["rate"] = hits / len(row["trials"])
        row["pass"] = (row["rate"] >= 0.5) == row["should_trigger"]
        (positives if row["should_trigger"] else negatives).append(row)
    return {
        "recall": sum(row["pass"] for row in positives) / len(positives) if positives else None,
        "false_positive_rate": sum(not row["pass"] for row in negatives) / len(negatives) if negatives else None,
        "accuracy": sum(row["pass"] for row in rows) / len(rows),
        "positive_trial_hit_rate": sum(row["rate"] for row in positives) / len(positives) if positives else None,
    }


SHIPPED_SKILL = HERE.parents[1] / "system-design-from-code" / "SKILL.md"


def read_description(path):
    """Description text from a file, or the shipped description in SKILL.md when path is None."""
    if path is not None:
        return path.read_text(encoding="utf-8")
    for line in SHIPPED_SKILL.read_text(encoding="utf-8").splitlines():
        if line.startswith("description:"):
            return line[len("description:"):].strip()
    raise ValueError(f"no description in {SHIPPED_SKILL}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--eval-set", type=Path, default=HERE / "eval-set.json")
    parser.add_argument("--description-file", type=Path, help="default: the description shipped in SKILL.md")
    parser.add_argument("--control-description-file", type=Path, help="default: the description shipped in SKILL.md")
    parser.add_argument("--control-case", type=int, default=6, help="1-based should-trigger case")
    parser.add_argument("--smoke-only", action="store_true")
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--max-turns", type=int, default=8)
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if min(args.runs, args.workers, args.max_turns, args.timeout) < 1:
        parser.error("runs, workers, max-turns and timeout must be positive")
    cases = json.loads(args.eval_set.read_text(encoding="utf-8"))
    if not 1 <= args.control_case <= len(cases) or cases[args.control_case - 1]["should_trigger"] is not True:
        parser.error("control-case must select a should-trigger case")

    description = read_description(args.description_file)
    control_description = read_description(args.control_description_file)
    with tempfile.TemporaryDirectory(prefix="trigger-control-") as path:
        project = Path(path)
        prepare_project(project, control_description)
        query = cases[args.control_case - 1]["query"]
        control = run_once(project, query, args.model, args.max_turns, args.timeout)
    control = {"case": args.control_case, "query": query, **control}
    result = {
        "status": "blocked",
        "model": args.model,
        "settings": "project",
        "runs": args.runs,
        "max_turns": args.max_turns,
        "description": description,
        "control": control,
        "summary": None,
        "rows": [],
    }
    if control["status"] == "hit":
        if args.smoke_only:
            result["status"] = "control-passed"
        else:
            with tempfile.TemporaryDirectory(prefix="trigger-eval-") as path:
                project = Path(path)
                prepare_project(project, description)
                result["rows"] = run_cases(project, cases, args)
            result["summary"] = summarize(result["rows"])
            result["status"] = "valid" if result["summary"] is not None else "invalid"

    output = json.dumps(result, indent=2, ensure_ascii=False)
    if args.out:
        args.out.write_text(output + "\n", encoding="utf-8")
    else:
        print(output)
    if result["status"] in {"blocked", "invalid"}:
        errors = [
            trial["reason"]
            for row in result["rows"]
            for trial in row["trials"]
            if trial is not None and trial["status"] == "error"
        ]
        print(
            json.dumps({"status": result["status"], "control": control, "trial_errors": errors}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
