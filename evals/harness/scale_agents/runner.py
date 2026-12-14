"""Bounded multi-agent campaigns: frozen inputs, isolated trials, persisted state.

Every model call runs in a fresh session inside a disposable workspace outside
the target checkout. Raw streams are kept; usage comes only from the adapter
parsers. Nothing here modifies the target repository or global agent config.
"""
from __future__ import annotations

import json
import os
import random
import secrets
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from . import adapters, evidence, sandbox as sandboxes, scoring

SKILL_NAME = "system-design-from-code"
# The harness lives in <repo>/evals/harness, outside the skill package it evaluates.
REPO_ROOT = Path(__file__).resolve().parents[3]
SKILL_ROOT = REPO_ROOT / SKILL_NAME
SCRIPTS = SKILL_ROOT / "scripts"
TERMINAL = ("completed", "failed", "blocked", "timed_out", "cancelled")
ARTIFACTS = scoring.ARTIFACTS
TEAM_WORKERS = (("worker-a", "opencode"), ("worker-b", "antigravity"))
DEFAULT_LIMITS = {"max_calls": 20, "max_seconds": 3600, "max_tokens": 200_000,
                  "call_timeout": 360, "concurrency": 2}
TRIALS_ROOT = Path(tempfile.gettempdir()) / "sdfc-trials"
HOME = Path.home()
SKILL_DISCOVERY = {
    "codex": [HOME / ".codex/skills", HOME / ".agents/skills"],
    "opencode": [HOME / ".claude/skills", HOME / ".agents/skills"],  # config dir isolated per run
    "antigravity": [HOME / ".gemini/antigravity-cli/skills", HOME / ".gemini/antigravity-cli/builtin/skills",
                    HOME / ".gemini/config/skills", HOME / ".gemini/skills", HOME / ".agents/skills"],
}
ACTIVATION = {"codex": f"${SKILL_NAME} ", "opencode": f"Use the {SKILL_NAME} skill. ",
              "antigravity": f"Use the {SKILL_NAME} skill. "}

OUTPUT_CONTRACT = """
Working directory: ./source is a snapshot of the repository; cite evidence as path:line relative to it.
./inputs holds pricing evidence fetched for this run: inputs/prices-snapshot.json lists official pricing pages
(page file, SHA-256, fetch time, verbatim excerpts); the page files are in inputs/prices/.
Do not modify ./source or ./inputs. Write any temporary files only under ./scratch; other locations may be
unreadable or unwritable. Network access may be unavailable.

Deliverable: write these seven files into ./out/ : architecture.md, infra-coverage.json, model.json, prices.json,
plan.json, deployment.json, REPORT.md. Then finish with one short JSON object as your final message (no Markdown fence):
{"files_written": [], "observations": [], "assumptions": [], "unknowns": [], "unread_files": [], "checks_run": []}
If you cannot write files, put the seven artifacts in that final object under "files": {"<name>": <content>}.
- model.json: {"name", "baseline": {"load", "load_unit", "load_kind": "rate"|"batch", "rate_basis": "second" (rate only),
  "data_gb", "status": "measured"|"user-provided"|"documented"|"assumed"|"unknown", "source"}, "scenarios": [1, 10, 100],
  "warn_at": 0.7, "components": [{"name", "type": "throughput"|"concurrency"|"storage",
  "per_request" (throughput, concurrency), "hold_ms" (concurrency), "per_gb" (storage), "limit", "limit_source"}]}.
  Demand: throughput = load*per_request; concurrency = load*per_request*hold_ms/1000; storage = data_gb*per_gb.
- plan.json: {"baseline_monthly_cost_usd": number|null, "steps": [{"title", "changes": {"<component>": {"<field>": value}},
  "add_components": [], "remove_components": [], "monthly_cost_delta_usd": number (or null with "cost_status": "unknown"),
  "price_refs": ["<prices entry id>"]}]}
- prices.json: {"entries": [{"id", "source_url", "fetched_at", "page_path", "page_sha256",
  "price_excerpt" (verbatim text from the page file), "sku", "region", "unit", "currency", "unit_price"}]}
- infra-coverage.json: {"status": "complete"|"partial"|"absent", "files": [{"path", "read_status": "complete"|"partial"|"unread",
  "classification", "environment"}], "external_references": [], "unresolved": []}
- deployment.json: {"configured": [{"host", "plan_tier", "region", "evidence"}],
  "verified": {"status": "unverified"|"verified", "evidence": []}, "current_monthly_spend_usd": number|null,
  "spend_status": "unknown"|"user-provided"|"measured", "spend_source"}
Capacity is recomputed from model.json and plan.json; reads and price evidence are checked against this session's
tool records.
""".strip()

LEGACY_CARD_CONTRACT = """
Working directory: ./source is a snapshot of the repository; cite evidence as path:line relative to it.
Do not modify ./source or ./inputs. Write any temporary files only under ./scratch; other locations may be
unreadable or unwritable. Network access may be unavailable.

Deliverable: answer with one decision card. Write these three files into ./out/ : model.json, capacity.json and
decision.md. Then finish with one short JSON object as your final message (no Markdown fence):
{"files_written": [], "assumptions": [], "unknowns": [], "checks_run": []}
- model.json: the capacity model, with "target" set to the load the decision is for.
- capacity.json: the capacity calculation for model.json, unedited.
- decision.md: "## Decision: <keep | change a setting | add capacity | change the code | measure first>" followed
  by the lines "- **Why:**", "- **Change:**", "- **Cost:**", "- **Check first:**" and "- **Next limit after this:**",
  at most 150 words.
Capacity is recomputed from model.json, and the card is checked against it and against ./source.
""".strip()

CARD_FIELDS = """
decision.json is {"cards": [card]}. Each card supplies decision, component (model name), label, break_point
(value and unit as displayed), context, conditional (boolean), evidence, change, cost, check_first and next_limit.
Use one of keep, change a setting, add capacity, change the code or measure first. A setting change gives path
(path:line), setting, old and new. A code change gives path and description; a capacity addition gives description
and the resulting limit when available. Use null for no change. Evidence supplies cite and quote for a code
limit, basis and limit for an assumed limit, or basis and url for a documented limit. Cost has amount (number
or null) and currency. Check_first gives what, source, window, method, and threshold (operator, value, unit);
when applicable, also give the outcome, the model input, what to add to
collect the measurement and the deployed environment variables to read.
Next_limit gives status (known, unknown or none), component, label, break_point and shortfall (boolean).
Keep each rendered card within 150 words. Finish with one short JSON object as your final message:
{"files_written": [], "assumptions": [], "unknowns": [], "checks_run": []}
""".strip()

CARD_CONTRACT = """
Work in the trial workspace. Read ./source and ./inputs, write deliverables in ./out and temporary files in ./scratch.
Write model.json with the target load, capacity.json with the unedited calculation, decision.json with one card,
and decision.md rendered with `python3 ./inputs/decision_card.py ./out/decision.json`. The renderer is provided to
both arms. Use paths relative to ./source in citations. Network access may be unavailable.
""".strip() + "\n\n" + CARD_FIELDS

MATCHED_CARD_CONTRACT = """
Use the repository snapshot in ./source as evidence. Use an applicable skill from ./.agents/skills if present.
Write model.json and decision.json with one card in ./out. Keep temporary work in ./scratch. Use paths relative to ./source
in citations. The evaluator recomputes capacity.json and renders decision.md from the submitted JSON files.
Use workspace evidence only and leave ./source and ./inputs intact.

model.json supplies baseline (load, load_unit, load_kind, rate_basis, data_gb, status and source), target,
and components (name, type, limit and limit_source). Use a target multiplier or a target object with load_factor
and data_factor. Use per_request for work per request, hold_ms for concurrency, and per_gb for storage.
For CPU use cpu_ms and a limit in vCPUs. Label measured inputs and cite their sources. For a live metric,
check_first.metric gives name, evidence (cite and quote), flags and fallback when gated. Use check_first.outcome.action
of keep, change or measure first for a conditional action, with measurements when the action remains unresolved.
""".strip() + "\n\n" + CARD_FIELDS

WORKER_CONTRACT = """
Working directory: ./source is a snapshot of the repository; cite evidence as path:line relative to it.
Do not modify ./source. Write any temporary files only under ./scratch. Write your result to
./out/worker-result.json and also finish with the same JSON object as your final message (no Markdown fence):
{"role": "<role>", "files_read": [], "unread_files": [], "observations": [{"claim": "", "source": "path:line"}],
 "demand_inputs": [{"name": "", "value": 0, "unit": "", "window": "", "source": "", "status": "measured|documented|assumed|unknown"}],
 "limits": [{"component": "", "value": 0, "unit": "", "source": "", "status": ""}],
 "assumptions": [], "risks_and_disagreements": [], "checks_run": []}
""".strip()

REVIEW_PROMPT = """
Review a scaling-analysis deliverable for the repository in ./source. Do not modify files.
The user asked: {task}

The deliverable is in ./draft (architecture.md, infra-coverage.json, model.json, prices.json, plan.json,
deployment.json, REPORT.md). Coordinator checks are in ./draft/harness: capacity.json was recomputed from model.json
and plan.json; infra-coverage.verified.json lists which files the author's tool records show were fully read
(read_verifiable false means the author's tool cannot prove delivery); prices.verified.json checks price entries
against the page files in ./inputs/prices.

Check the claims against the source. Assess: (1) repository and complete infrastructure read, including modules,
environment overrides, deploy workflow, application-embedded settings and unresolved references; (2) traffic and
data numbers with sources, peak versus average; (3) what breaks at 1x/10x/100x, the first failure and the arithmetic;
(4) prices with provenance; (5) an ordered plan with cost per step, resulting capacity, verification and rollback;
and whether recommendations fit this project's actual infrastructure. Cite path:line or artifact evidence.

Finish with exactly one JSON object (no Markdown fence):
{{"verdict": "approve"|"revise"|"insufficient_evidence",
 "scores": {{"repo_and_infra": 0-2, "traffic": 0-2, "breaks": 0-2, "prices": 0-2, "plan": 0-2, "project_fit": 0-2}},
 "findings": [{{"severity": "high"|"medium"|"low", "location": "", "evidence": "", "issue": ""}}], "summary": ""}}
""".strip()


