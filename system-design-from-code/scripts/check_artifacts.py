#!/usr/bin/env python3
"""Check analysis artifacts against the source tree before reporting.

Usage:
  check_artifacts.py --repo SOURCE_ROOT --out OUTPUT_DIR [--since ISO_TIME] [--mode full|card|quick]

Reads model.json, capacity.json, plan.json, deployment.json, infra-coverage.json,
prices.json, REPORT.md, architecture.md, decision.json and decision.md from OUTPUT_DIR.
Writes checks.json, updates infrastructure coverage and prints each failure. Card mode requires the model,
capacity calculation, structured cards and their rendered Markdown. Full mode checks cards when supplied.
Quick mode checks the older short report. The checker validates the decision, evidence, change, measurement
and next limit directly from JSON and checks that the rendered text matches decision.md.
When OUTPUT_DIR has a run.json with a UTC start and end per stage, checks.json reports
each stage's duration under computed.timings. A measured input read from a repository file needs that file
committed and unchanged from HEAD (git ls-files, git diff HEAD) or, outside git, last modified before the
'1 read' stage started in run.json.
OUTPUT_DIR is one run directory (.scale-plan/<UTC timestamp>/). Given a folder that holds
no artifacts but whose subfolders do, it exits 2 and names the newest run.
Exit 0 pass, 1 fail, 2 unreadable input. Standard library only.
"""
import argparse
import ast
import json
import math
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple, Optional
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import capacity_calc  # noqa: E402
import check_prices  # noqa: E402
import compare_runs  # noqa: E402
import decision_card  # noqa: E402
from decision_card import monthly_amount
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
             "prices.json", "REPORT.md", "architecture.md", "decision.json", "decision.md")
# How to produce each artifact, for the message that says it is missing.
MAKE = {"model.json": "write <out>/model.json as SKILL.md shows",
        "capacity.json": "run capacity_calc.py <out>/model.json --format json > <out>/capacity.json",
        "decision.json": "copy <out>/decision.draft.json from capacity_calc.py --emit-card to <out>/decision.json",
        "decision.md": "run decision_card.py <out>/decision.json",
        "deployment.json": "run scan_repo.py <target> --out <out> --bootstrap"}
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
MAX_CARD_WORDS = 150
MAX_CARDS = 3
BREAK_UNIT = {"concurrency": "arrivals/s", "memory": "arrivals/s", "storage": "GB", "cpu": "arrivals/s"}  # others: the load unit
# A card names a component by its "label" in model.json: plain words an owner would use.
LABEL = re.compile(r"[A-Za-z]+(?:[ '-][A-Za-z]+){0,4}")
# With baseline.users a card counts people; a rate is the model's unit, not the owner's.
RATE = re.compile(r"\d[\d,.]*\s*(?:rps|qps|req(?:uest)?s?\s*(?:/|per)\s*s(?:ec(?:ond)?)?|arrivals\s*/\s*s)\b", re.I)
# Application telemetry a card may name, and the code that would send to it.
APP_TELEMETRY = re.compile(r"\b(prometheus(?:_exporter)?|grafana|datadog|new ?relic|opentelemetry|otel|statsd|honeycomb|sentry|"
                           r"apm|cloudwatch metrics?|application insights)\b", re.I)
SCRAPE_ENDPOINT = re.compile(r"(?::(?P<port>\d+))?/metrics\b(?![/.])", re.I)
METRIC_NAME = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
METRIC_CONSTRUCTOR = r"(?i:\b(?:new_?|create_)?(?:histogram|summary|counter|gauge)(?:\.new)?\s*\(\s*)"
EXPORTER_PREFIX = re.compile(r"""--prefix(?:=|\s+)(?:'([\w:]*)'|"([\w:]*)"|([\w:]+))""")
EXPORTER_ENABLED = "MASTODON_PROMETHEUS_EXPORTER_ENABLED"
EXPORTER_LOCAL = "MASTODON_PROMETHEUS_EXPORTER_LOCAL"
WEB_TIMINGS = "MASTODON_PROMETHEUS_EXPORTER_WEB_DETAILED_METRICS"
WEB_METRIC_HOOK = "Rails.application.middleware.unshift PrometheusExporter::Middleware"
WEB_METRICS = {"http_request_duration_seconds", "http_requests_total"}
TELEMETRY_CODE = re.compile(r"prometheus_client|prom-client|prometheus|opentelemetry|@opentelemetry|ddtrace|datadog|"
                            r"newrelic|statsd|sentry_sdk|@sentry|honeycomb|micrometer|applicationinsights|"
                            r"aws-embedded-metrics|put_metric_data", re.I)
METRICS_PATH = re.compile(r"metric|telemetry|\bapm\b|trace|prometheus|grafana|datadog", re.I)
CODE_SUFFIXES = {".py", ".rb", ".js", ".ts", ".mjs", ".cjs", ".go", ".java", ".kt", ".cs", ".php", ".ex", ".exs",
                 ".rs"}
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
CODE_SPAN = re.compile(r"(`+)(.+?)\1")  # verbatim Markdown citations in architecture and report prose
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
        return f"citation '{cite}' is not path:line or path:start-end; write it as path:line, for example app/db.py:6", None
    path, start = match.group(1), int(match.group(2))
    end = int(match.group(3) or start)
    target = resolve(repo, path)
    if target is None:
        return (f"citation '{cite}' does not resolve to a file under the repo; cite a path relative to --repo, "
                "never a file in a run folder"), None
    lines = target.read_text(errors="replace").splitlines()
    if start < 1 or end < start or end > len(lines):
        return f"citation '{cite}' is outside lines 1-{len(lines)}; cite the line numbers the quote is on", None
    if end - start + 1 > MAX_CITED_LINES:
        return (f"citation '{cite}' spans {end - start + 1} lines; a cited range may span at most {MAX_CITED_LINES}: "
                "narrow it to the lines the quote is on"), None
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
        return f"evidence {json.dumps(entry)} must be an object with 'cite' and 'quote'; write {{\"cite\": \"path:line\", \"quote\": \"...\"}}"
    cite, quote = entry.get("cite"), entry.get("quote")
    if not isinstance(cite, str) or not cite.strip():
        return "evidence entry has no 'cite'; add the path:line its quote is on"
    error, text = cited_text(repo, cite)
    if error:
        return error
    if not isinstance(quote, str) or not squash(quote):
        return f"citation '{cite}' has no quote; copy the cited text into 'quote'"
    if len("".join(quote.split())) < MIN_QUOTE_CHARS:
        return (f"citation '{cite}': quote has {len(''.join(quote.split()))} non-space characters; "
                f"at least {MIN_QUOTE_CHARS} are needed: quote more of the cited line")
    if squash(quote) not in squash(text):
        return f"citation '{cite}': quote is not in the cited lines; copy the quote verbatim from those lines or fix the line numbers"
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
                failures.append(f"{where} component '{name}' has no evidence citation; add evidence: [{{\"cite\": \"path:line\", "
                                "\"quote\": \"...\"}}] for the line that sets its limit")
        elif not isinstance(evidence, list):
            failures.append(f"{where} component '{name}': evidence must be a list; wrap the entries in [ ]")
        else:
            errors = (evidence_error(repo, entry) for entry in evidence)
            failures += [f"{where} component '{name}': {error}" for error in errors if error]
        proof = c.get("avoidable_work")
        if isinstance(proof, dict):
            for entry in [proof] + ([proof["comparison"]] if "comparison" in proof else []):
                error = evidence_error(repo, entry)
                if error:
                    failures.append(f"{where} component '{name}' avoidable_work: {error}")
            receipt = proof.get("comparison")
            if isinstance(receipt, dict):
                try:
                    sample = json.loads(receipt.get("quote", ""))
                except (TypeError, ValueError):
                    sample = None
                if not isinstance(sample, dict) or not dated_window(sample.get("window")):
                    failures.append(f"{where} component '{name}' comparison needs a dated window")
        if c.get("worker_dispatch") is not None:
            error = evidence_error(repo, c["worker_dispatch"])
            if error:
                failures.append(f"{where} component '{name}' worker_dispatch: {error}")
        pool = c.get("checkout_pool")
        if isinstance(pool, dict):
            for field in ("additional_evidence", "contention", "peak_sessions", "target_overlap"):
                if field in pool:
                    error = evidence_error(repo, pool[field])
                    if error:
                        failures.append(f"{where} component '{name}' {field}: {error}")
        bound = capacity_calc.replica_factor(c)
        if bound:
            error = evidence_error(repo, bound)
            if error:
                failures.append(f"{where} component '{name}' replica bound: {error}")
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
        return f"limit_basis '{basis}' is not one of {', '.join(LIMIT_BASES)}; set one of them"
    if basis == "assumed" or not number(limit):
        return None
    if basis == "documented":
        dated = re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(component.get("checked") or ""))
        if not re.match(r"https?://\S+\.\S+$", str(component.get("source_url") or "")) or not dated:
            return "limit_basis 'documented' needs source_url (http or https) and checked (YYYY-MM-DD); add both"
        return None
    pool = component.get("checkout_pool")
    found = quote_numbers(component)
    if isinstance(pool, dict):
        threads = pool.get("threads")
        if type(threads) is int and threads > 1:
            thread_settings = [entry for entry in component.get("evidence") or []
                               if isinstance(entry, dict) and "thread" in str(entry.get("quote")).lower()]
            if threads not in quote_numbers({"evidence": thread_settings}):
                return f"checkout_pool.threads {threads} needs a cited thread setting; use null when unresolved"
        factors = [pool.get(k) for k in ("workers", "replicas", "pool_size", "max_overflow")]
        if all(type(n) is int for n in factors):
            workers, replicas, size, overflow = factors
            if size == 0 or overflow == -1:
                return "an unlimited checkout pool cannot have a finite configured connection limit"
            configured = workers * replicas * (size + overflow)
            if limit != configured:
                return f"checkout_pool configures {configured} connection slots, inconsistent with limit {limit}"
            # A literal pool plus overflow is a per-worker factor. Require
            # both operands from one engine, never just their arithmetic sum.
            if overflow > 0 and component.get("limit_factors"):
                quotes = [e.get("quote") for e in component.get("evidence") or [] if isinstance(e, dict)]
                if any(isinstance(q, str) and "create_engine(" in q and
                       re.search(rf"\bpool_size\s*=\s*{size}\s*[,)]", q) and
                       re.search(rf"\bmax_overflow\s*=\s*{overflow}\s*[,)]", q) for q in quotes):
                    found.add(size + overflow)
    known = lambda value: any(math.isclose(value, n, rel_tol=1e-9) for n in found)  # noqa: E731
    factors = component.get("limit_factors")
    if factors is None:
        return None if known(limit) else (
            f"limit {limit:g} is not a number in its evidence quotes; declare limit_factors (numbers from the quotes "
            f"whose product is {limit:g}), or set limit_basis to documented or assumed")
    if not isinstance(factors, list) or not factors:
        return "limit_factors must be a list of positive numbers; list the numbers from the quotes whose product is the limit"
    bound = capacity_calc.replica_factor(component)
    if bound:
        cited = {float(re.sub(r"[_,]", "", n)) for n in QUOTE_NUMBER.findall(str(bound.get("quote") or ""))}
        if not any(math.isclose(bound.get("replicas") or 0, n) for n in cited):
            return (f"limit_factors replica bound {bound.get('replicas')} is not a number in its own quote; quote the "
                    "line that sets the replica count, such as minReplicas or desired_count")
        factors = [bound.get("replicas") if f is bound else f for f in factors]
        found |= cited
    if not all(number(f) and f > 0 for f in factors):
        return "limit_factors must be a list of positive numbers; list the numbers from the quotes whose product is the limit"
    if not math.isclose(math.prod(factors), limit, rel_tol=1e-9):
        return (f"limit_factors {json.dumps(factors)} multiply to {math.prod(factors):g}, not the limit {limit:g}; set limit "
                f"to {math.prod(factors):g} or correct the factors")
    for factor in factors:
        if not known(factor) and not any(math.isclose(factor, u) or math.isclose(factor, 1 / u) for u in UNIT_FACTORS):
            return (f"limit_factors value {factor:g} is not a number in its evidence quotes; add evidence that quotes it, "
                    "or set limit_basis to documented or assumed")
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
                                f"to {new:g} without provided_by (units_per_host, count, price_ref); add provided_by: {{\"{name}\": "
                                f"{{\"units_per_host\": <n>, \"count\": <n>, \"existing_count\": <n>, \"price_ref\": \"<id>\"}}}}")
                continue
            units, count, running = given.get("units_per_host"), given.get("count"), given.get("existing_count", 0)
            if not (number(units) and units > 0 and number(count) and count > 0 and number(running)
                    and 0 <= running <= count):
                failures.append(f"{at}: units_per_host and count must be positive numbers, and existing_count "
                                "between 0 and count; correct those three numbers")
                continue
            if units * count < new and not math.isclose(units * count, new):
                failures.append(f"{at}: {count:g} x {units:g} units = {units * count:g}, below the new limit {new:g}; raise count "
                                f"to {math.ceil(new / units):g} or lower the limit to {units * count:g}")
                continue
            added, ref = count - running, given.get("price_ref")
            if not added:
                continue  # served by hosts that are already running and paid for
            if not ref:
                failures.append(f"{at}: count {count:g} adds {added:g} to the {running:g} already running, so it "
                                "needs a price_ref; add the id of the host's price in prices.json")
                continue
            if ref not in entries:
                failures.append(f"{at}: price_ref '{ref}' is not a price in prices.json; use an entry id from prices.json or fetch that price")
                continue
            unit, price = str(entries[ref].get("unit") or ""), entries[ref].get("unit_price")
            hours = capacity_calc.HOURS_PER_MONTH if re.search(r"hour|hr", unit, re.I) else \
                1 if re.search(r"month|\bmo\b", unit, re.I) else None
            if hours is None:
                failures.append(f"{at}: price '{ref}' is per '{unit}'; a host or node needs an hourly or monthly price: cite one")
            elif number(delta) and not number(price):
                failures.append(f"{at}: price '{ref}' has no unit price, so the step's cost must be unknown: set monthly_cost_delta "
                                "to null and cost_status to unknown")
            elif number(delta) and delta < added * price * hours and not math.isclose(delta, added * price * hours):
                rate = f"{cur} {price:,.2f} per month" if hours == 1 else f"{cur} {price:,.2f} per hour x {hours} hours"
                failures.append(f"plan.json step {i} costs {cur} {delta:,.2f} but provided_by for '{name}' adds "
                                f"{added:g} x '{ref}' at {rate} = {cur} {added * price * hours:,.2f}; the step's cost "
                                f"cannot be lower: set monthly_cost_delta to at least {added * price * hours:,.2f}")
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
                failures.append(f"plan.json step {i} removes the evidence of '{name}'; keep its evidence or cite the new lines")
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


