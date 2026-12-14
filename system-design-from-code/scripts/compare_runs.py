#!/usr/bin/env python3
"""Say what changed between two runs of the analysis, and which source lines explain it.

Usage:
  compare_runs.py OLD_RUN NEW_RUN [--format json]
  compare_runs.py NEW_RUN            (compares with the run before it in the same folder)
  compare_runs.py --baseline BASE_RUN NEW_RUN [--format json]   (against an approved baseline, for sign-off)

Reads model.json and capacity.json from each run directory, and plan.json, prices.json and
decision.md when present. Prints the first failure, its break point and the monthly cost in
each run, the cited source lines whose quoted text differs between the runs, the model inputs
that differ, and one line starting "Since last run:" for the decision card.

Nothing is recalculated except a plan's cost, which capacity_calc.py gives. A source line counts
as changed when a component's evidence quotes it in one run and not in the other; a quote that
only moved to another line is not a change.
Comparability comes first: the workload kind (load_kind), load_unit and rate_basis must match, and each
run's target (its "target", or its largest scenario) is resolved. Runs whose workloads differ are reported
"incomparable". When they match, a target edit is reported apart from capacity changes: the status of every
component with each run at its own target, and both models at the new run's target as an absolute load, so a
change in what the model says the system can carry is not confused with a change in what it is asked to
carry. Evidence gaps that stand in the way of sign-off are listed: assumed or unsourced limits, assumed
inputs without a range, missing verify_with, an unverified deployment and unverified prices.

Exit 0 compared, 1 no previous run to compare with, 2 unreadable input. With --baseline: 0 comparable and no
component got worse at the agreed target, 1 a component got worse there (a capacity regression), 2
unreadable input, 3 incomparable. Standard library only.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import capacity_calc  # noqa: E402
import decision_card  # noqa: E402

RUN_NAME = re.compile(r"\d{8}T\d{6}Z")  # a run directory named by its UTC start time
INPUTS = ("type", "limit", "per_request", "per_request_mb", "per_gb", "hold_ms", "hit_ratio", "instances",
          "ranges", "curve", "cpu_ms", "background_cpu_ms", "background_vcpu", "quota_status", "queueing")
BASELINE = ("load", "load_unit", "data_gb", "status")
COST_LINE = re.compile(r"^\W*Cost\W*:\W*(.+?)\s*$", re.I | re.M)
MAX_NAMED = 3  # source lines named in the "Since last run" line


def fingerprint(run):
    """Bind a successful card to the files that were checked, without touching prior runs."""
    digest = hashlib.sha256()
    for name in ("model.json", "capacity.json", "decision.json", "decision.md", "next.json", "plan.json"):
        path = Path(run) / name
        if path.is_file():
            digest.update(name.encode() + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def checked(run):
    art = read_run(run)
    checks = art["checks.json"] or {}
    if (checks.get("status") != "pass" or checks.get("mode") != "card" or checks.get("failures") != []
            or checks.get("computed", {}).get("fingerprint") != fingerprint(run)):
        raise ValueError(f"{run} is not an intact checked card. Recheck the original evidence.")
    return art["model.json"]


def scope(model):
    info = model["conversation"]
    base = model["baseline"]
    result = {k: info[k] for k in ("workload", "service", "environment")}
    if any(not isinstance(v, str) or not v.strip() for v in result.values()):
        raise ValueError("Identify workload, service and environment")
    result.update(route=model.get("selection", {}).get("route"))
    result.update(load_unit=base["load_unit"], load_kind=base.get("load_kind", "rate"),
                  rate_basis=base.get("rate_basis", "second"))
    return result


def bucket(model):
    return model["baseline"].get("observation", {}).get("bucket_seconds")


def _siblings(run, artifact):
    """A shared output parent can include private directories unrelated to this run."""
    for path in run.parent.iterdir():
        try:
            if path != run and not path.is_symlink() and path.is_dir() and (path / artifact).is_file():
                yield path
        except PermissionError:
            continue


def resolve_card(run, model, selected=None):
    """Find a checked sibling in the same scope once. Save its identity for deterministic replay."""
    parent = run.parent
    if selected and (selected.resolve().parent != parent or selected.resolve() == run or selected.is_symlink()):
        raise ValueError("Select a different checked run under the same output parent")
    candidates = [selected.resolve()] if selected else sorted(
        _siblings(run, "checks.json"),
        key=lambda d: ((d / "capacity.json").stat().st_mtime_ns if (d / "capacity.json").is_file() else 0, d.name),
        reverse=True)
    for path in candidates:
        try:
            old = checked(path)
            if scope(old) != scope(model) or (bucket(model) and bucket(old) and bucket(old) != bucket(model)):
                raise ValueError("Incomparable workload, service, environment, units or bucket duration")
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            if selected:
                raise ValueError(f"Cannot use previous card: {exc}") from exc
            continue
        return path
    return None


def check_scope(run, model):
    """A scope is agent-supplied. Verify it against every identity the observation carries."""
    try:
        identity = scope(model)
        selection = model.get("selection", {})
        if selection.get("service", identity["service"]) != identity["service"]:
            return ["Selected Compose service differs from conversation scope"]
        obs = model["baseline"].get("observation", {})
        if obs and identity["workload"] != obs["workload"]:
            return ["Workload differs from the traffic export"]
        if "cpu_observation" in model:
            cpu = next(c for c in model["components"] if c["type"] == "cpu")
            if identity["service"] != cpu["service"] or identity["workload"] != model["workload_evidence"]["cite"]:
                return ["CPU service or handler differs from conversation scope"]
        previous = previous_run(run, model)
        if "hypothetical_mix" in model:
            if not previous or not model.get("route_import") or checked(previous).get("route_import") != model["route_import"]:
                return ["Hypothetical mix must replay the same route evidence as the checked prior run"]
    except (KeyError, StopIteration, AttributeError, TypeError, OSError, ValueError) as exc:
        return [f"Invalid conversation scope or checked lineage: {exc}"]
    return []


def previous_run(run, model=None):
    """The run before `run` in the same folder, or None. Folders named by a UTC timestamp are ordered by name;
    any other folder counts when its capacity.json is not newer than this run's."""
    run = Path(run).resolve()
    if model is None and (run / "model.json").is_file():
        model = json.loads((run / "model.json").read_text())
    if model and "conversation" in model:
        link = model["conversation"].get("previous")
        if not link:
            return None
        path = resolve_card(run, model, run.parent / link["run"])
        if link["fingerprint"] != fingerprint(path):
            raise ValueError("Previous card changed since this analysis")
        return path
    mine = run / "capacity.json"
    others = _siblings(run, "capacity.json")
    if RUN_NAME.fullmatch(run.name):
        others = [d for d in others if RUN_NAME.fullmatch(d.name) and d.name < run.name]
        return max(others, key=lambda d: d.name, default=None)
    if not mine.is_file():
        return None
    others = [d for d in others if (d / "capacity.json").stat().st_mtime <= mine.stat().st_mtime]
    return max(others, key=lambda d: (d / "capacity.json").stat().st_mtime, default=None)


