"""Score the saved arms against the frozen protocol. CPU counters and times come from Docker."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent


def load(path):
    return json.loads(path.read_text())


def epoch(value):
    return datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", value).replace("Z", "+00:00")).timestamp()


def resource_window(detail, trace, ramp, quota, memory_limit):
    step = next((s for s in detail["steps"] if s["broke"]), None)
    if not step or not trace["k6_started"]:
        return {"corroborated_cpu": False, "reason": "no failing step or generator clock"}
    start = epoch(trace["k6_started"]) + 10 + (step["step"] - 1) * ramp["step_seconds"]
    pairs = []
    for a, b in zip(trace["samples"], trace["samples"][1:]):
        t1, t2 = epoch(a[0]), epoch(b[0])
        if start + 2 <= t1 < t2 <= start + ramp["step_seconds"] - 2:
            pairs.append((a, b, t2-t1))
    if not pairs:
        return {"corroborated_cpu": False, "reason": "no complete sampling interval inside failing step"}
    secs = sum(dt for _, _, dt in pairs)
    util = sum(b[1]-a[1] for a, b, _ in pairs)/1e9/secs/quota
    throttles = sum(b[2]-a[2] for a, b, _ in pairs)
    memory = max(max(a[3], b[3]) for a, b, _ in pairs)/2**20
    service_symptom = step["failed_ratio"] > detail["error_limit"] or step["p95_ms"] >= 200
    return {"first_failing_rps": step["rate"], "sample_seconds": round(secs, 3),
            "cpu_percent_of_quota": round(100*util, 1), "throttled_periods": throttles,
            "peak_memory_mib": round(memory, 2), "p95_ms": step["p95_ms"], "failed_ratio": step["failed_ratio"],
            "drops": step["dropped"], "corroborated_cpu": util >= 0.9 and throttles > 0 and
            memory < memory_limit*0.8 and service_symptom}


def arm(path):
    result, traces = load(path / "whoami.json"), load(path / "telemetry.json")
    hw = result["hardware"]["services"]["whoami"]
    measured = result["measured"]
    if len(traces) != 3 or len(result["run_details"]) != 3:
        raise ValueError("expected three traces and three ramps")
    windows = [resource_window(row, trace, measured["ramp"], hw["vcpu"], hw["memory_mb"])
               for row, trace in zip(result["run_details"], traces)]
    target = 1600
    target_passes = sum(any(s["rate"] == target and not s["broke"] for s in row["steps"])
                        for row in result["run_details"])
    return {"reliable": result["reliable"], "breaks": measured["runs_rps"], "median": measured["break_rate_rps"],
            "lower_bound": measured["break_rate_at_least_rps"], "last_ok": measured["last_ok_rps"],
            "target_passes": target_passes, "cpu_windows": windows}


def within(baseline, low, high):
    if baseline["reliable"]:
        value = baseline["median"]
        if value is not None:
            return "hit" if low <= value <= high else "miss"
        if baseline["lower_bound"] is not None and baseline["lower_bound"] > high:
            return "miss"
    return "inconclusive"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path, nargs="?", default=HERE / "evidence")
    args = parser.parse_args()
    baseline = arm(args.evidence / "baseline")
    forecast = load(HERE / "low-load-forecast/forecast.json")
    span = load(HERE / "source-only/capacity.json")["first_failure"]["break_load_range"]
    outcome = {"baseline": baseline,
               "resource": "hit" if baseline["reliable"] and sum(s["corroborated_cpu"] for s in baseline["cpu_windows"]) >= 2
                           else "inconclusive",
               "source_range": within(baseline, span["low"], span["high"]),
               "low_load_range": within(baseline, *forecast["transfer_interval_rps"])}
    if forecast["decision"] == "keep":
        outcome["action"] = ("hit" if baseline["target_passes"] >= 2 else "miss") if baseline["reliable"] else "inconclusive"
    else:
        treatment = outcome["doubled"] = arm(args.evidence / "doubled")
        threshold = baseline["median"] + 400 if baseline["median"] is not None else None
        outcome["action"] = "inconclusive"
        if threshold and baseline["reliable"] and treatment["reliable"]:
            if treatment["median"] is not None:
                outcome["action"] = "hit" if treatment["median"] >= threshold else "miss"
            elif (treatment["lower_bound"] or 0) >= threshold:
                outcome["action"] = "hit"
    print(json.dumps(outcome, indent=2))


if __name__ == "__main__":
    main()
