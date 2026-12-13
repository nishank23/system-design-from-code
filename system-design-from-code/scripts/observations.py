"""Replayable imports. Paths are relative to the scanned source tree."""
import ast
from datetime import timedelta
import hashlib
import json
import math
from pathlib import Path
import re

import check_artifacts
import ingest_metrics
import source_model

POOL = "SQLAlchemy checkout pool"


class PoolSelectionRequired(ValueError):
    """More than one source engine serves the exported routes."""


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate key {key!r} in observation")
        result[key] = value
    return result


def read(src, path):
    if Path(path) not in src.files:
        raise ValueError(f"Missing or excluded observation {path}")
    raw = (src.repo / path).read_bytes()
    doc = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(doc, dict):
        raise ValueError(f"{path} must contain one JSON object")
    return doc, hashlib.sha256(raw).hexdigest()


def number(row, key):
    value = row.get(key)
    if not check_artifacts.number(value) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{key} must be finite and nonnegative in the indicated units")
    return value


def interval(window):
    parts = str(window).split("/")
    if len(parts) == 2:
        start, end = map(ingest_metrics._time, parts)
        if start and end and end > start:
            return start, end
    raise ValueError("Use a positive start/end timestamp window")


def route_key(label):
    # APM parameter names can differ from Flask's typed parameter names.
    return re.sub(r"<(?:\w+:)?\w+>|\{\w+\}", "{}", label)


def route_checkout(fn, imports, where):
    """Require one checkout and trace each execute to its bound connection."""
    calls = [c for c in ast.walk(fn) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)]
    checkout = source_model.one((c for c in calls if c.func.attr in ("connect", "begin")),
                                f"engine checkout at {where}")
    block = source_model.one((b for b in fn.body if isinstance(b, ast.With) and len(b.items) == 1
                              and b.items[0].context_expr is checkout), f"direct checkout block at {where}")
    connection = block.items[0].optional_vars
    engine = ast.unparse(checkout.func.value)
    if engine not in imports or not isinstance(connection, ast.Name):
        raise ValueError(f"Trace one imported engine checkout at {where}")
    queries = [c for c in calls if c.func.attr == "execute"]
    inside = set(ast.walk(block))
    if not queries or any(c not in inside or ast.unparse(c.func.value) != connection.id for c in queries):
        raise ValueError(f"Trace each query to the checked-out connection at {where}")
    return imports[engine], checkout.lineno, sorted(c.lineno for c in queries)


def engine_imports(src, path, tree):
    imports = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module and node.level <= 1:
            module = Path(*node.module.split(".")).with_suffix(".py")
            db = path.parent / module if node.level else module
            if db in src.files:
                for alias in node.names:
                    name = alias.asname or alias.name
                    if name in imports:
                        raise ValueError(f"Ambiguous import of {name} at {path}:{node.lineno}")
                    imports[name] = (db, alias.name, node.lineno)
    return imports


def traced_routes(src, trace):
    """The agent identifies handlers. Replay the checkout and every query against the cited function."""
    if not isinstance(trace, dict) or not trace:
        raise ValueError("Trace each route to a function definition using path:line")
    groups = {}
    for label, cite in trace.items():
        file, _, line = cite.rpartition(":")
        path = Path(file)
        tree = src.python(path)
        fn = source_model.one((node for node in tree.body if isinstance(node, ast.FunctionDef)
                               and str(node.lineno) == line), f"handler definition at {cite}")
        (db, engine, imported), checkout, queries = route_checkout(fn, engine_imports(src, path, tree), cite)
        routes = groups.setdefault(f"{db}:{engine}", {})
        key = route_key(label)
        if key in routes:
            raise ValueError(f"Duplicate handler mapping for {label}")
        routes[key] = [src.cite(path, i) for i in (imported, fn.lineno, checkout, *queries)]
    src.notes.append("Route-to-handler mapping supplied by the agent. Verify the router registration.")
    return groups


