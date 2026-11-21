#!/usr/bin/env python3
"""Check analysis artifacts against the source tree before reporting.

Usage:
  check_artifacts.py --repo SOURCE_ROOT --out OUTPUT_DIR [--since ISO_TIME] [--mode full|card|quick]

Reads model.json, capacity.json, plan.json, deployment.json, infra-coverage.json,
prices.json, REPORT.md, architecture.md and decision.md from OUTPUT_DIR. Writes
OUTPUT_DIR/checks.json ({"status", "mode", "failures", "computed"}), rewrites
infra-coverage.json "status" with the computed coverage status, and prints one line per failure.
--mode card is the default run, which ends in a decision card: model.json, capacity.json and
decision.md are required, and every other artifact is checked only when present. Each card in
decision.md is checked against the calculator and the source: its decision type, the break point
it states, its quoted citation, the old value of a setting it changes, and its length.
--mode quick is the older short-report run: model.json, capacity.json and a REPORT.md that says
it is a quick run. In --mode full, decision.md is checked when present.
When OUTPUT_DIR has a run.json with a UTC start and end per stage, checks.json reports
each stage's duration under computed.timings.
OUTPUT_DIR is one run directory (.scale-plan/<UTC timestamp>/). Given a folder that holds
no artifacts but whose subfolders do, it exits 2 and names the newest run.
Exit 0 pass, 1 fail, 2 unreadable input. Standard library only.
"""
import argparse
import json
import math
import os
import re
import sys
from datetime import timezone
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import capacity_calc  # noqa: E402
import check_prices  # noqa: E402
import compare_runs  # noqa: E402
import ingest_metrics  # noqa: E402

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", ".next",
             "target", ".terraform", ".tox", ".mypy_cache", ".pytest_cache", "vendor"}
# Build output, but also where projects keep deployment samples (dist/nginx.conf, dist/*.service):
# inside these only nginx.conf and systemd units count, and no other file is read.
BUILD_DIRS = {"dist", "build"}
INFRA_NAMES = {"dockerfile", "procfile", "makefile", "firebase.json", ".firebaserc", "firestore.rules",
               "firestore.indexes.json", "storage.rules", "vercel.json", "netlify.toml", "fly.toml",
               "render.yaml", "serverless.yml", "serverless.yaml", "pulumi.yaml", "cloudbuild.yaml",
               "gunicorn.conf.py", "nginx.conf", "chart.yaml", "values.yaml", "kustomization.yaml",
               "cdk.json", "template.yaml", "template.yml", "samconfig.toml", ".gitlab-ci.yml",
               "amplify.yml", "app.yaml", "compose.yml", "compose.yaml", "docker-compose.yml",
               "docker-compose.yaml", "app.json", "scalingo.json"}
INFRA_DIRS = {"infra", "infrastructure", "terraform", "k8s", "kubernetes", "helm", "charts", "deploy",
              "deployment", ".circleci", "ansible"}
INFRA_SUFFIXES = {".tf", ".tfvars", ".bicep", ".cfn", ".service"}  # .service: systemd units
# "policies" and "migrations" hold application code (authorisation classes, ORM migrations) as often as
# infrastructure, so inside them only IaC and SQL/schema files count.
DATA_DIRS = {"policies", "migrations"}
DATA_SUFFIXES = INFRA_SUFFIXES | {".json", ".yaml", ".yml", ".hcl", ".rego", ".sentinel", ".sql", ".ddl", ".prisma"}
# Runtime configuration that sets capacity: process, thread and pool counts.
CONFIG_DIR_NAMES = {"puma.rb", "sidekiq.yml", "sidekiq.yaml", "database.yml"}  # under a config/ directory
RUNTIME_NAME = re.compile(r"gunicorn(?:[._-]?conf(?:ig)?)?\.py|gunicorn\.conf|uwsgi\.(?:ini|ya?ml|json|xml)"
                          r"|ecosystem\.config\.(?:c?js|mjs|json|ya?ml)|ecosystem\.json"
                          r"|pm2\.(?:config\.)?(?:c?js|mjs|json|ya?ml)")
# Committed samples of an environment file hold settings, not secrets; every other .env* file is never read.
ENV_SAMPLE = re.compile(r"\.env.*\.(?:sample|example)")
ARTIFACTS = ("model.json", "capacity.json", "plan.json", "deployment.json", "infra-coverage.json",
             "prices.json", "REPORT.md", "architecture.md", "decision.md")
RUN_NAME = re.compile(r"\d{8}T\d{6}Z")  # a run directory named by its UTC start time, as in 20261115T074400Z
RUNTIME_SETTING = re.compile(r"timeoutSeconds|maxInstances|minInstances|new\s+(?:cdk\.)?Stack|aws_cdk|"
                             r"pulumi\.|max_connections|pool_size|connectionLimit")
INFRA_CONTENT = re.compile(r"apiVersion:|AWSTemplateFormatVersion|AWS::|\"rewrites\"|\"hosting\"|^services:", re.M)
# Remote definitions the checkout does not contain: kustomize/helm URLs, reusable CI workflows.
REMOTE_REF = re.compile(r"^\s*(?:-\s*|repository:\s*)[\"']?((?:https?|git|ssh)://\S+|git@\S+|github\.com/\S+)"
                        r"|^\s*uses:\s*[\"']?([\w.-]+/[\w./-]+\.ya?ml@\S+)", re.M)
# A CI workflow matters to capacity only when it builds, deploys or sets runtime resources. Anything that
# might (an image or artefact build, a deploy tool, a cloud CLI, a deployment environment) counts.
CI_DEPLOY = re.compile(
    r"\b(?:deploy\w*|release\w*|publish\w*|rollout|provision\w*|build\w*|upload-artifact|"
    r"docker|buildx|podman|kaniko|ghcr\.io|gcr\.io|ecr|registry|"
    r"terraform|tofu|pulumi|cdk|cloudformation|serverless|ansible|packer|"
    r"kubectl|helm|kustomize|skaffold|argocd|"
    r"aws|gcloud|azure|firebase|vercel|netlify|heroku|flyctl|superfly|wrangler|scalingo|dokku|"
    r"ssh|scp|rsync|replicas|autoscal\w*)\b"
    r"|--(?:memory|cpus?|concurrency|(?:max|min)-instances)\b"
    r"|^\s*environment:|\bsam\s+(?:deploy|build|package)|\baz\s+\w", re.I | re.M)
# decision.md: one to three cards, each "## Decision: <type>" followed by labelled lines.
DECISIONS = ("keep", "change a setting", "add capacity", "change the code", "measure first")
# The decisions that change something; any of them answers a component that fails at the target.
CHANGES = ("change a setting", "add capacity", "change the code")
# An endpoint with at least this share of a component's demand drives it: the card names it.
DRIVER_SHARE = capacity_calc.DRIVER_SHARE
# How a card says its change alone does not reach the target.
SHORTFALL = re.compile(r"not enough|insufficient|short of the target|(?:below|under) the target|"
                       r"does(?: not|n't) reach|still (?:fails|breaks)|misses the target", re.I)
CARD_FIELDS = ("Why", "Change", "Cost", "Check first", "Next limit after this", "Since last run")
MAX_CARD_WORDS = 150
MAX_CARDS = 3
CARD_HEADING = re.compile(r"^\s*#{1,6}\s*\**\s*Decision\s*\**\s*:\s*\**\s*(.*?)[\s*.]*$", re.I)
CARD_FIELD = re.compile(r"^\s*(?:[-*]\s+)?\**\s*(" + "|".join(CARD_FIELDS) + r")\s*\**\s*:\s*\**\s*(.*)$", re.I)
CODE_SPAN = re.compile(r"(`+)(.+?)\1")
NOTHING = re.compile(r"^\W*(?:none|no change|nothing|n/a)\b", re.I)
BREAK_UNIT = {"concurrency": "arrivals/s", "memory": "arrivals/s", "storage": "GB", "cpu": "arrivals/s"}  # others: the load unit
# A card names a component by its "label" in model.json: plain words an owner would use.
LABEL = re.compile(r"[A-Za-z]+(?:[ '-][A-Za-z]+){0,4}")
# With baseline.users a card counts people; a rate is the model's unit, not the owner's.
RATE = re.compile(r"\d[\d,.]*\s*(?:rps|qps|req(?:uest)?s?\s*(?:/|per)\s*s(?:ec(?:ond)?)?|arrivals\s*/\s*s)\b", re.I)
LOAD_TEST = re.compile(r"load[- ]?test|stress[- ]?test|benchmark|\b(?:k6|locust|jmeter|wrk|vegeta|artillery)\b", re.I)
# A measure-first card's Check first: the window it watches, where the number is read, or what to instrument.
WINDOW = re.compile(r"\b\d+\s*(?:s|secs?|seconds?|mins?|minutes?|h|hrs?|hours?|days?|weeks?)\b|\b(?:daily|weekly|hourly)\b|"
                    r"\bper (?:day|week|hour)\b|\bpeak (?:minute|hour|day|week)s?\b|\bover (?:a|one|the|each) "
                    r"(?:minute|hour|day|week|peak|release)", re.I)
INSTRUMENT = re.compile(r"\binstrument|\badd (?:a |an )?(?:timer|metric|histogram|counter|gauge|span|log(?: line)?)\b|"
                        r"\blog (?:the|each|every)\b|\bemit\b|\brecord (?:the|each|every)\b", re.I)
SOURCE = re.compile(r"\bfrom\b|\bvia\b|\bin (?:the )?[\w./`-]+|\bdashboard\b|\bquery\b|\bpg_stat\w*|\bcpu\.stat\b|"
                    r"\blogs?\b|\bmetrics?\b|\bconsole\b", re.I)
# Application telemetry a card may name, and the code that would send to it.
APP_TELEMETRY = re.compile(r"\b(prometheus|grafana|datadog|new ?relic|opentelemetry|otel|statsd|honeycomb|sentry|"
                           r"apm|cloudwatch metrics?|application insights)\b", re.I)
TELEMETRY_CODE = re.compile(r"prometheus_client|prom-client|prometheus|opentelemetry|@opentelemetry|ddtrace|datadog|"
                            r"newrelic|statsd|sentry_sdk|@sentry|honeycomb|micrometer|applicationinsights|"
                            r"aws-embedded-metrics|put_metric_data", re.I)
METRICS_PATH = re.compile(r"metric|telemetry|\bapm\b|trace|prometheus|grafana|datadog", re.I)
CODE_SUFFIXES = {".py", ".rb", ".js", ".ts", ".mjs", ".cjs", ".go", ".java", ".kt", ".cs", ".php", ".ex", ".exs",
                 ".rs"}
# Words a Check first uses for the input that decides it.
METRIC_WORDS = {"hold_ms": (r"hold|checkout|check-out|wait|duration|time|latenc", "how long a request holds it"),
                "cpu_ms": (r"\bcpu\b", "CPU seconds per request"),
                "background_cpu_ms": (r"\bcpu\b", "CPU seconds of the background work per request"),
                "background_vcpu": (r"\bcpu\b", "the background CPU draw"),
                "per_request": (r"per request|calls?|quer(?:y|ies)|requests?|rate|uses", "uses per request"),
                "per_request_mb": (r"memory|\bmb\b|rss|heap", "memory per request"),
                "hit_ratio": (r"\bhit", "the cache hit ratio")}
# decision.draft.md marks what the agent still has to write; a card that keeps one is unfinished.
PLACEHOLDER = re.compile(r"<fill\b[^>]*>", re.I)
THRESHOLD = re.compile(r"(?:above|below|over|under|at least|at most|more than|less than|exceeds?|[<>]=?|[\u2264\u2265])"
                       r"\D{0,20}\d", re.I)
# Where a limit comes from: numbers in the component's evidence quotes, a documented source, or an assumption.
LIMIT_BASES = ("evidence", "documented", "assumed")
QUOTE_NUMBER = re.compile(r"(?<![\w.])\d+(?:[_,]\d{3})*(?:\.\d+)?")
# An environment lookup with a fallback in the code: Ruby, Python, Node, shell and compose, Go and Java, PHP.
ENV_LOOKUP = re.compile(r"""\bENV\s*(?:\[\s*|\.fetch\(\s*)['"](\w+)|\bos\.(?:getenv\(|environ\.get\(|environ\[)\s*['"](\w+)"""
                        r"""|\bprocess\.env(?:\.(\w+)|\[\s*['"](\w+))|\$\{(\w+):?-|\bgetenv\(\s*['"](\w+)"""
                        r"""|\benv\(\s*['"](\w+)['"]\s*,""")
# The number a lookup falls back to: `fetch('X') { 2 }`, `getenv("X", "4")`, `|| 5`, `?? 5`, `${X:-10}`.
ENV_FALLBACK = re.compile(r"""(?:\)\s*\{|\|\||\?\?|\$\{\w+:?-)\s*['"]?(\d+(?:\.\d+)?)"""
                          r"""|,\s*['"]?(\d+(?:\.\d+)?)['"]?\s*\)""")
UNIT_FACTORS = (60, 1000, 1024, 3600, 86400, 1_000_000, 1_048_576)  # unit conversions a factor list may use
PAID_TYPES = ("concurrency", "memory", "storage", "cpu")  # limits that hosts, nodes or volumes provide
QUICK_RUN = re.compile(r"\bquick\s+(?:run|mode)\b", re.I)
CITATION = re.compile(r"^(.+?):(\d+)(?:-(\d+))?$")
MIN_QUOTE_CHARS = 8  # non-space characters; a shorter quote matches almost any line
MAX_CITED_LINES = 40  # a wider range cites a block, not the lines that set the value
PROVENANCE = ("measured", "user-provided", "documented", "assumed", "unknown")
# A line claiming observed traffic needs one of these words unless an input is measured.
TRAFFIC_CLAIM = re.compile(r"\bmeasured\b|\bcurrent (?:load|traffic)\b|\bobserved (?:peak|traffic)\b", re.I)
QUALIFIER = re.compile(r"\b(?:not|no|without|assumed|scenario|unknown|if|until|once)\b|\bun-?(?:measured|verified|known|observed|confirmed|available)\b|n't\b", re.I)
COVERAGE_CLAIM = re.compile(r"coverage\W{0,3}(?:status\W{0,3})?complete|complete (?:infrastructure )?coverage|"
                            r"all infrastructure (?:files )?(?:were |was |is )?(?:fully )?read", re.I)


