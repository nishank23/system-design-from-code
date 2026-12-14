"""Read local historical receipts. No load generation, downloads or writes to the evidence."""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "portfolio-demo"
REVISION = "c0097e3d185f738c2d7d64f104d5b3c510f1fbad"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def verify_files(record, root, *, ordered=False):
    entries = []
    for name, expected in record["files"].items():
        path = (root / name).resolve()
        if root.resolve() not in path.parents or sha(path.read_bytes()) != expected:
            raise ValueError(f"File drift in {name}")
        entries.append((name, expected))
    # versions.json records the demo inputs in capture order, the skill in sorted order.
    if sha(json.dumps(entries if ordered else sorted(entries)).encode()) != record["tree_sha256"]:
        raise ValueError(f"Manifest drift under {root}")


def check_config(workers, expected_vus, scratch):
    config = f"workers-{workers}"
    prediction = DEMO / "skill-prediction" / config
    saved = read(prediction / "prediction.json")
    output = prediction / "out"
    capacity = read(output / "capacity.json")
    if read(output / "checks.json")["status"] != "pass":
        raise ValueError(f"{config} historical check did not pass")
    code = ("import capacity_calc,json,sys; "
            "print(json.dumps(capacity_calc.analyze(json.load(sys.stdin))))")
    regenerated = subprocess.check_output([sys.executable, "-B", "-c", code], cwd=scratch / "scripts",
                                          input=(output / "model.json").read_bytes())
    if json.loads(regenerated) != capacity:
        raise ValueError(f"{config} historical capacity replay differs")
    first = capacity["first_failure"]
    failed = next(row["name"] for row in capacity["scenarios"]
                  if any(c["status"] == "fail" for c in row["components"]))
    if not (first["component"] == saved["first_bottleneck"] == "gunicorn sync workers"
            and first["break_load_range"] == saved["break_load_rps"]
            and failed == saved["earliest_failing_scenario_from_capacity_json"] == f"{expected_vus}x"):
        raise ValueError(f"{config} prediction mismatch")
    source = DEMO / "results" / config
    if len(list(source.glob("vus-*-run-*.json"))) != 15:
        raise ValueError(f"{config} expected 15 results")
    failures = []
    for vus in (1, 2, 10, 50, 100):
        count = 0
        for run in (1, 2, 3):
            row = read(source / f"vus-{vus}-run-{run}.json")
            if (row["gunicorn_workers"], row["vus"], row["run"], row["config"]) != (workers, vus, run, config):
                raise ValueError("Misidentified run")
            k6 = row["k6"]
            if k6["duration_seconds"] != 60 or k6["timeout"] != "5s":
                raise ValueError("Changed duration or timeout")
            count += k6["p95_ms"] > 300 or k6["error_rate"] > 0.01
            if (workers, vus) == (2, 100) and (k6["requests"], k6["error_rate"]) != (1000, 1):
                raise ValueError("100 VU collapse no longer matches the record")
        if count >= 2:
            failures.append(vus)
    if not failures or failures[0] != expected_vus:
        raise ValueError(f"{config} observed failure levels {failures}")
    print(f"{config} predicted and observed first failed level {expected_vus} VUs")


def main():
    if not (DEMO / "versions.json").is_file():
        sys.exit("Historical portfolio-demo receipts are absent. Keep the benchmark draft on hold.")
    info = read(DEMO / "versions.json")
    if info["skill"]["repo_commit"] != REVISION:
        raise ValueError("Wrong historical version")
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        skill = tmp / "system-design-from-code"
        tracked = subprocess.check_output(["git", "ls-tree", "-r", "--name-only", REVISION,
                                           "--", skill.name], cwd=ROOT, text=True)
        for rel in tracked.splitlines():
            path = tmp / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(subprocess.check_output(["git", "show", f"{REVISION}:{rel}"], cwd=ROOT))
        if len(tracked.splitlines()) != len(info["skill"]["files"]):
            raise ValueError("Historical package inventory differs")
        verify_files(info["skill"], skill)
        verify_files(info["demo_inputs_given_to_skill"], DEMO, ordered=True)
        verify_files(info["benchmark_harness"], DEMO)
        check_config(2, 50, skill)
        check_config(8, 100, skill)
        results = tmp / "results"
        shutil.copytree(DEMO / "results", results, ignore=shutil.ignore_patterns("summary.json"))
        subprocess.run([sys.executable, "-B", str(DEMO / "bench.py"), "report", str(results)],
                       cwd=tmp, check=True, stdout=subprocess.DEVNULL)
        if read(results / "summary.json") != read(DEMO / "results/summary.json"):
            raise ValueError("Recomputed summary differs")
        print("30 raw runs agree with the summary. Two workers at 100 VUs had 0 successes in 3,000 attempts.")


if __name__ == "__main__":
    main()
