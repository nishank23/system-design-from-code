#!/usr/bin/env python3
"""Render decision.json as decision.md. Null draft fields are shown as fill-in prompts."""
import argparse
import json
import math
import sys
from pathlib import Path



INPUT_NAMES = {"hold_ms": "mean hold time", "cpu_ms": "CPU seconds per request",
               "background_cpu_ms": "CPU seconds of the background work per request",
               "background_vcpu": "the background CPU draw", "per_request": "uses per request",
               "per_request_mb": "memory per request", "hit_ratio": "the cache hit ratio"}

THRESHOLD_HINT = ('Set check_first.threshold to a JSON object such as '
                  '{"operator":"at least","value":50,"unit":"jobs/s"}. '
                  'Derive the comparison, number and unit from this workload.')


def valid_threshold(value):
    if not isinstance(value, dict):
        return False
    number = value.get("value")
    return (value.get("operator") in ("above", "below", "at least", "at most", ">", ">=", "<", "<=", "=")
            and type(number) in (int, float) and math.isfinite(number) and isinstance(value.get("unit"), str))


def requires_threshold(check, conditional):
    outcome = check.get("outcome")
    return not conditional and not (isinstance(outcome, dict) and outcome.get("action") == "measure first")


def obj(value, name):
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a JSON object")
    return value


def text(value, name):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return " ".join(value.split())