def read_run(run):
    """The parsed artifacts of one run. Raises ValueError when model.json or capacity.json cannot be read."""
    run, art = Path(run), {}
    for name in ("model.json", "capacity.json", "plan.json", "prices.json", "deployment.json", "checks.json", "decision.json"):
        try:
            art[name] = json.loads((run / name).read_text()) if (run / name).is_file() else None
        except (OSError, ValueError) as exc:
            raise ValueError(f"cannot read {run / name}: {exc}") from exc
    for name in ("model.json", "capacity.json"):
        if not isinstance(art[name], dict):
            raise ValueError(f"{run / name} is missing or is not a JSON object")
    art["decision.md"] = (run / "decision.md").read_text() if (run / "decision.md").is_file() else None
    return art


def break_point(failure):
    """A first_failure block's break point as capacity_calc.py prints it: the range when it has one."""
    if not failure.get("component"):
        return "none modeled"
    span = failure.get("break_load_range")
    if isinstance(span, dict) and span.get("low") != span.get("high"):
        return capacity_calc.fmt_range(span, failure["break_load_unit"])
    return capacity_calc.fmt_point(failure.get("break_load"), failure["break_load_unit"])


def cost(art):
    """Monthly cost of a run's plan as the calculator totals it; without a plan, the Cost line of its first
    decision card; otherwise unknown."""
    if isinstance(art["plan.json"], dict) and art["plan.json"].get("steps"):
        try:
            plan = capacity_calc.analyze(art["model.json"], art["plan.json"], art["prices.json"])["plan"]
        except (ValueError, KeyError, TypeError, AttributeError):
            return "unknown"
        delta = plan["cumulative_delta"]
        return "unknown" if delta is None else f"{plan['currency']} {delta:,.2f} per month"
    if art.get("decision.json") is not None:
        document = art["decision.json"]
        cards = document.get("cards") if isinstance(document, dict) else None
        if not isinstance(cards, list) or not cards or not isinstance(cards[0], dict):
            raise ValueError("decision.json needs a nonempty array of cards")
        return decision_card.format_cost(cards[0].get("cost"))
    # Archived runs from before decision.json only recorded the displayed cost.
    match = COST_LINE.search(art.get("decision.md") or "")
    return " ".join(re.sub(r"[*`]", "", match.group(1)).split()) if match else "unknown"