def money(obj, name, default=None):
    """A plan or model money field; the *_usd form is a legacy alias."""
    return obj.get(name, obj.get(f"{name}_usd", default))


def run_folder(directory):
    """A folder this skill writes: under .scale-plan, an earlier checked run, or a run with saved results."""
    return (directory.name.startswith(".scale-plan") or (directory / "checks.json").exists()
            or ((directory / "model.json").exists() and (directory / "capacity.json").exists()))


def resolve(repo, path):
    """Repo file for a relative path, or None if absent, escaping the repo, or inside a run folder: what an
    analysis wrote is never evidence about the repository."""
    if not path or Path(path).is_absolute():
        return None
    target = (repo / path).resolve()
    if not (target.is_relative_to(repo) and target.is_file()):
        return None
    return None if any(run_folder(d) for d in target.parents if d.is_relative_to(repo) and d != repo) else target


def cited_text(repo, cite):
    """(error, text of the cited lines) for a path:line or path:start-end citation."""
    match = CITATION.match(str(cite))
    if not match:
        return f"citation '{cite}' is not path:line or path:start-end", None
    path, start = match.group(1), int(match.group(2))
    end = int(match.group(3) or start)
    target = resolve(repo, path)
    if target is None:
        return f"citation '{cite}' does not resolve to a file under the repo", None
    lines = target.read_text(errors="replace").splitlines()
    if start < 1 or end < start or end > len(lines):
        return f"citation '{cite}' is outside lines 1-{len(lines)}", None
    if end - start + 1 > MAX_CITED_LINES:
        return f"citation '{cite}' spans {end - start + 1} lines; a cited range may span at most {MAX_CITED_LINES}", None
    return None, "\n".join(lines[start - 1:end])


def citation_error(repo, cite):
    return cited_text(repo, cite)[0]


def squash(text):
    """Text with every run of whitespace reduced to one space."""
    return " ".join(str(text).split())


def evidence_error(repo, entry):
    """Problem with one evidence entry, or None. An entry is {"cite": "path:line", "quote": "<verbatim text>"}
    and the quote must appear in the cited lines once whitespace is normalised. The quote needs at least
    MIN_QUOTE_CHARS non-space characters and the range may span at most MAX_CITED_LINES lines."""
    if not isinstance(entry, dict):
        return f"evidence {json.dumps(entry)} must be an object with 'cite' and 'quote'"
    cite, quote = entry.get("cite"), entry.get("quote")
    if not isinstance(cite, str) or not cite.strip():
        return "evidence entry has no 'cite'"
    error, text = cited_text(repo, cite)
    if error:
        return error
    if not isinstance(quote, str) or not squash(quote):
        return f"citation '{cite}' has no quote"
    if len("".join(quote.split())) < MIN_QUOTE_CHARS:
        return (f"citation '{cite}': quote has {len(''.join(quote.split()))} non-space characters; "
                f"at least {MIN_QUOTE_CHARS} are needed")
    if squash(quote) not in squash(text):
        return f"citation '{cite}': quote is not in the cited lines"
    return None


def check_citations(repo, model, where="model.json", required=True):
    """Every component cites the source with a quote found there; required=False tolerates no evidence at all."""
    failures = []
    for c in model.get("components", []):
        if not isinstance(c, dict):
            continue
        name, evidence = c.get("name", "?"), c.get("evidence")
        if not evidence:
            if required:
                failures.append(f"{where} component '{name}' has no evidence citation")
        elif not isinstance(evidence, list):
            failures.append(f"{where} component '{name}': evidence must be a list")
        else:
            errors = (evidence_error(repo, entry) for entry in evidence)
            failures += [f"{where} component '{name}': {error}" for error in errors if error]
    return failures


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def check_labels(model):
    """A component's optional label is what a decision card calls it: plain words."""
    return [f"model.json component '{c.get('name', '?')}': label {json.dumps(c['label'])} must be plain words "
            "(letters and spaces, at most 5 words)"
            for c in model.get("components", []) if isinstance(c, dict) and "label" in c
            and not (isinstance(c["label"], str) and LABEL.fullmatch(c["label"].strip()))]


def quote_numbers(component):
    """Every number the component's evidence quotes contain."""
    quotes = " ".join(e["quote"] for e in component.get("evidence") or []
                      if isinstance(e, dict) and isinstance(e.get("quote"), str))
    return {float(re.sub(r"[_,]", "", n)) for n in QUOTE_NUMBER.findall(quotes)}


def env_defaults(component):
    """Environment variables behind a limit taken from the code's defaults: names a limit-setting evidence quote
    looks up in the environment (`ENV.fetch('WEB_CONCURRENCY') { 2 }`, `os.getenv("WORKERS", "4")`,
    `${POOL:-10}`) when that quote holds one of the limit's numbers. The number is only what the code falls back
    to; the deployment may set another value, so the limit is not known from the repository."""
    if component.get("limit_basis", "evidence") != "evidence":
        return []
    wanted = [f for f in component.get("limit_factors") or [component.get("limit")] if number(f)]
    names = []
    for entry in component.get("evidence") or []:
        quote = entry.get("quote") if isinstance(entry, dict) else None
        if not isinstance(quote, str):
            continue
        lookups = [(m.start(), next(g for g in m.groups() if g)) for m in ENV_LOOKUP.finditer(quote)]
        for fallback in ENV_FALLBACK.finditer(quote):
            value = float(fallback.group(1) or fallback.group(2))
            before = [name for at, name in lookups if at <= fallback.start()]
            if before and any(math.isclose(f, value, rel_tol=1e-9) for f in wanted):
                names += [name for name in before if name not in names]
    return names


def limit_error(component):
    """Problem with where a component's limit comes from, or None. With limit_basis "evidence" (the default)
    the limit is a number in its evidence quotes, or the product of limit_factors that the quotes contain (unit
    conversions such as 1024 may be factors too). "documented" needs source_url and checked; "assumed" claims
    nothing."""
    limit, basis = component.get("limit"), component.get("limit_basis", "evidence")
    if basis not in LIMIT_BASES:
        return f"limit_basis '{basis}' is not one of {', '.join(LIMIT_BASES)}"
    if basis == "assumed" or not number(limit):
        return None
    if basis == "documented":
        dated = re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(component.get("checked") or ""))
        if not re.match(r"https?://\S+\.\S+$", str(component.get("source_url") or "")) or not dated:
            return "limit_basis 'documented' needs source_url (http or https) and checked (YYYY-MM-DD)"
        return None
    found = quote_numbers(component)
    known = lambda value: any(math.isclose(value, n, rel_tol=1e-9) for n in found)  # noqa: E731
    factors = component.get("limit_factors")
    if factors is None:
        return None if known(limit) else (
            f"limit {limit:g} is not a number in its evidence quotes; declare limit_factors (numbers from the quotes "
            f"whose product is {limit:g}), or set limit_basis to documented or assumed")
    if not isinstance(factors, list) or not factors or not all(number(f) and f > 0 for f in factors):
        return "limit_factors must be a list of positive numbers"
    if not math.isclose(math.prod(factors), limit, rel_tol=1e-9):
        return f"limit_factors {json.dumps(factors)} multiply to {math.prod(factors):g}, not the limit {limit:g}"
    for factor in factors:
        if not known(factor) and not any(math.isclose(factor, u) or math.isclose(factor, 1 / u) for u in UNIT_FACTORS):
            return f"limit_factors value {factor:g} is not a number in its evidence quotes"
    return None


def check_limits(model, where="model.json"):
    """A limit that claims code evidence must follow from the numbers its quotes contain."""
    errors = ((c.get("name", "?"), limit_error(c)) for c in model.get("components", []) if isinstance(c, dict))
    return [f"{where} component '{name}': {error}" for name, error in errors if error]


def check_provided(model, plan, prices):
    """Capacity is paid for: a step that raises a concurrency, memory or storage limit says what provides it
    (provided_by: units_per_host, count, existing_count, price_ref). The units must reach the new limit, and the
    step must cost at least the hosts it adds at that price: for 730 hours when the price is hourly."""
    try:
        normal = json.loads(json.dumps(model))
        capacity_calc.validate_model(normal)
    except (ValueError, KeyError, TypeError, AttributeError):
        return []  # check_plan reports the rejected model
    components, failures = normal["components"], []
    entries = {e.get("id"): e for e in (prices or {}).get("entries") or [] if isinstance(e, dict)} \
        if isinstance(prices, dict) else {}
    cur = str(plan.get("currency") or "USD").upper()
    for i, step in enumerate(plan.get("steps") or [], 1):
        if not isinstance(step, dict):
            break
        before = {c["name"]: c for c in components}
        raised = [(name, before[name], fields["limit"]) for name, fields in (step.get("changes") or {}).items()
                  if isinstance(fields, dict) and name in before and number(fields.get("limit"))
                  and fields.get("type", before[name]["type"]) in PAID_TYPES and fields["limit"] > before[name]["limit"]]
        declared = step.get("provided_by")
        if isinstance(declared, dict) and "units_per_host" in declared and len(raised) == 1:
            declared = {raised[0][0]: declared}  # one raised component may declare it without its name
        delta = money(step, "monthly_cost_delta")
        for name, old, new in raised:
            given, at = (declared or {}).get(name) if isinstance(declared, dict) else None, \
                f"plan.json step {i} provided_by for '{name}'"
            if not isinstance(given, dict) or "units_per_host" not in given:
                failures.append(f"plan.json step {i} raises the {old['type']} limit of '{name}' from {old['limit']:g} "
                                f"to {new:g} without provided_by (units_per_host, count, price_ref)")
                continue
            units, count, running = given.get("units_per_host"), given.get("count"), given.get("existing_count", 0)
            if not (number(units) and units > 0 and number(count) and count > 0 and number(running)
                    and 0 <= running <= count):
                failures.append(f"{at}: units_per_host and count must be positive numbers, and existing_count "
                                "between 0 and count")
                continue
            if units * count < new and not math.isclose(units * count, new):
                failures.append(f"{at}: {count:g} x {units:g} units = {units * count:g}, below the new limit {new:g}")
                continue
            added, ref = count - running, given.get("price_ref")
            if not added:
                continue  # served by hosts that are already running and paid for
            if not ref:
                failures.append(f"{at}: count {count:g} adds {added:g} to the {running:g} already running, so it "
                                "needs a price_ref")
                continue
            if ref not in entries:
                failures.append(f"{at}: price_ref '{ref}' is not a price in prices.json")
                continue
            unit, price = str(entries[ref].get("unit") or ""), entries[ref].get("unit_price")
            hours = capacity_calc.HOURS_PER_MONTH if re.search(r"hour|hr", unit, re.I) else \
                1 if re.search(r"month|\bmo\b", unit, re.I) else None
            if hours is None:
                failures.append(f"{at}: price '{ref}' is per '{unit}'; a host or node needs an hourly or monthly price")
            elif number(delta) and not number(price):
                failures.append(f"{at}: price '{ref}' has no unit price, so the step's cost must be unknown")
            elif number(delta) and delta < added * price * hours and not math.isclose(delta, added * price * hours):
                rate = f"{cur} {price:,.2f} per month" if hours == 1 else f"{cur} {price:,.2f} per hour x {hours} hours"
                failures.append(f"plan.json step {i} costs {cur} {delta:,.2f} but provided_by for '{name}' adds "
                                f"{added:g} x '{ref}' at {rate} = {cur} {added * price * hours:,.2f}; the step's cost "
                                "cannot be lower")
        try:
            components = capacity_calc.apply_step(components, step, i)
        except ValueError:
            break
    return failures


def check_steps(repo, plan):
    """Components a step adds or edits keep citations; unsupported ones belong in a conditional step."""
    failures = []
    for i, step in enumerate(plan.get("steps", []), 1):
        if not isinstance(step, dict):
            continue
        conditional = step.get("status") == "conditional"
        added = [c for c in step.get("add_components") or [] if isinstance(c, dict)]
        failures += check_citations(repo, {"components": added}, f"plan.json step {i} add_components",
                                    required=not conditional)
        failures += check_contention({"components": added}, f"plan.json step {i} add_components")
        failures += check_limits({"components": [c for c in added if c.get("evidence")]},
                                 f"plan.json step {i} add_components")
        for name, fields in (step.get("changes") or {}).items():
            if isinstance(fields, dict) and "evidence" in fields and not fields["evidence"]:
                failures.append(f"plan.json step {i} removes the evidence of '{name}'")
            elif isinstance(fields, dict) and "evidence" in fields:
                failures += check_citations(repo, {"components": [{"name": name, "evidence": fields["evidence"]}]},
                                            f"plan.json step {i} changes")
    return failures


def repo_file(repo, ref):
    """True when ref is a repo file path, optionally with :line or :start-end."""
    match = CITATION.match(str(ref or ""))
    return resolve(repo, match.group(1) if match else str(ref or "")) is not None


def source_resolves(repo, source):
    return bool(re.match(r"https?://\S+$", str(source or ""))) or repo_file(repo, source)


