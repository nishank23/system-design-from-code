"""Replay a prospective card in a clean exported whoami source tree."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
WORKFLOW = HERE.parents[1] / "system-design-from-code/scripts/card_run.py"


def load(path):
    return json.loads(path.read_text())


def save(path, obj):
    path.write_text(json.dumps(obj, indent=2) + "\n")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("repo", type=Path, help="git archive of the pinned source (no .git), plus compose.yaml")
    p.add_argument("out", type=Path, help="new run directory")
    p.add_argument("--sample", type=Path, help="three low-load CPU windows, for the second forecast")
    args = p.parse_args()
    repo, out = args.repo.resolve(), args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    model = load(HERE / "source-only/model.json")
    cpu = model["components"][0]
    if args.sample:
        rows = load(args.sample)
        if len(rows) != 3 or any(r["failed_ratio"] or r["dropped"] or r["requests"] <= 0 or
                                 not 0 < r["after_ns"] - r["before_ns"] <= 1e9 for r in rows):
            p.error("the three valid low-load windows required by the protocol were not supplied")
        source = "observations/low-load.json"
        (repo / source).parent.mkdir(exist_ok=True)
        shutil.copy2(args.sample, repo / source)
        windows = [(r["after_ns"] - r["before_ns"]) / 1e6 / r["requests"] for r in rows]
        mean = sum(r["after_ns"] - r["before_ns"] for r in rows) / 1e6 / sum(r["requests"] for r in rows)
        del cpu["ranges"]
        cpu.update(basis="measured", cpu_ms=mean, cpu_source=source)
    def run(action):
        subprocess.run([sys.executable, "-B", WORKFLOW, action, "--repo", repo, "--out", out], check=True)
    run("start")
    coverage = load(out / "infra-coverage.json")
    for entry in coverage["files"]:
        (repo / entry["path"]).read_text()
        entry["read_status"] = "complete"
    save(out / "infra-coverage.json", coverage)
    run("traffic")
    save(out / "model.json", model)
    run("draft")
    doc = load(out / "decision.draft.json")
    card = doc["cards"][0]
    if args.sample:
        card["check_first"].update(what="mean service CPU time per completed request",
                                   source="whoami cgroup CPU and successful request counts", window="the target load window",
                                   threshold={"operator": "below" if card["decision"] != "keep" else "above",
                                              "value": 0.04375, "unit": "ms"},
                                   outcome="retain 0.10 vCPU" if card["decision"] != "keep" else "review CPU capacity")
        if card["decision"] == "change a setting":
            card["change"] = {"path": "compose.yaml:5", "setting": "cpus", "old": "0.10", "new": "0.20"}
            save(out / "next.json", {"steps": [{"title": "Double the CPU quota", "changes": {cpu["name"]: {"limit": 0.2}},
                                                "monthly_cost_delta": None, "cost_status": "unknown"}]})
        save(out / "forecast.json", {"decision": card["decision"], "resource": cpu["name"],
                                     "cpu_ms_per_request": mean, "point_rps": 100/mean,
                                     "transfer_interval_rps": [100/max(windows), 100/min(windows)],
                                     "assumptions": "Same cost per request at saturation as at low load. Same host, endpoint, memory and payload."})
    else:
        card["check_first"].update(source="whoami cgroup CPU delta divided by completed GET /api requests",
                                   window="three 20-second windows at 40 rps after warm-up")
    save(out / "decision.json", doc)
    run("finish")


if __name__ == "__main__":
    main()
