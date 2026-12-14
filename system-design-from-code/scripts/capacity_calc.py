#!/usr/bin/env python3
"""Validate a linear capacity model and optionally apply an ordered costed plan.

Usage:
  capacity_calc.py model.json
  capacity_calc.py model.json --plan plan.json --prices prices.json --format json
  capacity_calc.py OUT/model.json --format json --emit-card OUT/decision.draft.json > OUT/capacity.json

--emit-card writes a draft decision card for the first failure at model.json's target, with every part the
calculator decides already in place (see check_artifacts.card_draft); the fields left to write are marked
<fill: ...>. It reads plan.json and prices.json beside the draft when they exist.

The import API is analyze(model, plan=None, prices=None). It returns JSON-serializable data
and raises ValueError for invalid inputs. Standard library only.
"""
import argparse
import copy
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from decision_card import fmt_point, fmt_users, format_work  # noqa: E402  shared with the card renderer

TYPES = ("throughput", "concurrency", "storage", "memory", "cache", "cpu")
LOAD_TYPES = ("throughput", "cache")  # driven by baseline.load
ARRIVAL_TYPES = ("concurrency", "memory")  # driven by arrivals/second and hold_ms
RATE_TYPES = ARRIVAL_TYPES + ("cpu",)  # driven by arrivals/second; cpu by CPU time, never wall time
QUOTA_STATUSES = ("configured", "verified", "assumed")  # where a cpu limit comes from: repo config, live, a guess
CURVE_DRIVERS = ("load", "data_gb")
SECOND_UNITS = ("rps", "requests/s", "requests/second", "requests per second")
RATE_BASES = ("second", "minute", "hour", "day")
BASELINE_STATUSES = ("measured", "user-provided", "documented", "assumed", "unknown")
BASES = ("measured", "documented", "theoretical", "assumed")
STEP_STATUSES = ("planned", "conditional")
COMPLETE_STOPS = ("target_ready", "budget_exceeded", "baseline_over_budget")
HOURS_PER_MONTH = 730  # billing convention used for usage costs
# Money fields. Each also has a legacy "<name>_usd" form: accepted as input, and written to the
# output next to the neutral key when the plan currency is USD.
MONEY_KEYS = ("monthly_cost_delta", "cumulative_delta", "total_monthly_cost", "proposed_total_monthly_cost",
              "baseline_monthly_cost", "monthly_budget")
RANGE_FIELDS = ("hold_ms", "per_request", "per_request_mb", "hit_ratio", "cpu_ms", "background_cpu_ms",
                "background_vcpu")  # inputs that may carry a low/high range
RANGE_BASES = ("assumed", "theoretical")
SENSITIVITY_INPUTS = ("limit", "per_request", "per_request_mb", "per_gb", "hold_ms", "hit_ratio", "cpu_ms",
                      "background_cpu_ms", "background_vcpu")
SENSITIVITY_FACTORS = (0.5, 2)
ENDPOINT_FIELDS = ("per_request", "per_request_mb", "hold_ms", "cpu_ms", "jobs_per_success")
QUEUEING_MODELS = ("mmc",)
LATENCY_CURVE = (0.7, 0.8, 0.9, 0.95)  # utilizations at which the p95 latency multiplier is reported
P95_TAIL = 0.05
DRIVER_SHARE = 0.5  # an endpoint with at least this share of a component's demand drives it, without establishing the remedy
INPUT_UNITS = {"hold_ms": "ms", "cpu_ms": "ms", "background_cpu_ms": "ms", "background_vcpu": "vCPU",
               "per_request_mb": "MB"}
LOAD_PER_MONTH = {"second": HOURS_PER_MONTH * 3600, "minute": HOURS_PER_MONTH * 60, "hour": HOURS_PER_MONTH,
                  "day": HOURS_PER_MONTH / 24}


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


def _power(base, exponent, where):
    try:
        return _number(float(base) ** float(exponent), where)
    except OverflowError:
        fail(f"{where} must be a finite number")


def _money_field(obj, name, where=""):
    """(value, key used) of a money field; the legacy *_usd form may not disagree with the neutral one."""
    legacy = f"{name}_usd"
    if name in obj and legacy in obj and obj[name] != obj[legacy]:
        fail(f"{where}{name} and {legacy} conflict")
    return (obj[name], name) if name in obj else (obj.get(legacy), legacy if legacy in obj else name)


def _add_legacy_keys(value):
    """Add the *_usd alias of every money key, throughout a USD plan result."""
    if isinstance(value, dict):
        value.update({f"{k}_usd": value[k] for k in MONEY_KEYS if k in value})
        value = list(value.values())
    for item in value if isinstance(value, list) else ():
        _add_legacy_keys(item)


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


def _evidence_entry(e):
    """True for {"cite": "path:line", "quote": "<text>"} or a legacy 'path:line' string.
    Only the shape is checked here; check_artifacts.py requires the quote and looks it up in the source."""
    if isinstance(e, dict):
        return isinstance(e.get("cite"), str) and bool(e["cite"].strip()) and isinstance(e.get("quote", ""), str)
    return isinstance(e, str) and bool(e.strip())


def checkout_callers(pool):
    """Maximum simultaneous checkouts of one engine from the traced callers."""
    threads, per_request, extra = (pool.get(k) for k in ("threads", "simultaneous_per_request", "additional_per_worker"))
    if pool.get("worker_class") in ("sync", "gthread") and threads and per_request is not None and extra is not None:
        # Gunicorn selects gthread for sync with threads > 1.
        return threads * per_request + extra
    return None


def checkout_sample(pool):
    """Read simultaneous occupancy and pending acquisitions from one per-pool observation."""
    receipt = pool.get("contention")
    if receipt is None:
        return None
    if not isinstance(receipt, dict) or not _evidence_entry(receipt):
        fail("checkout_pool.contention needs a cited checkout observation")
    try:
        sample = json.loads(receipt["quote"])
        held, waiting = sample["checked_out"], sample["waiting"]
    except (ValueError, TypeError, KeyError):
        fail("checkout_pool.contention must quote a JSON sample with checked_out and waiting")
    if any(type(n) is not int or n < 0 for n in (held, waiting)):
        fail("checkout_pool.contention counts must be nonnegative integers")
    return held, waiting


def session_evidence(component, field):
    receipt = component["checkout_pool"].get(field)
    if receipt is None:
        return None
    if not isinstance(receipt, dict) or not _evidence_entry(receipt):
        fail(f"{field} needs a citation and JSON quote")
    sample = json.loads(receipt.get("quote", ""))
    if (not isinstance(sample, dict) or sample.get("client") != component["name"]
            or sample.get("downstream") != component["checkout_pool"].get("downstream")):
        fail(f"{field} needs matching client and downstream")
    if field == "peak_sessions" and (type(sample.get("sessions")) is not int or sample["sessions"] < 0):
        fail("peak_sessions needs nonnegative sessions")
    if "replicas" in sample and (type(sample["replicas"]) is not int or sample["replicas"] < 1):
        fail(f"{field}.replicas must be a positive integer")
    _text(sample.get("during_peak_of"), f"{field}.during_peak_of")
    if field == "target_overlap" or "load" in sample or "load_unit" in sample:
        _number(sample.get("load"), f"{field}.load")
        _text(sample.get("load_unit"), f"{field}.load_unit")
    return sample


def pool_count(component):
    pool = component["checkout_pool"]
    replicas = (replica_factor(component) or {}).get("max_replicas", pool.get("replicas"))
    return pool["workers"] * replicas if replicas and pool.get("workers") else None