def summary_peak_error(path, value, unit):
    """Check a saved peak-window JSON result, including rates split by endpoint."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return f"cannot read the saved traffic result: {error}"
    if not isinstance(data, dict):
        return "use ingest_metrics.py for a timestamped JSON series"
    start, _, end = str(data.get("window", "")).partition("/")
    begins, ends = ingest_metrics._time(start), ingest_metrics._time(end)
    duration = re.fullmatch(r"PT(\d+(?:\.\d+)?)[HMS]", end)
    if begins is None or not ((ends and ends > begins) or (duration and float(duration[1]) > 0)):
        return "the saved peak result needs a dated window with an end or positive duration"
    endpoints = data.get("endpoints")
    if isinstance(endpoints, dict) and endpoints:
        if not re.search(r"\b(?:peak|busiest)\b", str(data.get("source", "")), re.I):
            return "the saved result must identify a peak window for its endpoints"
        rates = [row.get("requests_per_second") for row in endpoints.values() if isinstance(row, dict)]
        if (not all(name.strip() for name in endpoints) or len(rates) != len(endpoints)
                or not all(number(rate) and rate >= 0 for rate in rates)):
            return "every endpoint in the observed workload needs its request rate for the same window"
        peak = sum(rates)
    else:
        workload, routes = data.get("workload"), data.get("routes")
        named_routes = isinstance(routes, dict) and routes and all(name.strip() for name in routes)
        if not (isinstance(workload, str) and workload.strip()) and not named_routes:
            return "the saved peak result must identify the observed workload"
        peak = data.get("peak_requests_per_second", data.get("peak_rps"))
    if not number(peak) or peak < 0:
        return "the saved result must identify the observed peak in requests per second"
    if unit.lower() not in capacity_calc.SECOND_UNITS or not math.isclose(value, peak):
        return f"the saved result shows {peak:g} rps, the model claims {value:g} {unit}"
    return None


def measured_baseline_error(repo, base):
    """Replay the cited traffic series, or check an observed peak quoted from a saved result."""
    source = base.get("source")
    cite = CITATION.fullmatch(str(source or ""))
    path = resolve(repo, cite[1] if cite else str(source or ""))
    obs = base.get("observation")
    if path is None:
        return ("source is not a repo path to a traffic export or saved observation; a file in a run folder "
                "(.scale-plan/) was written by an analysis and measures nothing")
    value = base.get("load", base.get("rps"))
    unit = base.get("load_unit", "rps")
    if value is None and isinstance(base.get("users"), dict):
        derived = {**base, "users": dict(base["users"])}
        try:
            capacity_calc._users(derived)
        except ValueError as error:
            return str(error)
        value = derived.get("load")
    if not number(value) or not isinstance(unit, str) or not unit.strip():
        return "give the observed load and its unit"
    if not cite and obs is None and path.suffix.lower() == ".json":
        return summary_peak_error(path, value, unit)
    if not cite or not isinstance(obs, dict):
        return "cite the observed value, unit, workload and time window in a traffic export or saved measurement"
    workload = obs.get("workload")
    if not isinstance(workload, str) or not workload.strip():
        return "identify the observed workload in the cited source"

    if "timestamp" in obs or path.suffix.lower() == ".csv":
        columns = {key: obs[key] for key in ("count", "rate") if key in obs}
        if (len(columns) != 1 or not all(isinstance(col, str) and col.strip()
                                         for col in (obs.get("timestamp"), *columns.values()))):
            return "use ingest_metrics.py with the timestamp and one count or rate column"
        try:
            result = ingest_metrics.ingest(cite[1], obs["timestamp"], obs.get("bucket_seconds"),
                                           workload=workload, root=repo, **columns)
        except (ValueError, OverflowError) as error:
            return str(error)
        measured = result["baseline"]
        if measured is None:
            return result["peak_source"]["reason"]
        if measured["source"] != source:
            return "the cited rows differ from the export's observed rows"
        for field in ("workload", "window_start", "window_end"):
            if obs.get(field) != measured["observation"][field]:
                return f"{field} differs from the export ({measured['observation'][field]})"
        if unit.lower() not in capacity_calc.SECOND_UNITS or not math.isclose(value, measured["load"]):
            return f"the export shows {measured['load']:g} rps, the model claims {value:g} {unit}"
        return None

    # A saved query or log summary can report a peak directly, including non-request workloads.
    quote = obs.get("quote")
    start, end = obs.get("window_start"), obs.get("window_end")
    if not all(isinstance(field, str) and field.strip() for field in (quote, start, end)):
        return "quote the observed peak with its unit, workload, window_start and window_end"
    begins, ends = ingest_metrics._time(start), ingest_metrics._time(end)
    if begins is None or ends is None or begins >= ends:
        return "the observation needs a valid time window with its start before its end"
    error = evidence_error(repo, {"cite": source, "quote": quote})
    if error:
        return error
    if not all(field in quote for field in (workload, start, end)):
        return "the cited quote must identify the workload and both ends of the time window"
    amounts = re.findall(r"\b(?:observed|recorded|measured)\s+peak\b(?:\s+(?:traffic|load|rate))?"
                         r"[\s:=]*(?:(?:of|was|at)\s+)?"
                         r"(\d[\d,]*(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*" + re.escape(unit) + r"(?!\w)", quote, re.I)
    if not any(math.isclose(value, float(amount.replace(",", ""))) for amount in amounts):
        return f"the cited quote must show an observed peak of {value:g} {unit}"
    return None


def check_traffic(repo, model, docs):
    failures = []
    inputs = [("baseline", model.get("baseline", {}))]
    inputs += [(f"input '{i.get('name', '?')}'", i) for i in model.get("inputs", []) if isinstance(i, dict)]
    if not model.get("baseline", {}).get("status"):
        failures.append("model.json baseline.status is missing (measured|user-provided|documented|assumed|unknown)")
    for label, item in inputs:
        status = item.get("status")
        if status and status not in PROVENANCE:
            failures.append(f"model.json {label} status '{status}' is not one of {PROVENANCE}")
        if label == "baseline" and status == "measured":
            error = measured_baseline_error(repo, item)
            if error:
                failures.append(f"model.json measured baseline: {error}")
        elif status == "measured" and not source_resolves(repo, item.get("source")):
            failures.append(f"model.json {label} is measured but source is not a repo path or http(s) URL")
    measured = [item for _, item in inputs if item.get("status") == "measured"]
    tokens = set()
    for item in measured:
        for value in (item.get("name"), item.get("source")):
            if value:
                tokens.add(str(value).lower())
                tokens.add(Path(CITATION.sub(r"\1", str(value))).name.lower())
    for name, text in docs.items():
        for n, line in enumerate(text.splitlines(), 1):
            low = line.lower()
            if TRAFFIC_CLAIM.search(line) and not QUALIFIER.search(line) and not any(t and t in low for t in tokens):
                failures.append(f"{name}:{n} describes traffic as measured without naming a measured input or its source")
    return failures


def external_evidence(out, ref):
    ref = str(ref or "")
    if re.match(r"https?://\S+$", ref) or ref.lower().startswith("user:"):
        return True
    return resolve(out, ref) is not None


def check_deployment(repo, out, deployment, plan, model):
    if deployment is None:
        return ["deployment.json is missing"]
    if not isinstance(deployment, dict):  # main() already recorded "must be a JSON object"
        deployment = {}
    failures = []
    for i, entry in enumerate(deployment.get("configured", [])):
        for cite in entry.get("evidence") or [None]:
            error = citation_error(repo, cite) if cite else "no evidence"
            if error:
                failures.append(f"deployment.json configured[{i}]: {error}")
    verified = deployment.get("verified") or {"status": "unverified"}
    if verified.get("status") == "verified":
        evidence = verified.get("evidence") or []
        if not evidence:
            failures.append("deployment.json verified without evidence")
        elif not any(external_evidence(out, e) for e in evidence):
            failures.append("deployment.json verified evidence has no URL, 'user:' statement or saved output file "
                            "(repo config shows configured intent, not a live deployment)")
        for e in evidence:
            if not repo_file(repo, e) and not external_evidence(out, e):
                failures.append(f"deployment.json verified evidence '{e}' does not resolve")
    spend = deployment.get("current_monthly_spend_usd")
    status = deployment.get("spend_status") or "unknown"
    if status not in ("unknown", "user-provided", "measured"):
        failures.append(f"deployment.json spend_status '{status}' is not unknown|user-provided|measured")
    if spend is not None and status == "unknown":
        failures.append("deployment.json has a spend number but spend_status is unknown")
    if status != "unknown" and not deployment.get("spend_source"):
        failures.append(f"deployment.json spend_status '{status}' has no spend_source")
    baseline = money(plan, "baseline_monthly_cost", money(model, "baseline_monthly_cost"))
    if isinstance(baseline, (int, float)) and not isinstance(baseline, bool):
        if spend is None:
            failures.append("plan baseline_monthly_cost is set but deployment spend is unknown (null)")
        elif baseline != spend:
            failures.append(f"plan baseline_monthly_cost {baseline} differs from deployment spend {spend}")
    return failures


def is_infra(rel, text):
    """True for a repo file that is infrastructure or runtime configuration that sets capacity."""
    parts = [p.lower() for p in rel.parts]
    name, dirs, suffix = parts[-1], parts[:-1], Path(parts[-1]).suffix
    if ".github" in dirs:  # only workflows: issue templates, CODEOWNERS and the like are not infrastructure
        return dirs[dirs.index(".github") + 1:][:1] == ["workflows"]
    if name in INFRA_NAMES or name.startswith("dockerfile.") or suffix in INFRA_SUFFIXES \
            or RUNTIME_NAME.fullmatch(name) or ENV_SAMPLE.fullmatch(name) \
            or (name in CONFIG_DIR_NAMES and dirs[-1:] == ["config"]) or any(p in INFRA_DIRS for p in parts):
        return True
    if any(d in DATA_DIRS for d in dirs) and (suffix in DATA_SUFFIXES or name.startswith("schema.")):
        return True
    return bool(RUNTIME_SETTING.search(text) or (suffix in {".yaml", ".yml", ".json"} and INFRA_CONTENT.search(text)))


def walk_repo(repo, out):
    """Yield (path, repo-relative path) for every file an analysis may read, in a stable order. Left out:
    dependency, cache and virtualenv directories, earlier runs and the output directory, symlinks, state
    files, keys, every .env* file that is not a committed sample, and build output (dist/, build/) other
    than nginx.conf and systemd units."""
    for directory, dirs, names in os.walk(repo):
        here = Path(directory)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not (here / d).is_symlink()
                         and (here / d).resolve() != out and not (here / d / "pyvenv.cfg").exists()
                         and not run_folder(here / d))
        for name in sorted(names):
            path = here / name
            rel = path.relative_to(repo)
            if path.is_symlink() or name.endswith((".tfstate", ".pem", ".key")) \
                    or (name.startswith(".env") and not ENV_SAMPLE.fullmatch(name.lower())) \
                    or (any(p.lower() in BUILD_DIRS for p in rel.parts[:-1])
                        and name.lower() != "nginx.conf" and path.suffix.lower() != ".service"):
                continue
            yield path, rel


def discover_infra(repo, out):
    """Return (infra files, external/unresolved references) under repo."""
    files, refs = [], []
    for path, rel in walk_repo(repo, out):
        text = path.read_text(errors="replace") if path.stat().st_size < 2_000_000 else ""
        if not is_infra(rel, text):
            continue
        files.append(rel.as_posix())
        for match in module_sources(text):
            target, line = match.group(1), text[:match.start()].count("\n") + 1
            local = target.startswith(("./", "../"))
            if not local or not (path.parent / target).resolve().is_relative_to(repo) \
                    or not (path.parent / target).resolve().exists():
                refs.append(f"{rel.as_posix()}:{line} {target}")
        for match in REMOTE_REF.finditer(text):
            refs.append(f"{rel.as_posix()}:{text[:match.start()].count(chr(10)) + 1} {match.group(1) or match.group(2)}")
    return files, refs


def is_ci(rel):
    """True for a CI pipeline definition: a GitHub workflow, .gitlab-ci.yml or a CircleCI config."""
    parts = [p.lower() for p in Path(rel).parts]
    return parts[:2] == [".github", "workflows"] or parts[-1] == ".gitlab-ci.yml" or ".circleci" in parts[:-1]


def ci_non_deploy(repo, files):
    """The discovered CI files that only test or lint: nothing in them builds, deploys or sets a runtime
    resource. A file that calls a remote workflow, or is too large to read here, is not one of them."""
    found = []
    for rel in files:
        path = repo / rel
        if is_ci(rel) and path.stat().st_size < 2_000_000:
            text = path.read_text(errors="replace")
            if not CI_DEPLOY.search(text) and not RUNTIME_SETTING.search(text) and not REMOTE_REF.search(text):
                found.append(rel)
    return found


def module_sources(text):
    """``source`` inside Terraform module blocks (provider sources are not modules)."""
    for block in re.finditer(r'\bmodule\s+"[^"]*"\s*\{', text):
        depth, end = 1, block.end()
        while end < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[end], 0)
            end += 1
        match = re.compile(r"\bsource\s*=\s*[\"']([^\"']+)[\"']").search(text, block.end(), end)
        if match:
            yield match


def check_coverage(repo, out, coverage, report, light=False):
    discovered, refs = discover_infra(repo, out)
    known = coverage if isinstance(coverage, dict) else {}  # main() records a non-object file as a failure
    listed = {f.get("path"): f for f in known.get("files", []) if isinstance(f, dict)}
    # CI that only tests or lints sets no capacity: it is listed here and need not be read or listed.
    skipped = ci_non_deploy(repo, discovered)
    required = [p for p in discovered if p not in skipped]
    missing = [p for p in required if p not in listed]
    unread = [p for p in required if p in listed and listed[p].get("read_status") != "complete"]
    unresolved = known.get("unresolved") or []
    status = ("absent" if not discovered else
              "complete" if not missing and not unread and not refs and not unresolved else "partial")
    computed = {"status": status, "discovered_files": discovered, "missing_files": missing,
                "unread_files": unread, "ci_non_deploy_files": skipped, "external_references": refs,
                "note": "read_status is self-reported; the checker verifies listing, not reading"}
    failures = []
    if coverage is None and light:  # a card or quick run does not review infrastructure coverage
        computed["status"] = status = "not reviewed"
    elif coverage is None:
        failures.append("infra-coverage.json is missing")
    elif isinstance(coverage, dict):
        declared = coverage.get("declared_status", coverage.get("status")) \
            if coverage.get("computed_by") else coverage.get("status")
        coverage.update(computed, declared_status=declared, computed_by="check_artifacts.py")
        (out / "infra-coverage.json").write_text(json.dumps(coverage, indent=2) + "\n")
    for n, line in enumerate(report.splitlines(), 1):
        if status != "complete" and COVERAGE_CLAIM.search(line):
            failures.append(f"REPORT.md:{n} claims complete infrastructure coverage; computed status is {status}")
    if report and not (light and coverage is None) \
            and not any("coverage" in l.lower() and status in l.lower() for l in report.splitlines()):
        failures.append(f"REPORT.md does not state the computed coverage status '{status}'")
    return failures, computed


def check_plan(model, plan):
    failures = []
    for i, step in enumerate(plan.get("steps", []), 1):
        if isinstance(step, dict) and step.get("status") == "conditional" and not step.get("condition"):
            failures.append(f"plan.json step {i} is conditional without a condition")
    components = {c.get("name"): c for c in model.get("components") or [] if isinstance(c, dict)}
    for i, step in enumerate(plan.get("steps", []), 1):
        if not isinstance(step, dict):
            continue
        touched = {*(step.get("changes") or {}), *(step.get("provided_by") or {})}
        for name in sorted(touched, key=str):
            names = env_defaults(components.get(name) or {})
            said = f"{step.get('title') or ''} {step.get('condition') or ''}"
            missing = [n for n in names if not re.search(rf"\b{re.escape(n)}\b", said)]
            if missing:
                failures.append(f"plan.json step {i} changes '{name}', whose limit is the code's default for "
                                f"{', '.join(names)}, so what runs today is not known: the step's title sets each "
                                f"(`{missing[0]}=<value>`), or it is conditional on their deployed values with a "
                                f"condition that names {', '.join(missing)}")
    try:
        if not plan.get("steps"):
            initial = capacity_calc.analyze(model)
            if all(s["ready"] for s in initial["scenarios"]):
                return failures, {"plan_complete": True, "stop_reason": "already_ready"}
        result = capacity_calc.analyze(model, plan)["plan"]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return failures + [f"capacity_calc rejected model/plan: {exc}"], {}
    complete = result.get("plan_complete")
    if complete is None:  # older calculator: infer from the stop reason and last scenario
        last = (result.get("scenarios") or [{}])[-1]
        complete = not (result.get("stop_reason") == "steps_exhausted" and not last.get("covered"))
    if not complete:
        failures.append(f"plan does not reach the largest scenario (stop_reason: {result.get('stop_reason')})")
    return failures, {"plan_complete": complete, "stop_reason": result.get("stop_reason")}


def fresh_capacity(model, prices):
    """Calculator results for model.json as it is now: without prices and, when the model has usage costs,
    with prices.json too (capacity_calc.py may have been run either way). Empty when the model is rejected."""
    try:
        results = [capacity_calc.analyze(model)]
        if model.get("usage_costs") and isinstance(prices, dict):
            results.append(capacity_calc.analyze(model, None, prices))
    except (ValueError, KeyError, TypeError, AttributeError):
        return []  # check_plan reports the rejected model
    return [r for r in results if isinstance(r, dict) and "first_failure" in r and "scenarios" in r]


def same(a, b):
    """Equal JSON values; numbers may differ only by float formatting."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def check_capacity(capacity, fresh):
    """capacity.json must be what capacity_calc.py gives for the current model.json: first_failure and every
    scenario row. A file from before a model change, or one edited by hand, fails."""
    if not isinstance(capacity, dict) or not fresh:
        return []
    why = "differs from a fresh capacity_calc.py run on model.json"
    saved = capacity.get("scenarios") if isinstance(capacity.get("scenarios"), list) else []

    def differences(result):
        found = []
        if not same(capacity.get("first_failure"), result["first_failure"]):
            found.append(f"capacity.json first_failure {why}")
        for i, scenario in enumerate(result["scenarios"]):
            mine = saved[i] if i < len(saved) and isinstance(saved[i], dict) else {}
            if same(mine, scenario):
                continue
            rows = mine.get("components") if isinstance(mine.get("components"), list) else []
            rows = {r.get("name"): r for r in rows if isinstance(r, dict)}
            stale = [r["name"] for r in scenario["components"] if not same(rows.get(r["name"]), r)]
            found.append(f"capacity.json scenario '{scenario['name']}' {why}"
                         + (f" (components: {', '.join(stale)})" if stale else ""))
        if "sensitivity" in result and not same(capacity.get("sensitivity"), result["sensitivity"]):
            found.append(f"capacity.json sensitivity {why}")
        if len(saved) > len(result["scenarios"]):
            found.append(f"capacity.json has {len(saved)} scenarios; model.json gives {len(result['scenarios'])}")
        return found

    return min((differences(result) for result in fresh), key=len)