def pool_routes(src, entries):
    """Index direct Flask handlers by their imported SQLAlchemy engine."""
    groups = {}
    for path in sorted(src.files):
        if path.suffix != ".py" or not any("Flask(" in l for l in src.read(path)):
            continue
        tree = src.python(path)
        if not source_model.imported(tree, "flask", "Flask"):
            continue
        apps = {node.targets[0].id for node in tree.body if isinstance(node, ast.Assign)
                and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Call) and ast.unparse(node.value.func) == "Flask"}
        imports = engine_imports(src, path, tree)
        literal, pools = {}, {}
        for fn in tree.body:
            if not isinstance(fn, ast.FunctionDef):
                continue
            for d in fn.decorator_list:
                if not (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and
                        ast.unparse(d.func.value) in apps and
                        d.func.attr in ("get", "post", "put", "patch", "delete") and d.args and
                        isinstance(d.args[0], ast.Constant) and isinstance(d.args[0].value, str)):
                    continue
                label = route_key(d.func.attr.upper() + " " + d.args[0].value)
                owner = ast.unparse(d.func.value)
                if source_model.literal_response(fn) and d.func.attr == "get" and len(d.args) == 1 and not d.keywords:
                    if label in entries:
                        if label in literal.setdefault(owner, {}):
                            raise ValueError(f"Duplicate route {label}")
                        literal[owner][label] = [src.cite(path, d.lineno), src.cite(path, fn.body[0].lineno)]
                    continue
                (db, engine, line), checkout, queries = route_checkout(fn, imports, f"{path}:{d.lineno} for {label}")
                key = f"{db}:{engine}"
                pools.setdefault(owner, set()).add(key)
                routes = groups.setdefault(key, {})
                if label in routes:
                    raise ValueError(f"Duplicate route {label} for {key}")
                routes[label] = [src.cite(path, i) for i in (line, d.lineno, checkout, *queries)]
        for owner, labels in literal.items():
            for key in pools.get(owner, set()):
                if labels.keys() & groups[key].keys():
                    raise ValueError(f"Duplicate routes for {key}")
                groups[key].update(labels)
    return groups


