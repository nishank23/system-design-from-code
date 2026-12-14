#!/usr/bin/env python3
"""Render the analysis artifacts as one self-contained HTML page.

Usage:
  render_report.py OUTPUT_DIR
  render_report.py OUTPUT_DIR --card [--repo SOURCE_ROOT]

Reads capacity.json, plan.json, prices.json and checks.json from OUTPUT_DIR and writes
OUTPUT_DIR/report.html: inline CSS, no scripts, no external requests, light and dark, no
sideways scrolling on a phone. Every number is copied from those files; each row or card
carries one provenance label, and a missing or null value is shown as "unknown". A missing
file is named in the page.

Two optional inputs: the "For the owner" section of REPORT.md is copied to the top when it
exists, and the state after each plan step (first to fail, usage cost) is the "plan" block
of capacity.json or, when capacity_calc.py was run without --plan, that same calculator's
result for model.json, plan.json and prices.json. Without either it is "unknown".
--card writes OUTPUT_DIR/card.html instead: decision.json's first card as one self-contained page (inline CSS, no
scripts or external requests, light and dark) with a utilisation bar per component at the target from capacity.json,
each cited source line as a link relative to SOURCE_ROOT (default: the folder that holds .scale-plan/), and a
measured, user-provided, documented or assumed label on each number.
Exit 0 written, 2 unreadable input. Standard library only.
"""
import os
import argparse
import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import capacity_calc  # noqa: E402
import decision_card  # noqa: E402

FILES = ("capacity.json", "plan.json", "prices.json", "checks.json", "model.json")
UNKNOWN = "unknown"
BREAK_UNITS = {"break_arrival_rate": "arrivals/s", "break_data_gb": "GB"}  # break_load uses the baseline load unit
OWNER_HEADING = re.compile(r"^\s*(?:#+\s*|\*\*)For the owner\b[*:\s]*", re.I)
NEXT_SECTION = re.compile(r"^\s*(?:#|(?:\*\*)?\d+\.\s)")

CSS = """
:root{color-scheme:light dark;--bg:#f6f7f9;--card:#fff;--text:#16181d;--muted:#5b6370;--line:#d9dde3;
--track:#e6e9ee;--ok:#1a7f4b;--warn:#a15c00;--fail:#c22f2f;--tag:#eef0f4}
@media (prefers-color-scheme:dark){:root{--bg:#111318;--card:#1a1d24;--text:#e8eaee;--muted:#9aa3b0;
--line:#2c313a;--track:#2a2f38;--ok:#4cc38a;--warn:#f0a43a;--fail:#ff7b72;--tag:#262b34}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);overflow-wrap:anywhere;
font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:860px;margin:0 auto;padding:16px}
h1{font-size:1.4rem;margin:8px 0 2px}h2{font-size:1.1rem;margin:28px 0 8px}h3{font-size:1rem;margin:16px 0 6px}
p{margin:6px 0}.muted{color:var(--muted)}.num{font-variant-numeric:tabular-nums;font-weight:600}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:8px 0;min-width:0}
.owner{border-left:6px solid var(--muted)}
.hero{border-left:6px solid var(--fail)}.hero .big{font-size:1.5rem;font-weight:700}
.tag{display:inline-block;background:var(--tag);color:var(--muted);border-radius:4px;padding:0 6px;
font-size:.72rem;line-height:1.5;vertical-align:middle}
.badge{display:inline-block;border-radius:4px;padding:0 8px;font-size:.78rem;font-weight:700;color:#fff}
.badge.ok{background:var(--ok)}.badge.warn{background:var(--warn)}.badge.fail{background:var(--fail)}
.badge.unknown{background:var(--muted)}
@media (prefers-color-scheme:dark){.badge{color:#111318}}
.row{display:flex;justify-content:space-between;gap:8px;align-items:baseline;flex-wrap:wrap}
.name{font-weight:600}
.bar{position:relative;height:14px;background:var(--track);border-radius:7px;margin:6px 0;overflow:hidden}
.fill{display:block;height:100%;border-radius:7px}.fill.ok{background:var(--ok)}.fill.warn{background:var(--warn)}
.fill.fail{background:var(--fail)}.mark{position:absolute;top:0;bottom:0;width:2px;background:var(--text);opacity:.55}
.facts{font-size:.9rem;color:var(--muted)}
.checks{font-weight:700}.checks.pass{color:var(--ok)}.checks.fail{color:var(--fail)}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:.9rem}
th,td{text-align:left;vertical-align:top;padding:8px;border-bottom:1px solid var(--line)}
th{color:var(--muted);font-weight:600}
ul{margin:6px 0;padding-left:20px}
@media (max-width:640px){
thead{display:none}table,tbody,tr,td{display:block;width:100%}
tr{padding:8px 0;border-bottom:1px solid var(--line)}tr:last-child{border-bottom:0}
td{border:0;padding:2px 0}td::before{content:attr(data-label) ": ";color:var(--muted);font-weight:600}}
"""