def _components(model):
    return {c["name"]: c for c in model.get("components") or [] if isinstance(c, dict) and isinstance(c.get("name"), str)}


def _names(old, new):
    """Component names in the new model's order, then those only the old model has."""
    return list(new) + [name for name in old if name not in new]


def _quotes(component):
    """{quote with spaces collapsed: citation} for one component's evidence."""
    found = {}
    for entry in component.get("evidence") or []:
        if isinstance(entry, dict) and isinstance(entry.get("quote"), str) and isinstance(entry.get("cite"), str):
            found.setdefault(" ".join(entry["quote"].split()), entry["cite"])
    return found


def changed_lines(old_model, new_model):
    """Cited source lines that differ: [{"component", "old_cite", "old_quote", "new_cite", "new_quote"}].
    A removed quote is paired with an added one from the same file; an unpaired side is None."""
    rows, old, new = [], _components(old_model), _components(new_model)
    for name in _names(old, new):
        before, after = _quotes(old.get(name, {})), _quotes(new.get(name, {}))
        gone = [(cite, quote) for quote, cite in before.items() if quote not in after]
        added = [(cite, quote) for quote, cite in after.items() if quote not in before]
        for cite, quote in gone:
            path = cite.rsplit(":", 1)[0]
            match = next((item for item in added if item[0].rsplit(":", 1)[0] == path), None)
            if match:
                added.remove(match)
            rows.append({"component": name, "old_cite": cite, "old_quote": quote,
                         "new_cite": match[0] if match else None, "new_quote": match[1] if match else None})
        rows += [{"component": name, "old_cite": None, "old_quote": None, "new_cite": cite, "new_quote": quote}
                 for cite, quote in added]
    return rows


def changed_inputs(old_model, new_model):
    """Model inputs that differ: [{"where", "field", "old", "new"}]; an added or removed component is one row."""
    rows, old, new = [], _components(old_model), _components(new_model)
    for field in BASELINE:
        a, b = (old_model.get("baseline") or {}).get(field), (new_model.get("baseline") or {}).get(field)
        if a != b:
            rows.append({"where": "baseline", "field": field, "old": a, "new": b})
    for name in _names(old, new):
        if name not in old or name not in new:
            rows.append({"where": name, "field": "component", "old": "present" if name in old else "absent",
                         "new": "present" if name in new else "absent"})
            continue
        rows += [{"where": name, "field": field, "old": old[name].get(field), "new": new[name].get(field)}
                 for field in INPUTS if old[name].get(field) != new[name].get(field)]
    return rows


STATUS_ORDER = {"ok": 0, "warn": 1, "fail": 2}
CONTENTION = ("concurrency", "cpu")  # components whose assumed hold or CPU time needs a measurement named


