#!/usr/bin/env python3
"""Compare independent, hypothetical interventions on one checked HTTP card. Read-only."""
import argparse
import contextlib
import copy
import io
import json
import math
from pathlib import Path
import sys

import capacity_calc
import check_artifacts
import compare_runs
import observations


LABELS = {"workers": "Workers per replica", "pool": "Pool size per process",
          "cache": "Fraction of selected requests bypassing checkout", "query": "Mean checkout hold (ms)"}
MEASURES = {
    "workers": "Compare dispatch delay with downstream wait, CPU and database headroom at target.",
    "pool": "Check per-process checkout waits, overlapping sessions and reserved database slots.",
    "cache": "Measure eligible reads, actual hit rate, freshness and cache latency at peak.",
    "query": "Trace the query plan and time inside the checkout under the same peak mix.",
}


def baseline(repo, run):
    """Require both the saved receipt and a fresh replay, without changing its timestamps."""
    model = compare_runs.checked(run)
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        status = check_artifacts.main(["--mode", "card", "--repo", str(repo), "--out", str(run)], persist=False)
    if status:
        raise ValueError("Baseline replay failed. " + log.getvalue().strip())
    base = model["baseline"]
    if (base.get("load_unit") != "rps" or base.get("rate_basis", "second") != "second"
            or base.get("load_kind", "rate") != "rate"):
        raise ValueError("Compare options on an HTTP requests/s card")
    return model


def one(rows):
    return rows[0] if len(rows) == 1 else None


def checkout(model):
    if model.get("route_import"):
        return one(model["components"])
    return one([c for c in model["components"] if c.get("checkout_pool")])


def snapshot(model, result):
    target = result["target"]
    first = result["first_failure"].get("component")
    subject = capacity_calc.target_subject(target, first)
    pool = checkout(model)
    rows = {c["name"]: c for c in target["components"]}
    row = rows.get(subject, {})
    bound = capacity_calc.checkout_callers(pool["checkout_pool"]) if pool and "checkout_pool" in pool else None
    if bound is not None:
        topology = pool["checkout_pool"]
        bound = (bound * topology["workers"] * topology["replicas"]
                 if topology.get("workers") and topology.get("replicas") else None)
    return dict(binding=subject, utilization=row.get("utilization"),
                pool_demand=rows[pool["name"]].get("demand") if pool else None,
                configured_slots=pool["limit"] if pool else None, caller_bound=bound,
                break_rps=result["first_failure"].get("break_load"),
                break_range=result["first_failure"].get("break_load_range"))


def resize(model, kind, value):
    pool = checkout(model)
    if not pool:
        return "Need a single traced worker and checkout topology."
    if "route_import" in model:
        if kind == "workers":
            return "The route export does not establish process count or dispatch pressure."
        if value <= pool["limit"]:
            raise ValueError("--pool-size must increase the current size")
        pool["limit"] = value
        return None
    topo = pool["checkout_pool"]
    if any(topo.get(k) is None for k in ("workers", "replicas", "pool_size", "max_overflow")) or topo["max_overflow"] < 0:
        return "Need a bounded pool and confirmed worker and replica counts."
    if kind == "workers":
        worker = one([c for c in model["components"] if "worker_dispatch" in c])
        if (not model.get("standalone") or not worker or topo.get("worker_class") != "sync"
                or topo.get("threads") != 1 or worker["limit"] != topo["workers"] * topo["replicas"]):
            return "Need a traced sync worker launch linked to this pool."
        if value <= topo["workers"]:
            raise ValueError("--workers must increase the current count")
        worker.update(limit=value * topo["replicas"], worker_dispatch=None)
        worker["limit_factors"][0] = value
        topo["workers"] = value
    else:
        if value <= topo["pool_size"]:
            raise ValueError("--pool-size must increase the current size")
        topo["pool_size"] = value
    count = topo["workers"] * topo["replicas"]
    per_pool = topo["pool_size"] + topo["max_overflow"]
    pool["limit"] = count * per_pool
    replica = capacity_calc.replica_factor(pool)
    if replica:
        pool["limit_factors"] = [topo["workers"], replica, per_pool]
    else:
        pool.pop("limit_factors", None)
    pool.pop("caller_bound", None)
    topo.pop("contention", None)
    return None


