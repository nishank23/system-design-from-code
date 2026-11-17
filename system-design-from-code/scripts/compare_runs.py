#!/usr/bin/env python3
"""Say what changed between two runs of the analysis, and which source lines explain it.

Usage:
  compare_runs.py OLD_RUN NEW_RUN [--format json]
  compare_runs.py NEW_RUN            (compares with the run before it in the same folder)

Reads model.json and capacity.json from each run directory, and plan.json, prices.json and
decision.md when present. Prints the first failure, its break point and the monthly cost in
each run, the cited source lines whose quoted text differs between the runs, the model inputs
that differ, and one line starting "Since last run:" for the decision card.

Nothing is recalculated except a plan's cost, which capacity_calc.py gives. A source line counts
as changed when a component's evidence quotes it in one run and not in the other; a quote that
only moved to another line is not a change.
Exit 0 compared, 1 no previous run to compare with, 2 unreadable input. Standard library only.
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import capacity_calc  # noqa: E402

RUN_NAME = re.compile(r"\d{8}T\d{6}Z")  # a run directory named by its UTC start time
INPUTS = ("type", "limit", "per_request", "per_request_mb", "per_gb", "hold_ms", "hit_ratio", "instances",
          "ranges", "curve")
BASELINE = ("load", "load_unit", "data_gb", "status")
COST_LINE = re.compile(r"^\W*Cost\W*:\W*(.+?)\s*$", re.I | re.M)
MAX_NAMED = 3  # source lines named in the "Since last run" line


def previous_run(run):
    """The run before `run` in the same folder, or None. Folders named by a UTC timestamp are ordered by name;
    any other folder counts when its capacity.json is not newer than this run's."""
    run = Path(run).resolve()
    mine = run / "capacity.json"
    others = [d for d in run.parent.iterdir() if d.is_dir() and d != run and (d / "capacity.json").is_file()]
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
    for name in ("model.json", "capacity.json", "plan.json", "prices.json"):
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
    match = COST_LINE.search(art["decision.md"] or "")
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
    result["since_last_run"] = since_line(result)
    return result


def since_line(result):
    """The one line a decision card carries about the previous run."""
    labels = (("first_failure", "first failure"), ("break_point", "break point"), ("cost", "cost"))
    lines, inputs = result["changed_lines"], result["changed_inputs"]
    if not any(result[key]["changed"] for key, _ in labels) and not lines and not inputs:
        return "Since last run: no change in first failure, break point or cost."
    parts = [f"{label} {result[key]['old']} -> {result[key]['new']}" if result[key]["changed"]
             else f"{label} unchanged" for key, label in labels]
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


def render(result):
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
    out.append(result["since_last_run"])
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("runs", nargs="+", metavar="RUN", help="OLD_RUN NEW_RUN, or NEW_RUN alone")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    args = ap.parse_args(argv)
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
    print(json.dumps(result, indent=1) if args.format == "json" else render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
