"""Conservative, offline recognition of two deployment shapes. Never import target code."""
import ast
import json
import math
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

import capacity_calc
import check_artifacts
import scan_repo


class Unsupported(ValueError):
    """A deployment cannot be linked unambiguously."""


def one(items, description):
    items = list(items)
    if len(items) != 1:
        raise Unsupported(f"Expected one {description}, found {len(items)}.")
    return items[0]


class Sources:
    def __init__(self, repo, out):
        self.files = {p for _, p in check_artifacts.walk_repo(repo, out)}
        self.repo = repo
        self.lines = {}
        self.reviewed = set()
        self.pending = []
        self.notes = []
        self.workload = None
        self.selection = {}
        self.candidates = {(c["path"], c["line"], c["setting"]): c
                           for c in scan_repo.scan(repo, out)["candidates"]}

    def read(self, path):
        if path not in self.lines:
            if path not in self.files or (self.repo / path).stat().st_size >= scan_repo.MAX_BYTES:
                raise Unsupported(f"Missing, excluded or oversized source {path}.")
            self.lines[path] = (self.repo / path).read_text(encoding="utf-8").splitlines()
        return self.lines[path]

    def cite(self, path, line):
        return {"cite": f"{path.as_posix()}:{line}", "quote": self.read(path)[line - 1].strip()}

    def number(self, path, line, key, value):
        candidate = self.candidates.get((path.as_posix(), line, key))
        if not candidate or str(value) != candidate["value"] or candidate["quote"] != self.cite(path, line)["quote"]:
            raise Unsupported(f"Confirm {key} at {path}:{line} against the scanner.")
        return int(value)

    def python(self, path):
        try:
            return ast.parse("\n".join(self.read(path)))
        except SyntaxError as exc:
            raise Unsupported(f"Cannot parse {path}:{exc.lineno}.") from exc

    def unresolved(self, message):
        self.pending.append(message)

    def record(self, coverage):
        for row in coverage["files"]:
            path = Path(row["path"])
            if path in self.lines:
                row.update(inspection="automated", read_status="partial")
            if path in self.reviewed:
                row.update(read_status="complete", classification="deployed-intent")
        coverage["inspection"] = {"method": "automated", "human_review": False,
                                  "source_files": sorted(str(p) for p in self.lines),
                                  "pending": self.pending, "omissions": self.notes}


def configured(name, limit, evidence, factors=None, kind="concurrency", **fields):
    row = dict(name=name, type=kind, limit=limit, evidence=evidence, **fields)
    if factors:
        row["limit_factors"] = factors
    return row


def compose_services(src, path):
    """Only ordinary, two-space service mappings. Reject merges and duplicate keys."""
    services = {}
    active = False
    parent = None
    for n, line in enumerate(src.read(path), 1):
        line = line.split(" #", 1)[0].rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if "\t" in line or line.startswith("include:"):
            raise Unsupported(f"Review Compose syntax or imports at {path}:{n}.")
        if not line.startswith(" "):
            active = line == "services:"
            if active and services:
                raise Unsupported(f"Duplicate services at {path}:{n}.")
            continue
        if not active:
            continue
        match = re.fullmatch(r"( +)([\w.-]+):(?: +(.*))?", line)
        if not match and line.startswith("      - ") and parent in ("ports", "depends_on", "volumes"):
            continue
        if not match:
            raise Unsupported(f"Review Compose syntax or override at {path}:{n}.")
        indent, key, value = match.groups()
        depth = len(indent)
        if depth == 2 and not value and key not in services:
            service = services[key] = {"_line": ("", n)}
            parent = None
            continue
        if depth == 4:
            parent = key
        elif depth == 6 and parent:
            key = parent + "." + key
        else:
            raise Unsupported(f"Review service mapping at {path}:{n}.")
        if not services or key in service or (value and value.startswith(("&", "*", "|", ">", "{", "["))):
            raise Unsupported(f"Ambiguous {key} at {path}:{n}.")
        service[key] = ((value or "").strip("'\""), n)
    return services