def dated_window(window):
    start, _, end = str(window or "").partition("/")
    begins, ends = ingest_metrics._time(start), ingest_metrics._time(end)
    duration = re.fullmatch(r"PT(\d+(?:\.\d+)?)[HMS]", end)
    return begins is not None and ((ends and ends > begins) or (duration and float(duration[1]) > 0))


def summary_peak_error(path, value, unit):
    """Check a saved peak-window JSON result, including rates split by endpoint."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return f"cannot read the saved traffic result: {error}; cite a readable JSON file"
    if not isinstance(data, dict):
        return "use ingest_metrics.py for a timestamped JSON series and copy its baseline block"
    if not dated_window(data.get("window")):
        return "the saved peak result needs a dated window with an end or positive duration; cite a result with \"window\": \"<start>/<end>\""
    endpoints = data.get("endpoints")
    if isinstance(endpoints, dict) and endpoints:
        if not re.search(r"\b(?:peak|busiest)\b", str(data.get("source", "")), re.I):
            return "the saved result must identify a peak window for its endpoints; cite a result whose source names the peak window"
        rates = [row.get("requests_per_second") for row in endpoints.values() if isinstance(row, dict)]
        if (not all(name.strip() for name in endpoints) or len(rates) != len(endpoints)
                or not all(number(rate) and rate >= 0 for rate in rates)):
            return "every endpoint in the observed workload needs its request rate for the same window; cite a result that gives each one"
        peak = sum(rates)
    else:
        workload, routes = data.get("workload"), data.get("routes")
        named_routes = isinstance(routes, dict) and routes and all(name.strip() for name in routes)
        if not (isinstance(workload, str) and workload.strip()) and not named_routes:
            return "the saved peak result must identify the observed workload; cite a result with a workload field"
        peak = data.get("peak_requests_per_second", data.get("peak_rps"))
    if not number(peak) or peak < 0:
        return "the saved result must identify the observed peak in requests per second; cite a result with peak_requests_per_second"
    if unit.lower() not in capacity_calc.SECOND_UNITS or not math.isclose(value, peak):
        return f"the saved result shows {peak:g} rps, the model claims {value:g} {unit}: set baseline.load to {peak:g} and load_unit to rps"
    return None


def measured_baseline_error(repo, base):
    """Replay the cited traffic series, or check an observed peak quoted from a saved result."""
    source = base.get("source")
    cite = CITATION.fullmatch(str(source or ""))
    path = resolve(repo, cite[1] if cite else str(source or ""))
    obs = base.get("observation")
    if path is None:
        return ("source is not a repo path to a traffic export or saved observation; a file in a run folder "
                "(.scale-plan/) was written by an analysis and measures nothing: cite the export in the repository, "
                "or make the baseline user-provided with the user's words as its source")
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
        return "give the observed load and its unit: set baseline.load and baseline.load_unit"
    if not cite and obs is None and path.suffix.lower() == ".json":
        return summary_peak_error(path, value, unit)
    if not cite or not isinstance(obs, dict):
        return ("cite the observed value, unit, workload and time window in a traffic export or saved measurement: copy the "
                "baseline block ingest_metrics.py prints, or set source to path:start-end and fill observation")
    workload = obs.get("workload")
    if not isinstance(workload, str) or not workload.strip():
        return "identify the observed workload in the cited source: set observation.workload to the name the source uses"

    if "timestamp" in obs or path.suffix.lower() == ".csv":
        columns = {key: obs[key] for key in ("count", "rate") if key in obs}
        if (len(columns) != 1 or not all(isinstance(col, str) and col.strip()
                                         for col in (obs.get("timestamp"), *columns.values()))):
            return "use ingest_metrics.py with the timestamp and one count or rate column, and copy the baseline block it prints"
        try:
            result = ingest_metrics.ingest(cite[1], obs["timestamp"], obs.get("bucket_seconds"),
                                           workload=workload, root=repo, **columns)
        except (ValueError, OverflowError) as error:
            return str(error)
        measured = result["baseline"]
        if measured is None:
            return result["peak_source"]["reason"]
        if measured["source"] != source:
            return f"the cited rows differ from the export's observed rows; set source to {measured['source']}"
        for field in ("workload", "window_start", "window_end"):
            if obs.get(field) != measured["observation"][field]:
                return f"{field} differs from the export ({measured['observation'][field]}); set observation.{field} to that"
        if unit.lower() not in capacity_calc.SECOND_UNITS or not math.isclose(value, measured["load"]):
            return f"the export shows {measured['load']:g} rps, the model claims {value:g} {unit}: set baseline.load to {measured['load']:g} and load_unit to rps"
        return None

    # A saved query or log summary can report a peak directly, including non-request workloads.
    quote = obs.get("quote")
    start, end = obs.get("window_start"), obs.get("window_end")
    if not all(isinstance(field, str) and field.strip() for field in (quote, start, end)):
        return "quote the observed peak with its unit, workload, window_start and window_end: fill those observation fields from the cited lines"
    begins, ends = ingest_metrics._time(start), ingest_metrics._time(end)
    if begins is None or ends is None or begins >= ends:
        return "the observation needs a valid time window with its start before its end; copy both times from the cited lines"
    error = evidence_error(repo, {"cite": source, "quote": quote})
    if error:
        return error
    if not all(field in quote for field in (workload, start, end)):
        return "the cited quote must identify the workload and both ends of the time window; quote the lines that state them"
    amounts = re.findall(r"\b(?:observed|recorded|measured)\s+peak\b(?:\s+(?:traffic|load|rate))?"
                         r"[\s:=]*(?:(?:of|was|at)\s+)?"
                         r"(\d[\d,]*(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*" + re.escape(unit) + r"(?!\w)", quote, re.I)
    if not any(math.isclose(value, float(amount.replace(",", ""))) for amount in amounts):
        return f"the cited quote must show an observed peak of {value:g} {unit}; quote the line with that peak or set baseline.load to the quoted one"
    return None


def check_traffic(repo, model, docs):
    failures = []
    inputs = [("baseline", model.get("baseline", {}))]
    inputs += [(f"input '{i.get('name', '?')}'", i) for i in model.get("inputs", []) if isinstance(i, dict)]
    if not model.get("baseline", {}).get("status"):
        failures.append("model.json baseline.status is missing (measured|user-provided|documented|assumed|unknown); set one")
    for label, item in inputs:
        status = item.get("status")
        if status and status not in PROVENANCE:
            failures.append(f"model.json {label} status '{status}' is not one of {PROVENANCE}; set one of them")
        if label == "baseline" and status == "measured":
            error = measured_baseline_error(repo, item)
            if error:
                failures.append(f"model.json measured baseline: {error}")
        elif status == "measured" and not source_resolves(repo, item.get("source")):
            failures.append(f"model.json {label} is measured but source is not a repo path or http(s) URL; cite the file or URL, "
                            "or make it user-provided with the user's words as its source")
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
                failures.append(f"{name}:{n} describes traffic as measured without naming a measured input or its source; name the "
                                "source on that line, or call the traffic assumed")
    return failures


def external_evidence(out, ref):
    ref = str(ref or "")
    if re.match(r"https?://\S+$", ref) or ref.lower().startswith("user:"):
        return True
    return resolve(out, ref) is not None


def check_deployment(repo, out, deployment, plan, model):
    if deployment is None:
        return [f"deployment.json is missing; {MAKE['deployment.json']}"]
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
            failures.append("deployment.json verified without evidence; add a URL, 'user:' statement or saved output file, or set status unverified")
        elif not any(external_evidence(out, e) for e in evidence):
            failures.append("deployment.json verified evidence has no URL, 'user:' statement or saved output file "
                            "(repo config shows configured intent, not a live deployment); add one, or set status unverified")
        for e in evidence:
            if not repo_file(repo, e) and not external_evidence(out, e):
                failures.append(f"deployment.json verified evidence '{e}' does not resolve; cite an existing file, a URL or 'user: <words>'")
    spend = deployment.get("current_monthly_spend_usd")
    status = deployment.get("spend_status") or "unknown"
    if status not in ("unknown", "user-provided", "measured"):
        failures.append(f"deployment.json spend_status '{status}' is not unknown|user-provided|measured; set one of them")
    if spend is not None and status == "unknown":
        failures.append("deployment.json has a spend number but spend_status is unknown; set spend_status and spend_source, or the spend to null")
    if status != "unknown" and not deployment.get("spend_source"):
        failures.append(f"deployment.json spend_status '{status}' has no spend_source; add where the spend figure comes from")
    baseline = money(plan, "baseline_monthly_cost", money(model, "baseline_monthly_cost"))
    if isinstance(baseline, (int, float)) and not isinstance(baseline, bool):
        if spend is None:
            failures.append("plan baseline_monthly_cost is set but deployment spend is unknown (null); remove baseline_monthly_cost or record the spend")
        elif baseline != spend:
            failures.append(f"plan baseline_monthly_cost {baseline} differs from deployment spend {spend}; set it to {spend}")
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


# The component type a scan_repo.py candidate kind sets a limit for; timeouts and queues set none.
KIND_TYPES = {"pool": "concurrency", "workers": "concurrency", "concurrency": "concurrency", "instances": "concurrency",
              "rate_limit": "throughput", "cpu": "cpu", "memory": "memory", "storage": "storage"}


def coverage_settings(model, unread, candidates):
    """First blocking setting per unread file, shared with guided review."""
    types = {c.get("type") for key in ("components", "unmodeled_limits")
             if isinstance(model.get(key), list) for c in model[key] if isinstance(c, dict)}
    settings = {}
    for c in candidates:
        if c["path"] in unread and KIND_TYPES.get(c["kind"]) in types:
            settings.setdefault(c["path"], c)
    return settings


def check_coverage(repo, out, coverage, report, light=False, card_model=None, *, persist=True):
    """Infrastructure coverage. In a card run (card_model is its model.json), an unread infrastructure file that
    holds a candidate setting for a component type the model has fails; other unread files are warnings."""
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
        failures.append("infra-coverage.json is missing; run scan_repo.py with --bootstrap --out <out> to write it")
    elif isinstance(coverage, dict):
        declared = coverage.get("declared_status", coverage.get("status")) \
            if coverage.get("computed_by") else coverage.get("status")
        if isinstance(card_model, dict) and unread:
            import scan_repo  # imported here: scan_repo imports this module
            settings = coverage_settings(card_model, unread, scan_repo.scan(repo, out)["candidates"])
            for path, c in settings.items():
                if card_model.get("standalone_version") == 2:
                    failures.append(f"Review {path}:{c['line']} in --interactive mode. Confirm whether "
                                    f"{c['setting']}={c['value']} belongs to another deployment.")
                    continue
                failures.append(f"infra-coverage.json lists {path} unread, but {path}:{c['line']} sets "
                                f"{c['setting']}={c['value']}, a {KIND_TYPES[c['kind']]} limit model.json has "
                                f"components for; read it, then set its read_status to complete")
            computed["warnings"] = [f"{path} is unread; it holds no setting for a modelled component type"
                                    for path in unread if path not in settings]
        coverage.update(computed, declared_status=declared, computed_by="check_artifacts.py")
        if persist:
            (out / "infra-coverage.json").write_text(json.dumps(coverage, indent=2) + "\n")
    for n, line in enumerate(report.splitlines(), 1):
        if status != "complete" and COVERAGE_CLAIM.search(line):
            failures.append(f"REPORT.md:{n} claims complete infrastructure coverage; computed status is {status}: say {status}")
    if report and not (light and coverage is None) \
            and not any("coverage" in l.lower() and status in l.lower() for l in report.splitlines()):
        failures.append(f"REPORT.md does not state the computed coverage status '{status}'; add a line: coverage {status}")
    return failures, computed


def check_plan(model, plan):
    failures = []
    for i, step in enumerate(plan.get("steps", []), 1):
        if isinstance(step, dict) and step.get("status") == "conditional" and not step.get("condition"):
            failures.append(f"plan.json step {i} is conditional without a condition; add the evidence that triggers or confirms it")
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
        failures.append(f"plan does not reach the largest scenario (stop_reason: {result.get('stop_reason')}); add a step for "
                        "the component that still fails there, or a conditional step for what is unknown")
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
        if not same(capacity.get("database_budgets"), result.get("database_budgets")):
            found.append(f"capacity.json database_budgets {why}")
        if result.get("baseline", {}).get("status") == "unknown" and result["baseline"].get("load") is None:
            for key in ("baseline", "target", "target_ready"):
                if key not in capacity or not same(capacity[key], result[key]):
                    found.append(f"capacity.json {key} {why}")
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
        if "robustness" in result and not same(capacity.get("robustness"), result["robustness"]):
            found.append(f"capacity.json robustness {why}")
        target = result.get("target")
        if target and any(row.get("endpoint_work") for row in target["components"]) and not same(capacity.get("target"), target):
            found.append(f"capacity.json target endpoint work {why}")
        if len(saved) > len(result["scenarios"]):
            found.append(f"capacity.json has {len(saved)} scenarios; model.json gives {len(result['scenarios'])}")
        return [f"{f}; rerun capacity_calc.py on model.json and write its output to capacity.json, never edit it"
                for f in found]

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
            failures.append(f"{where} does not name the first modeled failure '{name}'; name it in the headline")
        def printed(value):
            point = capacity_calc.fmt_point(value, first["break_load_unit"])
            return re.search(rf"(?<![\w.,]){re.escape(point)}(?!\w)", squash(plain), re.I)

        span = first.get("break_load_range") or {}
        if span.get("low") != span.get("high"):  # an assumed input drives it: the range is the headline
            if not all(printed(end) for end in (span["low"], span["high"]) if end is not None):
                failures.append(f"{where} does not state the first failure's break point as the range capacity_calc.py "
                                f"prints: '{capacity_calc.fmt_range(span, first['break_load_unit'])}'; copy it verbatim")
        elif not printed(first["break_load"]):
            failures.append(f"{where} does not state the first failure's break point as capacity_calc.py "
                            f"prints it: '{capacity_calc.fmt_point(first['break_load'], first['break_load_unit'])}'; copy it verbatim")
    baseline = model.get("baseline") if isinstance(model.get("baseline"), dict) else {}
    stated = [(n, match) for n, line in enumerate(plain.splitlines(), 1) for match in USER_COUNT.finditer(line)]
    if "users" not in baseline:
        return failures + [f"{where}:{n} states a number of users ('{squash(match.group(0))}') but model.json "
                           "has no baseline.users; remove it, or add baseline.users" for n, match in stated]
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
                            f"first_failure.break_users ({limit}) or another user count in the model; use that figure or remove it")
    if at_break is not None and not named and headline:
        failures.append(f"{where} does not state the first modeled failure in active users: about {at_break:,.0f} "
                        "(first_failure.break_users); state it")
    return failures


def measured_fanout(model):
    endpoints = model.get("endpoints")
    for endpoint in endpoints if isinstance(endpoints, list) else []:
        uses = endpoint.get("components") if isinstance(endpoint, dict) else None
        if not isinstance(uses, dict):
            continue
        for component, use in uses.items():
            jobs = use.get("jobs_per_success") if isinstance(use, dict) else None
            if isinstance(jobs, dict) and jobs.get("basis") == "measured":
                yield endpoint.get("name"), component, jobs


def check_mastodon_post_work(repo, model):
    base = model.get("baseline")
    if not isinstance(base, dict) or str(base.get("load_unit", "rps")).lower() not in capacity_calc.SECOND_UNITS:
        return []
    source = resolve(repo, "app/services/post_status_service.rb")
    post_code = source.read_text(errors="replace") if source else ""
    if not all(marker in post_code for marker in ("class PostStatusService", "ActivityPub::DistributionWorker.perform_async")):
        return []
    routes = model.get("endpoints")
    posts = next((route for route in (routes if isinstance(routes, list) else [])
                  if isinstance(route, dict) and route.get("name") == "POST /api/v1/statuses"), {})
    uses = posts.get("components") if isinstance(posts.get("components"), dict) else {}
    failures = []
    for component in model.get("components") or []:
        if not isinstance(component, dict) or component.get("type") != "concurrency":
            continue
        name = component.get("name")
        limit = f"{component.get('limit_source')} {component.get('evidence')}".lower()
        if not isinstance(name, str) or not ("config/sidekiq.yml" in limit or "sidekiq_concurrency" in limit
                                               or re.search(r"\bsidekiq(?: (?:jobs?|workers?|threads?|concurrency))?$", name, re.I)):
            continue
        use = uses.get(name, {})
        if not isinstance(use, dict) or "jobs_per_success" not in use:
            failures.append(f"model.json '{name}' has a fixed jobs-per-request estimate for Sidekiq. "
                            "Model POST /api/v1/statuses with success_rate, jobs_per_success and hold_ms")
    return failures


def check_fanout_sources(repo, model):
    failures = check_mastodon_post_work(repo, model)
    for endpoint, component, jobs in measured_fanout(model):
        label = f"model.json jobs_per_success for '{endpoint}' on '{component}'"
        path = resolve(repo, str(jobs.get("source") or ""))
        try:
            record = json.loads(path.read_text(encoding="utf-8")) if path is not None else None
        except (OSError, ValueError):
            record = None
        if not isinstance(record, dict) or (record.get("endpoint"), record.get("component")) != (endpoint, component) \
                or not dated_window(record.get("window")):
            failures.append(f"{label} needs a saved JSON observation for that endpoint and component with a dated window; "
                            "otherwise use an assumption range")
            continue
        successes, enqueued = record.get("successful_requests"), record.get("jobs_enqueued")
        if type(successes) is not int or successes <= 0 or type(enqueued) is not int or enqueued < 0 \
                or not number(jobs.get("value")) or not math.isclose(jobs["value"], enqueued / successes):
            failures.append(f"{label} must match jobs_enqueued divided by successful_requests in the observation; "
                            "correct the value or use an assumption range")
    return failures


def measured_sources(model, deployment):
    """(label, source) for every input that claims status or basis measured, in model.json and deployment.json."""
    base = model.get("baseline") if isinstance(model.get("baseline"), dict) else {}
    users = base.get("users") if isinstance(base.get("users"), dict) else {}
    found = [("baseline", base), ("baseline.users", users)]
    found += [(f"input '{i.get('name', '?')}'", i) for i in model.get("inputs") or [] if isinstance(i, dict)]
    rows = [(label, item.get("source")) for label, item in found if item.get("status") == "measured"]
    rows += [(f"component '{c.get('name', '?')}' cpu_source", c.get("cpu_source"))
             for c in model.get("components") or [] if isinstance(c, dict) and c.get("basis") == "measured"]
    rows += [(f"jobs_per_success for '{endpoint}' on '{component}'", jobs.get("source"))
             for endpoint, component, jobs in measured_fanout(model)]
    for c in model.get("components") or []:
        pool = c.get("checkout_pool") if isinstance(c, dict) else None
        proof = c.get("avoidable_work") if isinstance(c, dict) else None
        if isinstance(proof, dict) and isinstance(proof.get("comparison"), dict):
            rows.append((f"component '{c.get('name')}' comparison", proof["comparison"].get("cite")))
        if isinstance(c, dict) and isinstance(c.get("worker_dispatch"), dict):
            rows.append((f"component '{c['name']}' worker observation", c["worker_dispatch"].get("cite")))
        overlap = pool.get("target_overlap") if isinstance(pool, dict) else None
        if isinstance(overlap, dict):
            rows.append((f"component '{c['name']}' target overlap", overlap.get("cite")))
        sample = pool.get("contention") if isinstance(pool, dict) else None
        if isinstance(sample, dict):
            rows.append((f"component '{c.get('name')}' checkout contention", sample.get("cite")))
        peak = pool.get("peak_sessions") if isinstance(pool, dict) else None
        if isinstance(peak, dict):
            rows.append((f"component '{c.get('name')}' peak sessions", peak.get("cite")))
    if isinstance(deployment, dict) and deployment.get("spend_status") == "measured":
        rows.append(("deployment.json spend_source", deployment.get("spend_source")))
    return rows


def git_state(repo, rel):
    """None outside a git work tree (or without git); else "tracked", "untracked" or "modified" against HEAD."""
    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        if git("rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
            return None
        if git("ls-files", "--error-unmatch", "--", rel).returncode:
            return "untracked"
        return "modified" if git("diff", "--quiet", "HEAD", "--", rel).returncode else "tracked"
    except OSError:
        return None


def read_started(out):
    """When the '1 read' stage started, from out/run.json, as an aware datetime; None when not recorded."""
    try:
        run = json.loads((Path(out) / "run.json").read_text())
        stage = next(s for s in run["stages"] if isinstance(s, dict) and s.get("stage") == "1 read")
        start = check_prices._time(stage.get("start"))
    except (OSError, ValueError, TypeError, KeyError, StopIteration):
        return None
    return start if start.tzinfo else start.replace(tzinfo=timezone.utc)


def check_measured_sources(repo, out, model, deployment):
    """A measured value read from a repository file holds only if that file predates the analysis: committed and
    unchanged from HEAD in a git work tree, otherwise last modified before the '1 read' stage began. A file the
    analysis could have written or edited measures nothing. Evidence quotes for limits are not affected."""
    failures, started = [], None
    for label, source in measured_sources(model, deployment):
        cite = CITATION.fullmatch(str(source or ""))
        path = resolve(repo, cite[1] if cite else str(source or ""))
        if path is None:
            continue  # a URL, the user's words or a missing file: the source checks report those
        rel = path.relative_to(repo).as_posix()
        state = git_state(repo, rel)
        if state is None:
            started = started or read_started(out)
            modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            if started is None:
                why = "this is not a git work tree and run.json has no '1 read' stage start to show the file is older"
            elif modified >= started:
                why = (f"this is not a git work tree and the file was modified at {modified:%Y-%m-%dT%H:%M:%SZ}, "
                       f"not before the '1 read' stage started ({started:%Y-%m-%dT%H:%M:%SZ})")
            else:
                continue
        elif state == "tracked":
            continue
        else:
            why = "it is not tracked by git" if state == "untracked" else "it differs from HEAD"
        failures.append(f"{'' if label.startswith('deployment.json') else 'model.json '}{label} is measured from "
                        f"{rel}, but {why}. An uncommitted file is not a measurement: make the input user-provided, "
                        "with the user's words as its source")
    return failures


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
    if allowed == set(CHANGES) and at.get("endpoint_remedy"):
        if at["endpoint_remedy"] == "measure first":
            why += ", but demand share alone cannot select a remedy"
        return {at["endpoint_remedy"]}, why
    if at.get("drivers"):
        allowed.discard("change the code")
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


def unfinished_measurement():
    return {"what": None, "source": None, "window": None, "threshold": None, "input": None,
            "instrument": None, "method": "live", "environment": [], "outcome": None}


def ranged_measurement(robust):
    """Check first fields whose values the calculator determines from the input ranges."""
    primary = robust["deciding_input"]
    if primary:
        threshold = {"operator": primary["direction"], "value": primary["threshold"], "unit": primary["unit"]}
        outcome = primary["outcome"]
    else:
        primary, *additional = robust["measurements"]
        threshold = None
        outcome = {"action": "measure first", "measurements": additional}
    return {"what": decision_card.measurement_name(primary), "component": primary["component"], "input": primary["input"],
            "threshold": threshold, "outcome": outcome}


def traffic_check(limit, component):
    unit = limit["unit"]
    check = unfinished_measurement()
    check.update(input="baseline.load", window="7 days")
    if unit == "GB":
        check.update(what="Read stored GB and peak traffic", source="database metrics and access logs",
                     window="the daily peak hour", input="baseline.data_gb")
    elif unit == "active users":
        check.update(what="Count distinct active users per day", source="the application logs", input="active_users")
    elif unit == "arrivals/s":
        check.update(what="Count arrivals per second", source="the job logs", window="the daily peak hour")
    elif unit.lower() in capacity_calc.SECOND_UNITS:
        metric = ("request count and duration per route" if component["type"] in capacity_calc.ARRIVAL_TYPES
                  else "a request counter")
        check.update(what="Measure peak requests per second", source="access logs", instrument=metric)
    else:
        check.update(what=f"Measure today's peak in {unit}", source="workload logs")
    if component["type"] == "cpu" and component.get("basis") != "measured":
        check.update(what=check["what"] + " and CPU seconds per request", input="cpu_ms")
    if limit["today"] is None:
        check["outcome"] = "Rerun the target with that baseline"
    else:
        check.update(threshold={"operator": "at least", "value": limit["today"], "unit": unit},
                     outcome="the target can reach the modeled limit")
    return check


def peak_measurement(unit, limit=None, *, standalone=False):
    check = unfinished_measurement()
    check.update(input="baseline.load", method="live", what=f"Measure today's peak in {unit}",
                 source="workload logs", window="7 days", outcome="Rerun the target with that peak as baseline.load")
    if unit.lower() in capacity_calc.SECOND_UNITS:
        check.update(what="Count requests per minute and divide by 60", source="ingress access logs across all replicas",
                     window="the busiest minute in 7 days")
    if limit and limit["unit"] == unit and limit["today"] is not None:
        check.update(threshold={"operator": "at least", "value": limit["today"], "unit": unit},
                     outcome="the target can reach this limit. Rerun with that peak as baseline.load")
    if standalone:
        check["outcome"] = check["outcome"].replace(" as baseline.load", " in guided mode")
    return check


def proposal_fields(model):
    """Only the request and workload selection belong on the checked card."""
    fields = {}
    proposal = model.get("conversation", {}).get("proposal")
    if proposal:
        fields["request"] = proposal
    if model.get("selection"):
        fields["selection"] = model["selection"]
    return fields


def check_interpretation(model, card):
    """Flag common contradictions in the optional note. It stays in model.json."""
    answer = model.get("proposal_answer")
    if not isinstance(answer, str):
        return []
    note = " ".join(answer.lower().split())
    # Leave numeric results to the calculator, including when the target is unknown.
    if (re.search(r"(?:\d[\d.,]*\s*|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
                  r"(?:thir|four|fif|six|seven|eigh|nine)teen|(?:twen|thir|for|fif|six|seven|eigh|nine)ty|"
                  r"hundred|thousand|million)\s+)"
                  r"(?:%|x\b|rps|requests?\b|req/|jobs?\b|slots?\b|connections?\b|ms\b|workers?\b)", note)
            or re.search(r"\b(?:capacity|limit|pool(?:_size| size)?|breakpoint|throughput|demand)\s*(?:is|of|has|=|:)\s*\d", note)):
        return ["proposal_answer must leave quantities to the model and calculated fields"]
    # A warning about an assumption does not excuse a separate rollout instruction.
    note = re.sub(r"\b(?:(?:do not|don't|never) assume (?:that )?(?:it is |it's )?|not )safe\b", "", note)
    if re.search(r"\b(?:safe(?:ly)?|guaranteed|production.ready|target.ready|can (?:handle|sustain|serve)|"
                 r"(?:ample|sufficient|enough) headroom|"
                 r"(?:fits|meets|handles|exceeds|fails|supports) (?:the |this )?target|no bottleneck|enough capacity)\b", note):
        return ["proposal_answer cannot declare capacity or readiness. Explain the mechanism and what to measure"]
    if card.get("decision") not in CHANGES and re.search(
            r"(?:^|[.!?;:] |\b(?:should|recommend|must) )(?:yes|increase|raise|double|proceed|roll out|approve|"
            r"resize|deploy|ship|upgrade|add|scale up)\b|\brecommend (?:increasing|raising|doubling|adding)\b", note):
        return ["proposal_answer cannot recommend a change on a keep or measure-first card"]
    return []


def unknown_limit_card(model, result):
    target = result["target"]
    base = result["baseline"]
    guided = model.get("standalone_version") == 2
    check = peak_measurement(base["load_unit"], standalone=guided)
    context = "Today's peak is unknown."
    if target["load"] is not None:
        point = capacity_calc.fmt_point(target["load"], target["load_unit"])
        context = f"The supplied peak gives a target of {point}."
        check.update(what="Measure sustainable throughput", input=None, source="a representative load test",
                     window="steady load within the service latency and error objectives", method="load_test",
                     threshold={"operator": "below", "unit": target["load_unit"], "value": target["load"]},
                     outcome="the deployment falls short of the target")
    ceiling = "The source establishes no resource ceiling"
    if model.get("unmodeled_limits"):
        ceiling = ("Configured limits need demand measurements" if guided
                   else "Configured limits lack measured demand per request")
    if "conversation" in model and not model.get("components"):
        ceiling = "Demand measurements are needed"
    context += f" {ceiling} for {target['name']} traffic. The breakpoint and target readiness are unknown."
    return {"decision": "measure first", "component": None, "label": "deployment capacity", "break_point": None,
            "context": context, **proposal_fields(model),
            "conditional": True, "evidence": model.get("workload_evidence", {}), "change": None,
            "cost": {"currency": "USD", "amount": None if "conversation" in model else 0},
            "check_first": check, "next_limit": next_limit("unknown")}


def next_limit(status=None, component=None, point=None, shortfall=False):
    return {"status": status, "component": component["name"] if component else None,
            "label": component["label"] if component else None, "break_point": point, "shortfall": shortfall}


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
    after = next_limit("none")
    if failed:
        next_row = max(failed, key=lambda row: row["utilization"])
        following = next(c for c in revised if c["name"] == next_row["name"])
        point, _ = conditional_points(capacity_calc.conditional_limit(following, model["baseline"], target))
        after = next_limit("known", following, point, shortfall=True)
    check = traffic_check(capacity_calc.conditional_limit(component, model["baseline"], target), component)
    return {"description": title, "limit": change["limit"]}, check, after


def first_step(plan):
    steps = plan.get("steps") if isinstance(plan, dict) else None
    return steps[0] if isinstance(steps, list) and steps and isinstance(steps[0], dict) else None


def project_next(model, card, plan):
    step = first_step(plan)
    subject = card["component"]
    changes = step.get("changes") if step else None
    if not step or len(plan["steps"]) != 1 or not isinstance(changes, dict) or subject not in changes:
        raise ValueError(f"next.json needs one step with changes for '{subject}'")
    model = json.loads(json.dumps(model))
    capacity_calc.validate_model(model)
    model.pop("endpoints", None)  # Apply the proposal to the compiled components.
    model["components"] = capacity_calc.apply_step(model["components"], step, 1)
    result = capacity_calc.analyze(model)
    target = result["target"]
    if target is None:
        raise ValueError("model.json needs a target before projecting next.json")
    failed = [row for row in target["components"] if row["status"] == "fail"]
    following = max(failed, key=lambda row: row["utilization"])["name"] if failed else result["first_failure"]["component"]
    if following is None:
        return next_limit("none")
    component = next(c for c in model["components"] if c["name"] == following)
    row = next(row for row in target["components"] if row["name"] == following)
    point = card_break_point(component, result["baseline"], row, target)
    return next_limit("known", component, point, bool(failed))


def check_code_projection(at, model, component, card, plan):
    """Source can establish wasted work without proving how much faster the change will be."""
    if plan is None:
        if card.get("next_limit") != next_limit("unknown"):
            return [f"{at} a code change without a measured projection has an unknown next limit"]
        return []
    step = first_step(plan)
    if "comparison" not in component["avoidable_work"]:
        return [f"{at} next.json needs a measured avoidable_work comparison, not a hypothetical saving"]
    expected = {component["name"]: {"hold_ms": capacity_calc.projected_hold(component)}}
    if not step or not same(step.get("changes"), expected) or step.get("add_components") or step.get("remove_components"):
        return [f"{at} next.json must apply only the measured change {expected}"]
    try:
        if not same(card.get("next_limit"), project_next(model, card, plan)):
            return [f"{at} next limit differs from the measured code change"]
    except (ValueError, TypeError, KeyError) as exc:
        return [f"{at} invalid measured projection: {exc}"]
    return []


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


def plan_match(at, subject, component, decision, card, plan, verified=None, filename="plan.json"):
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
    failures = []
    change = card.get("change") or {}
    limit = (changes.get(subject) or {}).get("limit") if isinstance(changes.get(subject), dict) else None
    if number(limit):
        given = change.get("limit")
        if decision == "change a setting":
            try:
                old, new = float(change["old"]), float(change["new"])
                pool = component.get("checkout_pool")
                if pool and change.get("setting") == "pool_size" and pool.get("max_overflow") is not None:
                    given = (new + pool["max_overflow"]) * pool["workers"] * pool["replicas"]
                elif old and (old == component["limit"] or old in (component.get("limit_factors") or []) or given is None):
                    given = component["limit"] * new / old
            except (TypeError, KeyError, ValueError, OverflowError):
                pass
        if not number(given) or not math.isclose(given, limit):
            failures.append(f"{at} Change does not give the new limit {filename} step 1 sets for '{subject}': {limit:g}; "
                            f"set change.limit to {limit:g}, or change.new so the limit becomes {limit:g}")
    delta = money(step, "monthly_cost_delta")
    cur = str(plan.get("currency") or "USD").upper()
    if decision == "change a setting":
        declared = delta
        delta = setting_delta(plan, component, verified or {})
        if number(delta) and number(declared) and monthly_amount(declared, cur) != monthly_amount(delta, cur):
            failures.append(f"{at} {filename} step 1 declares {monthly_amount(declared, cur)} per month, "
                            f"but the billing evidence gives {monthly_amount(delta, cur)} per month; set its monthly_cost_delta to {delta:g}")
    cost = card.get("cost") or {}
    amount = cost.get("amount")
    required = monthly_amount(delta, cur) if number(delta) else "unknown"
    actual = monthly_amount(amount, str(cost.get("currency"))) if number(amount) else "unknown"
    if actual != required:
        failures.append(f"{at} Cost '{actual}' is not {filename} step 1's monthly cost: {required}; set cost.amount to "
                        + (f"{delta:g}" if number(delta) else "null"))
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
    if not component or guessed_load(base) or (component.get("basis") == "measured" and not capacity_calc.ranged_inputs(component)):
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
        if "remedy_outcome" in p:
            return decision_card.format_outcome(p["remedy_outcome"])
        if "worker_outcome" in p:
            return decision_card.format_outcome(p["worker_outcome"])
        return "keep" if p["action"] == "keep" else f"{p['intervention']} on '{name(p['component'])}'"
    d = robust.get("deciding_input")
    if d:
        unit = f" {d['unit']}" if d["unit"] else ""
        crossing = f"with '{name(d['component'])}' {d['input']} {d['direction']} {d['threshold']:g}{unit}"
        if d["changes_to"] is None:
            return f"{crossing}, the action still varies. The next step is to {decision_card.format_outcome(d['outcome'])}"
        return f"{crossing} the action is {plan(d['changes_to'])}, not {plan(robust['cases'][0])}"
    what = [w for w, k in (("the first failure", "first_failure_changes"), ("whether the target is met",
                                                                            "target_ready_changes"),
                           ("the best fix", "intervention_changes")) if robust.get(k)]
    return " and ".join(what or ["the action"]) + " changes across the assumed ranges"


def card_work(row, base):
    """One contributor fits on a card. The target rows in capacity.json keep the full breakdown."""
    work = row.get("endpoint_work")
    if not work:
        return None
    top = max(work, key=lambda item: ("jobs_per_success" in item, item["demand"]))
    return {**top, "kind": row["type"], "show_rate": "users" not in base}


def remedy_check(row, model):
    """Compare removing work with adding slots at the same mix and target load."""
    check = {"component": row["name"], "input": "residual_utilization",
             "what": "target utilization after excluding verified removable work",
             "source": "per-operation traces", "window": "the peak hour"}
    warn = model.get("warn_at", 0.7)
    bound = min(warn, model.get("headroom_threshold", warn))
    check.update(threshold={"operator": "below", "value": bound * 100, "unit": "%"},
                 outcome="test removing that work, otherwise check downstream headroom before adding capacity")
    queue = row.get("queue_balance")
    if queue:
        check.update(input="residual_job_ms", what="mean job time excluding verified removable work",
                     source="task traces separating CPU and downstream waits",
                     threshold={"operator": "below", "value": queue["headroom_ms"], "unit": "ms/job"},
                     outcome=f"test removing that work. Otherwise check downstream headroom before testing {queue['slots']} slots")
    if row["endpoint_remedy"] == "change the code":
        check["what"] = "mean job time after the edit" if queue else "target utilization after the edit"
        check["outcome"] = "the edit alone clears this resource's headroom requirement. Otherwise check capacity"
    return check, queue


def code_change(component):
    proof = component["avoidable_work"]
    change = {"path": proof["cite"], "description": proof["description"], "endpoint": proof["endpoint"]}
    if "comparison" in proof:
        receipt = proof["comparison"]
        sample = json.loads(receipt["quote"])
        change["comparison"] = {"cite": receipt["cite"], "before_ms": sample["before_ms"], "after_ms": sample["after_ms"]}
    return change


def card_break_point(component, base, row, target):
    if target["load_factor"] != target["data_factor"]:
        return conditional_points(row["conditional_limit"])[0]
    options = break_points(component, base)
    if component["type"] == "storage":
        return " to ".join(options[1])
    if "users" in base and row.get("break_users") is not None:
        return capacity_calc.fmt_users(row["break_users"], row.get("break_users_range"))
    return " to ".join(options[0] or options[1])


class PoolSizing(NamedTuple):
    explanation: str
    max_pool_size: Optional[int]
    measurement: Optional[dict]


def pool_sizing(component, components, *, setting=None, target=None):
    """Per-process admission and database budget for a pool_size increase.

    The concurrency model's limit is configured capacity. Its arrival-rate projection
    alone cannot establish that callers of any one pool can fill it.
    """
    pool = component.get("checkout_pool")
    if pool is None and setting != "pool_size" and not (
        component.get("type") == "concurrency" and
        any(isinstance(e, dict) and re.search(r"\bpool_size\b", e.get("quote", ""))
            for e in component.get("evidence", []))
    ):
        return None
    pool = pool or {}
    size, overflow = pool.get("pool_size"), pool.get("max_overflow")
    workers, replicas = pool.get("workers"), pool.get("replicas")
    slots = size + overflow if size and overflow is not None and overflow >= 0 else None
    count = workers * replicas if workers and replicas else None
    worker_class, threads = pool.get("worker_class"), pool.get("threads")
    per_request, extra = pool.get("simultaneous_per_request"), pool.get("additional_per_worker")
    bound = capacity_calc.checkout_callers(pool)
    sample = capacity_calc.checkout_sample(pool)
    note = f"{component['limit']:g} configured connection slots."
    if count and slots:
        note = f"{replicas} {'replica' if replicas == 1 else 'replicas'} × {workers} workers × {slots} slots = {count * slots} configured connections."
    if bound is not None:
        note += f" Per-worker checkout bound: {threads} × {per_request} + {extra} = {bound}"
        note += f" ({bound * count} simultaneous across all workers)." if count else "."
    measure = "peak waiters per worker while all checkout slots are occupied"
    check = {"what": measure, "source": "per-process checkout attempts, acquisitions and releases",
             "window": "the peak traffic window", "threshold": {"operator": "above", "value": 0, "unit": "waiters"},
             "outcome": "trace the contending callers and check the database budget"}
    if sample:
        held, waiting = sample
        if slots and held == slots and waiting > 0:
            note += f" Sample: {held} checked out, {waiting} waiting (`{pool['contention']['cite']}`)."
            if bound is not None and held + waiting > bound:
                return PoolSizing(note + " Observed callers exceed the modeled bound.", None, check)
            if bound is None:
                bound = held + waiting  # A demonstrated demand level, sufficient for sizing up to this count.
        elif slots and held > slots:
            return PoolSizing(note + " Observed checkouts exceed configured slots.", None, check)
    if slots and bound is not None and bound <= slots:
        return PoolSizing(note + " A larger pool cannot serve another caller.", None, check)
    if bound is None and slots:
        # Unknown extra callers cannot remove concurrency already provided by the request threads.
        traced = (threads * per_request if worker_class in ("sync", "gthread") and threads and per_request else 0)
        if traced + (extra or 0) > slots:
            bound = traced + (extra or 0)
            note += f" Traced callers can request at least {bound} checkouts per worker."
    if bound is None or slots is None:
        return PoolSizing(note + " Measure concurrent demand at one pool.", None, check)
    if count is None:
        check.update(what="maximum number of processes owning this pool across replicas",
                     source="deployed worker configuration and replica bounds",
                     threshold={"operator": "above", "value": 0, "unit": "processes"},
                     outcome="divide the available database budget by that count before sizing the pool")
        return PoolSizing(note + " Deployment-wide pool count is unknown.", None, check)
    shared = components.get(pool.get("downstream"), {})
    pools = capacity_calc.pool_count(component)
    budget = capacity_calc.database_budget(component, components, target)
    if budget and not env_defaults(shared) and shared.get("limit_basis") != "assumed":
        reserve, available = budget["reserved"], budget["available"]
        maximum = min(bound - overflow, budget["pool_size_ceiling"])
        for client, projection in budget.get("target_projections", {}).items():
            observed = projection.get("observed_sessions")
            observation = f"{observed} observed; " if observed is not None else ""
            if projection.get("observed_load") is not None:
                observation = f"observed {observed} at {projection['observed_load']:g} {projection['observed_unit']}; "
            note += (f" {client}: {observation}{projection['modeled_sessions']} modeled"
                     f" at {projection['load']:g} {projection['load_unit']}.")
        note += f" Database budget {shared['limit']:g} less {reserve} reserved"
        overlapping = {**budget["peak_sessions"], **budget.get("modeled_peak_sessions", {})}
        for client, sessions in overlapping.items():
            note += f" less {sessions} for {client} at peak"
        note += f" = {available:g} across {pools:g} pools."
        if overlapping:
            note += f" After overflow, pool_size ceiling {budget['pool_size_ceiling']}."
            if pool.get("proposed_pool_size", 0) and pool["proposed_pool_size"] > budget["pool_size_ceiling"]:
                note += f" Proposed {pool['proposed_pool_size']} exceeds it."
        safe = min(maximum, budget["guaranteed_pool_size_ceiling"])
        proposed = min(pool.get("proposed_pool_size") or maximum, maximum)
        if budget["unverified_client_maxima"] and proposed > max(size, safe):
            clients = ", ".join(budget["unverified_client_maxima"])
            note += f" Overlap with {clients} unknown; guaranteed ceiling {safe:g}."
            check.update(what=f"simultaneous peak sessions by client for {clients}",
                         source="pg_stat_activity grouped by application_name on the shared instance",
                         window=(f"during the {target['load']:g} {target['load_unit']} web peak, including idle sessions"
                                 if target and target.get("load") is not None
                                 else "samples during the web traffic peak, including idle sessions"),
                         threshold={"operator": "at most", "value": available - pools * (proposed + overflow),
                                    "unit": "sessions"},
                         outcome=f"pool_size {proposed:g} fits the connection budget")
            return PoolSizing(note, int(safe) if safe > size else None, check)
        if safe > size:
            if budget["unverified_client_maxima"]:
                note += f" Allowing configured sibling maxima leaves a ceiling of {safe:g}."
            return PoolSizing(note, int(safe), None)
    check.update(what="connection budget available to these pools after other clients and reservations",
                 source="database connection limits and peak session counts by client",
                 threshold={"operator": "at least", "value": (slots + 1) * pools, "unit": "connections"},
                 outcome="one more slot per pool fits")
    return PoolSizing(note, None, check)


def proposal_evidence(repo, out, component, components, request):
    """Check the literal Gunicorn launch and a single scoped SQLAlchemy checkout."""
    import observations
    import source_model
    facts = component["checkout_pool"]
    lines = {}
    for e in component["evidence"]:
        error, line = cited_text(repo, e["cite"])
        if error:
            return [error]
        lines[e["cite"]] = line
    launch = [line for line in lines.values() if "gunicorn" in line and "--workers" in line]
    if len(launch) != 1:
        return ["pool_proposal needs one effective Gunicorn launch citation"]
    def option(key, default):
        values = re.findall(r"--" + key + r"""["'\s,=]+([\w-]+)""", launch[0])
        return values[0] if len(values) == 1 else default if not values else None

    if (option("workers", None) != str(facts["workers"]) or option("threads", "1") != str(facts["threads"])
            or option("worker-class", "sync") != facts["worker_class"]):
        return ["pool_proposal worker count, class or threads differ from the cited launch"]
    if facts["replicas"] != 1 and not capacity_calc.replica_factor(component) and not any(
            re.search(r"\breplicas:\s*" + str(facts["replicas"]) + r"\b", line) for line in lines.values()):
        return ["pool_proposal needs evidence of the replica count"]
    path, start, end = CITATION.fullmatch(request["caller"]).groups()
    try:
        src = source_model.Sources(repo, out)
        # A second route may be a health check, so trace only the cited function.
        tree = src.python(Path(path))
        fn = source_model.one((n for n in tree.body if isinstance(n, ast.FunctionDef) and
                               n.lineno <= int(start) <= n.end_lineno), "checkout handler")
        imports = observations.engine_imports(src, Path(path), tree)
        (db, engine, _), checkout, _ = observations.route_checkout(fn, imports, request["caller"])
        if not int(start) <= checkout <= int(end or start) or facts.get("simultaneous_per_request") != 1:
            return ["pool_proposal caller evidence must show the one checkout per request"]
        calls = [n.value for n in src.python(db).body if isinstance(n, ast.Assign) and
                 [ast.unparse(t) for t in n.targets] == [engine] and isinstance(n.value, ast.Call)]
        call = source_model.one(calls, "pool assignment")
        kw = {k.arg: k.value for k in call.keywords}
        if ast.unparse(call.func) != "create_engine" or any(
                k not in kw or ast.unparse(kw[k]) != str(facts[k]) or
                f"{db}:{kw[k].lineno}" not in lines for k in ("pool_size", "max_overflow")):
            return ["pool_proposal must match the cited engine size and overflow used by the handler"]
    except (ValueError, KeyError, OSError, SyntaxError) as exc:
        return [f"pool_proposal caller trace: {exc}"]
    database = components.get(facts.get("downstream"))
    if database:
        quotes = " ".join(e["quote"] for e in database.get("evidence", []))
        if not re.search(r"\bmax_connections\s*=\s*" + str(database["limit"]) + r"\b", quotes):
            return ["pool_proposal needs the downstream max_connections setting"]
        reserve = facts.get("reserved_connections")
        if reserve is not None and not re.search(r"\b(?:superuser_)?reserved_connections\s*=\s*" + str(reserve) + r"\b", quotes):
            return ["pool_proposal needs reservation evidence or null"]
    return []