def route_model(src, target, spec, choose=None):
    path = spec["routes"]
    doc, digest = read(src, path)
    start, end = interval(doc.get("window"))
    seconds = spec.get("bucket_seconds")
    if seconds is None:
        seconds = (end - start).total_seconds()
    csv = spec["metrics"]
    if Path(csv) not in src.files:
        raise ValueError(f"Missing traffic export {csv}")
    data = ingest_metrics.ingest(csv, spec["timestamp"], seconds, count=spec.get("count"),
                                 rate=spec.get("rate"), root=src.repo, workload=spec.get("workload"))
    if data["rejected_rows"] or not data["baseline"]:
        raise ValueError(data["peak_source"]["reason"] or "Correct rejected traffic rows before importing routes")
    base = data["baseline"]
    if doc.get("workload") != base["observation"]["workload"]:
        raise ValueError("Route and traffic exports must identify the same workload")
    if start != ingest_metrics._time(data["peak_at"]) or end != start + timedelta(seconds=seconds):
        raise ValueError(f"Route window must match the busiest {seconds:g} s bucket starting {data['peak_at']}")
    routes = doc.get("routes")
    if not isinstance(routes, dict) or not routes:
        raise ValueError("Missing routes object")
    entries = {}
    for name, row in routes.items():
        key = route_key(name)
        if key in entries or not isinstance(row, dict):
            raise ValueError(f"Duplicate or invalid route {name}")
        entries[key] = (name, number(row, "requests_per_second"), number(row, "db_connection_hold_ms_mean"))
    total = math.fsum(rate for _, rate, _ in entries.values())
    peak = base["load"]
    if not math.isclose(total, peak, rel_tol=1e-9):
        raise ValueError(f"Incomplete or inconsistent route mix: {total:g} of {peak:g} requests/s. "
                         f"{abs(peak-total):g} requests/s {'missing' if peak > total else 'excess'}. "
                         "Export every route for the same bucket. Shares were not normalized.")
    groups = traced_routes(src, spec["trace"]) if "trace" in spec else pool_routes(src, entries)
    choices = [key for key, handlers in groups.items() if set(handlers) == set(entries)]
    pool = spec.get("pool")
    if not choices:
        raise ValueError(f"Missing or unmatched routes. Exported {sorted(entries)}. "
                         f"Found { {k: sorted(v) for k, v in groups.items()} }")
    if not pool and len(choices) > 1 and choose:
        pool = choose("Which --pool served this workload? " + ", ".join(choices))
    if not pool and len(choices) > 1:
        raise PoolSelectionRequired("Select the serving engine with --pool " + " or --pool ".join(choices))
    if not pool and len(choices) == 1:
        pool = choices[0]
    if pool not in choices:
        raise ValueError("Select the serving engine with --pool " + " or --pool ".join(choices))
    db, engine = pool.rsplit(":", 1)
    db = Path(db)
    tree = src.python(db)
    assignments = [n for n in tree.body if isinstance(n, ast.Assign)
                   and [ast.unparse(t) for t in n.targets] == [engine]]
    if (not source_model.imported(tree, "sqlalchemy", "create_engine")
            or len(assignments) != 1 or not isinstance(assignments[0].value, ast.Call)):
        raise ValueError(f"Resolve the engine assignment for {pool}")
    call = assignments[0].value
    kw = {k.arg: k.value for k in call.keywords}
    if (ast.unparse(call.func) != "create_engine" or len(kw) != len(call.keywords)
            or set(kw) - {"pool_size", "max_overflow", "pool_timeout"}
            or any(k not in kw or not ast.unparse(kw[k]).isdigit() for k in ("pool_size", "max_overflow"))):
        raise ValueError(f"Resolve literal pool_size and max_overflow for {pool}")
    size, overflow = (src.number(db, kw[k].lineno, k, ast.unparse(kw[k])) for k in ("pool_size", "max_overflow"))
    if not size or overflow:
        raise ValueError("Route import requires one bounded pool with zero overflow")
    evidence = [src.cite(db, kw["pool_size"].lineno)]
    if kw["max_overflow"].lineno != kw["pool_size"].lineno:
        evidence.append(src.cite(db, kw["max_overflow"].lineno))
    endpoints, locations = [], {}
    for key, (name, rate, hold) in sorted(entries.items()):
        receipts = groups[pool][key]
        # A literal handler has only its registration and return statement.
        literal = len(receipts) == 2
        if literal and hold != 0:
            raise ValueError(f"{name} returns a literal. Verify the nonzero checkout hold or trace middleware.")
        locations[name] = receipts[1 if literal else 3]["cite"]
        evidence.extend(e for e in receipts if e not in evidence)
        if rate:
            endpoints.append({"name": name, "share": rate / peak,
                              "components": {POOL: {"per_request": 0 if literal else 1, "hold_ms": hold}}})
    if not any(e["components"][POOL]["hold_ms"] for e in endpoints):
        raise ValueError("No positive observed connection demand. Measure mean holds for the active routes.")
    src.reviewed.add(db)
    src.notes.append("One process and one pool assumed for this export. Verify deployment scope and replay query plans.")
    component = {"name": POOL, "type": "concurrency", "label": "database connection pool",
                 "limit": size, "limit_source": evidence[0]["cite"], "evidence": evidence, "basis": "measured"}
    receipt = dict(spec, pool=pool, bucket_seconds=seconds, route_sha256=digest,
                   metrics_sha256=hashlib.sha256((src.repo / csv).read_bytes()).hexdigest(), locations=locations)
    return {"standalone": True, "target": f"{target}x", "scenarios": [target], "name": doc["workload"],
            "baseline": base, "components": [component], "endpoints": endpoints, "unmodeled_limits": [],
            "workload_evidence": groups[pool][min(entries)][1], "route_import": receipt, "unresolved_inputs": src.notes,
            "inputs": [{"name": "route rates and mean checkout holds", "status": "measured", "source": path}]}, data


def apply_mix(model, shares):
    """A counterfactual changes only the shares. Preserve the original export and its replay."""
    endpoints = model["endpoints"]
    if not isinstance(shares, dict) or set(shares) != {e["name"] for e in endpoints}:
        raise ValueError("Supply one hypothetical share for each active route in the export")
    if not math.isclose(math.fsum(number(shares, name) for name in shares), 1, rel_tol=1e-9):
        raise ValueError("Hypothetical shares must sum to one")
    model["hypothetical_mix"] = shares
    for e in endpoints:
        e["share"] = shares[e["name"]]
    model["inputs"].append({"name": "hypothetical route shares at unchanged mean holds",
                            "status": "assumed", "source": "user-requested scenario"})


def replay_routes(src, model):
    try:
        expected, _ = route_model(src, 1, model["route_import"])
        if "hypothetical_mix" in model:
            apply_mix(expected, model["hypothetical_mix"])
        return [f"Route replay differs from {key}. Reimport both original exports."
                for key in ("name", "baseline", "components", "inputs", "route_import", "endpoints", "workload_evidence")
                if model.get(key) != expected[key]]
    except (ValueError, OSError, TypeError, AttributeError, KeyError, OverflowError) as exc:
        return [f"Cannot replay route evidence: {exc}"]