# A stated head count: "50,000 users", "5k active users", "1.2 million monthly active users".
USER_COUNT = re.compile(
    r"(?<![\w.,$])(\d[\d,]*(?:\.\d+)?)[ \t]*(k|m|bn|thousand|million|billion)?[ \t]+"
    r"(?:(?:daily|weekly|monthly|active|concurrent|simultaneous|registered|paying|unique|total|new|end)[ \t]+){0,3}"
    r"users\b", re.I)
SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "bn": 1e9, "billion": 1e9}


def rounds_to(actual, digits, value):
    """True when value is actual rounded to the significant figures the report printed (digits as written)."""
    digits = digits.replace(",", "")
    shown = digits.replace(".", "").lstrip("0") if "." in digits else digits.strip("0")
    rounded = float(format(actual, f".{max(1, len(shown)) - 1}e"))
    return math.isclose(rounded, value, rel_tol=1e-9, abs_tol=1e-9)


def model_user_counts(results):
    """Every user count the model gives: today's, each scenario's, and each break point's (with headroom)."""
    active = results[0]["baseline"]["users"]["active_users"]
    counts = [active]

    def walk(node):
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            factor, at_break = node.get("load_factor"), node.get("break_users")
            conditional = node.get("conditional_limit")
            if isinstance(conditional, dict) and conditional.get("unit") == "active users":
                counts.extend(v for v in (*conditional["at_target"].values(), conditional["today"]) if v is not None)
            if isinstance(node.get("break_users_range"), dict):  # low and high from assumed inputs
                counts.extend(v for v in node["break_users_range"].values() if v is not None)
            if isinstance(factor, (int, float)) and not isinstance(factor, bool):
                counts.append(active * factor)
            if at_break is not None:
                counts.append(at_break)
                if node.get("safe_multiplier") is not None:
                    counts.append(active * node["safe_multiplier"])
            walk(list(node.values()))

    walk(results)
    return counts


def check_report(model, plan, report, fresh, where="REPORT.md", headline=True):
    """REPORT.md names the first failure and its break point as the calculator gives them (the low and high
    of its range when an assumed input drives it), and states a number of users only when baseline.users
    supplies one. For decision.md (headline=False) only the user numbers are checked here: check_card checks
    what each card states, and a card need not give a user count."""
    if not report:
        return []
    failures = []
    plain = re.sub(r"[*`]", "", report)  # Markdown emphasis around a name or number
    first = fresh[0]["first_failure"] if fresh else {}
    if first.get("component") and headline:
        name = squash(first["component"])
        if not re.search(rf"(?<!\w){re.escape(name)}(?!\w)", squash(plain), re.I):
            failures.append(f"{where} does not name the first modeled failure '{name}'")
        def printed(value):
            point = capacity_calc.fmt_point(value, first["break_load_unit"])
            return re.search(rf"(?<![\w.,]){re.escape(point)}(?!\w)", squash(plain), re.I)

        span = first.get("break_load_range") or {}
        if span.get("low") != span.get("high"):  # an assumed input drives it: the range is the headline
            if not all(printed(end) for end in (span["low"], span["high"]) if end is not None):
                failures.append(f"{where} does not state the first failure's break point as the range capacity_calc.py "
                                f"prints: '{capacity_calc.fmt_range(span, first['break_load_unit'])}'")
        elif not printed(first["break_load"]):
            failures.append(f"{where} does not state the first failure's break point as capacity_calc.py "
                            f"prints it: '{capacity_calc.fmt_point(first['break_load'], first['break_load_unit'])}'")
    baseline = model.get("baseline") if isinstance(model.get("baseline"), dict) else {}
    stated = [(n, match) for n, line in enumerate(plain.splitlines(), 1) for match in USER_COUNT.finditer(line)]
    if "users" not in baseline:
        return failures + [f"{where}:{n} states a number of users ('{squash(match.group(0))}') but model.json "
                           "has no baseline.users" for n, match in stated]
    if not fresh:
        return failures
    results = list(fresh)
    try:
        results.append(capacity_calc.analyze(model, plan))  # break points after each plan step
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    counts, at_break, named = model_user_counts(results), first.get("break_users"), False
    ends = [v for v in (first.get("break_users_range") or {}).values() if v is not None] or [at_break]
    for n, match in stated:
        value = float(match.group(1).replace(",", "")) * SCALE.get((match.group(2) or "").lower(), 1)
        named = named or (at_break is not None and any(rounds_to(end, match.group(1), value) for end in ends))
        if not any(rounds_to(count, match.group(1), value) for count in counts):
            limit = "undefined" if at_break is None else f"{at_break:,.0f}"
            failures.append(f"{where}:{n} states '{squash(match.group(0))}', which does not match "
                            f"first_failure.break_users ({limit}) or another user count in the model")
    if at_break is not None and not named and headline:
        failures.append(f"{where} does not state the first modeled failure in active users: about {at_break:,.0f} "
                        "(first_failure.break_users)")
    return failures


def parse_cards(text):
    """(cards, stray lines) of a decision.md. A card is {"decision", "fields": {label: text}, "text"}; a stray
    line is text before the first card other than a heading."""
    cards, stray, card, field = [], [], None, None
    for line in text.splitlines():
        heading = CARD_HEADING.match(line)
        if heading:
            card, field = {"decision": squash(heading.group(1)).lower(), "fields": {}, "text": line}, None
            cards.append(card)
        elif card is None:
            if line.strip() and not line.lstrip().startswith("#"):
                stray.append(line.strip())
        elif not re.fullmatch(r"\s*[-*_]{3,}\s*", line):  # a rule between cards is not part of either
            card["text"] += "\n" + line
            match = CARD_FIELD.match(line)
            if match:
                field = next(f for f in CARD_FIELDS if f.lower() == match.group(1).lower())
                card["fields"][field] = match.group(2).strip()
            elif field and line.strip():
                card["fields"][field] += " " + line.strip()
    return cards, stray


def target_rows(model, end=None):
    """Component rows at model.json's target, by name; None without a target. With end "low" or "high", every
    ranged input is at the value that breaks earliest or latest."""
    if any(c.get("drivers") for c in model["components"]):
        # Already compiled from its endpoints: the components hold the result, and a ranged or changed input on
        # them must not be checked against the endpoints again.
        model = {k: v for k, v in model.items() if k != "endpoints"}
    if end:
        model = {**model, "components": [capacity_calc._variant(c, end) for c in model["components"]]}
    target = capacity_calc.analyze(model)["target"]
    return None if target is None else {c["name"]: c for c in target["components"]}


def decision_for(name, rows, baseline_status):
    """(decision types the calculator supports for one component at the target, why)."""
    if baseline_status in ("assumed", "unknown"):
        return {"measure first"}, "depends on a baseline with no observed or user-provided traffic"
    at, low, high = rows[None][name], rows["low"][name], rows["high"][name]
    if high["status"] == "fail":
        allowed, why = set(CHANGES), f"is at {high['utilization']:.0%} of its limit at the " \
            "target" + (" even at the high end of its range" if high is not at and "break_range" in at else "")
    elif low["status"] == "fail":
        allowed, why = {"measure first"}, "has an assumed input whose range spans the target: it fails at the low " \
            "end and holds at the high end"
    elif at["status"] == "ok":
        allowed, why = {"keep"}, f"stays under the warn level at the target ({at['utilization']:.0%} of its limit)"
    else:
        allowed, why = set(CHANGES), \
            f"is at {at['utilization']:.0%} of its limit at the target, at or above the warn level"
    return allowed, why


def stated(text, point):
    """True when text states a break point exactly as capacity_calc.py prints it."""
    return bool(re.search(rf"(?<![\w.,]){re.escape(point)}(?!\w)", squash(text), re.I))


def break_points(component, base):
    """The ways a card may state one component's break point, each a list of strings that must all appear: in
    the load unit (as first_failure prints it) or in the component's own unit (as its row prints it). A
    component with ranged inputs gives the low and high ends."""
    def ends(fn, unit):
        span = capacity_calc._spread(component, fn)
        values = [span["low"], span["high"]] if span["low"] != span["high"] else [span["value"]]
        return [capacity_calc.fmt_point(v, unit) for v in values if v is not None]
    own = BREAK_UNIT.get(component["type"], base["load_unit"])
    return [ends(lambda c: capacity_calc._rank(c, base), base["load_unit"]),
            ends(lambda c: capacity_calc.break_point(c, base), own)]


def conditional_points(limit):
    """Card wording for the target limit and today's earliest peak that can reach it."""
    span, unit, today = limit["at_target"], limit["unit"], limit["today"]
    if unit == "active users" and span["value"] is not None:
        point = capacity_calc.fmt_users(span["value"], span)
        threshold = capacity_calc.fmt_users(today) if today is not None else None
    else:
        point = capacity_calc.fmt_range(span, unit) if span["low"] is not None else "no modeled limit"
        threshold = capacity_calc.fmt_point(today, unit) if today is not None else None
    return point, threshold


def traffic_check(limit, component):
    unit = limit["unit"]
    if unit == "GB":
        read = "Read stored GB from database metrics and peak traffic from access logs over the daily peak hour."
    elif unit == "active users":
        read = "Count distinct active users per day in the application logs over 7 days."
    elif unit == "arrivals/s":
        read = "Count arrivals per second in the job logs over the daily peak hour."
    elif unit.lower() in capacity_calc.SECOND_UNITS:
        metric = ("request count and duration per route" if component["type"] in capacity_calc.ARRIVAL_TYPES
                  else "a request counter")
        read = f"Measure peak requests per second from 7 days of access logs. If needed, instrument {metric}."
    else:
        read = f"Measure today's peak in {unit} from workload logs over 7 days."
    _, threshold = conditional_points(limit)
    if threshold is None:
        return read + " Rerun the target with that baseline."
    return f"{read} Today's threshold is {threshold}. At or above it, the target can reach the modeled limit."


def proposed_capacity_fields(model, step, component, target):
    """Finish a capacity card when a concrete proposal supplies the resource and new limit."""
    if not step or not isinstance(step.get("changes"), dict) or not isinstance(step.get("title"), str):
        return None
    change = step["changes"].get(component["name"])
    title = step["title"].strip()
    if not isinstance(change, dict) or not number(change.get("limit")) or change["limit"] <= component["limit"]:
        return None
    # A title without the proposed quantity still needs its resource and size filled in.
    if not stated(title, f"{change['limit']:g}"):
        return None
    try:
        revised = capacity_calc.apply_step(model["components"], step, 1)
        rows = target_rows({**model, "components": revised})
    except (ValueError, KeyError, TypeError):
        return None
    failed = [row for row in rows.values() if row["status"] == "fail"]
    after = "none at this target after the proposed change"
    if failed:
        next_row = max(failed, key=lambda row: row["utilization"])
        following = next(c for c in revised if c["name"] == next_row["name"])
        point, _ = conditional_points(capacity_calc.conditional_limit(following, model["baseline"], target))
        after = f"{following.get('label') or following['name']} at {point}, not enough for the target"
    check = traffic_check(capacity_calc.conditional_limit(component, model["baseline"], target), component)
    if component["type"] == "cpu" and component.get("basis") != "measured":
        check += " Measure CPU seconds per request at peak."
    return title, check, after