def launch(src, docker):
    lines = src.read(docker)
    n, command = one(((n, line) for n, line in enumerate(lines, 1)
                      if re.match(r"(?i)^\s*CMD\s+", line)), f"Gunicorn CMD in {docker}")
    try:
        args = json.loads(command.split(None, 1)[1])
    except ValueError as exc:
        raise Unsupported(f"Use a literal Gunicorn JSON CMD at {docker}:{n}.") from exc
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args) or len(args) < 2 or args[0] != "gunicorn":
        raise Unsupported(f"Expected a Gunicorn launch in {docker}.")
    app = re.fullmatch(r"(\w+(?:\.\w+)*):(\w+)", args[-1])
    if not app:
        raise Unsupported(f"Identify the Flask module and application at {docker}:{n}.")
    options = {}
    for key, value in zip(args[1:-1:2], args[2:-1:2]):
        if key not in ("--workers", "--worker-class", "--threads", "--bind") or key in options:
            src.unresolved(f"Review duplicate or unsupported {key} at {docker}:{n}.")
        options[key] = value
    if len(args) % 2 or any(re.match(r"(?i)^\s*(?:ENTRYPOINT|ENV|ARG|ONBUILD)\b", l) for l in lines):
        src.unresolved(f"Resolve launch overrides in {docker}.")
    runtime = one((i for i, l in enumerate(lines, 1) if re.match(r"(?i)^FROM ", l)), f"runtime in {docker}")
    package = app[1].split(".")[0] if "." in app[1] else app[1] + ".py"
    copies = [i for i, line in enumerate(lines, 1) if line.strip() in
              ("COPY . .", f"COPY {package} {package}")]
    copy = one(copies, f"COPY for {package} in {docker}")
    return app.groups(), options, n, runtime, copy


def imported(tree, package, name):
    return any(isinstance(node, ast.ImportFrom) and node.module == package and not node.level and
               any(a.name == name and not a.asname for a in node.names) for node in tree.body)


def single_lookup(fn, block, connection):
    """Require one direct execute(text(...), params).first() and no other work."""
    if len(block.body) != 1 or not isinstance(block.body[0], ast.Assign) or not isinstance(fn.body[1], ast.Return):
        return False
    first = block.body[0].value
    if not (isinstance(first, ast.Call) and isinstance(first.func, ast.Attribute) and first.func.attr == "first"):
        return False
    query = first.func.value
    if not (isinstance(query, ast.Call) and ast.unparse(query.func) == f"{connection}.execute" and len(query.args) == 2):
        return False
    sql, params = query.args
    if not (isinstance(sql, ast.Call) and ast.unparse(sql.func) == "text" and len(sql.args) == 1
            and isinstance(sql.args[0], ast.Constant) and isinstance(params, ast.Dict)):
        return False
    if not re.fullmatch(r"SELECT [\w, ]+ FROM \w+ WHERE id\s*=\s*:\w+", str(sql.args[0].value), re.I):
        return False
    calls = [c for c in ast.walk(fn) if isinstance(c, ast.Call)]
    return len(calls) == 7 and sorted(ast.unparse(c.func) for c in ast.walk(fn.body[1])
                                       if isinstance(c, ast.Call)) == ["dict", "jsonify"]


def select(src, key, choices, requested, choose, description):
    """Only literal identifiers from this source are valid selectors."""
    value = requested.get(key)
    if len(choices) == 1 and value is None:
        return next(iter(choices))
    menu = ", ".join(sorted(choices)) or "(none)"
    if value is None and choices and choose:
        value = choose(f"Which --{key} for {description}? {menu}")
    if value not in choices:
        raise Unsupported(f"Select one {description} with --{key}. Choices: {menu}.")
    src.selection[key] = value
    return value


def literal_response(fn):
    """A plain, argument-free response has no handler checkout."""
    return (len(fn.decorator_list) == 1 and len(fn.body) == 1 and isinstance(fn.body[0], ast.Return)
            and isinstance(fn.body[0].value, ast.Constant) and isinstance(fn.body[0].value.value, str)
            and not fn.args.defaults and not fn.args.kwonlyargs and not fn.returns and not fn.args.args
            and not fn.args.posonlyargs and not fn.args.vararg and not fn.args.kwarg)


