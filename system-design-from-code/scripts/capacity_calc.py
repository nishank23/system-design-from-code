#!/usr/bin/env python3
"""Capacity calculator for the system-design-from-code skill.

Usage:
  capacity_calc.py model.json                  # break points per scenario
  capacity_calc.py model.json --plan plan.json # apply plan steps one by one

Scenarios scale both baseline load and baseline data_gb by the multiplier.
Load is in baseline.load_unit (default rps); baseline.rps is accepted as load.
Schema: see references/model-schema.md. Standard library only.
"""
import argparse
import copy
import json
import math
import sys

TYPES = ("throughput", "concurrency", "storage")


def fail(msg):
    sys.exit(f"error: {msg}")


def normalize_per_unit(d):
    """per_unit is an alias of per_request; keep only per_request so changes apply."""
    if "per_unit" in d:
        d["per_request"] = d.pop("per_unit")


def validate_component(c, where):
    for key in ("name", "type", "limit"):
        if key not in c:
            fail(f"{where}: missing '{key}'")
    if c["type"] not in TYPES:
        fail(f"{where} '{c['name']}': type must be one of {TYPES}")
    if not isinstance(c["limit"], (int, float)) or c["limit"] <= 0:
        fail(f"{where} '{c['name']}': limit must be a positive number")
    if c["type"] == "storage":
        if "per_gb" not in c:
            fail(f"{where} '{c['name']}': storage needs 'per_gb'")
    else:
        normalize_per_unit(c)
        if "per_request" not in c:
            fail(f"{where} '{c['name']}': needs 'per_request' (or 'per_unit')")
        if c["type"] == "concurrency" and "hold_ms" not in c:
            fail(f"{where} '{c['name']}': concurrency needs 'hold_ms'")


def validate_model(model):
    base = model.get("baseline")
    if not isinstance(base, dict) or not ("load" in base or "rps" in base):
        fail("model needs baseline.load (or baseline.rps)")
    if "load" not in base:
        base["load"] = base["rps"]
    base.setdefault("load_unit", "rps")
    if not isinstance(base["load"], (int, float)) or base["load"] <= 0:
        fail("baseline.load must be a positive number")
    comps = model.get("components")
    if not comps:
        fail("model needs a non-empty components list")
    names = set()
    for i, c in enumerate(comps):
        validate_component(c, f"components[{i}]")
        if c["name"] in names:
            fail(f"duplicate component name '{c['name']}'")
        names.add(c["name"])
    if any(c["type"] == "storage" for c in comps) and "data_gb" not in base:
        fail("storage components need baseline.data_gb")


def demand(c, load, data_gb):
    if c["type"] == "throughput":
        return load * c["per_request"]
    if c["type"] == "concurrency":
        return load * c["per_request"] * c["hold_ms"] / 1000.0
    return data_gb * c["per_gb"]


def break_multiplier(c, base):
    d = demand(c, base["load"], base.get("data_gb", 0))
    return math.inf if d <= 0 else c["limit"] / d


def fmt_mult(m):
    return "never" if math.isinf(m) else f"{m:.2f}x"


def first_failure(components, base):
    ranked = sorted(components, key=lambda c: break_multiplier(c, base))
    c = ranked[0]
    return c, break_multiplier(c, base)


