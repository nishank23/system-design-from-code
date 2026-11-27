#!/usr/bin/env python3
"""List the lines in a repository that look like capacity settings.

Usage:
  scan_repo.py SOURCE_ROOT [--out OUTPUT_DIR] [--kind KIND ...] [--bootstrap]

Walks SOURCE_ROOT with the same exclusions as check_artifacts.py and prints JSON:
{"root", "files_scanned", "counts": {kind: n}, "candidates": [...]}. Each candidate has
"path", "line", "quote" (the line as written, without surrounding spaces), "setting" (the
name matched), "value" (the number, or the expression that supplies it) and "kind":
pool, workers, concurrency, timeout, instance_size (a host, node or database size name), instances, memory,
cpu, queue, rate_limit or storage.

It reads names, not meaning: a candidate is a place to look, not a finding. Read the code
around each one, follow overrides to the effective value, and cite the lines yourself.
A setting it has no name for is not listed, so an empty kind does not mean no limit.
With --bootstrap (needs --out) it also writes starter files under OUTPUT_DIR: run.json with no
stages, deployment.json unverified with unknown spend, and infra-coverage.json listing every
infrastructure file check_artifacts.py discovers as unread (test-and-lint CI as ci-non-deploy)
and every external reference as unresolved. An existing file is kept, never overwritten.
The JSON also has "outbound_calls": each awaited call to another service (fetch, axios, requests, httpx,
Net::HTTP, Go's http.Client and http.Get) with "path", "line", "quote", "client", the enclosing "function",
and "timeout": the call's own timeout, or else the enclosing function's or the file's request timeout
({"ms", "source": own | enclosing | request, "cite", "quote"}), or null when none is found.
--kind outbound lists only those calls.
--brief prints one line per candidate line instead: request-path lines (code, the files that start its
processes, outbound calls) first, then other configuration, then storage, at most BRIEF_LINES of them.
Exit 0, or 2 when SOURCE_ROOT is not a directory or --bootstrap has no --out. Standard library only.
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_artifacts  # noqa: E402

# Source and configuration files: Python, Ruby, Node, Go, JVM and other code; YAML, TOML, JSON, INI and
# properties; Terraform; shell. Files named below (Dockerfile, Procfile, env samples, systemd units) count too.
SUFFIXES = {".py", ".rb", ".erb", ".js", ".cjs", ".mjs", ".ts", ".tsx", ".jsx", ".go", ".java", ".kt", ".scala",
            ".groovy", ".gradle", ".cs", ".php", ".ex", ".exs", ".rs", ".yml", ".yaml", ".toml", ".json", ".ini",
            ".cfg", ".conf", ".properties", ".xml", ".tf", ".tfvars", ".hcl", ".service", ".sh", ".tpl"}
NAMES = {"dockerfile", "procfile", "makefile"}
LOCKS = {"package-lock.json", "npm-shrinkwrap.json", "composer.lock"}  # generated, and full of version numbers
MAX_BYTES = 2_000_000
MAX_LINE = 400  # a longer line is minified or generated

# First match wins, tested on the name in snake_case: maxInstances, max-instances and MAX_INSTANCES are all
# max_instances. timeout comes first so pool_timeout is a timeout; workers before pool for thread pools.
KINDS = (
    ("timeout", r"timeout|keepalive|time_limit|deadline|max_duration"),
    # The size of a host, node or managed database: its documented limits follow from it (see limits.md).
    ("instance_size", r"instance_class$|node_type$|machine_type$|instance_type$|vm_size$|sku_name$|^tier$"),
    ("workers", r"(?:^|_)workers?(?:_processes|_connections|_count|_num)?$|(?:^|_)processes$|(?:^|_)threads?$"
                r"|thread_count|threads_(?:max|min)|(?:thread|core)_pool_size|web_concurrency|gomaxprocs"
                r"|uv_threadpool_size|num_workers|max_children$|^numprocs$"),
    ("pool", r"(?:^|_)pool(?:_size|_max|_min)?$|max_overflow|connection_limit|max(?:imum)?_pool_size"
             r"|min(?:imum)?_idle|max_(?:open|idle)_conn(?:ection)?s|max_conn(?:ection)?s|max_client_conn"
             r"|default_pool_size|(?:^|_)db_pool(?:_|$)|maxclients$"),
    ("instances", r"(?:min|max)(?:imum)?_instances?(?:_count)?$|(?:min|max)_replicas|(?:^|_)replicas$"
                  r"|replica_count|(?:min|max|desired)_capacity|desired_count|(?:^|_)(?:min|max)_size$"
                  r"|^instances$|instance_count|num_instances|min_machines_running|(?:min|max)_scale"),
    ("concurrency", r"concurren|parallelism|prefetch|max_in_flight|(?:hard|soft)_limit$"),
    ("memory", r"memory|(?:^|_)mem_(?:limit|reservation)|max_old_space_size|shm_size|maxmemory"),
    ("cpu", r"(?:^|_)v?cpus?(?:_|$)"),
    ("rate_limit", r"rate_?limit|throttl|limit_req|limit_conn|(?:requests?|calls)_per_(?:second|minute|hour|day)"
                   r"|(?:^|_)(?:rps|qps|rpm|tpm)(?:_|$)|(?:^|_)burst(?:_|$)|(?:read|write)_capacity|(?:^|_)quota"),
    ("queue", r"backlog|queue_(?:size|capacity|length|depth|limit)|max_queue|somaxconn|nofile|max_requests"
              r"|batch_size"),
    ("storage", r"allocated_storage|(?:^|_)storage(?:_gb|_size|_mb)?$|volume_size|disk_size|size_gb"
                r"|client_max_body_size|(?:^|_)iops$|limit_fsize"),
)
KINDS = tuple((kind, re.compile(pattern)) for kind, pattern in KINDS)
KIND_NAMES = tuple(kind for kind, _ in KINDS)

# A name: letters, digits and underscores, with dotted or hyphenated parts (server.tomcat.threads.max,
# maximum-pool-size, db.SetMaxOpenConns, process.env.WEB_CONCURRENCY).
NAME = re.compile(r"[A-Za-z_]\w*(?:[.-][A-Za-z_]\w*)*")
# What may stand between a name and its value: closing quote, then = : => := ( , || ?? or a space, then an
# opening quote or bracket.
SEPARATOR = re.compile(r"""["']?\s*(?:=>|:=|\|\||\?\?|[=:(,]|\s)\s*["'(\[{]*\s*""")
NUMBER = re.compile(r"-?\d[\d_]*(?:\.\d+)?(?:%|[A-Za-z]{1,7}\b)?")
# A value that is supplied from elsewhere: an environment variable, a Terraform or Helm reference.
REFERENCE = re.compile(r"ENV\b|environ|[Gg]etenv|process\.env|\$\{|\$[A-Z_]{2,}|\bvar\.|\blocal\.|\{\{|<%=")
# A size name such as db.t4g.micro, n2-standard-4, Standard_D2s_v3 or db-custom-2-7680: it holds a digit.
SIZE = re.compile(r"[A-Za-z][\w.\-]*\d[\w.\-]*")
JVM_HEAP = re.compile(r"-(Xm[xs])(\d+[kKmMgG]?)\b")
# node-postgres sizes its pool with a bare `max`, a name too common to match anywhere else.
PG_POOL_MAX = re.compile(r"\bnew\s+(?:pg\.)?Pool\s*\(\s*\{[^}]*?\bmax\s*:\s*(\d+)")
COMMENT = re.compile(r"\s*(?:#|//|/\*|\*|;|<!--)")


def snake(name):
    """maxInstances, max-instances and server.max.instances all become max_instances-style names."""
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name)
    return re.sub(r"[.\-]+", "_", name).lower()