def mentioned(text, components):
    """(the first modelled component a card line names, problem with how it names it). A card uses a
    component's plain label; the name model.json gives it is for the model."""
    flat, hits = squash(text), []
    for name, component in components.items():
        for by_name, words in ((False, component.get("label")), (True, name)):
            match = isinstance(words, str) and words.strip() and \
                re.search(rf"(?<!\w){re.escape(squash(words))}(?!\w)", flat, re.I)
            if match:
                hits.append((match.start(), by_name, name))
    if not hits:
        return None, None
    _, by_name, name = min(hits)
    label = components[name].get("label")
    if not by_name:
        return name, None
    if isinstance(label, str) and label.strip():
        return name, f"names '{name}' as model.json's name; use its label '{label}'"
    return name, f"model.json component '{name}' has no label; a card names a component by a plain label"


def people(text):
    """Text reduced for comparing a break point in active users: spaces, case and digit grouping aside."""
    return re.sub(r"(?<=\d),(?=\d)", "", squash(text)).lower()


def first_step(plan):
    steps = plan.get("steps") if isinstance(plan, dict) else None
    return steps[0] if isinstance(steps, list) and steps and isinstance(steps[0], dict) else None


def read_next_plan(out):
    try:
        return load(Path(out), "next.json") if out else None
    except (OSError, ValueError):
        return None  # An unavailable what-if plan supplies no billing or capacity evidence.


def provider(step, name):
    """The step's provided_by entry for one component (the inner object alone when exactly one is raised)."""
    given = step.get("provided_by") or {}
    if isinstance(given, dict):
        given = given.get(name, given)
    return given if isinstance(given, dict) else None


def existing_capacity(step, component):
    """The setting's new limit is fully supplied by hosts already paid for in this step."""
    name = component["name"]
    changes = step.get("changes") or {}
    if (not isinstance(changes, dict) or component["type"] not in PAID_TYPES or set(changes) != {name}
            or step.get("add_components")):
        return False
    given = provider(step, name)
    if given is None or not isinstance(changes[name], dict):
        return False
    units, count, limit = given.get("units_per_host"), given.get("count"), changes[name].get("limit")
    return (number(units) and units > 0 and number(limit) and limit > 0 and number(count) and count > 0
            and number(given.get("existing_count")) and given["existing_count"] == count and units * count >= limit)


def zero_rate(price):
    """True when the verified tariff charges zero at every quantity."""
    if "tiers" not in price:
        return price.get("unit_price") == 0
    tiers = price["tiers"]
    return bool(tiers) and tiers[-1].get("up_to") is None and all(t["unit_price"] == 0 for t in tiers)


def setting_delta(plan, component, verified):
    """Price this setting from the billed quantities before and after the change."""
    step = first_step(plan)
    name = component["name"]
    if (not step or not isinstance(step.get("changes"), dict) or set(step["changes"]) != {name}
            or not isinstance(step["changes"][name], dict) or step.get("add_components")
            or step.get("remove_components")):
        return None
    billed = provider(step, name) or {}
    ref, refs = billed.get("price_ref"), step.get("price_refs")
    if not ref and not refs and existing_capacity(step, component):
        return 0
    if not isinstance(ref, str) or not isinstance(refs, list) or ref not in refs:
        return None
    currency = str(plan.get("currency") or "USD").upper()
    for cited in refs:
        price = verified.get(cited) if isinstance(cited, str) else None
        if not price or str(price.get("currency")).upper() != currency:
            return None
        if cited != ref and not zero_rate(price):
            return None  # The step also cites a charge with no billed quantity.
    price = verified[ref]
    if zero_rate(price):
        return 0

    # Usage prices need separate demand evidence. Only a recurring price converts these counts to a monthly bill.
    period = re.fullmatch(r"(?:per\s+)?(?:[a-z]+(?:\s+per\s+|[-/\s]+))?(month|mo|hour|hr)s?",
                          str(price.get("unit") or "").strip(), re.I)
    if not period:
        return None
    if existing_capacity(step, component):
        return 0
    before, after, size = billed.get("existing_count"), billed.get("count"), billed.get("units_per_host")
    limit = step["changes"][name].get("limit")
    if not (number(before) and before >= 0 and number(after) and after >= 0 and number(size) and size > 0
            and number(limit) and math.isclose(before * size, component["limit"]) and math.isclose(after * size, limit)):
        return None
    periods = capacity_calc.HOURS_PER_MONTH if period[1].lower() in ("hour", "hr") else 1
    tiers = price.get("tiers")
    if tiers:
        _, old_cost = capacity_calc._tiered(before * periods, tiers)
        _, new_cost = capacity_calc._tiered(after * periods, tiers)
        if not number(old_cost) or not number(new_cost):
            return None
        delta = new_cost - old_cost
    else:
        rate = price.get("unit_price")
        if not number(rate) or rate < 0:
            return None
        delta = (after - before) * periods * rate
    return delta if number(delta) else None


def monthly_amount(delta, currency):
    """Show cents, retaining sub-cent precision when a nonzero bill would otherwise read as zero."""
    places = max(2, -math.floor(math.log10(abs(delta)))) if delta else 2
    return f"{currency} {delta:,.{places}f}"


