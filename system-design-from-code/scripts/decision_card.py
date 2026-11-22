#!/usr/bin/env python3
"""Render decision.json as decision.md. Null draft fields are shown as fill-in prompts."""
import argparse
import json
import math
import sys
from pathlib import Path



INPUT_NAMES = {"hold_ms": "how long a request holds it", "cpu_ms": "CPU seconds per request",
               "background_cpu_ms": "CPU seconds of the background work per request",
               "background_vcpu": "the background CPU draw", "per_request": "uses per request",
               "per_request_mb": "memory per request", "hit_ratio": "the cache hit ratio"}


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


def why(card):
    label = text(card.get("label"), "label")
    point = text(card.get("break_point"), "break_point")
    if card.get("break_users") is not None:
        point += f" ({text(card['break_users'], 'break_users')})"
    context = text(card.get("context"), "context")
    if card.get("conditional"):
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
    return " ".join(part for part in (opening, source) if part)


def format_change(card):
    value = card.get("change")
    if value is None:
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
        return f"{code(path)} {description}"
    return description or "<fill: the exact resource to add: type, size, count>"


def format_check(check, conditional):
    check = obj(check, "check_first")
    what, source, window, instrument, outcome = (
        text(check.get(key), f"check_first.{key}") for key in ("what", "source", "window", "instrument", "outcome")
    )
    environment = check.get("environment", [])
    if not isinstance(environment, list) or not all(isinstance(name, str) for name in environment):
        raise ValueError("check_first.environment must be an array of variable names")
    environment_text = "the deployed values of " + ", ".join(code(name) for name in environment) if environment else ""
    threshold = check.get("threshold")
    when = ""
    if threshold is not None:
        threshold = obj(threshold, "check_first.threshold")
        if threshold.get("value") is not None:
            value = numeric(threshold["value"], "check_first.threshold.value")
            unit = text(threshold.get("unit"), "check_first.threshold.unit")
            point = (fmt_users(value) if unit == "active users" else
                     fmt_point(value, unit).strip())
            operator = text(threshold.get("operator"), "check_first.threshold.operator")
            when = f"{operator} {point}".strip()

    if not (what and source and window) or (not when and not conditional):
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
    if instrument:
        parts.append(f"If needed, instrument {instrument}.")
    if environment_text:
        parts.append(f"Check {environment_text}.")
    if when:
        if conditional and operator == "at least":
            parts.append(f"Today's threshold is {point}.")
            when = "at or above it"
        parts.append((when[:1].upper() + when[1:] + (f", {outcome}" if outcome else "")).rstrip(".") + ".")
    elif outcome:
        parts.append(outcome.rstrip(".") + ".")
    return " ".join(parts)


def format_next(value):
    item = obj(value, "next_limit")
    status = item.get("status")
    if status == "known":
        after = f"{text(item.get('label'), 'next_limit.label')} at {text(item.get('break_point'), 'next_limit.break_point')}"
    elif status in ("none", "unknown"):
        after = status
    else:
        return "<fill: the label and break point capacity_calc.py prints for the change written as a one-step plan in next.json>"
    return after + (", not enough for the target" if item.get("shortfall") else "")


def fields(card):
    """Ordered display fields for Markdown and HTML views."""
    obj(card, "card")
    result = {"Why": why(card), "Change": format_change(card), "Cost": format_cost(card.get("cost", {})),
              "Check first": format_check(card.get("check_first", {}), card.get("conditional", False)),
              "Next limit after this": format_next(card.get("next_limit", {}))}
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
