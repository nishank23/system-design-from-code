"""Replay the two archived resource models on pristine whoami source, then inject a test peak."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
WORKFLOW = HERE.parents[2] / "system-design-from-code/scripts/card_run.py"
REVISION = "dec1ed84e37648285d4ddfae911344483c77906b"


def read(path):
    return json.loads(path.read_text())


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def checked_card(repo, out, model, *, followup=False):
    def run(action):
        result = subprocess.run([sys.executable, "-B", WORKFLOW, action, "--repo", repo, "--out", out],
                                capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(f"{action} failed:\n{result.stdout}{result.stderr}")
        return result.stdout

    run("start")
    coverage = read(out / "infra-coverage.json")
    for entry in coverage["files"]:
        (repo / entry["path"]).read_text()
        entry["read_status"] = "complete"
    save(out / "infra-coverage.json", coverage)
    run("traffic")
    save(out / "model.json", model)
    run("draft")
    doc = read(out / "decision.draft.json")
    if followup:
        card = doc["cards"][0]
        assert card["decision"] == "keep"
        result = read(out / "capacity.json")
        row = result["target"]["components"][0]
        peak_at_warning = row["break_range"]["low"] * result["warn_at"] / result["target"]["load_factor"]
        card["check_first"].update(what="Count requests per minute and divide by 60",
                                   source="ingress access logs across all replicas", window="the busiest minute in 7 days",
                                   threshold={"operator": "at least", "value": peak_at_warning, "unit": "rps"},
                                   outcome="recheck headroom at the upper assumed response size")
        save(out / "decision.json", doc)
    print(run("finish"), end="")
    return (out / "decision.md").read_bytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="local whoami Git checkout containing the pinned revision")
    parser.add_argument("out", type=Path, help="new directory for the clean source snapshot and checked cards")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    repo = args.out / "whoami"
    subprocess.run(["git", "clone", "--quiet", "--no-checkout", "--", args.source.resolve(), repo], check=True)
    subprocess.run(["git", "-C", repo, "checkout", "--quiet", "--detach", REVISION], check=True)
    for name in ("original", "retest"):
        print(f"## {name} source-only prompt")
        card = checked_card(repo, args.out / f"{name}-source" / "20261130T000000Z", read(HERE / f"{name}-source.json"))
        assert card == (HERE / f"{name}-card.md").read_bytes()
    supplied = {"load": 0.5, "status": "user-provided",
                "source": "Test operator: 30 requests in the busiest minute over the past seven days."}
    model = read(HERE / "retest-source.json")
    model["baseline"].update(supplied)
    print("## Supplied peak with no deployed ceiling")
    checked_card(repo, args.out / "retest-source/20261130T000001Z", model)
    for name in ("original", "retest"):
        model = read(HERE / f"{name}.json")
        print(f"## {name} archived resource assumptions")
        checked_card(repo, args.out / name / "20261130T000000Z", model)
    print("## Supplied-peak regression")
    model["baseline"].update(supplied)
    checked_card(repo, args.out / "retest/20261130T000001Z", model, followup=True)
    assert not subprocess.check_output(["git", "-C", repo, "status", "--porcelain"])


if __name__ == "__main__":
    main()