def needs_cpu_measurement(model, component, row):
    return (model.get("standalone_version") == 2 and component.get("type") == "cpu"
            and component.get("basis") == "assumed"
            and (row.get("status") in ("warn", "fail") or "cpu_observation" in model))


def card_document(model, result, out=None, plan=None, prices=None, repo=None):
    """Draft structured decision fields from the model. Missing inputs remain null until the agent supplies them."""
    normal = json.loads(json.dumps(model))
    capacity_calc.validate_model(normal)
    rows = {end: target_rows(normal, end) for end in (None, "low", "high")}
    if rows[None] is None:
        raise ValueError("model.json has no target; set the load the decision is for")
    target, base = result["target"], normal["baseline"]
    if not normal["components"]:
        return {"cards": [unknown_limit_card(normal, result)]}
    first = capacity_calc.target_subject(target, result["first_failure"].get("component"))
    if not first:
        raise ValueError("no first failure is modelled; write the card by hand")
    first = capacity_calc.shared_limit(normal["components"], first) or first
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
    if today or flips or guessed or defaults or needs_cpu_measurement(normal, component, row):
        decision = "measure first"
    else:
        allowed, reason = decision_for(first, rows, base.get("status"))
        over = [n for n, r in rows[None].items() if r["status"] != "ok"]
        risky = [n for n, r in rows["low"].items() if r["status"] == "fail"]
        if "keep" in allowed and not over and not risky:
            decision = "keep"
        elif allowed == {"change the code"}:
            decision = "change the code"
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
    worker = row.get("worker_check") if decision in ("change a setting", "add capacity") else None
    if worker and worker["outcome"]["action"] == "measure first":
        decision = "measure first"
    sizing = None
    if decision in ("change a setting", "add capacity"):
        sizing = pool_sizing(component, {c["name"]: c for c in normal["components"]}, target=target)
    if sizing and sizing.measurement:
        decision = "measure first"
    split = target["load_factor"] != target["data_factor"]
    phrase = card_break_point(component, base, row, target)
    goal = target["name"] if counted else capacity_calc.fmt_point(target["load"], target["load_unit"])
    if not counted and base["status"] in ("measured", "user-provided"):
        peak = capacity_calc.fmt_point(base["load"], base["load_unit"])
        origin = f" from {base['source']}" if base["status"] == "measured" else ""
        goal += f" ({target['load_factor']:g}x the {base['status']} baseline of {peak}{origin})"
    if split and target["data_gb"] is not None:
        goal += f" and {capacity_calc.fmt_point(target['data_gb'], 'GB')} ({target['data_factor']:g}x data)"
    basis = component.get("limit_basis", "evidence")
    evidence = [e for e in component.get("evidence") or [] if isinstance(e, dict) and e.get("quote")]
    if basis == "assumed":
        source = {"basis": "assumed", "limit": component["limit"]}
    elif basis == "documented":
        source = {"basis": "documented", "url": component.get("source_url")}
    elif evidence:
        source = {"cite": evidence[0]["cite"], "quote": evidence[0]["quote"]}
    else:
        raise ValueError(f"'{first}' has no evidence quote to cite; add one or mark its limit_basis")
    driver = top_driver(component)
    drives = f" {driver[0]} holds {driver[1]:.0%} of its demand." if driver and not row.get("queue_balance") else ""
    deciding = (robust or {}).get("deciding_input") if flips else None
    comps = {c["name"]: c for c in normal["components"]}
    decides = ""
    if deciding and deciding["changes_to"] is not None and not deciding["input"].startswith("jobs_per_success:"):
        unit = f" {deciding['unit']}" if deciding["unit"] else ""
        owner = comps[deciding["component"]].get("label") or deciding["component"]
        decides = (f" The assumed {deciding['input']} of {owner} decides it: {deciding['direction']} "
                   f"{deciding['threshold']:.3g}{unit} the action changes.")
    elif flips:
        decides = " The assumed ranges change the action."
    if guessed:
        conditional = row["conditional_limit"]
        phrase, _ = conditional_points(conditional)
        factors = f"{target['load_factor']:g}x traffic"
        if component["type"] == "storage" or split:
            factors += f" and {target['data_factor']:g}x data"
        context = f"Today's peak traffic is unknown. The conditional target is {factors}.{drives}"
    else:
        context = f"the target is {goal}.{drives}{decides}"
    if defaults:
        context += (f" That is the code's default; the deployment's {_names(defaults)} may set another, "
                    "so the limit is not known.")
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
    else:
        unpriced = decision == "add capacity" or (row.get("drivers") and decision != "keep")
        delta, currency = (None if unpriced else 0), "USD"
    change = None
    if decision == "change a setting":
        change = {"path": None, "setting": None, "old": None, "new": None}
        pool = component.get("checkout_pool") or {}
        proposal = pool.get("proposed_pool_size")
        if sizing and proposal and sizing.max_pool_size and proposal > pool["pool_size"]:
            source_line = next((e["cite"] for e in evidence if re.search(r"\bpool_size\b", e["quote"])), None)
            change.update(path=source_line, setting="pool_size", old=pool["pool_size"],
                          new=min(proposal, sizing.max_pool_size))
    elif decision == "add capacity":
        change = {"description": None, "limit": None}
    elif decision == "change the code":
        change = code_change(component)
    queue = None
    check = traffic_check(conditional, component) if guessed else unfinished_measurement()
    if not guessed:
        if flips:
            check.update(ranged_measurement(robust))
        elif component["type"] == "cpu" and component.get("basis") != "measured":
            check.update(what="container CPU seconds per request at peak", input="cpu_ms")
        elif row.get("endpoint_remedy") and not (defaults or today):
            profile, queue = remedy_check(row, normal)
            check.update(profile)
    if base["load"] is None:
        check = peak_measurement(base["load_unit"], conditional, standalone=model.get("standalone_version") == 2)
        if target["ready"] is None:
            context += " Target readiness is unknown."
    if defaults and base["load"] is not None:
        check["environment"] = list(defaults)
        if not check["what"]:
            check.update(what=f"the deployed values of {_names(defaults)}",
                         source="the running process's environment or its deployment config",
                         threshold={"operator": "below", "value": component["limit"] * row["utilization"],
                                    "unit": "units"}, outcome="the target fails")
    if worker:
        check.update(worker, source="request traces", window="the target traffic window")
        receipt = component.get("worker_dispatch")
        context += f" Mean worker time of {component['hold_ms']:g} ms occupies {row['utilization']:.0%} of worker capacity."
        if receipt:
            sample = capacity_calc.worker_sample(receipt)
            context += (f" At {sample['rps']:g} rps with {sample['workers']:g} workers, dispatch queue "
                        f"{sample['dispatch_queue_ms']:g} ms, downstream wait {sample['downstream_queue_ms']:g} ms, "
                        f"CPU {sample['cpu_utilization']:.0%}, database {sample['database_utilization']:.0%} "
                        f"(`{receipt['cite']}`).")
    after = next_limit("known", component, phrase) if decision == "keep" else next_limit()
    if decision == "measure first" or decision == "change the code":
        after = next_limit("unknown")
    if decision == "add capacity":
        proposal = proposed_capacity_fields(normal, step or first_step(read_next_plan(out)), component, target)
        if proposal:
            change, check, after = proposal
    if worker and decision == "change a setting":
        change.update(setting="workers", old=component["limit"], new=worker["outcome"]["workers"],
                      path=source.get("cite"))
    card = {"decision": decision, "component": first, "label": label, "break_point": phrase,
            "context": context, **proposal_fields(normal), "conditional": guessed, "evidence": source, "change": change,
            "cost": {"currency": currency, "amount": delta if number(delta) else None},
            "check_first": check, "next_limit": after}
    if "route_import" in normal:
        seconds = normal["route_import"]["bucket_seconds"]
        bucket = "busiest-hour mean" if seconds == 3600 else f"busiest {seconds:g} s mean"
        kind = "Hypothetical mix, unchanged holds" if "hypothetical_mix" in normal else "Exported mix"
        card["context"] += (f" {kind}, {bucket}. {component['hold_ms'] * component['per_request']:g} ms weighted hold per request, "
                            f"{row['demand']:g} of {row['limit']:g} slots assuming one pool.")
    if "pool_proposal" in normal:
        proposal = result["pool_proposal"]
        reviewed = comps[proposal["component"]]
        assessment = pool_sizing(reviewed, comps, target=target)
        card["pool_proposal"] = dict(proposal, supported_size=assessment.max_pool_size)
    if queue:
        card["queue"] = queue
    if "worker_dispatch" in component:
        card["worker_slots"] = True
    if sizing:
        card["pool_note"] = sizing.explanation
        if sizing.measurement and base["load"] is not None:
            check.update(sizing.measurement)
    work = card_work(row, base)
    if work:
        card["work"] = work
    if component["type"] == "storage" and counted and row.get("break_users") is not None:
        card["break_users"] = capacity_calc.fmt_users(row["break_users"], row.get("break_users_range"))
    document = {"cards": [card]}
    previous = compare_runs.previous_run(out, model) if out and ("conversation" in model or not model.get("standalone")) else None
    if previous:
        new = {"model.json": model, "capacity.json": result, "plan.json": plan, "prices.json": prices,
               "decision.json": document, "decision.md": decision_card.render(document)}
        card["since_last_run"] = compare_runs.compare(previous, out, new)["since_last_run"].removeprefix("Since last run: ")
    return document