def flask_query(src, root, path, app, requested, choose):
    tree = src.python(path)
    if not imported(tree, "flask", "Flask") or not imported(tree, "sqlalchemy", "text") or not any(
            ast.unparse(node) == f"{app} = Flask(__name__)" for node in tree.body):
        raise Unsupported(f"Identify a Flask application in {path}.")
    handlers = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call) or ast.unparse(dec.func) != f"{app}.get":
                continue
            if (len(node.decorator_list) != 1 or len(dec.args) != 1 or dec.keywords
                    or not isinstance(dec.args[0], ast.Constant) or not isinstance(dec.args[0].value, str)
                    or not dec.args[0].value.startswith("/") or dec.args[0].value in handlers
                    or node.name in {h.name for h in handlers.values()}):
                raise Unsupported(f"Resolve duplicate or dynamic Flask routes in {path}:{node.lineno}.")
            handlers[dec.args[0].value] = node
    route = select(src, "route", handlers, requested, choose, f"Flask GET handler in {path}")
    fn = handlers[route]
    for other, peer in handlers.items():
        if peer is fn:
            continue
        # Even an endpoint called /health can use the same engine. Only a
        # literal response can be excluded from the checkout demand here.
        if not literal_response(peer):
            raise Unsupported(f"Trace other callers at GET {other} in {path}. Supply --metrics and --route-peak "
                              "for the shared mix, or review the service with an agent.")
        src.notes.append(f"Excluded GET {other} at {path}:{peer.lineno} from the selected route. "
                         "Check its worker load separately.")
    receipt = src.cite(path, fn.decorator_list[0].lineno)
    src.workload = receipt
    imp = one((i for i in tree.body if isinstance(i, ast.ImportFrom) and i.module and
               any(a.name == "engine" and not a.asname for a in i.names)), f"engine import in {path}")
    if imp.level > 1 or len(fn.decorator_list) != 1 or len(fn.body) != 2 or not isinstance(fn.body[0], ast.With):
        raise Unsupported(f"Trace the handler and engine in {path} before estimating checkout demand.")
    block = fn.body[0]
    item = one(block.items, f"checkout in {path}")
    if ast.unparse(item.context_expr) != "engine.connect()" or not isinstance(item.optional_vars, ast.Name):
        raise Unsupported(f"Resolve the actual engine checkout in {path}.")
    db = (path.parent if imp.level else root) / Path(*imp.module.split(".")).with_suffix(".py")
    engine = src.python(db)
    assignment = one((a for a in engine.body if isinstance(a, ast.Assign) and
                      [ast.unparse(t) for t in a.targets] == ["engine"]), f"engine assignment in {db}")
    call = assignment.value
    if not imported(engine, "sqlalchemy", "create_engine") or not isinstance(call, ast.Call) or \
            ast.unparse(call.func) != "create_engine" or len(call.args) != 1 or \
            ast.unparse(call.args[0]) != "os.environ['DATABASE_URL']":
        raise Unsupported(f"Resolve create_engine and DATABASE_URL in {db}.")
    settings = {kw.arg: kw.value for kw in call.keywords}
    if len(settings) != len(call.keywords) or set(settings) - {"pool_size", "max_overflow"}:
        raise Unsupported(f"Review SQLAlchemy pool overrides in {db}.")
    if not single_lookup(fn, block, item.optional_vars.id) or \
            len([i for i in tree.body if not isinstance(i, (ast.ImportFrom, ast.Import))]) != 1 + len(handlers) or \
            len([i for i in engine.body if not isinstance(i, (ast.ImportFrom, ast.Import))]) != 1:
        raise Unsupported(f"Measure the actual queries, other callers and mean holds in {path} and {db}.")
    evidence = [src.cite(path, imp.lineno), receipt, src.cite(path, block.lineno),
                src.cite(path, block.body[0].lineno), src.cite(db, assignment.lineno)]
    return db, settings, evidence


def may_use_host(value, host):
    """Match the complete host. Ambiguous connection targets require review."""
    if "://" not in value and not value.startswith("//"):
        return bool(re.search(rf"(?:^|@|,|\bhost=){re.escape(host)}\.?($|[:/,\s])", value, re.I))
    try:
        url = urlsplit(value)
        peer = url.hostname
        options = parse_qs(url.query, keep_blank_values=True)
        if (not peer or url.port == 0 or "," in url.netloc or "%" in peer
                or {"host", "hostaddr", "service"} & options.keys()):
            return True
        return peer.rstrip(".") == host
    except ValueError:
        return True