def route_effect(model, kind, value, endpoint):
    if not model.get("route_import"):
        return "Need measured route rates, mean checkout holds and a verified pool mapping."
    if not endpoint:
        return "Select the route using --endpoint."
    row = one([e for e in model["endpoints"] if e["name"] == endpoint])
    if not row:
        raise ValueError("--endpoint must match an active exported route")
    use = row["components"][observations.POOL]
    if not use["per_request"]:
        return "This route has no checkout to avoid."
    if kind == "query":
        if value >= use["hold_ms"]:
            raise ValueError("--query-hold-ms must reduce the current mean checkout hold")
        use["hold_ms"] = value
    else:
        if not endpoint.startswith("GET "):
            return "Cache projection requires a read route. Check correctness before caching."
        use["per_request"] *= 1 - value
    return None


def next_check(model, result, card, endpoint):
    target = result["target"]
    if not target["load"]:
        return "Measure peak requests/s for this workload across all replicas."
    if model.get("route_import"):
        pool = target["components"][0]
        driver = endpoint or pool["top_driver"]["endpoint"]
        row = one([r for r in pool["endpoint_work"] if r["endpoint"] == driver])
        if not row:
            raise ValueError("--endpoint must match an active exported route")
        room = result["warn_at"] * pool["limit"] - (pool["demand"] - row["demand"])
        if room <= 0:
            return f"Other routes alone reach the warning. Measure their overlapping holds before tuning {driver}."
        if pool["status"] != "ok" and row["demand"]:
            threshold = room * 1000 / (row["traffic"] * row["per_request"])
            check = (f"Profile {driver} at the same mix. Mean checkout must fall below {threshold:.6g} ms "
                     f"to stay below {result['warn_at']:.0%} pool use")
            if driver.startswith("GET "):
                check += f", or more than {1 - room / row['demand']:.6%} of those requests must avoid checkout"
            return check + "."
    check = card["check_first"]
    return f"Measure {check['what']} from {check['source']} over {check['window']}."


def compare(model, card, options, endpoint=None, costs=None):
    costs = {} if costs is None else costs
    if not options or set(options) - LABELS.keys():
        raise ValueError("Supply at least one of --workers, --pool-size, --query-hold-ms or --cache-hit")
    if not isinstance(costs, dict) or set(costs) - options.keys() or any(
            type(v) not in (int, float) or not math.isfinite(v) for v in costs.values()):
        raise ValueError("--monthly-usd needs finite deltas for supplied options only")
    if endpoint and not ({"query", "cache"} & options.keys()):
        raise ValueError("--endpoint applies to query or cache comparisons")
    original = capacity_calc.analyze(model)
    start = snapshot(model, original)
    measurement = next_check(model, original, card, endpoint)
    trials = []
    for kind, value in options.items():
        if (type(value) not in (int, float) or not math.isfinite(value) or value <= 0 or
                (kind == "cache" and value > 1) or (kind in ("pool", "workers") and type(value) != int)):
            raise ValueError(f"Invalid {kind} assumption. Use positive values and hit fractions at most 1.")
        trial = copy.deepcopy(model)
        trial.pop("pool_proposal", None)
        for c in trial["components"]:
            c.get("checkout_pool", {}).pop("proposed_pool_size", None)
        gap = (resize(trial, kind, value) if kind in ("pool", "workers")
               else route_effect(trial, kind, value, endpoint))
        after = None
        confidence = "unknown"
        if not gap and not original["target"]["load"]:
            gap = "Peak demand is unknown."
        if not gap:
            after = snapshot(trial, capacity_calc.analyze(trial))
            confidence = "conditional"
            if kind == "pool" and start["caller_bound"] is not None and start["caller_bound"] <= start["configured_slots"]:
                gap = "No additional callers can use the extra slots."
                confidence = "high for the caller bound"
            elif kind == "pool":
                gap = "Configured slots only. Confirm callers, waits and database budget."
            elif kind == "workers":
                gap = "More processes also multiply pools. Verify downstream headroom."
            elif kind == "cache":
                gap = "Hits skip checkout entirely. Miss cost and traffic mix stay fixed."
            else:
                gap = "Only this route's mean checkout hold changes."
        trials.append(dict(option=kind, assumed=value, after=after, confidence=confidence, reason=gap,
                           verify=MEASURES[kind], monthly_delta_usd=costs.get(kind)))
    recommendation = f"The checked decision remains {card['decision']}. "
    if card["decision"] == "measure first" and start["utilization"] is not None:
        candidates = [t["option"] for t in trials if t["after"] and t["option"] in ("query", "cache")
                      and t["after"]["utilization"] < original["warn_at"] <= start["utilization"]]
        if candidates:
            names = {"cache": "cache eligibility", "query": "shorter checkouts"}
            recommendation += ("Test " + " and ".join(names[k] for k in candidates)
                               + " first. Projected demand falls below the warning if the assumptions hold.")
    evidence = sorted({e["cite"] for c in model["components"] for e in c.get("evidence", []) if isinstance(e, dict)})
    evidence += [i["source"] for i in model.get("inputs", []) if i.get("source")]
    return dict(workload=model["name"], target_rps=original["target"]["load"], endpoint=endpoint,
                cost_basis="User-supplied scenario estimates in USD per month. Omitted costs are unknown.",
                selection=model.get("selection"), warn_at=original["warn_at"], baseline=start,
                options=trials, recommendation=recommendation.strip(), measure_first=measurement,
                evidence=evidence, baseline_source=model["baseline"].get("source"),
                assumptions=model.get("unresolved_inputs", []), hypothetical_mix="hypothetical_mix" in model)