def kind_of(name):
    key = snake(name)
    return next((kind for kind, pattern in KINDS if pattern.search(key)), None)


def value_after(line, end, kind=None):
    """The value that follows a name ending at `end`: a number with its unit (a size name for instance_size),
    or the expression that supplies it when that is a reference; None when the name is not given a value here."""
    gap = SEPARATOR.match(line, end)
    if not gap or gap.end() == end:
        return None
    number = (SIZE if kind == "instance_size" else NUMBER).match(line, gap.end())
    if number:
        return number.group(0).strip()
    rest = line[gap.end():].strip().rstrip(",;")
    # An object being constructed (`pool = new Pool({...})`) is not the setting's value, even if it reads one.
    return rest[:120] if rest and REFERENCE.search(rest) and not re.match(r"new\b", rest) else None


def line_candidates(line):
    """(setting, value, kind) for each capacity setting one line gives a value to."""
    found, seen = [], set()
    for match in JVM_HEAP.finditer(line):  # -Xmx512m: the value is part of the flag
        found.append((match.group(1), match.group(2), "memory"))
    for match in PG_POOL_MAX.finditer(line):
        found.append(("max", match.group(1), "pool"))
    for match in NAME.finditer(line):
        name = match.group(0)
        kind = kind_of(name)
        if kind is None or name in seen or re.search(r"\bnew\s+$", line[:match.start()]):  # a class, not a setting
            continue
        value = value_after(line, match.end(), kind)
        if value is not None:
            seen.add(name)
            found.append((name, value, kind))
    return found