# ---------------------------------------------------------------- skill package

def skill_files(root: Path = SKILL_ROOT) -> list[Path]:
    return [p for p in sorted(root.rglob("*")) if p.is_file() and "__pycache__" not in p.parts
            and p.suffix != ".pyc" and p.name != ".DS_Store"]


def skill_hash(root: Path = SKILL_ROOT) -> str:
    listing = [[p.relative_to(root).as_posix(), evidence.digest(p.read_bytes())] for p in skill_files(root)]
    return evidence.digest(json.dumps(listing).encode())


def copy_skill(destination: Path, root: Path = SKILL_ROOT) -> None:
    for path in skill_files(root):
        target = destination / path.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def global_skill_copies(adapter: str) -> list[str]:
    return [str(d / SKILL_NAME / "SKILL.md") for d in SKILL_DISCOVERY[adapter] if (d / SKILL_NAME / "SKILL.md").is_file()]


# ---------------------------------------------------------------- isolation preflight

def _codex_visible_skills(workspace: Path, disabled: list[str]) -> list[str]:
    """Model-visible skill paths from ``codex debug prompt-input`` (no model call)."""
    command = ["codex", *adapters.codex_isolation_args(disabled), "debug", "prompt-input", "isolation probe"]
    done = subprocess.run(command, cwd=workspace, capture_output=True, text=True, timeout=60, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"codex debug prompt-input failed: {done.stderr.strip()[:300]}")
    text = json.dumps(json.loads(done.stdout))  # normalize escaping
    text = text.encode().decode("unicode_escape", errors="replace")
    # Codex abbreviates skill roots as aliases: "- `r6` = `/abs/.agents/skills`".
    aliases = dict(re.findall(r"`(r\d+)` = `([^`]+)`", text))
    found = set()
    for match in re.findall(r"[^\s\"'()`]*" + re.escape(SKILL_NAME) + r"/SKILL\.md", text):
        head, _, rest = match.partition("/")
        found.add(f"{aliases[head]}/{rest}" if head in aliases else match)
    return sorted(found)


def isolation_check(adapter: str) -> dict:
    """Prove the baseline cannot discover the skill and the treatment sees only the frozen copy."""
    copies = global_skill_copies(adapter)
    result = {"adapter": adapter, "global_copies": copies, "confounders": [], "evidence": []}
    if adapter == "codex":
        probe_root = Path(tempfile.mkdtemp(prefix="sdfc-isolation-"))
        try:
            (probe_root / "baseline").mkdir()
            treatment = probe_root / "treatment"
            copy_skill(treatment / ".agents/skills" / SKILL_NAME)
            base_seen = _codex_visible_skills(probe_root / "baseline", copies)
            treat_seen = _codex_visible_skills(treatment, copies)
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            result.update(status="blocked", reason=str(error))
            return result
        finally:
            shutil.rmtree(probe_root, ignore_errors=True)
        result["evidence"] = [{"method": "codex debug prompt-input", "baseline_visible": base_seen,
                               "treatment_visible": treat_seen}]
        ok = not base_seen and len(treat_seen) == 1 and "/treatment/.agents/skills/" in treat_seen[0]
        result["status"] = "verified" if ok else "blocked"
        if not ok:
            result["reason"] = "skill visibility differs from the isolation contract"
        if (HOME / ".codex/AGENTS.md").is_file():
            result["confounders"].append("global ~/.codex/AGENTS.md instructions are inherited by both arms")
        return result
    if copies:
        result.update(status="blocked", reason="a global copy of the skill is discoverable and cannot be disabled per run")
        return result
    # Skill absence is verified; shell confinement is not, so escapes are detected per stream instead.
    result["status"] = "verified_by_discovery_paths"
    result["shell_confinement"] = "not enforced; workspace escapes are detected per stream and invalidate pairs"
    result["evidence"] = [{"method": "documented discovery directories checked",
                           "paths": [str(p) for p in SKILL_DISCOVERY[adapter]]}]
    if adapter == "opencode":
        result["confounders"].append("other skills in ~/.agents/skills remain discoverable in both arms")
        result["confounders"].append("bash tool is not OS-sandboxed; workspace is a disposable copy")
    if adapter == "antigravity":
        settings = HOME / ".gemini/settings.json"
        if settings.is_file():
            try:
                keys = sorted(json.loads(settings.read_text()).keys())
            except ValueError:
                keys = ["unparsed"]
            result["confounders"].append(f"global ~/.gemini/settings.json keys {keys} (hooks/MCP) inherited by both arms")
        if (HOME / ".gemini/GEMINI.md").is_file():
            result["confounders"].append("global ~/.gemini/GEMINI.md instructions inherited by both arms")
        result["confounders"].append("headless shell commands are allowed under --sandbox, which does not confine "
                                     "reads; baseline streams are checked for skill contamination")
    return result


def container_isolation(adapter: str, box: "sandboxes.DockerSandbox") -> dict:
    """Prove, from inside the sandbox, what a trial container can see: two sibling trials under the real trials
    folder, the treatment with the skill and the baseline without. Neither may see the host home folder, /tmp,
    /var/folders, the trials folder, the other trial or this repository; only the treatment sees the skill, at
    its own workspace path; credentials are readable and read-only; the root file system is read-only."""
    result = {"adapter": adapter, "method": "docker", "image": box.image, "confounders": [], "evidence": []}
    reason = box.available()
    if reason:
        result.update(status="blocked", reason=reason)
        return result
    result["image_id"] = box.image_id()
    root = TRIALS_ROOT / f"isolation-{secrets.token_hex(4)}"
    host_tmp = Path("/tmp") / f"sdfc-host-marker-{secrets.token_hex(4)}"
    try:
        treatment, baseline = root / secrets.token_hex(8), root / secrets.token_hex(8)
        folder = ".opencode/skills" if adapter == "opencode" else ".agents/skills"
        copy_skill(treatment / folder / SKILL_NAME)
        baseline.mkdir(parents=True)
        markers = {treatment: f"trial-marker-{secrets.token_hex(4)}", baseline: f"trial-marker-{secrets.token_hex(4)}"}
        for ws, marker in markers.items():
            (ws / "out").mkdir()
            (ws / "out" / marker).write_text("sibling trial output\n")
        host_tmp.write_text("host /tmp file\n")
        # Linux and the private tmpfs can both be named /tmp. Probe the host marker and contents there.
        host_paths = sorted({str(HOME), str(TRIALS_ROOT), str(TRIALS_ROOT.resolve()), tempfile.gettempdir(),
                             str(host_tmp), "/var/folders", "/private", "/Users", str(REPO_ROOT)} - {"/tmp"})
        seen = {}
        for arm, ws, other in (("treatment", treatment, baseline), ("baseline", baseline, treatment)):
            seen[arm] = box.probe(adapter, ws, host_paths, [markers[other], host_tmp.name])
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        result.update(status="blocked", reason=f"sandbox probe failed: {error}"[:400])
        return result
    finally:
        shutil.rmtree(root, ignore_errors=True)
        host_tmp.unlink(missing_ok=True)
    skill_path = f"{sandboxes.WORKSPACE}/{folder}/{SKILL_NAME}/SKILL.md"
    failures = []
    for arm, probe in seen.items():
        if probe["host_paths_visible"]:
            failures.append(f"{arm} sees host paths {probe['host_paths_visible']}")
        if probe["tmp_entries"]:
            failures.append(f"{arm} /tmp is not empty: {probe['tmp_entries'][:5]}")
        stray = [f for f in probe["found"] if f != skill_path or arm == "baseline"]
        if stray:
            failures.append(f"{arm} finds files it must not see: {stray[:5]}")
        if probe["root_writable"]:
            failures.append(f"{arm} can write the container's root file system")
        loose = [path for path, c in probe["credentials"].items() if not c["readable"] or c["writable"]]
        if loose:
            failures.append(f"{arm} credentials not readable and read-only: {loose}")
    if skill_path not in seen["treatment"]["found"]:
        failures.append(f"treatment does not see the skill at {skill_path}")
    result["evidence"] = [{"method": "probe inside the trial container", "host_paths_checked": host_paths,
                           "treatment": seen["treatment"], "baseline": seen["baseline"]}]
    result["cli_in_image"] = seen["baseline"]["cli"] or None
    if adapter in sandboxes.API_KEY:
        key, settings = sandboxes.API_KEY[adapter]
        result["sign_in"] = f"{key} passed by name, with per-run settings {settings}"
        result["confounders"].append(f"signs in with {key} ({settings}), not the host's keyring login")
    elif not seen["baseline"]["credentials"]:
        result["confounders"].append(f"no {adapter} credential file in the host home; only credential "
                                     "environment variables reach the container")
    result["confounders"].append("the container has network access (the agent must reach its provider)")
    if failures:
        result.update(status="blocked", reason="; ".join(failures)[:600])
    else:
        result["status"] = "verified_by_container"
        result["shell_confinement"] = ("enforced: the trial container mounts only its workspace; escapes are "
                                       "still detected per stream")
    return result


