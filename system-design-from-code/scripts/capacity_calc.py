#!/usr/bin/env python3
"""Validate a linear capacity model and optionally apply an ordered costed plan.

Usage:
  capacity_calc.py model.json
  capacity_calc.py model.json --plan plan.json --format json

The import API is analyze(model, plan=None). It returns JSON-serializable data
and raises ValueError for invalid inputs. Standard library only.
"""
import argparse
import copy
import json
import math
import sys

TYPES = ("throughput", "concurrency", "storage")
SECOND_UNITS = ("rps", "requests/s", "requests/second", "requests per second")
RATE_BASES = ("second", "minute", "hour", "day")
BASELINE_STATUSES = ("measured", "user-provided", "documented", "assumed", "unknown")
BASES = ("measured", "documented", "theoretical", "assumed")
STEP_STATUSES = ("planned", "conditional")
COMPLETE_STOPS = ("target_ready", "budget_exceeded", "baseline_over_budget")


def fail(msg):
    raise ValueError(msg)


def _number(value, where, *, positive=False, allow_negative=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        fail(f"{where} must be a finite number")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        fail(f"{where} must be a finite number")
    if not allow_negative and (value < 0 or (positive and value == 0)):
        fail(f"{where} must be {'positive' if positive else 'nonnegative'}")
    return value


def _text(value, where):
    if not isinstance(value, str) or not value.strip():
        fail(f"{where} must be a non-empty string")
    return value


def normalize_per_unit(d):
    """Normalize the legacy demand alias without silently accepting conflicts."""
    if "per_unit" in d:
        _number(d["per_unit"], "per_unit")
        if "per_request" in d:
            _number(d["per_request"], "per_request")
        if "per_request" in d and d["per_request"] != d["per_unit"]:
            fail("per_request and per_unit conflict")
        d["per_request"] = d.pop("per_unit")


def validate_component(c, where):
    if not isinstance(c, dict):
        fail(f"{where} must be an object")
    for key in ("name", "type", "limit"):
        if key not in c:
            fail(f"{where}: missing '{key}'")
    _text(c["name"], f"{where}.name")
    if c["type"] not in TYPES:
        fail(f"{where} '{c['name']}': type must be one of {TYPES}")
    _number(c["limit"], f"{where} '{c['name']}'.limit", positive=True)
    normalize_per_unit(c)
    field = "per_gb" if c["type"] == "storage" else "per_request"
    if field not in c:
        fail(f"{where} '{c['name']}': needs '{field}'")
    _number(c[field], f"{where} '{c['name']}'.{field}")
    if c["type"] == "concurrency":
        if "hold_ms" not in c:
            fail(f"{where} '{c['name']}': concurrency needs 'hold_ms'")
        _number(c["hold_ms"], f"{where} '{c['name']}'.hold_ms")
    ev = c.get("evidence", [])
    if not isinstance(ev, list) or not all(isinstance(e, str) and e.strip() for e in ev):
        fail(f"{where} '{c['name']}'.evidence must be a list of 'path:line' strings")
    if c.get("basis") is not None and c["basis"] not in BASES:
        fail(f"{where} '{c['name']}'.basis must be one of {BASES}")
    if c.get("verify_with") is not None and not isinstance(c["verify_with"], str):
        fail(f"{where} '{c['name']}'.verify_with must be a string")


def _scenario(value, where):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        _number(value, where, positive=True)
        return {"name": f"{value:g}x", "load_factor": value,
                "data_factor": value, "shared_multiplier": True}
    if not isinstance(value, dict):
        fail(f"{where} must be a positive multiplier or scenario object")
    if not ("load_factor" in value or "data_factor" in value):
        fail(f"{where} needs load_factor or data_factor")
    lf = _number(value.get("load_factor", 1), f"{where}.load_factor")
    df = _number(value.get("data_factor", 1), f"{where}.data_factor")
    name = value.get("name", f"load {lf:g}x / data {df:g}x")
    _text(name, f"{where}.name")
    return {"name": name, "load_factor": lf, "data_factor": df,
            "shared_multiplier": False}


def _target(value, scenarios):
    if value is None:
        return None
    if isinstance(value, str):
        for s in scenarios:
            if s["name"] == value:
                return copy.deepcopy(s)
        fail(f"target names unknown scenario '{value}'")
    return _scenario(value, "target")


def validate_model(model):
    """Validate and normalize a model in place (the legacy import contract)."""
    if not isinstance(model, dict):
        fail("model must be an object")
    base = model.get("baseline")
    if not isinstance(base, dict) or not ("load" in base or "rps" in base):
        fail("model needs baseline.load (or baseline.rps)")
    if "rps" in base:
        _number(base["rps"], "baseline.rps", positive=True)
        if "load" in base and base["load"] != base["rps"]:
            fail("baseline.load and baseline.rps conflict")
        base.setdefault("load", base["rps"])
    _number(base["load"], "baseline.load")  # 0 is allowed: absolute break points still apply
    base.setdefault("status", "unknown")
    if base["status"] not in BASELINE_STATUSES:
        fail(f"baseline.status must be one of {BASELINE_STATUSES}")
    if base.get("source") is not None and not isinstance(base["source"], str):
        fail("baseline.source must be a string")
    if base["status"] == "measured" and not (base.get("source") or "").strip():
        fail("baseline.status 'measured' needs a non-empty baseline.source")
    base.setdefault("source", None)
    base.setdefault("load_unit", "rps")
    _text(base["load_unit"], "baseline.load_unit")
    if "data_gb" in base:
        _number(base["data_gb"], "baseline.data_gb")
    if "load_kind" in base and base["load_kind"] not in ("rate", "batch"):
        fail("baseline.load_kind must be 'rate' or 'batch'")
    if "rate_basis" in base and base["rate_basis"] not in RATE_BASES:
        fail(f"baseline.rate_basis must be one of {RATE_BASES}")
    if base.get("load_kind") == "rate" and "rate_basis" not in base:
        fail("explicit rate models need baseline.rate_basis")
    if base.get("load_kind") == "batch" and "rate_basis" in base:
        fail("batch load has no rate_basis; use execution_rate_per_second")
    if base.get("load_kind") == "batch" and base["load_unit"].lower() in SECOND_UNITS:
        fail("batch load needs a records-per-run load_unit, not a per-second unit")
    if base.get("rate_basis", "second") != "second" and base["load_unit"].lower() in SECOND_UNITS:
        fail("load_unit and rate_basis conflict")
    if "execution_rate_per_second" in base:
        _number(base["execution_rate_per_second"],
                "baseline.execution_rate_per_second", positive=True)
        _text(base.get("execution_rate_source"), "baseline.execution_rate_source")
    comps = model.get("components")
    if not isinstance(comps, list) or not comps:
        fail("model needs a non-empty components list")
    names = set()
    for i, c in enumerate(comps):
        validate_component(c, f"components[{i}]")
        if c["name"] in names:
            fail(f"duplicate component name '{c['name']}'")
        names.add(c["name"])
    if any(c["type"] == "storage" for c in comps) and "data_gb" not in base:
        fail("storage components need baseline.data_gb")
    if any(c["type"] == "concurrency" for c in comps):
        _arrival_rate(base)
    for field in ("warn_at", "headroom_threshold"):
        if field in model:
            _number(model[field], field, positive=True)
            if model[field] > 1:
                fail(f"{field} must be at most 1")
    scenarios = model.get("scenarios", [1, 10, 100])
    if not isinstance(scenarios, list) or not scenarios:
        fail("scenarios must be a non-empty list")
    normalized = [_scenario(s, f"scenarios[{i}]") for i, s in enumerate(scenarios)]
    if len({s["name"] for s in normalized}) != len(normalized):
        fail("scenario names must be unique")
    _target(model.get("target"), normalized)
    for field in ("baseline_monthly_cost_usd", "monthly_budget_usd"):
        if field in model and model[field] is not None:
            _number(model[field], field)


def _arrival_rate(base):
    """Return arrivals/second; never interpret records/run as arrivals/second."""
    if base.get("load_kind") == "batch":
        if "execution_rate_per_second" not in base:
            fail("batch concurrency needs baseline.execution_rate_per_second and execution_rate_source")
        return base["execution_rate_per_second"]
    if base.get("load_kind") == "rate":
        if base.get("rate_basis") != "second":
            fail("concurrency requires a per-second rate_basis")
        return base["load"]
    if "rate_basis" in base:
        if base["rate_basis"] != "second":
            fail("concurrency requires a per-second rate_basis")
        return base["load"]
    if base.get("load_unit", "rps").lower() in SECOND_UNITS:
        return base["load"]
    if "execution_rate_per_second" in base:
        return base["execution_rate_per_second"]
    fail("concurrency requires a per-second load or measured execution_rate_per_second")


def _load_is_arrival(base):
    """True when the concurrency arrival rate is baseline.load itself (mirrors _arrival_rate)."""
    return base.get("load_kind") != "batch" and (
        base.get("load_kind") == "rate" or "rate_basis" in base
        or base.get("load_unit", "rps").lower() in SECOND_UNITS)


def demand(c, load, data_gb, arrival_rate=None):
    if c["type"] == "throughput":
        value = load * c["per_request"]
    elif c["type"] == "concurrency":
        value = (load if arrival_rate is None else arrival_rate) * c["per_request"] * (c["hold_ms"] / 1000.0)
    else:
        value = data_gb * c["per_gb"]
    return _number(value, f"computed demand for '{c['name']}'")


BREAK_KEYS = {"throughput": "break_load", "concurrency": "break_arrival_rate", "storage": "break_data_gb"}


def break_point(c):
    """Absolute break point, independent of baseline: load units, arrivals/s or GB; None without unit demand."""
    per = {"throughput": lambda: c["per_request"], "storage": lambda: c["per_gb"],
           "concurrency": lambda: c["per_request"] * c["hold_ms"] / 1000.0}[c["type"]]()
    return None if per == 0 else _number(c["limit"] / per, f"computed break point for '{c['name']}'")


def break_multiplier(c, base):
    """Break point relative to baseline: inf without unit demand, None when the baseline driver is 0."""
    if break_point(c) is None:
        return math.inf
    rate = _arrival_rate(base) if c["type"] == "concurrency" else None
    d = demand(c, base["load"], base.get("data_gb", 0), rate)
    if d == 0:
        return None
    return _number(c["limit"] / d, f"computed break multiplier for '{c['name']}'")


def _rank(c, base):
    """First-failure key: the baseline load (load units) at which c breaks under shared scaling.
    With load > 0 this orders exactly like the multiplier. With load 0, throughput and per-second
    concurrency rank by their absolute break point; components not driven by load rank last."""
    m, load = break_multiplier(c, base), base["load"]
    if load > 0:
        return math.inf if m is None else m * load
    if m is None and (c["type"] == "throughput" or (c["type"] == "concurrency" and _load_is_arrival(base))):
        return break_point(c)
    return math.inf


def fmt_point(value, unit):
    return "no demand per unit" if value is None else f"{value:,.0f} {unit}" if value >= 1e4 else f"{value:.4g} {unit}"


def fmt_mult(m):
    return "no demand under this scenario" if m is None or math.isinf(m) else f"{m:.2f}x"


def first_failure(components, base):
    c = min(components, key=lambda c: _rank(c, base))
    return c, break_multiplier(c, base)


def _failure(components, base, threshold):
    c, multiplier = first_failure(components, base)
    key, zero = _rank(c, base), base["load"] == 0
    out = {"component": None, "multiplier": None, "safe_multiplier": None,
           "break_load": None, "break_load_unit": base["load_unit"],
           "multiplier_basis": f"{base['status']} baseline"}
    if math.isinf(key):
        return {**out, "status": "no baseline load; no load-driven component to rank" if zero
                else "no demand under this scenario"}
    out.update(component=c["name"], break_load=key)
    if zero:
        return {**out, "status": "no baseline load; break_load is the absolute break point, multipliers are undefined"}
    return {**out, "multiplier": multiplier, "safe_multiplier": multiplier * threshold,
            "status": "modeled linear break point"}


def _scenario_result(model, scenario):
    base = model["baseline"]
    warn = model.get("warn_at", 0.7)
    threshold = model.get("headroom_threshold", warn)
    load = _number(base["load"] * scenario["load_factor"], "scenario load")
    data = (_number(base["data_gb"] * scenario["data_factor"], "scenario data_gb")
            if "data_gb" in base else None)
    rows = []
    for c in model["components"]:
        rate = (_number(_arrival_rate(base) * scenario["load_factor"], "scenario arrival rate")
                if c["type"] == "concurrency" else None)
        d = demand(c, load, data if data is not None else 0, rate)
        u = _number(d / c["limit"], f"utilization for '{c['name']}'")
        m = break_multiplier(c, base)
        m = None if m is None or math.isinf(m) else m
        rows.append({"name": c["name"], "type": c["type"], "limit": c["limit"],
                     "limit_source": c.get("limit_source"), "demand": d,
                     "utilization": u, "ready": u < threshold,
                     "status": "fail" if u >= 1 else ("warn" if u >= warn else "ok"),
                     "demand_status": "no demand under this scenario" if d == 0 else "modeled demand",
                     "break_multiplier": m, "safe_multiplier": None if m is None else m * threshold,
                     BREAK_KEYS[c["type"]]: break_point(c),
                     "evidence": c.get("evidence", []), "basis": c.get("basis"),
                     "verify_with": c.get("verify_with")})
    return {**scenario, "load": load, "load_unit": base["load_unit"], "data_gb": data,
            "components": rows, "failed_components": [c["name"] for c in rows if c["status"] == "fail"],
            "covered": all(c["utilization"] < 1 for c in rows),
            "ready": all(c["ready"] for c in rows)}


def apply_step(components, step, idx):
    """Return a new component list; callers must revalidate the whole model."""
    if not isinstance(step, dict):
        fail(f"step {idx} must be an object")
    comps = {c["name"]: copy.deepcopy(c) for c in components}
    order = [c["name"] for c in components]
    removes = step.get("remove_components", [])
    changes = step.get("changes", {})
    additions = step.get("add_components", [])
    if not isinstance(removes, list) or not all(isinstance(n, str) for n in removes):
        fail(f"step {idx}: remove_components must be a list of names")
    if len(set(removes)) != len(removes):
        fail(f"step {idx}: duplicate remove_components names")
    if not isinstance(changes, dict) or not isinstance(additions, list):
        fail(f"step {idx}: changes must be an object and add_components a list")
    for name in removes:
        if name not in comps:
            fail(f"step {idx}: remove_components names unknown component '{name}'")
        del comps[name]
        order.remove(name)
    for name, fields in changes.items():
        if name not in comps:
            fail(f"step {idx}: changes names unknown component '{name}'")
        if not isinstance(fields, dict):
            fail(f"step {idx}: changes for '{name}' must be an object")
        if "name" in fields and fields["name"] != name:
            fail(f"step {idx}: renaming component '{name}' is not supported; remove and add explicitly")
        fields = copy.deepcopy(fields)
        normalize_per_unit(fields)
        comps[name].update(fields)
        validate_component(comps[name], f"step {idx}")
    for j, c in enumerate(additions):
        c = copy.deepcopy(c)
        validate_component(c, f"step {idx} add_components[{j}]")
        if c["name"] in comps:
            fail(f"step {idx}: component '{c['name']}' already exists")
        comps[c["name"]] = c
        order.append(c["name"])
    if not comps:
        fail(f"step {idx}: no components left")
    return [comps[n] for n in order]


def _plan_result(model, plan, scenarios):
    if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list) or not plan["steps"]:
        fail("plan needs a non-empty steps list")
    target = _target(plan.get("target", model.get("target")), scenarios)
    spend = plan.get("baseline_monthly_cost_usd", model.get("baseline_monthly_cost_usd"))
    budget = plan.get("monthly_budget_usd", model.get("monthly_budget_usd"))
    if spend is not None:
        _number(spend, "baseline_monthly_cost_usd")
    if budget is not None:
        _number(budget, "monthly_budget_usd")
    # Validate every supplied change, even if a target or budget stops execution early.
    candidates = []
    candidate = copy.deepcopy(model)
    for i, step in enumerate(plan["steps"], 1):
        if not isinstance(step, dict):
            fail(f"step {i} must be an object")
        _text(step.get("title"), f"step {i}.title")
        if step.get("status", "planned") not in STEP_STATUSES:
            fail(f"step {i}.status must be one of {STEP_STATUSES}")
        if step.get("status") == "conditional" or step.get("condition") is not None:
            _text(step.get("condition"), f"step {i}.condition")
        if step.get("monthly_cost_delta_usd") is None:
            # Unknown cost is allowed only when declared; it is never treated as zero.
            if step.get("cost_status") != "unknown":
                fail(f"step {i}.monthly_cost_delta_usd must be a finite number, "
                     "or null with cost_status 'unknown'")
        else:
            _number(step.get("monthly_cost_delta_usd"),
                    f"step {i}.monthly_cost_delta_usd", allow_negative=True)
        candidate["components"] = apply_step(candidate["components"], step, i)
        validate_model(candidate)
        candidates.append(copy.deepcopy(candidate))

    current = copy.deepcopy(model)
    threshold = model.get("headroom_threshold", model.get("warn_at", 0.7))
    cumulative = 0.0
    total = spend
    applied = []
    warnings = []
    blocked = None

    def budget_state():
        if budget is None:
            return "not_specified"
        if total is None:
            return "unknown"
        return "within_budget" if total <= budget else "over_budget"

    def state():
        results = [_scenario_result(current, s) for s in scenarios]
        target_result = _scenario_result(current, target) if target else None
        return {"scenarios": results,
                "covered_scenarios": [s["name"] for s in results if s["covered"]],
                "ready_scenarios": [s["name"] for s in results if s["ready"]],
                "first_failure": _failure(current["components"], current["baseline"], threshold),
                "target": target_result,
                "target_ready": target_result["ready"] if target_result else None,
                "total_monthly_cost_usd": total, "cumulative_delta_usd": cumulative,
                "budget_status": budget_state()}

    initial = state()
    if budget is not None and spend is None:
        # Unknown spend never ends a plan: steps still apply and budget_status stays unknown.
        warnings.append("Total monthly budget cannot be checked without baseline operating spend; "
                        "steps are applied and budget_status is unknown.")
    if budget is not None and spend is not None and spend > budget:
        stop = "baseline_over_budget"
    elif initial["target_ready"]:
        stop = "target_ready"
    else:
        stop = "steps_exhausted"
        for i, (step, candidate) in enumerate(zip(plan["steps"], candidates), 1):
            delta = step.get("monthly_cost_delta_usd")
            next_cumulative = None if delta is None or cumulative is None else cumulative + delta
            if next_cumulative is not None and not math.isfinite(next_cumulative):
                fail(f"step {i}: cumulative monthly cost is not finite")
            next_total = spend + next_cumulative if spend is not None and next_cumulative is not None else None
            if delta is None:
                warnings.append(f"Step {i} cost is unknown; cumulative and total cost from this step on are unknown.")
            if next_total is not None:
                _number(next_total, f"step {i} total monthly cost")
            if budget is not None and next_total is not None and next_total > budget:
                stop = "budget_exceeded"
                blocked = {"index": i, "title": step["title"],
                           "proposed_total_monthly_cost_usd": next_total,
                           "monthly_cost_delta_usd": delta}
                break
            current = candidate
            cumulative, total = next_cumulative, next_total
            record = {"index": i, "title": step["title"], "status": step.get("status", "planned"),
                      "condition": step.get("condition"), "monthly_cost_delta_usd": delta, "price_refs": step.get("price_refs", []), **state()}
            applied.append(record)
            if delta not in (0, None) and not step.get("price_refs"):
                warnings.append(f"Step {i} has a cost but no price_refs; pricing is unverified.")
            if record["target_ready"]:
                stop = "target_ready"
                break
    if target is None:
        warnings.append("No target supplied; target readiness is unknown.")
    if spend is None:
        warnings.append("Baseline operating spend is unknown; cumulative deltas are not total monthly cost.")
    final = state()
    biggest = max(scenarios, key=lambda s: (s["load_factor"], s["data_factor"]))["name"]
    outcome = next(s for s in final["scenarios"] if s["name"] == biggest)
    # Every scenario, not only the largest load factor: independent data scenarios can fail on their own.
    complete = stop in COMPLETE_STOPS or all(s["ready"] for s in final["scenarios"])
    if not complete:
        warnings.append(f"Plan ends before {biggest}; add steps, marked conditional when evidence is missing.")
    return {"initial": initial, "steps": applied, "applied_step_count": len(applied),
            "planned_step_count": len(plan["steps"]), "stop_reason": stop,
            "conditional_step_count": sum(s.get("status") == "conditional" for s in plan["steps"]),
            "baseline_monthly_cost_usd": spend, "monthly_budget_usd": budget,
            "blocked_step": blocked, "warnings": warnings, "max_scenario": biggest,
            "reaches_max_scenario": outcome["covered"], "max_scenario_ready": outcome["ready"],
            "plan_complete": complete, **final}