def postgres(src, compose, requested, choose):
    services = compose_services(src, compose)
    choices = {k: s for k, s in services.items() if "build" in s}
    name = select(src, "service", choices, requested, choose, f"built service in {compose}")
    web = choices[name]
    context = web["build"][0]
    if not re.fullmatch(r"[\w./-]+", context) or ".." in Path(context).parts or Path(context).is_absolute():
        raise Unsupported(f"Identify the build context in {compose}.")
    root = compose.parent / context
    docker = root / "Dockerfile"
    (module, app), options, cmd, runtime, copy = launch(src, docker)
    handler = root / Path(*module.split(".")).with_suffix(".py")
    db, settings, evidence = flask_query(src, root, handler, app, requested, choose)
    url, url_line = web.get("environment.DATABASE_URL", ("", 0))
    parsed = urlsplit(url)
    host = parsed.hostname
    server = services.get(host, {})
    image, image_line = server.get("image", ("", 0))
    if (parsed.scheme.split("+")[0] != "postgresql" or "$" in url or not image.startswith("postgres:")
            or parsed.query or parsed.port not in (None, 5432)):
        raise Unsupported(f"Match {name}'s DATABASE_URL to one Postgres service in {compose}.")
    for key in web:
        if key not in ("_line", "build", "ports", "depends_on", "environment", "environment.DATABASE_URL",
                       "deploy", "deploy.replicas", "scale", "cpus", "mem_limit"):
            src.unresolved(f"Resolve {key} at {compose}:{web[key][1]} before using the Docker CMD.")
    for p in sorted(src.files):
        if (p.name == "gunicorn.conf.py" and root in p.parents) or (p.suffix == ".py" and p not in (db, handler)
                                            and root in p.parents and any(l.strip() for l in src.read(p))):
            src.unresolved(f"Review {p} for launch overrides or additional callers of {db}.")
    if src.pending:
        return []
    if options.get("--worker-class", "sync") not in ("sync", "gthread"):
        raise Unsupported(f"Measure caller concurrency for the worker class at {docker}:{cmd}.")
    if not re.fullmatch(r"[1-9]\d*", options.get("--workers", "")) or not re.fullmatch(r"[1-9]\d*", options.get("--threads", "1")):
        raise Unsupported(f"Resolve workers and threads at {docker}:{cmd}.")
    workers = src.number(docker, cmd, "workers", options["--workers"])
    threads = src.number(docker, cmd, "threads", options["--threads"]) if "--threads" in options else 1
    worker = "gthread" if threads > 1 else options.get("--worker-class", "sync")
    replicas, factors = 1, [workers]
    scaling = [web[k] for k in ("deploy.replicas", "scale") if k in web]
    if scaling:
        value, line = one(scaling, f"replica setting in {compose}")
        if not re.fullmatch("[1-9][0-9]*", value):
            raise Unsupported(f"Resolve replicas at {compose}:{line}.")
        replicas = int(value)
        factors.append(dict(replicas=replicas, **src.cite(compose, line)))
    else:
        src.notes.append("Scoped to one Compose replica. Verify deployed scale.")
    start, end = web["_line"][1], web["build"][1]
    if end != start + 1:
        raise Unsupported(f"Review build mapping at {compose}:{end}. Expected build directly under {name}.")
    build = {"cite": f"{compose}:{start}-{end}", "quote": "\n".join(src.read(compose)[start-1:end])}
    evidence = [src.cite(docker, cmd), src.cite(docker, runtime), src.cite(docker, copy), build,
                src.cite(compose, image_line), *evidence]
    # Never copy the connection string (which can contain a password).
    authority = parsed.netloc.split("@")[-1]
    endpoint = "@" + authority if "@" in parsed.netloc else f"{parsed.scheme}://{authority}"
    if len(endpoint) < check_artifacts.MIN_QUOTE_CHARS:
        raise Unsupported(f"Verify the Postgres host and port at {compose}:{url_line}.")
    evidence.append({"cite": f"{compose}:{url_line}", "quote": endpoint})
    rows = [configured("Gunicorn request slots", workers * threads * replicas, evidence,
                       factors + ([threads] if threads > 1 else []), label="request worker capacity")]
    command, pg_line = server.get("command", ("", 0))
    pg = {}
    if command and re.fullmatch(r"postgres(?:\s+-c\s+(?:max_connections|superuser_reserved_connections|reserved_connections)=\d+)+", command):
        pairs = re.findall(r"(\w+)=(\d+)", command)
        if len(dict(pairs)) != len(pairs):
            raise Unsupported(f"Resolve duplicate Postgres settings at {compose}:{pg_line}.")
        pg = dict(pairs)
    elif command:
        raise Unsupported(f"Resolve Postgres command overrides at {compose}:{pg_line}.")
    shared = [k for k, s in services.items() if k not in (name, host) and
              ("env_file" in s or any("$" in v or may_use_host(v, host) for v, _ in s.values())
               or ("build" in s and Path(s["build"][0]) == Path(context) and "environment.DATABASE_URL" not in s))]
    if shared or set(server) - {"_line", "command", "image", "environment", "volumes", "ports", "cpus", "mem_limit",
                                "environment.POSTGRES_USER", "environment.POSTGRES_PASSWORD", "environment.POSTGRES_DB"}:
        src.unresolved(f"Resolve other clients {shared} or Postgres overrides in {compose}. Measure overlapping sessions.")
        return []
    reserve = None
    downstream = None
    if int(pg.get("max_connections", 0)):
        downstream = "Postgres max_connections"
        maximum = src.number(compose, pg_line, "max_connections", pg["max_connections"])
        evidence.append(src.cite(compose, pg_line))
        rows.append(configured(downstream, maximum, evidence, label="database connection limit"))
        if "superuser_reserved_connections" in pg:
            reserve = int(pg["superuser_reserved_connections"]) + int(pg.get("reserved_connections", 0))
    else:
        src.notes.append(f"Omitted Postgres ceiling. Confirm max_connections and command overrides in {compose}.")
    if reserve is None:
        src.notes.append("Reserved Postgres slots unknown. Verify the instance budget before resizing.")
    values = {}
    for key, node in settings.items():
        value = ast.unparse(node)
        if re.fullmatch(r"\d+", value):
            values[key] = src.number(db, node.lineno, key, value)
            if src.cite(db, node.lineno) not in evidence:
                evidence.append(src.cite(db, node.lineno))
    if values.get("pool_size") and "max_overflow" in values:
        size, overflow = values["pool_size"], values["max_overflow"]
        topology = dict(workers=workers, threads=threads, worker_class=worker, replicas=replicas,
                        simultaneous_per_request=1, additional_per_worker=0, pool_size=size, max_overflow=overflow,
                        downstream=downstream, reserved_connections=reserve)
        rows.append(configured("SQLAlchemy checkout pool", workers * replicas * (size + overflow), evidence,
                               factors + [size + overflow], label="database connection pool", checkout_pool=topology,
                               caller_bound=workers * replicas * capacity_calc.checkout_callers(topology)))
    else:
        src.notes.append(f"Omitted pool ceiling. Verify finite pool_size and max_overflow in {db}.")
    src.reviewed.update((compose, docker, db))
    if worker != "sync" or not re.fullmatch(r"FROM python:3\.12(?:-slim)?", src.read(docker)[runtime - 1]):
        src.notes.append(f"Measure mean request and checkout hold_ms for {worker} workers. No matching runtime calibration.")
        return rows
    src.notes.append("Assume an indexed primary-key lookup per references/limits.md. Verify the index and mean holds at peak.")
    for row in rows:
        row.update(per_request=1, hold_ms=1.25, basis="assumed",
                   ranges={"hold_ms": {"low": 0.63, "high": 2.5}, "per_request": {"low": 1, "high": 1}},
                   verify_with=f"Measure mean time in ms occupying {row['name']} per request at peak",
                   limit_source="Configured in " + ", ".join(e["cite"] for e in evidence))
    for service, spec, instances in ((name, web, replicas), (host, server, 1)):
        if "cpus" not in spec:
            continue
        if service == host and not re.fullmatch(r"postgres:16(?:[.-].*)?", image):
            raise Unsupported(f"Measure CPU time for {image} before using its quota")
        raw, line = spec["cpus"]
        candidate = src.candidates.get((str(compose), line, "cpus"))
        if not re.fullmatch(r"\d+(?:\.\d+)?", raw) or not candidate or float(candidate["value"]) != float(raw) or float(raw) <= 0:
            raise Unsupported(f"Resolve a positive cpus quota at {compose}:{line}")
        quota = src.cite(compose, line)
        if len("".join(quota["quote"].split())) < check_artifacts.MIN_QUOTE_CHARS:
            previous = src.read(compose)[line - 2].strip()
            if not previous.startswith(("build:", "image:", "mem_limit:")):
                raise Unsupported(f"Need a longer CPU quota citation at {compose}:{line}. Put cpus after build or image.")
            quota = {"cite": f"{compose}:{line-1}-{line}", "quote": "\n".join(src.read(compose)[line-2:line])}
        low, point, high = (.33, .65, 1.3) if service == name else (.04, .08, .16)
        owner = [build, src.cite(docker, runtime)] if service == name else [src.cite(compose, image_line)]
        rows.append(configured(f"{service} CPU", float(raw), [quota, *owner, src.workload],
                               kind="cpu", service=service, label="service CPU" if service == name else "database CPU",
                               instances=instances, per_request=1, cpu_ms=point, basis="assumed",
                               quota_status="configured", limit_source=quota["cite"],
                               ranges={"cpu_ms": {"low": low, "high": high}, "per_request": {"low": 1, "high": 1}},
                               verify_with=f"Measure {service} CPU seconds per successful request in clean low-load windows"))
    return rows