def card_draft(model, result, out=None, plan=None, prices=None, repo=None):
    """Markdown preview retained for callers displaying a draft."""
    return decision_card.render(card_document(model, result, out, plan, prices, repo))


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def metric_flags(lines):
    """Find telemetry environment flags in the producer's configuration, separate from host and port settings."""
    return {next(group for group in lookup.groups() if group) for line in lines.splitlines()
            if re.search(r"\b(?:if|unless|when)\b", line) and not line.lstrip().startswith(("#", "//"))
            for lookup in ENV_LOOKUP.finditer(line)
            if re.search(r"METRICS?|TELEMETRY|PROMETHEUS|EXPORTER|OTEL", lookup.group(), re.I)}


def check_metric_source(at, check, repo):
    source = check.get("source") or ""
    claimed = f"{source} {check.get('what') or ''}"
    scrape = SCRAPE_ENDPOINT.search(claimed)
    metric = check.get("metric")
    if metric is None:
        if not scrape and not APP_TELEMETRY.search(claimed):
            return []
        config = resolve(repo, "config/initializers/prometheus_exporter.rb")
        flags = metric_flags(config.read_text(errors="replace")) if config else set()
        needs = ""
        if {EXPORTER_ENABLED, WEB_TIMINGS} <= flags:
            needs = f" Web request timings require {EXPORTER_ENABLED} and {WEB_TIMINGS}; name the flags and give a measurement fallback."
            if EXPORTER_LOCAL in flags and scrape:
                needs += f" An in-process exporter also requires {EXPORTER_LOCAL}."
        return [f"{at} Check first reads '{source}' without citing a producer for the exact metric; "
                f"set check_first.metric with its name and configuration evidence, or measure from logs.{needs}"]
    if not isinstance(metric, dict) or not METRIC_NAME.fullmatch(str(metric.get("name") or "")):
        return [f"{at} Check first metric needs its exact published name in check_first.metric.name"]
    name, evidence = metric["name"], metric.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        return [f"{at} Check first metric '{name}' needs configuration evidence with path:line and a quote"]
    flags = metric.get("flags", [])
    if not isinstance(flags, list) or not all(isinstance(flag, str) and re.fullmatch(r"[A-Z_][A-Z0-9_]*", flag) for flag in flags):
        return [f"{at} Check first metric.flags must list environment flag names"]

    errors, snippets = [], []
    for entry in evidence:
        error = evidence_error(repo, entry)
        if error:
            errors.append(f"{at} Check first metric evidence: {error}")
            continue
        _, lines = cited_text(repo, entry["cite"])
        code = squash("\n".join(line for line in lines.splitlines() if not line.lstrip().startswith(("#", "//"))))
        path = resolve(repo, CITATION.fullmatch(entry["cite"])[1])
        snippets.append((path, code))

    collected = " ".join(code for _, code in snippets)
    prefixes = {next(group for group in match.groups() if group is not None)
                for _, code in snippets if "bin/prometheus_exporter" in code for match in EXPORTER_PREFIX.finditer(code)}
    if len(prefixes) > 1:
        errors.append(f"{at} Check first cites more than one exporter prefix; cite the exporter serving this metric")
    prefix = next(iter(prefixes), "")
    if not name.startswith(prefix):
        errors.append(f"{at} Check first metric '{name}' needs the configured exporter prefix '{prefix}'")
    family = name.removeprefix(prefix)
    literal = rf"(?:['\"]{re.escape(family)}['\"]|:{re.escape(family)}\b)"
    definition = re.compile(rf"{METRIC_CONSTRUCTOR}(?:{literal}|[^)]{{0,120}}\b(?i:name)\s*[:=]\s*{literal})")
    producer_files = {path for path, code in snippets if definition.search(code)
                      or (family in WEB_METRICS and WEB_METRIC_HOOK in code)}
    if not producer_files:
        errors.append(f"{at} Check first configuration does not provide '{name}'; cite its metric registration or collector")
    required = set()
    for path in producer_files:
        required.update(metric_flags(path.read_text(errors="replace")) - {EXPORTER_LOCAL})
    if "MASTODON_PROMETHEUS_EXPORTER_PORT" in collected or re.search(r"\b(?:in-process|local exporter)\b", source, re.I):
        if EXPORTER_ENABLED in required:
            required.add(EXPORTER_LOCAL)
    if scrape:
        port = scrape["port"]
        serving = ("/metrics" in collected or "start_http_server(" in collected or
                   "MASTODON_PROMETHEUS_EXPORTER_PORT" in collected or "bin/prometheus_exporter" in collected)
        if not serving or (port and not re.search(rf"\b{port}\b", collected)):
            errors.append(f"{at} Check first has no configuration evidence for '{scrape.group()}'; cite the exporter route and port")
    missing = sorted(required - set(flags))
    if missing:
        errors.append(f"{at} Check first metric '{name}' depends on unverified flags {', '.join(missing)}; "
                      "name them in check_first.metric.flags")
    fallback = metric.get("fallback")
    if (required or flags) and (not nonempty(fallback) or SCRAPE_ENDPOINT.search(fallback) or not re.search(
        r"\b(?:time|measure|count|instrument|sample|record|logs?)\b", fallback, re.I
    )):
        errors.append(f"{at} Check first needs a measurement fallback when the exporter or its flags are unverified; "
                      "set check_first.metric.fallback to a way to collect the same input")
    return errors