def analyze(model, plan=None):
    """Return validated modeled capacity; never mutate supplied input dictionaries."""
    model = copy.deepcopy(model)
    no_status = isinstance(model, dict) and isinstance(model.get("baseline"), dict) and "status" not in model["baseline"]
    validate_model(model)
    scenarios = [_scenario(s, f"scenarios[{i}]")
                 for i, s in enumerate(model.get("scenarios", [1, 10, 100]))]
    threshold = model.get("headroom_threshold", model.get("warn_at", 0.7))
    missing = [c["name"] for c in model["components"] if not c.get("limit_source")]
    warnings = ["No limit_source for: " + ", ".join(missing) + "; limits are unverified."] if missing else []
    if no_status:
        warnings.append("baseline.status missing; treated as unknown. Read absolute break points first.")
    elif model["baseline"]["status"] in ("assumed", "unknown"):
        warnings.append(f"Baseline load is {model['baseline']['status']}; read absolute break points first.")
    if model["baseline"]["load"] == 0:
        warnings.append("Baseline load is 0; multipliers are undefined, use each component's absolute break point.")
    unverified = [f"'{c['name']}'" for c in model["components"] if c["type"] == "concurrency"
                  and c.get("basis") != "measured" and not (c.get("verify_with") or "").strip()]
    if unverified:
        warnings.append(f"Concurrency {', '.join(unverified)}: hold time basis is not measured and no verify_with "
                        "names the measurement that would confirm it.")
    shared = any(s["shared_multiplier"] for s in scenarios)
    if not all(s["shared_multiplier"] for s in scenarios):
        warnings.append("first_failure assumes load and data grow together; with independent scenario factors, "
                        "read each scenario's failed components instead.")
    assumption = ("Numeric scenarios scale load and data together; object scenarios use independent factors."
                  if shared else "Load and data use independent scenario factors.")
    if "load_kind" not in model["baseline"]:
        warnings.append("Legacy load model: inferred units. New models should declare load_kind and rate_basis for rates.")
    result = {"schema_version": 1, "name": model.get("name", "system"),
              "baseline": model["baseline"], "warn_at": model.get("warn_at", 0.7),
              "headroom_threshold": threshold, "scaling_assumption": assumption,
              "scenarios": [_scenario_result(model, s) for s in scenarios],
              "first_failure": _failure(model["components"], model["baseline"], threshold),
              "warnings": warnings}
    target = _target(model.get("target"), scenarios)
    result["target"] = _scenario_result(model, target) if target else None
    result["target_ready"] = result["target"]["ready"] if target else None
    if plan is not None:
        result["plan"] = _plan_result(model, copy.deepcopy(plan), scenarios)
    return result