def terraform_resources(src, paths):
    """Track block depth so nested attributes and other tables cannot supply a limit."""
    resources = []
    for path in paths:
        depth = 0
        fields = None
        for n, raw in enumerate(src.read(path), 1):
            line = raw.strip()
            if not line or line.startswith(("#", "//")):
                continue
            if "/*" in line or "<<" in line or path.name.endswith("override.tf"):
                raise Unsupported(f"Review Terraform expression or override at {path}:{n}.")
            if depth == 0:
                block = re.fullmatch(r'resource "(aws_lambda_function|aws_dynamodb_table)" "[\w-]+"\s*\{', line)
                fields = None
                if block:
                    fields = {}
                    resources.append((path, block[1], fields))
                elif "aws_lambda_function" in line or "aws_dynamodb_table" in line:
                    raise Unsupported(f"Review resource declaration at {path}:{n}.")
            elif depth == 1 and fields is not None and "=" in line:
                key, value = map(str.strip, line.split("=", 1))
                if key in fields or key in ("count", "for_each", "provider"):
                    raise Unsupported(f"Review ambiguous {key} at {path}:{n}.")
                fields[key] = (value, n)
            syntax = re.sub(r'"(?:[^"\\]|\\.)*"', '', line).split("#")[0].split("//")[0]
            depth += syntax.count("{") - syntax.count("}")
            if depth < 0:
                raise Unsupported(f"Review Terraform braces at {path}:{n}.")
        if depth:
            raise Unsupported(f"Review Terraform braces in {path}.")
    return resources


