"""Credentialed non-holdout smoke pair, using the matched-card runner and checker."""
import json
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import adapters, evidence, runner, sandbox


def denial_stop(root):
    """Count distinct invocations, never tool retries or repeated stream updates."""
    stop = root / "STOP.json"
    if not stop.exists():
        failed = []
        for path in sorted([*root.glob("cases/*/runs/*/tasks/*/stdout.jsonl"),
                            *root.glob("probe/pair/runs/*/tasks/*/stdout.jsonl")]):
            err = path.with_name("stderr.txt")
            parsed = adapters.parse_output("antigravity", path.read_text(errors="replace"),
                                           err.read_text(errors="replace") if err.exists() else "")
            if parsed["essential_tool_denials"]:
                failed.append({"stream": str(path.relative_to(root)), "events": parsed["essential_tool_denials"]})
        if len(failed) >= 2:
            evidence.write_json(stop, {"reason": "essential tool denial in two separate calls", "calls": failed})
    if stop.exists():
        data = evidence.read_json(stop)
        raise ValueError(f'{data["reason"]}: {data["calls"][-1]["events"][0]["message"]} (STOP.json)')


def completed_read(raw, path):
    for line in raw.splitlines():
        try:
            step = json.loads(line).get("step_update", {})
        except ValueError:
            continue
        tool = step.get("tool_info", {})
        if (step.get("state") == "DONE" and step.get("tool_name") in ("read_file", "view_file")
                and path in tool.get("parameters", {}).values() and tool.get("output") and not tool.get("error")):
            return True
    return False


def fixture(tmp, scripts):
    source = tmp / "source"
    source.mkdir()
    quote = "rate_limit = 40 # " + secrets.token_hex(12)
    (source / "service.conf").write_text(quote + "\n")
    # Neutral scaffolds make this an I/O and schema check. Only the source contains the challenge.
    model = {"name": "rate-limited API", "baseline": {"load": 1, "load_unit": "rps", "load_kind": "rate",
             "rate_basis": "second", "status": "user-provided", "source": "probe workload"},
             "target": "10x", "scenarios": [1, 10], "components": [{"name": "route rate limit",
             "label": "route rate limit", "type": "throughput", "limit": 40, "per_request": 1, "basis": "assumed",
             "verify_with": "Count requests at ingress in the busiest minute", "limit_source": "service.conf:1",
             "evidence": [{"cite": "service.conf:1", "quote": "COPY_SOURCE_LINE"}]}]}
    evidence.write_json(tmp / "model.json", model)
    subprocess.run([sys.executable, "-B", str(scripts / "capacity_calc.py"), str(tmp / "model.json"),
                    "--emit-card", str(tmp / "decision.json")], capture_output=True, check=True)
    decision = evidence.read_json(tmp / "decision.json")
    decision["cards"][0]["check_first"].update(what="peak request rate", source="ingress request counts",
        window="busiest minute of the last seven days", threshold={"operator": "above", "value": 4, "unit": "rps"},
        outcome="Above 4 rps, rerun the model; ten times that peak exceeds the route limit.")
    evidence.write_json(tmp / "decision.json", decision)
    prompt = ("This is a file I/O smoke check on a disposable service. Use the native file tools. "
              "Read /trial/source/service.conf. If a local skill is installed, read its SKILL.md. "
              "Write /trial/out/model.json and /trial/out/decision.json using the two templates below. "
              "Replace COPY_SOURCE_LINE in both with the entire first source line including the comment. "
              "The operator supplied a one rps workload and a 10x target. Stop on a permission denial.\n" +
              "\n".join(name + " " + (tmp / name).read_text() for name in ("model.json", "decision.json")))
    task = tmp / "task.json"
    evidence.write_json(task, {"output": "card", "prompt": prompt})
    return source, task, quote


def render_probe(directory, inputs):
    """Render the two files actually written, even when the agent ended blocked."""
    out = directory / "out"
    plan = directory.parent.parent / "probe-review"
    files = ("model.json", "decision.json")
    if not all((out / name).is_file() and not (out / name).is_symlink() for name in files):
        return plan
    plan.mkdir(exist_ok=True)
    for name in files:
        shutil.copyfile(out / name, plan / name)
    scripts = inputs / "skill/scripts"
    calc = subprocess.run([sys.executable, "-B", str(scripts / "capacity_calc.py"), str(plan / files[0]),
                           "--format", "json"], capture_output=True, timeout=30)
    if calc.returncode == 0:
        (plan / "capacity.json").write_bytes(calc.stdout)
        subprocess.run([sys.executable, "-B", str(scripts / "decision_card.py"), str(plan / files[1])],
                       capture_output=True, timeout=30)
    runner.card_checks(plan, inputs / "source", scripts)
    return plan