def _fmt_failure(f):
    """Absolute break point first; a multiplier only with its baseline basis when that is not trustworthy."""
    point = fmt_point(f["break_load"], f["break_load_unit"])
    if f["multiplier"] is None:
        return f"{point} (no baseline load; multiplier undefined)"
    if f["multiplier_basis"] in ("assumed baseline", "unknown baseline"):
        return f"{point} ({fmt_mult(f['multiplier'])} relative to an {f['multiplier_basis']})"
    return f"{fmt_mult(f['multiplier'])} ({point})"


def _render_scenarios(result):
    base = result["baseline"]
    units = {"throughput": base["load_unit"], "concurrency": "arrivals/s", "storage": "GB"}
    out = [f"# Capacity: {result['name']}", "",
           f"Baseline: {base['load']:g} {base['load_unit']}" +
           (f", {base['data_gb']:g} GB data" if "data_gb" in base else "") +
           f" ({base['status']}" + (f"; source: {base['source']}" if base.get("source") else "") + ")",
           f"Warn at {result['warn_at']:.0%}; readiness requires every component strictly below {result['headroom_threshold']:.0%}.",
           result["scaling_assumption"], "",
           "| Component | Type | Limit | " + " | ".join(s["name"] for s in result["scenarios"]) + " | Breaks at (absolute / multiplier) |",
           "|" + "---|" * (4 + len(result["scenarios"]))]
    first = result["scenarios"][0]["components"]
    for i, c in enumerate(first):
        cells = []
        for s in result["scenarios"]:
            row = s["components"][i]
            cells.append(f"{row['utilization']:.0%}" +
                         (" FAIL" if row["status"] == "fail" else " warn" if row["status"] == "warn" else ""))
        out.append(f"| {c['name']} | {c['type']} | {c['limit']:g} | " + " | ".join(cells) +
                   f" | {fmt_point(c[BREAK_KEYS[c['type']]], units[c['type']])}"
                   + (f" / {c['break_multiplier']:.2f}x" if c["break_multiplier"] is not None else "") + " |")
    failure = result["first_failure"]
    out.extend(["", (f"First to fail: **{failure['component']}** at {_fmt_failure(failure)}."
                     if failure["component"] else f"All components: {failure['status']}.")])
    for s in result["scenarios"]:
        out.append(f"{s['name']}: raw capacity {'covered' if s['covered'] else 'failed'}; headroom {'ready' if s['ready'] else 'not ready'}.")
    out.extend(["", *result["warnings"]])
    return "\n".join(out).rstrip()