def database_budget(component, components, target=None):
    """Budget one database instance, counting other pool owners once at the subject's peak."""
    pool = component["checkout_pool"]
    downstream = pool.get("downstream")
    database = components.get(downstream, {})
    if database.get("type") != "concurrency" or database["name"] == component["name"]:
        return None
    reservations = {pool.get("reserved_connections")}
    occupied, projected, uncertain, projections = {}, {}, {}, {}
    target = target or {}
    demands = {row["name"]: row["demand"] for row in target.get("components", [])}
    for peer in components.values():
        other = peer.get("checkout_pool", {})
        if peer["name"] == component["name"] or other.get("downstream") != downstream:
            continue
        reservations.add(other.get("reserved_connections"))
        sample = session_evidence(peer, "peak_sessions")
        overlap = session_evidence(peer, "target_overlap")
        count = pool_count(peer)
        size, overflow = other.get("pool_size"), other.get("max_overflow")
        maximum = count * (size + overflow) if count and size and overflow is not None and overflow >= 0 else None
        fleet = (replica_factor(peer) or {}).get("max_replicas", other.get("replicas"))

        def same_fleet_peak(receipt):
            return (receipt and receipt["during_peak_of"] == component["name"]
                    and receipt.get("replicas", other.get("replicas")) == fleet)

        def at_target(receipt):
            return (same_fleet_peak(receipt) and "load" in receipt and receipt["load"] == target.get("load")
                    and receipt["load_unit"] == target.get("load_unit"))

        seen = sample["sessions"] if same_fleet_peak(sample) else None
        if seen is not None and maximum is not None and seen > maximum:
            fail("peak_sessions exceeds configured fleet capacity")
        demand = demands.get(peer["name"])
        required = math.ceil(demand) if demand is not None else None
        overlap_known = bool(at_target(sample) or at_target(overlap))
        if overlap_known and required is not None and (seen is None or required > seen):
            # Project concurrent demand, bounded by the peer fleet's admission limit.
            projected[peer["name"]] = min(required, maximum) if maximum is not None else required
        elif at_target(sample) or (overlap_known and required is not None and seen is not None):
            occupied[peer["name"]] = seen
        elif seen is not None and "load" not in sample and seen == maximum:
            # A legacy receipt at the full fleet limit also covers its worst possible overlap.
            occupied[peer["name"]] = seen
        else:
            uncertain[peer["name"]] = maximum
        if required is not None and target.get("load") is not None and (
                overlap or (seen is not None and ("load" in sample or seen < required))):
            projections[peer["name"]] = {"modeled_sessions": required, "load": target["load"],
                                         "load_unit": target["load_unit"], "overlap_established": overlap_known}
            if seen is not None:
                projections[peer["name"]].update(observed_sessions=seen, observed_load=sample.get("load"),
                                                 observed_unit=sample.get("load_unit"))
    reservations.discard(None)
    if len(reservations) > 1:
        fail(f"conflicting reserved_connections for {downstream}")
    if not reservations:
        return None
    reserve = reservations.pop()
    available = database["limit"] - reserve - sum(occupied.values()) - sum(projected.values())
    worst = sum(v if v is not None else database["limit"] for v in uncertain.values())
    count, overflow = pool_count(component), pool.get("max_overflow")

    def ceiling(slots):
        if not count or overflow is None or overflow < 0:
            return None
        return max(0, int(slots // count) - overflow)

    return {**({"target_projections": projections} if projections else {}),
            **({"modeled_peak_sessions": projected} if projected else {}),
            "reserved": reserve, "peak_sessions": occupied, "unverified_client_maxima": uncertain,
            "available": available, "pools": count, "pool_size_ceiling": ceiling(available),
            "guaranteed_pool_size_ceiling": ceiling(available - worst)}


def pool_proposal(request, components, budgets):
    """Review an input independently of the first failure and of any planned intervention."""
    if not isinstance(request, dict) or set(request) != {"component", "requested_size", "caller"}:
        fail("pool_proposal needs component, requested_size and caller citation")
    name = _text(request["component"], "pool_proposal.component")
    component = components.get(name, {})
    pool = component.get("checkout_pool")
    if not pool or type(request["requested_size"]) is not int or request["requested_size"] != pool.get("proposed_pool_size"):
        fail("pool_proposal requested_size must match the named checkout_pool.proposed_pool_size")
    if not any(isinstance(e, dict) and e["cite"] == request["caller"] for e in component.get("evidence", [])):
        fail("pool_proposal caller must cite checkout evidence on the named pool")
    count, size, overflow = pool_count(component), pool.get("pool_size"), pool.get("max_overflow")
    if not count or not size or overflow is None or overflow < 0 or request["requested_size"] <= size:
        fail("pool_proposal requires a bounded pool, known fleet and proposed increase")
    bound = checkout_callers(pool)
    database = components.get(pool.get("downstream"), {})
    budget = budgets.get(name)
    return {**request, "pools": count, "current_size": size, "overflow": overflow,
            "current_total": count * (size + overflow), "proposed_total": count * (request["requested_size"] + overflow),
            "caller_bound": count * bound if bound is not None else None,
            "database": database.get("name"), "database_limit": database.get("limit"),
            "reserved": budget["reserved"] if budget else None,
            "available": budget["available"] if budget else None,
            "uncertain_clients": sorted(budget["unverified_client_maxima"]) if budget else []}


def validate_checkout_pool(c, where):
    pool = c["checkout_pool"]
    if c["type"] != "concurrency" or not isinstance(pool, dict):
        fail(f"{where}.checkout_pool needs a concurrency component and an object")
    for key in ("workers", "threads", "replicas", "simultaneous_per_request", "additional_per_worker",
                "pool_size", "max_overflow", "reserved_connections", "proposed_pool_size"):
        value = pool.get(key)
        minimum = -1 if key == "max_overflow" else int(key in ("workers", "threads", "replicas", "proposed_pool_size"))
        if value is not None and (type(value) is not int or value < minimum):
            fail(f"{where}.checkout_pool.{key} must be an integer >= {minimum}, or null")
    if pool.get("additional_per_worker") and not (isinstance(pool.get("additional_evidence"), dict) and
                                                  _evidence_entry(pool["additional_evidence"])):
        fail(f"{where}.checkout_pool needs additional_evidence for additional callers sharing this pool")
    checkout_sample(pool)
    session_evidence(c, "peak_sessions")
    session_evidence(c, "target_overlap")
    for key in ("worker_class", "downstream"):
        if pool.get(key) is not None:
            _text(pool[key], f"{where}.checkout_pool.{key}")
    bound = replica_factor(c)
    if bound and pool.get("replicas") != bound["replicas"]:
        fail(f"{where}.checkout_pool.replicas must match limit_factors")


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
    if c["type"] == "cpu":
        _validate_cpu(c, where)
    field = {"storage": "per_gb", "memory": "per_request_mb", "cpu": "cpu_ms"}.get(c["type"], "per_request")
    if field not in c:
        fail(f"{where} '{c['name']}': needs '{field}'")
    _number(c[field], f"{where} '{c['name']}'.{field}")
    if c["type"] in ARRIVAL_TYPES:
        if "hold_ms" not in c:
            fail(f"{where} '{c['name']}': {c['type']} needs 'hold_ms'")
        _number(c["hold_ms"], f"{where} '{c['name']}'.hold_ms")
    if c["type"] == "memory" and "instances" in c:
        _number(c["instances"], f"{where} '{c['name']}'.instances", positive=True)
    if c["type"] == "cache":
        if "hit_ratio" not in c:
            fail(f"{where} '{c['name']}': cache needs 'hit_ratio'")
        if _number(c["hit_ratio"], f"{where} '{c['name']}'.hit_ratio") > 1:
            fail(f"{where} '{c['name']}'.hit_ratio must be at most 1")
    if c.get("curve") is not None:
        curve = c["curve"]
        if not isinstance(curve, dict) or curve.get("by") not in CURVE_DRIVERS:
            fail(f"{where} '{c['name']}'.curve needs 'by', one of {CURVE_DRIVERS}")
        _number(curve.get("exponent"), f"{where} '{c['name']}'.curve.exponent")
    ev = c.get("evidence", [])
    if not isinstance(ev, list) or not all(_evidence_entry(e) for e in ev):
        fail(f"{where} '{c['name']}'.evidence must be a list of {{'cite': 'path:line', 'quote': '...'}} objects")
    if c.get("basis") is not None and c["basis"] not in BASES:
        fail(f"{where} '{c['name']}'.basis must be one of {BASES}")
    if c.get("verify_with") is not None and not isinstance(c["verify_with"], str):
        fail(f"{where} '{c['name']}'.verify_with must be a string")
    if "queueing" in c:
        if c["queueing"] not in QUEUEING_MODELS:
            fail(f"{where} '{c['name']}'.queueing must be one of {QUEUEING_MODELS}")
        if c["type"] != "concurrency":
            fail(f"{where} '{c['name']}'.queueing applies only to concurrency components")
        if c["limit"] < 1:
            fail(f"{where} '{c['name']}'.queueing needs a limit of at least 1 (the number of servers)")
    _validate_replica_factor(c, where)
    if "worker_dispatch" in c:
        if c["type"] != "concurrency" or not c.get("hold_ms") or c.get("per_request") != 1:
            fail("worker_dispatch requires request slots with one checkout of a worker per request")
        worker_sample(c["worker_dispatch"])
    if "checkout_pool" in c:
        validate_checkout_pool(c, where)
    ranges = c.get("ranges")
    if ranges is not None:
        if not isinstance(ranges, dict):
            fail(f"{where} '{c['name']}'.ranges must be an object")
        if ranges and c.get("basis") not in RANGE_BASES:
            fail(f"{where} '{c['name']}'.ranges needs basis, one of {RANGE_BASES}")
        for key, span in ranges.items():
            at = f"{where} '{c['name']}'.ranges.{key}"
            if key not in RANGE_FIELDS or key not in c:
                fail(f"{at}: not an input of this component; a range goes on one of {RANGE_FIELDS}")
            if not isinstance(span, dict) or set(span) != {"low", "high"}:
                fail(f"{at} must be {{'low': number, 'high': number}}")
            low, high = _number(span["low"], f"{at}.low"), _number(span["high"], f"{at}.high")
            if not low <= c[key] <= high:
                fail(f"{at}: needs low <= {key} <= high (a step that changes {key} must change its range too)")
            if key == "hit_ratio" and high > 1:
                fail(f"{at}.high must be at most 1")


TIMED = {"concurrency": "hold_ms", "memory": "hold_ms", "cpu": "cpu_ms"}  # the time an endpoint's use costs


def _job_fanout(value, where):
    if not isinstance(value, dict) or set(value) - {"value", "basis", "range", "source"}:
        fail(f"{where} needs a jobs-per-success value and either measurement evidence or an assumption range")
    jobs = _number(value.get("value"), f"{where}.value")
    if value.get("basis") == "measured":
        _text(value.get("source"), f"{where}.source")
        if "range" in value:
            fail(f"{where}: measured fan-out uses its observed value without an assumption range")
    else:
        span = value.get("range")
        if (value.get("basis") != "assumed" or not isinstance(span, dict) or set(span) != {"low", "high"}):
            fail(f"{where}: unmeasured fan-out needs basis assumed and a non-flat assumption range")
        low, high = (_number(span[end], f"{where}.range.{end}") for end in ("low", "high"))
        if not low <= jobs <= high or low == high:
            fail(f"{where}: unmeasured fan-out needs a non-flat assumption range containing the stated value")
    return value


def _endpoint_rollup(kind, rows):
    field = "per_request_mb" if kind == "memory" else "per_request"
    uses = [row["share"] * row["per_request"] for row in rows]
    weights = [count * (row["duration_ms"] if kind in TIMED else 1) for count, row in zip(uses, rows)]
    total_uses, work = sum(uses), sum(weights)
    fields = {field: total_uses}
    if kind in TIMED:
        fields[TIMED[kind]] = work / total_uses if total_uses else 0.0
    drivers = sorted(({"endpoint": row["endpoint"], "share_of_demand": weight / work if work else 0.0}
                      for row, weight in zip(rows, weights)), key=lambda d: (-d["share_of_demand"], d["endpoint"]))
    return fields, drivers


def _compile_endpoints(model):
    """Fold model["endpoints"] into its components, in place: per_request (or per_request_mb) becomes the
    share-weighted sum over endpoints and hold_ms the demand-weighted mean, so per_request x hold_ms, and with
    it demand, is exactly the sum of the endpoints' demands. Each compiled component gets "drivers": every
    endpoint's share of its demand, largest first. A component's own value of a compiled field must equal the
    compiled one (so a model compiled before compiles the same); otherwise it is an error."""
    endpoints = model.get("endpoints")
    if endpoints is None:
        return
    if not isinstance(endpoints, list) or not endpoints:
        fail("endpoints must be a non-empty list")
    comps = {c.get("name"): c for c in model.get("components") or [] if isinstance(c, dict)}
    parts, total, names = {}, 0.0, set()
    for i, e in enumerate(endpoints):
        at = f"endpoints[{i}]"
        if not isinstance(e, dict):
            fail(f"{at} must be an object")
        name = _text(e.get("name"), f"{at}.name")
        if name in names:
            fail(f"duplicate endpoint name '{name}'")
        names.add(name)
        share = _number(e.get("share"), f"{at} '{name}'.share", positive=True)
        if share > 1:
            fail(f"{at} '{name}'.share must be at most 1 (a fraction of baseline.load)")
        total += share
        success = e.get("success_rate")
        if "success_rate" in e and _number(success, f"{at}.success_rate") > 1:
            fail(f"{at}.success_rate must be at most 1")
        uses = e.get("components")
        if not isinstance(uses, dict) or not uses:
            fail(f"{at} '{name}'.components must map component names to their per-request use")
        for comp, use in uses.items():
            where = f"{at} '{name}'.components['{comp}']"
            if comp not in comps:
                fail(f"{where}: no component of that name")
            kind = comps[comp].get("type")
            if kind not in ("throughput", "concurrency", "memory", "cache", "cpu"):
                fail(f"{where}: a {kind} component is not driven per request")
            if not isinstance(use, dict) or set(use) - set(ENDPOINT_FIELDS):
                fail(f"{where} must be an object of {ENDPOINT_FIELDS}")
            field = "per_request_mb" if kind == "memory" else "per_request"
            jobs = None
            if "jobs_per_success" in use:
                if kind != "concurrency" or "per_request" in use or success is None or not _load_is_arrival(model["baseline"]):
                    fail(f"{where}.jobs_per_success needs per-second endpoint traffic with success_rate and a concurrency resource; "
                         "omit per_request so the fan-out determines it")
                jobs = _job_fanout(use["jobs_per_success"], f"{where}.jobs_per_success")
                per = success * jobs["value"]
            else:
                per = _number(use.get(field, 1 if kind != "memory" else None), f"{where}.{field}")
            hold, timed = None, TIMED.get(kind)
            if kind == "cpu" and "hold_ms" in use:
                fail(f"{where}: a cpu component takes cpu_ms (CPU time), not hold_ms (wall time)")
            if timed:
                if timed not in use:
                    fail(f"{where}: a {kind} component needs {timed}")
                hold = _number(use[timed], f"{where}.{timed}")
            elif "hold_ms" in use or "cpu_ms" in use:
                fail(f"{where}: hold_ms applies only to concurrency and memory components, cpu_ms only to cpu")
            row = {"endpoint": name, "share": share, "per_request": per, "duration_ms": hold}
            if jobs is not None:
                row.update(success_rate=success, jobs_per_success=jobs)
            parts.setdefault(comp, []).append(row)
    if total > 1 + 1e-9:
        fail(f"endpoint shares add up to {total:g}; they are fractions of baseline.load and may total at most 1")
    for comp, rows in parts.items():
        c = comps[comp]
        if any("jobs_per_success" in row for row in rows) and "per_request" in (c.get("ranges") or {}):
            fail(f"component '{comp}' has a per_request range as well as jobs_per_success; put fan-out uncertainty on the endpoint")
        compiled, drivers = _endpoint_rollup(c["type"], rows)
        for key, value in compiled.items():
            if key in c and not math.isclose(c[key], value, rel_tol=1e-9, abs_tol=1e-12):
                fail(f"component '{comp}'.{key} is {c[key]:g} but its endpoints give {value:g}; "
                     "leave it out and let the endpoints set it")
            c[key] = value
        c.update(drivers=drivers, endpoint_work=rows)


def _erlang_c(servers, offered):
    """Probability that an arrival waits in an M/M/c queue with `servers` and `offered` Erlangs; 1 when the
    queue is unstable (offered >= servers)."""
    if offered <= 0:
        return 0.0
    if offered >= servers:
        return 1.0
    blocking = 1.0  # Erlang B by its stable recursion
    for k in range(1, servers + 1):
        blocking = offered * blocking / (k + offered * blocking)
    return servers * blocking / (servers - offered * (1 - blocking))


def _p95_multiplier(servers, offered):
    """p95 response time (wait plus service) over the unloaded p95 (service alone, S ln 20), for M/M/c with
    exponential service. None when the queue is unstable. With service time 1, the response tail is
    P(T > t) = e^-t + Pw (e^-t - e^-theta t) / (theta - 1), theta = servers - offered; solved for 0.05."""
    if offered >= servers:
        return None
    wait, theta = _erlang_c(servers, offered), servers - offered

    def tail(t):
        if abs(theta - 1) < 1e-9:
            return math.exp(-t) * (1 + wait * t)
        return math.exp(-t) + wait * (math.exp(-t) - math.exp(-theta * t)) / (theta - 1)
    unloaded = math.log(1 / P95_TAIL)
    low, high = 0.0, unloaded
    while tail(high) > P95_TAIL:
        high *= 2
    for _ in range(100):
        mid = (low + high) / 2
        low, high = (mid, high) if tail(mid) > P95_TAIL else (low, mid)
    return high / unloaded


def queueing(c, utilization):
    """The latency block for a concurrency component with "queueing": "mmc" at one utilization."""
    servers = max(1, int(c["limit"]))
    offered = utilization * c["limit"]
    wait = _erlang_c(servers, offered)
    stable = offered < servers
    return {"model": "mmc", "servers": servers, "wait_probability": wait,
            "mean_latency_multiplier": (1 + wait / (servers - offered)) if stable else None,
            "p95_latency_multiplier": _p95_multiplier(servers, offered)}


def _validate_cpu(c, where):
    """A cpu component: limit is vCPUs per instance, cpu_ms the CPU time (not wall time) one unit of
    per_request costs, background_cpu_ms the CPU time per request of background work on the same quota, and
    background_vcpu a constant vCPU draw per instance (agents, schedulers, idle work)."""
    at = f"{where} '{c['name']}'"
    if "hold_ms" in c:
        fail(f"{at}: a cpu component takes cpu_ms (CPU time per request), not hold_ms (wall time); a request "
             "that waits on the database holds a connection but no CPU")
    if c.get("curve") is not None:
        fail(f"{at}: curve is not supported on cpu components")
    if "per_request" in c:
        _number(c["per_request"], f"{at}.per_request")
    for key in ("background_cpu_ms", "background_vcpu"):
        if key in c:
            _number(c[key], f"{at}.{key}")
    if "instances" in c:
        _number(c["instances"], f"{at}.instances", positive=True)
    if c.get("quota_status", "configured") not in QUOTA_STATUSES:
        fail(f"{at}.quota_status must be one of {QUOTA_STATUSES}")
    if c.get("basis") == "measured" and not str(c.get("cpu_source") or "").strip():
        fail(f"{at}: basis measured needs cpu_source (the CPU measurement cpu_ms comes from)")


def _cpu_per_arrival(c):
    """vCPU-seconds one arrival costs on one instance's quota."""
    return (c.get("per_request", 1) * c["cpu_ms"] + c.get("background_cpu_ms", 0)) / 1000.0 / c.get("instances", 1)


def validate_usage_cost(u, where):
    if not isinstance(u, dict):
        fail(f"{where} must be an object")
    _text(u.get("name"), f"{where}.name")
    _text(u.get("price_ref"), f"{where} '{u['name']}'.price_ref")
    normalize_per_unit(u)
    if ("per_request" in u) == ("per_gb" in u):
        fail(f"{where} '{u['name']}': needs exactly one of 'per_request' or 'per_gb'")
    field = "per_request" if "per_request" in u else "per_gb"
    _number(u[field], f"{where} '{u['name']}'.{field}")
    _number(u.get("free_units_per_month", 0), f"{where} '{u['name']}'.free_units_per_month")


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


def _users(base):
    """Validate baseline.users, derive the peak per-second load from it and fill unset baseline fields."""
    users = base["users"]
    if not isinstance(users, dict):
        fail("baseline.users must be an object")
    for key in ("active_users", "requests_per_user_per_day", "peak_to_average"):
        if key not in users:
            fail(f"baseline.users needs '{key}'")
        _number(users[key], f"baseline.users.{key}")
    if users["peak_to_average"] < 1:
        fail("baseline.users.peak_to_average must be at least 1")
    # The peak ratio is assumed unless stated otherwise: a daily average is not a peak.
    statuses = [users.setdefault("status", "unknown"), users.setdefault("peak_to_average_status", "assumed")]
    if not all(isinstance(s, str) and s in BASELINE_STATUSES for s in statuses):
        fail(f"baseline.users status and peak_to_average_status must be one of {BASELINE_STATUSES}")
    if users.get("source") is not None and not isinstance(users["source"], str):
        fail("baseline.users.source must be a string")
    if users["status"] == "measured" and not (users.get("source") or "").strip():
        fail("baseline.users.status 'measured' needs a non-empty baseline.users.source")
    if base.get("load_kind", "rate") != "rate" or base.get("rate_basis", "second") != "second" \
            or str(base.get("load_unit", "rps")).lower() not in SECOND_UNITS:
        fail("baseline.users derives a per-second load; load_kind, rate_basis and load_unit must be per second")
    peak = _number(users["active_users"] * users["requests_per_user_per_day"] / 86400 * users["peak_to_average"],
                   "load derived from baseline.users")
    # The derived load is only as good as its weakest input.
    status = "unknown" if "unknown" in statuses else "assumed" if "assumed" in statuses else users["status"]
    explicit = base.get("load", base.get("rps"))
    if isinstance(explicit, (int, float)) and not isinstance(explicit, bool):
        if not math.isclose(explicit, peak, rel_tol=0.01):  # 1% leaves room for a rounded explicit load
            fail(f"baseline load {explicit:g} conflicts with the {peak:.6g} rps derived from baseline.users")
    elif explicit is None:
        base["load"] = peak
        if base.get("status", status) != status:
            fail(f"baseline.status conflicts with baseline.users, whose derived load is '{status}'")
    base.setdefault("status", status)
    if base.get("source") is None and users.get("source"):
        base["source"] = users["source"]
    users.update(peak_load=peak, load_status=status)


def _break_users(base, multiplier):
    """Active users at a break point, assuming users, load and data grow together; None when undefined."""
    return None if multiplier is None else _number(base["users"]["active_users"] * multiplier, "computed break users")


def validate_model(model):
    """Validate and normalize a model in place (the legacy import contract)."""
    if not isinstance(model, dict):
        fail("model must be an object")
    if "proposal_answer" in model:
        _text(model["proposal_answer"], "proposal_answer")
    base = model.get("baseline")
    if isinstance(base, dict) and "users" in base:
        _users(base)
    if isinstance(base, dict) and base.get("status") == "unknown" and "rps" not in base:
        base.setdefault("load", None)
    if not isinstance(base, dict) or not ("load" in base or "rps" in base):
        fail("model needs baseline.load (or baseline.rps)")
    if "rps" in base:
        _number(base["rps"], "baseline.rps", positive=True)
        if "load" in base and base["load"] != base["rps"]:
            fail("baseline.load and baseline.rps conflict")
        base.setdefault("load", base["rps"])
    if base["load"] is not None or base.get("status", "unknown") != "unknown":
        _number(base["load"], "baseline.load")  # measured zero is a valid number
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
    if "runs_per_month" in base:
        _number(base["runs_per_month"], "baseline.runs_per_month")
    receipt = model.get("workload_evidence")
    if receipt is not None and (not isinstance(receipt, dict) or not _evidence_entry(receipt) or not receipt.get("quote")):
        fail("workload_evidence needs a cite and verbatim quote")
    comps = model.get("components")
    if not isinstance(comps, list) or (not comps and not model.get("target")):
        fail("model needs a non-empty components list")
    _compile_endpoints(model)
    names = set()
    for i, c in enumerate(comps):
        validate_component(c, f"components[{i}]")
        if c["name"] in names:
            fail(f"duplicate component name '{c['name']}'")
        names.add(c["name"])
        if "avoidable_work" in c:
            validate_avoidable_work(c)
    if any(c["type"] == "storage" for c in comps) and "data_gb" not in base:
        fail("storage components need baseline.data_gb")
    if any(c["type"] in RATE_TYPES for c in comps):
        _arrival_rate(base)
    for c in comps:
        by = (c.get("curve") or {}).get("by")
        if by and not base.get(by) and not (by == "load" and base["load"] is None):  # the curve multiplies demand by growth relative to this baseline
            fail(f"component '{c['name']}': curve by {by} needs a positive baseline.{by}")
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
    for field in ("baseline_monthly_cost", "monthly_budget"):
        value, key = _money_field(model, field)
        if value is not None:
            _number(value, key)
    _factors(model)
    usage = model.get("usage_costs", [])
    if not isinstance(usage, list):
        fail("usage_costs must be a list")
    for i, u in enumerate(usage):
        validate_usage_cost(u, f"usage_costs[{i}]")
    if len({u["name"] for u in usage}) != len(usage):
        fail("usage_costs names must be unique")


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


def demand(c, load, data_gb, arrival_rate=None, factor=1):
    """Demand in the limit's unit; factor is the component's curve multiplier for the scenario."""
    if c["type"] == "throughput":
        value = load * c["per_request"]
    elif c["type"] == "concurrency":
        value = (load if arrival_rate is None else arrival_rate) * c["per_request"] * (c["hold_ms"] / 1000.0)
    elif c["type"] == "memory":  # MB held on one instance by its share of the in-flight requests
        value = ((load if arrival_rate is None else arrival_rate) * c["per_request_mb"] * (c["hold_ms"] / 1000.0)
                 / c.get("instances", 1))
    elif c["type"] == "cpu":  # vCPUs used on one instance: request and background CPU time, plus a constant draw
        value = (load if arrival_rate is None else arrival_rate) * _cpu_per_arrival(c) + c.get("background_vcpu", 0)
    elif c["type"] == "cache":  # only misses reach the downstream limit
        value = load * c["per_request"] * (1 - c["hit_ratio"])
    else:
        value = data_gb * c["per_gb"]
    return _number(value * factor, f"computed demand for '{c['name']}'")


BREAK_KEYS = {"throughput": "break_load", "concurrency": "break_arrival_rate", "storage": "break_data_gb",
              "memory": "break_arrival_rate", "cache": "break_load", "cpu": "break_arrival_rate"}


def break_point(c, base=None):
    """Absolute break point: load units, arrivals/s or GB; None without unit demand.
    Independent of baseline unless the component has a curve. A curve on the component's own driver is
    solved (needs base); a curve on the other driver is held at its baseline value."""
    if c["type"] == "cpu":  # the constant background draw comes off the quota first
        per = _cpu_per_arrival(c)
        if per == 0:
            return None
        return _number(max(0.0, c["limit"] - c.get("background_vcpu", 0)) / per,
                       f"computed break point for '{c['name']}'")
    per = {"throughput": lambda: c["per_request"], "storage": lambda: c["per_gb"],
           "concurrency": lambda: c["per_request"] * c["hold_ms"] / 1000.0,
           "memory": lambda: c["per_request_mb"] * c["hold_ms"] / 1000.0 / c.get("instances", 1),
           "cache": lambda: c["per_request"] * (1 - c["hit_ratio"])}[c["type"]]()
    if per == 0:
        return None
    point = _number(c["limit"] / per, f"computed break point for '{c['name']}'")
    curve = c.get("curve")
    if curve and base is not None and curve["by"] == ("data_gb" if c["type"] == "storage" else "load"):
        own = (base["data_gb"] if c["type"] == "storage" else
               _arrival_rate(base) if c["type"] in ARRIVAL_TYPES else base["load"])
        if own is None:
            return None
        # own * (x / own) ** (1 + exponent) * per == limit, solved for the growth x / own
        point = own * _power(point / own, 1 / (1 + curve["exponent"]), f"computed break point for '{c['name']}'")
    return point


def break_multiplier(c, base):
    """Break point relative to baseline: inf without unit demand, None when the baseline driver is 0.
    With a curve, load and data grow together, so demand grows as multiplier ** (1 + exponent)."""
    if base["load"] is None and (c["type"] in LOAD_TYPES or c["type"] in RATE_TYPES and _load_is_arrival(base)):
        return None
    if break_point(c) is None:
        return math.inf
    if c["type"] == "cpu":  # not limit / demand: the background draw does not grow with load
        rate = _arrival_rate(base)
        return None if rate == 0 else _number(break_point(c) / rate, f"computed break multiplier for '{c['name']}'")
    rate = _arrival_rate(base) if c["type"] in ARRIVAL_TYPES else None
    d = demand(c, base["load"], base.get("data_gb", 0), rate)
    if d == 0:
        return None
    m = _number(c["limit"] / d, f"computed break multiplier for '{c['name']}'")
    if c.get("curve"):
        m = _power(m, 1 / (1 + c["curve"]["exponent"]), f"computed break multiplier for '{c['name']}'")
    return m


def _headroom_multiplier(c, base, threshold):
    """Solve at the reduced limit. Fixed CPU draw and curved demand do not scale linearly."""
    limit = c["limit"] * threshold
    if c["type"] == "cpu" and c.get("background_vcpu", 0) >= limit and base["load"]:
        return 0.0
    m = break_multiplier({**c, "limit": limit}, base)
    return None if m is None or math.isinf(m) else m


def _rank(c, base):
    """First-failure key: the baseline load (load units) at which c breaks under shared scaling.
    With load > 0 this orders exactly like the multiplier. With load 0, throughput and per-second
    concurrency rank by their absolute break point; components not driven by load rank last."""
    m, load = break_multiplier(c, base), base["load"]
    if load is None:
        if c["type"] in LOAD_TYPES or c["type"] in RATE_TYPES and _load_is_arrival(base):
            point = break_point(c, base)
            return math.inf if point is None else point
        return math.inf  # GB and batch arrivals cannot be ranked in units of the missing peak.
    if load > 0:
        return math.inf if m is None else m * load
    if m is None and (c["type"] in LOAD_TYPES or (c["type"] in RATE_TYPES and _load_is_arrival(base))):
        return break_point(c)
    return math.inf


def _fanout_input(row):
    return f"jobs_per_success:{row['endpoint']}"


def ranged_inputs(c):
    """Stated values and plausible ranges, including each producing endpoint's own jobs-per-success count."""
    inputs = {key: (c[key], span) for key, span in (c.get("ranges") or {}).items()}
    for row in c.get("endpoint_work", ()):
        fanout = row.get("jobs_per_success", {})
        if "range" in fanout:
            inputs[_fanout_input(row)] = (fanout["value"], fanout["range"])
    return inputs


def _with_inputs(c, values):
    updated = c.copy()
    if any(key.startswith("jobs_per_success:") for key in values):
        rows = []
        for row in c["endpoint_work"]:
            key = _fanout_input(row)
            if key in values:
                jobs = {**row["jobs_per_success"], "value": values[key]}
                row = {**row, "jobs_per_success": jobs, "per_request": row["success_rate"] * jobs["value"]}
            rows.append(row)
        prior, _ = _endpoint_rollup(c["type"], c["endpoint_work"])
        fields, drivers = _endpoint_rollup(c["type"], rows)
        # Keep an independently varied or planned aggregate hold time when recomputing the endpoint mix.
        updated.update({key: value for key, value in fields.items() if c[key] == prior[key]})
        updated.update(endpoint_work=rows, drivers=drivers)
    updated.update({key: value for key, value in values.items() if key in c})
    return updated


def _variant(c, end):
    """c with each ranged input at the value that breaks earliest (end "low") or latest ("high")."""
    flip = {"low": "high", "high": "low"}
    return _with_inputs(c, {key: span[end if key == "hit_ratio" else flip[end]]
                            for key, (_, span) in ranged_inputs(c).items()})


def _spread(c, fn):
    """fn(component) at the low break, at the stated value and at the high break; a break that never comes
    (infinite) is None."""
    out = {"low": fn(_variant(c, "low")), "value": fn(c), "high": fn(_variant(c, "high"))}
    return {k: None if v is None or math.isinf(v) else v for k, v in out.items()}


def _users_at(c, base):
    m = break_multiplier(c, base)
    return None if m is None or math.isinf(m) else _break_users(base, m)


def curve_factor(component, scenario):
    curve = component.get("curve")
    if not curve:
        return 1
    factor = scenario["load_factor" if curve["by"] == "load" else "data_factor"]
    return _power(factor, curve["exponent"], f"curve factor for '{component['name']}'")


def conditional_limit(component, base, target):
    """At fixed target factors, solve for the input at capacity, then for today's input that grows to it."""
    storage = component["type"] == "storage"
    growth = target["data_factor" if storage else "load_factor"]
    unit = "GB" if storage else base["load_unit"]
    scale = curve_factor(component, target)
    if component["type"] in RATE_TYPES and not _load_is_arrival(base):
        unit = "arrivals/s"
    if "users" in base and not storage:
        users = base["users"]
        scale *= users["requests_per_user_per_day"] * users["peak_to_average"] / 86400
        unit = "active users"
    def scaled(value, factor):
        if value is None or not factor:
            return None
        point = value / factor
        return point if math.isfinite(point) else None

    # The target curve changes work per unit. Convert the resulting capacity before applying growth.
    span = _spread(component, break_point)
    at_target = {end: scaled(value, scale) for end, value in span.items()}
    return {"unit": unit, "at_target": at_target, "today": scaled(at_target["low"], growth)}


def fmt_range(span, unit):
    """A low/value/high break point as printed: 'LOW to HIGH', or the single point when they are equal."""
    if span["low"] == span["high"]:
        return fmt_point(span["value"], unit)
    return f"{fmt_point(span['low'], unit)} to " + ("no modeled limit" if span["high"] is None
                                                     else fmt_point(span["high"], unit))


def fmt_latency(value):
    """A p95 latency multiplier as the report words it; None is a queue that never drains."""
    return "unbounded (the pool is full)" if value is None else f"x{value:.2f}"


def fmt_mult(m):
    return "no demand under this scenario" if m is None or math.isinf(m) else f"{m:.2f}x"


def first_failure(components, base):
    c = min(components, key=lambda c: _rank(c, base))
    return c, break_multiplier(c, base)


def _failure(components, base, threshold):
    out = {"component": None, "multiplier": None, "safe_multiplier": None,
           "break_load": None, "break_load_unit": base["load_unit"],
           "multiplier_basis": f"{base['status']} baseline"}
    if not components:
        return {**out, "status": "no supported resource limit"}
    c, multiplier = first_failure(components, base)
    key, zero = _rank(c, base), base["load"] == 0
    if "users" in base:
        out["break_users"] = None
    if base["load"] is None:
        out["status"] = "unknown peak; multiplier undefined"
        if math.isinf(key):
            return out
    if math.isinf(key):
        return {**out, "status": "no baseline load; no load-driven component to rank" if zero
                else "no demand under this scenario"}
    out.update(component=c["name"], break_load=key)
    if c.get("drivers"):
        out["top_driver"] = c["drivers"][0]
    if any(ranged_inputs(x) for x in components):
        # Ranges only when the model has any, so a model without them gives the output it always did.
        spans = [(x, _spread(x, lambda v: _rank(v, base))) for x in sorted(components, key=lambda x: _rank(x, base))]
        mine = next(span for x, span in spans if x is c)
        edge = math.inf if mine["high"] is None else mine["high"]
        out.update(break_load_range=mine, assumed_inputs=sorted(ranged_inputs(c)),
                   possible_first_failures=[{"component": x["name"], "break_load": span} for x, span in spans
                                            if span["low"] is not None and span["low"] <= edge])
        if "users" in base and not zero:
            out["break_users_range"] = _spread(c, lambda v: _users_at(v, base))
    if base["load"] is None:
        return out
    if zero:
        return {**out, "status": "no baseline load; break_load is the absolute break point, multipliers are undefined"}
    if "users" in base:
        out["break_users"] = _break_users(base, multiplier)
    # A different component may cross the headroom threshold before the first saturation.
    boundaries = (_headroom_multiplier(x, base, threshold) for x in components)
    return {**out, "multiplier": multiplier, "safe_multiplier": min((m for m in boundaries if m is not None), default=None),
            "status": "modeled linear break point"}


def _price(value):
    return None if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
        or value < 0 else value


def _tiers(entry):
    """Usable tiers of a price entry, else None: [{"up_to": billable units or None, "unit_price"}, ...] with
    rising up_to; only the last tier may be open-ended (None)."""
    tiers = entry.get("tiers")
    if not isinstance(tiers, list) or not tiers \
            or not all(isinstance(t, dict) and _price(t.get("unit_price")) is not None for t in tiers):
        return None
    caps = [t.get("up_to") for t in tiers]
    caps = caps[:-1] if caps[-1] is None else caps
    if not all(_price(cap) for cap in caps) or any(a >= b for a, b in zip(caps, caps[1:])):
        return None
    return tiers


def _tiered(units, tiers):
    """(units and cost in each tier, total cost). The total is None when units pass a bounded last tier:
    no price was quoted for them."""
    rows, start = [], 0
    for tier in tiers:
        end = math.inf if tier["up_to"] is None else tier["up_to"]
        used = max(0, min(units, end) - start)
        rows.append({"up_to": tier["up_to"], "unit_price": tier["unit_price"], "units": used,
                     "cost": used * tier["unit_price"]})
        start = end
    return rows, sum(r["cost"] for r in rows) if units <= start else None


def _usage(model, scenario, prices):
    """Monthly usage cost per entry and in total for one scenario. An unknown baseline or price
    gives None, never 0; a total is None unless every entry is priced in one currency."""
    base = model["baseline"]
    if base.get("load_kind") == "batch":
        per_month = base.get("runs_per_month")
    else:  # mirrors _arrival_rate: an explicit rate_basis, else a per-second load_unit
        per_month = LOAD_PER_MONTH.get(base.get("rate_basis") or
                                       ("second" if base.get("load_unit", "rps").lower() in SECOND_UNITS else None))
    rows = []
    for u in model["usage_costs"]:
        if "per_gb" in u:
            volume = None if "data_gb" not in base else base["data_gb"] * scenario["data_factor"]
        elif "users" in base:  # average load, not the peak-derived baseline.load
            users = base["users"]
            volume = (users["active_users"] * users["requests_per_user_per_day"] * (HOURS_PER_MONTH / 24)
                      * scenario["load_factor"])
        else:
            volume = None if per_month is None or base["load"] is None else base["load"] * per_month * scenario["load_factor"]
        entry = prices.get(u["price_ref"], {})
        # An entry with tiers is billed across them; its unit_price is not used.
        tiers = _tiers(entry) if "tiers" in entry else None
        price = None if "tiers" in entry else _price(entry.get("unit_price"))
        status = ("unknown baseline" if volume is None or base["status"] == "unknown"
                  else "unknown price" if price is None and tiers is None else "priced")
        units = billable = cost = split = None
        if status != "unknown baseline":
            units = _number(volume * u["per_gb" if "per_gb" in u else "per_request"], f"usage units for '{u['name']}'")
            billable = max(0, units - u.get("free_units_per_month", 0))
        if status == "priced" and tiers:
            split, cost = _tiered(billable, tiers)
            status = "priced" if cost is not None else "unknown price"
        elif status == "priced":
            cost = billable * price
        if cost is not None:
            cost = _number(cost, f"usage cost for '{u['name']}'")
        rows.append({"name": u["name"], "price_ref": u["price_ref"], "units_per_month": units,
                     "free_units_per_month": u.get("free_units_per_month", 0), "billable_units": billable,
                     "unit_price": price, "currency": str(entry.get("currency") or "").upper() or None,
                     "monthly_cost": cost, "status": status, **({"tiers": split} if split is not None else {})})
    currencies = sorted({r["currency"] for r in rows if r["currency"]})
    known = all(r["status"] == "priced" for r in rows) and len(currencies) <= 1
    return {"usage_costs": rows, "usage_currency": currencies[0] if len(currencies) == 1 else None,
            "monthly_usage_cost": _number(sum(r["monthly_cost"] for r in rows), "monthly usage cost") if known else None}


def apply_usage(costs, step, idx):
    """Usage costs after a step: remove_usage_costs deletes by name, usage_costs replaces by name or adds."""
    removes, changes = step.get("remove_usage_costs", []), step.get("usage_costs", [])
    if not isinstance(removes, list) or not isinstance(changes, list):
        fail(f"step {idx}: usage_costs and remove_usage_costs must be lists")
    items = {u["name"]: u for u in costs}
    for name in removes:
        if not isinstance(name, str) or name not in items:
            fail(f"step {idx}: remove_usage_costs names unknown usage cost '{name}'")
        del items[name]
    for j, u in enumerate(copy.deepcopy(changes)):
        validate_usage_cost(u, f"step {idx} usage_costs[{j}]")
        items[u["name"]] = u
    return list(items.values())


def _factors(model):
    """Factors for the sensitivity block, or None for no block: true gives SENSITIVITY_FACTORS, a list of
    numbers is the factors. Any other value is the author's own notes, as older models hold, and is left alone."""
    value = model.get("sensitivity")
    if value is True:
        return SENSITIVITY_FACTORS
    if isinstance(value, list) and value and all(isinstance(f, (int, float)) and not isinstance(f, bool) for f in value):
        return [_number(f, f"sensitivity[{i}]", positive=True) for i, f in enumerate(value)]
    return None


def replica_factor(c):
    """The component's replica bound from limit_factors, {"replicas", "max_replicas", "cite", "quote"}, or None."""
    return next((f for f in c.get("limit_factors") or [] if isinstance(f, dict)), None)


def _validate_replica_factor(c, where):
    """A limit_factors entry may cite a replica bound: {"replicas": the count the limit uses, "max_replicas": the
    bound the infrastructure lets it scale to (default replicas), "cite": "path:line", "quote": "..."}. Then the
    limit is the product of the factors, so per replica it is limit / replicas."""
    bounds = [f for f in c.get("limit_factors") or [] if isinstance(f, dict)]
    if not bounds:
        return
    at = f"{where} '{c['name']}'.limit_factors"
    if len(bounds) > 1:
        fail(f"{at}: give one replica bound; multiply the others into it")
    bound = bounds[0]
    replicas = _number(bound.get("replicas"), f"{at} replica bound .replicas", positive=True)
    if _number(bound.get("max_replicas", replicas), f"{at} replica bound .max_replicas", positive=True) < replicas:
        fail(f"{at}: max_replicas must be at least replicas")
    for key in ("cite", "quote"):
        _text(bound.get(key), f"{at} replica bound .{key}")
    values = [bound["replicas"] if isinstance(f, dict) else f for f in c["limit_factors"]]
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 for v in values) \
            or not math.isclose(math.prod(values), c["limit"], rel_tol=1e-9):
        product = math.prod(v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool))
        fail(f"{at}: the factors, with the replica bound as its replicas, multiply to {product:g}, not the limit "
             f"{c['limit']:g}; set limit to {product:g} or correct the factors")