def check_measurement(at, check, repo, out, component, defaults, calculated, conditional, missing_peak=False):
    """Check the observation and any outcome implied by the calculator's threshold."""
    errors = []
    if not nonempty(check.get("what")):
        errors.append(f"{at} Check first must name one measurement and the result that would reverse the decision; set check_first.what and check_first.outcome")
    if not nonempty(check.get("window")):
        errors.append(f"{at} Check first must give the observation window; set check_first.window, for example \"the daily peak hour\"")
    source = check.get("source")
    if not nonempty(source):
        errors.append(f"{at} Check first must say where to read the metric, or what to instrument; set check_first.source")
    else:
        errors += check_metric_source(at, check, repo)
    if check.get("method", "live") not in ("live", "load_test"):
        errors.append(f"{at} Check first method must be live or load_test; set check_first.method")
    threshold = check.get("threshold")
    unlimited = conditional and conditional["today"] is None
    joint = calculated and calculated["threshold"] is None
    if joint and threshold is not None:
        errors.append(f"{at} Check first needs several measurements; keep check_first.threshold null")
    elif not (threshold is None and (unlimited or joint)):
        if not decision_card.valid_threshold(threshold):
            errors.append(f"{at} Check first needs the threshold. {decision_card.THRESHOLD_HINT}")
        elif conditional and conditional["today"] is not None:
            value, unit = threshold["value"], threshold["unit"]
            if not (threshold["operator"] in ("at least", ">=", "above", ">") and unit == conditional["unit"]
                    and math.isclose(value, conditional["today"], rel_tol=0.01)):
                errors.append(f"{at} Check first must give today's measurement threshold of {conditional_points(conditional)[1]} for the relative target; "
                              f"set check_first.threshold to at least {conditional['today']:g} {conditional['unit']}")
        elif calculated:
            cutoff = calculated["threshold"]
            value, unit = threshold["value"], threshold["unit"]
            if calculated["input"] == "hit_ratio" and unit == "%":
                value, unit = value / 100, ""
            operators = {">": "above", "<": "below", ">=": "at least", "<=": "at most"}
            operator = operators.get(threshold["operator"], threshold["operator"])
            if (operator, value, unit) != (cutoff["operator"], cutoff["value"], cutoff["unit"]):
                errors.append(f"{at} Check first must state the threshold that flips the decision; "
                              f"set check_first.threshold to {json.dumps(cutoff)}")
    if calculated:
        owner, key = calculated["component"], calculated["input"]
        what = check.get("what")
        if ((check.get("component"), check.get("input")) != (owner, key)
                or (nonempty(what) and squash(what) != calculated["what"])):
            errors.append(f"{at} Check first must measure what decides it: {key} for '{owner}'; "
                          "keep check_first.what, check_first.component and check_first.input from the draft")
        if check.get("outcome") != calculated["outcome"]:
            errors.append(f"{at} Check first outcome does not follow across the assumed ranges; "
                          f"set check_first.outcome to {json.dumps(calculated['outcome'])}")
    elif isinstance(check.get("outcome"), dict):
        errors.append(f"{at} Check first has a structured outcome without a computed decision threshold or ranges; "
                      "use the check_first fields from the draft")
    if not calculated and not missing_peak and component.get("type") == "cpu" and component.get("basis") != "measured" and check.get("input") not in (
        "cpu_ms", "background_cpu_ms", "background_vcpu"
    ):
        errors.append(f"{at} Check first must name the CPU measurement that replaces the assumed CPU time; set check_first.input to cpu_ms")
    environment = check.get("environment", [])
    if not isinstance(environment, list) or not all(isinstance(v, str) for v in environment):
        errors.append(f"{at} Check first environment must list deployed variable names; set check_first.environment to a list of names")
    elif any(name not in environment for name in defaults):
        errors.append(f"{at} Check first must read the deployed value of {', '.join(defaults)}: the limit of '{component.get('name')}' is the code's default for it; "
                      f"set check_first.environment to {json.dumps(list(defaults))}")
    return errors


