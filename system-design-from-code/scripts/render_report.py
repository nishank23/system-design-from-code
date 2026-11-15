#!/usr/bin/env python3
"""Render the analysis artifacts as one self-contained HTML page.

Usage:
  render_report.py OUTPUT_DIR

Reads capacity.json, plan.json, prices.json and checks.json from OUTPUT_DIR and writes
OUTPUT_DIR/report.html: inline CSS, no scripts, no external requests, light and dark.
Every number is copied from those files and carries its provenance label; nothing is
recalculated, and a missing or null value is shown as "unknown". A missing file is named
in the page. Exit 0 written, 2 unreadable input. Standard library only.
"""
import argparse
import html
import json
import sys
from pathlib import Path

FILES = ("capacity.json", "plan.json", "prices.json", "checks.json")
UNKNOWN = "unknown"

CSS = """
:root{color-scheme:light dark;--bg:#f6f7f9;--card:#fff;--text:#16181d;--muted:#5b6370;--line:#d9dde3;
--track:#e6e9ee;--ok:#1a7f4b;--warn:#a15c00;--fail:#c22f2f;--tag:#eef0f4}
@media (prefers-color-scheme:dark){:root{--bg:#111318;--card:#1a1d24;--text:#e8eaee;--muted:#9aa3b0;
--line:#2c313a;--track:#2a2f38;--ok:#4cc38a;--warn:#f0a43a;--fail:#ff7b72;--tag:#262b34}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:860px;margin:0 auto;padding:16px}
h1{font-size:1.4rem;margin:8px 0 2px}h2{font-size:1.1rem;margin:28px 0 8px}h3{font-size:1rem;margin:16px 0 6px}
p{margin:6px 0}.muted{color:var(--muted)}.num{font-variant-numeric:tabular-nums;font-weight:600}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:8px 0}
.hero{border-left:6px solid var(--fail)}.hero .big{font-size:1.5rem;font-weight:700;overflow-wrap:anywhere}
.tag{display:inline-block;background:var(--tag);color:var(--muted);border-radius:4px;padding:0 6px;
font-size:.72rem;line-height:1.5;white-space:normal;overflow-wrap:anywhere;vertical-align:middle}
.badge{display:inline-block;border-radius:4px;padding:0 8px;font-size:.78rem;font-weight:700;color:#fff}
.badge.ok,.badge.pass{background:var(--ok)}.badge.warn{background:var(--warn)}.badge.fail{background:var(--fail)}
.badge.unknown{background:var(--muted)}
@media (prefers-color-scheme:dark){.badge{color:#111318}}
.row{display:flex;justify-content:space-between;gap:8px;align-items:baseline;flex-wrap:wrap}
.name{font-weight:600;overflow-wrap:anywhere}
.bar{position:relative;height:14px;background:var(--track);border-radius:7px;margin:6px 0;overflow:hidden}
.fill{display:block;height:100%;border-radius:7px}.fill.ok{background:var(--ok)}.fill.warn{background:var(--warn)}
.fill.fail{background:var(--fail)}.mark{position:absolute;top:0;bottom:0;width:2px;background:var(--text);opacity:.55}
.facts{font-size:.9rem;color:var(--muted)}.facts span{white-space:nowrap}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:.9rem}
th,td{text-align:left;vertical-align:top;padding:8px;border-bottom:1px solid var(--line)}
th{color:var(--muted);font-weight:600;white-space:nowrap}td.money{min-width:9.5em}
ul{margin:6px 0;padding-left:20px}li{overflow-wrap:anywhere}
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


def money(value, currency, sign=""):
    return f"{currency or '?'} {value:{sign},.2f}" if is_num(value) else UNKNOWN


def money_field(source, name):
    """A money field under its neutral name or its legacy *_usd name."""
    return source.get(name, source.get(f"{name}_usd"))


def tag(label):
    return f'<span class="tag">{esc(label or UNKNOWN)}</span>'


def value(text, label):
    """One figure with its provenance label; an unknown figure is labelled unknown."""
    return f'<span class="num">{esc(text)}</span> {tag(UNKNOWN if text == UNKNOWN else label)}'


def badge(status):
    known = status if status in ("ok", "warn", "fail", "pass") else "unknown"
    return f'<span class="badge {known}">{esc(str(status).upper())}</span>'


def missing(name):
    return f'<p class="card muted">{esc(name)} is missing or not a JSON object; its figures are unknown.</p>'


def baseline_label(capacity):
    return obj(capacity.get("baseline")).get("status") or UNKNOWN


def users_label(capacity):
    users = obj(obj(capacity.get("baseline")).get("users"))
    return f"modeled · {users.get('load_status') or users.get('status') or UNKNOWN} users"


def first_failure_html(capacity):
    if not capacity:
        return missing("capacity.json")
    failure = obj(capacity.get("first_failure"))
    label = f"{failure.get('status') or 'modeled'} · {failure.get('multiplier_basis') or UNKNOWN}"
    unit = failure.get("break_load_unit") or ""
    lines = [f'<p class="big">{esc(failure.get("component") or "none modeled")}</p>',
             f'<p>Breaks at {value(num(failure.get("break_load"), unit), label)}</p>',
             f'<p>Multiplier {value(times(failure.get("multiplier")), label)}'
             f' · with headroom {value(times(failure.get("safe_multiplier")), label)}</p>']
    if "break_users" in failure:
        lines.append(f'<p>About {value(num(failure["break_users"], "active users"), users_label(capacity))}</p>')
    return f'<div class="card hero">{"".join(lines)}</div>'


def times(multiplier):
    return f"{multiplier:.2f}x" if is_num(multiplier) else UNKNOWN


def component_html(row, warn_at, capacity):
    status = row.get("status") if row.get("status") in ("ok", "warn", "fail") else UNKNOWN
    util = row.get("utilization")
    label = f"modeled · {row.get('basis')}" if row.get("basis") else "modeled"
    fill = (f'<span class="fill {status}" style="width:{min(max(util, 0), 1) * 100:.1f}%"></span>'
            if is_num(util) and status != UNKNOWN else "")
    mark = f'<i class="mark" style="left:{warn_at * 100:.1f}%"></i>' if is_num(warn_at) and 0 < warn_at < 1 else ""
    facts = [f'<span>demand {value(num(row.get("demand")), label)}</span>',
             f'<span>limit {value(num(row.get("limit")), row.get("limit_source") or "unverified")}</span>']
    if row.get("demand_status") == "no demand under this scenario":
        facts.append(f'<span>{esc(row["demand_status"])}</span>')
    else:
        facts.append(f'<span>breaks at {value(times(row.get("break_multiplier")), label)}</span>')
        for key in sorted(k for k in row if k.startswith("break_") and k not in ("break_multiplier", "break_users")):
            facts.append(f'<span>{esc(key[6:].replace("_", " "))} {value(num(row[key]), label)}</span>')
    if "break_users" in row:
        facts.append(f'<span>about {value(num(row["break_users"], "active users"), users_label(capacity))}</span>')
    return (f'<div class="card"><div class="row"><span class="name">{esc(row.get("name") or UNKNOWN)}</span>'
            f'<span>{value(percent(util), label)} {badge(status)}</span></div>'
            f'<div class="bar" role="img" aria-label="utilisation {esc(percent(util))}, {esc(status)}">{fill}{mark}</div>'
            f'<div class="facts">{" · ".join(facts)}</div></div>')


def scenarios_html(capacity):
    if not capacity:
        return missing("capacity.json")
    warn_at = capacity.get("warn_at")
    out = [f'<p class="muted">Bar marker: warn at {value(percent(warn_at), "model setting")}; '
           f'fail at 100% of the limit.</p>']
    for scenario in items(capacity.get("scenarios")):
        load = num(scenario.get("load"), scenario.get("load_unit") or "")
        out.append(f'<h3>{esc(scenario.get("name") or UNKNOWN)} · {value(load, baseline_label(capacity))}</h3>')
        out.extend(component_html(row, warn_at, capacity) for row in items(scenario.get("components")))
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


def usage_cell(scenarios, capacity):
    """Usage cost per scenario, from scenario rows the calculator wrote."""
    label = f"modeled · {baseline_label(capacity)} baseline"
    if not any("monthly_usage_cost" in s for s in scenarios):
        return '<span class="muted">none modelled</span>'
    return "<br>".join(f'{esc(s.get("name") or UNKNOWN)} '
                       f'{value(money(s.get("monthly_usage_cost"), s.get("usage_currency")), label)}'
                       for s in scenarios)


def plan_html(capacity, plan, prices, checks):
    if not plan:
        return missing("plan.json")
    currency = str(plan.get("currency") or "USD").upper()
    # capacity.json holds a "plan" block only when the calculator was run with --plan.
    checked = obj(capacity.get("plan"))
    after = {s.get("index"): s for s in items(checked.get("steps"))}
    current = items(obj(checked.get("initial")).get("scenarios")) or items(capacity.get("scenarios"))
    spend = money_field(plan, "baseline_monthly_cost")
    rows = [f'<tr><td>0</td><td>Current</td><td class="money">{value(money(spend, currency), "plan.json")}</td>'
            f'<td class="money">{usage_cell(current, capacity) if capacity else UNKNOWN}</td></tr>']
    for index, step in enumerate(items(plan.get("steps")), 1):
        title = esc(step.get("title") or UNKNOWN)
        if step.get("status") == "conditional":
            title += f'<br><span class="muted">conditional: {esc(step.get("condition") or UNKNOWN)}</span>'
        fixed = value(money(money_field(step, "monthly_cost_delta"), currency, "+"), step_cost_label(step, prices, checks))
        row = after.get(index)
        if row:
            fixed += (f'<br><span class="muted">total</span> '
                      f'{value(money(money_field(row, "total_monthly_cost"), currency), "modeled")}')
            usage = usage_cell(items(row.get("scenarios")), capacity)
        elif "usage_costs" in step or "remove_usage_costs" in step:
            usage = value(UNKNOWN, UNKNOWN) + '<br><span class="muted">this step changes usage cost</span>'
        elif any("monthly_usage_cost" in s for s in current):
            usage = '<span class="muted">unchanged by this step</span>'
        else:
            usage = '<span class="muted">none modelled</span>'
        rows.append(f'<tr><td>{index}</td><td>{title}</td><td class="money">{fixed}</td>'
                    f'<td class="money">{usage}</td></tr>')
    return ('<div class="card scroll"><table><thead><tr><th>#</th><th>Step</th><th>Fixed cost per month</th>'
            '<th>Usage cost per month</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table></div>'
            '<p class="muted">Fixed and usage cost are separate and never added.</p>')


def prices_html(prices, checks):
    if not prices:
        return missing("prices.json")
    rows = "".join(
        f'<tr><td>{esc(e.get("id") or UNKNOWN)}</td>'
        f'<td class="money">{value(money(e.get("unit_price"), e.get("currency")), price_label(e.get("id"), prices, checks))}</td>'
        f'<td>{esc(e.get("unit") or UNKNOWN)}</td><td>{esc(e.get("region") or UNKNOWN)}</td>'
        f'<td>{esc(e.get("fetched_at") or UNKNOWN)}</td></tr>' for e in items(prices.get("entries")))
    return ('<div class="card scroll"><table><thead><tr><th>Price</th><th>Unit price</th><th>Unit</th><th>Region</th>'
            f'<th>Fetched</th></tr></thead><tbody>{rows}</tbody></table></div>')


def checks_html(checks):
    if not checks:
        return ('<div class="card"><p>Checker status: ' + badge("not run") + '</p>'
                '<p class="muted">checks.json is missing; run check_artifacts.py.</p></div>')
    computed = obj(checks.get("computed"))
    failures = checks.get("failures") if isinstance(checks.get("failures"), list) else []
    facts = [("Infrastructure coverage", obj(computed.get("coverage")).get("status")),
             ("Plan complete", obj(computed.get("plan")).get("plan_complete")),
             ("Stop reason", obj(computed.get("plan")).get("stop_reason")),
             ("Prices", obj(computed.get("prices")).get("status"))]
    lines = "".join(f'<li>{esc(name)}: {esc(UNKNOWN if fact is None else str(fact).lower())} {tag("computed")}</li>'
                    for name, fact in facts)
    failed = "".join(f"<li>{esc(f)}</li>" for f in failures)
    return (f'<div class="card"><p>Checker status: {badge(checks.get("status") or UNKNOWN)} '
            f'{value(str(len(failures)), "computed")} failures</p><ul>{lines}</ul>'
            + (f'<h3>Failures</h3><ul>{failed}</ul>' if failed else "") + '</div>')


def render(capacity, plan, prices, checks):
    """The report page for the four parsed artifacts; pass None for a missing one."""
    capacity, plan, prices, checks = obj(capacity), obj(plan), obj(prices), obj(checks)
    warnings = [w for w in capacity.get("warnings") or [] if isinstance(w, str)] if capacity else []
    name = capacity.get("name") or "system"
    return ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Scale plan: {esc(name)}</title><style>{CSS}</style></head><body><main>'
            f'<h1>Scale plan: {esc(name)}</h1>'
            '<p class="muted">A capacity model, not a load test. Each figure carries its provenance label.</p>'
            f'<h2>First failure</h2>{first_failure_html(capacity)}'
            f'<h2>Utilisation by scenario</h2>{scenarios_html(capacity)}'
            f'<h2>Ordered plan</h2>{plan_html(capacity, plan, prices, checks)}'
            f'<h2>Prices</h2>{prices_html(prices, checks)}'
            f'<h2>Checker</h2>{checks_html(checks)}'
            + ('<h2>Warnings</h2><ul>' + "".join(f"<li>{esc(w)}</li>" for w in warnings) + '</ul>' if warnings else "")
            + '</main></body></html>\n')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("out", help="output directory holding the JSON artifacts")
    args = ap.parse_args(argv)
    out = Path(args.out).resolve()
    try:
        if not out.is_dir():
            raise OSError(f"{out} is not a directory")
        art = [json.loads((out / n).read_text(encoding="utf-8")) if (out / n).exists() else None for n in FILES]
        (out / "report.html").write_text(render(*art), encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"error: unreadable input: {exc}", file=sys.stderr)
        return 2
    print(out / "report.html")
    return 0


if __name__ == "__main__":
    sys.exit(main())