def scenario_report(model):
    base = model["baseline"]
    scenarios = model.get("scenarios", [1, 10, 100])
    warn = model.get("warn_at", 0.7)
    comps = model["components"]

    out = [f"# Capacity: {model.get('name', 'system')}", ""]
    out.append(f"Baseline: {base['load']:g} {base['load_unit']}" + (f", {base['data_gb']} GB data" if "data_gb" in base else ""))
    out.append(f"Warn at {warn:.0%} utilization.")
    out.append("")
    header = "| Component | Type | Limit | " + " | ".join(f"{s}x" for s in scenarios) + " | Breaks at |"
    out.append(header)
    out.append("|" + "---|" * (4 + len(scenarios)))
    for c in sorted(comps, key=lambda c: break_multiplier(c, base)):
        cells = []
        for s in scenarios:
            u = demand(c, base["load"] * s, base.get("data_gb", 0) * s) / c["limit"]
            mark = " FAIL" if u >= 1 else (" warn" if u >= warn else "")
            cells.append(f"{u:.0%}{mark}")
        m = break_multiplier(c, base)
        at = fmt_mult(m)
        if not math.isinf(m) and c["type"] != "storage":
            at += f" ({base['load'] * m:,.0f} {base['load_unit']})"
        out.append(f"| {c['name']} | {c['type']} | {c['limit']:g} | " + " | ".join(cells) + f" | {at} |")
    out.append("")
    c, m = first_failure(comps, base)
    out.append(f"First to fail: **{c['name']}** at {fmt_mult(m)}.")
    missing = [c["name"] for c in comps if not c.get("limit_source")]
    if missing:
        out.append("")
        out.append("No limit_source for: " + ", ".join(missing) + ". Find and record one before trusting these results.")
    return "\n".join(out)


def apply_step(components, step, idx):
    comps = {c["name"]: c for c in components}
    order = [c["name"] for c in components]
    for name in step.get("remove_components", []):
        if name not in comps:
            fail(f"step {idx}: remove_components names unknown component '{name}'")
        del comps[name]
        order.remove(name)
    for name, fields in step.get("changes", {}).items():
        if name not in comps:
            fail(f"step {idx}: changes names unknown component '{name}'")
        fields = dict(fields)
        normalize_per_unit(fields)
        comps[name].update(fields)
        validate_component(comps[name], f"step {idx}")
    for j, c in enumerate(step.get("add_components", [])):
        validate_component(c, f"step {idx} add_components[{j}]")
        if c["name"] in comps:
            fail(f"step {idx}: component '{c['name']}' already exists")
        comps[c["name"]] = copy.deepcopy(c)
        order.append(c["name"])
    if not comps:
        fail(f"step {idx}: no components left")
    return [comps[n] for n in order]


def plan_report(model, plan):
    base = model["baseline"]
    comps = copy.deepcopy(model["components"])
    steps = plan.get("steps")
    if not steps:
        fail("plan needs a non-empty steps list")

    out = ["# Plan check", ""]
    out.append("| Step | Monthly delta | Cumulative | First to fail after | Breaks at |")
    out.append("|---|---|---|---|---|")
    c, m = first_failure(comps, base)
    out.append(f"| 0. Current | - | $0.00 | {c['name']} | {fmt_mult(m)} |")
    total = 0.0
    for i, step in enumerate(steps, 1):
        if "title" not in step:
            fail(f"step {i}: missing 'title'")
        if "monthly_cost_delta_usd" not in step:
            fail(f"step {i} '{step['title']}': missing 'monthly_cost_delta_usd'")
        comps = apply_step(comps, step, i)
        delta = float(step["monthly_cost_delta_usd"])
        total += delta
        c, m = first_failure(comps, base)
        out.append(f"| {i}. {step['title']} | ${delta:+,.2f} | ${total:,.2f} | {c['name']} | {fmt_mult(m)} |")
        if not step.get("price_refs") and delta != 0:
            out.append(f"|  | step {i} has a cost but no price_refs |  |  |  |")
    targets = model.get("scenarios", [1, 10, 100])
    out.append("")
    out.append(f"After all steps, the system handles {fmt_mult(m)} baseline before **{c['name']}** fails.")
    covered = [s for s in targets if s <= m]
    out.append("Scenarios covered: " + (", ".join(f"{s}x" for s in covered) if covered else "none") + ".")
    return "\n".join(out)


def load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        fail(f"cannot read {path}: {e}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("model")
    p.add_argument("--plan")
    args = p.parse_args()
    model = load(args.model)
    validate_model(model)
    print(scenario_report(model))
    if args.plan:
        print()
        print(plan_report(model, load(args.plan)))


if __name__ == "__main__":
    main()