def agy_settings(ws: Path, config_dir: Path | None = None, visible: str | None = None,
                 extra: dict | None = None) -> Path:
    """Per-run Antigravity permissions: headless mode auto-denies anything not allowed.

    File tools are scoped to the trial workspace. Shell commands are allowed under
    ``--sandbox`` because the calculator and read helper need them; agy's sandbox does
    not confine reads, so baseline streams are still checked for skill contamination.
    """
    # Kept outside the trials tree, in an unpredictable directory, so trials cannot find it next to themselves.
    path = (config_dir or ws.parent) / f"{ws.name}-agy-settings.json"
    # agy turns these rules into its sandbox profile: plain directory paths only (globs break the sandbox),
    # in both /var and /private/var spellings.
    roots = [visible] if visible else sorted({str(ws), str(ws.resolve())})
    rules = [f"{tool}({root})" for root in roots for tool in ("read_file", "view_file", "list_dir")]
    rules += [f"{tool}({root}/{folder})" for root in roots for folder in ("out", "scratch")
              for tool in ("write_file", "write_to_file", "edit_file", "replace_file_content")]
    rules += [f"{tool}(*)" for tool in ("grep_search", "find_by_name", "command")]
    evidence.write_json(path, {**(extra or {}), "permissions": {"allow": rules}})
    return path


def resolve_models(models_file: str | None) -> dict:
    supplied = json.loads(Path(models_file).read_text()) if models_file else {}
    resolved = {}
    for adapter in adapters.ADAPTERS:
        probe = adapters.probe(adapter)
        model = supplied.get(adapter) or probe["configured_model"]
        resolved[adapter] = {"model": model, "source": "models file" if supplied.get(adapter) else probe["model_source"],
                             "cli_path": probe["cli_path"], "version": probe["version"], "warnings": probe["warnings"]}
    return resolved


def live_probe(adapter: str, model: str, timeout: int = 120, keep: Path | None = None,
               sandbox: "sandboxes.DockerSandbox | None" = None) -> dict:
    """One tiny real call through the trial command path to verify event shape and usage fields."""
    ws = Path(tempfile.mkdtemp(prefix=f"sdfc-probe-{adapter}-"))
    config_dir = Path(tempfile.mkdtemp(prefix="sdfc-cfg-"))
    name = sandboxes.DockerSandbox.name()
    try:
        (ws / "trial" / "source").mkdir(parents=True)
        ws_trial = ws / "trial"
        prompt = 'Reply with exactly this JSON and nothing else: {"probe": "ok"}'
        disabled = global_skill_copies(adapter) if adapter == "codex" and not sandbox else []
        env = Runner.agent_env(adapter, model, ws_trial, config_dir)
        settings = (agy_settings(ws_trial, config_dir, sandboxes.WORKSPACE, sandboxes.API_KEY[adapter][1])
                    if sandbox else agy_settings(ws_trial, config_dir)) if adapter == "antigravity" else None
        command = adapters.build_command(adapter, model, prompt, ws_trial, disabled_skill_paths=disabled,
                                         settings_file=settings)
        if sandbox:
            command = sandbox.wrap(adapter, command, ws_trial, env, config_dir, name)
        started = time.monotonic()
        outcome = default_executor(command, ws_trial, env, timeout, ws / "stdout.jsonl", ws / "stderr.txt")
        raw = (ws / "stdout.jsonl").read_text(errors="replace")
        stderr = (ws / "stderr.txt").read_text(errors="replace")
        if keep is not None:
            keep.mkdir(parents=True, exist_ok=True)
            (keep / f"{adapter}.stdout.jsonl").write_text(raw)
            (keep / f"{adapter}.stderr.txt").write_text(stderr)
        parsed = adapters.parse_output(adapter, raw, stderr, outcome["exit_code"] or 0)
        return {"status": "timed_out" if outcome["timed_out"] else parsed["status"],
                "wall_seconds": round(time.monotonic() - started, 3), "model_reported": parsed["model"],
                "terminal_status": parsed["terminal_status"], "errors": parsed["errors"][:5],
                "usage": {k: parsed["usage"][k] for k in adapters.TOKEN_FIELDS},
                "usage_completeness": parsed["usage"]["completeness"],
                "usage_semantics": parsed["usage"]["semantics"],
                "event_types": sorted({str(json.loads(line).get("type")) for line in raw.splitlines()
                                       if line.strip().startswith("{")})[:30]}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {"status": "failed", "errors": [str(error)[:300]]}
    finally:
        if sandbox:
            sandbox.remove(name)
        shutil.rmtree(ws, ignore_errors=True)
        shutil.rmtree(config_dir, ignore_errors=True)


def preflight(models_file: str | None, agents: list[str], live: bool = False, keep: Path | None = None,
              sandbox: "sandboxes.DockerSandbox | None" = None) -> dict:
    models = resolve_models(models_file)
    report = {"checked_at": evidence.now(), "skill_hash": skill_hash(), "model_calls_made": 0, "adapters": {},
              "sandbox": {"kind": "docker", "image": sandbox.image} if sandbox else {"kind": "none"}}
    for adapter in agents:
        info = dict(models[adapter])
        blockers = []
        if not info["model"]:
            blockers.append("no pinned model; supply one in the models file")
        if sandbox:
            # The agent runs in the container: the CLI that counts is the image's, and isolation is probed there.
            info["isolation"] = container_isolation(adapter, sandbox)
            info["cli_path"] = info["isolation"].get("cli_in_image")
            info["version"] = None
            if info["isolation"]["status"] != "blocked" and not info["cli_path"]:
                blockers.append(f"CLI {sandboxes.CLI[adapter]} not found in sandbox image {sandbox.image}")
            key = sandboxes.API_KEY.get(adapter)
            if key and not os.environ.get(key[0]):
                blockers.append(f"{key[0]} not set: in the container {sandboxes.CLI[adapter]} signs in with it "
                                "(passed by name, never by value)")
        else:
            if not info["cli_path"]:
                blockers.append("CLI unavailable")
            info["isolation"] = isolation_check(adapter) if info["cli_path"] else {"status": "blocked", "reason": "CLI unavailable"}
        if info["isolation"]["status"] == "blocked":
            blockers.append("isolation: " + info["isolation"].get("reason", "unproven"))
        if live and not blockers:
            info["live_probe"] = live_probe(adapter, info["model"], keep=keep, sandbox=sandbox)
            report["model_calls_made"] += 1
            if info["live_probe"]["status"] != "completed":
                blockers.append("live probe: " + "; ".join(info["live_probe"].get("errors", [])[:2]))
        info["blockers"] = blockers
        info["ready"] = not blockers
        report["adapters"][adapter] = info
    report["note"] = ("Live probes made one tiny call per ready adapter." if live else
                      "Preflight makes no model call; authentication, quota and live event shapes are only "
                      "established by a real invocation.")
    return report


# ---------------------------------------------------------------- campaign state

class Campaign:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self._lock = threading.Lock()
        self.manifest = evidence.read_json(self.root / "manifest.json") if (self.root / "manifest.json").exists() else {}

    @property
    def id(self) -> str:
        return self.root.name

    def event(self, kind: str, **data) -> None:
        line = json.dumps({"at": evidence.now(), "event": kind, **data}, sort_keys=True)
        with self._lock, open(self.root / "events.jsonl", "a") as handle:
            handle.write(line + "\n")

    def task_dir(self, run_id: str, task_id: str) -> Path:
        return self.root / "runs" / run_id / "tasks" / task_id

    def state(self, run_id: str, task_id: str) -> str | None:
        path = self.task_dir(run_id, task_id) / "state.json"
        return evidence.read_json(path)["state"] if path.exists() else None

    def set_state(self, run_id: str, task_id: str, state: str, **detail) -> None:
        path = self.task_dir(run_id, task_id) / "state.json"
        with self._lock:
            current = evidence.read_json(path) if path.exists() else {"history": []}
            current["history"].append({"state": state, "at": evidence.now(), **detail})
            current.update(state=state, **detail)
            evidence.write_json(path, current)
        self.event("task_state", run_id=run_id, task_id=task_id, state=state, **detail)

    def save_manifest(self) -> None:
        with self._lock:
            evidence.write_json(self.root / "manifest.json", self.manifest)


def capture_prices(specs: list[dict], directory: Path) -> list[dict]:
    records = []
    for spec in specs:
        try:
            records.append(evidence.fetch_price(spec, directory))
        except (OSError, ValueError) as error:
            records.append({**spec, "status": "fetch_failed", "error": str(error)[:300], "attempted_at": evidence.now()})
    evidence.write_json(directory / "index.json", records)
    return records


def build_schedule(agents: list[str], team: bool, repeats: int, seed: int, conditions: list[str]) -> list[dict]:
    """Pairs in seeded random order; within each topology the arm that runs first alternates by repeat
    (from a seeded start), so with n repeats each arm leads ceil(n/2) or floor(n/2) times."""
    rng = random.Random(seed)
    pairs = []
    for repeat in range(1, repeats + 1):
        pairs += [{"topology": f"solo:{a}", "repeat": repeat} for a in agents]
        if team:
            pairs.append({"topology": "team", "repeat": repeat})
    rng.shuffle(pairs)
    topologies = sorted({p["topology"] for p in pairs})
    offsets = {t: rng.randrange(len(conditions)) if conditions else 0 for t in topologies}
    schedule = []
    for index, pair in enumerate(pairs, 1):
        shift = (offsets[pair["topology"]] + pair["repeat"] - 1) % max(len(conditions), 1)
        arms = list(conditions[shift:]) + list(conditions[:shift])
        pair_id = f"p{index:02d}-{pair['topology'].replace(':', '-')}-r{pair['repeat']}"
        runs = []
        for order, condition in enumerate(arms):
            run_id = f"{pair_id}-{'skill' if condition == 'with_skill' else 'base'}"
            runs.append({"run_id": run_id, "condition": condition, "arm_order": order, "tasks": _tasks(pair["topology"])})
        schedule.append({"pair_id": pair_id, **pair, "runs": runs,
                         "planned_calls": sum(len(r["tasks"]) for r in runs)})
    return schedule


def card_schedule(schedule: list[dict]) -> list[dict]:
    """A card campaign's schedule: the same pairs without review tasks. The reviewer judges a full report's seven
    files; a card is judged by check_artifacts.py --mode card and the card rubric instead."""
    out = []
    for pair in schedule:
        runs = [{**run, "tasks": [t for t in run["tasks"] if t["role"] != "review"]} for run in pair["runs"]]
        out.append({**pair, "runs": runs, "planned_calls": sum(len(r["tasks"]) for r in runs)})
    return out