def esc(value):
    return html.escape(str(value), quote=True)


def obj(value):
    return value if isinstance(value, dict) else {}


def items(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def is_num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def num(value, unit=""):
    """A number as capacity_calc.py prints break points; anything that is not a number is unknown."""
    if not is_num(value):
        return UNKNOWN
    text = f"{value:,.0f}" if abs(value) >= 1e4 else f"{value:.4g}"
    return f"{text} {unit}".strip()


def percent(value):
    return f"{value:.0%}" if is_num(value) else UNKNOWN


def times(multiplier):
    return f"{multiplier:.2f}x" if is_num(multiplier) else UNKNOWN


def money(value, currency, sign=""):
    return f"{currency or '?'} {value:{sign},.2f}" if is_num(value) else UNKNOWN


def money_field(source, name):
    """A money field under its neutral name or its legacy *_usd name."""
    return source.get(name, source.get(f"{name}_usd"))


def figure(text):
    return f'<span class="num">{esc(text)}</span>'


def tag(label):
    """The provenance label, shown once per row or card."""
    return f'<span class="tag">{esc(label or UNKNOWN)}</span>'


def badge(status):
    known = status if status in ("ok", "warn", "fail") else "unknown"
    return f'<span class="badge {known}">{esc(str(status).upper())}</span>'


def table(headers, rows):
    """A table in its own scroll box; on a narrow screen each row stacks, with the header as a cell label."""
    body = "".join("<tr>" + "".join(f'<td data-label="{esc(h)}">{cell}</td>' for h, cell in zip(headers, row)) + "</tr>"
                   for row in rows)
    return ('<div class="card scroll"><table><thead><tr>' + "".join(f"<th>{esc(h)}</th>" for h in headers)
            + f"</tr></thead><tbody>{body}</tbody></table></div>")


def missing(name):
    return f'<p class="card muted">{esc(name)} is missing or not a JSON object; its figures are unknown.</p>'


def baseline_label(capacity):
    return obj(capacity.get("baseline")).get("status") or UNKNOWN


def component_label(row):
    return f"modeled · {row.get('basis')}" if row.get("basis") else "modeled"


def owner_html(report):
    """The "For the owner" section of REPORT.md, copied as written; empty when the report has none."""
    lines, inside = [], False
    for line in report.splitlines() if isinstance(report, str) else []:
        if not inside and OWNER_HEADING.match(line):
            inside, line = True, OWNER_HEADING.sub("", line)
        elif inside and NEXT_SECTION.match(line):
            break
        if inside:
            lines.append(line.strip())
    paragraphs = [" ".join(p.split()).lstrip("-* ").replace("**", "") for p in "\n".join(lines).split("\n\n")]
    paragraphs = [p for p in paragraphs if p]
    if not paragraphs:
        return ""
    return ('<h2>For the owner</h2><div class="card owner">' + "".join(f"<p>{esc(p)}</p>" for p in paragraphs)
            + f'<p>{tag("copied from REPORT.md")}</p></div>')


def break_point(row, capacity):
    """A component's absolute break point with its unit, or why it has none."""
    key = next((k for k in sorted(row) if k.startswith("break_") and not k.endswith("_range")
                and k not in ("break_multiplier", "break_users")), None)
    if key is None or not is_num(row[key]):
        return "no demand" if row.get("demand_status") == "no demand under this scenario" else UNKNOWN
    unit = BREAK_UNITS.get(key) or obj(capacity.get("baseline")).get("load_unit") or ""
    return num(row[key], unit)


def upper(value, unit):
    """The high end of a calculator range; null there means the component never breaks in that case."""
    return "no modeled limit" if value is None else figure(num(value, unit))


def first_failure_html(capacity):
    if not capacity:
        return missing("capacity.json")
    failure = obj(capacity.get("first_failure"))
    lines = [f'<p class="big">{esc(failure.get("component") or "none modeled")}</p>',
             f'<p>Breaks at {figure(num(failure.get("break_load"), failure.get("break_load_unit") or ""))}</p>',
             f'<p>Multiplier {figure(times(failure.get("multiplier")))}'
             f' · headroom boundary across components {figure(times(failure.get("safe_multiplier")))}</p>']
    unit = failure.get("break_load_unit") or ""
    span = obj(failure.get("break_load_range"))
    if span and span.get("low") != span.get("high"):
        lines.append(f'<p>Range {figure(num(span.get("low"), unit))} to {upper(span.get("high"), unit)} '
                     f'{tag("assumed inputs: " + ", ".join(str(v) for v in failure.get("assumed_inputs") or []))}</p>')
    possible = items(failure.get("possible_first_failures"))
    if len(possible) > 1:
        lines.append("<p>Possible first failure: " + "; ".join(
            f'{esc(p.get("component") or UNKNOWN)} ({figure(num(obj(p.get("break_load")).get("low"), unit))} to '
            f'{upper(obj(p.get("break_load")).get("high"), unit)})' for p in possible) + "</p>")
    if "break_users" in failure:
        lines.append(f'<p>About {figure(num(failure["break_users"], "active users"))}</p>')
        users = obj(failure.get("break_users_range"))
        if users and users.get("low") != users.get("high"):
            lines.append(f'<p>Range {figure(num(users.get("low")))} to {upper(users.get("high"), "active users")}</p>')
    label = f"{failure.get('status') or 'modeled'} · {failure.get('multiplier_basis') or UNKNOWN}"
    lines.append(f"<p>{tag(label)}</p>")
    # Break points do not change between scenarios, so each component is listed once, lowest first.
    scenarios = items(capacity.get("scenarios"))
    components = items(scenarios[0].get("components")) if scenarios else []
    components.sort(key=lambda c: c["break_multiplier"] if is_num(c.get("break_multiplier")) else float("inf"))
    with_users = any("break_users" in c for c in components)
    headers = ["Component", "Breaks at", "Multiplier"] + (["Active users"] if with_users else []) + ["Source"]
    rows = [[esc(c.get("name") or UNKNOWN), figure(break_point(c, capacity)), figure(times(c.get("break_multiplier")))]
            + ([figure(num(c.get("break_users")))] if with_users else []) + [tag(component_label(c))]
            for c in components]
    return (f'<div class="card hero">{"".join(lines)}</div>'
            + (f'<h3>Break point of each component</h3>{table(headers, rows)}' if rows else ""))


def component_html(row, warn_at):
    status = row.get("status") if row.get("status") in ("ok", "warn", "fail") else UNKNOWN
    util = row.get("utilization")
    fill = (f'<span class="fill {status}" style="width:{min(max(util, 0), 1) * 100:.1f}%"></span>'
            if is_num(util) and status != UNKNOWN else "")
    mark = f'<i class="mark" style="left:{warn_at * 100:.1f}%"></i>' if is_num(warn_at) and 0 < warn_at < 1 else ""
    label = f"{component_label(row)} · limit: {row.get('limit_source') or 'unverified'}"
    return (f'<div class="card comp"><div class="row"><span class="name">{esc(row.get("name") or UNKNOWN)}</span>'
            f'<span>{figure(percent(util))} {badge(status)}</span></div>'
            f'<div class="bar" role="img" aria-label="utilisation {esc(percent(util))}, {esc(status)}">{fill}{mark}</div>'
            f'<div class="facts">demand {figure(num(row.get("demand"), "vCPU" if row.get("type") == "cpu" else ""))} · '
            f'limit {figure(num(row.get("limit"), "vCPU" if row.get("type") == "cpu" else ""))}</div>'
            f'<div>{tag(label)}{cpu_tags(row)}</div></div>')


def cpu_tags(row):
    """For a cpu row: where its CPU time and its quota come from. Assumed CPU time is missing telemetry."""
    if row.get("type") != "cpu":
        return ""
    basis = row.get("cpu_basis") or UNKNOWN
    time = (f"CPU time measured: {row.get('cpu_source')}" if basis == "measured" else
            f"CPU time {basis}: no CPU telemetry, verify with {row.get('verify_with') or 'a CPU measurement'}")
    return f" {tag(time)} {tag('quota ' + str(row.get('quota_status') or 'configured'))}"


def scenarios_html(capacity):
    if not capacity:
        return missing("capacity.json")
    warn_at = capacity.get("warn_at")
    out = [f'<p class="muted">Bar marker: warn at {figure(percent(warn_at))}; fail at 100% of the limit. '
           f'{tag("model setting")}</p>']
    for scenario in items(capacity.get("scenarios")):
        load = num(scenario.get("load"), scenario.get("load_unit") or "")
        out.append(f'<h3>{esc(scenario.get("name") or UNKNOWN)} · {figure(load)} {tag(baseline_label(capacity))}</h3>')
        out.extend(component_html(row, warn_at) for row in items(scenario.get("components")))
    return "".join(out)


def price_label(ref, prices, checks):
    """The checker's verdict outranks an entry's declared status; nothing unchecked is called live."""
    entry = next((e for e in items(prices.get("entries")) if e.get("id") == ref), None)
    if entry is None:
        return UNKNOWN
    unverified = obj(obj(checks.get("computed")).get("prices")).get("unverified")
    if isinstance(unverified, list):
        return "unverified" if ref in unverified else "verified_live"
    declared = entry.get("status") or UNKNOWN
    return "unverified" if declared == "verified_live" else declared


def step_cost_label(step, prices, checks):
    delta = money_field(step, "monthly_cost_delta")
    if not is_num(delta):
        return UNKNOWN
    if step.get("cost_status"):
        return step["cost_status"]
    refs = [r for r in step.get("price_refs") or [] if isinstance(r, str)]
    if refs:
        return " + ".join(f"{r}: {price_label(r, prices, checks)}" for r in refs)
    return "assumed" if delta == 0 else "unverified"


def usage_cell(scenarios):
    """Usage cost per scenario, from scenario rows the calculator wrote."""
    if not any("monthly_usage_cost" in s for s in scenarios):
        return '<span class="muted">none modelled</span>'
    return "<br>".join(f'{esc(s.get("name") or UNKNOWN)} '
                       f'{figure(money(s.get("monthly_usage_cost"), s.get("usage_currency")))}' for s in scenarios)


def failure_cell(failure):
    """First component to fail and its absolute break point, from a calculator first_failure block."""
    if not failure:
        return figure(UNKNOWN)
    if not failure.get("component"):
        return "none modeled"
    return (f'{esc(failure["component"])} at '
            f'{figure(num(failure.get("break_load"), failure.get("break_load_unit") or ""))}')


def plan_html(capacity, plan, prices, checks, plan_check):
    if not plan:
        return missing("plan.json")
    currency = str(plan.get("currency") or "USD").upper()
    modeled = f"modeled · {baseline_label(capacity)} baseline"
    after = {s.get("index"): s for s in items(plan_check.get("steps"))}
    initial = obj(plan_check.get("initial"))
    current = items(initial.get("scenarios")) or items(capacity.get("scenarios"))
    rows = [["0", "Current", figure(money(money_field(plan, "baseline_monthly_cost"), currency)),
             usage_cell(current) if capacity or initial else figure(UNKNOWN),
             failure_cell(obj(initial.get("first_failure")) or obj(capacity.get("first_failure"))),
             tag(f"fixed: plan.json; other figures: {modeled}")]]
    for index, step in enumerate(items(plan.get("steps")), 1):
        title = esc(step.get("title") or UNKNOWN)
        if step.get("status") == "conditional":
            title += f'<br><span class="muted">conditional: {esc(step.get("condition") or UNKNOWN)}</span>'
        fixed = figure(money(money_field(step, "monthly_cost_delta"), currency, "+"))
        label = f"fixed: {step_cost_label(step, prices, checks)}"
        row = after.get(index)
        if row:
            fixed += f'<br><span class="muted">total</span> {figure(money(money_field(row, "total_monthly_cost"), currency))}'
            usage, failure = usage_cell(items(row.get("scenarios"))), failure_cell(obj(row.get("first_failure")))
            label += f"; other figures: {modeled}"
        elif plan_check:
            usage = failure = (f'<span class="muted">not applied '
                               f'(stop reason: {esc(plan_check.get("stop_reason") or UNKNOWN)})</span>')
        else:
            failure = figure(UNKNOWN)
            if "usage_costs" in step or "remove_usage_costs" in step:
                usage = figure(UNKNOWN) + '<br><span class="muted">this step changes usage cost</span>'
            elif any("monthly_usage_cost" in s for s in current):
                usage = '<span class="muted">unchanged by this step</span>'
            else:
                usage = '<span class="muted">none modelled</span>'
        rows.append([str(index), title, fixed, usage, failure, tag(label)])
    headers = ["#", "Step", "Fixed cost per month", "Usage cost per month", "First to fail after", "Source"]
    return table(headers, rows) + '<p class="muted">Fixed and usage cost are separate and never added.</p>'


def tiers_cell(entry):
    """Each tier of a tiered price: its upper bound in billable units and its rate."""
    return "<br>".join(
        (f'up to {figure(num(t.get("up_to")))}: ' if t.get("up_to") is not None else "above: ")
        + figure(money(t.get("unit_price"), entry.get("currency"))) for t in items(entry.get("tiers")))


def prices_html(prices, checks):
    if not prices:
        return missing("prices.json")
    rows = [[esc(e.get("id") or UNKNOWN), tiers_cell(e) if "tiers" in e else
             figure(money(e.get("unit_price"), e.get("currency"))),
             esc(e.get("unit") or UNKNOWN), esc(e.get("region") or UNKNOWN), esc(e.get("fetched_at") or UNKNOWN),
             tag(price_label(e.get("id"), prices, checks))] for e in items(prices.get("entries"))]
    return table(["Price", "Unit price", "Unit", "Region", "Fetched", "Source"], rows)


def checks_html(checks):
    if not checks:
        return ('<div class="card"><p class="checks">Checks: not run</p>'
                '<p class="muted">checks.json is missing; run check_artifacts.py.</p></div>')
    computed = obj(checks.get("computed"))
    failures = checks.get("failures") if isinstance(checks.get("failures"), list) else []
    status = checks.get("status") if checks.get("status") in ("pass", "fail") else UNKNOWN
    facts = [("Infrastructure coverage", obj(computed.get("coverage")).get("status")),
             ("Plan complete", obj(computed.get("plan")).get("plan_complete")),
             ("Stop reason", obj(computed.get("plan")).get("stop_reason")),
             ("Prices", obj(computed.get("prices")).get("status"))]
    lines = "".join(f'<li>{esc(name)}: {esc(UNKNOWN if fact is None else str(fact).lower())}</li>' for name, fact in facts)
    failed = "".join(f"<li>{esc(f)}</li>" for f in failures)
    return (f'<div class="card"><p class="checks {status}">Checks: {esc(status)}, {len(failures)} '
            f'failure{"" if len(failures) == 1 else "s"}</p><ul>{lines}</ul>'
            + (f'<h3>Failures</h3><ul>{failed}</ul>' if failed else "")
            + f'<p>{tag("computed by check_artifacts.py")}</p></div>')


def checked_plan(capacity, model, plan, prices):
    """State after each plan step: capacity.json's "plan" block or, when the calculator was run without
    --plan, its result for the same model, plan and prices. Empty when neither is available."""
    if isinstance(obj(capacity).get("plan"), dict):
        return capacity["plan"]
    if not isinstance(model, dict) or not isinstance(plan, dict):
        return {}
    try:
        return capacity_calc.analyze(model, plan, prices if isinstance(prices, dict) else None)["plan"]
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return {}  # the checker reports a rejected model or plan


def decision_html(decision):
    """The decision cards from decision.md, as written; nothing when the run has none."""
    if isinstance(decision, dict):
        cards = [{"decision": c["decision"], "fields": decision_card.fields(c)} for c in decision["cards"]]
        origin = "rendered from decision.json"
    else:
        # Old reports may have only a Markdown view. Display the saved headings and lines verbatim.
        cards = []
        for line in (decision or "").splitlines():
            if line.startswith("## Decision: "):
                cards.append({"decision": line[len("## Decision: "):].strip(), "fields": {}})
            elif cards and line.startswith("- **"):
                label, separator, value = line[4:].partition(":** ")
                if separator:
                    cards[-1]["fields"][label] = value
        origin = "copied from decision.md"
    if not cards:
        return ""
    out = ["<h2>Decision</h2>"]
    for card in cards:
        lines = "".join(f"<p><b>{esc(label)}:</b> {esc(text.replace('**', ''))}</p>"
                        for label, text in card["fields"].items())
        out.append(f'<div class="card owner"><p class="name">{esc(card["decision"].capitalize())}</p>{lines}'
                   f'<p>{tag(origin)}</p></div>')
    return "".join(out)


def render(capacity, plan, prices, checks, report=None, plan_check=None, decision=None):
    """The report page for the parsed artifacts; pass None for a missing one. report is REPORT.md's text,
    decision is decision.md's; plan_check is a calculator "plan" result (default: the one inside
    capacity.json, if any)."""
    capacity, plan, prices, checks = obj(capacity), obj(plan), obj(prices), obj(checks)
    plan_check = obj(plan_check) or obj(capacity.get("plan"))
    warnings = [w for w in capacity.get("warnings") or [] if isinstance(w, str)] if capacity else []
    name = capacity.get("name") or "system"
    return ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Scale plan: {esc(name)}</title><style>{CSS}</style></head><body><main>'
            f'<h1>Scale plan: {esc(name)}</h1>'
            '<p class="muted">A capacity model, not a load test. Each row or card carries its provenance label.</p>'
            f'{owner_html(report)}{decision_html(decision)}'
            f'<h2>First failure</h2>{first_failure_html(capacity)}'
            f'<h2>Utilisation by scenario</h2>{scenarios_html(capacity)}'
            f'<h2>Ordered plan</h2>{plan_html(capacity, plan, prices, checks, plan_check)}'
            f'<h2>Prices</h2>{prices_html(prices, checks)}'
            f'<h2>Checks</h2>{checks_html(checks)}'
            + ('<h2>Warnings</h2><ul>' + "".join(f"<li>{esc(w)}</li>" for w in warnings) + '</ul>' if warnings else "")
            + '</main></body></html>\n')