def check_change(at, repo, decision, change):
    if decision == "change a setting":
        if not isinstance(change, dict) or not nonempty(change.get("path")) or not CITATION.fullmatch(change["path"]) or not nonempty(change.get("setting")) or any(
            not (number(change.get(k)) or nonempty(change.get(k))) for k in ("old", "new")
        ):
            return [f"{at} Change needs path:line, the setting, its old value and the new value"]
        path, name, old, new = change["path"], change["setting"], str(change["old"]), str(change["new"])
        error, line = cited_text(repo, path)
        if error:
            return [f"{at} Change: {error}"]
        if name not in line or not re.search(rf"(?<![\w.]){re.escape(old)}(?![\w.])", line):
            return [f"{at} Change: '{name}' with the old value '{old}' is not on {path}"]
        if old == new:
            return [f"{at} Change: the new value is the old value"]
    elif decision == "add capacity" and not (isinstance(change, dict) and nonempty(change.get("description"))):
        return [f"{at} Change must name the exact resource to add"]
    elif decision == "change the code":
        if not isinstance(change, dict) or not nonempty(change.get("path")) or not CITATION.fullmatch(change["path"]):
            return [f"{at} Change needs the path:line of the code to change and what changes there"]
        error, _ = cited_text(repo, change["path"])
        if error:
            return [f"{at} Change: {error}"]
        if not nonempty(change.get("description")) or len(change["description"].split()) < 3:
            return [f"{at} Change must say what the code change does, not only where"]
    elif decision in ("keep", "measure first") and change is not None:
        return [f"{at} decision '{decision}' changes nothing; Change must be 'none'"]
    return []