# Awaited calls to another service, per language: (client, pattern). JavaScript counts a call that is awaited or
# returned to an awaiting caller; Python, Ruby and Go calls block until they return.
OUTBOUND = {
    "js": (("fetch", r"(?<![\w.$])fetch\s*\("),
           ("axios", r"(?<![\w.$])axios(?:\.(?:get|post|put|patch|delete|head|request))?\s*\(")),
    "py": (("requests", r"(?<![\w.])requests\.(?:get|post|put|patch|delete|head|request)\s*\("),
           ("httpx", r"(?<![\w.])httpx\.(?:get|post|put|patch|delete|head|request|stream|(?:Async)?Client)\s*\(")),
    "rb": (("Net::HTTP", r"\bNet::HTTP\.(?:get|get_response|post|post_form|start|new)\b"),),
    "go": (("http.Client", r"\bhttp\.(?:Get|Post|PostForm|Head)\s*\(|&?\bhttp\.Client\s*\{"),),
}
OUTBOUND = {lang: tuple((client, re.compile(pattern)) for client, pattern in calls) for lang, calls in OUTBOUND.items()}
LANGUAGES = {".js": "js", ".cjs": "js", ".mjs": "js", ".ts": "js", ".tsx": "js", ".jsx": "js", ".py": "py",
             ".rb": "rb", ".go": "go"}
AWAITED = re.compile(r"\b(?:await|return|yield)\b")
# A timeout given in the call's own arguments, with the unit its client reads it in.
OWN_TIMEOUT = {
    "js": ((re.compile(r"AbortSignal\.timeout\(\s*(\d[\d_]*(?:\.\d+)?)\s*\)"), 1),
           (re.compile(r"\btimeout\s*:\s*(\d[\d_]*(?:\.\d+)?)"), 1)),
    "py": ((re.compile(r"\btimeout\s*=\s*(?:httpx\.Timeout\(\s*)?\(?\s*(\d+(?:\.\d+)?)(?:\s*,\s*(\d+(?:\.\d+)?))?"),
            1000),),
    "rb": ((re.compile(r"\b(?:read|open)_timeout\s*(?::|=)\s*(\d+(?:\.\d+)?)"), 1000),),
    "go": ((re.compile(r"\bTimeout\s*:\s*(\d+)\s*\*\s*time\.(Millisecond|Second|Minute)"), None),),
}
GO_UNITS = {"Millisecond": 1, "Second": 1000, "Minute": 60_000}
FUNCTION = {
    "js": re.compile(r"\bfunction\s*\*?\s*([A-Za-z_$][\w$]*)\s*\(|\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*"
                     r"(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)|^\s*(?:async\s+)?"
                     r"([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{"),
    "py": re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)"),
    "rb": re.compile(r"^\s*def\s+(?:self\.)?([A-Za-z_]\w*[?!]?)"),
    "go": re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\("),
}
KEYWORDS = {"if", "for", "while", "switch", "catch", "function", "return"}
MAX_CALL_LINES = 20  # how far a call's arguments are read for its own timeout


def call_text(lines, start, column):
    """The call from `column` on line `start` (0-based) to its closing bracket, at most MAX_CALL_LINES lines."""
    depth, text = 0, []
    for number in range(start, min(start + MAX_CALL_LINES, len(lines))):
        line = lines[number][column:] if number == start else lines[number]
        for index, ch in enumerate(line):
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
                if depth <= 0:
                    text.append(line[:index + 1])
                    return "\n".join(text), number
        text.append(line)
        if depth == 0 and number == start and not re.search(r"[(\[{]", line):
            return "\n".join(text), number  # Ruby: Net::HTTP.get url, no brackets
    return "\n".join(text), min(start + MAX_CALL_LINES, len(lines)) - 1