CITE = re.compile(r"(.+?):(\d+)(?:-(\d+))?")
# Weakest first: a number takes the label of its weakest input.
PROVENANCE = ("unknown", "assumed", "theoretical", "user-provided", "documented", "measured")
CARD_CSS = """
.decision{font-size:1.5rem;font-weight:700;margin:4px 0}code{font:.9em ui-monospace,Menlo,monospace;
background:var(--tag);border-radius:4px;padding:0 4px}a{color:inherit}.label{margin-left:6px}
"""


def weakest(*labels):
    known = [label if label in PROVENANCE else "unknown" for label in labels]
    return min(known, key=PROVENANCE.index)


def source_link(cite, repo, out):
    """A path:line citation as a link to that file, relative to the page; plain text without a repository."""
    match = CITE.fullmatch(str(cite or ""))
    if not match:
        return esc(cite or UNKNOWN)
    if repo is None:
        return f"<code>{esc(cite)}</code>"
    href = os.path.relpath(repo / match.group(1), out).replace(os.sep, "/") + f"#L{match.group(2)}"
    href += f"-L{match.group(3)}" if match.group(3) else ""
    return f'<a href="{esc(href)}"><code>{esc(cite)}</code></a>'


def code_spans(text):
    """Markdown `code` in a card field as <code>; everything else escaped."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", esc(text).replace("**", ""))


def card_bar(row, component, base, warn_at, repo, out):
    """One component at the target: a utilisation bar, its demand and limit, each with its label, and its sources."""
    demand = weakest(base.get("status"), "measured" if component.get("basis") == "measured" else
                     component.get("basis") or "unknown")
    limit = {"evidence": "from the code", "documented": "documented", "assumed": "assumed"}.get(
        component.get("limit_basis", "evidence"), "unknown")
    status = row.get("status") if row.get("status") in ("ok", "warn", "fail") else UNKNOWN
    util = row.get("utilization")
    fill = (f'<span class="fill {status}" style="width:{min(max(util, 0), 1) * 100:.1f}%"></span>'
            if is_num(util) and status != UNKNOWN else "")
    mark = f'<i class="mark" style="left:{warn_at * 100:.1f}%"></i>' if is_num(warn_at) and 0 < warn_at < 1 else ""
    unit = "vCPU" if row.get("type") == "cpu" else ""
    sources = " ".join(source_link(e.get("cite"), repo, out) for e in items(component.get("evidence")))
    return (f'<div class="card comp"><div class="row"><span class="name">{esc(component.get("label") or row.get("name"))}'
            f'</span><span>{figure(percent(util))}<span class="label">{tag(demand)}</span> {badge(status)}</span></div>'
            f'<div class="bar" role="img" aria-label="utilisation {esc(percent(util))} at the target, {esc(status)}">'
            f'{fill}{mark}</div><div class="facts">demand {figure(num(row.get("demand"), unit))}'
            f'<span class="label">{tag(demand)}</span> · limit {figure(num(row.get("limit"), unit))}'
            f'<span class="label">{tag(limit)}</span></div>'
            + (f'<div class="facts">source {sources}</div>' if sources else "") + "</div>")


def render_card(decision, capacity, model, repo, out):
    """decision.json's first card as a self-contained page, with the target's utilisation bars from capacity.json."""
    card = decision["cards"][0]
    capacity, model = obj(capacity), obj(model)
    base = obj(capacity.get("baseline"))
    components = {c.get("name"): c for c in items(model.get("components"))}
    subject = components.get(card.get("component"), {})
    point = weakest(base.get("status"), "measured" if subject.get("basis") == "measured" else
                    subject.get("basis") or "unknown")
    fields = decision_card.fields(card)
    evidence = obj(card.get("evidence"))
    source = (f'<p><b>Source:</b> {source_link(evidence["cite"], repo, out)}</p>' if evidence.get("cite") else "")
    target = obj(capacity.get("target"))
    rows = "".join(card_bar(row, components.get(row.get("name"), {}), base, capacity.get("warn_at"), repo, out)
                   for row in items(target.get("components")))
    goal = (f'<p class="muted">At the target {figure(num(target.get("load"), target.get("load_unit") or ""))}'
            f'<span class="label">{tag(base.get("status"))}</span>, a {esc(target.get("load_factor"))}x scenario'
            + (" conditional on today's unknown traffic" if card.get("conditional") else "") + ".</p>"
            if target else '<p class="card muted">capacity.json has no target; utilisation is unknown.</p>')
    title = f"Decision: {card.get('decision')}"
    return ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{esc(title)}</title><style>{CSS}{CARD_CSS}</style></head><body><main>'
            f'<div class="card hero"><p class="muted">{esc(capacity.get("name") or "system")}</p>'
            f'<p class="decision">{esc(str(card.get("decision")).capitalize())}</p>'
            f'<p><b>Breaks at:</b> {figure(card.get("break_point") or UNKNOWN)}<span class="label">{tag(point)}</span></p>'
            + "".join(f"<p><b>{esc(name)}:</b> {code_spans(text)}</p>" for name, text in fields.items())
            + f'{source}</div><h2>Utilisation at the target</h2>{goal}{rows}'
            '<p class="muted">A capacity model, not a load test.</p></main></body></html>\n')


def write_card(out, repo):
    load = lambda name: json.loads((out / name).read_text(encoding="utf-8")) if (out / name).exists() else None  # noqa: E731
    decision = load("decision.json")
    if decision is None:
        raise OSError(f"{out / 'decision.json'} is missing")
    decision_card.render(decision)  # validate the document shape before building HTML
    if repo is None and out.parent.name == ".scale-plan":
        repo = out.parent.parent
    (out / "card.html").write_text(render_card(decision, load("capacity.json"), load("model.json"), repo, out),
                                   encoding="utf-8")
    return out / "card.html"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out", help="output directory holding the JSON artifacts")
    ap.add_argument("--card", action="store_true", help="write card.html from decision.json instead of report.html")
    ap.add_argument("--repo", type=Path, help="with --card: the repository the citations point into")
    args = ap.parse_args(argv)
    out = Path(args.out).resolve()
    try:
        if not out.is_dir():
            raise OSError(f"{out} is not a directory")
        if args.card:
            print(write_card(out, args.repo.resolve() if args.repo else None))
            return 0
        capacity, plan, prices, checks, model = (
            json.loads((out / n).read_text(encoding="utf-8")) if (out / n).exists() else None for n in FILES)
        report, decision = ((out / n).read_text(encoding="utf-8") if (out / n).exists() else None
                            for n in ("REPORT.md", "decision.md"))
        if (out / "decision.json").exists():
            decision = json.loads((out / "decision.json").read_text(encoding="utf-8"))
            decision_card.render(decision)  # Validate the document shape before building HTML.
        page = render(capacity, plan, prices, checks, report, checked_plan(capacity, model, plan, prices), decision)
        (out / "report.html").write_text(page, encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"error: unreadable input: {exc}", file=sys.stderr)
        return 2
    print(out / "report.html")
    return 0


if __name__ == "__main__":
    sys.exit(main())