def check_card(repo, out, model, document, fresh, priced, plan=None):
    """Validate card fields against the repository and model. Markdown is a deterministic projection."""
    where = "decision.json"
    if not isinstance(document, dict) or not isinstance(document.get("cards"), list) or not document["cards"]:
        return [f"{where} has no cards; provide a nonempty cards array"], {}
    cards = document["cards"]
    if not all(isinstance(c, dict) for c in cards):
        return [f"{where} cards must be objects"], {}
    failures = []
    if set(document) != {"cards"}:
        failures.append(f"{where} has fields outside the cards array; move them into a card or remove them")
    if len(cards) > MAX_CARDS:
        failures.append(f"{where} has {len(cards)} cards; at most {MAX_CARDS} (one decision, up to two further): remove the last {len(cards) - MAX_CARDS}")
    computed = {"cards": [], "previous_run": None}
    try:
        normal = json.loads(json.dumps(model))
        capacity_calc.validate_model(normal)
        rows = {end: target_rows(normal, end) for end in (None, "low", "high")}
    except (ValueError, KeyError, TypeError, AttributeError):
        normal, rows = None, None  # the rejected model is reported by the capacity checks
    if normal:
        failures += check_interpretation(normal, cards[0])
        for i, card in enumerate(cards):
            expected = proposal_fields(normal) if i == 0 else {}
            if {k: card[k] for k in ("request", "interpretation", "selection") if k in card} != expected:
                failures.append(f"{where} card {i + 1} must preserve the selection and request. Keep proposal_answer in model.json only")
    if normal and not normal["components"] and fresh and fresh[0].get("target"):
        card = unknown_limit_card(normal, fresh[0])
        if document != {"cards": [card]}:
            failures.append(f"{where} without a modeled resource limit must keep the generated measure-first card")
        if card["evidence"]:
            error = evidence_error(repo, card["evidence"])
            if error:
                failures.append(f"model.json workload_evidence: {error}")
        words = len(decision_card.render_card(card).split())
        if words > MAX_CARD_WORDS:
            failures.append("workload_evidence quote is too long for the card")
        return failures, {"cards": [{"decision": "measure first", "component": None, "words": words}]}
    if rows and rows[None] is None:
        failures.append("model.json has no target; a decision card needs the load the decision is for: set target, for example \"10x\"")
    components = {c["name"]: c for c in normal["components"]} if normal else {}
    base = normal["baseline"] if normal else {}
    target = fresh[0].get("target") if fresh else None
    first = capacity_calc.target_subject(target, fresh[0]["first_failure"].get("component")) if target else None
    replicated = first if first and normal and capacity_calc.shared_limit(normal["components"], first) else None
    if replicated:
        first = capacity_calc.shared_limit(normal["components"], first)
    counted = "users" in base
    judged = bool(rows and rows[None])
    robust = fresh[0].get("robustness") if fresh else None
    guessed = bool(base) and guessed_load(base)
    urgent = {first} | ({n for n, row in rows["low"].items() if row["status"] == "fail"} if judged else set())
    subjects = []
    next_plan = read_next_plan(out) if cards[0].get("decision") in CHANGES else None
    for n, card in enumerate(cards[:MAX_CARDS], 1):
        at, decision = f"{where} card {n}", card.get("decision")
        try:
            rendered = decision_card.render_card(card)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
            failures.append(f"{at} cannot be rendered: {exc}; give that field the type the draft has")
            continue
        before = len(failures)
        if n == 1 and normal and ("conversation" in normal or normal.get("standalone_version") == 2) and fresh and judged:
            expected = card_document(normal, fresh[0], plan=plan)["cards"][0]
            if card.get("context") != expected["context"]:
                failures.append(f"{at} keep the scoped proposal, measurement and scenario from the draft")
        if n == 1 and normal and "pool_proposal" in normal and fresh and judged:
            expected = card_document(normal, fresh[0], plan=plan)["cards"][0]
            for key in ("pool_proposal", "context", "pool_note"):
                if not same(card.get(key), expected.get(key)):
                    failures.append(f"{at} keep the generated pool_proposal and {key} from the draft")
            proposal = expected["pool_proposal"]
            failures += proposal_evidence(repo, out, components[proposal["component"]], components, proposal)
            if decision not in CHANGES and out and (Path(out) / "next.json").exists():
                failures.append(f"{at} the requested pool increase is not an endorsed step. Omit next.json")
        elif "pool_proposal" in card:
            failures.append(f"{at} unexpected pool_proposal")
        words = sum(any(ch.isalnum() or ch == "_" for ch in word) for word in rendered.split())
        if words > MAX_CARD_WORDS:
            failures.append(f"{at} has {words} words; at most {MAX_CARD_WORDS}: cut {words - MAX_CARD_WORDS} from context, change or check_first")
        if decision not in DECISIONS:
            failures.append(f"{at} decision '{decision}' is not one of: {', '.join(DECISIONS)}; keep the decision the draft gives")
        subject = card.get("component")
        component = components.get(subject, {}) if isinstance(subject, str) else {}
        computed["cards"].append({"decision": decision, "component": subject, "words": words})
        mandatory = ("decision", "component", "label", "break_point", "evidence", "cost", "change", "check_first", "next_limit")
        missing = [key for key in mandatory if key not in card]
        if missing:
            failures.append(f"{at} missing fields: {', '.join(missing)}")
        if type(card.get("conditional", False)) is not bool:
            failures.append(f"{at} conditional must be a boolean; keep the draft's value")
        if not component:
            failures.append(f"{at} Why does not name a modelled component by its label in model.json; set component to a component name "
                            "from model.json, as the draft does")
            continue
        if not LABEL.fullmatch(str(card.get("label", ""))) or card.get("label") != component.get("label"):
            failures.append(f"{at} Why names '{subject}' incorrectly; use its label '{component.get('label')}'")
        rate = RATE.search(rendered.replace("*", "").replace("`", "")) if counted else None
        if rate:
            failures.append(f"{at} states a rate ('{rate.group()}'); with baseline.users a card gives break points in active users only: remove it")
        today, low = fails_today(base, component)
        defaults = env_defaults(component)
        row = rows[None][subject] if judged else {}
        work = card_work(row, base)
        if ("work" in card or (work and "jobs_per_success" in work)) and not same(card.get("work"), work):
            failures.append(f"{at} Why endpoint work differs from the modeled target; keep work from the draft")
        target_limit = row.get("conditional_limit")
        bp = card.get("break_point")
        options = break_points(component, base)
        user_point = None
        if counted and row.get("break_users") is not None:
            user_point = capacity_calc.fmt_users(row["break_users"], row.get("break_users_range"))
        if target_limit:
            required = [conditional_points(target_limit)[0]]
        elif component["type"] == "storage":
            required = [" to ".join(options[1])]
        elif user_point:
            required = [user_point]
        else:
            required = [" to ".join(option) for option in options if option]
        def same_point(value, point):
            if not isinstance(value, str):
                return False
            clean = squash(value.replace("*", "")).casefold()
            point = squash(point).casefold()
            if "active users" in point:
                return clean.replace(",", "") == point.replace(",", "")
            return clean == point
        if required and not any(same_point(bp, point) for point in required):
            if user_point and component["type"] != "storage":
                failures.append(f"{at} Why does not state the break point of '{subject}' in active users as capacity_calc.py words it: '{required[0]}'; set break_point to that")
            else:
                units = " in GB" if component["type"] == "storage" else ""
                failures.append(f"{at} Why does not state the break point of '{subject}'{units} as capacity_calc.py prints it: '{required[0]}'; set break_point to that")
        if component["type"] == "storage" and user_point and not same_point(card.get("break_users"), user_point):
            failures.append(f"{at} Why does not state the break point of '{subject}' in active users as capacity_calc.py words it: '{user_point}'; set break_users to that")
        if guessed and decision == "measure first" and card.get("conditional") is not True:
            failures.append(f"{at} Why must qualify the target as conditional on today's traffic; set conditional to true")
        if subject in subjects:
            failures.append(f"{at} is about '{subject}' again; further cards are for independent decisions: remove this card")
        subjects.append(subject)
        if n == 1 and replicated and subject == replicated:
            pool, shared = components[replicated], components[first]
            bound = capacity_calc.replica_factor(pool)
            most = bound.get("max_replicas", bound["replicas"])
            failures.append(f"{at} is about '{replicated}', but its {pool['limit'] / bound['replicas']:g} per replica x "
                            f"{most:g} replicas = {pool['limit'] / bound['replicas'] * most:g} exceeds the "
                            f"{shared['limit']:g} of '{first}', which every replica shares: make the card about "
                            f"'{first}', labelled '{shared.get('label')}'")
        elif n == 1 and first and subject not in urgent:
            failures.append(f"{at} is about '{subject}'; the first card is about the first failure '{first}' or a component that can fail at the target: "
                            "start again from the draft capacity_calc.py --emit-card writes")
        observation = card.get("check_first") or {}
        change = card.get("change")
        setting = change.get("setting") if isinstance(change, dict) else None
        sizing = pool_sizing(component, components, setting=setting, target=target)
        worker = row.get("worker_check") if not (guessed or today or defaults or (robust and robust["action_changes"])) else None
        if decision == "change the code":
            worker = None  # A separately supported demand reduction does not raise worker capacity.
        if worker:
            outcome = worker["outcome"]
            if outcome["action"] == "measure first" and decision in ("change a setting", "add capacity"):
                failures.append(f"{at} worker occupancy alone cannot justify a change; keep measure first")
            if outcome["action"] == "change" and decision == "change a setting" and (
                    setting != "workers" or str(change.get("old")) != str(component["limit"])
                    or str(change.get("new")) != str(outcome["workers"])):
                failures.append(f"{at} use the supported setting of {outcome['workers']} workers")
        pool_measure = sizing and sizing.measurement and decision == "measure first" and row.get("status") in ("warn", "fail") and not (
            row.get("endpoint_remedy") or guessed or today or defaults or (robust and robust["action_changes"]))
        budget = fresh[0].get("database_budgets", {}).get(subject, {}) if fresh else {}
        shared_change = setting == "pool_size" and (budget.get("peak_sessions") or budget.get("modeled_peak_sessions")
                                                    or budget.get("unverified_client_maxima"))
        if (shared_change or card.get("pool_note")) and (not sizing or card.get("pool_note") != sizing.explanation):
            failures.append(f"{at} pool_note differs from the modeled checkout arithmetic")
        if pool_measure:
            required = sizing.measurement if budget.get("unverified_client_maxima") else ("what", "threshold")
            if card.get("pool_note") != sizing.explanation or any(observation.get(k) != v for k, v in sizing.measurement.items()
                                                          if k in required):
                failures.append(f"{at} keep the pool arithmetic and deciding measurement from the draft: {sizing.measurement['what']}")
        change_errors = check_change(at, repo, decision, change)
        if decision == "add capacity" and sizing and sizing.measurement:
            failures.append(f"{at} adding pool capacity is unsupported. {sizing.explanation}")
        if not change_errors and decision == "change a setting" and setting == "pool_size":
            try:
                old, proposed = float(change["old"]), float(change["new"])
            except (ValueError, KeyError, TypeError, OverflowError):
                old, proposed = 0, math.nan
            if not proposed.is_integer() or proposed < 0:
                failures.append(f"{at} pool_size must be a nonnegative integer")
            elif component.get("checkout_pool", {}).get("pool_size") not in (None, old):
                failures.append(f"{at} old pool_size must match the modeled pool")
            elif proposed == 0 or proposed > old:
                if not sizing or sizing.max_pool_size is None:
                    reason = sizing.explanation if sizing else "No pool caller model."
                    failures.append(f"{at} pool_size increase unsupported. {reason}")
                elif proposed == 0 or proposed > sizing.max_pool_size:
                    failures.append(f"{at} pool_size must fit the caller and downstream bounds (at most {sizing.max_pool_size:g}). {sizing.explanation}")
        if n == 1 and today and decision in DECISIONS:
            storage = components[subject]["type"] == "storage"
            unit = "GB" if storage else base["load_unit"]
            current = base["data_gb"] if storage else base["load"]
            if decision != "measure first":
                failures.append(
                    f"{at} decision '{decision}' does not match capacity.json: the low end of the first failure's range "
                    f"({capacity_calc.fmt_point(low, unit)}) is at or below today's load "
                    f"({capacity_calc.fmt_point(current, unit)}), so the model cannot say the system works now; "
                    "the decision is measure first")
            elif observation.get("method") == "load_test":
                failures.append(f"{at} Check first must name a measurement from the running system, not a load test: "
                                "the model cannot say the system works at today's load; set check_first.method to live")
        elif guessed and decision in DECISIONS:
            if decision != "measure first":
                failures.append(f"{at} decision '{decision}' rests on a guessed load: baseline.status is "
                            f"{base.get('status')}; the decision is measure first until a measured or user-provided "
                            "baseline establishes today's traffic")
        elif n == 1 and defaults and decision in DECISIONS:
            if decision != "measure first":
                failures.append(f"{at} decision '{decision}' rests on the code's defaults: the limit of '{subject}' is what "
                                f"the code falls back to when {', '.join(defaults)} "
                                f"{'is' if len(defaults) == 1 else 'are'} not set, and the deployment may set another; "
                                "the decision is measure first, and Check first reads their deployed values")
        elif n == 1 and subject and robust and robust["action_changes"] and decision in DECISIONS:
            if decision != "measure first":
                failures.append(f"{at} decision '{decision}' does not hold across the assumed ranges: "
                                f"{flip_reason(robust, components)}; the decision is measure first")
        elif n == 1 and needs_cpu_measurement(model, component, row):
            if decision != "measure first":
                failures.append(f"{at} measure service CPU demand before recommending capacity")
        elif subject and judged and decision in DECISIONS:
            allowed, reason = decision_for(subject, rows, base.get("status"))
            over = [f"{name} at {row['utilization']:.0%}" for name, row in rows[None].items() if row["status"] != "ok"]
            risky = [name for name, row in rows["low"].items() if row["status"] == "fail"]
            if decision == "keep" and n > 1:
                failures.append(f"{at} decision 'keep' belongs on the first card only; remove this card")
            elif decision == "keep" and (over or risky):
                failures.append(f"{at} decision 'keep' does not match capacity.json: every modelled component must "
                                "stay under the warn level at the target, and " + (
                                    ", ".join(over) + " of its limit" if over else
                                    f"{', '.join(risky)} can fail there at the low end of an assumed input")
                                + "; keep the decision the draft gives")
            elif decision not in allowed and not pool_measure and not (worker and decision == "measure first"):
                failures.append(f"{at} decision '{decision}' does not match capacity.json: '{subject}' {reason}; "
                                f"the decision is {' or '.join(sorted(allowed))}")
        evidence = card.get("evidence")
        basis = component.get("limit_basis", "evidence")
        if not isinstance(evidence, dict):
            failures.append(f"{at} Why needs one citation or the basis of its limit; keep the draft's evidence")
        elif basis == "evidence":
            if evidence.get("basis", "evidence") != "evidence" or "limit" in evidence or "url" in evidence:
                failures.append(f"{at} Why needs evidence from the cited lines for '{subject}'; set evidence to one of its model.json evidence entries")
            if not nonempty(evidence.get("cite")) or not nonempty(evidence.get("quote")):
                failures.append(f"{at} Why needs one citation: path:line and the quoted text; set evidence.cite and evidence.quote from model.json")
            else:
                error = evidence_error(repo, evidence)
                if error:
                    failures.append(f"{at} Why: {error}")
        elif evidence.get("cite") or evidence.get("quote"):
            failures.append(f"{at} Why cites a file, but the limit of '{subject}' is {basis}; keep the draft's evidence")
        elif basis == "assumed" and (evidence.get("basis") != basis or evidence.get("limit") != component["limit"]):
            failures.append(f"{at} Why must say the limit of '{subject}' is assumed; set evidence to {{\"basis\": \"assumed\", \"limit\": {component['limit']:g}}}")
        elif basis == "documented" and (evidence.get("basis") != basis or not evidence.get("url") or evidence["url"] != component.get("source_url")):
            failures.append(f"{at} Why must give the source of the documented limit of '{subject}'; set evidence to {{\"basis\": \"documented\", \"url\": \"{component.get('source_url')}\"}}")
        if "change" not in card:
            failures.append(f"{at} is missing Change")
        else:
            failures.extend(change_errors)
        cost = card.get("cost")
        amount = cost.get("amount") if isinstance(cost, dict) else None
        if not isinstance(cost, dict) or "amount" not in cost or (amount is not None and not number(amount)) or not re.fullmatch("[A-Z]{3}", str(cost.get("currency", ""))):
            failures.append(f"{at} Cost must be a monthly amount or 'unknown' with a currency; set cost to {{\"amount\": <number or null>, \"currency\": \"USD\"}}")
        elif decision == "change a setting" and amount is not None and not (n == 1 and (first_step(plan) or first_step(next_plan))):
            failures.append(f"{at} Cost needs billing evidence for this setting change in its plan step; write 'unknown'")
        elif amount and not priced:
            failures.append(f"{at} Cost states an amount but this run has no verified price in prices.json; write 'unknown'")
        calculated = worker
        queue = None
        remedy = row.get("endpoint_remedy")
        if remedy and not (today or defaults or guessed or needs_cpu_measurement(model, component, row)
                           or (robust and robust["action_changes"])):
            calculated, queue = remedy_check(row, normal)
        if not same(card.get("queue"), queue):
            failures.append(f"{at} keep the calculated queue balance from the draft")
        if row.get("drivers") and decision == "measure first":
            if amount is not None or card.get("next_limit") != next_limit("unknown"):
                failures.append(f"{at} unresolved remedy needs unknown cost and next limit")
            if n == 1 and (first_step(plan) or (out and (Path(out) / "next.json").exists())):
                failures.append(f"{at} no next.json or endorsed plan for an unresolved remedy. Keep scenarios separate")
        if calculated and remedy == "change the code" and decision == remedy:
            if amount == 0 and not (priced and first_step(plan)):
                failures.append(f"{at} a code change without billing evidence has unknown cost")
            if change != code_change(component):
                failures.append(f"{at} use the cited avoidable_work change for this endpoint")
            if n == 1:
                failures += check_code_projection(at, normal, component, card, next_plan)
        if n == 1 and not guessed and robust and robust["action_changes"]:
            if decision == "measure first" or isinstance(observation.get("outcome"), dict):
                calculated = ranged_measurement(robust)
        missing_peak = base.get("load") is None
        cutoff = target_limit if guessed else None
        if missing_peak and cutoff and cutoff["unit"] != base["load_unit"]:
            cutoff = {**cutoff, "today": None}
        if missing_peak and observation.get("input") != "baseline.load":
            failures.append(f"{at} Check first must measure the missing peak load")
        failures += check_measurement(at, observation, repo, out, component, defaults if n == 1 and not missing_peak else [],
                                      calculated, cutoff, missing_peak)
        after = card.get("next_limit") or {}
        following = after.get("component")
        if after.get("status") == "known":
            if not isinstance(following, str) or following not in components or not nonempty(after.get("break_point")):
                failures.append(f"{at} Next limit after this must name a modelled component by its label and give its break point")
            elif after.get("label") != components[following].get("label"):
                failures.append(f"{at} Next limit after this must use the label '{components[following].get('label')}'; set next_limit.label to it")
        elif after.get("status") not in ("none", "unknown") or any(after.get(k) is not None for k in ("component", "label", "break_point")):
            failures.append(f"{at} Next limit after this must name a modelled component by its label, or say none or unknown")
        if not isinstance(after.get("shortfall"), bool):
            failures.append(f"{at} next_limit.shortfall must be a boolean; set it to true when the target still fails after the change, else false")
        if n == 1 and decision in CHANGES:
            verified = priced if isinstance(priced, dict) else {}
            if decision == "change a setting" and not first_step(plan):
                if (worker and setting == "workers") or setting == "pool_size" or amount is not None or setting_delta(next_plan, component, verified) is not None:
                    failures += plan_match(at, subject, component, decision, card, next_plan, verified, "next.json")
            else:
                failures += plan_match(at, subject, component, decision, card, plan, verified)
        driver = top_driver(component) if decision in CHANGES else None
        if driver and squash(driver[0]).lower() not in squash(rendered).lower():
            failures.append(f"{at} '{driver[0]}' holds {driver[1]:.0%} of the demand on '{component.get('label')}'; name it, and say whether cutting its demand beats raising the limit")
        if "<fill" in rendered.casefold() and len(failures) == before:
            # The field checks above name what is missing; this catches a draft prompt they do not cover.
            failures.append(f"{at} still has a placeholder; complete its fields in decision.json")
        if n == 1 and judged and decision in CHANGES:
            first_card = (at, after.get("shortfall") is True, still_failing(normal, next_plan, subject, following))
    if "first_card" in locals():
        at, shortfall, failing = first_card
        remaining = [(name, c) for name, c in failing if name not in subjects[1:]]
        if remaining and not shortfall:
            name, c = remaining[0]
            point = " to ".join(break_points(c, base)[0] or break_points(c, base)[1]) or "an unknown point"
            failures.append(f"{at} the change does not reach the target: '{c.get('label') or name}' still fails there (breaks at {point}); say so on the card or add a card for it")
    # One line about the previous run, as compare_runs.py prints it, when there is one.
    since = (cards[0].get("since_last_run") or "")
    previous = None
    try:
        if "conversation" in model or not model.get("standalone"):
            previous = compare_runs.previous_run(out, model)
        line = compare_runs.compare(previous, out)["since_last_run"] if previous else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        if "conversation" in model:
            failures.append(f"Cannot verify prior card: {exc}")
        line = None
    if previous and line:
        computed["previous_run"] = str(previous)
        if squash(line.split(":", 1)[1]).rstrip(".").lower() != squash(since).rstrip(".").lower():
            failures.append(f"{where} card 1 needs the line compare_runs.py prints for the previous run: '{line}'; set since_last_run to the text after 'Since last run: '")
    elif since:
        failures.append(f"{where} card 1 has a 'Since last run' line but there is no previous run next to this one; remove since_last_run")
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