def own_timeout(lang, text):
    """The timeout in ms a call's own arguments give, or None."""
    for pattern, factor in OWN_TIMEOUT[lang]:
        match = pattern.search(text)
        if not match:
            continue
        if factor is None:
            return float(match.group(1)) * GO_UNITS[match.group(2)]
        values = [float(v.replace("_", "")) for v in match.groups() if v]
        return max(values) * factor  # requests' (connect, read) tuple: the longer one bounds the wait
    return None


def setting_ms(setting, value, lang):
    """A timeout setting's value in ms: its own unit suffix, else its name's (timeoutSeconds), else the language's
    (JavaScript clients read ms; Python, Ruby, Go settings and configuration files read seconds)."""
    match = re.fullmatch(r"(\d[\d_]*(?:\.\d+)?)\s*(ms|s|sec|secs|seconds?|m|min|minutes?)?", str(value).strip())
    if not match:
        return None
    number, unit = float(match.group(1).replace("_", "")), match.group(2)
    name = snake(setting)
    if unit is None:
        unit = ("ms" if re.search(r"(?:^|_)(?:ms|millis(?:econds)?)(?:_|$)", name) else
                "s" if re.search(r"(?:^|_)(?:s|secs?|seconds?)(?:_|$)", name) else
                "m" if re.search(r"(?:^|_)(?:mins?|minutes?)(?:_|$)", name) else
                "ms" if lang == "js" else "s")
    return number * {"ms": 1, "m": 60_000, "min": 60_000}.get(unit, 60_000 if unit.startswith("minute") else 1000)


def enclosing_function(lang, lines, index):
    """The name of the function a call on line `index` (0-based) sits in: the nearest definition above it."""
    indent = len(lines[index]) - len(lines[index].lstrip())
    for line in reversed(lines[:index]):
        match = FUNCTION[lang].search(line)
        if not match:
            continue
        name = next((g for g in match.groups() if g), None)
        if name in KEYWORDS:
            continue
        if lang in ("py", "rb") and len(line) - len(line.lstrip()) >= indent:
            continue
        return name
    return None


def outbound_calls(repo, out=None, timeouts=None):
    """Awaited outbound calls under repo, each with the timeout that bounds how long it can hold its request.

    The bound is the call's own timeout; without one, the request timeout of the function or handler in the same
    file (the nearest timeout setting above the call, else below it); without that, the file's or the
    repository's request timeout. `timeouts` is the scan's timeout candidates, when the caller has them."""
    repo = Path(repo).resolve()
    out = Path(out).resolve() if out else repo / ".scale-plan"
    if timeouts is None:
        timeouts = scan(repo, out, ["timeout"])["candidates"]
    calls, spans = [], set()
    for path, rel in check_artifacts.walk_repo(repo, out):
        lang = LANGUAGES.get(rel.suffix.lower())
        if not lang or not wanted(rel) or path.stat().st_size >= MAX_BYTES:
            continue
        lines = path.read_text(errors="replace").splitlines()
        for index, line in enumerate(lines):
            if len(line) > MAX_LINE or COMMENT.match(line):
                continue
            for client, pattern in OUTBOUND[lang]:
                match = pattern.search(line)
                if not match or (lang == "js" and not AWAITED.search(line[:match.start()])):
                    continue
                text, last = call_text(lines, index, match.start())
                spans |= {(rel.as_posix(), n + 1) for n in range(index, last + 1)}
                own = own_timeout(lang, text)
                calls.append({"path": rel.as_posix(), "line": index + 1, "quote": line.strip(), "client": client,
                              "function": enclosing_function(lang, lines, index), "lang": lang,
                              "timeout": None if own is None else {
                                  "ms": own, "source": "own", "cite": f"{rel.as_posix()}:{index + 1}-{last + 1}"
                                  if last > index else f"{rel.as_posix()}:{index + 1}", "quote": line.strip()}})
                break
    # A request timeout: a timeout setting that is not a call's own argument and has a number.
    requests = [t for t in timeouts if (t["path"], t["line"]) not in spans]
    for call in calls:
        lang = call.pop("lang")
        if call["timeout"] is not None:
            continue
        same = [t for t in requests if t["path"] == call["path"]]
        above = [t for t in same if t["line"] < call["line"]]
        below = [t for t in same if t["line"] > call["line"]]
        for source, options in (("enclosing", above[::-1] + below), ("request", requests)):
            found = next(((t, ms) for t in options for ms in [setting_ms(t["setting"], t["value"],
                          LANGUAGES.get(Path(t["path"]).suffix.lower(), "config"))] if ms), None)
            if found:
                t, ms = found
                call["timeout"] = {"ms": ms, "source": source, "cite": f"{t['path']}:{t['line']}", "quote": t["quote"]}
                break
    return calls