def serverless(src, paths):
    resources = terraform_resources(src, paths)
    path, _, function = one((r for r in resources if r[1] == "aws_lambda_function"),
                            "Terraform Lambda function in " + ", ".join(map(str, paths)))
    handler, line = function.get("handler", ("", 0))
    match = re.fullmatch(r'"(\w+(?:\.\w+)*)\.(\w+)"', handler)
    if not match or not function.get("runtime", ("",))[0].startswith('"python'):
        raise Unsupported(f"Identify a literal Python Lambda handler in {path}.")
    suffix = Path(*match[1].split(".")).with_suffix(".py")
    py = one((p for p in src.files if p.parts[-len(suffix.parts):] == suffix.parts),
             f"source file for {handler} ({suffix})")
    tree = src.python(py)
    fn = one((f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == match[2]),
             f"handler {handler} in {py}")
    src.workload = src.cite(py, fn.lineno)
    evidence = [src.cite(path, line), src.workload]
    rows = []
    src.notes.append("Measure mean Lambda duration in ms per invocation. Timeout and memory do not establish duration.")
    value, n = function.get("reserved_concurrent_executions", ("", 0))
    if re.fullmatch(r"[1-9]\d*", value):
        rows.append(configured("Lambda reserved concurrency", src.number(path, n, "reserved_concurrent_executions", value),
                               evidence + [src.cite(path, n)], unit="concurrent invocations"))
    else:
        src.notes.append(f"Omitted Lambda ceiling. Confirm positive reserved_concurrent_executions in {path}.")
    src.reviewed.add(path)
    calls = [c for c in ast.walk(fn) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
             and c.func.attr == "put_item" and isinstance(c.func.value, ast.Name)]
    if len(calls) != 1:
        src.notes.append(f"Omitted write capacity. Identify one put_item target in {py}.")
        return rows
    call = calls[0]
    name = call.func.value.id
    bindings = [a for a in tree.body if isinstance(a, ast.Assign) and
                [ast.unparse(t) for t in a.targets] == [name]]
    binding = bindings[0] if len(bindings) == 1 else None
    table = binding and re.fullmatch(r"boto3\.resource\('dynamodb'\)\.Table\('([\w.-]+)'\)", ast.unparse(binding.value))
    if not table or not any(ast.unparse(node) == "import boto3" for node in tree.body) or any(
            isinstance(a, ast.Name) and a.id == name and isinstance(a.ctx, ast.Store) or
            isinstance(a, ast.arg) and a.arg == name for a in ast.walk(fn)):
        src.notes.append(f"Omitted write capacity. Resolve {name} at {py}:{call.lineno}.")
        return rows
    matches = [(p, fields) for p, kind, fields in resources if kind == "aws_dynamodb_table"
               and p.parent == path.parent and fields.get("name", ("",))[0] == f'"{table[1]}"']
    src.notes.append("Read capacity excluded from put_item. Measure item sizes and consumed write units per invocation.")
    if len(matches) != 1:
        src.notes.append(f"Omitted write capacity. Match {table[1]} to one table in the Lambda module {path.parent}.")
        return rows
    tf, fields = matches[0]
    write, n = fields.get("write_capacity", ("", 0))
    if fields.get("billing_mode", ("",))[0] != '"PROVISIONED"' or not re.fullmatch(r"[1-9]\d*", write):
        src.notes.append(f"Omitted DynamoDB ceiling. Confirm provisioned write_capacity in {tf}.")
        return rows
    rows.append(configured("DynamoDB provisioned writes", src.number(tf, n, "write_capacity", write),
                           evidence + [src.cite(py, binding.lineno), src.cite(py, call.lineno),
                                       src.cite(tf, fields["name"][1]), src.cite(tf, fields["billing_mode"][1]),
                                       src.cite(tf, n)], kind="throughput", unit="WCU/s"))
    src.reviewed.add(tf)
    return rows