def hold_high(model, component):
    """The longest hold_ms a request can give this component: its range's high end, its hold_ms, or the longest
    hold an endpoint gives it. None when the model gives no hold time."""
    holds = [component.get("hold_ms"), ((component.get("ranges") or {}).get("hold_ms") or {}).get("high")]
    for endpoint in model.get("endpoints") or []:
        use = ((endpoint.get("components") or {}) if isinstance(endpoint, dict) else {}).get(component.get("name"))
        holds.append(use.get("hold_ms") if isinstance(use, dict) else None)
    holds = [h for h in holds if number(h)]
    return max(holds) if holds else None


def check_outbound_holds(repo, out, model, where="model.json"):
    """A concurrency component whose request runs an awaited outbound call is held until that call returns,
    which can take up to the call's effective timeout (scan_repo.outbound_calls). The call is on the
    component's request path when its evidence cites the call's line, or a call of the function it sits in."""
    import scan_repo  # scan_repo imports this module
    comps = [c for c in model.get("components") or [] if isinstance(c, dict) and c.get("type") == "concurrency"]
    if not comps:
        return []
    calls = [c for c in scan_repo.outbound_calls(repo, out) if c["timeout"]]
    failures = []
    for component in comps:
        high = hold_high(model, component)
        if high is None:
            continue
        cited, texts = set(), []
        for entry in component.get("evidence") or []:
            match = CITATION.match(str(entry.get("cite", ""))) if isinstance(entry, dict) else None
            if not match:
                continue
            start, end = int(match.group(2)), int(match.group(3) or match.group(2))
            cited |= {(match.group(1), n) for n in range(start, end + 1)}
            error, text = cited_text(repo, entry["cite"])
            texts.append("" if error else text)
        for call in calls:
            name = call["function"]
            runs = (call["path"], call["line"]) in cited or (
                name and any(re.search(rf"(?<![\w.]){re.escape(name)}\s*\(", text) for text in texts))
            bound = call["timeout"]
            if runs and high < bound["ms"]:
                failures.append(
                    f"{where} component '{component.get('name')}': its request awaits {call['client']} at "
                    f"{call['path']}:{call['line']} ({call['quote'][:60]}), which can wait up to {bound['ms']:g} ms, "
                    f"the {'call' if bound['source'] == 'own' else bound['source']} timeout at {bound['cite']} "
                    f"({bound['quote'][:60]}); hold_ms reaches only {high:g} ms: raise ranges.hold_ms.high to at "
                    "least that timeout")
                break
    return failures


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
                                "measurement that replaces the assumption): add them, taking the range from limits.md")
        if c.get("quota_status") == "verified" and not live:
            failures.append(f"{at}: quota_status is verified but deployment.json does not show the live deployment "
                            "verified; use configured")
    return failures


def check_contention(model, where="model.json"):
    return [f"{where} concurrency component '{c.get('name', '?')}' is not measured and has no verify_with load test; "
            "set verify_with to the measurement that would confirm its hold time"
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
                            "and cost_status is not unverified/unknown; add the verified price id to price_refs, or set "
                            "cost_status to unverified")
    cited = sorted({currency[ref] for step in plan.get("steps", []) if isinstance(step, dict)
                    for ref in step.get("price_refs") or [] if isinstance(ref, str) and currency.get(ref)})
    if len(cited) > 1:
        failures.append(f"plan.json cites prices in mixed currencies ({', '.join(cited)}); "
                        "step costs cannot be summed and are never converted: cite prices in one currency")
    plan_currency = str(plan.get("currency") or "USD").upper()
    other = [c for c in cited if c != plan_currency]
    if other:
        failures.append(f"plan.json currency {plan_currency} differs from cited price currency "
                        f"{', '.join(other)}; costs are never converted: set plan.json currency to {other[0]}")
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


def main(argv=None, *, persist=True):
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
              "card": ("model.json", "capacity.json", "decision.json", "decision.md")}.get(
        args.mode, ("model.json", "plan.json", "REPORT.md", "architecture.md", "prices.json", "capacity.json"))
    failures = [f"{n} is missing; {MAKE.get(n, 'write it as full-report.md says')}" for n in needed if art[n] is None]
    failures += [f"{n} must be a JSON object; rewrite it as one {{...}}" for n in ("model.json", "plan.json", "deployment.json",
                                                         "infra-coverage.json", "prices.json", "capacity.json")
                 if art[n] is not None and not isinstance(art[n], dict)]
    # Without a model, the checks that read it would only repeat that it is missing; the rest still run.
    modelled = isinstance(art["model.json"], dict)
    model = art["model.json"] if modelled else {}
    plan = art["plan.json"] if isinstance(art["plan.json"], dict) else {}
    docs = {n: art[n] for n in ("REPORT.md", "architecture.md", "decision.md") if art[n]}
    if modelled:
        if "conversation" in model:
            failures += compare_runs.check_scope(out, model)
        elif "hypothetical_mix" in model:
            failures.append("Hypothetical route shares need a scoped conversation and prior checked run")
        failures += check_citations(repo, model) + check_limits(model) + check_labels(model)
        if model.get("standalone") or "route_import" in model or "cpu_observation" in model:
            import source_model
            failures += source_model.check_source(repo, out, model)
        if "unmodeled_limits" in model:
            limits = model["unmodeled_limits"]
            if not isinstance(limits, list) or not all(isinstance(c, dict) and number(c.get("limit"))
                                                       and c["limit"] > 0 for c in limits):
                failures.append("model.json unmodeled_limits needs a list of positive configured limits")
            else:
                pending = {"components": limits}
                failures += check_citations(repo, pending, "unmodeled_limits") + check_limits(pending, "unmodeled_limits")
        failures += check_fanout_sources(repo, model)
        failures += check_cpu(model, art["deployment.json"]) + check_cpu_limits(repo, out, model)
        failures += check_outbound_holds(repo, out, model)
        failures += check_guessed_ranges(model, repo, out)
        failures += check_traffic(repo, model, docs)
        failures += check_measured_sources(repo, out, model, art["deployment.json"])
    failures += check_steps(repo, plan)
    if not (light and art["deployment.json"] is None):
        failures += check_deployment(repo, out, art["deployment.json"], plan, model)
    coverage_failures, computed_coverage = check_coverage(repo, out, art["infra-coverage.json"],
                                                          art["REPORT.md"] or "", light,
                                                          model if args.mode == "card" and modelled else None, persist=persist)
    failures += coverage_failures
    if light and art["plan.json"] is None:
        computed_plan = {"skipped": f"{args.mode} mode"}
        try:  # with no plan to check, the model is still run through the calculator
            if modelled:
                capacity_calc.analyze(model)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            failures.append(f"capacity_calc rejected model: {exc}; fix model.json, then rerun capacity_calc.py")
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
    failures += check_doc_quotes(repo, {name: value for name, value in docs.items() if name != "decision.md"})
    if quick and art["REPORT.md"] and not QUICK_RUN.search(art["REPORT.md"]):
        failures.append("REPORT.md does not say this is a quick run (no prices, no plan); add the words \"quick run\"")
    fresh = fresh_capacity(model, art["prices.json"])
    failures += check_capacity(art["capacity.json"], fresh)
    failures += check_report(model, plan, art["REPORT.md"], fresh)
    computed = {"coverage": computed_coverage, "plan": computed_plan, "prices": computed_prices}
    document = art["decision.json"]
    if document is not None:
        entries = art["prices.json"].get("entries") if isinstance(art["prices.json"], dict) else None
        priced = {e["id"]: e for e in entries or [] if isinstance(e, dict) and e.get("id")
                  and e["id"] not in computed_prices.get("unverified", [])}
        card_failures, computed["decision"] = check_card(repo, out, model, document, fresh, priced, plan)
        failures += card_failures
        try:
            rendered = decision_card.render(document)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
            failures.append(f"decision.json cannot be rendered: {exc}; give that field the type the draft has, then run decision_card.py")
        else:
            if art["decision.md"] != rendered and art["decision.md"] is not None:
                failures.append(f"decision.md differs from decision.json; {MAKE['decision.md']} again")
            failures += check_report(model, plan, rendered, fresh, "decision.md", headline=False)
            if art["decision.md"] is None and args.mode != "card":
                failures.append(f"decision.md is missing; {MAKE['decision.md']}")
    elif art["decision.md"] is not None and args.mode != "card":
        failures.append(f"decision.json is missing; {MAKE['decision.json']}")
    if not persist:
        for failure in failures:
            print(f"FAIL {failure}")
        return int(bool(failures))
    if args.mode == "card" and not failures:
        computed["fingerprint"] = compare_runs.fingerprint(out)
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