def shared_limit(components, name):
    """The limit every replica of `name` shares, when its per-replica limit times its max_replicas exceeds it: a
    component of the same type with no replica bound and a lower limit than that (the lowest one), else None.
    Scaling out multiplies the replicated pool, not the limit they all draw on."""
    comps = {c["name"]: c for c in components}
    bound = replica_factor(comps.get(name) or {})
    if not bound:
        return None
    pool = comps[name]
    at_max = pool["limit"] / bound["replicas"] * bound.get("max_replicas", bound["replicas"])
    topology = pool.get("checkout_pool")
    if topology is not None:
        # Private pools can strand idle slots. Only a reachable shared ceiling can displace the caller check.
        callers = checkout_callers(topology)
        workers = topology.get("workers")
        downstream = comps.get(topology.get("downstream"))
        if callers is None or not workers or not downstream or downstream["type"] != "concurrency":
            return None
        reachable = workers * callers * bound.get("max_replicas", bound["replicas"])
        return downstream["name"] if downstream["limit"] < min(at_max, reachable) else None
    shared = [c for c in components if c["name"] != name and c["type"] == pool["type"] and not replica_factor(c)
              and c["limit"] < at_max]
    return min(shared, key=lambda c: c["limit"])["name"] if shared else None


def target_subject(scenario, overall_first):
    """The resource closest to or furthest over its limit at this target. Preserve the growth ranking on ties."""
    if not scenario["components"]:
        return None
    if scenario["load"] is None:
        # Compare peak thresholds in the same unit. A ranged component can bind at its low end.
        candidates = [(row["conditional_limit"]["today"], row["name"]) for row in scenario["components"]
                      if row["conditional_limit"]["unit"] == scenario["load_unit"]
                      and row["conditional_limit"]["today"] is not None]
        return min(candidates)[1] if candidates else overall_first or scenario["components"][0]["name"]
    row = max(scenario["components"], key=lambda r: (r["utilization"], r["name"] == overall_first))
    return row["name"] if row["utilization"] else overall_first


