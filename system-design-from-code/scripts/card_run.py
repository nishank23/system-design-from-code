#!/usr/bin/env python3
"""Run the card workflow with the calculator, renderer and artifact checker.

--demo runs it end to end, with no agent, on the docker_postgres test project of a repository checkout
and a threaded variant at 100x traffic, and prints both checked cards.
"""
import argparse
import contextlib
import io
import json
import re
from pathlib import Path
import shutil
import sys
import tempfile

import capacity_calc
import check_artifacts
import decision_card
import scan_repo
import source_model
import stage
import standalone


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
    (out / "capacity.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    capacity_calc.emit_card(model, result, path)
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
    if not path.exists():
        model = capacity_calc.load(out / "model.json")
        capacity_calc.validate_model(model)
        if model["baseline"]["load"] is None or not model["components"]:
            shutil.copyfile(out / "decision.draft.json", path)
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
    """Run the two example deployments through the same start, traffic, draft and finish commands."""
    for fixture in (DEMO, DEMO.with_name("threaded_postgres")):
        if not (fixture / "card-model.json").is_file():
            print(f"error: --demo needs a repository checkout; missing fixture {fixture}", file=sys.stderr)
            return 2
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / fixture.name
            shutil.copytree(DEMO / "repo", repo)
            if fixture != DEMO:
                shutil.copytree(fixture / "repo", repo, dirs_exist_ok=True)
            print(f"## {fixture.name}\n")
            status = demo_card(repo, fixture)
            if status:
                return status
    return 0


def demo_card(repo, fixture):
    out = repo / ".scale-plan" / "demo"
    with contextlib.redirect_stdout(io.StringIO()):
        if main(["start", "--repo", str(repo), "--out", str(out)]):
            return 2
        coverage = json.loads((out / "infra-coverage.json").read_text())
        for entry in coverage["files"]:  # the agent reads each file before citing it
            entry["read_status"] = "complete"
        (out / "infra-coverage.json").write_text(json.dumps(coverage, indent=1) + "\n")
        main(["traffic", "--repo", str(repo), "--out", str(out)])
        shutil.copy2(fixture / "card-model.json", out / "model.json")
        if main(["draft", "--repo", str(repo), "--out", str(out)]):
            return 2
    document = json.loads((out / "decision.draft.json").read_text())
    card = document["cards"][0]
    components = {c["name"]: c for c in capacity_calc.load(out / "model.json")["components"]}
    pool = next(c for c in components.values() if "checkout_pool" in c)
    topology = pool["checkout_pool"]
    result = capacity_calc.load(out / "capacity.json")
    target = result["target"]
    if card["decision"] == "change a setting":
        sizing = check_artifacts.pool_sizing(pool, components, target=target)
        card["change"] = {"path": "app/db.py:6", "setting": "pool_size", "old": topology["pool_size"],
                          "new": card["change"]["new"] or min(25, sizing.max_pool_size)}
        demand = next(r["demand"] for r in target["components"] if r["name"] == pool["name"])
        pools = topology["workers"] * topology["replicas"]
        new_size = card["change"]["new"]
        configured = pools * (new_size + topology["max_overflow"])
        card["context"] += (f" At the assumed {pool['hold_ms']:g} ms, the target needs {demand:g} slots. "
                            f"{pools} pools of {new_size} supply {configured}.")
        card["check_first"].update(what="peak waiters with all ten slots checked out",
                                   source="SQLAlchemy pool instrumentation per worker", window="the peak hour",
                                   threshold={"operator": "at most", "value": 0, "unit": "waiters"},
                                   outcome="keep the current setting")
        step = {"title": f"pool_size {topology['pool_size']} to {new_size} on {pools} pools", "changes": {card["component"]: {"limit": configured}},
                "monthly_cost_delta": None, "cost_status": "unknown"}
        (out / "next.json").write_text(json.dumps({"steps": [step]}) + "\n")
    elif card["component"] != pool["name"]:
        sizing = check_artifacts.pool_sizing(pool, components, target=target)
        threshold_ms = card["check_first"]["threshold"]["value"]
        card["context"] = (f"the target is {target['load']:g} {target['load_unit']}. At {threshold_ms:g} ms/request, "
                           f"{topology['workers']} workers reach {result['warn_at']:.0%} utilization. {sizing.explanation}")
        card["check_first"].update(source="worker request start and finish times", window="the peak hour")
    (out / "decision.json").write_text(json.dumps(document, indent=1) + "\n")
    return main(["finish", "--repo", str(repo), "--out", str(out)])


def analyze(repo, args):
    if not re.fullmatch(r"[1-9]\d*x", args.target or ""):
        raise ValueError("analyze needs --target as a positive integer multiplier, e.g. 10x")
    standalone.validate_traffic_options(args)
    out = standalone.directory(repo, args.out.resolve() if args.out else None)
    print(f"Run directory {out}", flush=True)
    mark(out, "1 read", "start")
    scan_repo.bootstrap(repo, out)
    coverage = check_artifacts.load(out, "infra-coverage.json")
    src = source_model.Sources(repo, out)
    target = int(args.target[:-1])
    if args.route_peak:
        if args.cpu_observation:
            raise ValueError("CPU scope requires a Compose service. Import route data separately.")
        model = standalone.routes(args, src, target, out)
    else:
        if args.pool:
            raise ValueError("--pool requires --route-peak")
        model = source_model.infer(src, target)
    src.record(coverage)
    standalone.write(out / "infra-coverage.json", coverage)
    print("Automated source inspection. Conclusions apply only to this workload.")
    for message in src.notes + src.pending:
        print(message)
    if model is None:
        print("Pending workload selection. No card checked.")
        standalone.rerun(args, repo)
        return 2
    model["standalone_version"] = 2
    standalone.show(model)
    failures = standalone.review(src, coverage, model, out, args.interactive)
    mark(out, "1 read", "end")
    mark(out, "2 traffic", "start")
    if not failures and not src.pending and not args.route_peak:
        standalone.traffic(args, src, model, out)
        standalone.cpu(src, model, out, args.cpu_observation)
        if args.worker_sample and model["baseline"]["load"] is None:
            print("Pending worker sample. A peak in requests/s is required to match the sample to the target.")
            standalone.rerun(args, repo)
            return 2
        if args.worker_sample:
            standalone.worker_sample(src, model, out, args.worker_sample)
    standalone.write(out / "model.json", model)
    with contextlib.redirect_stdout(io.StringIO()):
        draft(out)
    if failures or src.pending:
        for failure in failures:
            print(failure)
        print("Pending source review. Draft only, no card checked.")
        if src.pending:
            print("Resolve the conflicting or unsupported settings above before rerunning.")
        standalone.rerun(args, repo)
        return 2
    needs_trace = standalone.needs_dispatch(model, out)
    if needs_trace:
        rate = model["baseline"]["load"] * model["scenarios"][0]
        print(f"At {rate:g} requests/s, separate dispatch delay from downstream wait. "
              "Worker occupancy alone cannot justify more workers.")
        if args.interactive:
            path = standalone.ask("Path to a worker dispatch observation for this target, if available?")
            if path:
                standalone.worker_sample(src, model, out, Path(path))
                standalone.write(out / "model.json", model)
                with contextlib.redirect_stdout(io.StringIO()):
                    draft(out)
                needs_trace = False
    standalone.complete(out, model)
    status = finish(repo, out)
    if not status and not args.interactive and (model["baseline"]["load"] is None or needs_trace):
        standalone.rerun(args, repo)
    return status


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", nargs="?", choices=("start", "traffic", "draft", "finish", "analyze"))
    standalone.options(parser)
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--demo", action="store_true", help="run the docker_postgres test project end to end")
    args = parser.parse_args(argv)
    if args.demo:
        return demo()
    if not args.action or not args.repo or (args.action != "analyze" and not args.out):
        parser.error("give an action with --repo and --out (optional for analyze), or --demo")
    repo = args.repo.resolve()
    if not repo.is_dir():
        parser.error(f"{repo} is not a directory")
    try:
        if args.action == "analyze":
            return analyze(repo, args)
        out = args.out.resolve()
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
    except (KeyboardInterrupt, EOFError):
        print("Cancelled. No card checked.", file=sys.stderr)
        return 130
    except (OSError, ValueError, KeyError, TypeError, OverflowError, AttributeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