def numeric(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return value


def code(value):
    """Inline code, also when the value itself contains backticks."""
    value = " ".join(str(value).split())
    fence = "`"
    while fence in value:
        fence += "`"
    pad = " " if "`" in value else ""
    return f"{fence}{pad}{value}{pad}{fence}"


def monthly_amount(delta, currency):
    places = max(2, -math.floor(math.log10(abs(delta)))) if delta else 2
    return f"{currency} {delta:,.{places}f}"


def fmt_users(value, span=None):
    """A break point in active users as a decision card words it, to two significant figures: a range of
    assumed inputs as "between LOW and HIGH, most likely VALUE", a single point as "about VALUE"."""
    def people(count):
        return f"{float(f'{count:.1e}'):,.0f}"
    if span and span.get("low") is not None and span["low"] != span.get("high"):
        if span["high"] is None:
            return f"at least {people(span['low'])}, most likely {people(span['value'])} active users"
        return f"between {people(span['low'])} and {people(span['high'])}, most likely {people(span['value'])} active users"
    return f"about {people(value)} active users"


def fmt_point(value, unit):
    return "no demand per unit" if value is None else f"{value:,.0f} {unit}" if value >= 1e4 else f"{value:.4g} {unit}"


def format_cost(cost):
    cost = obj(cost, "cost")
    amount = cost.get("amount")
    if amount is None:
        return "unknown"
    return monthly_amount(numeric(amount, "cost.amount"), text(cost.get("currency"), "cost.currency")) + " per month"


def format_work(value):
    work = obj(value, "work")
    endpoint = code(text(work["endpoint"], "work.endpoint"))
    kind = work["kind"]
    unit = {"concurrency": "slots", "memory": "MB", "cpu": "vCPUs"}.get(kind, "units")
    demand = f"{numeric(work['demand'], 'work.demand'):g} {unit}"
    load = (fmt_point(work["traffic"], work["traffic_unit"]) if work.get("show_rate") else
            f"{work['share']:.0%} of traffic")
    growth = f" × {work['growth_factor']:g} growth factor" if work["growth_factor"] != 1 else ""
    if "jobs_per_success" in work:
        fanout = obj(work["jobs_per_success"], "work.jobs_per_success")
        jobs = f"{fanout['value']:g} jobs/success"
        if "range" in fanout:
            span = fanout["range"]
            jobs += f" ({span['low']:g}–{span['high']:g} assumed)"
        rate = (f" = {work['successes_per_second']:g} successes/s, yielding {work['jobs_per_second']:g} jobs/s"
                if work.get("show_rate") else "")
        return (f"{endpoint} at {load} × {work['success_rate']:.0%} success{rate} with {jobs}. "
                f"At {work['duration_ms']:g} ms/job{growth}, it uses {demand}.")
    amount = "MB" if kind == "memory" else "uses"
    factors = [f"{load}", f"{work['per_request']:g} {amount}/request"]
    if work.get("duration_ms") is not None:
        factors.append(f"{work['duration_ms']:g} ms")
    if "miss_ratio" in work:
        factors.append(f"{work['miss_ratio']:.0%} misses")
    share = f" ÷ {work['instances']:g} instances" if "instances" in work else ""
    return f"{endpoint} contributes {demand} from {' × '.join(factors)}{growth}{share}."


def why(card):
    label = text(card.get("label"), "label")
    point = text(card.get("break_point"), "break_point")
    if card.get("break_users") is not None:
        point += f" ({text(card['break_users'], 'break_users')})"
    context = text(card.get("context"), "context")
    pool_note = text(card.get("pool_note"), "pool_note")
    if card.get("component") is None and card.get("break_point") is None:
        receipt = obj(card.get("evidence", {}), "evidence")
        source = (f" The workload appears in {code(receipt['cite'])} ({code(receipt['quote'])})."
                  if receipt.get("cite") and receipt.get("quote") else "")
        return context + source
    if pool_note and card.get("decision") == "measure first":
        opening = f"{pool_note} At {point} the model reaches its configured limit. {context[:1].upper()}{context[1:]}"
    elif card.get("worker_slots") and not card.get("conditional"):
        opening = f"{label} has a modeled limit of {point}. {context[:1].upper()}{context[1:]}"
    elif card.get("conditional"):
        limit = point if point == "no modeled limit" else f"a modeled limit of {point}"
        opening = f"{label} has {limit}. {context}"
    else:
        verb = "is the first limit, at" if card.get("decision") == "keep" else "breaks first at"
        opening = f"{label} {verb} {point}" + (f"; {context}" if context else ".")
    evidence = obj(card.get("evidence", {}), "evidence")
    if evidence.get("basis") == "assumed" and evidence.get("limit") is not None:
        source = f"Its limit of {numeric(evidence['limit'], 'evidence.limit'):g} is assumed."
    elif evidence.get("basis") == "documented":
        source = f"Its limit comes from {text(evidence.get('url'), 'evidence.url')}."
    elif evidence.get("cite") and evidence.get("quote"):
        source = f"{code(text(evidence['cite'], 'evidence.cite'))} sets {code(text(evidence['quote'], 'evidence.quote'))}."
    else:
        source = ""
    if pool_note and card.get("decision") != "measure first":
        opening += " " + pool_note
    work = format_work(card["work"]) if card.get("work") else ""
    queue = card.get("queue")
    balance = ""
    if queue:
        growth = f"Backlog grows by {queue['growth']:g} jobs/s." if queue["growth"] else "No backlog growth."
        balance = (f"Total {queue['arrivals']:g} jobs/s against {queue['service']:g} jobs/s capacity. "
                   f"{growth} Saturation at {queue['saturation_ms']:g} ms/job.")
    return " ".join(part for part in (opening, source, work, balance) if part)


def format_change(card):
    value = card.get("change")
    if value is None:
        if obj(card.get("check_first", {}), "check_first").get("input") in ("residual_job_ms", "residual_utilization"):
            return "bottleneck identified, remedy unresolved"
        return "none"
    change = obj(value, "change")
    if card.get("decision") == "change a setting":
        if not all(change.get(key) is not None for key in ("path", "setting", "old", "new")):
            return "<fill: `path:line` `setting` from `old value` to `new value`>"
        return f"{code(change['path'])} {code(change['setting'])} from {code(change['old'])} to {code(change['new'])}"
    description = text(change.get("description"), "change.description")
    if card.get("decision") == "change the code":
        path = text(change.get("path"), "change.path")
        if not path or not description:
            endpoint = text(change.get("endpoint"), "change.endpoint") or "the top driver"
            return f"<fill: `path:line` of the code behind {endpoint} and what the change does to its demand>"
        comparison = change.get("comparison")
        if comparison:
            unit = "ms/job" if card.get("queue") else "ms/use"
            description += (f". Comparison at {code(comparison['cite'])} showed "
                            f"{comparison['before_ms']:g} → {comparison['after_ms']:g} {unit}.")
        return f"{code(path)} {description}"
    return description or "<fill: the exact resource to add: type, size, count>"


def measurement_name(measurement):
    measurement = obj(measurement, "measurement")
    key = text(measurement.get("input"), "measurement.input")
    label = text(measurement.get("label"), "measurement.label")
    if not key or not label:
        raise ValueError("a measurement needs an input and component label")
    if key.startswith("jobs_per_success:"):
        return f"jobs per successful {key.split(':', 1)[1]} for {label}"
    return f"{INPUT_NAMES.get(key, key)} for {label}"


def format_outcome(value):
    if not isinstance(value, dict):
        return text(value, "check_first.outcome")
    action = value.get("action")
    if action == "keep":
        return "keep the current capacity"
    if action == "change":
        label = text(value.get("label"), "check_first.outcome.label")
        intervention = text(value.get("intervention"), "check_first.outcome.intervention")
        if label and intervention:
            return f"{intervention} for {label}"
        raise ValueError("check_first.outcome for a change needs its component label and intervention")
    if action == "measure first":
        measurements = value.get("measurements")
        if isinstance(measurements, list) and measurements:
            names = " and ".join(map(measurement_name, measurements))
            return f"measure {names} before choosing a change"
        raise ValueError("check_first.outcome for measure first needs additional measurements")
    raise ValueError("check_first.outcome.action must be keep, change or measure first")


def format_check(check, conditional):
    check = obj(check, "check_first")
    what, source, window, instrument = (
        text(check.get(key), f"check_first.{key}") for key in ("what", "source", "window", "instrument")
    )
    outcome = check.get("outcome")
    structured = isinstance(outcome, dict)
    outcome_text = format_outcome(outcome)
    metric = obj(check["metric"], "check_first.metric") if check.get("metric") is not None else None
    environment = check.get("environment", [])
    if not isinstance(environment, list) or not all(isinstance(name, str) for name in environment):
        raise ValueError("check_first.environment must be an array of variable names")
    environment_text = "the deployed values of " + ", ".join(code(name) for name in environment) if environment else ""
    threshold = check.get("threshold")
    when = ""
    if threshold is not None:
        if not valid_threshold(threshold):
            raise ValueError(THRESHOLD_HINT)
        value = threshold["value"]
        unit = text(threshold["unit"], "check_first.threshold.unit")
        if structured:
            point = f"{str(value).removesuffix('.0')} {unit}".strip()
        else:
            point = fmt_users(value) if unit == "active users" else fmt_point(value, unit).strip()
        operator = threshold["operator"]
        when = f"{operator} {point}".strip()

    if not (what and source and window) or requires_threshold(check, conditional) and not when:
        if environment_text:
            hint = environment_text + (f", a limit under {value:g} fails at the target" if when else "")
        elif check.get("input") == "cpu_ms":
            hint = "the CPU measurement that replaces the assumed CPU time"
        elif what:
            hint = what + ", where to read it and over what window"
        else:
            hint = "one measurement, how to get it, and the result that would reverse this decision"
        if check.get("input") and check.get("method") == "live" and not environment_text:
            hint += " from the running system, not a load test"
        if when and not environment_text:
            hint += f", and the threshold: {when} changes the action"
        return f"<fill: {hint}>"

    parts = [f"{what} from {source} over {window}."]
    if metric is not None:
        name = code(text(metric.get("name"), "check_first.metric.name"))
        flags = metric.get("flags", [])
        if not isinstance(flags, list) or not all(isinstance(flag, str) for flag in flags):
            raise ValueError("check_first.metric.flags must be an array of variable names")
        fallback = text(metric.get("fallback"), "check_first.metric.fallback")
        if flags:
            condition = ", ".join(code(flag) for flag in flags)
            verb = "permits" if len(flags) == 1 else "permit"
            parts[0] = f"For {what}, use {name} at {source} over {window} if {condition} {verb} it and the exporter serves it."
        else:
            parts[0] = f"For {what}, use {name} from {source} over {window}."
        if fallback:
            parts.append(f"If unavailable, {fallback.rstrip('.')}.")
    if instrument:
        parts.append(f"If needed, instrument {instrument}.")
    if environment_text:
        parts.append(f"Check {environment_text}.")
    if when:
        if conditional and operator == "at least":
            parts.append(f"Today's threshold is {point}.")
            when = "at or above it"
        parts.append((when[:1].upper() + when[1:] + (f", {outcome_text}" if outcome_text else "")).rstrip(".") + ".")
    elif outcome_text:
        parts.append((outcome_text[:1].upper() + outcome_text[1:] if structured else outcome_text).rstrip(".") + ".")
    return " ".join(parts)


def format_next(value, card=None):
    item = obj(value, "next_limit")
    status = item.get("status")
    if status == "known":
        after = f"{text(item.get('label'), 'next_limit.label')} at {text(item.get('break_point'), 'next_limit.break_point')}"
    elif status in ("none", "unknown"):
        after = status
    else:
        return "<fill: the label and break point capacity_calc.py prints for the change written as a one-step plan in next.json>"
    if (card and item.get("shortfall") and status == "known" and item.get("component") == card.get("component")
            and card.get("decision") in ("change a setting", "change the code", "add capacity")):
        return (f"{item['label']} has a modeled breakpoint of {card['break_point']} before the change "
                f"and {item['break_point']} after it. The target is still out of reach.")
    return after + (", not enough for the target" if item.get("shortfall") else "")


def format_proposal(p, has_pool_note):
    total, proposed, bound = p["current_total"], p["proposed_total"], p["caller_bound"]
    extra = f" plus {p['overflow']} overflow each" if p["overflow"] else ""
    parts = [f"{p['pools']} pools, size {p['current_size']} → {p['requested_size']}{extra}. "
             f"Configured maxima {total} → {proposed}."]
    if has_pool_note:
        # Why already gives the caller arithmetic and the target overlap check.
        if p["supported_size"] and p["requested_size"] <= p["supported_size"]:
            parts.append("Fits the caller and database bounds. Confirm waits.")
        else:
            parts.append("Hold off pending the check above.")
        return " ".join(parts)
    if bound is not None:
        parts.append(f"At most {bound} concurrent checkouts ({code(p['caller'])}).")
    else:
        parts.append("Caller bound unknown.")
    if p["database_limit"] is None:
        parts.append("Database budget unknown.")
    elif p["reserved"] is None:
        parts.append(f"Database maximum {p['database_limit']} before reservations.")
    else:
        parts.append(f"Database maximum {p['database_limit']}, {p['reserved']} reserved, "
                     f"{p['available']} left after known demand.")
        if p["uncertain_clients"]:
            parts.append(f"Overlap unknown for {', '.join(p['uncertain_clients'])}.")
    if bound is not None and bound <= total:
        parts.append("No benefit for these callers. Revisit with more callers, checkout waits and database headroom.")
    elif p["supported_size"] and p["requested_size"] <= p["supported_size"]:
        parts.append("Fits the bounds. Confirm per-worker checkout waits.")
    else:
        parts.append("Hold off. Verify checkout waits and available sessions at peak.")
    return " ".join(parts)


def fields(card):
    """Ordered display fields for Markdown and HTML views."""
    obj(card, "card")
    result = {"Why": why(card), "Change": format_change(card), "Cost": format_cost(card.get("cost", {})),
              "Check first": format_check(card.get("check_first", {}), card.get("conditional", False)),
              "Next limit after this": format_next(card.get("next_limit", {}), card)}
    if card.get("pool_proposal"):
        result["Requested pool increase"] = format_proposal(card["pool_proposal"], card.get("pool_note") and
                                                           card.get("component") == card["pool_proposal"]["component"]
                                                           and card["pool_proposal"]["available"] is not None
                                                           and "Database budget" in card["pool_note"])
    if card.get("selection"):
        scope = card["selection"]
        selected = " ".join(code(scope[k]) for k in ("service", "route") if k in scope)
        result["Scope"] = f"{selected} only. Excludes other traffic. Verify shared headroom."
    if card.get("request"):
        result["User proposal"] = code(text(card["request"], "request"))
    if card.get("interpretation"):
        result["Agent interpretation (unverified)"] = text(card["interpretation"], "interpretation")
    if card.get("since_last_run"):
        result["Since last run"] = text(card["since_last_run"], "since_last_run")
    return result


def render_card(card):
    lines = [f"## Decision: {text(obj(card, 'card').get('decision'), 'decision')}"]
    lines.extend(f"- **{name}:** {value}" for name, value in fields(card).items())
    return "\n".join(lines) + "\n"


def render(document):
    cards = obj(document, "decision.json").get("cards")
    if not isinstance(cards, list) or not cards:
        raise ValueError("decision.json needs a non-empty cards array")
    return "\n".join(render_card(card) for card in cards)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("decision", type=Path, help="path to decision.json")
    args = parser.parse_args(argv)
    try:
        output = render(json.loads(args.decision.read_text(encoding="utf-8")))
        target = args.decision.with_name("decision.md")
        if target.resolve() == args.decision.resolve():
            raise ValueError("the input must be a JSON file distinct from decision.md")
        target.write_text(output, encoding="utf-8")
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