def _normal(model):
    """model.json validated and normalised as the calculator reads it (load_unit, status and so on filled in)."""
    normal = json.loads(json.dumps(model))
    capacity_calc.validate_model(normal)
    return normal


def workload(normal):
    base = normal["baseline"]
    if "conversation" in normal:
        return scope(normal)
    return {"load_kind": base.get("load_kind"), "load_unit": base["load_unit"], "rate_basis": base.get("rate_basis")}


def target_of(normal):
    """The load a run is judged at: its target, or its largest scenario. {"name", "load_factor", "data_factor",
    "load", "load_unit", "source"}."""
    base = normal["baseline"]
    scenarios = [capacity_calc._scenario(s, "scenario") for s in normal.get("scenarios", [1, 10, 100])]
    chosen = capacity_calc._target(normal.get("target"), scenarios)
    source = "target"
    if chosen is None:
        chosen, source = max(scenarios, key=lambda s: s["load_factor"]), "largest scenario"
    return {"name": chosen["name"], "load_factor": chosen["load_factor"], "data_factor": chosen["data_factor"],
            "load": None if base["load"] is None else base["load"] * chosen["load_factor"], "load_unit": base["load_unit"],
            "data_gb": base["data_gb"] * chosen["data_factor"] if base.get("data_gb") is not None else None,
            "source": source}


def _fmt_target(target):
    return f"{target['name']} ({capacity_calc.fmt_point(target['load'], target['load_unit'])})"


def rows_at(normal, target):
    """{component: {"status", "utilization"}} for a model judged at a target scenario."""
    scenario = {"name": target["name"], "load_factor": target["load_factor"], "data_factor": target["data_factor"]}
    result = capacity_calc.analyze({**{k: v for k, v in normal.items() if k != "endpoints"}, "target": scenario})
    return {r["name"]: {"status": r["status"], "utilization": r["utilization"]} for r in result["target"]["components"]}


def transitions(old_rows, new_rows):
    """[{"component", "old", "new", "change"}] for every component in either set of rows; change is "worse",
    "better", "same", "added" or "removed"."""
    out = []
    for name in list(new_rows) + [n for n in old_rows if n not in new_rows]:
        a, b = (old_rows.get(name) or {}).get("status"), (new_rows.get(name) or {}).get("status")
        change = ("added" if a is None else "removed" if b is None else
                  "worse" if STATUS_ORDER[b] > STATUS_ORDER[a] else "better" if STATUS_ORDER[b] < STATUS_ORDER[a]
                  else "same")
        out.append({"component": name, "old": a, "new": b, "change": change})
    return out


def agreed_target(old_normal, new_target):
    """The new run's target as the same absolute load (and data) for the old model."""
    base = old_normal["baseline"]
    load_factor = new_target["load"] / base["load"] if base["load"] else new_target["load_factor"]
    data_factor = (new_target["data_gb"] / base["data_gb"] if new_target.get("data_gb") is not None
                   and base.get("data_gb") else new_target["data_factor"])
    return {**new_target, "load_factor": load_factor, "data_factor": data_factor}