def wanted(rel):
    name = rel.name.lower()
    if name in LOCKS or name.endswith((".min.js", ".lock", ".sum", ".map")):
        return False
    return (rel.suffix.lower() in SUFFIXES or name in NAMES or name.startswith("dockerfile.")
            or bool(check_artifacts.ENV_SAMPLE.fullmatch(name)))


def scan(repo, out=None, kinds=None, outbound=False):
    """Candidates under repo, in path and line order. `out` is the output directory to leave out. With
    `outbound`, the result also lists the awaited outbound calls (see outbound_calls)."""
    repo = Path(repo).resolve()
    out = Path(out).resolve() if out else repo / ".scale-plan"
    candidates, scanned = [], 0
    for path, rel in check_artifacts.walk_repo(repo, out):
        if not wanted(rel) or path.stat().st_size >= MAX_BYTES:
            continue
        data = path.read_bytes()
        if b"\0" in data[:4096]:
            continue
        scanned += 1
        sample = bool(check_artifacts.ENV_SAMPLE.fullmatch(rel.name.lower()))
        for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
            # A commented-out line sets nothing, except in an env sample, where it documents a default.
            if len(line) > MAX_LINE or (COMMENT.match(line) and not sample):
                continue
            for setting, value, kind in line_candidates(line):
                if not kinds or kind in kinds:
                    candidates.append({"path": rel.as_posix(), "line": number, "quote": line.strip(),
                                       "setting": setting, "value": value, "kind": kind})
    counts = {kind: sum(c["kind"] == kind for c in candidates) for kind in KIND_NAMES}
    extra = {}
    if outbound:
        timeouts = [c for c in candidates if c["kind"] == "timeout"] if not kinds or "timeout" in kinds else None
        extra["outbound_calls"] = outbound_calls(repo, out, timeouts)
    return {"root": str(repo), "files_scanned": scanned, "counts": {k: n for k, n in counts.items() if n},
            "candidates": candidates, **extra,
            "note": "Candidates only: read the code around each, follow overrides, and cite the lines yourself. "
                    "A setting with an unlisted name is not here."}


def bootstrap(repo, out):
    """Write the starter files a run fills in, under out, and return {"written": [...], "kept": [...]}:
    run.json with no stages; deployment.json unverified with unknown spend; infra-coverage.json listing every
    infrastructure file check_artifacts.py discovers as unread (CI that only tests or lints as ci-non-deploy)
    and every external reference as unresolved. A file that already exists is kept, never overwritten."""
    repo, out = Path(repo).resolve(), Path(out).resolve()
    files, refs = check_artifacts.discover_infra(repo, out)
    ci_only = set(check_artifacts.ci_non_deploy(repo, files))
    starters = {
        "run.json": {"stages": []},
        "deployment.json": {"configured": [], "verified": {"status": "unverified", "evidence": []},
                            "current_monthly_spend_usd": None, "spend_status": "unknown", "spend_source": ""},
        "infra-coverage.json": {
            "files": [{"path": rel, "read_status": "unread",
                       "classification": "ci-non-deploy" if rel in ci_only else "unresolved"} for rel in files],
            "unresolved": [{"reference": ref, "affects": None} for ref in refs],
            "status": "partial"},
    }
    out.mkdir(parents=True, exist_ok=True)
    done = {"written": [], "kept": []}
    for name, data in starters.items():
        path = out / name
        if path.exists():
            done["kept"].append(name)
            continue
        path.write_text(json.dumps(data, indent=1) + "\n")
        done["written"].append(name)
    return done