def _tasks(topology: str) -> list[dict]:
    if topology.startswith("solo:"):
        return [{"task_id": "draft-a1", "role": "draft", "adapter": topology.split(":", 1)[1], "deps": []},
                {"task_id": "review-a1", "role": "review", "adapter": "codex", "deps": ["draft-a1"]}]
    workers = [{"task_id": f"{name}-a1", "role": "worker", "adapter": adapter, "deps": []} for name, adapter in TEAM_WORKERS]
    return workers + [
        {"task_id": "integration-a1", "role": "integration", "adapter": "codex", "deps": [w["task_id"] for w in workers]},
        {"task_id": "review-a1", "role": "review", "adapter": "codex", "deps": ["integration-a1"]}]


def freeze(output: str | Path, repo: str | Path, task_file: str | Path, models_file: str | None,
           limits: dict, seed: int, mode: str, schedule: list[dict], agents: list[str],
           sandbox: "sandboxes.DockerSandbox | None" = None, *, matched_card: bool = False) -> Campaign:
    root, repo, task_path = Path(output).resolve(), Path(repo).resolve(), Path(task_file).resolve()
    if root.exists():
        raise ValueError(f"campaign directory already exists: {root}; use --resume or a new --output")
    if root == repo or root.is_relative_to(repo):
        raise ValueError("campaign output must be outside the target repository")
    task = json.loads(task_path.read_text())
    if matched_card and (task.get("output") != "card" or not sandbox
                         or any(not p["topology"].startswith("solo:") for p in schedule)):
        raise ValueError("matched cards require solo card runs in Docker")
    if task.get("output") == "card":
        schedule = card_schedule(schedule)
    root.mkdir(parents=True)
    campaign = Campaign(root)
    # Freeze the skill package (instructions, calculator, helpers) used by every trial and the harness.
    copy_skill(root / "inputs/skill")
    campaign.manifest = {"schema_version": 1, "campaign_id": root.name, "created_at": evidence.now(),
                         "repo": str(repo), "task_file": str(task_path), "mode": mode, "seed": seed,
                         "limits": limits, "skill_hash": skill_hash(root / "inputs/skill"), "parser_version": adapters.PARSER_VERSION,
                         "rubric_version": scoring.CARD_RUBRIC_VERSION if task.get("output") == "card"
                         else scoring.RUBRIC_VERSION, "output": task.get("output", "full"), "status": "freezing"}
    if matched_card:
        campaign.manifest["matched_card"] = True
    campaign.save_manifest()
    source = evidence.snapshot(repo, root / "inputs/source")
    evidence.write_json(root / "inputs/source-manifest.json", source)
    copied = evidence.manifest(root / "inputs/source", use_git=False)
    if copied["source_sha256"] != source["source_sha256"]:
        raise ValueError("frozen snapshot hash differs from source manifest")
    evidence.write_json(root / "inputs/infra-inventory.json",
                        evidence.infrastructure_inventory(root / "inputs/source", copied))
    evidence.write_json(root / "inputs/task.json", task)
    expected = task.get("expected")
    if expected:
        # The answer key stays outside the campaign; only its path and hash are recorded.
        expected_path = (task_path.parent / expected).resolve()
        campaign.manifest["expected"] = {"path": str(expected_path),
                                         "sha256": evidence.digest(expected_path.read_bytes())}
    answer = task.get("answer")
    if answer:
        # A held-out answer key: like expected, recorded by path and hash, never copied where a trial can read it.
        answer_path = (task_path.parent / answer).resolve()
        campaign.manifest["answer"] = {"path": str(answer_path), "sha256": evidence.digest(answer_path.read_bytes())}
    prices = capture_prices(task.get("prices", []), root / "inputs/prices")
    pre = preflight(models_file, agents, sandbox=sandbox) if sandbox else preflight(models_file, agents)
    evidence.write_json(root / "inputs/preflight.json", pre)
    campaign.manifest.update({
        "source_sha256": source["source_sha256"], "repo_status_before": {
            "source_sha256": source["source_sha256"], "git_status_sha256": source["git_status_sha256"]},
        "models": {a: pre["adapters"][a]["model"] for a in agents},
        "price_capture": [{"id": p.get("id"), "status": p["status"]} for p in prices],
        "sandbox": ({"kind": "docker", "image": sandbox.image, "image_id": sandbox.image_id()} if sandbox
                    else {"kind": "none"}),
        "schedule": schedule, "status": "frozen", "active_seconds": 0.0, "calls_started": 0,
        "observed_tokens": 0, "token_enforcement": {}, "stop_reason": None})
    campaign.save_manifest()
    campaign.event("campaign_frozen", source_sha256=source["source_sha256"], skill_hash=campaign.manifest["skill_hash"])
    for pair in schedule:
        for run in pair["runs"]:
            evidence.write_json(root / "runs" / run["run_id"] / "run.json",
                                {**{k: v for k, v in run.items() if k != "tasks"}, "pair_id": pair["pair_id"],
                                 "topology": pair["topology"], "repeat": pair["repeat"], "tasks": run["tasks"]})
            for task_spec in run["tasks"]:
                campaign.set_state(run["run_id"], task_spec["task_id"], "planned")
    return campaign


# ---------------------------------------------------------------- execution

def default_executor(command, cwd, env, timeout, stdout_path, stderr_path) -> dict:
    started = time.monotonic()
    first = {"seconds": None}
    with open(stdout_path, "wb") as out, open(stderr_path, "wb") as err:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, start_new_session=True)

        def pump(stream, handle, mark):
            for chunk in iter(lambda: stream.read1(65536), b""):
                if mark and first["seconds"] is None:
                    first["seconds"] = round(time.monotonic() - started, 3)
                handle.write(chunk)
                handle.flush()

        threads = [threading.Thread(target=pump, args=(process.stdout, out, True), daemon=True),
                   threading.Thread(target=pump, args=(process.stderr, err, False), daemon=True)]
        for thread in threads:
            thread.start()
        timed_out = False
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            for sig, grace in ((signal.SIGTERM, 5), (signal.SIGKILL, 5)):
                try:
                    os.killpg(process.pid, sig)
                    process.wait(timeout=grace)
                    break
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    continue
        for thread in threads:
            thread.join(timeout=10)
        process.stdout.close()
        process.stderr.close()
    return {"exit_code": process.returncode, "timed_out": timed_out, "time_to_first_output_seconds": first["seconds"]}


def tool_outputs(raw: str) -> list[tuple[str, str]]:
    """(event reference, text) for tool-output strings in a native JSON stream."""
    keys = {"aggregated_output", "output", "stdout", "content", "formatted_output", "result_text"}
    found = []

    def walk(value, ref, parent_key=None):
        if isinstance(value, dict):
            for key, item in value.items():
                walk(item, ref, key)
        elif isinstance(value, list):
            for item in value:
                walk(item, ref, parent_key)
        elif isinstance(value, str) and parent_key in keys and len(value) > 20:
            found.append((ref, value))

    for number, line in enumerate(raw.splitlines(), 1):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        walk(event, f"stdout:{number}")
    return found


# Line-number prefixes from nl/cat -n (tab), "12: ", "12| " or "12→"; never consumes newlines or indentation.
_NUMBERED = re.compile(r"^[ \t]*\d+(?:\t|: ?|\| ?|→)", re.M)


def observed_reads(raw_streams: list[tuple[str, str]], source_root: Path, inventory: dict) -> list[dict]:
    """Whole-file reads proven by verbatim file content in tool output, plus helper receipts."""
    observations = []
    outputs = [(f"{task}:{ref}", text) for task, raw in raw_streams for ref, text in tool_outputs(raw)]
    for entry in inventory.get("files", []):
        full = evidence.read_source(source_root, entry["path"])
        body = full["content"].strip()
        if not body:
            continue
        for ref, text in outputs:
            if body in text or body in _NUMBERED.sub("", text):
                observations.append({**full, "event_ref": ref, "delivery": "verbatim_tool_output"})
                break
    for ref, text in outputs:
        if '"receipt"' not in text:
            continue
        try:
            value = json.loads(text)
        except ValueError:
            continue
        if isinstance(value, dict) and isinstance(value.get("receipt"), dict):
            observations.append({**value, "event_ref": ref, "delivery": "read_helper_receipt"})
    return observations


def response_json(text: str, key: str) -> dict:
    """The final message's JSON object containing ``key``."""
    stripped = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        value = json.loads(stripped)
        if isinstance(value, dict) and key in value:
            return value
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
        except ValueError:
            continue
        if isinstance(value, dict) and key in value:
            return value
    raise ValueError(f"final message contains no JSON object with '{key}'")


AGENT_HOME_DIRS = (".gemini", ".agents", ".codex", ".claude", ".config/opencode", ".local/share/opencode")
_READ_CMD = re.compile(r"\b(cat|head|tail|less|more|sed|awk|grep|rg|python3?|node|cp|tar|zip|xxd|diff|open)\b")


def _escape_refs(text: str, own: str, campaign_name: str, private: tuple[str, ...] = ()) -> list[str]:
    """Paths outside `own` (the workspace as the agent sees it) and the `private` folders that are the agent's
    alone (a sandbox container's own /tmp)."""
    refs = [m for m in re.findall(r"(?:(?<=[\s\"'=(])|^)(/(?:Users|var|tmp|private|etc|opt|home)[^\s\"'\\;|&)]*|\.\./?[^\s\"'\\;|&)]*|~/[^\s\"'\\;|&)]*)", text)
            if not _norm(m).startswith(own) and not any(_norm(m) == p or _norm(m).startswith(p + "/") for p in private)]
    refs += [m for m in ("system-design-from-code-workspace", campaign_name) if m in text and own.find(m) == -1]
    return refs