def count(row, field):
    value = number(row, field)
    if type(value) is not int:
        raise ValueError(f"{field} must be a whole count")
    return value


def cpu_totals(row, last_counters):
    totals = {"cpu_seconds", "successful_requests"}
    fields = set(row) - {"window", "errors", "dropped"}
    if fields <= totals:
        return number(row, "cpu_seconds"), count(row, "successful_requests")
    if fields != {"before", "after"}:
        raise ValueError("Use one service scope and either cpu_seconds and successful_requests "
                         "or matching before/after counters per window")
    before, after = row["before"], row["after"]
    for snapshot in (before, after):
        if not isinstance(snapshot, dict) or set(snapshot) != totals:
            raise ValueError("Each counter snapshot needs only cpu_seconds and successful_requests")
        number(snapshot, "cpu_seconds")
        count(snapshot, "successful_requests")
    for field in totals:
        if before[field] < last_counters.get(field, 0) or after[field] < before[field]:
            raise ValueError(f"{field} counter reset between samples")
    last_counters.update(after)
    return after["cpu_seconds"] - before["cpu_seconds"], after["successful_requests"] - before["successful_requests"]


def apply_cpu(src, model, path):
    """Use service-wide CPU seconds and completions from the same disjoint intervals."""
    component = next((c for c in model["components"] if c["type"] == "cpu" and c["label"] == "service CPU"), None)
    if not component:
        raise ValueError("A CPU observation requires a matching Compose service with an explicit cpus quota")
    doc, digest = read(src, path)
    unexpected = set(doc) - {"scope", "service", "workload", "replicas", "vcpu_per_replica", "windows", "source"}
    if unexpected:
        raise ValueError(f"Unexpected CPU scope or fields: {', '.join(sorted(unexpected))}")
    if (doc.get("scope") != "service" or doc.get("service") != component["service"] or
            doc.get("workload") != model["workload_evidence"]["cite"] or
            type(doc.get("replicas")) is not int or doc["replicas"] != component["instances"] or
            number(doc, "vcpu_per_replica") != component["limit"]):
        raise ValueError(f"CPU scope must cover service {component['service']}, workload {model['name']}, "
                         f"{component['instances']} replicas at {component['limit']:g} vCPU each")
    rows = doc.get("windows")
    if not isinstance(rows, list) or not rows or not all(isinstance(w, dict) for w in rows):
        raise ValueError("CPU evidence needs a nonempty list of windows")
    accepted, excluded = [], []
    previous = None
    last_counters = {}
    for row in sorted(rows, key=lambda w: interval(w.get("window"))):
        start, end = interval(row.get("window"))
        if previous and start < previous:
            raise ValueError("Duplicate or overlapping CPU windows")
        previous = end
        seconds = (end - start).total_seconds()
        cpu, successes = cpu_totals(row, last_counters)
        if cpu <= 0 or successes <= 0:
            raise ValueError("Each window needs positive CPU seconds and positive whole successful requests")
        utilized = cpu / seconds / component["instances"] / component["limit"]
        errors, dropped = count(row, "errors"), count(row, "dropped")
        if errors or dropped or utilized > .5:
            reason = "errors or dropped work" if errors or dropped else "above 50% of CPU quota"
            excluded.append({"window": row["window"], "reason": reason})
            continue
        accepted.append(dict(window=row["window"], cpu_seconds=cpu, successful_requests=successes,
                             rps=successes / seconds, cpu_ms=1000 * cpu / successes))
    receipt = dict(source=path, sha256=digest, accepted=accepted, excluded=excluded)
    if accepted:
        ms = 1000 * math.fsum(r["cpu_seconds"] for r in accepted) / sum(r["successful_requests"] for r in accepted)
        spread = [r["cpu_ms"] for r in accepted]
        receipt.update(observed_ms_range=[min(spread), max(spread)],
                       transfer="Assume the same service CPU per successful request at peak, including incidental CPU.")
        component.update(basis="measured", cpu_ms=ms, cpu_source=path,
                         verify_with="Confirm service CPU per successful request at peak")
        component.pop("ranges")
    else:
        receipt["reason"] = "No clean low-load window. Retain the explicit CPU assumption and measure first."
    model["cpu_observation"] = receipt
    return receipt