def worker_sample(receipt):
    if receipt is None:
        return None
    if not isinstance(receipt, dict) or not _evidence_entry(receipt) or not receipt.get("quote"):
        fail("worker_dispatch needs a cited JSON observation or null")
    sample = json.loads(receipt["quote"])
    if not isinstance(sample, dict):
        fail("worker_dispatch observation must be a JSON object")
    for field in ("rps", "workers", "mean_worker_ms", "dispatch_queue_ms", "downstream_queue_ms",
                  "cpu_utilization", "database_utilization"):
        _number(sample.get(field), "worker_dispatch." + field, positive=field in ("rps", "workers", "mean_worker_ms"))
    if int(sample["workers"]) != sample["workers"] or max(sample["cpu_utilization"], sample["database_utilization"]) > 1:
        fail("worker_dispatch requires a whole worker count and utilization fractions between zero and one")
    return sample


def worker_measurement(component, observation="pre-dispatch queue delay versus downstream wait, with CPU and database headroom"):
    return {"action": "measure first", "measurements": [
        {"input": observation, "label": component.get("label") or component["name"]}]}


def worker_intervention(component, rate, warn):
    """Only a matching observation can distinguish queueing for a worker from waiting inside one."""
    sample = worker_sample(component["worker_dispatch"])
    if (not sample or not math.isclose(sample["rps"], rate) or sample["workers"] != component["limit"]
            or not math.isclose(sample["mean_worker_ms"], component["hold_ms"])):
        return worker_measurement(component)
    if (sample["dispatch_queue_ms"] > 0 and sample["downstream_queue_ms"] == 0
            and max(sample["cpu_utilization"], sample["database_utilization"]) < warn):
        # Readiness requires utilization strictly below the warning threshold.
        needed = math.floor(rate * sample["mean_worker_ms"] / (1000 * warn)) + 1
        if needed > sample["workers"]:
            return {"action": "change", "component": component["name"], "label": component.get("label") or component["name"],
                    "intervention": f"test {needed} workers while requests queue for dispatch and CPU and database have headroom",
                    "workers": needed}
    if sample["downstream_queue_ms"] > 0 and sample["database_utilization"] >= warn:
        return worker_measurement(component, "database wait events during peak downstream queueing")
    return worker_measurement(component)