def evidence_gaps(art):
    """What stands in the way of signing a run off: [{"kind", "component", "detail"}]."""
    model = art["model.json"] or {}
    gaps = []
    for c in model.get("components") or []:
        if not isinstance(c, dict):
            continue
        name = c.get("name", "?")
        if c.get("limit_basis") == "assumed" or not (c.get("evidence") or c.get("limit_basis") == "documented"):
            gaps.append({"kind": "unverified_limit", "component": name,
                         "detail": f"limit {c.get('limit')!r} is {c.get('limit_basis') or 'not cited'}, not read from "
                                   "the code or a dated document"})
        guessed = c.get("basis") in ("assumed", "theoretical")
        inputs = [k for k in capacity_calc.RANGE_FIELDS if k in c and k not in ("per_request",)] if guessed else []
        bare = [k for k in inputs if k not in (c.get("ranges") or {})]
        if bare:
            gaps.append({"kind": "assumed_input_without_range", "component": name,
                         "detail": f"{', '.join(bare)} {'is' if len(bare) == 1 else 'are'} {c['basis']} with no low "
                                   "and high"})
        if c.get("type") in CONTENTION and c.get("basis") != "measured" and not str(c.get("verify_with") or "").strip():
            gaps.append({"kind": "missing_verify_with", "component": name,
                         "detail": "not measured, and no verify_with names the measurement that would confirm it"})
    deployment = art.get("deployment.json")
    if not isinstance(deployment, dict) or (deployment.get("verified") or {}).get("status") != "verified":
        gaps.append({"kind": "unverified_deployment", "component": None,
                     "detail": "deployment.json does not show the live deployment verified" if deployment
                     else "no deployment.json"})
    prices = art.get("prices.json")
    if isinstance(prices, dict) and prices.get("entries"):
        computed = ((art.get("checks.json") or {}).get("computed") or {}).get("prices") or {}
        unverified = computed.get("unverified") if isinstance(computed.get("unverified"), list) else \
            [e.get("id") for e in prices["entries"] if isinstance(e, dict) and e.get("status") != "verified_live"]
        if unverified:
            gaps.append({"kind": "unverified_prices", "component": None,
                         "detail": f"not verified by check_prices.py: {', '.join(str(u) for u in unverified)}"})
    return gaps


def judge(old, new):
    """Comparability, the target edit, status transitions at each run's own target and at the agreed target, and
    the new run's evidence gaps. Raises ValueError when a model is rejected by the calculator."""
    a, b = _normal(old["model.json"]), _normal(new["model.json"])
    kinds = workload(a), workload(b)
    differs = [f"{key} {kinds[0].get(key)!r} -> {kinds[1].get(key)!r}"
               for key in dict.fromkeys([*kinds[0], *kinds[1]]) if kinds[0].get(key) != kinds[1].get(key)]
    if bucket(a) and bucket(b) and bucket(a) != bucket(b):
        differs.append("different peak bucket durations")
    if a.get("hypothetical_mix") != b.get("hypothetical_mix"):
        differs.append("hypothetical route mix differs")
    old_target, new_target = target_of(a), target_of(b)
    if old_target["load"] is None or new_target["load"] is None:
        differs.append("absolute traffic target unknown for the run without a peak")
    # A target edit is a change to what the target asks for relative to the baseline; a baseline that moves
    # changes the absolute load too, but that is reported as a model input.
    target_changed = (old_target["name"], old_target["load_factor"], old_target["data_factor"]) != \
        (new_target["name"], new_target["load_factor"], new_target["data_factor"])
    out = {"status": "incomparable" if differs else "comparable", "incomparable_reasons": differs,
           "workload": {"old": kinds[0], "new": kinds[1]},
           "target": {"old": old_target, "new": new_target, "changed": target_changed},
           "evidence_gaps": evidence_gaps(new)}
    if differs:
        out["sign_off_ready"] = False
        return out
    own = transitions(rows_at(a, old_target), rows_at(b, new_target))
    agreed_old, agreed_new = rows_at(a, agreed_target(a, new_target)), rows_at(b, new_target)
    fixed = transitions(agreed_old, agreed_new)
    unchanged = all(t["change"] == "same" for t in fixed) and all(
        abs(agreed_old[n]["utilization"] - agreed_new[n]["utilization"]) <= 1e-9 * max(1, agreed_new[n]["utilization"])
        for n in agreed_new if n in agreed_old)
    out["at_own_target"] = own
    out["at_agreed_target"] = {
        "target": new_target, "transitions": fixed, "capacity_unchanged": unchanged,
        "regressions": [t["component"] for t in fixed if t["change"] == "worse"],
        "improvements": [t["component"] for t in fixed if t["change"] == "better"],
        "pass_to_fail": [t["component"] for t in fixed if t["new"] == "fail" and t["old"] in ("ok", "warn")],
        "fail_to_pass": [t["component"] for t in fixed if t["old"] == "fail" and t["new"] in ("ok", "warn")]}
    out["sign_off_ready"] = not out["at_agreed_target"]["regressions"] and not out["evidence_gaps"]
    return out