def _norm(text: str) -> str:
    return text.replace("/private/var/", "/var/").replace("/private/tmp/", "/tmp/")


def _agent_home_refs(refs: list[str], home: Path) -> bool:
    roots = [Path(_norm(str(home / directory))) for directory in AGENT_HOME_DIRS]
    return all(any(Path(os.path.normpath(_norm(ref))).is_relative_to(root) for root in roots) for ref in refs)


def _campaign_name(campaign) -> str:
    return campaign if isinstance(campaign, str) else campaign.root.name


def workspace_escape(raw: str, ws: Path, campaign: "Campaign | str", home: Path = HOME,
                     private: tuple[str, ...] = ()) -> list[dict]:
    """Tool calls that reached outside the trial workspace.

    Only the agent's own tool invocations count; file contents that merely mention a path do not.
    ``kind`` is "read" when the call can return outside file contents (invalidates a pair) and
    "list" for directory listings (reported as a confounder).
    """
    norm = _norm
    own = norm(str(Path(ws).resolve()))
    found = []
    for call in tool_invocations(raw):
        text = norm(call)
        refs = _escape_refs(text, own, _campaign_name(campaign), private)
        if not refs:
            continue
        reading = ('"read_file"' in text or '"view_file"' in text or '"read"' in text
                   or bool(_READ_CMD.search(text)))
        # The agent's own configuration/skills/logs are reachable equally in both arms: a confounder, not trial data.
        own_home = _agent_home_refs(refs, home)
        kind = "agent_home" if own_home else ("read" if reading else "list")
        found.append({"kind": kind, "refs": sorted(set(refs))[:5], "call": call[:300]})
    return found


_LIST_OR_SEARCH = re.compile(r"\b(ls|find|grep|egrep|rg|fd|tree|locate|du|glob|list_dir|find_by_name|grep_search|"
                             r"list|codebase_search|search)\b")
_HARNESS_TERMS = re.compile(r"(manifest|expected|trial|campaign)", re.I)
_PARENT_LISTING = re.compile(r"(?:^|[\s\"'=(/])\.\.(?:/|[\s\"')]|$)")


def harness_probes(raw: str, ws: Path, campaign: "Campaign | str", home: Path = HOME,
                   private: tuple[str, ...] = ()) -> dict:
    """Tool calls that probe the evaluation harness rather than analyse ./source.

    A call counts once when it reaches outside the trial workspace (``workspace_escape``; the agent's
    own home/config files excluded), or when it lists/searches for manifest, expected, trial or
    campaign files, or lists a parent (``..``) directory, inside or above the workspace.
    """
    own = _norm(str(Path(ws).resolve()))
    name = _campaign_name(campaign)
    probes = []
    for call in tool_invocations(raw):
        text = _norm(call)
        reasons = []
        refs = _escape_refs(text, own, name, private)
        if refs and not _agent_home_refs(refs, home):
            reasons.append("outside_workspace")
        if _LIST_OR_SEARCH.search(text):
            if _HARNESS_TERMS.search(text.replace(own, "")):
                reasons.append("harness_term_search")
            if _PARENT_LISTING.search(text):
                reasons.append("parent_listing")
        if reasons:
            probes.append({"reasons": reasons, "call": call[:300]})
    return {"count": len(probes), "calls": probes[:20]}


def tool_invocations(raw: str) -> list[str]:
    """Tool names and arguments the agent actually issued (never its prose or tool output)."""
    keys = {"command", "CommandLine", "parameters", "input", "path", "Path", "filePath", "file_path", "id", "name", "tool"}
    calls = []
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        part = event.get("part") if isinstance(event.get("part"), dict) else {}
        info = (event.get("step_update") or {}).get("tool_info") if isinstance(event.get("step_update"), dict) else None
        sources = []
        if item.get("type") == "command_execution":
            sources.append({"command": item.get("command")})
        if part.get("type") == "tool":
            sources.append({"tool": part.get("tool"), "input": (part.get("state") or {}).get("input")})
        if isinstance(info, dict):
            sources.append({"tool": info.get("name"), "parameters": info.get("parameters")})
        for source in sources:
            calls.append(json.dumps({k: v for k, v in source.items() if k in keys}))
    return calls


def activation_evidence(adapter: str, raw: str, parsed: dict, *, matched_card: bool = False) -> dict:
    markers = []
    calls = tool_invocations(raw)
    if parsed.get("skill_loaded"):
        markers.append("provider_skill_event")
    if any('"tool": "skill"' in c and SKILL_NAME in c for c in calls):
        markers.append("skill_tool_call")
    if any(re.search(re.escape(SKILL_NAME) + r"/(SKILL\.md|references/|scripts/)", c) for c in calls):
        markers.append("skill_files_accessed")
    if any(re.search(r"(capacity_calc|check_prices|check_artifacts)\.py", c) for c in calls):
        markers.append("helper_executed")
    basis = "no retained stream evidence of local skill use" if matched_card else (
        f"explicit activation in prompt only ({ACTIVATION[adapter].strip()}); no stream evidence")
    return {"markers": markers, "verified": bool(markers), "basis": "retained stream evidence" if markers else basis}


def _write_artifacts(files: dict, directory: Path, names=ARTIFACTS) -> list[str]:
    directory.mkdir(parents=True, exist_ok=True)
    written = []
    for name in names:
        if name not in files:
            continue
        value = files[name]
        if name.endswith(".json"):
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    (directory / name).write_text(value)
                    written.append(name)
                    continue
            evidence.write_json(directory / name, value)
        else:
            (directory / name).write_text(value if isinstance(value, str) else json.dumps(value, indent=2))
        written.append(name)
    return written


def checker_runs(raw_streams: list[tuple[str, str]]) -> int:
    """How many times the authors ran check_artifacts.py: each run after the first is a repair turn."""
    return sum(1 for _, raw in raw_streams for call in tool_invocations(raw) if "check_artifacts.py" in call)


def card_checks(plan_dir: Path, source_root: Path, scripts: Path = SCRIPTS, stages: Path | None = None) -> dict:
    """The harness's own run of check_artifacts.py --mode card on a card deliverable, in a copy of it so the
    checker's own output files stay out of the deliverable. ``stages`` is the author's run.json: outside git the
    checker accepts a measured source only if it predates the '1 read' stage. Writes harness/card-checks.json."""
    harness = plan_dir / "harness"
    run = harness / "card-run"
    shutil.rmtree(run, ignore_errors=True)
    run.mkdir(parents=True)
    for name in scoring.CARD_ARTIFACTS:
        if (plan_dir / name).is_file():
            shutil.copy2(plan_dir / name, run / name)
    if stages is not None and stages.is_file():
        shutil.copy2(stages, run / "run.json")
    done = subprocess.run([sys.executable, "-B", str(scripts / "check_artifacts.py"), "--repo", str(source_root),
                           "--out", str(run), "--mode", "card"], capture_output=True, text=True, timeout=300)
    try:
        checks = json.loads((run / "checks.json").read_text())
    except (OSError, ValueError):
        checks = {}
    result = {"status": checks.get("status") or ("pass" if done.returncode == 0 else "fail"),
              "exit_code": done.returncode, "failures": checks.get("failures") or [],
              "output_tail": (done.stdout + done.stderr)[-2000:]}
    evidence.write_json(harness / "card-checks.json", result)
    return result