def validate_avoidable_work(c):
    """A cited mechanism supports a change. Only a scoped comparison supports a numeric saving."""
    proof = c["avoidable_work"]
    if not isinstance(proof, dict) or not _evidence_entry(proof) or not proof.get("quote"):
        fail("avoidable_work needs a citation and verbatim quote of the removable work")
    _text(proof.get("description"), "avoidable_work.description")
    rows = c.get("endpoint_work", [])
    work = next((r for r in rows if r["endpoint"] == proof.get("endpoint")), None)
    if not work:
        fail("avoidable_work must name an endpoint using this component")
    if proof["cite"] == next((e["cite"] for e in c.get("evidence", []) if isinstance(e, dict)), None):
        fail("avoidable_work needs the operation in source, separate from the limit citation")
    if "comparison" not in proof:
        return
    receipt = proof["comparison"]
    if not isinstance(receipt, dict) or not _evidence_entry(receipt) or not receipt.get("quote"):
        fail("avoidable_work.comparison needs a cited JSON observation")
    sample = json.loads(receipt["quote"])
    if (not isinstance(sample, dict) or c["type"] != "concurrency" or c.get("basis") != "measured"
            or sample.get("component") != c["name"] or sample.get("endpoint") != work["endpoint"]
            or sample.get("change") != proof["description"]):
        fail("avoidable_work comparison must match the measured component, endpoint and change")
    before = _number(sample.get("before_ms"), "comparison.before_ms", positive=True)
    after = _number(sample.get("after_ms"), "comparison.after_ms", positive=True)
    if before != work["duration_ms"] or after >= before:
        fail("comparison must reduce the observed mean hold time")


