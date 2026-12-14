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
import compare_runs
import observations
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


def draft(out, *, guide=False):
    mark(out, "1 read", "end")
    mark(out, "2 traffic", "end")
    mark(out, "3 calculate", "start")
    model = capacity_calc.load(out / "model.json")
    result = capacity_calc.analyze(model)
    path = out / "decision.draft.json"
    (out / "capacity.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    capacity_calc.emit_card(model, result, path)
    document = path.read_text(encoding="utf-8")
    print(document, end="")
    if guide:
        for card in json.loads(document)["cards"]:
            check = card["check_first"]
            if check["threshold"] is None and decision_card.requires_threshold(check, card["conditional"]):
                print(decision_card.THRESHOLD_HINT, file=sys.stderr)


def import_observations(repo, out, args):
    """Build a fresh agent model from current source and explicitly selected observations."""
    path = out / "model.json"
    if path.exists() or (out / "capacity.json").exists():
        raise ValueError("Use a fresh run for new evidence. Keep the existing model and card.")
    if not all((args.service, args.environment, args.workload)) or args.interactive or args.worker_sample:
        raise ValueError("Use --service, --environment and --workload together for agent imports")
    scope = dict(service=args.service, environment=args.environment, workload=args.workload)
    src = source_model.Sources(repo, out)
    if not args.metrics:
        args.workload = None  # A scope label alone is not an export column mapping.
    standalone.validate_traffic_options(args)
    if args.route is not None and (args.route_peak or args.handler):
        raise ValueError("--route selects a Compose GET handler. Use --pool for measured routes.")
    if args.trace and not args.route_peak:
        raise ValueError("--trace needs --route-peak and --metrics")
    if args.route_peak and args.cpu_observation:
        raise ValueError("Import a route mix and a CPU service in separate scopes")
    if args.route_peak:
        model = standalone.routes(args, src, 1, out)
    elif args.handler:
        if args.cpu_observation or args.pool:
            raise ValueError("A handler alone cannot establish a CPU quota or checkout pool")
        error, quote = check_artifacts.cited_text(repo, args.handler)
        if error:
            raise ValueError(error)
        model = dict(name=scope["workload"], workload_evidence=dict(cite=args.handler, quote=quote.strip()),
                     components=[], unresolved_inputs=[], baseline=dict(status="unknown", load=None,
                     load_unit="rps", load_kind="rate", rate_basis="second"))
        standalone.traffic(args, src, model, out)
    else:
        selection = {"route": args.route} if args.route is not None else {}
        if any(re.fullmatch(r"(docker-)?compose(\..+)?\.ya?ml", p.name) for p in src.files):
            selection["service"] = args.service
        model = source_model.infer(src, 1, selection=selection)
        if model and not src.pending:
            standalone.traffic(args, src, model, out)
            standalone.cpu(src, model, out, args.cpu_observation)
    if not model or src.pending:
        reason = " ".join(src.pending) or "Trace the handler and deployment before importing"
        if args.cpu_observation:
            reason = "Cannot match the CPU service. " + reason
        raise ValueError(reason)
    model.update(conversation=scope, standalone_version=2)
    previous = compare_runs.resolve_card(out, model, args.previous)
    old = {}
    if previous:
        old = compare_runs.checked(previous)
        scope["previous"] = dict(run=previous.name, fingerprint=compare_runs.fingerprint(previous))
        print(f"Continuing checked run {previous.name}")
    target = args.target or old.get("target", "10x")
    if not re.fullmatch(r"[1-9]\d*x", target):
        raise ValueError("Use a target multiplier such as 10x")
    model.update(target=target, scenarios=[int(target[:-1])])
    scope["proposal"] = args.proposal if args.proposal is not None else old.get("conversation", {}).get("proposal")
    if args.proposal_answer:
        model["proposal_answer"] = args.proposal_answer
    if args.mix is not None:
        if not model.get("route_import") or old.get("route_import") != model["route_import"]:
            raise ValueError("A hypothetical mix needs the same original exports and pool as a prior checked run")
        observations.apply_mix(model, json.loads(args.mix, object_pairs_hook=observations.unique))
    failures = check_artifacts.check_measured_sources(repo, out, model, {}) + compare_runs.check_scope(out, model)
    if failures:
        raise ValueError(" ".join(failures))
    coverage = check_artifacts.load(out, "infra-coverage.json")
    reviewed = [row for row in coverage["files"] if row.get("read_status") == "complete"]
    if model.get("standalone"):
        src.record(coverage)
        for row in reviewed:
            row["read_status"] = "complete"
        standalone.write(out / "infra-coverage.json", coverage)
    standalone.write(path, model)
    print(f"Imported {scope['workload']} for {scope['service']} in {scope['environment']} at {target}.")
    for note in model.get("unresolved_inputs", []):
        print(note)


def finish(repo, out):
    path = out / "decision.json"
    if not path.exists():
        model = capacity_calc.load(out / "model.json")
        capacity_calc.validate_model(model)
        if model["baseline"]["load"] is None or not model["components"]:
            shutil.copyfile(out / "decision.draft.json", path)
        elif "conversation" in model and model.get("standalone"):
            standalone.complete(out, model)
    document = check_artifacts.load(out, "decision.json")
    cards = document.get("cards") if isinstance(document, dict) else None
    if isinstance(cards, list) and cards and isinstance(cards[0], dict) and cards[0].get("decision") in check_artifacts.CHANGES:
        plan = check_artifacts.load(out, "next.json")
        if plan is not None:
            cards[0]["next_limit"] = check_artifacts.project_next(capacity_calc.load(out / "model.json"), cards[0], plan)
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
        draft(out)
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
    selection = {k: getattr(args, k) for k in ("service", "route") if getattr(args, k) is not None}
    if args.route_peak:
        if selection:
            raise ValueError("Use --pool for route exports. --service and --route select source handlers.")
        if args.cpu_observation:
            raise ValueError("CPU scope requires a Compose service. Import route data separately.")
        model = standalone.routes(args, src, target, out)
    else:
        if args.pool:
            raise ValueError("--pool requires --route-peak")
        model = source_model.infer(src, target, selection=selection, choose=standalone.ask if args.interactive else None)
        for key, value in src.selection.items():
            setattr(args, key, value)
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
    group = parser.add_argument_group("traffic: optional scoped observation import")
    parser.add_argument("--service", help="Compose build name for analyze or service label for traffic")
    parser.add_argument("--route", help="literal Compose GET path, e.g. /items/<int:item_id>")
    group.add_argument("--environment")
    group.add_argument("--previous", type=Path, help="select a checked sibling with the same scope")
    group.add_argument("--proposal", help="the change the user asked about")
    group.add_argument("--proposal-answer", help="optional reasoning note kept in model.json only")
    group.add_argument("--handler", help="path:line when only a workload can be traced")
    group.add_argument("--trace", help="agent mapping of route names to handler definition path:line")
    group.add_argument("--mix", help="user-requested hypothetical route shares as a JSON object")
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--demo", action="store_true", help="run the docker_postgres test project end to end")
    args = parser.parse_args(argv)
    selectors = args.service is not None or args.route is not None
    scoped = (selectors and args.action != "analyze") or any(value is not None for value in (
        args.environment, args.previous, args.proposal, args.proposal_answer, args.handler, args.mix, args.trace))
    if scoped and args.action != "traffic":
        parser.error("Use scoped observation flags with traffic")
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
            if scoped or args.metrics or args.route_peak or args.cpu_observation:
                import_observations(repo, out, args)
        elif args.action == "draft":
            draft(out, guide=True)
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
