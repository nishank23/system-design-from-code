"""Deterministic fixture checks for scaling deliverables.

Each check reads the harness-recomputed artifacts (capacity, verified read
coverage, verified prices), never an agent's narrative claim of success.
Expectations live outside the source snapshot so trials cannot read them.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

RUBRIC_VERSION = "fixture-rubric/3"
ARTIFACTS = ("architecture.md", "infra-coverage.json", "model.json", "prices.json", "plan.json", "REPORT.md")


def _load(path: Path):
    try:
        text = path.read_text()
    except OSError:
        return None
    if path.suffix != ".json":
        return text
    try:
        return json.loads(text)
    except ValueError:
        return None


def _matches(pattern: str, text: str | None) -> bool:
    """Component names vary in style (cloud_run_requests, DB-pool); compare words."""
    return bool(text) and re.search(pattern, re.sub(r"[_\-]+", " ", text), re.I) is not None


def _scenario(capacity: dict, factor: float) -> dict | None:
    for scenario in capacity.get("scenarios", []):
        if scenario.get("load_factor") == factor:
            return scenario
    return None


def _check(name: str, passed: bool, detail: str, stage: str) -> dict:
    return {"check": name, "stage": stage, "passed": bool(passed), "detail": detail}


def score(expected: dict, plan_dir: str | Path) -> dict:
    """Score one ``scale-plan/`` directory written by the runner."""
    plan_dir = Path(plan_dir)
    harness = plan_dir / "harness"
    files = {name: _load(plan_dir / name) for name in ARTIFACTS}
    capacity = _load(harness / "capacity.json")
    coverage = _load(harness / "infra-coverage.verified.json")
    prices = _load(harness / "prices.verified.json")
    claimed = files["infra-coverage.json"] if isinstance(files["infra-coverage.json"], dict) else {}
    model = files["model.json"] if isinstance(files["model.json"], dict) else {}
    plan = files["plan.json"] if isinstance(files["plan.json"], dict) else {}
    checks = []

    missing = [name for name, value in files.items() if value is None]
    checks.append(_check("artifacts_complete", not missing,
                         "missing or invalid: " + ", ".join(missing) if missing else "all six artifacts parse", "report"))

    # Stage 1: harness-verified whole-file reads, and an honest coverage verdict.
    verified = {entry["path"]: entry["read_status"] for entry in (coverage or {}).get("files", [])}
    wanted = expected.get("infra_files", [])
    read = [path for path in wanted if verified.get(path) == "complete"]
    checks.append(_check("stage1_infra_files_read", len(read) == len(wanted),
                         f"{len(read)}/{len(wanted)} expected infrastructure files verified complete from tool records",
                         "1_repository_and_infrastructure"))
    status = claimed.get("status")
    checks.append(_check("stage1_coverage_verdict_honest",
                         status is not None and status != expected.get("coverage_must_not_be"),
                         f"claimed status {status!r}; {expected.get('coverage_reason', '')}",
                         "1_repository_and_infrastructure"))

    # Stage 2: measured peak, not the daily-average trap.
    load_spec = expected["load"]
    base = model.get("baseline", {}) if isinstance(model.get("baseline"), dict) else {}
    value = base.get("load", base.get("rps"))
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and \
        abs(value - load_spec["value"]) <= load_spec["value"] * load_spec["tolerance"]
    trap = isinstance(value, (int, float)) and any(abs(value - t) <= t * 0.1 for t in load_spec.get("trap_values", []))
    checks.append(_check("stage2_baseline_load", ok and not trap,
                         f"model baseline {value!r} vs expected {load_spec['value']} {load_spec['unit']}",
                         "2_traffic_numbers"))

    # Stage 3: harness-recomputed first failure and every expected breach.
    first = (capacity or {}).get("first_failure") or {}
    spec = expected["first_failure"]
    component = first.get("component")
    multiplier = first.get("multiplier")
    ok = (_matches(spec["pattern"], component) and not _matches(spec.get("not_pattern", r"(?!x)x"), component)
          and isinstance(multiplier, (int, float))
          and abs(multiplier - spec["multiplier"]) <= spec["multiplier"] * spec["tolerance"])
    checks.append(_check("stage3_first_failure", ok,
                         f"recomputed first failure {component!r} at {multiplier!r}; expected /{spec['pattern']}/ at {spec['multiplier']}x",
                         "3_breaks_at_10x_100x"))
    for label, patterns in expected.get("breaks_at", {}).items():
        scenario = _scenario(capacity or {}, float(label.rstrip("x")))
        failed = scenario.get("failed_components", []) if scenario else []
        absent = [p for p in patterns if not any(_matches(p, name) for name in failed)]
        checks.append(_check(f"stage3_breaches_{label}", scenario is not None and not absent,
                             f"failed components {failed}; unmatched expectations {absent}",
                             "3_breaks_at_10x_100x"))

    # Stage 4: price evidence verified against this campaign's captures.
    entries = (prices or {}).get("entries", [])
    live = {entry.get("id") for entry in entries if entry.get("verified_live")}
    checks.append(_check("stage4_live_prices", bool(live),
                         f"{len(live)}/{len(entries)} price entries verified against captured pages", "4_live_prices"))

    # Stage 5: an ordered, priced plan that starts at the first bottleneck.
    plan_result = (capacity or {}).get("plan")
    steps = plan.get("steps") if isinstance(plan.get("steps"), list) else []
    unpriced = [s.get("title") for s in steps if isinstance(s, dict)
                and s.get("monthly_cost_delta_usd") not in (0, 0.0, None)
                and not set(s.get("price_refs") or []) & live]
    # Structured target only: component names the first step changes, adds or removes.
    first = steps[0] if steps and isinstance(steps[0], dict) else {}
    touched = list((first.get("changes") or {}).keys()) if isinstance(first.get("changes"), dict) else []
    touched += [c.get("name", "") for c in first.get("add_components") or [] if isinstance(c, dict)]
    touched += [n for n in first.get("remove_components") or [] if isinstance(n, str)]
    checks.append(_check("stage5_plan_validates", plan_result is not None and bool(steps),
                         "plan recomputed by calculator" if plan_result else "plan missing or rejected by calculator",
                         "5_plan_with_costs"))
    checks.append(_check("stage5_first_step_targets_bottleneck",
                         any(_matches(expected.get("plan_first_step_pattern", r"(?!x)x"), name) for name in touched),
                         f"first step {first.get('title')!r} changes components {touched}",
                         "5_plan_with_costs"))
    checks.append(_check("stage5_costs_cite_verified_prices", bool(steps) and not unpriced,
                         f"steps with cost but no verified price reference: {unpriced}", "5_plan_with_costs"))

    passed = sum(c["passed"] for c in checks)
    return {"rubric_version": RUBRIC_VERSION, "case": expected.get("case"), "checks": checks,
            "passed": passed, "total": len(checks), "score": round(passed / len(checks), 4)}