def projected_hold(c):
    proof = c["avoidable_work"]
    after = json.loads(proof["comparison"]["quote"])["after_ms"]
    rows = [dict(r, duration_ms=after) if r["endpoint"] == proof["endpoint"] else r
            for r in c["endpoint_work"]]
    return _endpoint_rollup(c["type"], rows)[0]["hold_ms"]


def endpoint_remedy(c):
    """Attribution identifies where to investigate. Respect dedicated capacity evidence."""
    drivers = c.get("drivers")
    if not drivers or not c.get("endpoint_work"):
        return None
    lead = drivers[0]
    if c.get("avoidable_work", {}).get("endpoint") == lead["endpoint"]:
        return "change the code"
    if any("jobs_per_success" in r for r in c["endpoint_work"]):
        return "measure first"
    if "worker_dispatch" not in c and "checkout_pool" not in c and lead["share_of_demand"] >= DRIVER_SHARE:
        return "measure first"
    return None


def queue_balance(row, bound):
    """At the target mix, compare arrival and service rates on the same worker pool."""
    work = row.get("endpoint_work")
    if not work or not all("jobs_per_second" in item for item in work):
        return None  # A mixture of requests and jobs has no single job duration.
    jobs = sum(item["jobs_per_second"] for item in work)
    service = jobs / row["utilization"]
    raw = 1000 * row["limit"] / jobs
    return {"arrivals": jobs, "service": service, "growth": max(0, jobs - service),
            "saturation_ms": raw, "headroom_ms": raw * bound,
            "slots": math.floor(row["demand"] / bound) + 1}


def _action(model, target):
    """Judge the same intervention evidence at each sensitivity point as at the stated target."""
    base, comps = model["baseline"], {c["name"]: c for c in model["components"]}
    scenario = _scenario_result(model, target, include_endpoint_work=False)
    first = min(model["components"], key=lambda c: _rank(c, base))["name"]
    if all(r["status"] == "ok" for r in scenario["components"]):
        return {"first_failure": first, "target_ready": scenario["ready"], "action": "keep", "component": None,
                "intervention": None}
    hit = target_subject(scenario, first)
    result = {"first_failure": first, "target_ready": scenario["ready"], "component": hit}
    component = comps[hit]
    remedy = endpoint_remedy(component)
    if remedy == "measure first":
        return {**result, "action": remedy, "intervention": None,
                "remedy_outcome": worker_measurement(component, "removable work and downstream headroom")}
    if remedy == "change the code":
        return {**result, "action": "change", "intervention": component["avoidable_work"]["description"]}
    if "worker_dispatch" in component:
        row = next(r for r in scenario["components"] if r["name"] == hit)
        rate = row["demand"] * 1000 / component["hold_ms"]
        outcome = worker_intervention(component, rate, model.get("warn_at", 0.7))
        return {**result, "action": outcome["action"], "intervention": outcome.get("intervention"),
                "worker_outcome": outcome}
    return {**result, "action": "change", "intervention": "raise the limit"}


def _plan_of(entry):
    return entry["action"], entry["component"], entry["intervention"]


def _contender_cases(least, most):
    """At a fixed target, each component is most competitive at its highest demand and its rivals' lowest."""
    for i, component in enumerate(most):
        if component != least[i]:
            yield (f"{component['name']} at its highest demand, others at their lowest",
                   least[:i] + [component] + least[i + 1:])


def _measurement(component, key):
    return {"component": component["name"], "label": component.get("label") or component["name"], "input": key}


def robustness(model, target):
    """Whether the assumed ranges can change what the target asks for. None without a target or ranges.
    Find a threshold with the other inputs at their stated values. Check its outcome over the crossed interval
    and the remaining ranges before recommending an action."""
    comps = model["components"]
    ranged = [(i, key, value, span) for i, c in enumerate(comps) for key, (value, span) in ranged_inputs(c).items()]
    if target is None or model["baseline"]["load"] is None or not ranged:
        return None

    def judge(components):
        return _action({**model, "components": components}, target)

    def one(i, key, value):
        return comps[:i] + [_with_inputs(comps[i], {key: value})] + comps[i + 1:]

    def measurements(plans, measured=None):
        contenders = {component for _, component, _ in plans}
        pending = [_measurement(comps[i], key) for i, key, _, span in ranged
                   if (i, key) != measured and span["low"] != span["high"]]
        relevant = [item for item in pending if item["component"] in contenders]
        return relevant if len(relevant) >= (1 if measured else 2) else pending

    most, least = ([_variant(c, end) for c in comps] for end in ("low", "high"))
    cases = [("stated inputs", comps),
             ("every assumed input at its earliest break", most),
             ("every assumed input at its latest break", least)]
    cases += [(f"{comps[i]['name']} {key} {span[end]:g}", one(i, key, span[end]))
              for i, key, stated_value, span in ranged for end in ("low", "high") if span[end] != stated_value]
    if sum(a != b for a, b in zip(least, most)) > 1:
        cases.extend(_contender_cases(least, most))
    rows = [{"case": name, **judge(components)} for name, components in cases]
    stated = rows[0]
    plans = {_plan_of(r) for r in rows}
    out = {"cases": rows,
           "first_failure_changes": len({r["first_failure"] for r in rows}) > 1,
           "target_ready_changes": len({r["target_ready"] for r in rows}) > 1,
           "intervention_changes": len({(r["component"], r["intervention"]) for r in rows if r["action"] == "change"}) > 1,
           "action_changes": len(plans) > 1, "deciding_input": None}
    if not out["action_changes"]:
        return out
    for i, key, stated_value, span in ranged:
        for end in ("low", "high"):
            value = span[end]
            if value == stated_value:
                continue
            changed = judge(one(i, key, value))
            plan = _plan_of(changed)
            if plan == _plan_of(stated):
                continue
            same, other = stated_value, value  # bisect for the start of the changed action at the range end
            for _ in range(60):
                middle = same + (other - same) / 2
                if middle in (same, other):
                    break
                if _plan_of(judge(one(i, key, middle))) == plan:
                    other = middle
                else:
                    same = middle
            above = end == "high"
            direction = "above" if above else "below"
            threshold = round(other, 6)
            inside = math.nextafter(threshold, math.inf if above else -math.inf)
            if not span["low"] <= inside <= span["high"]:
                # The plausible interval may reach the changed action only at its endpoint.
                threshold, inside = other, other
                direction = "at least" if above else "at most"
            elif _plan_of(judge(one(i, key, inside))) != plan:
                # Arithmetic on utilization can tie a few floats at the crossing. Keep the readable threshold
                # when rounding only removes that noise, and use the verified endpoint for the range check.
                if abs(threshold - other) > 4 * math.ulp(threshold):
                    threshold = math.nextafter(other, same)
                inside = other

            # Restrict the measured input to values that satisfy the comparison. Demand is monotonic
            # over each component's ranges, so include both ends and stress each contender against its rivals.
            branch_least, branch_most = least.copy(), most.copy()
            for corner in (branch_least, branch_most):
                edge, _ = ranged_inputs(corner[i])[key]
                bound = max(edge, inside) if above else min(edge, inside)
                corner[i] = _with_inputs(corner[i], {key: bound})
            branch = {plan, _plan_of(judge(branch_least)), _plan_of(judge(branch_most))}
            branch.update(_plan_of(judge(case)) for _, case in _contender_cases(branch_least, branch_most))
            if len(branch) > 1:
                outcome = {"action": "measure first", "measurements": measurements(branch, (i, key))}
            elif "remedy_outcome" in changed:
                outcome = changed["remedy_outcome"]
            elif "worker_outcome" in changed:
                outcome = changed["worker_outcome"]
            else:
                action, subject, intervention = plan
                outcome = {"action": action}
                if subject is not None:
                    component = next(c for c in comps if c["name"] == subject)
                    outcome.update(component=subject, label=component.get("label") or subject, intervention=intervention)
            unit = "jobs per success" if key.startswith("jobs_per_success:") else INPUT_UNITS.get(key, "")
            out["deciding_input"] = {**_measurement(comps[i], key), "stated": stated_value,
                                     "threshold": threshold, "unit": unit,
                                     "direction": direction, "outcome": outcome,
                                     "changes_to": changed if len(branch) == 1 else None}
            return out
    out["measurements"] = measurements(plans)
    return out


def _sensitivity(model, factors):
    """Break points with one input changed at a time: a ranged input at its low and high, any other input at
    each factor. first_failure is the component that fails first with that one change."""
    base, comps, rows = model["baseline"], model["components"], []
    for i, c in enumerate(comps):
        inputs = ranged_inputs(c)
        for key in dict.fromkeys([k for k in SENSITIVITY_INPUTS if k in c] + list(inputs)):
            _, span = inputs.get(key, (None, None))
            cases = [("low", span["low"]), ("high", span["high"])] if span else \
                [(f"x{f:g}", _number(c[key] * f, f"sensitivity value for '{c['name']}'.{key}")) for f in factors]
            for case, value in cases:
                if key == "hit_ratio" and value > 1:
                    continue
                changed = _with_inputs(c, {key: value})
                first = min(comps[:i] + [changed] + comps[i + 1:], key=lambda x: _rank(x, base))
                rank, m = _rank(changed, base), break_multiplier(changed, base)
                rows.append({"component": c["name"], "input": key, "case": case, "value": value,
                             "break_load": None if math.isinf(rank) else rank, "break_load_unit": base["load_unit"],
                             "break_multiplier": None if m is None or math.isinf(m) else m,
                             **({"break_users": _users_at(changed, base)} if "users" in base else {}),
                             "first_failure": None if math.isinf(_rank(first, base)) else first["name"]})
    return rows


def _endpoint_demand(c, load, rate, factor, unit):
    rows = c.get("endpoint_work") or []
    if not rows:
        return []
    kind = c["type"]
    compiled, _ = _endpoint_rollup(kind, rows)
    if any(c[key] != value for key, value in compiled.items()):
        return []  # An aggregate plan change cannot be attributed to individual endpoints.
    field = "per_request_mb" if kind == "memory" else "per_request"
    result = []
    for row in rows:
        share = row["share"]
        traffic = (rate if rate is not None else load) * share
        use = {**c, field: row["per_request"], "background_cpu_ms": 0, "background_vcpu": 0}
        if kind in TIMED:
            use[TIMED[kind]] = row["duration_ms"]
        item = {**row, "traffic": traffic, "traffic_unit": unit, "growth_factor": factor,
                "demand": demand(use, load * share, 0, traffic, factor)}
        if kind == "cache":
            item["miss_ratio"] = 1 - c["hit_ratio"]
        if kind in ("cpu", "memory") and c.get("instances", 1) != 1:
            item["instances"] = c["instances"]
        if "jobs_per_success" in row:
            successes = traffic * row["success_rate"]
            item.update(successes_per_second=successes, jobs_per_second=successes * row["jobs_per_success"]["value"])
        result.append(item)
    return result


