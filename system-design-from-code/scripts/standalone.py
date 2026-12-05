"""Inputs and card completion for the opt-in standalone workflow."""
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import shlex
import sys

import capacity_calc
import check_artifacts
import ingest_metrics
import observations
import source_model


def options(parser):
    group = parser.add_argument_group("analyze")
    group.add_argument("--target", help="positive integer multiplier, e.g. 10x")
    group.add_argument("--interactive", action="store_true", help="ask about missing traffic and required review")
    group.add_argument("--peak-rps", help="reported peak HTTP requests per second across all replicas")
    group.add_argument("--peak-invocations-per-second", help="reported peak Lambda invocations per second")
    group.add_argument("--metrics", type=Path, help="repository CSV or JSON of HTTP traffic buckets")
    group.add_argument("--route-peak", type=Path, help="route rates and mean connection holds for the peak bucket")
    group.add_argument("--pool", help="select a route engine, e.g. app/db.py:engine")
    group.add_argument("--timestamp", help="bucket start column")
    group.add_argument("--bucket-seconds", type=float, help="seconds in each bucket")
    group.add_argument("--count", help="requests per bucket column")
    group.add_argument("--rate", help="requests per second column")
    group.add_argument("--workload", help="workload label or scoped export name")
    group.add_argument("--worker-sample", type=Path, help="repository JSON dispatch observation at target rps")
    group.add_argument("--cpu-observation", type=Path, help="service CPU and successful requests in low-load windows")


def directory(repo, explicit):
    if explicit:
        try:
            explicit.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            raise ValueError(f"{explicit} already exists. Choose a new --out or omit it for a fresh run.") from None
        return explicit
    parent = repo / ".scale-plan"
    if parent.is_symlink():
        raise ValueError(f"{parent} is a symlink. Use --out with a new directory.")
    parent.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    suffix = 0
    while True:
        path = parent / (stamp if not suffix else f"{stamp}-{suffix}")
        try:
            path.mkdir()
            return path
        except FileExistsError:
            suffix += 1


def rerun(args, repo):
    cmd = [sys.executable, "-B", str(Path(__file__).with_name("card_run.py").resolve()),
           "analyze", "--repo", str(repo), "--target", args.target, "--interactive"]
    for key in ("peak_rps", "peak_invocations_per_second", "metrics", "timestamp", "bucket_seconds",
                "count", "rate", "workload", "worker_sample", "route_peak", "pool", "cpu_observation"):
        value = getattr(args, key)
        if value is not None:
            cmd.extend(["--" + key.replace("_", "-"), str(value)])
    print("Rerun with guided input in a fresh directory\n" + shlex.join(cmd))


def ask(prompt):
    value = input(prompt + " (Enter for unknown, q to cancel) ").strip()
    answer = value.lower().replace("’", "'")
    if answer in ("q", "quit", "cancel"):
        raise KeyboardInterrupt
    return None if answer in ("", "?", "unknown", "don't know", "i don't know", "i dont know", "idk") else value


