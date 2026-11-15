#!/usr/bin/env python3
"""Check analysis artifacts against the source tree before reporting.

Usage:
  check_artifacts.py --repo SOURCE_ROOT --out OUTPUT_DIR [--since ISO_TIME] [--mode full|quick]

Reads model.json, capacity.json, plan.json, deployment.json, infra-coverage.json,
prices.json, REPORT.md and architecture.md from OUTPUT_DIR. Writes OUTPUT_DIR/checks.json
({"status", "mode", "failures", "computed"}), rewrites infra-coverage.json "status"
with the computed coverage status, and prints one line per failure.
--mode quick is for a run that stops after the capacity model: model.json, capacity.json and
REPORT.md are required, the report must say it is a quick run, and plan.json, prices.json,
deployment.json, infra-coverage.json and architecture.md are checked only when present.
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import capacity_calc  # noqa: E402
import check_prices  # noqa: E402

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
             "prices.json", "REPORT.md", "architecture.md")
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
QUICK_RUN = re.compile(r"\bquick\s+(?:run|mode)\b", re.I)
CITATION = re.compile(r"^(.+?):(\d+)(?:-(\d+))?$")
MIN_QUOTE_CHARS = 8  # non-space characters; a shorter quote matches almost any line
MAX_CITED_LINES = 40  # a wider range cites a block, not the lines that set the value
PROVENANCE = ("measured", "user-provided", "documented", "assumed", "unknown")
# A line claiming observed traffic needs one of these words unless an input is measured.
TRAFFIC_CLAIM = re.compile(r"\bmeasured\b|\bcurrent (?:load|traffic)\b|\bobserved (?:peak|traffic)\b", re.I)
QUALIFIER = re.compile(r"\b(?:not|no|without|assumed|scenario|unknown|if)\b|\bun-?(?:measured|verified|known|observed|confirmed|available)\b|n't\b", re.I)
COVERAGE_CLAIM = re.compile(r"coverage\W{0,3}(?:status\W{0,3})?complete|complete (?:infrastructure )?coverage|"
                            r"all infrastructure (?:files )?(?:were |was |is )?(?:fully )?read", re.I)


def money(obj, name, default=None):
    """A plan or model money field; the *_usd form is a legacy alias."""
    return obj.get(name, obj.get(f"{name}_usd", default))


def resolve(repo, path):
    """Repo file for a relative path, or None if absent or escaping the repo."""
    if not path or Path(path).is_absolute():
        return None
    target = (repo / path).resolve()
    return target if target.is_relative_to(repo) and target.is_file() else None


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
        if status == "measured" and not source_resolves(repo, item.get("source")):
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
                         and not d.startswith(".scale-plan") and not (here / d / "checks.json").exists())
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


def check_coverage(repo, out, coverage, report, quick=False):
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
    if coverage is None and quick:  # a quick run does not review infrastructure coverage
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
    if report and not (quick and coverage is None) \
            and not any("coverage" in l.lower() and status in l.lower() for l in report.splitlines()):
        failures.append(f"REPORT.md does not state the computed coverage status '{status}'")
    return failures, computed


def check_plan(model, plan):
    failures = []
    for i, step in enumerate(plan.get("steps", []), 1):
        if isinstance(step, dict) and step.get("status") == "conditional" and not step.get("condition"):
            failures.append(f"plan.json step {i} is conditional without a condition")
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


def check_report(model, plan, report, fresh):
    """REPORT.md names the first failure and its break point as the calculator gives them (the low and high
    of its range when an assumed input drives it), and states a number of users only when baseline.users
    supplies one."""
    if not report:
        return []
    failures = []
    plain = re.sub(r"[*`]", "", report)  # Markdown emphasis around a name or number
    first = fresh[0]["first_failure"] if fresh else {}
    if first.get("component"):
        name = squash(first["component"])
        if not re.search(rf"(?<!\w){re.escape(name)}(?!\w)", squash(plain), re.I):
            failures.append(f"REPORT.md does not name the first modeled failure '{name}'")
        def printed(value):
            point = capacity_calc.fmt_point(value, first["break_load_unit"])
            return re.search(rf"(?<![\w.,]){re.escape(point)}(?!\w)", squash(plain), re.I)

        span = first.get("break_load_range") or {}
        if span.get("low") != span.get("high"):  # an assumed input drives it: the range is the headline
            if not all(printed(end) for end in (span["low"], span["high"]) if end is not None):
                failures.append("REPORT.md does not state the first failure's break point as the range capacity_calc.py "
                                f"prints: '{capacity_calc.fmt_range(span, first['break_load_unit'])}'")
        elif not printed(first["break_load"]):
            failures.append("REPORT.md does not state the first failure's break point as capacity_calc.py "
                            f"prints it: '{capacity_calc.fmt_point(first['break_load'], first['break_load_unit'])}'")
    baseline = model.get("baseline") if isinstance(model.get("baseline"), dict) else {}
    stated = [(n, match) for n, line in enumerate(plain.splitlines(), 1) for match in USER_COUNT.finditer(line)]
    if "users" not in baseline:
        return failures + [f"REPORT.md:{n} states a number of users ('{squash(match.group(0))}') but model.json "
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
            failures.append(f"REPORT.md:{n} states '{squash(match.group(0))}', which does not match "
                            f"first_failure.break_users ({limit}) or another user count in the model")
    if at_break is not None and not named:
        failures.append(f"REPORT.md does not state the first modeled failure in active users: about {at_break:,.0f} "
                        "(first_failure.break_users)")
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
    ap.add_argument("--mode", choices=("full", "quick"), default="full",
                    help="quick: a run that stops after the capacity model; artifacts it omits are not required")
    args = ap.parse_args(argv)
    quick = args.mode == "quick"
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
    needed = ("model.json", "REPORT.md", "capacity.json") if quick else \
        ("model.json", "plan.json", "REPORT.md", "architecture.md", "prices.json", "capacity.json")
    failures = [f"{n} is missing" for n in needed if art[n] is None]
    failures += [f"{n} must be a JSON object" for n in ("model.json", "plan.json", "deployment.json",
                                                         "infra-coverage.json", "prices.json", "capacity.json")
                 if art[n] is not None and not isinstance(art[n], dict)]
    model = art["model.json"] if isinstance(art["model.json"], dict) else {}
    plan = art["plan.json"] if isinstance(art["plan.json"], dict) else {}
    docs = {n: art[n] for n in ("REPORT.md", "architecture.md") if art[n]}
    failures += check_citations(repo, model)
    failures += check_traffic(repo, model, docs)
    failures += check_steps(repo, plan)
    if not (quick and art["deployment.json"] is None):
        failures += check_deployment(repo, out, art["deployment.json"], plan, model)
    coverage_failures, computed_coverage = check_coverage(repo, out, art["infra-coverage.json"],
                                                          art["REPORT.md"] or "", quick)
    failures += coverage_failures
    if quick and art["plan.json"] is None:
        computed_plan = {"skipped": "quick mode"}
        try:  # with no plan to check, the model is still run through the calculator
            capacity_calc.analyze(model)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            failures.append(f"capacity_calc rejected model: {exc}")
    else:
        plan_failures, computed_plan = check_plan(model, plan)
        failures += plan_failures
    failures += check_contention(model)
    if quick and art["prices.json"] is None:
        computed_prices = {"skipped": "quick mode"}
    else:
        cost_failures, computed_prices = check_costs(art["prices.json"], plan, out / "pages", args.since)
        failures += cost_failures
    if quick and art["REPORT.md"] and not QUICK_RUN.search(art["REPORT.md"]):
        failures.append("REPORT.md does not say this is a quick run (no prices, no plan)")
    fresh = fresh_capacity(model, art["prices.json"])
    failures += check_capacity(art["capacity.json"], fresh)
    failures += check_report(model, plan, art["REPORT.md"], fresh)
    result = {"status": "fail" if failures else "pass", "mode": args.mode, "failures": failures,
              "computed": {"coverage": computed_coverage, "plan": computed_plan, "prices": computed_prices}}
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
    print(f"checks: {result['status']} ({len(failures)} failures); "
          + ("mode: quick (no prices, no plan); " if quick else "")
          + f"coverage: {computed_coverage['status']} (read_status is self-reported)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