def infer(src, target, *, worker_checks=True, selection=None, choose=None):
    compose = sorted(p for p in src.files if re.fullmatch(r"(docker-)?compose(\..+)?\.ya?ml", p.name))
    terraform = sorted(p for p in src.files if p.suffix == ".tf")
    try:
        if compose and terraform or len(compose) > 1:
            raise Unsupported("Resolve competing deployments or overrides in " + ", ".join(map(str, compose + terraform)))
        if compose:
            rows = postgres(src, compose[0], selection or {}, choose)
            if src.selection:
                src.notes.append("Selected workload only. Verify the peak and other callers before sizing the service.")
        elif selection:
            raise Unsupported("--service and --route require a Compose deployment.")
        elif terraform:
            rows = serverless(src, terraform)
        else:
            raise Unsupported("No Compose Gunicorn service or Terraform Lambda handler identified.")
    except Unsupported as exc:
        src.unresolved(str(exc))
        rows = []
    if not src.workload:
        src.unresolved("Point --repo at one deployment with its Dockerfile, Compose and Flask sources "
                       "or Terraform module and Python handler.")
        return None
    unit = "rps" if compose else "invocations/s"
    if worker_checks and compose and rows and "hold_ms" in rows[0]:
        # Keep the worker distinct from the checkout pool. Other components
        # still cite the engine and its settings. No dispatch data by default.
        worker = rows[0]
        worker["worker_dispatch"] = None
        worker["evidence"] = [e for e in worker["evidence"] if "pool_size" not in e["quote"]]
        worker["limit_source"] = "Configured in " + worker["evidence"][0]["cite"]
    return {**({"selection": src.selection} if src.selection else {}),
            "name": src.workload["cite"], "standalone": True, "target": f"{target}x", "scenarios": [target],
            "baseline": {"status": "unknown", "load": None, "load_unit": unit, "load_kind": "rate",
                         "rate_basis": "second"}, "workload_evidence": src.workload,
            "components": [r for r in rows if "hold_ms" in r or "cpu_ms" in r],
            "unmodeled_limits": [r for r in rows if "hold_ms" not in r and "cpu_ms" not in r],
            "unresolved_inputs": src.notes + src.pending}