def write(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def show(model):
    receipt = model["workload_evidence"]
    print(f"Workload {receipt['cite']}  {receipt['quote']}")
    for row in model["components"] + model["unmodeled_limits"]:
        evidence = row["evidence"]
        if "checkout_pool" in row:
            line = next(e for e in evidence if "pool_size" in e["quote"])
        elif row["name"] == "Postgres max_connections":
            line = next(e for e in evidence if "max_connections" in e["quote"])
        else:
            line = evidence[-1] if "unit" in row else evidence[0]
        unit = "vCPU per replica" if row["type"] == "cpu" else row.get("unit", "slots")
        print(f"{row['name']} = {row['limit']} {unit}  {line['cite']}  {line['quote']}")
        if "caller_bound" in row:
            callers = row["caller_bound"]
            print(f"{callers} potential callers. At most {min(callers, row['limit'])} simultaneous "
                  "checkouts from this handler before database constraints. Contention unknown.")


def review(src, coverage, model, out, interactive):
    """Only ask about unread, blocking files. A review cannot override a conflicting launch."""
    failures, computed = check_artifacts.check_coverage(src.repo, out, coverage, "", light=True, card_model=model)
    if src.pending:
        for path in sorted(src.files):
            if any(str(path) in reason for reason in src.pending):
                print(shlex.join(["less", "-N", str(src.repo / path)]))
        return failures
    if not failures:
        return failures
    required = check_artifacts.coverage_settings(model, computed["unread_files"], src.candidates.values())
    for row in coverage["files"]:
        rel = row["path"]
        if rel not in required:
            continue
        setting = required[rel]
        print(f"Review required at {rel}:{setting['line']}  {setting['setting']}={setting['value']}")
        print(shlex.join(["less", "-N", "+" + str(setting["line"]), str(src.repo / rel)]))
        if not interactive:
            continue
        prompt = "Have you reviewed the entire file and confirmed it is an alternative deployment?"
        answer = ask(prompt + " [yes/no/view]")
        if answer and answer.lower() in ("view", "v"):
            for n, line in enumerate(src.read(Path(rel)), 1):
                print(f"{n:4d}  {line}")
            answer = ask(prompt + " [yes/no]")
        if answer and answer.lower() in ("yes", "y"):
            row.update(read_status="complete", classification="alternative-environment", inspection="human")
            coverage["inspection"]["human_review"] = True
            coverage["inspection"].setdefault("reviewed_files", []).append(rel)
            failures, _ = check_artifacts.check_coverage(src.repo, out, coverage, "", light=True, card_model=model)
    return failures


def evidence_path(src, path):
    # Accept repository-relative inputs and explicit filesystem paths, but
    # never a generated run, symlink, ignored secret, or file outside the scan.
    if not path.is_absolute() and path in src.files:
        return path
    path = path.absolute()
    if path.is_relative_to(src.repo) and path.relative_to(src.repo) in src.files:
        return path.relative_to(src.repo)
    raise ValueError(f"{path} must be an existing source file inside {src.repo}, outside run directories.")


def routes(args, src, target, out):
    if not args.metrics or any(v is not None for v in (args.peak_rps, args.peak_invocations_per_second,
                                                        args.worker_sample)) or (args.rate and args.count):
        raise ValueError("--route-peak needs --metrics with one count or rate series and no supplied peak or worker sample")
    spec = dict(metrics=str(evidence_path(src, args.metrics)), routes=str(evidence_path(src, args.route_peak)),
                timestamp=args.timestamp or "ts", bucket_seconds=args.bucket_seconds, workload=args.workload,
                count=args.count if args.rate else args.count or "requests", rate=args.rate, pool=args.pool)
    try:
        model, data = observations.route_model(src, target, spec, ask if args.interactive else None)
    except observations.PoolSelectionRequired as exc:
        src.unresolved(str(exc))
        return None
    write(out / "metrics.json", data)
    for warning in data["warnings"]:
        print(warning)
    return model


def peak_rate(value, unit):
    try:
        peak = float(value)
    except ValueError:
        raise ValueError(f"Enter a finite nonnegative peak in {unit} or leave it unknown.") from None
    if not math.isfinite(peak) or peak < 0:
        raise ValueError(f"Peak must be finite and nonnegative in {unit}.")
    return peak


def validate_traffic_options(args):
    """Catch incompatible inputs before asking anyone to inspect deployment files."""
    if sum(x is not None for x in (args.peak_rps, args.peak_invocations_per_second, args.metrics)) > 1:
        raise ValueError("Traffic sources conflict. Choose one of --peak-rps (HTTP requests/s), "
                         "--peak-invocations-per-second (Lambda invocations/s) or --metrics (HTTP export).")
    if args.peak_rps is not None:
        args.peak_rps = peak_rate(args.peak_rps, "requests/s")
    if args.peak_invocations_per_second is not None:
        args.peak_invocations_per_second = peak_rate(args.peak_invocations_per_second, "invocations/s")
    if not args.metrics and any(x is not None for x in (args.timestamp, args.bucket_seconds, args.count,
                                                        args.rate, args.workload)):
        raise ValueError("Export column and bucket options require --metrics FILE.")
    if args.metrics and not args.route_peak and (
            not args.timestamp or args.bucket_seconds is None or bool(args.count) == bool(args.rate)):
        raise ValueError("--metrics needs --timestamp COLUMN, --bucket-seconds N and exactly one of "
                         "--count COLUMN (requests/bucket) or --rate COLUMN (requests/s).")


def traffic(args, src, model, out):
    base = model["baseline"]
    http = base["load_unit"] == "rps"
    unit = "requests/s" if http else "invocations/s"
    if not http and (args.peak_rps is not None or args.metrics):
        raise ValueError("Lambda requires invocations/s. Use --peak-invocations-per-second, not HTTP requests/s.")
    if http and args.peak_invocations_per_second is not None:
        raise ValueError("This HTTP handler needs --peak-rps in requests/s.")
    if args.metrics:
        path = evidence_path(src, args.metrics)
        result = ingest_metrics.ingest(path, args.timestamp, args.bucket_seconds, count=args.count,
                                       rate=args.rate, workload=args.workload, root=src.repo)
        for warning in result["warnings"]:
            print(warning)
        if result["rejected_rows"]:
            raise ValueError(f"Correct invalid metrics at row {result['rejected_rows'][0]['row']} before using the export.")
        if not result["baseline"]:
            raise ValueError(result["peak_source"]["reason"])
        model["baseline"] = result["baseline"]
        errors = check_artifacts.check_traffic(src.repo, model, {}) + check_artifacts.check_measured_sources(
            src.repo, out, model, {})
        if errors:
            raise ValueError(" ".join(errors))
        write(out / "metrics.json", result)
        print(f"Measured {result['peak_rps']:g} requests/s for {model['baseline']['observation']['workload']} "
              f"from {model['baseline']['source']} (busiest {args.bucket_seconds:g} s average).")
        return
    peak = args.peak_rps if http else args.peak_invocations_per_second
    if peak is None and args.interactive:
        answer = ask(f"What is the peak for this workload in {unit} across all instances?")
        if answer is not None:
            peak = peak_rate(answer, unit)
    if peak is None:
        model["unresolved_inputs"].append(f"Measure peak traffic in {unit} to translate {args.target} into a rate.")
        print(model["unresolved_inputs"][-1])
        return
    base.update(load=peak, status="user-provided", source=f"user: peak {peak} {unit}")
    print(f"User-provided peak {peak:g} {unit}.")


def worker_sample(src, model, out, path):
    worker = next((c for c in model["components"] if "worker_dispatch" in c), None)
    load = model["baseline"]["load"]
    rel = evidence_path(src, path)
    lines = src.read(rel)
    receipt = {"cite": f"{rel}:1-{len(lines)}", "quote": "\n".join(lines)}
    error = check_artifacts.evidence_error(src.repo, receipt)
    if error:
        raise ValueError(error)
    target = load * model["scenarios"][0] if load else None
    source_model.apply_dispatch(worker, receipt, model["name"], target)
    errors = check_artifacts.check_measured_sources(src.repo, out, model, {})
    if errors:
        raise ValueError(" ".join(errors))
    print(f"Worker timing and dispatch evidence from {receipt['cite']}.")


def cpu(src, model, out, path):
    if path:
        receipt = observations.apply_cpu(src, model, str(evidence_path(src, path)))
        for row in receipt["excluded"]:
            print(f"Excluded {row['window']}  {row['reason']}")
        if receipt["accepted"]:
            errors = check_artifacts.check_measured_sources(src.repo, out, model, {})
            if errors:
                raise ValueError(" ".join(errors))
            for row in receipt["accepted"]:
                print(f"{row['window']}  {row['rps']:g} requests/s, {row['cpu_ms']:.5g} CPU ms/request")
            print(f"Observed spread {receipt['observed_ms_range']} ms/request. {receipt['transfer']}")
        else:
            print(receipt["reason"])
    for c in model["components"]:
        if c["type"] == "cpu":
            print(f"{c['basis']} {c['cpu_ms']:.6g} CPU ms/request. {c['verify_with']}.")


def needs_dispatch(model, out):
    """Only offer a trace when this workload's measured worker time could settle the decision."""
    card = check_artifacts.load(out, "decision.draft.json")["cards"][0]
    worker = next((c for c in model["components"] if c["name"] == card["component"]), None)
    return (card["decision"] == "measure first" and model["baseline"]["load"] and worker
            and "worker_dispatch" in worker and worker["worker_dispatch"] is None
            and worker["limit"] == worker["limit_factors"][0])


def complete(out, model):
    """Keep calculator decisions and thresholds. Supply only missing fields for supported operations."""
    doc = check_artifacts.load(out, "decision.draft.json")
    card = doc["cards"][0]
    if model["baseline"]["load"] is None or not model["components"]:
        return  # finish copies the canonical draft for these cases
    result = check_artifacts.load(out, "capacity.json")
    components = {c["name"]: c for c in model["components"]}
    component = components[card["component"]]
    check = card["check_first"]
    if component["type"] == "cpu":
        row = next(r for r in result["target"]["components"] if r["name"] == component["name"])
        if row.get("safe_multiplier") is not None:
            warning = row["safe_multiplier"] * model["baseline"]["load"]
            print(f"{component['name']} at target: {row['utilization']:.1%} of quota. "
                  f"{result['warn_at']:.0%} warning at {warning:g} requests/s. "
                  f"Modeled saturation at {row['break_arrival_rate']:g} requests/s.")
        if not check["outcome"]:
            check.update(what=f"{component['label']} milliseconds per successful request", input="cpu_ms",
                         threshold={"operator": "at least", "unit": "ms", "value":
                                    component["limit"] * component["instances"] * result["warn_at"] * 1000 /
                                    result["target"]["load"]} if result["target"]["load"] else
                                   {"operator": "above", "unit": "requests/s", "value": 0},
                         outcome="recheck CPU headroom before scaling")
        if not check["source"]:
            source = f"{component['service']} CPU and successful request counters"
            if check.get("input") == "cpu_ms" and "seconds per request" in check["what"]:
                source += " (multiply seconds per request by 1,000 for ms)"
            check.update(source=source, window="the busiest hour")
        if card["decision"] in check_artifacts.CHANGES:
            proposed = (math.floor(row["demand"] * 100 / result["warn_at"]) + 1) / 100
            card.update(decision="add capacity", change={"description": f"Trial {proposed:g} vCPU per replica",
                                                         "limit": proposed})
            card["cost"]["amount"] = None
            step = {"title": card["change"]["description"], "changes": {component["name"]: {"limit": proposed}},
                    "provided_by": {component["name"]: {"units_per_host": proposed, "count": component["instances"]}},
                    "monthly_cost_delta": None, "cost_status": "unknown"}
            write(out / "next.json", {"steps": [step]})
        write(out / "decision.json", doc)
        return
    if "route_import" in model:
        info = model["route_import"]
        capacity_calc.validate_model(model)
        bucket = "busiest-hour mean" if info["bucket_seconds"] == 3600 else f"busiest {info['bucket_seconds']:g} s mean"
        row = result["target"]["components"][0]
        print(f"{bucket} {model['baseline']['load']:g} requests/s. Weighted hold {component['hold_ms']:g} ms. "
              f"Target {row['demand']:g} of {component['limit']} slots.")
        for endpoint in row["endpoint_work"]:
            print(f"{endpoint['endpoint']}  {endpoint['share']:.2%} of requests, {endpoint['duration_ms']:g} ms mean hold")
        card["context"] += f" The peak is the {bucket}. Demand reaches {row['demand']:g} slots."
        if card["decision"] == "change the code":
            endpoint = card["change"]["endpoint"]
            card["change"].update(path=info["locations"][endpoint],
                                  description="Trial a shorter checkout around the dominant query and replay the route mix")
            card["cost"]["amount"] = None
            card["next_limit"] = check_artifacts.next_limit("unknown")
            check.update(what="mean connection hold across the mix", source=info["routes"],
                         window="the same peak bucket", threshold={"operator": "at least", "unit": "ms",
                         "value": component["limit"] * 1000 / result["target"]["load"]},
                         outcome="the pool still saturates at target")
            write(out / "decision.json", doc)
            return
    if not check["what"]:
        row = next(r for r in result["target"]["components"] if r["name"] == component["name"])
        worker = row.get("worker_check")
        if worker and not check_artifacts.fails_today(model["baseline"], component)[0]:
            check.update(worker)
        else:
            check.update(what=f"peak occupancy of {component['label']}", input="utilization",
                         threshold={"operator": "at least", "value": 100 * result["warn_at"], "unit": "%"},
                         outcome="investigate queueing before changing capacity")
    if not check["source"]:
        subject = components.get(check.get("component"), component)
        source = ("worker request start and finish times" if "worker_dispatch" in subject else
                  "SQLAlchemy checkout and return events" if "checkout_pool" in subject or "route_import" in model
                  else "Postgres session samples")
        check.update(source=source, window="the same peak bucket" if "route_import" in model else "the busiest hour")
    if card["decision"] in check_artifacts.CHANGES:
        change = card.get("change") or {}
        if change.get("setting") != "workers" or not component.get("worker_dispatch"):
            raise ValueError("No verified setting change. Measure target dispatch delay, CPU and downstream "
                             "headroom before choosing a new limit.")
        new = change["new"]
        changes = {component["name"]: {"limit": new, "limit_factors": [new]}}
        for c in components.values():
            pool = c.get("checkout_pool")
            if pool:
                slots = pool["pool_size"] + pool["max_overflow"]
                changes[c["name"]] = {"checkout_pool": dict(pool, workers=new), "limit": slots * new,
                                      "limit_factors": [new, slots], "caller_bound": new}
        step = {"title": f"Trial {new} sync workers", "changes": changes,
                "monthly_cost_delta": None, "cost_status": "unknown"}
        write(out / "next.json", {"steps": [step]})
    write(out / "decision.json", doc)