def _scenario_result(model, scenario, prices=None, *, include_endpoint_work=True):
    base = model["baseline"]
    warn = model.get("warn_at", 0.7)
    threshold = model.get("headroom_threshold", warn)
    growth = scenario["load_factor"]
    load = None if base["load"] is None else _number(base["load"] * growth, "scenario load")
    if load is None and growth == 0:
        load = 0  # Explicit zero traffic in this scenario, independent of today's peak.
    data = (_number(base["data_gb"] * scenario["data_factor"], "scenario data_gb")
            if "data_gb" in base else None)
    rows = []
    for c in model["components"]:
        rate = _arrival_rate(base) if c["type"] in RATE_TYPES else None
        if rate is not None:
            rate = _number(rate * scenario["load_factor"], "scenario arrival rate")
        factor = curve_factor(c, scenario)
        if load is None and c["type"] != "storage" and rate is None:
            # With zero work per arrival, only fixed CPU draw (if any) remains.
            d = c.get("background_vcpu", 0) * factor if break_point(c) is None or factor == 0 else None
        else:
            d = demand(c, load, data if data is not None else 0, rate, factor)
        u = None if d is None else _number(d / c["limit"], f"utilization for '{c['name']}'")
        unit = "arrivals/s" if rate is not None and not _load_is_arrival(base) else base["load_unit"]
        work = _endpoint_demand(c, load, rate, factor, unit) if include_endpoint_work and load is not None else []
        m = break_multiplier(c, base)
        m = None if m is None or math.isinf(m) else m
        rows.append({"name": c["name"], **({"label": c["label"]} if isinstance(c.get("label"), str) else {}),
                     "type": c["type"], "limit": c["limit"],
                     "limit_source": c.get("limit_source"), "demand": d,
                     "utilization": u, "ready": None if u is None else u < threshold,
                     "status": "unknown" if u is None else "fail" if u >= 1 else ("warn" if u >= warn else "ok"),
                     "demand_status": "peak load unknown" if d is None else "no demand under this scenario" if d == 0 else "modeled demand",
                     "break_multiplier": m, "safe_multiplier": _headroom_multiplier(c, base, threshold),
                     **({"break_users": _break_users(base, m)} if "users" in base else {}),
                     BREAK_KEYS[c["type"]]: break_point(c, base),
                     **({"break_range": _spread(c, lambda v: break_point(v, base)),
                         **({"break_users_range": _spread(c, lambda v: _users_at(v, base))} if "users" in base else {})}
                        if ranged_inputs(c) else {}),
                     "evidence": c.get("evidence", []), "basis": c.get("basis"),
                     "verify_with": c.get("verify_with"),
                     **({"endpoint_work": work} if work else {}),
                     **({"top_driver": c["drivers"][0], "drivers": c["drivers"]} if c.get("drivers") else {}),
                     **({"latency": queueing(c, u)} if c.get("queueing") and u is not None else {}),
                     **({"cpu_ms": c["cpu_ms"], "cpu_basis": c.get("basis") or "unknown",
                         "cpu_source": c.get("cpu_source"), "quota_status": c.get("quota_status", "configured")}
                        if c["type"] == "cpu" else {})})
    if base["load"] is None:
        for row, c in zip(rows, model["components"]):
            row["conditional_limit"] = conditional_limit(c, base, scenario)
    unknown = not rows or any(c["ready"] is None for c in rows)
    failed = [c["name"] for c in rows if c["status"] == "fail"]
    return {**scenario, "load": load, "load_unit": base["load_unit"], "data_gb": data,
            "components": rows, "failed_components": failed,
            "covered": False if failed else None if unknown else True,
            "ready": False if any(c["ready"] is False for c in rows) else None if unknown else True,
            **(_usage(model, scenario, prices or {}) if "usage_costs" in model else {})}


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


def _plan_result(model, plan, scenarios, prices=None):
    if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list) or not plan["steps"]:
        fail("plan needs a non-empty steps list")
    target = _target(plan.get("target", model.get("target")), scenarios)
    currency = plan.get("currency", "USD")
    if not isinstance(currency, str) or not (len(currency) == 3 and currency.isascii() and currency.isalpha()):
        fail("plan currency must be a 3-letter ISO code")
    currency = currency.upper()
    amounts = []
    for field in ("baseline_monthly_cost", "monthly_budget"):  # the plan's value wins over the model's
        value, key = _money_field(plan if field in plan or f"{field}_usd" in plan else model, field)
        if value is not None:
            _number(value, key)
        amounts.append(value)
    spend, budget = amounts
    deltas = []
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
        delta, key = _money_field(step, "monthly_cost_delta", f"step {i}.")
        deltas.append(delta)
        if delta is None:
            # Unknown cost is allowed only when declared; it is never treated as zero.
            if step.get("cost_status") != "unknown":
                fail(f"step {i}.{key} must be a finite number, "
                     "or null with cost_status 'unknown'")
        else:
            _number(delta, f"step {i}.{key}", allow_negative=True)
        candidate["components"] = apply_step(candidate["components"], step, i)
        if "usage_costs" in candidate or "usage_costs" in step or "remove_usage_costs" in step:
            candidate["usage_costs"] = apply_usage(candidate.get("usage_costs", []), step, i)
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

    biggest = max(scenarios, key=lambda s: (s["load_factor"], s["data_factor"]))["name"]

    def usage_state(results):
        """Usage cost at the largest scenario, held next to the fixed total and never added to it."""
        if "usage_costs" not in current:
            return {}
        top = next(s for s in results if s["name"] == biggest)
        cost = top["monthly_usage_cost"]
        # Comparable only in the plan currency; nothing is converted. A zero cost needs no currency.
        comparable = budget is not None and cost is not None and (cost == 0 or top["usage_currency"] == currency)
        return {"max_scenario_usage_cost": cost, "max_scenario_usage_currency": top["usage_currency"],
                "usage_over_budget": cost > budget if comparable else None}

    def state():
        results = [_scenario_result(current, s, prices) for s in scenarios]
        target_result = _scenario_result(current, target, prices) if target else None
        return {"scenarios": results,
                "covered_scenarios": [s["name"] for s in results if s["covered"]],
                "ready_scenarios": [s["name"] for s in results if s["ready"]],
                "first_failure": _failure(current["components"], current["baseline"], threshold),
                "target": target_result,
                "target_ready": target_result["ready"] if target_result else None,
                "total_monthly_cost": total, "cumulative_delta": cumulative,
                "budget_status": budget_state(), **usage_state(results)}

    initial = state()
    if budget is not None and spend is None:
        # Unknown spend never ends a plan: steps still apply and budget_status stays unknown.
        warnings.append("Total monthly budget cannot be checked without baseline operating spend; "
                        "steps are applied and budget_status is unknown.")
    if budget is not None and "usage_costs" in candidate:
        warnings.append("monthly_budget is checked against fixed cost only; usage cost is reported per scenario.")
        warnings.append("usage_over_budget compares usage cost at the largest scenario with monthly_budget on its "
                        "own; fixed and usage cost are not added, and it never stops the plan.")
    if budget is not None and spend is not None and spend > budget:
        stop = "baseline_over_budget"
    elif initial["target_ready"]:
        stop = "target_ready"
    else:
        stop = "steps_exhausted"
        for i, (step, candidate, delta) in enumerate(zip(plan["steps"], candidates, deltas), 1):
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
                           "proposed_total_monthly_cost": next_total,
                           "monthly_cost_delta": delta}
                break
            current = candidate
            cumulative, total = next_cumulative, next_total
            record = {"index": i, "title": step["title"], "status": step.get("status", "planned"),
                      "condition": step.get("condition"), "monthly_cost_delta": delta, "price_refs": step.get("price_refs", []), **state()}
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
    outcome = next(s for s in final["scenarios"] if s["name"] == biggest)
    # Every scenario, not only the largest load factor: independent data scenarios can fail on their own.
    complete = stop in COMPLETE_STOPS or all(s["ready"] for s in final["scenarios"])
    if not complete:
        warnings.append(f"Plan ends before {biggest}; add steps, marked conditional when evidence is missing.")
    result = {"initial": initial, "steps": applied, "applied_step_count": len(applied),
              "planned_step_count": len(plan["steps"]), "stop_reason": stop,
              "conditional_step_count": sum(s.get("status") == "conditional" for s in plan["steps"]),
              "currency": currency, "baseline_monthly_cost": spend, "monthly_budget": budget,
              "blocked_step": blocked, "warnings": warnings, "max_scenario": biggest,
              "reaches_max_scenario": outcome["covered"], "max_scenario_ready": outcome["ready"],
              "plan_complete": complete, **final}
    if currency == "USD":
        _add_legacy_keys(result)
    return result


