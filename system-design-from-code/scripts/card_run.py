#!/usr/bin/env python3
"""Run the card workflow with the calculator, renderer and artifact checker.

--demo runs it end to end, with no agent, on the docker_postgres test project of a repository checkout
(tests/fixtures/docker_postgres) at 100x its traffic, and prints the decision card.
"""
import argparse
import contextlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile

import capacity_calc
import check_artifacts
import decision_card
import scan_repo
import stage


def mark(out, name, action):
    run = check_artifacts.load(out, "run.json") or {}
    rows = [row for row in run.get("stages", []) if row.get("stage") == name]
    if (action == "start" and not rows) or (action == "end" and rows and not rows[-1].get("end")):
        stage.record(action, name, out)


def draft(out):
    mark(out, "1 read", "end")
    mark(out, "2 traffic", "end")
    mark(out, "3 calculate", "start")
    model = capacity_calc.load(out / "model.json")
    result = capacity_calc.analyze(model)
    path = out / "decision.draft.json"
    capacity_calc.emit_card(model, result, path)
    (out / "capacity.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(path.read_text(encoding="utf-8"), end="")


def project_next(out, card, plan):
    step = check_artifacts.first_step(plan)
    subject = card["component"]
    changes = step.get("changes") if step else None
    if not step or len(plan["steps"]) != 1 or not isinstance(changes, dict) or subject not in changes:
        raise ValueError(f"next.json needs one step with changes for '{subject}'")
    model = capacity_calc.load(out / "model.json")
    capacity_calc.validate_model(model)
    model.pop("endpoints", None)  # Apply the proposal to the compiled components.
    model["components"] = capacity_calc.apply_step(model["components"], step, 1)
    result = capacity_calc.analyze(model)
    target = result["target"]
    if target is None:
        raise ValueError("model.json needs a target before projecting next.json")
    failed = [row for row in target["components"] if row["status"] == "fail"]
    following = max(failed, key=lambda row: row["utilization"])["name"] if failed else result["first_failure"]["component"]
    if following is None:
        return check_artifacts.next_limit("none")
    component = next(c for c in model["components"] if c["name"] == following)
    row = next(row for row in target["components"] if row["name"] == following)
    point = check_artifacts.card_break_point(component, result["baseline"], row, target)
    return check_artifacts.next_limit("known", component, point, bool(failed))


def finish(repo, out):
    path = out / "decision.json"
    document = check_artifacts.load(out, "decision.json")
    cards = document.get("cards") if isinstance(document, dict) else None
    if isinstance(cards, list) and cards and isinstance(cards[0], dict) and cards[0].get("decision") in check_artifacts.CHANGES:
        plan = check_artifacts.load(out, "next.json")
        if plan is not None:
            cards[0]["next_limit"] = project_next(out, cards[0], plan)
            path.write_text(json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    status = decision_card.main([str(path)])
    if status:
        return status
    mark(out, "3 calculate", "end")
    diagnostics = io.StringIO()
    with contextlib.redirect_stdout(diagnostics):
        status = check_artifacts.main(["--repo", str(repo), "--out", str(out), "--mode", "card"])
    if not status:
        print((out / "decision.md").read_text(encoding="utf-8"), end="\n")
    print(diagnostics.getvalue(), end="")
    return status


DEMO = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "docker_postgres"


def demo():
    """The card workflow on a copy of the docker_postgres test project, with the agent's part written in: the model
    it would write, and the change, measurement and plan it would fill into the draft."""
    if not DEMO.is_dir():
        print(f"error: --demo needs a repository checkout; {DEMO} is missing", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "docker_postgres"
        shutil.copytree(DEMO / "repo", repo)
        out = repo / ".scale-plan" / "demo"
        with contextlib.redirect_stdout(io.StringIO()):
            if main(["start", "--repo", str(repo), "--out", str(out)]):
                return 2
            coverage = json.loads((out / "infra-coverage.json").read_text())
            for entry in coverage["files"]:  # the agent reads each file before citing it
                entry["read_status"] = "complete"
            (out / "infra-coverage.json").write_text(json.dumps(coverage, indent=1) + "\n")
            main(["traffic", "--repo", str(repo), "--out", str(out)])
            model = json.loads((DEMO / "artifacts" / "model.json").read_text())
            model["target"] = "100x"
            (out / "model.json").write_text(json.dumps(model, indent=1) + "\n")
            if main(["draft", "--repo", str(repo), "--out", str(out)]):
                return 2
        document = json.loads((out / "decision.draft.json").read_text())
        card = document["cards"][0]
        card["change"] = {"path": "app/db.py:6", "setting": "pool_size", "old": 10, "new": 25}
        card["check_first"].update(what="connections in use at the daily peak", source="pg_stat_activity on the "
                                   "running database", window="the daily peak hour",
                                   threshold={"operator": "above", "value": 8, "unit": "connections"},
                                   outcome="this change is not enough")
        (out / "decision.json").write_text(json.dumps(document, indent=1) + "\n")
        step = {"title": "pool_size 10 to 25 on 4 workers", "changes": {card["component"]: {"limit": 100}},
                "monthly_cost_delta": 0}
        (out / "next.json").write_text(json.dumps({"steps": [step]}) + "\n")
        return main(["finish", "--repo", str(repo), "--out", str(out)])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", nargs="?", choices=("start", "traffic", "draft", "finish"))
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--demo", action="store_true", help="run the docker_postgres test project end to end")
    args = parser.parse_args(argv)
    if args.demo:
        return demo()
    if not (args.action and args.repo and args.out):
        parser.error("give an action with --repo and --out, or --demo")
    repo, out = args.repo.resolve(), args.out.resolve()
    if not repo.is_dir():
        parser.error(f"{repo} is not a directory")
    try:
        if args.action == "start":
            mark(out, "1 read", "start")
            return scan_repo.main([str(repo), "--out", str(out), "--bootstrap", "--brief"])
        if args.action == "traffic":
            mark(out, "1 read", "end")
            mark(out, "2 traffic", "start")
        elif args.action == "draft":
            draft(out)
        else:
            return finish(repo, out)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, AttributeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