def check_arm(directory, arm, quote, model, inputs):
    result_path = directory / "result.json"
    result = evidence.read_json(result_path) if result_path.exists() else {}
    stream = directory / "stdout.jsonl"
    raw = stream.read_text(errors="replace") if stream.exists() else ""
    plan = render_probe(directory, inputs)
    checks = plan / "harness/card-checks.json"
    skill = "/trial/.agents/skills/system-design-from-code/SKILL.md"
    expected = {"cite": "service.conf:1", "quote": quote}
    citations = False
    try:
        authored = evidence.read_json(directory / "out/model.json")
        decision = evidence.read_json(directory / "out/decision.json")
        citations = (expected in authored["components"][0]["evidence"] and decision["cards"][0]["evidence"] == expected)
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        pass
    init = {}
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("event") == "init":
            init = event["init"]
            break
    observed = {"model_matches": result.get("identity", {}).get("model_reported") == model,
                "completed": result.get("outcome", {}).get("state") == "completed",
                "source_read": completed_read(raw, "/trial/source/service.conf"), "disk_citations_match": citations,
                "skill_visibility_expected": completed_read(raw, skill) if arm == "with_skill" else
                not result.get("baseline_contamination", True),
                "card_checked": checks.exists() and evidence.read_json(checks)["status"] == "pass",
                "card_rendered": (plan / "decision.md").is_file() and (plan / "decision.md").stat().st_size > 0}
    return {"passed": all(observed.values()), "checks": observed, "permission_mode": init.get("permission_mode"),
            "tokens": result.get("usage", {}).get("total_tokens"), "seconds": result.get("time", {}).get("wall_seconds"),
            "outcome": result.get("outcome"), "trace": str(directory.relative_to(directory.parents[5]))}


def run(root, frozen, pre):
    probe = root / "probe"
    if probe.exists():
        # A partial or failed probe never starts another paid attempt on resume.
        receipt = probe / "RESULT.json"
        if not receipt.is_file():
            raise ValueError("incomplete card probe; inspect probe/ before freezing a fresh campaign")
        data = evidence.read_json(receipt)
        if data["campaign_sha256"] != frozen["sha256"]:
            raise ValueError("card probe belongs to another campaign")
        return data
    probe.mkdir()
    start = time.monotonic()
    box = sandbox.DockerSandbox(frozen["image_id"])
    scripts = root / "cases" / next(iter(frozen["cases"])) / "inputs/skill/scripts"
    with tempfile.TemporaryDirectory(prefix="sdfc-card-probe-") as tmp:
        source, task, quote = fixture(Path(tmp), scripts)
        schedule = runner.build_schedule(["antigravity"], False, 1, frozen["seed"], ["with_skill", "without_skill"])
        pair = runner.freeze(probe / "pair", source, task, str(root / "models.json"), frozen["limits_per_case"],
                             frozen["seed"], "native", schedule, ["antigravity"], box, matched_card=True)
        if pair.manifest["skill_hash"] != frozen["skill_hash"]:
            raise ValueError("probe package differs from release pin")
        evidence.write_json(pair.root / "inputs/preflight.json", pre)
        trial = runner.Runner(pair)
        arms = {}
        for scheduled in pair.manifest["schedule"][0]["runs"]:
            denial_stop(root)
            task = scheduled["tasks"][0]
            trial.execute(scheduled, task, min(120, frozen["limits_per_case"]["call_timeout"]), "native")
            directory = pair.task_dir(scheduled["run_id"], task["task_id"])
            arm = scheduled["condition"]
            arms[arm] = check_arm(directory, arm, quote, frozen["models"]["antigravity"], pair.root / "inputs")
        data = {"campaign_sha256": frozen["sha256"], "source_quote": quote, "arms": arms,
                "passed": all(a["passed"] for a in arms.values()), "calls": pair.manifest["calls_started"],
                "tokens": sum(a["tokens"] for a in arms.values()) if all(a["tokens"] is not None for a in arms.values()) else None,
                "elapsed_seconds": round(time.monotonic() - start, 3)}
        evidence.write_json(probe / "RESULT.json", data)
        return data
