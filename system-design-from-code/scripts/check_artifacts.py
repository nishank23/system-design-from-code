#!/usr/bin/env python3
"""Check analysis artifacts against the source tree before reporting.

Usage:
  check_artifacts.py --repo SOURCE_ROOT --out OUTPUT_DIR [--since ISO_TIME]

Reads model.json, plan.json, deployment.json, infra-coverage.json, prices.json,
REPORT.md and architecture.md from OUTPUT_DIR. Writes OUTPUT_DIR/checks.json
({"status", "failures", "computed"}), rewrites infra-coverage.json "status"
with the computed coverage status, and prints one line per failure.
Exit 0 pass, 1 fail, 2 unreadable input. Standard library only.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import capacity_calc  # noqa: E402
import check_prices  # noqa: E402

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", ".next", "dist",
             "build", "target", ".terraform", ".tox", ".mypy_cache", ".pytest_cache", "vendor"}
INFRA_NAMES = {"dockerfile", "procfile", "makefile", "firebase.json", ".firebaserc", "firestore.rules",
               "firestore.indexes.json", "storage.rules", "vercel.json", "netlify.toml", "fly.toml",
               "render.yaml", "serverless.yml", "serverless.yaml", "pulumi.yaml", "cloudbuild.yaml",
               "gunicorn.conf.py", "nginx.conf", "chart.yaml", "values.yaml", "kustomization.yaml",
               "cdk.json", "template.yaml", "template.yml", "samconfig.toml", ".gitlab-ci.yml",
               "amplify.yml", "app.yaml", "compose.yml", "compose.yaml", "docker-compose.yml",
               "docker-compose.yaml"}
INFRA_DIRS = {"infra", "infrastructure", "terraform", "k8s", "kubernetes", "helm", "charts", "deploy",
              "deployment", "migrations", "policies", ".github", ".circleci", "ansible"}
INFRA_SUFFIXES = {".tf", ".tfvars", ".bicep", ".cfn"}
RUNTIME_SETTING = re.compile(r"timeoutSeconds|maxInstances|minInstances|new\s+(?:cdk\.)?Stack|aws_cdk|"
                             r"pulumi\.|max_connections|pool_size|connectionLimit")
INFRA_CONTENT = re.compile(r"apiVersion:|AWSTemplateFormatVersion|AWS::|\"rewrites\"|\"hosting\"|^services:", re.M)
# Remote definitions the checkout does not contain: kustomize/helm URLs, reusable CI workflows.
REMOTE_REF = re.compile(r"^\s*(?:-\s*|repository:\s*)[\"']?((?:https?|git|ssh)://\S+|git@\S+|github\.com/\S+)"
                        r"|^\s*uses:\s*[\"']?([\w.-]+/[\w./-]+\.ya?ml@\S+)", re.M)
CITATION = re.compile(r"^(.+?):(\d+)(?:-(\d+))?$")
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


def citation_error(repo, cite):
    match = CITATION.match(str(cite))
    if not match:
        return f"citation '{cite}' is not path:line or path:start-end"
    path, start = match.group(1), int(match.group(2))
    end = int(match.group(3) or start)
    target = resolve(repo, path)
    if target is None:
        return f"citation '{cite}' does not resolve to a file under the repo"
    lines = len(target.read_text(errors="replace").splitlines())
    if start < 1 or end < start or end > lines:
        return f"citation '{cite}' is outside lines 1-{lines}"
    return None


def check_citations(repo, model, where="model.json"):
    failures = []
    for c in model.get("components", []):
        name = c.get("name", "?")
        if not c.get("evidence"):
            failures.append(f"{where} component '{name}' has no evidence citation")
        for cite in c.get("evidence") or []:
            error = citation_error(repo, cite)
            if error:
                failures.append(f"{where} component '{name}': {error}")
    return failures


def check_steps(repo, plan):
    """Components a step adds or edits keep citations; unsupported ones belong in a conditional step."""
    failures = []
    for i, step in enumerate(plan.get("steps", []), 1):
        if not isinstance(step, dict):
            continue
        conditional = step.get("status") == "conditional"
        added = [c for c in step.get("add_components") or [] if isinstance(c, dict)]
        if not conditional:
            failures += check_citations(repo, {"components": added}, f"plan.json step {i} add_components")
        failures += check_contention({"components": added}, f"plan.json step {i} add_components")
        for name, fields in (step.get("changes") or {}).items():
            if isinstance(fields, dict) and "evidence" in fields and not fields["evidence"]:
                failures.append(f"plan.json step {i} removes the evidence of '{name}'")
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


def discover_infra(repo, out):
    """Return (infra files, external/unresolved references) under repo."""
    files, refs = [], []
    for directory, dirs, names in os.walk(repo):
        here = Path(directory)
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not (here / d).is_symlink()
                         and (here / d).resolve() != out and not (here / d / "pyvenv.cfg").exists()
                         and not d.startswith(".scale-plan") and not (here / d / "checks.json").exists())
        for name in sorted(names):
            path = here / name
            rel = path.relative_to(repo)
            if path.is_symlink() or name.startswith(".env") or name.endswith((".tfstate", ".pem", ".key")):
                continue
            text = path.read_text(errors="replace") if path.stat().st_size < 2_000_000 else ""
            low = name.lower()
            if not (low in INFRA_NAMES or low.startswith(("dockerfile.", "docker-compose.", "compose."))
                    or path.suffix.lower() in INFRA_SUFFIXES or any(p.lower() in INFRA_DIRS for p in rel.parts)
                    or RUNTIME_SETTING.search(text)
                    or (path.suffix.lower() in {".yaml", ".yml", ".json"} and INFRA_CONTENT.search(text))):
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


def check_coverage(repo, out, coverage, report):
    discovered, refs = discover_infra(repo, out)
    known = coverage if isinstance(coverage, dict) else {}  # main() records a non-object file as a failure
    listed = {f.get("path"): f for f in known.get("files", []) if isinstance(f, dict)}
    missing = [p for p in discovered if p not in listed]
    unread = [p for p in discovered if p in listed and listed[p].get("read_status") != "complete"]
    unresolved = known.get("unresolved") or []
    status = ("absent" if not discovered else
              "complete" if not missing and not unread and not refs and not unresolved else "partial")
    computed = {"status": status, "discovered_files": discovered, "missing_files": missing,
                "unread_files": unread, "external_references": refs,
                "note": "read_status is self-reported; the checker verifies listing, not reading"}
    failures = []
    if coverage is None:
        failures.append("infra-coverage.json is missing")
    elif isinstance(coverage, dict):
        declared = coverage.get("declared_status", coverage.get("status")) \
            if coverage.get("computed_by") else coverage.get("status")
        coverage.update(computed, declared_status=declared, computed_by="check_artifacts.py")
        (out / "infra-coverage.json").write_text(json.dumps(coverage, indent=2) + "\n")
    for n, line in enumerate(report.splitlines(), 1):
        if status != "complete" and COVERAGE_CLAIM.search(line):
            failures.append(f"REPORT.md:{n} claims complete infrastructure coverage; computed status is {status}")
    if report and not any("coverage" in l.lower() and status in l.lower() for l in report.splitlines()):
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
    args = ap.parse_args(argv)
    repo, out = Path(args.repo).resolve(), Path(args.out).resolve()
    try:
        if not repo.is_dir() or not out.is_dir():
            raise OSError("--repo and --out must be directories")
        art = {n: load(out, n) for n in ("model.json", "plan.json", "deployment.json", "infra-coverage.json",
                                         "prices.json", "REPORT.md", "architecture.md")}
    except (OSError, ValueError) as exc:
        print(f"error: unreadable input: {exc}", file=sys.stderr)
        return 2
    failures = [f"{n} is missing" for n in ("model.json", "plan.json", "REPORT.md", "architecture.md",
                                              "prices.json") if art[n] is None]
    failures += [f"{n} must be a JSON object" for n in ("model.json", "plan.json", "deployment.json",
                                                         "infra-coverage.json", "prices.json")
                 if art[n] is not None and not isinstance(art[n], dict)]
    model = art["model.json"] if isinstance(art["model.json"], dict) else {}
    plan = art["plan.json"] if isinstance(art["plan.json"], dict) else {}
    docs = {n: art[n] for n in ("REPORT.md", "architecture.md") if art[n]}
    failures += check_citations(repo, model)
    failures += check_traffic(repo, model, docs)
    failures += check_steps(repo, plan)
    failures += check_deployment(repo, out, art["deployment.json"], plan, model)
    coverage_failures, computed_coverage = check_coverage(repo, out, art["infra-coverage.json"],
                                                          art["REPORT.md"] or "")
    failures += coverage_failures
    plan_failures, computed_plan = check_plan(model, plan)
    failures += plan_failures + check_contention(model)
    cost_failures, computed_prices = check_costs(art["prices.json"], plan, out / "pages", args.since)
    failures += cost_failures
    result = {"status": "fail" if failures else "pass", "failures": failures,
              "computed": {"coverage": computed_coverage, "plan": computed_plan, "prices": computed_prices}}
    (out / "checks.json").write_text(json.dumps(result, indent=2) + "\n")
    for failure in failures:
        print(f"FAIL {failure}")
    print(f"checks: {result['status']} ({len(failures)} failures); coverage: {computed_coverage['status']} "
          "(read_status is self-reported)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