def analyze(model, plan=None, prices=None):
    """Return validated modeled capacity; never mutate supplied input dictionaries.
    prices is a prices.json object; without it every usage cost is unknown (None)."""
    model = copy.deepcopy(model)
    entries = prices.get("entries") if isinstance(prices, dict) else None
    prices = {e["id"]: e for e in entries if isinstance(e, dict) and isinstance(e.get("id"), str)} \
        if isinstance(entries, list) else {}
    no_status = isinstance(model, dict) and isinstance(model.get("baseline"), dict) and "status" not in model["baseline"] \
        and "users" not in model["baseline"]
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
    cpus = [c for c in model["components"] if c["type"] == "cpu"]
    untimed = [f"'{c['name']}'" for c in cpus if c.get("basis") != "measured"]
    if untimed:
        warnings.append(f"CPU {', '.join(untimed)}: CPU time per request is not measured (no CPU telemetry); "
                        "the break point moves with it. Measure CPU seconds per request on the running service "
                        "(container CPU usage over requests served) and record it with basis measured and cpu_source.")
    unquoted = [f"'{c['name']}' ({c.get('quota_status', 'configured')})" for c in cpus
                if c.get("quota_status", "configured") != "verified"]
    if unquoted:
        warnings.append(f"CPU quota not verified live for {', '.join(unquoted)}: the limit is the repository's "
                        "configuration or an assumption, not what is deployed.")
    curved = [f"'{c['name']}'" for c in model["components"] if c.get("curve")]
    if curved:
        warnings.append(f"Curve on {', '.join(curved)}: multipliers assume load and data grow together; "
                        "an absolute break point holds the curve's driver at baseline unless it is the component's own.")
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
              "scenarios": [_scenario_result(model, s, prices) for s in scenarios],
              "first_failure": _failure(model["components"], model["baseline"], threshold),
              "warnings": warnings}
    components = {c["name"]: c for c in model["components"]}
    target = _target(model.get("target"), scenarios)
    result["target"] = _scenario_result(model, target, prices) if target else None
    budgets = {name: database_budget(c, components, result["target"]) for name, c in components.items() if "checkout_pool" in c}
    if "pool_proposal" in model:
        result["pool_proposal"] = pool_proposal(model["pool_proposal"], components, budgets)
    if any(budgets.values()):
        result["database_budgets"] = {name: b for name, b in budgets.items() if b is not None}
    if target and model["baseline"]["load"] is not None and (model["baseline"]["status"] in ("assumed", "unknown")
                   or target["load_factor"] != target["data_factor"]):
        for component, row in zip(model["components"], result["target"]["components"]):
            row["conditional_limit"] = conditional_limit(component, model["baseline"], target)
    if target:
        for row in result["target"]["components"]:
            c = components[row["name"]]
            if row["status"] not in ("warn", "fail"):
                continue
            remedy = endpoint_remedy(c)
            if remedy:
                row["endpoint_remedy"] = remedy
                balance = queue_balance(row, min(result["warn_at"], threshold))
                if balance:
                    row["queue_balance"] = balance
            elif "worker_dispatch" in c:
                rate = row["demand"] * 1000 / c["hold_ms"]
                row["worker_check"] = {"what": "mean worker time", "component": c["name"], "input": "hold_ms",
                                       "threshold": {"operator": "above", "value": c["limit"] * 1000 * result["warn_at"] / rate,
                                                     "unit": "ms"},
                                       "outcome": worker_intervention(c, rate, result["warn_at"])}
    result["target_ready"] = result["target"]["ready"] if target else None
    robust = robustness(model, target)
    if robust:
        result["robustness"] = robust
    queued = [c for c in model["components"] if c.get("queueing")]
    if queued:
        result["latency_by_utilization"] = {c["name"]: {f"{u:.0%}": queueing(c, u)["p95_latency_multiplier"]
                                                        for u in LATENCY_CURVE} for c in queued}
        if target:
            result["p95_latency_multiplier_at_target"] = {
                row["name"]: row["latency"]["p95_latency_multiplier"]
                for row in result["target"]["components"] if "latency" in row}
        warnings.append("Queueing on " + ", ".join(f"'{c['name']}'" for c in queued) + ": latency multipliers use "
                        "M/M/c (Erlang C, exponential hold times); burstier traffic or hold times wait longer.")
    if _factors(model):
        result["sensitivity"] = _sensitivity(model, _factors(model))
    if plan is not None:
        result["plan"] = _plan_result(model, copy.deepcopy(plan), scenarios, prices)
    if "usage_costs" in model:
        if "users" in model["baseline"]:
            warnings.append(f"Usage cost uses {HOURS_PER_MONTH} hours per month and the average load from "
                            "baseline.users (active_users x requests_per_user_per_day), not the peak load.")
        else:
            warnings.append(f"Usage cost uses {HOURS_PER_MONTH} hours per month and treats baseline.load as the "
                            "month's average; a peak baseline overstates it.")
        unknown = [f"{u['name']} ({u['status']})" for u in result["scenarios"][0]["usage_costs"] if u["status"] != "priced"]
        if unknown:
            warnings.append("Usage cost is unknown, not zero, for: " + ", ".join(unknown) + ".")
        if len({u["currency"] for u in result["scenarios"][0]["usage_costs"] if u["currency"]}) > 1:
            warnings.append("Usage costs cite more than one currency; they are not summed or converted.")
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
    units = {"throughput": base["load_unit"], "concurrency": "arrivals/s", "storage": "GB",
             "memory": "arrivals/s", "cache": base["load_unit"], "cpu": "arrivals/s"}
    peak = "unknown" if base["load"] is None else f"{base['load']:g}"
    out = [f"# Capacity: {result['name']}", "",
           f"Baseline: {peak} {base['load_unit']}" +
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
            if row["utilization"] is None:
                cells.append("unknown")
                continue
            cells.append(f"{row['utilization']:.0%}" +
                         (" FAIL" if row["status"] == "fail" else " warn" if row["status"] == "warn" else ""))
        out.append(f"| {c['name']} | {c['type']} | {c['limit']:g} | " + " | ".join(cells) +
                   f" | {fmt_range(c['break_range'], units[c['type']]) if 'break_range' in c else fmt_point(c[BREAK_KEYS[c['type']]], units[c['type']])}"
                   + (f" / {c['break_multiplier']:.2f}x" if c["break_multiplier"] is not None else "") + " |")
    target = result.get("target") or result["scenarios"][0]
    work = [(c, item) for c in target["components"] for item in c.get("endpoint_work", [])]
    if work:
        out += ["", f"## Endpoint work at {target['name']}", ""]
        out.extend(f"- **{c.get('label') or c['name']}**. {format_work({**item, 'kind': c['type'], 'show_rate': True})}"
                   for c, item in work)
    failure = result["first_failure"]
    out.extend(["", (f"First to fail: **{failure['component']}** at {_fmt_failure(failure)}."
                     if failure["component"] else f"All components: {failure['status']}.")])
    span = failure.get("break_load_range")
    if span and span["low"] != span["high"]:
        out.append(f"Range: {fmt_range(span, failure['break_load_unit'])} "
                   f"(assumed inputs: {', '.join(failure['assumed_inputs'])}).")
    if len(failure.get("possible_first_failures", [])) > 1:
        out.append("Possible first failure: " + "; ".join(
            f"{p['component']} ({fmt_range(p['break_load'], failure['break_load_unit'])})"
            for p in failure["possible_first_failures"]) + ".")
    if failure.get("break_users") is not None:
        out.append(f"First modeled failure at about {failure['break_users']:,.0f} active users "
                   f"({base['users']['load_status']}).")
        span = failure.get("break_users_range")
        if span and span["low"] != span["high"]:
            out.append(f"Range: about {span['low']:,.0f} to " +
                       ("no modeled limit" if span["high"] is None else f"{span['high']:,.0f}") + " active users.")
    if "users" in base and any(c.get("break_users") is not None for c in first):
        out.append("Card wording (break points in active users, two significant figures):")
        out.extend(f"- {c.get('label') or c['name']}: {fmt_users(c['break_users'], c.get('break_users_range'))}"
                   for c in first if c.get("break_users") is not None)
    if failure.get("top_driver"):
        out.append(f"Largest share of its demand: {failure['top_driver']['endpoint']} "
                   f"({failure['top_driver']['share_of_demand']:.0%}).")
    for name, curve in (result.get("latency_by_utilization") or {}).items():
        at_target = (result.get("p95_latency_multiplier_at_target") or {}).get(name, "absent")
        out.append(f"Queueing (M/M/c) on {name}: p95 latency " + ", ".join(
            f"{fmt_latency(value)} at {u}" for u, value in curve.items())
                   + ("" if at_target == "absent" else f"; {fmt_latency(at_target)} at the target") + ".")
    for s in result["scenarios"]:
        if s["covered"] is None or s["ready"] is None:
            out.append(f"{s['name']}: capacity or headroom depends on the missing peak.")
            continue
        out.append(f"{s['name']}: raw capacity {'covered' if s['covered'] else 'failed'}; headroom {'ready' if s['ready'] else 'not ready'}.")
    if "usage_costs" in result["scenarios"][0]:
        out.extend(["", "| Usage cost per month | " + " | ".join(s["name"] for s in result["scenarios"]) + " |",
                    "|" + "---|" * (1 + len(result["scenarios"]))])
        for i, u in enumerate(result["scenarios"][0]["usage_costs"]):
            out.append(f"| {u['name']} | " + " | ".join(
                _usage_money(s["usage_costs"][i]["monthly_cost"], u["currency"]) for s in result["scenarios"]) + " |")
        out.append("| Total | " + " | ".join(_usage_money(s["monthly_usage_cost"], s["usage_currency"])
                                             for s in result["scenarios"]) + " |")
    if result.get("sensitivity"):
        out.extend(["", "| Sensitivity (one input changed) | Input | Case | Value | Breaks at | First to fail |",
                    "|---|---|---|---|---|---|"])
        out.extend(f"| {r['component']} | {r['input']} | {r['case']} | {r['value']:g} | "
                   f"{fmt_point(r['break_load'], r['break_load_unit']) if r['break_load'] is not None else fmt_mult(None)}"
                   f" | {r['first_failure'] or 'none modeled'} |" for r in result["sensitivity"])
    out.extend(["", *result["warnings"]])
    return "\n".join(out).rstrip()


def _money(value, currency, sign=""):
    return "unknown" if value is None else f"{currency} {value:{sign},.2f}"


def _usage_money(value, currency):
    return "unknown" if value is None else f"{currency or '?'} {value:,.2f}"


def _render_plan(plan):
    out = ["# Plan check", "",
           "| Step | Monthly delta | Cumulative delta | Total monthly cost | First to fail after | Breaks at |",
           "|---|---|---|---|---|---|"]
    cur = plan["currency"]
    for row in [{"index": 0, "title": "Current", "monthly_cost_delta": 0, **plan["initial"]}, *plan["steps"]]:
        f = row["first_failure"]
        if row.get("status") == "conditional":
            row = {**row, "title": f"{row['title']} (conditional: {row['condition']})"}
        out.append(f"| {row['index']}. {row['title']} | {_money(row['monthly_cost_delta'], cur, '+')} | "
                   f"{_money(row['cumulative_delta'], cur)} | {_money(row['total_monthly_cost'], cur)} | "
                   f"{f['component'] or 'none modeled'} | {_fmt_failure(f) if f['component'] else fmt_mult(None)} |")
    for row in [{"index": 0, "title": "Current", **plan["initial"]}, *plan["steps"]]:
        if "usage_costs" in row["scenarios"][0]:
            out.append(f"Usage cost per month after {row['index']}. {row['title']}: " + ", ".join(
                f"{s['name']} {_usage_money(s['monthly_usage_cost'], s['usage_currency'])}" for s in row["scenarios"]) + ".")
    out.extend(["", f"Stop reason: {plan['stop_reason']}.",
                f"Target ready: {str(plan['target_ready']).lower() if plan['target_ready'] is not None else 'unknown'}.",
                f"Budget status: {plan['budget_status']}.",
                *([f"Usage cost at {plan['max_scenario']}: "
                   f"{_usage_money(plan['max_scenario_usage_cost'], plan['max_scenario_usage_currency'])} per month, "
                   f"next to fixed total {_money(plan['total_monthly_cost'], cur)} (not added). Usage over budget: "
                   f"{'unknown' if plan['usage_over_budget'] is None else str(plan['usage_over_budget']).lower()}."]
                  if "usage_over_budget" in plan else []),
                "Scenarios covered: " + (", ".join(plan["covered_scenarios"]) or "none") + ".",
                "Scenarios with required headroom: " + (", ".join(plan["ready_scenarios"]) or "none") + ".",
                f"Conditional steps: {plan['conditional_step_count']}.",
                f"Plan complete: {str(plan['plan_complete']).lower()} ({plan['max_scenario']}: raw capacity "
                f"{'covered' if plan['reaches_max_scenario'] else 'failed'}; headroom "
                f"{'ready' if plan['max_scenario_ready'] else 'not ready'})."])
    if plan["blocked_step"]:
        b = plan["blocked_step"]
        out.append(f"Step {b['index']} ({b['title']}) not applied: proposed monthly total {_money(b['proposed_total_monthly_cost'], cur)} exceeds budget {_money(plan['monthly_budget'], cur)}.")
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


def emit_card(model, result, path):
    """Emit the editable JSON card for this calculation."""
    import check_artifacts  # imported here: check_artifacts imports this module
    path = Path(path)
    out = path.parent
    side = {name: json.loads((out / name).read_text()) if (out / name).is_file() else None
            for name in ("plan.json", "prices.json")}
    document = check_artifacts.card_document(model, result, out, side["plan.json"], side["prices.json"])
    failures = check_artifacts.check_interpretation(model, document["cards"][0])
    if failures:
        raise ValueError(" ".join(failures))
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("model")
    parser.add_argument("--plan")
    parser.add_argument("--prices", help="prices.json; without it usage costs are unknown")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--emit-card", metavar="PATH", help="also write a draft decision card (decision.draft.json)")
    args = parser.parse_args(argv)
    try:
        model = load(args.model)
        result = analyze(model, load(args.plan) if args.plan else None,
                         load(args.prices) if args.prices else None)
        if args.format == "json":
            print(json.dumps(result, indent=2, allow_nan=False))
        else:
            print(_render_scenarios(result))
            if "plan" in result:
                print("\n" + _render_plan(result["plan"]))
    except (ValueError, OverflowError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if args.emit_card:
        try:
            emit_card(model, analyze(model) if args.plan else result, args.emit_card)
        except (ValueError, OSError) as error:
            print(f"error: no card draft: {error}", file=sys.stderr)
            return 1
        print(f"wrote {args.emit_card}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