def _money(value):
    return "unknown" if value is None else f"${value:,.2f}"


def _render_plan(plan):
    out = ["# Plan check", "",
           "| Step | Monthly delta | Cumulative delta | Total monthly cost | First to fail after | Breaks at |",
           "|---|---|---|---|---|---|"]
    for row in [{"index": 0, "title": "Current", "monthly_cost_delta_usd": 0, **plan["initial"]}, *plan["steps"]]:
        f = row["first_failure"]
        if row.get("status") == "conditional":
            row = {**row, "title": f"{row['title']} (conditional: {row['condition']})"}
        delta = row["monthly_cost_delta_usd"]
        out.append(f"| {row['index']}. {row['title']} | {'unknown' if delta is None else f'${delta:+,.2f}'} | "
                   f"{_money(row['cumulative_delta_usd'])} | {_money(row['total_monthly_cost_usd'])} | "
                   f"{f['component'] or 'none modeled'} | {_fmt_failure(f) if f['component'] else fmt_mult(None)} |")
    out.extend(["", f"Stop reason: {plan['stop_reason']}.",
                f"Target ready: {str(plan['target_ready']).lower() if plan['target_ready'] is not None else 'unknown'}.",
                f"Budget status: {plan['budget_status']}.",
                "Scenarios covered: " + (", ".join(plan["covered_scenarios"]) or "none") + ".",
                "Scenarios with required headroom: " + (", ".join(plan["ready_scenarios"]) or "none") + ".",
                f"Conditional steps: {plan['conditional_step_count']}.",
                f"Plan complete: {str(plan['plan_complete']).lower()} ({plan['max_scenario']}: raw capacity "
                f"{'covered' if plan['reaches_max_scenario'] else 'failed'}; headroom "
                f"{'ready' if plan['max_scenario_ready'] else 'not ready'})."])
    if plan["blocked_step"]:
        b = plan["blocked_step"]
        out.append(f"Step {b['index']} ({b['title']}) not applied: proposed monthly total {_money(b['proposed_total_monthly_cost_usd'])} exceeds budget {_money(plan['monthly_budget_usd'])}.")
    out.extend(plan["warnings"])
    return "\n".join(out)


def scenario_report(model):
    return _render_scenarios(analyze(model))


def plan_report(model, plan):
    return _render_plan(analyze(model, plan)["plan"])


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        fail(f"cannot read {path}: {e}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("model")
    parser.add_argument("--plan")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    args = parser.parse_args()
    try:
        result = analyze(load(args.model), load(args.plan) if args.plan else None)
        if args.format == "json":
            print(json.dumps(result, indent=2, allow_nan=False))
        else:
            print(_render_scenarios(result))
            if "plan" in result:
                print("\n" + _render_plan(result["plan"]))
    except (ValueError, OverflowError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