def plan_match(at, subject, component, decision, fields, plan, verified=None, filename="plan.json"):
    """Card against the step that establishes its component, new limit and monthly cost."""
    step = first_step(plan)
    if step is None or decision not in CHANGES:
        return []
    changes = step.get("changes") if isinstance(step.get("changes"), dict) else {}
    touched = list(changes) + [c.get("name") for c in step.get("add_components") or [] if isinstance(c, dict)]
    if subject not in touched:
        return [f"{at} is about '{subject}' but {filename} step 1 changes "
                + (", ".join(f"'{name}'" for name in touched) or "no component")
                + "; the card and the plan must make the same first change"]
    failures, change = [], fields.get("Change", "")
    limit = (changes.get(subject) or {}).get("limit") if isinstance(changes.get(subject), dict) else None
    if number(limit):
        spans = list(CODE_SPAN.finditer(change))
        rest = CODE_SPAN.sub("", change, count=1) if spans and CITATION.match(spans[0][2].strip()) else change
        given = []
        if decision == "change a setting" and len(spans) >= 4:
            # The four fields describe the setting. Only its resulting capacity can establish a priced limit.
            rest = change[spans[3].end():]
            try:
                old, new = (float(span[2].replace(",", "")) for span in spans[2:4])
                given.append(component["limit"] * new / old)
                if old == component["limit"] or old in (component.get("limit_factors") or []):
                    rest = ""  # The model establishes the conversion from the setting to the total.
            except (ValueError, ZeroDivisionError):
                pass
        given.extend(float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", rest))
        if not any(math.isclose(limit, value, rel_tol=1e-9) for value in given):
            failures.append(f"{at} Change does not give the new limit {filename} step 1 sets for '{subject}': {limit:g}")
    delta, cost = money(step, "monthly_cost_delta"), fields.get("Cost", "")
    cur = str(plan.get("currency") or "USD").upper()
    if decision == "change a setting":
        declared = delta
        delta = setting_delta(plan, component, verified or {})
        if number(delta) and number(declared) and monthly_amount(declared, cur) != monthly_amount(delta, cur):
            failures.append(f"{at} {filename} step 1 declares {monthly_amount(declared, cur)} per month, "
                            f"but the billing evidence gives {monthly_amount(delta, cur)} per month")
    amounts = [float(a.replace(",", "")) for a in re.findall(r"[-+]?\d[\d,]*(?:\.\d+)?", cost)]
    step_cost = monthly_amount(delta, cur) if number(delta) else "unknown"
    card_cost = monthly_amount(amounts[0], cur) if amounts and number(amounts[0]) else "unknown"
    if cost and (card_cost != step_cost or (amounts and not number(amounts[0]))):
        failures.append(f"{at} Cost '{cost}' is not {filename} step 1's monthly cost: {step_cost}")
    return failures


def top_driver(component):
    """(endpoint, share of demand) when one endpoint drives at least DRIVER_SHARE of the component, else None."""
    drivers = component.get("drivers") or []
    top = drivers[0] if drivers and isinstance(drivers[0], dict) else None
    return (top["endpoint"], top["share_of_demand"]) if top and top.get("share_of_demand", 0) >= DRIVER_SHARE else None


def still_failing(model, next_plan, subject, following):
    """[(name, component)] that fail at the target once card 1's change is made: from out/next.json (the change
    as a one-step plan) when it applies, otherwise the Next limit component when it already fails there."""
    try:
        after = capacity_calc.apply_step(model["components"], first_step(next_plan), 1)
        changed = {**model, "components": after}
        rows = target_rows(changed)
        comps = {c["name"]: c for c in changed["components"]}
        return [(name, comps[name]) for name, row in rows.items() if row["status"] == "fail"]
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        pass
    if not following or following == subject:
        return []
    rows = target_rows(model) or {}
    comps = {c["name"]: c for c in model["components"]}
    return [(following, comps[following])] if (rows.get(following) or {}).get("status") == "fail" else []


def _names(names):
    """Environment variable names for a card: `A`, `A` and `B`, `A`, `B` and `C`."""
    spans = [f"`{n}`" for n in names]
    return spans[0] if len(spans) == 1 else f"{', '.join(spans[:-1])} and {spans[-1]}"


def _code(text):
    """text as one inline code span, with a longer fence when it holds a backtick."""
    fence = "``" if "`" in text else "`"
    pad = " " if fence == "``" else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def telemetry_in(repo, out=None):
    """Repository files that send application telemetry (a metrics, tracing or APM client), by path."""
    repo = Path(repo)
    found = []
    for path, rel in walk_repo(repo, Path(out).resolve() if out else repo / ".scale-plan"):
        if path.suffix.lower() in CODE_SUFFIXES and path.stat().st_size < 1_000_000:
            if TELEMETRY_CODE.search(path.read_text(errors="replace")):
                found.append(rel.as_posix())
    return found


def guessed_load(base, repo=None, out=None):
    """Judge the value used in the model independently of the repository's instrumentation."""
    return (base or {}).get("status", "unknown") in ("assumed", "unknown")


def fails_today(base, component):
    """Check the selected component's earliest break against today's data or traffic in the same units."""
    if not component or component.get("basis") == "measured" or guessed_load(base):
        return False, None
    earliest = capacity_calc._variant(component, "low")
    if component["type"] == "storage":
        current, low = base.get("data_gb"), capacity_calc.break_point(earliest, base)
    else:
        current, low = base["load"], capacity_calc._rank(earliest, base)
    return bool(number(low) and number(current) and 0 < current and low <= current), low


GUESSED_INPUTS = ("hold_ms", "cpu_ms", "per_request", "hit_ratio")


def check_guessed_ranges(model, repo, out, where="model.json"):
    """On a guessed load (see guessed_load), every assumed or theoretical input that sets a break point carries a
    low and high: with the load itself a guess, a single value hides how far the answer can move."""
    if not guessed_load(model.get("baseline") or {}):
        return []
    failures = []
    for c in model.get("components") or []:
        if not isinstance(c, dict) or c.get("basis") not in ("assumed", "theoretical"):
            continue
        ranges = c.get("ranges") or {}
        bare = [k for k in GUESSED_INPUTS if k in c and k not in ranges]
        if bare:
            failures.append(f"{where} component '{c.get('name', '?')}': {', '.join(bare)} "
                            f"{'is' if len(bare) == 1 else 'are'} {c['basis']} with no low and high, and the load "
                            "is a guess; give each a range")
        # A count read from the code may be certain (equal ends); a time or a ratio that is guessed may not.
        flat = [k for k in GUESSED_INPUTS if k != "per_request" and isinstance(ranges.get(k), dict)
                and ranges[k].get("low") == ranges[k].get("high")]
        if flat:
            failures.append(f"{where} component '{c.get('name', '?')}': the range of {', '.join(flat)} has equal "
                            "ends, which is a single guessed value; give the low and high it could really be")
    return failures


def flip_reason(robust, components):
    """What the assumed ranges change about the action, in words for a card failure."""
    def name(n):
        return (components.get(n) or {}).get("label") or n

    def plan(p):
        return "keep" if p["action"] == "keep" else f"{p['intervention']} on '{name(p['component'])}'"
    d = robust.get("deciding_input")
    if d:
        unit = f" {d['unit']}" if d["unit"] else ""
        return (f"with '{name(d['component'])}' {d['input']} {d['direction']} {d['threshold']:g}{unit} the action is "
                f"{plan(d['changes_to'])}, not {plan(robust['cases'][0])}")
    what = [w for w, k in (("the first failure", "first_failure_changes"), ("whether the target is met",
                                                                            "target_ready_changes"),
                           ("the best fix", "intervention_changes")) if robust.get(k)]
    return " and ".join(what or ["the action"]) + " changes across the assumed ranges"


def measure_first_errors(at, check, repo, out, robust, components, conditional=None):
    """What a measure-first card's Check first is missing: a threshold, an observation window, where the metric
    is read (or, when the repository sends no telemetry to the tool it names, what to instrument), and for the
    first card, the input that decides it and the threshold the calculator finds for that input."""
    if not check or PLACEHOLDER.search(check):
        return []
    errors = []
    if conditional and conditional["today"] is not None:
        _, threshold = conditional_points(conditional)
        if not stated(check, threshold):
            errors.append(f"{at} Check first must give today's measurement threshold of {threshold} for the "
                          "relative target")
    if not conditional and not THRESHOLD.search(check):
        errors.append(f"{at} Check first needs the threshold that confirms or clears the problem: a number and "
                      "above, below, over, under, at least or at most")
    if not WINDOW.search(check):
        errors.append(f"{at} Check first must give the observation window (for example over the daily peak hour, "
                      "or over 7 days)")
    tool = APP_TELEMETRY.search(check)
    if tool and not INSTRUMENT.search(check) and not telemetry_in(repo, out):
        errors.append(f"{at} Check first reads '{tool.group(1)}', but the repository sends nothing there; say what to "
                      "instrument (a timer, counter or log line around the code that decides it) and where to read it")
    elif not SOURCE.search(check) and not INSTRUMENT.search(check):
        errors.append(f"{at} Check first must say where to read the metric, or what to instrument when nothing "
                      "records it")
    d = (robust or {}).get("deciding_input")
    if d:
        label = (components.get(d["component"]) or {}).get("label") or d["component"]
        words, hint = METRIC_WORDS.get(d["input"], (re.escape(d["input"]), d["input"]))
        if not re.search(words, check, re.I):
            errors.append(f"{at} Check first must measure what decides it: {d['input']} of '{label}' ({hint})")
        given = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", check)]
        given += [g / 100 for g in given] if d["input"] == "hit_ratio" else []
        if not any(math.isclose(g, d["threshold"], rel_tol=0.1) for g in given):
            unit = f" {d['unit']}" if d["unit"] else ""
            errors.append(f"{at} Check first must state the threshold that flips the decision: {d['direction']} "
                          f"{d['threshold']:.3g}{unit} of {d['input']} for '{label}'")
    return errors


def card_draft(model, result, out=None, plan=None, prices=None, repo=None):
    """decision.md for the first failure at model.json's target, as far as the calculator decides it: the
    decision type, the Why line (label, break point as the checker wants it, where the limit comes from), the
    Cost and, when an earlier run sits next to `out`, the Since last run line. Change (for a change or an
    addition), Check first and Next limit after this are left as <fill: ...> placeholders, which check_card
    fails until they are written. `result` is capacity_calc.analyze(model). Raises ValueError when there is no
    target, no modelled first failure, or no single decision the checker would accept."""
    normal = json.loads(json.dumps(model))
    capacity_calc.validate_model(normal)
    rows = {end: target_rows(normal, end) for end in (None, "low", "high")}
    if rows[None] is None:
        raise ValueError("model.json has no target; set the load the decision is for")
    target, base = result["target"], normal["baseline"]
    first = capacity_calc.target_subject(target, result["first_failure"].get("component"))
    if not first:
        raise ValueError("no first failure is modelled; write the card by hand")
    component = next(c for c in normal["components"] if c["name"] == first)
    label = component.get("label")
    if not (isinstance(label, str) and label.strip()):
        raise ValueError(f"model.json component '{first}' has no label; a card names it by its label")
    row = rows[None][first]
    counted = "users" in base
    today, _ = fails_today(base, component)
    robust = result.get("robustness")
    flips = bool(robust and robust["action_changes"])
    guessed = guessed_load(base)
    defaults = env_defaults(component)
    step = first_step(plan)
    if today or flips or guessed or defaults:
        decision = "measure first"
    else:
        allowed, reason = decision_for(first, rows, base.get("status"))
        over = [n for n, r in rows[None].items() if r["status"] != "ok"]
        risky = [n for n, r in rows["low"].items() if r["status"] == "fail"]
        if "keep" in allowed and not over and not risky:
            decision = "keep"
        elif set(CHANGES) <= allowed and not step and rows[None][first]["status"] == "fail" \
                and top_driver(component):
            decision = "change the code"  # one endpoint drives at least half its demand: cutting that is the fix
        elif {"change a setting", "add capacity"} <= allowed:
            # A provisioned rate limit can be billed per configured unit on the same resource.
            supply = provider(step, first) if step else None
            per_unit = component["type"] == "throughput" and (supply or {}).get("units_per_host") in (None, 1)
            adds = step and (step.get("add_components") or
                             (step.get("provided_by") and not per_unit and not existing_capacity(step, component)))
            by_setting = component.get("limit_basis", "evidence") == "evidence"
            decision = "add capacity" if (adds if step else not by_setting) else "change a setting"
        elif allowed == {"measure first"} or (allowed - {"keep"} == {"measure first"}):
            decision = "measure first"
        else:
            raise ValueError(f"'{first}' {reason}, but another component is over the warn level at the target; "
                             "write the card by hand")
    # The break point exactly as check_card compares it.
    options = break_points(component, base)
    split = target["load_factor"] != target["data_factor"]
    if split:
        phrase, _ = conditional_points(row["conditional_limit"])
    elif counted and row.get("break_users") is not None:
        phrase = capacity_calc.fmt_users(row["break_users"], row.get("break_users_range"))
    elif component["type"] == "storage":
        phrase = " to ".join(options[1])
    else:
        phrase = " to ".join(options[0] or options[1])
    goal = target["name"] if counted else capacity_calc.fmt_point(target["load"], target["load_unit"])
    if not counted and base["status"] in ("measured", "user-provided"):
        peak = capacity_calc.fmt_point(base["load"], base["load_unit"])
        origin = f" from {base['source']}" if base["status"] == "measured" else ""
        goal += f" ({target['load_factor']:g}x the {base['status']} baseline of {peak}{origin})"
    if split and target["data_gb"] is not None:
        goal += f" and {capacity_calc.fmt_point(target['data_gb'], 'GB')} ({target['data_factor']:g}x data)"
    opening = f"{label} is the first limit, at {phrase}" if decision == "keep" else f"{label} breaks first at {phrase}"
    basis = component.get("limit_basis", "evidence")
    evidence = [e for e in component.get("evidence") or [] if isinstance(e, dict) and e.get("quote")]
    if basis == "assumed":
        source = f"Its limit of {component['limit']:g} is assumed."
    elif basis == "documented":
        source = f"Its limit comes from {component.get('source_url', '')}."
    elif evidence:
        source = f"{_code(evidence[0]['cite'])} sets {_code(' '.join(evidence[0]['quote'].split()))}."
    else:
        raise ValueError(f"'{first}' has no evidence quote to cite; add one or mark its limit_basis")
    driver = top_driver(component)
    drives = f" {driver[0]} holds {driver[1]:.0%} of its demand." if driver else ""
    deciding = (robust or {}).get("deciding_input") if flips else None
    comps = {c["name"]: c for c in normal["components"]}
    decides = ""
    if deciding:
        unit = f" {deciding['unit']}" if deciding["unit"] else ""
        owner = comps[deciding["component"]].get("label") or deciding["component"]
        decides = (f" The assumed {deciding['input']} of {owner} decides it: {deciding['direction']} "
                   f"{deciding['threshold']:.3g}{unit} the action changes.")
    elif flips:
        decides = " The assumed ranges change the action."
    if defaults:
        source += (f" That is the code's default; the deployment's {_names(defaults)} may set another, so the limit "
                   "is not known.")
    if guessed:
        conditional = rows[None][first]["conditional_limit"]
        phrase, _ = conditional_points(conditional)
        factors = f"{target['load_factor']:g}x traffic"
        if component["type"] == "storage" or target["data_factor"] != target["load_factor"]:
            factors += f" and {target['data_factor']:g}x data"
        limit = phrase if phrase == "no modeled limit" else f"a modeled limit of {phrase}"
        why = f"For the conditional {factors} target, {label} has {limit}. Today's peak traffic is unknown.{drives} {source}"
    elif split:
        why = (f"{label} reaches {row['utilization']:.0%} of its limit at the target of {goal}. "
               f"Its modeled limit at that target is {phrase}.{drives}{decides} {source}")
    else:
        why = f"{opening}; the target is {goal}.{drives}{decides} {source}"
    if decision == "change a setting" or (decision in CHANGES and step):
        cost_plan = plan
        if decision == "change a setting":
            if not step:
                cost_plan = read_next_plan(out)
            checked = check_prices.verify_prices(prices, None, Path(out) / "pages")["entries"] if prices and out else []
            delta = setting_delta(cost_plan, component, {e["id"]: e for e in checked if e["verified_live"]})
        else:
            delta = money(step, "monthly_cost_delta")
        currency = str(cost_plan.get("currency") or "USD").upper() if isinstance(cost_plan, dict) else "USD"
        cost = f"{monthly_amount(delta, currency)} per month" if number(delta) else "unknown"
    else:
        cost = "unknown" if decision == "add capacity" else "USD 0.00 per month"
    change = {"change a setting": "<fill: `path:line` `setting` from `old value` to `new value`>",
              "add capacity": "<fill: the exact resource to add: type, size, count>",
              "change the code": f"<fill: `path:line` of the code behind {driver[0] if driver else 'the top driver'} and "
                                 "what the change does to its demand>"}.get(decision, "none")
    if guessed:
        check_hint = traffic_check(conditional, component)
        if component["type"] == "cpu" and component.get("basis") != "measured":
            check_hint += " Measure CPU seconds per request at peak."
    elif deciding:
        hint = METRIC_WORDS.get(deciding["input"], ("", deciding["input"]))[1]
        unit = f" {deciding['unit']}" if deciding["unit"] else ""
        owner = comps[deciding["component"]].get("label") or deciding["component"]
        live = " from the running system, not a load test" if today else ""
        check_hint = (f"<fill: {hint} for {owner}{live}, where to read it (or what to instrument when nothing records it), "
                      f"over what window, and the threshold: {deciding['direction']} {deciding['threshold']:.3g}{unit} "
                      "changes the action>")
    else:
        check_hint = None
    if defaults:
        deployed = (f"the deployed values of {_names(defaults)} (the running process's environment or its "
                    f"deployment config) and the limit of {label} they give")
        if guessed:
            check_hint += f" Check {deployed}."
        else:
            check_hint = (check_hint[:-1] + f"; and {deployed}>" if check_hint else
                          f"<fill: {deployed}, and the threshold: a limit under "
                          f"{component['limit'] * rows[None][first]['utilization']:.3g} fails at the target>")
    check = check_hint or ("<fill: the CPU measurement that replaces the assumed CPU time (container CPU seconds per request at "
             "peak), and the number above which the decision reverses>"
             if component["type"] == "cpu" and component.get("basis") != "measured" else
             "<fill: one measurement the running system already gives (not a load test), where to read it (or what to "
             "instrument when nothing records it), over what window, and the number above or below which the decision "
             "reverses>" if decision == "measure first" else
             "<fill: one measurement, how to get it, and the result that would reverse this decision>")
    after = f"{label} at {phrase}" if decision == "keep" else (
        "<fill: the label and break point capacity_calc.py prints for the change written as a one-step plan in next.json>")
    if guessed:
        after = "unknown until today's load is known"
    if decision == "add capacity":
        proposal = proposed_capacity_fields(normal, step or first_step(read_next_plan(out)), component, target)
        if proposal:
            change, check, after = proposal
    lines = [f"## Decision: {decision}", f"- **Why:** {why}", f"- **Change:** {change}", f"- **Cost:** {cost}",
             f"- **Check first:** {check}", f"- **Next limit after this:** {after}"]
    text = "\n".join(lines) + "\n"
    previous = compare_runs.previous_run(out) if out else None
    if previous:
        new = {"model.json": model, "capacity.json": result, "plan.json": plan, "prices.json": prices,
               "decision.md": text}
        text += f"- **Since last run:** {compare_runs.compare(previous, out, new)['since_last_run'].removeprefix('Since last run: ')}\n"
    return text


def check_card(repo, out, model, text, fresh, priced, plan=None):
    """decision.md against the calculator, the source and the plan: each card's decision type, the break point
    it states (in active users when the model has them), its quoted citation, the old value of the setting it
    changes, its fields and its length; and card 1 against plan.json step 1 when there is a plan."""
    where = "decision.md"
    cards, stray = parse_cards(text)
    failures = [f"{where} has text outside a card: '{stray[0][:60]}'"] if stray else []
    failures += [f"{where} still has the placeholder '{m.group(0)[:60]}' from decision.draft.md; write that field"
                 for m in PLACEHOLDER.finditer(text)]
    if not cards:
        return failures + [f"{where} has no card; start one with '## Decision: ' and one of: {', '.join(DECISIONS)}"], {}
    if len(cards) > MAX_CARDS:
        failures.append(f"{where} has {len(cards)} cards; at most {MAX_CARDS} (one decision, up to two further)")
    computed = {"cards": [], "previous_run": None}
    try:
        normal = json.loads(json.dumps(model))
        capacity_calc.validate_model(normal)
        rows = {end: target_rows(normal, end) for end in (None, "low", "high")}
    except (ValueError, KeyError, TypeError, AttributeError):
        normal, rows = None, None  # the rejected model is reported by the capacity checks
    if rows and rows[None] is None:
        failures.append("model.json has no target; a decision card needs the load the decision is for")
    components = {c["name"]: c for c in normal["components"]} if normal else {}
    base = normal["baseline"] if normal else {}
    target = fresh[0].get("target") if fresh else None
    first = capacity_calc.target_subject(target, fresh[0]["first_failure"].get("component")) if target else None
    counted = "users" in base
    judged = bool(rows and rows[None])
    robust = fresh[0].get("robustness") if fresh else None
    guessed = bool(base) and guessed_load(base)
    urgent = {first} | ({n for n, row in rows["low"].items() if row["status"] == "fail"} if judged else set())
    subjects = []
    next_plan = read_next_plan(out) if cards[0]["decision"] in CHANGES else None
    for n, card in enumerate(cards[:MAX_CARDS], 1):
        at, fields, decision = f"{where} card {n}", card["fields"], card["decision"]
        words = sum(1 for word in card["text"].split() if re.search(r"\w", word))
        if words > MAX_CARD_WORDS:
            failures.append(f"{at} has {words} words; at most {MAX_CARD_WORDS}")
        if decision not in DECISIONS:
            failures.append(f"{at} decision '{decision}' is not one of: {', '.join(DECISIONS)}")
        for label in CARD_FIELDS[:-1]:
            if not fields.get(label):
                failures.append(f"{at} has no '{label}' line")
        why = re.sub(r"[*`]", "", fields.get("Why", ""))
        subject, naming = mentioned(why, components)
        today, low = fails_today(base, components.get(subject))
        defaults = env_defaults(components[subject]) if subject else []
        row = rows[None][subject] if judged and subject else {}
        target_limit = row.get("conditional_limit")
        computed["cards"].append({"decision": decision, "component": subject, "words": words})
        rate = RATE.search(re.sub(r"[*`]", "", card["text"])) if counted else None
        if rate:
            failures.append(f"{at} states a rate ('{squash(rate.group(0))}'); with baseline.users a card gives break "
                            "points in active users only")
        if components and subject is None:
            failures.append(f"{at} Why does not name a modelled component by its label in model.json")
        elif naming:
            failures.append(naming if naming.startswith("model.json") else f"{at} Why {naming}")
        if subject:
            # The number, as the calculator gives it: storage in GB; with baseline.users, active users to two
            # significant figures; otherwise the break point or both ends of its range.
            options = break_points(components[subject], base)
            if target_limit:
                phrase, _ = conditional_points(target_limit)
                if not stated(why, phrase):
                    failures.append(f"{at} Why must identify the target's modeled limit for '{subject}': {phrase}")
                if guessed and decision == "measure first" and not re.search(
                        r"\b(?:if|conditional|hypothetical|assumed|assuming|unknown|unmeasured|would|depends)\b",
                        CODE_SPAN.sub("", fields.get("Why", "")), re.I):
                    failures.append(f"{at} Why must qualify the target as conditional on today's traffic")
            elif components[subject]["type"] == "storage":
                if options[1] and not all(stated(why, point) for point in options[1]):
                    failures.append(f"{at} Why does not state the break point of '{subject}' in GB as capacity_calc.py "
                                    f"prints it: '{' to '.join(options[1])}'")
            elif not counted and any(options) \
                    and not any(option and all(stated(why, point) for point in option) for option in options):
                failures.append(f"{at} Why does not state the break point of '{subject}' as capacity_calc.py prints "
                                f"it: '{' to '.join(options[0] or options[1])}'")
            if counted and not target_limit and row.get("break_users") is not None:
                phrase = capacity_calc.fmt_users(row["break_users"], row.get("break_users_range"))
                if people(phrase) not in people(why):
                    failures.append(f"{at} Why does not state the break point of '{subject}' in active users as "
                                    f"capacity_calc.py words it: '{phrase}'")
            if subject in subjects:
                failures.append(f"{at} is about '{subject}' again; further cards are for independent decisions")
            subjects.append(subject)
            if n == 1 and first and subject not in urgent:
                failures.append(f"{at} is about '{subject}'; the first card is about the first failure '{first}' "
                                "or a component that can fail at the target")
        if n == 1 and today and decision in DECISIONS:
            storage = components[subject]["type"] == "storage"
            unit = "GB" if storage else base["load_unit"]
            current = base["data_gb"] if storage else base["load"]
            check = fields.get("Check first", "")
            if decision != "measure first":
                failures.append(
                    f"{at} decision '{decision}' does not match capacity.json: the low end of the first failure's range "
                    f"({capacity_calc.fmt_point(low, unit)}) is at or below today's load "
                    f"({capacity_calc.fmt_point(current, unit)}), so the model cannot say the system works now; "
                    "the decision is measure first")
            elif LOAD_TEST.search(check):
                failures.append(f"{at} Check first must name a measurement from the running system, not a load test: "
                                "the model cannot say the system works at today's load")
        elif guessed and decision in DECISIONS and decision != "measure first":
            failures.append(f"{at} decision '{decision}' rests on a guessed load: baseline.status is "
                            f"{base.get('status')}; the decision is measure first until a measured or user-provided "
                            "baseline establishes today's traffic")
        elif n == 1 and defaults and decision in DECISIONS:
            if decision != "measure first":
                failures.append(f"{at} decision '{decision}' rests on the code's defaults: the limit of '{subject}' is what "
                                f"the code falls back to when {', '.join(defaults)} "
                                f"{'is' if len(defaults) == 1 else 'are'} not set, and the deployment may set another; "
                                "the decision is measure first, and Check first reads their deployed values")
        elif n == 1 and subject and robust and robust["action_changes"] and decision in DECISIONS \
                and decision != "measure first":
            failures.append(f"{at} decision '{decision}' does not hold across the assumed ranges: "
                            f"{flip_reason(robust, components)}; the decision is measure first")
        elif subject and judged and decision in DECISIONS:
            allowed, reason = decision_for(subject, rows, base.get("status"))
            over = [f"{name} at {row['utilization']:.0%}" for name, row in rows[None].items() if row["status"] != "ok"]
            risky = [name for name, row in rows["low"].items() if row["status"] == "fail"]
            if decision == "keep" and n > 1:
                failures.append(f"{at} decision 'keep' belongs on the first card only")
            elif decision == "keep" and (over or risky):
                failures.append(f"{at} decision 'keep' does not match capacity.json: every modelled component must "
                                "stay under the warn level at the target, and " + (
                                    ", ".join(over) + " of its limit" if over else
                                    f"{', '.join(risky)} can fail there at the low end of an assumed input"))
            elif decision not in allowed:
                failures.append(f"{at} decision '{decision}' does not match capacity.json: '{subject}' {reason}; "
                                f"the decision is {' or '.join(sorted(allowed))}")
        # The citation: `path:line` then the quoted text, each in backticks, checked like model evidence. Only a
        # limit that comes from the code has one: a documented limit gives its source, an assumed one says so.
        spans = [span.strip() for _, span in CODE_SPAN.findall(fields.get("Why", ""))]
        cite = next((i for i, span in enumerate(spans[:-1]) if CITATION.match(span)), None)
        basis = components[subject].get("limit_basis", "evidence") if subject else "evidence"
        if basis in ("assumed", "documented"):
            url = str(components[subject].get("source_url") or "")
            if cite is not None:
                failures.append(f"{at} Why cites a file, but the limit of '{subject}' is {basis}; "
                                + ("say it is assumed" if basis == "assumed" else "give its source_url")
                                + " and cite no file")
            elif basis == "assumed" and "assumed" not in why.lower():
                failures.append(f"{at} Why must say the limit of '{subject}' is assumed")
            elif basis == "documented" and (not url or url not in fields.get("Why", "")):
                failures.append(f"{at} Why must give the source of the documented limit of '{subject}': {url}")
        elif fields.get("Why") and cite is None:
            failures.append(f"{at} Why needs one citation: `path:line` and then the quoted text, each in backticks")
        elif cite is not None:
            error = evidence_error(repo, {"cite": spans[cite], "quote": spans[cite + 1]})
            if error:
                failures.append(f"{at} Why: {error}")
        change = fields.get("Change", "")
        if decision == "change a setting" and change:
            parts = [span.strip() for _, span in CODE_SPAN.findall(change)]
            if len(parts) < 4 or not CITATION.match(parts[0]):
                failures.append(f"{at} Change needs `path:line`, the `setting`, its `old value` and the `new value`, "
                                "each in backticks")
            else:
                (path, name, old, new), (error, line) = parts[:4], cited_text(repo, parts[0])
                if error:
                    failures.append(f"{at} Change: {error}")
                elif name not in line or not re.search(rf"(?<![\w.]){re.escape(old)}(?![\w.])", line):
                    failures.append(f"{at} Change: '{name}' with the old value '{old}' is not on {path}")
                if old == new:
                    failures.append(f"{at} Change: the new value is the old value")
        elif decision == "add capacity" and NOTHING.match(change):
            failures.append(f"{at} Change must name the exact resource to add")
        elif decision == "change the code" and change:
            parts = [span.strip() for _, span in CODE_SPAN.findall(change)]
            words = [w for w in CODE_SPAN.sub(" ", change).split() if re.search(r"[A-Za-z]", w)]
            if not parts or not CITATION.match(parts[0]):
                failures.append(f"{at} Change needs the `path:line` of the code to change, in backticks, and what "
                                "changes there")
            else:
                error, _ = cited_text(repo, parts[0])
                if error:
                    failures.append(f"{at} Change: {error}")
                elif len(words) < 3:
                    failures.append(f"{at} Change must say what the code change does, not only where")
        elif decision == "keep" and change and not NOTHING.match(change):
            failures.append(f"{at} decision 'keep' changes nothing; Change must be 'none'")
        cost = fields.get("Cost", "")
        amounts = [float(a.replace(",", "")) for a in re.findall(r"[-+]?\d[\d,]*(?:\.\d+)?", cost)]
        if cost and not amounts and "unknown" not in cost.lower():
            failures.append(f"{at} Cost must be a monthly amount or 'unknown'")
        elif decision == "change a setting" and amounts and not (
                n == 1 and (first_step(plan) or first_step(next_plan))):
            failures.append(f"{at} Cost needs billing evidence for this setting change in its plan step; write 'unknown'")
        elif any(amounts) and not priced:
            failures.append(f"{at} Cost states an amount but this run has no verified price in prices.json; "
                            "write 'unknown'")
        cpu_guess = subject and components[subject]["type"] == "cpu" and components[subject].get("basis") != "measured"
        if cpu_guess and fields.get("Check first") and not re.search(r"\bcpu\b", fields["Check first"], re.I):
            failures.append(f"{at} Check first must name the CPU measurement that replaces the assumed CPU time "
                            "(for example container CPU seconds per request at peak)")
        if decision == "measure first":
            failures += measure_first_errors(at, fields.get("Check first", ""), repo, out,
                                             robust if n == 1 and not guessed else None, components,
                                             target_limit if guessed else None)
            unread = [name for name in defaults if n == 1 and fields.get("Check first")
                      and not PLACEHOLDER.search(fields["Check first"]) and name not in fields["Check first"]]
            if unread:
                failures.append(f"{at} Check first must read the deployed value of {', '.join(unread)}: the limit of "
                                f"'{subject}' is the code's default for it")
        if fields.get("Check first") and NOTHING.match(fields["Check first"]):
            failures.append(f"{at} Check first must name one measurement and the result that would reverse the decision")
        after = re.sub(r"[*`]", "", fields.get("Next limit after this", ""))
        following, naming = mentioned(after, components)
        if naming:
            failures.append(naming if naming.startswith("model.json") else f"{at} Next limit after this {naming}")
        elif after and components and not following and not NOTHING.match(after) and "unknown" not in after.lower():
            failures.append(f"{at} Next limit after this must name a modelled component by its label, or say none "
                            "or unknown")
        if n == 1 and subject:
            verified = priced if isinstance(priced, dict) else {}
            if decision == "change a setting" and not first_step(plan):
                if amounts or setting_delta(next_plan, components[subject], verified) is not None:
                    failures += plan_match(at, subject, components[subject], decision, fields, next_plan,
                                           verified, "next.json")
            else:
                failures += plan_match(at, subject, components[subject], decision, fields, plan, verified)
        # One endpoint driving most of the demand: the card weighs cutting that demand against raising the limit.
        driver = top_driver(components[subject]) if subject and decision in CHANGES else None
        if driver and squash(driver[0]).lower() not in squash(card["text"]).lower():
            label = components[subject].get("label") or subject
            failures.append(f"{at} '{driver[0]}' holds {driver[1]:.0%} of the demand on '{label}'; name it, and say "
                            "whether cutting its demand (hold time, calls per request) beats raising the limit")
        if n == 1 and subject and judged and decision in CHANGES:
            first_card = (at, card["text"], still_failing(normal, next_plan, subject, following))
    # Card 1's change alone may leave the target unmet: the card says so, or a further card takes it on.
    if "first_card" in locals():
        at, text, failing = first_card
        open_ = [(name, c) for name, c in failing if name not in subjects[1:]]
        if open_ and not SHORTFALL.search(squash(re.sub(r"[*`]", "", text))):
            name, c = open_[0]
            point = " to ".join(break_points(c, base)[0] or break_points(c, base)[1]) or "an unknown point"
            failures.append(f"{at} the change does not reach the target: '{c.get('label') or name}' still fails there "
                            f"(breaks at {point}); say so on the card (for example 'not enough for the target') or add "
                            "a card for it")
    # One line about the previous run, as compare_runs.py prints it, when there is one.
    since = re.sub(r"[*`]", "", cards[0]["fields"].get("Since last run", ""))
    previous = compare_runs.previous_run(out)
    try:
        line = compare_runs.compare(previous, out)["since_last_run"] if previous else None
    except (OSError, ValueError):
        line = None
    if previous and line:
        computed["previous_run"] = str(previous)
        if squash(line.split(":", 1)[1]).rstrip(".").lower() not in squash(since).lower():
            failures.append(f"{where} card 1 needs the line compare_runs.py prints for the previous run: '{line}'")
    elif since:
        failures.append(f"{where} card 1 has a 'Since last run' line but there is no previous run next to this one")
    return failures, computed


CPU_LIMIT_SETTINGS = {"cpu", "cpus", "vcpu", "vcpus"}  # a quota's own key, not a measurement that mentions CPU


def cpu_limits(repo, out=None):
    """CPU limits scan_repo finds in the repository: a cpu or cpus setting outside recorded metrics, and not a
    Kubernetes-style request (a scheduling hint, not a quota)."""
    import scan_repo  # scan_repo imports this module
    found = []
    for c in scan_repo.scan(repo, out, ["cpu"])["candidates"]:
        if c["setting"].lower() not in CPU_LIMIT_SETTINGS or METRICS_PATH.search(c["path"]):
            continue
        if re.search(r"\brequests?\b", c["quote"], re.I):
            continue
        lines = (Path(repo) / c["path"]).read_text(errors="replace").splitlines()
        line = lines[c["line"] - 1]
        indent = len(line) - len(line.lstrip())
        parent = next((p for p in reversed(lines[:c["line"] - 1])
                       if p.strip() and len(p) - len(p.lstrip()) < indent), "")
        if not re.match(r"\s*requests\s*[:=]", parent):
            found.append(c)
    return found


def check_cpu_limits(repo, out, model, where="model.json"):
    """Every CPU limit in the repository is cited by a cpu component: a process with a CPU quota runs out of CPU
    at some rate, and a model without that component cannot say when."""
    cited = set()
    for c in model.get("components") or []:
        if not isinstance(c, dict) or c.get("type") != "cpu":
            continue
        for e in c.get("evidence") or []:
            m = CITATION.match(str(e.get("cite", ""))) if isinstance(e, dict) else None
            if m:
                cited |= {(m.group(1), n) for n in range(int(m.group(2)), int(m.group(3) or m.group(2)) + 1)}
    missing = [c for c in cpu_limits(repo, out) if (c["path"], c["line"]) not in cited]
    if not missing:
        return []
    places = ", ".join(f"{c['path']}:{c['line']} ({c['quote'][:60]})" for c in missing[:4])
    more = f" and {len(missing) - 4} more" if len(missing) > 4 else ""
    return [f"{where}: the repository sets a CPU limit at {places}{more} that no cpu component cites; every "
            "process with a CPU limit gets a cpu component (type cpu, limit in vCPUs, cpu_ms) whose evidence "
            "cites that line"]


def check_cpu(model, deployment, where="model.json"):
    """CPU components: CPU time is not wall time; assumed CPU time carries a range and the measurement that
    replaces it; a quota called verified needs deployment.json to show the live deployment."""
    comps = [c for c in model.get("components", []) if isinstance(c, dict)]
    holds = [(c.get("name", "?"), c["hold_ms"]) for c in comps
             if c.get("type") in ("concurrency", "memory") and number(c.get("hold_ms"))]
    live = isinstance(deployment, dict) and (deployment.get("verified") or {}).get("status") == "verified"
    failures = []
    for c in (c for c in comps if c.get("type") == "cpu"):
        at, cpu = f"{where} cpu component '{c.get('name', '?')}'", c.get("cpu_ms")
        same = next((name for name, hold in holds if number(cpu) and math.isclose(cpu, hold, rel_tol=1e-9)), None)
        if same:
            failures.append(f"{at}: cpu_ms {cpu:g} is the hold time of '{same}'; CPU time is not wall time (a request "
                            "waiting on I/O holds a connection but no CPU): measure CPU seconds per request or "
                            "assume a CPU time with a range")
        if c.get("basis") != "measured":
            missing = [what for what, ok in (("ranges.cpu_ms", "cpu_ms" in (c.get("ranges") or {})),
                                             ("verify_with", str(c.get("verify_with") or "").strip())) if not ok]
            if missing:
                failures.append(f"{at}: CPU time is not measured, so it needs {' and '.join(missing)} (the CPU "
                                "measurement that replaces the assumption)")
        if c.get("quota_status") == "verified" and not live:
            failures.append(f"{at}: quota_status is verified but deployment.json does not show the live deployment "
                            "verified; use configured")
    return failures


def check_contention(model, where="model.json"):
    return [f"{where} concurrency component '{c.get('name', '?')}' is not measured and has no verify_with load test"
            for c in model.get("components", [])
            if c.get("type") == "concurrency" and c.get("basis") != "measured" and not c.get("verify_with")]


def check_costs(prices, plan, pages, since):
    computed, verified = {"freshness": "checked" if since else "not checked (no --since)"}, set()
    currency = {}
    if prices is not None:
        result = check_prices.verify_prices(prices, since, pages)
        verified = {e.get("id") for e in result["entries"] if e["verified_live"]}
        currency = {e.get("id"): str(e.get("currency") or "").upper() for e in result["entries"]}
        computed.update(status=result["status"], unverified=[e.get("id") for e in result["entries"]
                                                               if not e["verified_live"]])
    failures = []
    for i, step in enumerate(plan.get("steps", []), 1):
        delta = money(step, "monthly_cost_delta")
        if isinstance(delta, (int, float)) and not isinstance(delta, bool) and delta != 0 \
                and not verified.intersection(step.get("price_refs") or []) \
                and step.get("cost_status") not in ("unverified", "unknown"):
            failures.append(f"plan.json step {i} costs {delta} but cites no verified price "
                            "and cost_status is not unverified/unknown")
    cited = sorted({currency[ref] for step in plan.get("steps", []) if isinstance(step, dict)
                    for ref in step.get("price_refs") or [] if isinstance(ref, str) and currency.get(ref)})
    if len(cited) > 1:
        failures.append(f"plan.json cites prices in mixed currencies ({', '.join(cited)}); "
                        "step costs cannot be summed and are never converted")
    plan_currency = str(plan.get("currency") or "USD").upper()
    other = [c for c in cited if c != plan_currency]
    if other:
        failures.append(f"plan.json currency {plan_currency} differs from cited price currency "
                        f"{', '.join(other)}; costs are never converted")
    return failures, computed


# Public clouds a price can come from: (name, price source hosts, words a deployment.json host uses for it).
CLOUDS = (("AWS", r"(?:^|\.)(?:amazonaws\.com|aws\.amazon\.com)$", r"\baws\b|amazon|lambda|\bec2\b|\becs\b|fargate|\brds\b"),
          ("Azure", r"(?:^|\.)(?:azure\.com|microsoft\.com)$", r"azure|microsoft"),
          ("Google Cloud", r"(?:^|\.)(?:cloud\.google\.com|googleapis\.com)$",
           r"google|\bgcp\b|cloud run|firebase|\bgke\b|app engine"))
CLOUD_FEEDS = {"aws": "AWS", "azure": "Azure"}  # fetch_prices.py --provider


def check_price_provider(prices, deployment, report):
    """A price from a public cloud the repository does not deploy to is a choice of provider, not a finding:
    REPORT.md says that provider is assumed. Where it runs comes from deployment.json's configured hosts."""
    entries = prices.get("entries") if isinstance(prices, dict) else None
    if not report or not isinstance(entries, list):
        return []
    configured = (deployment or {}).get("configured") if isinstance(deployment, dict) else None
    hosts = " ".join(f"{e.get('host', '')} {e.get('plan_tier', '')}" for e in configured or []
                     if isinstance(e, dict)).lower()
    lines = [squash(line) for line in report.splitlines()]
    failures, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        host = urlparse(str(entry.get("source_url") or "")).hostname or ""
        name = CLOUD_FEEDS.get(str(entry.get("provider") or "").lower()) or next(
            (n for n, sources, _ in CLOUDS if re.search(sources, host)), None)
        if not name or name in seen:
            continue
        seen.add(name)
        words = next(w for n, _, w in CLOUDS if n == name)
        if re.search(words, hosts):
            continue
        if not any(re.search(words, line, re.I) and re.search(r"\bassum", line, re.I) for line in lines):
            failures.append(f"prices.json entry '{entry.get('id')}' prices {name}, but deployment.json names no "
                            f"{name} deployment: the repository does not say where this runs, so REPORT.md must say "
                            f"{name} is an assumed provider, or price the platform the repository deploys to")
    return failures


# Between a `path:line` span and the span it quotes: nothing, an opening bracket, or a verb such as "sets".
QUOTE_GAP = re.compile(r"[ \t]*(?:sets|set|with|reads|says|has|:|=)?[ \t]*\(?[ \t]*")


def check_doc_quotes(repo, docs):
    """In REPORT.md and architecture.md, code right after a `path:line` citation is a quote of those lines,
    checked as model evidence is: copied verbatim, whitespace aside."""
    failures = []
    for where in ("REPORT.md", "architecture.md"):
        text = re.sub(r"^[ \t]*(```|~~~).*?^[ \t]*\1[^\n]*$", "", docs.get(where) or "", flags=re.M | re.S)
        spans = list(CODE_SPAN.finditer(text))
        for cite, quote in zip(spans, spans[1:]):
            if not CITATION.match(cite.group(2).strip()) or CITATION.match(quote.group(2).strip()) \
                    or not QUOTE_GAP.fullmatch(text[cite.end():quote.start()]):
                continue
            error, lines = cited_text(repo, cite.group(2).strip())
            said = squash(quote.group(2))
            if not error and said not in squash(lines):
                failures.append(f"{where} quotes `{said[:80]}` after `{cite.group(2).strip()}`, but that text is not "
                                "in the cited lines; copy it verbatim from the source")
    return failures


def check_timings(run):
    """Stage durations from run.json: {"stages": [{"stage", "start", "end"}]} with UTC ISO times. Reported, never
    a failure: a stage whose times cannot be read gets seconds null and a note."""
    stages = run.get("stages") if isinstance(run, dict) else None
    if not isinstance(stages, list):
        return {"stages": [], "total_seconds": None, "notes": ["run.json has no stages list"]}
    rows, notes = [], []
    for i, stage in enumerate(stages, 1):
        stage = stage if isinstance(stage, dict) else {}
        name, seconds = str(stage.get("stage") or i), None
        try:
            start, end = (check_prices._time(stage.get(key)) for key in ("start", "end"))
            start, end = (t if t.tzinfo else t.replace(tzinfo=timezone.utc) for t in (start, end))
            seconds = (end - start).total_seconds()
            if seconds < 0:
                seconds = None
                notes.append(f"stage '{name}' ends before it starts")
        except (ValueError, TypeError):
            notes.append(f"stage '{name}' has no readable start and end")
        rows.append({"stage": name, "start": stage.get("start"), "end": stage.get("end"), "seconds": seconds})
    known = [r["seconds"] for r in rows if r["seconds"] is not None]
    return {"stages": rows, "total_seconds": sum(known) if known else None, "notes": notes}


def newest_run(out):
    """Newest subfolder of out that holds artifacts, or None. Folders named by a UTC timestamp sort by name
    (rerunning the checker rewrites files in an old run); any other folder by its newest artifact."""
    def age(run):
        stamp = bool(RUN_NAME.fullmatch(run.name))
        return stamp, run.name if stamp else "", max((run / n).stat().st_mtime for n in ARTIFACTS if (run / n).is_file())
    return max((d for d in out.iterdir() if d.is_dir() and any((d / n).is_file() for n in ARTIFACTS)),
               key=age, default=None)


def load(out, name):
    path = out / name
    if not path.exists():
        return None
    text = path.read_text()
    return json.loads(text) if name.endswith(".json") else text


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--since", help="ISO time the analysis started; omit to skip price freshness")
    ap.add_argument("--mode", choices=("full", "card", "quick"), default="full",
                    help="card: the default run, ending in decision.md; quick: the older short-report run. "
                         "Artifacts those runs omit are not required")
    args = ap.parse_args(argv)
    quick, light = args.mode == "quick", args.mode != "full"
    repo, out = Path(args.repo).resolve(), Path(args.out).resolve()
    try:
        if not repo.is_dir() or not out.is_dir():
            raise OSError("--repo and --out must be directories")
        art = {n: load(out, n) for n in ARTIFACTS}
        run = newest_run(out) if all(a is None for a in art.values()) else None
        if run:
            raise OSError(f"{out} holds no artifacts but its subfolders do; --out must be one run directory. "
                          f"Newest run: {run}")
    except (OSError, ValueError) as exc:
        print(f"error: unreadable input: {exc}", file=sys.stderr)
        return 2
    needed = {"quick": ("model.json", "REPORT.md", "capacity.json"),
              "card": ("model.json", "capacity.json", "decision.md")}.get(
        args.mode, ("model.json", "plan.json", "REPORT.md", "architecture.md", "prices.json", "capacity.json"))
    failures = [f"{n} is missing" for n in needed if art[n] is None]
    failures += [f"{n} must be a JSON object" for n in ("model.json", "plan.json", "deployment.json",
                                                         "infra-coverage.json", "prices.json", "capacity.json")
                 if art[n] is not None and not isinstance(art[n], dict)]
    # Without a model, the checks that read it would only repeat that it is missing; the rest still run.
    modelled = isinstance(art["model.json"], dict)
    model = art["model.json"] if modelled else {}
    plan = art["plan.json"] if isinstance(art["plan.json"], dict) else {}
    docs = {n: art[n] for n in ("REPORT.md", "architecture.md", "decision.md") if art[n]}
    if modelled:
        failures += check_citations(repo, model) + check_limits(model) + check_labels(model)
        failures += check_cpu(model, art["deployment.json"]) + check_cpu_limits(repo, out, model)
        failures += check_guessed_ranges(model, repo, out)
        failures += check_traffic(repo, model, docs)
    failures += check_steps(repo, plan)
    if not (light and art["deployment.json"] is None):
        failures += check_deployment(repo, out, art["deployment.json"], plan, model)
    coverage_failures, computed_coverage = check_coverage(repo, out, art["infra-coverage.json"],
                                                          art["REPORT.md"] or "", light)
    failures += coverage_failures
    if light and art["plan.json"] is None:
        computed_plan = {"skipped": f"{args.mode} mode"}
        try:  # with no plan to check, the model is still run through the calculator
            if modelled:
                capacity_calc.analyze(model)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            failures.append(f"capacity_calc rejected model: {exc}")
    else:
        plan_failures, computed_plan = check_plan(model, plan) if modelled else ([], {})
        failures += plan_failures + (check_provided(model, plan, art["prices.json"]) if modelled else [])
    failures += check_contention(model) if modelled else []
    if light and art["prices.json"] is None:
        computed_prices = {"skipped": f"{args.mode} mode"}
    else:
        cost_failures, computed_prices = check_costs(art["prices.json"], plan, out / "pages", args.since)
        failures += cost_failures
    failures += check_price_provider(art["prices.json"], art["deployment.json"], art["REPORT.md"])
    failures += check_doc_quotes(repo, docs)
    if quick and art["REPORT.md"] and not QUICK_RUN.search(art["REPORT.md"]):
        failures.append("REPORT.md does not say this is a quick run (no prices, no plan)")
    fresh = fresh_capacity(model, art["prices.json"])
    failures += check_capacity(art["capacity.json"], fresh)
    failures += check_report(model, plan, art["REPORT.md"], fresh)
    computed = {"coverage": computed_coverage, "plan": computed_plan, "prices": computed_prices}
    if art["decision.md"]:
        entries = art["prices.json"].get("entries") if isinstance(art["prices.json"], dict) else None
        priced = {e["id"]: e for e in entries or [] if isinstance(e, dict) and e.get("id")
                  and e["id"] not in computed_prices.get("unverified", [])}
        card_failures, computed["decision"] = check_card(repo, out, model, art["decision.md"], fresh, priced, plan)
        failures += card_failures + check_report(model, plan, art["decision.md"], fresh, "decision.md", headline=False)
    return report_failures(out, args.mode, failures, computed)


def report_failures(out, mode, failures, computed):
    """Write checks.json and print every failure, then one status line; the exit code."""
    result = {"status": "fail" if failures else "pass", "mode": mode, "failures": failures, "computed": computed}
    try:
        run = load(out, "run.json")
    except (OSError, ValueError):
        run = "unreadable"
    if run is not None:
        timings = result["computed"]["timings"] = check_timings(run)
        print("stage durations: " + (", ".join(f"{r['stage']} {r['seconds']:.0f}s" if r["seconds"] is not None
                                                else f"{r['stage']} unknown" for r in timings["stages"]) or "none")
              + ("" if timings["total_seconds"] is None else f"; total {timings['total_seconds']:.0f}s"))
    (out / "checks.json").write_text(json.dumps(result, indent=2) + "\n")
    for failure in failures:
        print(f"FAIL {failure}")
    coverage = (computed.get("coverage") or {}).get("status", "not checked")
    print(f"checks: {result['status']} ({len(failures)} failures); "
          + ({"quick": "mode: quick (no prices, no plan); ", "card": "mode: card (no report, prices or plan); "}
             .get(mode, ""))
          + f"coverage: {coverage} (read_status is self-reported)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
