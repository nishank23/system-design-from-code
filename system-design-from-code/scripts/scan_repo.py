#!/usr/bin/env python3
"""List the lines in a repository that look like capacity settings.

Usage:
  scan_repo.py SOURCE_ROOT [--out OUTPUT_DIR] [--kind KIND ...] [--bootstrap]

Walks SOURCE_ROOT with the same exclusions as check_artifacts.py and prints JSON:
{"root", "files_scanned", "counts": {kind: n}, "candidates": [...]}. Each candidate has
"path", "line", "quote" (the line as written, without surrounding spaces), "setting" (the
name matched), "value" (the number, or the expression that supplies it) and "kind":
pool, workers, concurrency, timeout, instances, memory, cpu, queue, rate_limit or storage.

It reads names, not meaning: a candidate is a place to look, not a finding. Read the code
around each one, follow overrides to the effective value, and cite the lines yourself.
A setting it has no name for is not listed, so an empty kind does not mean no limit.
With --bootstrap (needs --out) it also writes starter files under OUTPUT_DIR: run.json with no
stages, deployment.json unverified with unknown spend, and infra-coverage.json listing every
infrastructure file check_artifacts.py discovers as unread (test-and-lint CI as ci-non-deploy)
and every external reference as unresolved. An existing file is kept, never overwritten.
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
    ("timeout", r"timeout|keepalive|time_limit|deadline"),
    ("workers", r"(?:^|_)workers?(?:_processes|_connections|_count|_num)?$|(?:^|_)processes$|(?:^|_)threads?$"
                r"|thread_count|threads_(?:max|min)|(?:thread|core)_pool_size|web_concurrency|gomaxprocs"
                r"|uv_threadpool_size|num_workers"),
    ("pool", r"(?:^|_)pool(?:_size|_max|_min)?$|max_overflow|connection_limit|max(?:imum)?_pool_size"
             r"|min(?:imum)?_idle|max_(?:open|idle)_conn(?:ection)?s|max_conn(?:ection)?s|max_client_conn"
             r"|default_pool_size|(?:^|_)db_pool(?:_|$)"),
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
JVM_HEAP = re.compile(r"-(Xm[xs])(\d+[kKmMgG]?)\b")
COMMENT = re.compile(r"\s*(?:#|//|/\*|\*|;|<!--)")


def snake(name):
    """maxInstances, max-instances and server.max.instances all become max_instances-style names."""
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name)
    return re.sub(r"[.\-]+", "_", name).lower()


def kind_of(name):
    key = snake(name)
    return next((kind for kind, pattern in KINDS if pattern.search(key)), None)


def value_after(line, end):
    """The value that follows a name ending at `end`: a number with its unit, or the expression that
    supplies it when that is a reference; None when the name is not being given a value here."""
    gap = SEPARATOR.match(line, end)
    if not gap or gap.end() == end:
        return None
    number = NUMBER.match(line, gap.end())
    if number:
        return number.group(0).strip()
    rest = line[gap.end():].strip().rstrip(",;")
    return rest[:120] if rest and REFERENCE.search(rest) else None


def line_candidates(line):
    """(setting, value, kind) for each capacity setting one line gives a value to."""
    found, seen = [], set()
    for match in JVM_HEAP.finditer(line):  # -Xmx512m: the value is part of the flag
        found.append((match.group(1), match.group(2), "memory"))
    for match in NAME.finditer(line):
        name = match.group(0)
        kind = kind_of(name)
        if kind is None or name in seen:
            continue
        value = value_after(line, match.end())
        if value is not None:
            seen.add(name)
            found.append((name, value, kind))
    return found


def wanted(rel):
    name = rel.name.lower()
    if name in LOCKS or name.endswith((".min.js", ".lock", ".sum", ".map")):
        return False
    return (rel.suffix.lower() in SUFFIXES or name in NAMES or name.startswith("dockerfile.")
            or bool(check_artifacts.ENV_SAMPLE.fullmatch(name)))


def scan(repo, out=None, kinds=None):
    """Candidates under repo, in path and line order. `out` is the output directory to leave out."""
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
    return {"root": str(repo), "files_scanned": scanned, "counts": {k: n for k, n in counts.items() if n},
            "candidates": candidates,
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


def brief(result, kinds=None):
    """The scan as one line per candidate line, `path:line setting=value, ... | quote`, without the kinds the
    model has no component for (unless asked by --kind), then one summary line."""
    rows, skipped = {}, 0
    for c in result["candidates"]:
        if c["kind"] in UNMODELLED and not (kinds and c["kind"] in kinds):
            skipped += 1
            continue
        row = rows.setdefault((c["path"], c["line"]), {"quote": c["quote"].strip(), "settings": []})
        if f"{c['setting']}={c['value']}" not in row["settings"]:
            row["settings"].append(f"{c['setting']}={c['value']}")
    lines = [f"{path}:{line} {', '.join(row['settings'])} | {row['quote']}" for (path, line), row in rows.items()]
    tail = f"{result['files_scanned']} files scanned; candidates only: read the code around each and cite it yourself"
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
    ap.add_argument("--kind", action="append", choices=KIND_NAMES, help="only this kind; repeat for several")
    ap.add_argument("--bootstrap", action="store_true",
                    help="also write starter run.json, deployment.json and infra-coverage.json under --out")
    ap.add_argument("--brief", action="store_true",
                    help="one line per candidate line instead of JSON, without timeouts unless --kind asks")
    args = ap.parse_args(argv)
    if not Path(args.repo).is_dir():
        print(f"error: {args.repo} is not a directory", file=sys.stderr)
        return 2
    if args.bootstrap and not args.out:
        print("error: --bootstrap needs --out <out>", file=sys.stderr)
        return 2
    result = scan(args.repo, args.out, args.kind)
    if args.bootstrap:
        result["bootstrap"] = bootstrap(args.repo, args.out)
    print(brief(result, args.kind) if args.brief else json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