def fmt(value):
    return "unknown" if value is None else f"{value:.5g}"


def describe(row):
    if not row:
        return "unknown"
    result = f"{fmt(row['pool_demand'])} / {fmt(row['configured_slots'])} slots"
    if row["caller_bound"] is not None:
        result += f", ≤{row['caller_bound']} callers"
    if row["binding"] and row["utilization"] is not None:
        result += f", {row['binding']} at {fmt(row['utilization'] * 100)}%"
    if row["break_range"]:
        spread = row["break_range"]
        result += f", modeled break {fmt(spread['low'])}–{fmt(spread['high'])} rps"
    elif row["break_rps"] is not None:
        result += f", modeled break {fmt(row['break_rps'])} rps"
    return result


def render(data):
    scope = data["workload"] + (" · " + data["endpoint"] if data["endpoint"] else "")
    lines = [f"## {scope} at {fmt(data['target_rps'])} requests/s", "", data["recommendation"],
             data["measure_first"], "", "Independent scenarios. Other inputs stay fixed. Monthly USD deltas are supplied estimates.",
             "", "| Assumption | Modeled at target | Confidence | Monthly USD | Reason and reversal check |",
             "|---|---|---|---|---|", f"| Current | {describe(data['baseline'])} | Baseline | — | Checked card |"]
    for t in data["options"]:
        lines.append(f"| {LABELS[t['option']]} = {fmt(t['assumed'])} | {describe(t['after'])} | {t['confidence']} "
                     f"| {fmt(t['monthly_delta_usd'])} | {t['reason']} {t['verify']} |")
    lines.extend(["", "Sources include " + ", ".join(data["evidence"] or ["the checked workload"]) + ".",
                  data["baseline_source"] or "Peak source unknown."])
    if data["selection"]:
        lines.append("Selected scope only. " + " ".join(data["selection"].values()))
    if data["hypothetical_mix"]:
        lines.append("Baseline shares are hypothetical.")
    lines.extend("- " + note for note in data["assumptions"])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True, help="One checked card directory")
    parser.add_argument("--endpoint", help="Exact active route, including method")
    parser.add_argument("--workers", type=int)
    parser.add_argument("--pool-size", type=int, dest="pool")
    parser.add_argument("--query-hold-ms", type=float, dest="query")
    parser.add_argument("--cache-hit", type=float, dest="cache", help="Fraction bypassing checkout, e.g. 0.8")
    parser.add_argument("--monthly-usd", default="{}", help='Supplied deltas, e.g. {"cache":25}')
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    args = parser.parse_args(argv)
    try:
        model = baseline(args.repo, args.run)
        card = check_artifacts.load(args.run, "decision.json")["cards"][0]
        options = {k: v for k, v in vars(args).items() if k in LABELS and v is not None}
        costs = json.loads(args.monthly_usd, object_pairs_hook=observations.unique)
        data = compare(model, card, options, args.endpoint, costs)
        data["fingerprint"] = compare_runs.fingerprint(args.run)
        print(json.dumps(data, indent=2, allow_nan=False) if args.format == "json" else render(data))
    except (ValueError, OSError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