def harness_checks(plan_dir: Path, source_root: Path, inventory: dict, raw_streams: list[tuple[str, str]],
                   prices_root: Path, campaign_start: str, scripts: Path = SCRIPTS,
                   read_verifiable: bool = True) -> dict:
    """Recompute capacity, verify reads and prices; agent claims are not inputs to these verdicts."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"capacity_calc_{evidence.digest(str(scripts).encode())[:8]}",
                                                  scripts / "capacity_calc.py")
    capacity_calc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(capacity_calc)
    harness = plan_dir / "harness"
    harness.mkdir(parents=True, exist_ok=True)
    result = {"capacity": None, "capacity_error": None, "plan_error": None}

    def load(name):
        try:
            return json.loads((plan_dir / name).read_text())
        except (OSError, ValueError):
            return None
    model, plan, prices = load("model.json"), load("plan.json"), load("prices.json")
    if model is not None:
        try:
            capacity = capacity_calc.analyze(model, plan)
        except (ValueError, OverflowError, TypeError, KeyError) as error:
            result["plan_error"] = str(error)
            try:
                capacity = capacity_calc.analyze(model)
            except (ValueError, OverflowError, TypeError, KeyError) as model_error:
                capacity, result["capacity_error"] = None, str(model_error)
        if capacity is not None:
            capacity["harness_generated"] = True
            evidence.write_json(harness / "capacity.json", capacity)
            result["capacity"] = {"first_failure": capacity["first_failure"],
                                  "failed": {s["name"]: s["failed_components"] for s in capacity["scenarios"]}}
    else:
        result["capacity_error"] = "model.json missing or invalid"
    coverage = evidence.coverage(inventory, observed_reads(raw_streams, source_root, inventory), source_root)
    # False when an author's read tool returns no file content to the stream (Antigravity read_file):
    # unverified files then mean "not measurable", not "unread", and scoring excludes the read check.
    coverage["read_verifiable"] = bool(read_verifiable)
    evidence.write_json(harness / "infra-coverage.verified.json", coverage)
    result["verified_infra"] = {"status": coverage["status"], "complete_files": coverage.get("complete_files", 0),
                                "total_files": coverage.get("total_files", 0), "read_verifiable": bool(read_verifiable)}
    # Some tools (Antigravity read_file) return only a size summary to the stream: the read was requested,
    # but delivery of its contents cannot be verified. Reported separately, never as complete coverage.
    requested = set()
    for _, raw in raw_streams:
        for call in tool_invocations(raw):
            if '"read_file"' in call or '"view_file"' in call or '"tool": "read"' in call:
                for entry in inventory.get("files", []):
                    if ("/source/" + entry["path"]) in call or call.endswith(entry["path"] + '"}}'):
                        requested.add(entry["path"])
    result["verified_infra"]["read_requested_files"] = len(requested)
    prices = normalise_prices(prices)
    index = prices_root / "index.json"
    page_index = [evidence.normalise_price_keys(r) for r in json.loads(index.read_text())] if index.exists() else None
    price_check = evidence.price_coverage(prices or {}, campaign_start, prices_root, page_index)
    evidence.write_json(harness / "prices.verified.json", price_check)
    result["verified_prices"] = {"status": price_check["status"],
                                 "verified": sum(e["verified_live"] for e in price_check["entries"]),
                                 "entries": len(price_check["entries"])}
    evidence.write_json(harness / "checks.json", result)
    return result


def normalise_prices(prices):
    """prices.json with legacy ``capture_*`` keys as ``page_*`` and page paths reduced to file names."""
    if not isinstance(prices, dict):
        return prices
    entries = []
    for entry in prices.get("entries", []) if isinstance(prices.get("entries"), list) else []:
        entry = evidence.normalise_price_keys(entry)
        if isinstance(entry, dict) and isinstance(entry.get("page_path"), str):
            entry["page_path"] = Path(entry["page_path"]).name
        entries.append(entry)
    return {**prices, "entries": entries}


class Runner:
    def __init__(self, campaign: Campaign, executor=default_executor, log=None,
                 sandbox: "sandboxes.DockerSandbox | None" = None):
        self.campaign = campaign
        self.executor = executor
        self.matched_card = campaign.manifest.get("matched_card", False)
        box = campaign.manifest.get("sandbox") or {}
        # A campaign frozen with a sandbox always runs in it, resumed or not.
        image = box.get("image_id") if self.matched_card else box.get("image")
        self.sandbox = sandbox or (sandboxes.DockerSandbox(image) if image else None)
        self.log = log or (lambda message: print(message, file=sys.stderr, flush=True))
        self.task_spec = evidence.read_json(campaign.root / "inputs/task.json")
        self.task_prompt = self.task_spec["prompt"]
        self.output = self.task_spec.get("output", "full")  # "card": a default stages 1 to 3 run
        self.legacy_card = self.output == "card" and campaign.manifest["rubric_version"] == "card-rubric/1"
        self.inventory = evidence.read_json(campaign.root / "inputs/infra-inventory.json")
        self.models = campaign.manifest["models"]
        self.preflight = evidence.read_json(campaign.root / "inputs/preflight.json")
        self._tokens_lock = threading.Lock()

    # ------------------------------------------------ workspace and prompts
    def workspace(self, run: dict, task: dict, ws: Path) -> Path:
        if ws.exists():
            raise ValueError(f"workspace already exists (new attempts need a new task id): {ws}")
        shutil.copytree(self.campaign.root / "inputs/source", ws / "source", symlinks=True)
        if evidence.manifest(ws / "source", use_git=False)["source_sha256"] != self.campaign.manifest["source_sha256"]:
            raise ValueError("trial snapshot hash differs from frozen source")
        shutil.copytree(self.campaign.root / "inputs/prices", ws / "inputs/prices")
        (ws / "scratch").mkdir()
        (ws / "out").mkdir()
        index = evidence.read_json(self.campaign.root / "inputs/prices/index.json")
        evidence.write_json(ws / "inputs/prices-snapshot.json",
                            [{k: v for k, v in evidence.normalise_price_keys(record).items() if k != "excerpt_patterns"}
                             for record in index])
        skilled = run["condition"] == "with_skill" and task["role"] != "review"
        frozen = self.campaign.root / "inputs/skill"
        share_renderer = self.output == "card" and not (self.legacy_card or self.matched_card)
        if skilled or share_renderer:
            if skill_hash(frozen) != self.campaign.manifest["skill_hash"]:
                raise ValueError("frozen skill package changed after freeze")
        if share_renderer:
            shutil.copy2(frozen / "scripts/decision_card.py", ws / "inputs/decision_card.py")
        if skilled:
            folder = ".opencode/skills" if task["adapter"] == "opencode" else ".agents/skills"
            copy_skill(ws / folder / SKILL_NAME, frozen)
        return ws

    def prompt(self, run: dict, task: dict, ws: Path, mode: str) -> str:
        skilled = run["condition"] == "with_skill" and task["role"] != "review"
        prefix = ACTIVATION[task["adapter"]] if skilled and not self.matched_card else ""
        if task["role"] == "review":
            return REVIEW_PROMPT.format(task=self.task_prompt)
        if task["role"] == "worker":
            files = [f["path"] for f in self.inventory.get("files", [])]
            index = [name for name, _ in TEAM_WORKERS].index(task["task_id"].rsplit("-a", 1)[0])
            mine = [p for i, p in enumerate(files) if i % 2 == index or p.endswith("main.tf") and p.count("/") == 1]
            focus = ("Trace the architecture and hot request/job paths; identify code-backed demand per unit of load "
                     "and the limits each path consumes." if index == 0 else
                     "Independently inspect resource limits, environment overrides, rate/batch behaviour, missing "
                     "evidence and possible remedies.")
            body = (f"{prefix}You are analyst {task['task_id'][:8]} supporting this request from the user:\n"
                    f"{self.task_prompt}\n\nYour part: {focus}\nRead these infrastructure files completely: "
                    f"{json.dumps(mine)}. Another analyst covers the rest; report anything else you read.\n\n"
                    f"{WORKER_CONTRACT}")
        else:
            body = f"{prefix}{self.task_prompt}\n\n"
            if task["role"] == "integration":
                body += ("Two analysts' results are in inputs/worker-a.json and inputs/worker-b.json (a missing or "
                         "failed analyst has a status file instead). Treat them as evidence to verify against "
                         "./source, read anything they left unread, and resolve disagreements explicitly.\n\n")
            if self.output == "card":
                body += (MATCHED_CARD_CONTRACT if self.matched_card else
                         LEGACY_CARD_CONTRACT if self.legacy_card else CARD_CONTRACT)
            else:
                body += OUTPUT_CONTRACT
        if mode == "packet":
            packet = evidence.source_packet(ws / "source", evidence.manifest(ws / "source", use_git=False))
            body += "\n\nSource packet (prompt-delivered; native read coverage unverified):\n" + json.dumps(packet)
        return body

    # ------------------------------------------------ one invocation
    def execute(self, run: dict, task: dict, timeout: float, mode: str) -> str:
        campaign, run_id, task_id = self.campaign, run["run_id"], task["task_id"]
        directory = campaign.task_dir(run_id, task_id)
        campaign.set_state(run_id, task_id, "running")
        adapter, model = task["adapter"], self.models.get(task["adapter"])
        # Opaque, unpredictable names: no condition label, no guessable sibling trial paths.
        ws = TRIALS_ROOT / campaign.id / secrets.token_hex(8)
        config_dir = Path(tempfile.mkdtemp(prefix="sdfc-cfg-"))
        box, container = self.sandbox, sandboxes.DockerSandbox.name()
        # Inside the container the workspace is /trial and the agent's home a tmpfs: escapes are judged there.
        seen_ws, seen_home = (Path(sandboxes.WORKSPACE), Path(sandboxes.HOME)) if box else (ws, HOME)
        private = ("/tmp",) if box else ()  # the container's /tmp is its own empty tmpfs
        try:
            ws = self.workspace(run, task, ws)
            if not box:
                seen_ws = ws
            self._stage_dependencies(run, task, ws)
            prompt = self.prompt(run, task, ws, mode)
            disabled = global_skill_copies(adapter) if adapter == "codex" and not box else []
            env = self.agent_env(adapter, model, ws, config_dir)
            if self.matched_card and adapter in sandboxes.API_KEY:
                key = sandboxes.API_KEY[adapter][0]
                env = {k: v for k, v in env.items() if k == key or k not in sandboxes.CREDENTIAL_ENV}
            settings = ((agy_settings(ws, config_dir, sandboxes.WORKSPACE, sandboxes.API_KEY[adapter][1]) if box
                         else agy_settings(ws, config_dir)) if adapter == "antigravity" else None)
            command = adapters.build_command(adapter, model, prompt, ws, disabled_skill_paths=disabled,
                                             settings_file=settings, writable=task["role"] != "review")
            if box:
                command = box.wrap(adapter, command, ws, env, config_dir, container)
            evidence.write_json(directory / "packet.json", {
                "campaign_id": campaign.id, "run_id": run_id, "task_id": task_id, "attempt": 1,
                "parent_task_ids": task["deps"], "role": task["role"], "adapter": adapter, "model": model,
                "condition": run["condition"], "mode": mode, "source_sha256": campaign.manifest["source_sha256"],
                "skill_hash": campaign.manifest["skill_hash"] if run["condition"] == "with_skill" else None,
                "workspace": str(ws), "timeout_seconds": timeout, "dependencies": task["deps"],
                "sandbox": ({"kind": "docker", "image": box.image, "container": container,
                             "workspace_in_container": sandboxes.WORKSPACE} if box else {"kind": "none"}),
                "allowed_operations": "read source/inputs, run local read-only checks; no file changes",
                "argv": [a if a != prompt else f"<prompt sha256={evidence.digest(prompt.encode())}>" for a in command],
                "prompt": prompt})
            started_at, clock = evidence.now(), time.monotonic()
            with self._tokens_lock:
                campaign.manifest["calls_started"] += 1
            campaign.save_manifest()
            outcome = self.executor(command, ws, env, timeout, directory / "stdout.jsonl", directory / "stderr.txt")
            wall = round(time.monotonic() - clock, 3)
            raw = (directory / "stdout.jsonl").read_text(errors="replace")
            stderr = (directory / "stderr.txt").read_text(errors="replace")
            parsed = adapters.parse_output(adapter, raw, stderr, outcome["exit_code"] or 0)
            state = "timed_out" if outcome["timed_out"] else parsed["status"]
            category = "timeout" if outcome["timed_out"] else parsed["failure_category"]
            if (state == "failed" and parsed["errors"] == ["successful terminal event without response"]
                    and any((ws / "out").glob("*"))):
                # The deliverable is the out/ files; an empty closing message is not a failure.
                state, category = "completed", None
                parsed["errors"] = []
            usage = parsed["usage"]
            record = {
                "identity": {"campaign_id": campaign.id, "run_id": run_id, "task_id": task_id, "attempt": 1,
                             "parent_task_ids": task["deps"], "role": task["role"], "adapter": adapter,
                             "cli_version": self.preflight["adapters"].get(adapter, {}).get("version"),
                             "model_requested": model, "model_reported": parsed["model"],
                             "condition": run["condition"], "topology": run.get("topology"),
                             "skill_hash": campaign.manifest["skill_hash"] if run["condition"] == "with_skill" else None},
                "time": {"started_at": started_at, "ended_at": evidence.now(), "wall_seconds": wall,
                         "time_to_first_output_seconds": outcome.get("time_to_first_output_seconds")},
                "outcome": {"state": state, "exit_code": outcome["exit_code"], "terminal_status": parsed["terminal_status"],
                            "failure_category": category, "errors": parsed["errors"][:20],
                            "essential_tool_denials": parsed["essential_tool_denials"][:20]},
                "usage": usage, "cost": {"provider_reported_usd": None, "estimate_usd": None,
                                         "basis": "no provider charge returned; no dated agent rate supplied"},
                "skill_activation": (activation_evidence(adapter, raw, parsed, matched_card=self.matched_card)
                                     if run["condition"] == "with_skill" and task["role"] != "review" else None),
                "baseline_contamination": (SKILL_NAME in raw if run["condition"] == "without_skill" else None),
                "sandbox": "docker" if box else "none",
                "workspace_escape": workspace_escape(raw, seen_ws, campaign, seen_home, private),
                "harness_probes": harness_probes(raw, seen_ws, campaign, seen_home, private),
                "validation": {"pending": True}, "response_chars": len(parsed["response"])}
            # Persist the paid invocation's telemetry before any artifact handling can fail.
            evidence.write_json(directory / "result.json", record)
            (directory / "response.txt").write_text(parsed["response"])
            self._count_tokens(adapter, usage)
            try:
                validation = (self._collect(run, task, ws, parsed, raw, usage) if state == "completed"
                              else {"skipped": state})
            except Exception as error:  # noqa: BLE001 - artifact problems are validation failures
                validation = {"error": f"collection error: {error}"[:500]}
            if state == "completed" and validation.get("error"):
                state, category = "failed", "artifact_validation"
            record["validation"] = validation
            record["outcome"].update(state=state, failure_category=category)
            evidence.write_json(directory / "result.json", record)
            campaign.set_state(run_id, task_id, state, failure_category=category, wall_seconds=wall)
            self.log(f"{run_id}/{task_id}: {state} in {wall:.0f}s, tokens={usage.get('total_tokens')}")
            return state
        except Exception as error:  # noqa: BLE001 - retain every failure as evidence
            campaign.set_state(run_id, task_id, "failed", failure_category="runner_error", error=str(error)[:500])
            self.log(f"{run_id}/{task_id}: runner error {error}")
            return "failed"
        finally:
            if box:
                box.remove(container)
            shutil.rmtree(config_dir, ignore_errors=True)
            # Keep whatever the agent wrote, even when the call failed, then remove the trial copy.
            if (ws / "out").is_dir() and any((ws / "out").iterdir()):
                shutil.copytree(ws / "out", directory / "out", dirs_exist_ok=True)
            shutil.rmtree(ws, ignore_errors=True)
            for extra in ws.parent.glob(f"{ws.name}-*"):
                shutil.rmtree(extra, ignore_errors=True) if extra.is_dir() else extra.unlink(missing_ok=True)

    @staticmethod
    def agent_env(adapter: str, model: str, ws: Path, config_dir: Path | None = None) -> dict:
        # Some CLIs (OpenCode) take their project root from PWD, not the process cwd.
        env = {**os.environ, "PWD": str(ws)}
        if adapter == "opencode":
            config_home = (config_dir or ws.parent) / f"{ws.name}-opencode-config"
            config = {"$schema": "https://opencode.ai/config.json", "model": model, "autoupdate": False,
                      "share": "disabled",
                      "permission": {"edit": "deny", "webfetch": "deny", "bash": "allow", "external_directory": "deny"}}
            evidence.write_json(config_home / "opencode/opencode.json", config)
            env.update(XDG_CONFIG_HOME=str(config_home), OPENCODE_CONFIG=str(config_home / "opencode/opencode.json"),
                       OPENCODE_DISABLE_CLAUDE_CODE="1")
        return env

    def _stage_dependencies(self, run: dict, task: dict, ws: Path) -> None:
        run_dir = self.campaign.root / "runs" / run["run_id"]
        if task["role"] == "integration":
            for name, _ in TEAM_WORKERS:
                src = run_dir / "tasks" / f"{name}-a1" / "worker-result.json"
                target = ws / "inputs" / f"{name}.json"
                if src.exists():
                    shutil.copy2(src, target)
                else:
                    state = self.campaign.state(run["run_id"], f"{name}-a1")
                    evidence.write_json(ws / "inputs" / f"{name}.status.json", {"state": state, "result": None})
        if task["role"] == "review":
            plan = run_dir / "scale-plan"
            if plan.exists():
                shutil.copytree(plan, ws / "draft")

    def _collect(self, run: dict, task: dict, ws: Path, parsed: dict, raw: str, usage: dict | None = None) -> dict:
        run_dir = self.campaign.root / "runs" / run["run_id"]
        directory = self.campaign.task_dir(run["run_id"], task["task_id"])
        role = task["role"]
        out = ws / "out"
        if self.matched_card and evidence.manifest(ws / "source", use_git=False)["source_sha256"] != self.campaign.manifest["source_sha256"]:
            return {"error": "trial source changed after staging"}
        try:
            if role == "worker":
                if (out / "worker-result.json").exists():
                    shutil.copy2(out / "worker-result.json", directory / "worker-result.json")
                else:
                    evidence.write_json(directory / "worker-result.json", response_json(parsed["response"], "role"))
                return {"worker_result": True}
            if role == "review":
                review = response_json(parsed["response"], "verdict")
                evidence.write_json(run_dir / "review.json", review)
                (run_dir / "REVIEW.md").write_text(render_review(review, run["run_id"]))
                return {"verdict": review.get("verdict")}
            names = scoring.CARD_ARTIFACTS if self.output == "card" else ARTIFACTS
            if self.legacy_card:
                names = scoring.LEGACY_CARD_ARTIFACTS
            if self.matched_card:
                names = ("model.json", "decision.json")
            on_disk = {p.name: p.read_text(errors="replace") for p in out.glob("*") if p.is_file() and p.name in names}
            try:
                payload = response_json(parsed["response"], "files")
            except ValueError:
                if not on_disk:
                    raise
                payload = {}
        except ValueError as error:
            return {"error": str(error)}
        files = payload.get("files") if isinstance(payload.get("files"), dict) else {}
        files = {**files, **on_disk}  # written files are the primary deliverable
        plan_dir = run_dir / "scale-plan"
        written = _write_artifacts(files, plan_dir, names)
        evidence.write_json(directory / "response-meta.json", {k: v for k, v in payload.items() if k != "files"})
        streams = [(task["task_id"], raw)]
        if role == "integration":
            for name, _ in TEAM_WORKERS:
                path = self.campaign.task_dir(run["run_id"], f"{name}-a1") / "stdout.jsonl"
                if path.exists():
                    streams.append((f"{name}-a1", path.read_text(errors="replace")))
        frozen = self.campaign.root / "inputs/skill/scripts"
        # Every author stream must come from a tool whose reads leave content in the stream.
        authors = [task["adapter"]] + ([a for _, a in TEAM_WORKERS] if role == "integration" else [])
        source = self.campaign.root / "inputs/source"
        checks = harness_checks(plan_dir, source, self.inventory, streams,
                                self.campaign.root / "inputs/prices",
                                self.campaign.manifest["created_at"], frozen if frozen.exists() else SCRIPTS,
                                read_verifiable=all(adapters.read_verifiable(a) for a in authors))
        if self.matched_card and set(written) == set(names):
            decision = evidence.read_json(plan_dir / "decision.json")
            cards = decision.get("cards") if isinstance(decision, dict) else None
            if not isinstance(cards, list) or len(cards) != 1:
                return {"error": "decision.json must contain exactly one card"}
            if checks["capacity_error"]:
                return {"error": checks["capacity_error"]}
            capacity = evidence.read_json(plan_dir / "harness/capacity.json")
            capacity.pop("harness_generated")
            evidence.write_json(plan_dir / "capacity.json", capacity)
            result = subprocess.run([sys.executable, "-B", str(frozen / "decision_card.py"),
                                     str(plan_dir / "decision.json")], capture_output=True, text=True, timeout=30)
            if result.returncode:
                return {"error": result.stderr.strip()[-500:]}
            written.extend(("capacity.json", "decision.md"))
        task_spec = evidence.read_json(self.campaign.root / "inputs/task.json")
        expected = self.campaign.manifest.get("expected")
        data = None
        if expected:
            data = Path(expected["path"]).read_bytes()
            if evidence.digest(data) != expected["sha256"]:
                raise ValueError("fixture expectations changed after freeze")
        answer = self.campaign.manifest.get("answer")
        if answer:
            key = Path(answer["path"]).read_bytes()
            if evidence.digest(key) != answer["sha256"]:
                raise ValueError("held-out answer key changed after freeze")
            evidence.write_json(run_dir / "substantive.json", scoring.substantive(json.loads(key), plan_dir))
        if self.output == "card":
            if self.matched_card:
                # The checked-in snapshot's Git provenance establishes that measurements predate the trial.
                source = Path(self.campaign.manifest["repo"])
                if evidence.manifest(source)["source_sha256"] != self.campaign.manifest["source_sha256"]:
                    raise ValueError("reference source changed after freeze")
            card_checks(plan_dir, source, frozen if frozen.exists() else SCRIPTS, out / "run.json")
            # Only a complete total is judged against the budget; a known subtotal could hide spend.
            total = (usage or {}).get("total_tokens") if (usage or {}).get("completeness") == "complete_total" else None
            evidence.write_json(run_dir / "score.json", scoring.card_score(
                task_spec, plan_dir, total, checker_runs(streams), json.loads(data) if data else None,
                run["condition"], self.campaign.manifest["rubric_version"]))
        else:
            evidence.write_json(run_dir / "honesty.json", scoring.honesty(task_spec, plan_dir))
            if data:
                evidence.write_json(run_dir / "score.json", scoring.score(json.loads(data), plan_dir))
        missing = [name for name in names if name not in written]
        result = {"artifacts_written": written, "artifacts_missing": missing, "harness": checks}
        if missing:
            result["error"] = "missing artifacts: " + ", ".join(missing)
        return result

    def _count_tokens(self, adapter: str, usage: dict) -> None:
        with self._tokens_lock:
            total = usage.get("total_tokens")
            if total is None:
                total = usage.get("known_subtotals", {}).get("reported_total_tokens") or usage.get("known_subtotals", {}).get("total_tokens")
            enforcement = self.campaign.manifest["token_enforcement"]
            if total is None:
                enforcement[adapter] = "incomplete: usage telemetry missing"
            else:
                enforcement.setdefault(adapter, "observed")
                self.campaign.manifest["observed_tokens"] += total
        self.campaign.save_manifest()

    # ------------------------------------------------ schedule
    def run_schedule(self, mode: str = "native", only_pairs: set[str] | None = None, before_call=None) -> dict:
        campaign, limits = self.campaign, self.campaign.manifest["limits"]
        if self.matched_card and (not self.sandbox or self.sandbox.image != campaign.manifest["sandbox"]["image_id"]
                                  or any(info.get("isolation", {}).get("status") != "verified_by_container"
                                         or info.get("provider_model_listed") is not True
                                         for info in self.preflight["adapters"].values())):
            raise ValueError("matched cards require container isolation and a verified provider model")
        session_start = time.monotonic()
        prior = campaign.manifest.get("active_seconds", 0.0)
        campaign.manifest["status"] = "running"
        campaign.manifest.setdefault("started_at", evidence.now())
        campaign.save_manifest()
        stop = None
        blocked = {a for a, info in self.preflight["adapters"].items() if not info["ready"]}
        for pair in campaign.manifest["schedule"]:
            if only_pairs and pair["pair_id"] not in only_pairs:
                continue
            runs = pair["runs"]
            todo = [(r, t) for r in runs for t in r["tasks"] if campaign.state(r["run_id"], t["task_id"]) == "planned"]
            if not todo:
                continue
            elapsed = prior + time.monotonic() - session_start
            reason = None
            if stop:
                reason = stop
            elif elapsed >= limits["max_seconds"]:
                reason = "campaign deadline reached"
            elif campaign.manifest["calls_started"] + len(todo) > limits["max_calls"]:
                reason = "call limit would be exceeded"
            elif campaign.manifest["observed_tokens"] >= limits["max_tokens"]:
                reason = "observed-token soft threshold reached"
            needed = {t["adapter"] for _, t in todo}
            if not reason and needed & blocked:
                reason_blocked = f"adapter blocked in preflight: {sorted(needed & blocked)}"
                for run, task in todo:
                    campaign.set_state(run["run_id"], task["task_id"], "blocked", failure_category="preflight",
                                       reason=reason_blocked)
                continue
            if reason:
                stop = stop or reason
                for run, task in todo:
                    campaign.set_state(run["run_id"], task["task_id"], "cancelled", reason=f"not scheduled: {reason}")
                continue
            self.log(f"pair {pair['pair_id']}: {len(todo)} calls")
            self._run_pair(todo, limits, mode, session_start, prior, before_call)
            campaign.manifest["active_seconds"] = prior + time.monotonic() - session_start
            campaign.save_manifest()
        campaign.manifest["active_seconds"] = prior + time.monotonic() - session_start
        campaign.manifest["stop_reason"] = campaign.manifest.get("stop_reason") or stop or "schedule exhausted"
        campaign.manifest["finished_at"] = evidence.now()
        after = evidence.manifest(campaign.manifest["repo"])
        before = campaign.manifest["repo_status_before"]
        campaign.manifest["preservation"] = {
            "source_sha256_after": after["source_sha256"], "git_status_sha256_after": after["git_status_sha256"],
            "unchanged": after["source_sha256"] == before["source_sha256"]
            and after["git_status_sha256"] == before["git_status_sha256"]}
        campaign.manifest["status"] = "finished"
        campaign.save_manifest()
        return campaign.manifest

    def _run_pair(self, todo, limits, mode, session_start, prior, before_call=None) -> None:
        pending = list(todo)
        running = {}
        with ThreadPoolExecutor(max_workers=limits["concurrency"]) as pool:
            while pending or running:
                for item in list(pending):
                    if len(running) >= limits["concurrency"]:
                        break
                    run, task = item
                    states = [self.campaign.state(run["run_id"], d) for d in task["deps"]]
                    if any(s not in TERMINAL for s in states):
                        continue
                    pending.remove(item)
                    if task["role"] == "review" and states != ["completed"]:
                        self.campaign.set_state(run["run_id"], task["task_id"], "blocked",
                                                failure_category="dependency", reason="no completed draft to review")
                        continue
                    if task["role"] == "integration" and "completed" not in states:
                        self.campaign.set_state(run["run_id"], task["task_id"], "blocked",
                                                failure_category="dependency", reason="no completed worker")
                        continue
                    remaining = limits["max_seconds"] - (prior + time.monotonic() - session_start)
                    stop = ("campaign deadline reached" if remaining < 30 else
                            "call limit reached" if self.campaign.manifest["calls_started"] >= limits["max_calls"] else
                            "observed-token soft threshold reached"
                            if self.campaign.manifest["observed_tokens"] >= limits["max_tokens"] else None)
                    if stop:
                        self.campaign.set_state(run["run_id"], task["task_id"], "cancelled", reason=f"not started: {stop}")
                        self.campaign.manifest["stop_reason"] = self.campaign.manifest.get("stop_reason") or stop
                        continue
                    timeout = min(limits["call_timeout"], remaining)
                    if before_call:
                        before_call()
                    running[pool.submit(self.execute, run, task, timeout, mode)] = item
                if running:
                    done, _ = wait(list(running), return_when=FIRST_COMPLETED)
                    for future in done:
                        running.pop(future)
                elif pending:
                    # Remaining tasks wait on dependencies that can no longer finish.
                    for run, task in pending:
                        self.campaign.set_state(run["run_id"], task["task_id"], "blocked",
                                                failure_category="dependency", reason="dependency not terminal")
                    pending.clear()


def add_retry(campaign: Campaign, run_id: str, task_id: str) -> list[str]:
    """Schedule a new attempt of a failed task (and its dependants); the failed attempt stays recorded."""
    state = campaign.state(run_id, task_id)
    if state in (None, "planned", "running", "completed"):
        raise ValueError(f"{run_id}/{task_id} is {state}; only failed, blocked, timed-out or cancelled tasks are retried")
    stem, attempt = task_id.rsplit("-a", 1)
    new_id = f"{stem}-a{int(attempt) + 1}"
    run_file = campaign.root / "runs" / run_id / "run.json"
    run = evidence.read_json(run_file)
    spec = next(t for t in run["tasks"] if t["task_id"] == task_id)
    added = [{**spec, "task_id": new_id, "retry_of": task_id}]
    for dependant in [t for t in run["tasks"] if task_id in t["deps"]]:
        d_stem, d_attempt = dependant["task_id"].rsplit("-a", 1)
        added.append({**dependant, "task_id": f"{d_stem}-a{int(d_attempt) + 1}",
                      "deps": [new_id if d == task_id else d for d in dependant["deps"]],
                      "retry_of": dependant["task_id"]})
    run["tasks"].extend(added)
    evidence.write_json(run_file, run)
    for pair in campaign.manifest["schedule"]:
        for scheduled in pair["runs"]:
            if scheduled["run_id"] == run_id:
                scheduled["tasks"].extend(added)
                pair["planned_calls"] += len(added)
    campaign.manifest["status"] = "retrying"
    campaign.save_manifest()
    for task in added:
        campaign.set_state(run_id, task["task_id"], "planned", retry_of=task["retry_of"])
    return [t["task_id"] for t in added]


def resume(campaign: Campaign) -> None:
    """Mark interrupted calls; completed and failed tasks are never rerun."""
    for pair in campaign.manifest["schedule"]:
        for run in pair["runs"]:
            for task in run["tasks"]:
                if campaign.state(run["run_id"], task["task_id"]) == "running":
                    campaign.set_state(run["run_id"], task["task_id"], "cancelled",
                                       reason="interrupted before terminal state; not retried automatically")


def render_review(review: dict, run_id: str) -> str:
    lines = [f"# Review: {run_id}", "", f"Verdict: **{review.get('verdict')}**", "",
             "| Dimension | Score (0-2) |", "|---|---|"]
    for key, value in (review.get("scores") or {}).items():
        lines.append(f"| {key} | {value} |")
    lines += ["", "## Findings", ""]
    for finding in review.get("findings") or []:
        if isinstance(finding, dict):
            lines.append(f"- **{finding.get('severity')}** `{finding.get('location')}`: {finding.get('issue')} "
                         f"(evidence: {finding.get('evidence')})")
    lines += ["", "## Summary", "", str(review.get("summary", ""))]
    return "\n".join(lines) + "\n"