def apply_dispatch(worker, receipt, workload, target):
    """The observation is scoped to one deployment, handler and traffic level."""
    if not worker or worker["limit"] != worker["limit_factors"][0] or not target:
        raise ValueError("--worker-sample needs one sync replica with a positive peak in requests/s.")
    sample = capacity_calc.worker_sample(receipt)
    if not sample or sample.get("workload") != workload or not check_artifacts.dated_window(sample.get("window")):
        raise ValueError(f"Identify this handler with workload {workload} and a dated window "
                         "such as 2026-11-01T12:00:00Z/PT5M in the dispatch observation.")
    if sample["workers"] != worker["limit"] or not math.isclose(sample["rps"], target):
        raise ValueError(f"Use a dispatch observation for {worker['limit']} workers at {target:g} requests/s.")
    worker.update(worker_dispatch=receipt, hold_ms=sample["mean_worker_ms"], basis="measured")
    worker.pop("ranges")


def check_source(repo, out, model):
    """Replay source links, including quantities that do not enter capacity.json."""
    src = Sources(repo, out)
    guided = model.get("standalone_version") == 2
    if "cpu_observation" in model and (not guided or not model.get("standalone") or "route_import" in model):
        return ["CPU observation replay requires a standalone service model with a configured quota"]
    if "route_import" in model:
        if "selection" in model:
            return ["Measured routes require --pool instead of a source selection"]
        import observations
        return observations.replay_routes(src, model)
    # Runs saved before guided analysis used the full engine quote on workers.
    selection = model.get("selection", {})
    if (not isinstance(selection, dict) or set(selection) - {"service", "route"}
            or any(not isinstance(v, str) or not v.strip() for v in selection.values())
            or "selection" in model and (not selection or not guided)):
        return ["Invalid standalone service or route selection"]
    expected = infer(src, 1, worker_checks=guided, selection=selection)
    if src.pending or not expected:
        return [f"Standalone source review pending. {message}" for message in src.pending]
    failures = []
    if "cpu_observation" in model and (model.get("name") != expected["name"] or not expected["components"]):
        failures.append("CPU observation must match the current handler and configured service")
    for key in ("workload_evidence", "unmodeled_limits", "selection"):
        if model.get(key) != expected.get(key):
            failures.append(f"model.json {key} differs from the current standalone source analysis")
    fields = ("name", "type", "limit", "limit_factors", "checkout_pool", "caller_bound", "evidence")
    if guided and expected["components"]:
        fields += ("hold_ms", "basis", "ranges", "worker_dispatch", "per_request", "service", "instances",
                   "cpu_ms", "cpu_source", "background_vcpu", "background_cpu_ms", "quota_status")
        if "cpu_observation" in model:
            import observations
            try:
                receipt = observations.apply_cpu(src, expected, model["cpu_observation"]["source"])
                if receipt != model["cpu_observation"]:
                    failures.append("CPU observation differs from replay of the original windows")
            except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
                failures.append(f"Cannot replay CPU observation: {exc}")
        try:
            receipt = model["components"][0].get("worker_dispatch")
            if receipt is not None:
                target = model["baseline"]["load"] * int(model["target"][:-1])
                apply_dispatch(expected["components"][0], receipt, expected["name"], target)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            failures.append(f"Cannot replay worker dispatch evidence: {exc}")

    def configured_values(document):
        return [{k: c.get(k) for k in fields} for c in document.get("components") or [] if isinstance(c, dict)]

    if configured_values(expected) != configured_values(model):
        failures.append("model.json configured limits, caller bounds or evidence differ from the current deployment")
    return failures