def compare(old_run, new_run, new=None):
    """What changed from old_run to new_run. `new`, when given, is new_run's artifacts as read_run returns them,
    for a run whose files are not all written yet. Raises ValueError when a run cannot be read."""
    old, new = read_run(old_run), new if new is not None else read_run(new_run)
    result = {"old_run": str(old_run), "new_run": str(new_run)}
    for key, get in (("first_failure", lambda art: (art["capacity.json"].get("first_failure") or {}).get("component")
                      or "none modeled"),
                     ("break_point", lambda art: break_point(art["capacity.json"].get("first_failure") or {})),
                     ("cost", cost)):
        a, b = get(old), get(new)
        result[key] = {"old": a, "new": b, "changed": a != b}
    result["changed_lines"] = changed_lines(old["model.json"], new["model.json"])
    result["changed_inputs"] = changed_inputs(old["model.json"], new["model.json"])
    try:
        result.update(judge(old, new))
    except (ValueError, KeyError, TypeError, AttributeError, ZeroDivisionError) as exc:
        result.update(status="unjudged", judge_error=str(exc))
    result["since_last_run"] = since_line(result)
    a, b = old["model.json"], new["model.json"]
    if "conversation" in a and "conversation" in b and scope(a) == scope(b):
        if a["baseline"]["load"] is None and b["baseline"]["load"] is not None:
            result["since_last_run"] = (f"Since last run: peak now {b['baseline']['load']:g} {b['baseline']['load_unit']}. "
                                        "Previous absolute target unknown, not comparable.")
        elif (b.get("hypothetical_mix") and b.get("route_import") == a.get("route_import")
              and a.get("hypothetical_mix") != b["hypothetical_mix"] and a["target"] == b["target"]):
            first, last = (art["capacity.json"]["target"]["components"][0] for art in (old, new))
            result["since_last_run"] = (f"Since last run: hypothetical mix changes demand from {first['demand']:g} "
                                        f"to {last['demand']:g} slots. Not comparable as observations.")
    return result


def since_line(result):
    """The one line a decision card carries about the previous run."""
    labels = (("first_failure", "first failure"), ("break_point", "break point"), ("cost", "cost"))
    lines, inputs = result["changed_lines"], result["changed_inputs"]
    if result.get("status") == "incomparable":
        return "Since last run: not comparable: " + "; ".join(result["incomparable_reasons"]) + "."
    target = result.get("target") or {}
    edit = (f"target {_fmt_target(target['old'])} -> {_fmt_target(target['new'])}" if target.get("changed") else None)
    if not edit and not any(result[key]["changed"] for key, _ in labels) and not lines and not inputs:
        return "Since last run: no change in first failure, break point or cost."
    parts = [edit] if edit else []
    parts += [f"{label} {result[key]['old']} -> {result[key]['new']}" if result[key]["changed"]
              else f"{label} unchanged" for key, label in labels]
    if edit and (result.get("at_agreed_target") or {}).get("capacity_unchanged"):
        parts.append("capacity at the new target unchanged")
    if lines:
        cites = list(dict.fromkeys(row["new_cite"] or row["old_cite"] for row in lines))
        more = f" and {len(cites) - MAX_NAMED} more" if len(cites) > MAX_NAMED else ""
        parts.append("explained by " + ", ".join(cites[:MAX_NAMED]) + more)
    elif inputs:
        names = list(dict.fromkeys(f"{row['where']} {row['field']}" for row in inputs))
        more = f" and {len(names) - MAX_NAMED} more" if len(names) > MAX_NAMED else ""
        parts.append("no cited source line changed; model inputs changed: " + ", ".join(names[:MAX_NAMED]) + more)
    else:
        parts.append("no cited source line or model input changed")
    return "Since last run: " + "; ".join(parts) + "."