# Kinds a card's model has no component for: --brief leaves them out unless --kind asks for them.
UNMODELLED = ("timeout",)
BRIEF_LINES = 40  # --brief prints at most this many candidate lines, request path first
# Files that run or configure the request path: application code and the files that start its processes.
LAUNCHERS = re.compile(r"dockerfile(?:\..*)?|procfile|(?:docker-)?compose(?:\.[\w-]+)?\.ya?ml|.*\.(?:service|erb|jsx|tsx)",
                       re.I)


def brief_tier(path, kinds):
    """0 for a line on the request path (code, or a file that starts its processes), 1 for other configuration,
    2 for a line whose only settings are storage: data growth, not requests."""
    if set(kinds) == {"storage"}:
        return 2
    name = Path(path)
    return 0 if name.suffix.lower() in check_artifacts.CODE_SUFFIXES or LAUNCHERS.fullmatch(name.name) else 1


def brief(result, kinds=None):
    """The scan as one line per candidate line, `path:line setting=value, ... | quote`, without the kinds the
    model has no component for (unless asked by --kind): request-path lines first (see brief_tier), then other
    configuration, then storage, each in path and line order; at most BRIEF_LINES, then one summary line."""
    rows, skipped = {}, 0
    for c in result["candidates"]:
        if c["kind"] in UNMODELLED and not (kinds and c["kind"] in kinds):
            skipped += 1
            continue
        row = rows.setdefault((c["path"], c["line"]), {"quote": c["quote"].strip(), "settings": [], "kinds": []})
        row["kinds"].append(c["kind"])
        if f"{c['setting']}={c['value']}" not in row["settings"]:
            row["settings"].append(f"{c['setting']}={c['value']}")
    ranked = [(brief_tier(path, row["kinds"]), path, line, f"{path}:{line} {', '.join(row['settings'])} | {row['quote']}")
              for (path, line), row in rows.items()]
    for call in result.get("outbound_calls", []):  # an awaited call holds its caller: always the request path
        bound = call["timeout"]
        limit = (f"timeout {bound['ms']:g} ms ({bound['source']}, {bound['cite']})" if bound else
                 "no timeout found")
        ranked.append((0, call["path"], call["line"], f"{call['path']}:{call['line']} outbound {call['client']} in "
                       f"{call['function'] or '?'}, {limit} | {call['quote']}"))
    ranked.sort(key=lambda r: r[:3])
    lines = [text for *_, text in ranked[:BRIEF_LINES]]
    tail = f"{result['files_scanned']} files scanned; candidates only: read the code around each and cite it yourself"
    if len(ranked) > BRIEF_LINES:
        tail += (f"; {len(ranked) - BRIEF_LINES} lower-ranked lines left out (configuration away from the request "
                 "path; run without --brief, or with --kind, to list them)")
    if skipped:
        tail += f"; {skipped} timeout lines left out (--kind timeout lists them)"
    if "bootstrap" in result:
        tail += f"; wrote {', '.join(result['bootstrap']['written']) or 'nothing'}"
        if result["bootstrap"]["kept"]:
            tail += f", kept {', '.join(result['bootstrap']['kept'])}"
    return "\n".join(lines + [tail + "."])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("repo")
    ap.add_argument("--out", help="output directory to leave out of the scan (default: <repo>/.scale-plan)")
    ap.add_argument("--kind", action="append", choices=KIND_NAMES + ("outbound",),
                    help="only this kind; repeat for several (outbound: awaited calls to other services)")
    ap.add_argument("--bootstrap", action="store_true",
                    help="also write starter run.json, deployment.json and infra-coverage.json under --out")
    ap.add_argument("--brief", action="store_true",
                    help="one line per candidate line instead of JSON, request path first, at most "
                         f"{BRIEF_LINES}; without timeouts unless --kind asks")
    args = ap.parse_args(argv)
    if not Path(args.repo).is_dir():
        print(f"error: {args.repo} is not a directory", file=sys.stderr)
        return 2
    if args.bootstrap and not args.out:
        print("error: --bootstrap needs --out <out>", file=sys.stderr)
        return 2
    kinds = [k for k in args.kind or [] if k != "outbound"]
    only_outbound = bool(args.kind) and not kinds
    result = scan(args.repo, args.out, ["timeout"] if only_outbound else kinds or None,
                  outbound=not args.kind or "outbound" in args.kind)
    if only_outbound:
        result.update(candidates=[], counts={})
    if args.bootstrap:
        result["bootstrap"] = bootstrap(args.repo, args.out)
    print(brief(result, args.kind) if args.brief else json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