def render(result, full=False):
    """Text for a comparison. The sign-off sections (comparability, target, transitions, evidence gaps) are
    printed when `full`, or when the target changed or the runs are not comparable."""
    out = []
    for key, label in (("first_failure", "First failure"), ("break_point", "Break point"), ("cost", "Cost")):
        item = result[key]
        out.append(f"{label}: {item['old']} -> {item['new']}" if item["changed"] else f"{label}: unchanged ({item['new']})")
    out.append("Changed source lines:" + ("" if result["changed_lines"] else " none"))
    for row in result["changed_lines"]:
        before = f'{row["old_cite"]} "{row["old_quote"]}"' if row["old_cite"] else "(not cited before)"
        after = f'{row["new_cite"]} "{row["new_quote"]}"' if row["new_cite"] else "(no longer cited)"
        out.append(f"  {row['component']}: {before} -> {after}")
    out.append("Changed model inputs:" + ("" if result["changed_inputs"] else " none"))
    out += [f"  {row['where']} {row['field']}: {json.dumps(row['old'])} -> {json.dumps(row['new'])}"
            for row in result["changed_inputs"]]
    full = full or result.get("status") == "incomparable" or (result.get("target") or {}).get("changed")
    if not full:
        pass
    elif result.get("status") == "incomparable":
        out.append("Comparability: incomparable (" + "; ".join(result["incomparable_reasons"]) + ")")
    elif result.get("status") == "comparable":
        target = result["target"]
        out.append(f"Target: {_fmt_target(target['old'])} -> {_fmt_target(target['new'])}" if target["changed"]
                   else f"Target: unchanged ({_fmt_target(target['new'])})")
        out.append("At each run's own target:")
        out += [f"  {t['component']}: {t['old']} -> {t['new']}" for t in result["at_own_target"]]
        agreed = result["at_agreed_target"]
        out.append(f"At the agreed target {_fmt_target(agreed['target'])}: "
                   + ("capacity unchanged" if agreed["capacity_unchanged"] else
                      "regressions " + (", ".join(agreed["regressions"]) or "none") + "; improvements "
                      + (", ".join(agreed["improvements"]) or "none")))
        out += [f"  {t['component']}: {t['old']} -> {t['new']}" for t in agreed["transitions"] if t["change"] != "same"]
    if full and result.get("evidence_gaps") is not None:
        out.append("Evidence gaps for sign-off:" + ("" if result["evidence_gaps"] else " none"))
        out += [f"  {g['kind']}" + (f" ({g['component']})" if g["component"] else "") + f": {g['detail']}"
                for g in result["evidence_gaps"]]
    out.append(result["since_last_run"])
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("runs", nargs="+", metavar="RUN", help="OLD_RUN NEW_RUN, or NEW_RUN alone")
    ap.add_argument("--baseline", action="store_true",
                    help="RUN RUN are an approved baseline and a new run: exit 3 incomparable, 1 a capacity regression")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    args = ap.parse_args(argv)
    if args.baseline and len(args.runs) != 2:
        print("error: --baseline needs BASE_RUN NEW_RUN", file=sys.stderr)
        return 2
    if len(args.runs) > 2:
        print("error: give one run directory or two", file=sys.stderr)
        return 2
    try:
        new = Path(args.runs[-1])
        if not new.is_dir():
            raise ValueError(f"{new} is not a directory")
        old = Path(args.runs[0]) if len(args.runs) == 2 else previous_run(new)
        if old is None:
            print(f"no previous run next to {new}; nothing to compare")
            return 1
        result = compare(old, new)
    except (OSError, ValueError) as exc:
        print(f"error: unreadable input: {exc}", file=sys.stderr)
        return 2
    if args.baseline:
        result["mode"] = "baseline"
    print(json.dumps(result, indent=1) if args.format == "json" else render(result, full=args.baseline))
    if args.baseline:
        if result.get("status") == "incomparable":
            return 3
        if result.get("status") == "unjudged":
            print(f"error: the models could not be judged: {result.get('judge_error')}", file=sys.stderr)
            return 2
        return 1 if result["at_agreed_target"]["regressions"] else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
