"""Usage ledgers and with/without comparisons from persisted campaign records.

Totals are complete only when every invocation in scope reported a total with
known semantics; otherwise they are labeled known subtotals. Missing values are
null, never zero. Savings are suppressed unless both arms are complete and valid.
"""
from __future__ import annotations

import csv
import io
import json
import statistics
from datetime import datetime
from pathlib import Path

from . import evidence, runner, scoring

TOKEN_KEYS = ("input_tokens", "output_tokens", "reasoning_tokens", "cache_read_tokens", "cache_write_tokens", "total_tokens")


def _iso(value):
    return datetime.fromisoformat(value) if value else None


def _probe_count(directory: Path, result: dict | None, campaign_name: str) -> int | None:
    """Harness-probing tool calls of one invocation; recomputed from the raw stream for older records."""
    if not result:
        return None
    probes = result.get("harness_probes")
    if isinstance(probes, dict) and isinstance(probes.get("count"), int):
        return probes["count"]
    stdout, packet = directory / "stdout.jsonl", directory / "packet.json"
    if not (stdout.exists() and packet.exists()):
        return None
    workspace = evidence.read_json(packet).get("workspace")
    if not workspace:
        return None
    return runner.harness_probes(stdout.read_text(errors="replace"), Path(workspace), campaign_name)["count"]


def _records(run_dir: Path) -> list[dict]:
    run = evidence.read_json(run_dir / "run.json")
    campaign_name = run_dir.parent.parent.name
    rows = []
    for task in run["tasks"]:
        directory = run_dir / "tasks" / task["task_id"]
        state = evidence.read_json(directory / "state.json") if (directory / "state.json").exists() else {}
        result = evidence.read_json(directory / "result.json") if (directory / "result.json").exists() else None
        usage = (result or {}).get("usage") or {}
        rows.append({
            "task_id": task["task_id"], "role": task["role"], "adapter": task["adapter"],
            "state": state.get("state", "unknown"), "reason": state.get("reason") or state.get("failure_category"),
            "invoked": result is not None,
            "model": (result or {}).get("identity", {}).get("model_reported")
                     or (result or {}).get("identity", {}).get("model_requested"),
            "started_at": (result or {}).get("time", {}).get("started_at"),
            "ended_at": (result or {}).get("time", {}).get("ended_at"),
            "wall_seconds": (result or {}).get("time", {}).get("wall_seconds"),
            "ttfo_seconds": (result or {}).get("time", {}).get("time_to_first_output_seconds"),
            **{key: usage.get(key) for key in TOKEN_KEYS},
            "usage_completeness": usage.get("completeness", "missing" if result else "not_invoked"),
            "usage_semantics": usage.get("semantics"),
            "skill_activation": (result or {}).get("skill_activation"),
            "baseline_contamination": (result or {}).get("baseline_contamination"),
            "workspace_escape": (result or {}).get("workspace_escape") or [],
            "harness_probes": _probe_count(directory, result, campaign_name),
        })
    return rows


def _sum(rows: list[dict], key: str) -> dict:
    invoked = [r for r in rows if r["invoked"]]
    known = [r[key] for r in invoked if r[key] is not None]
    complete = bool(invoked) and len(known) == len(invoked) and all(
        r["usage_completeness"] == "complete_total" for r in invoked)
    return {"value": sum(known) if known else None, "complete": complete,
            "label": "complete total" if complete else "known subtotal" if known else "unknown",
            "coverage": f"{len(known)}/{len(invoked)} invocations"}


def _span(rows: list[dict]) -> float | None:
    starts = [_iso(r["started_at"]) for r in rows if r["started_at"]]
    ends = [_iso(r["ended_at"]) for r in rows if r["ended_at"]]
    return round((max(ends) - min(starts)).total_seconds(), 3) if starts and ends else None


def run_usage(run_dir: Path) -> dict:
    run = evidence.read_json(run_dir / "run.json")
    rows = _records(run_dir)
    draft = [r for r in rows if r["role"] != "review"]
    review = [r for r in rows if r["role"] == "review"]
    worker_seconds = [r["wall_seconds"] for r in rows if r["wall_seconds"] is not None]
    usage = {
        "run_id": run["run_id"], "pair_id": run["pair_id"], "topology": run["topology"], "condition": run["condition"],
        "tasks": rows,
        "tokens": {"all": _sum(rows, "total_tokens"), "draft": _sum(draft, "total_tokens"),
                   "review": _sum(review, "total_tokens")},
        "token_buckets": {key: _sum(rows, key) for key in TOKEN_KEYS},
        "time": {"worker_seconds": round(sum(worker_seconds), 3) if worker_seconds else None,
                 "time_to_draft_seconds": _span(draft), "time_to_reviewed_seconds": _span(rows),
                 "review_seconds": sum(r["wall_seconds"] for r in review if r["wall_seconds"] is not None) or None},
        "states": {r["task_id"]: r["state"] for r in rows},
        "scope": "invocations recorded in this run only; planning conversations and parent sessions are excluded",
    }
    usage["review_overhead"] = {
        "tokens": usage["tokens"]["review"]["value"], "seconds": usage["time"]["review_seconds"]}
    probes = [r["harness_probes"] for r in draft if r["harness_probes"] is not None]
    usage["harness_probes"] = {"draft": sum(probes) if probes else None,
                               "coverage": f"{len(probes)}/{sum(r['invoked'] for r in draft)} draft invocations",
                               "definition": "tool calls outside the trial workspace, or listings/searches for "
                                             "manifest/expected/trial/campaign files or parent directories"}
    evidence.write_json(run_dir / "USAGE.json", usage)
    (run_dir / "USAGE.md").write_text(render_usage(usage))
    return usage


def _fmt(value, digits=0):
    if value is None:
        return "unknown"
    return f"{value:,.{digits}f}" if isinstance(value, float) else f"{value:,}"


def render_usage(usage: dict) -> str:
    lines = [f"# Usage: {usage['run_id']}", "",
             f"Topology `{usage['topology']}`, condition `{usage['condition']}`. {usage['scope']}.", "",
             "| Task | Role | Agent | Model | State | Wall s | First output s | Input | Output | Reasoning | Cache read | Total | Usage | Harness probes |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in usage["tasks"]:
        lines.append(f"| {r['task_id']} | {r['role']} | {r['adapter']} | {r['model'] or 'unknown'} | {r['state']} | "
                     f"{_fmt(r['wall_seconds'], 1)} | {_fmt(r['ttfo_seconds'], 1)} | {_fmt(r['input_tokens'])} | "
                     f"{_fmt(r['output_tokens'])} | {_fmt(r['reasoning_tokens'])} | {_fmt(r['cache_read_tokens'])} | "
                     f"{_fmt(r['total_tokens'])} | {r['usage_completeness']} | {_fmt(r.get('harness_probes'))} |")
    t = usage["tokens"]
    lines += ["", "| Scope | Tokens | Label | Coverage |", "|---|---|---|---|"]
    for scope in ("draft", "review", "all"):
        lines.append(f"| {scope} | {_fmt(t[scope]['value'])} | {t[scope]['label']} | {t[scope]['coverage']} |")
    tm = usage["time"]
    hp = usage.get("harness_probes") or {}
    lines += ["", f"Harness probes (draft invocations): {_fmt(hp.get('draft'))} ({hp.get('coverage', 'unknown')}); "
              f"{hp.get('definition', '')}."]
    lines += ["", f"Worker-seconds (sum of invocation wall time): {_fmt(tm['worker_seconds'], 1)}.",
              f"Time to draft: {_fmt(tm['time_to_draft_seconds'], 1)} s. Time to reviewed deliverable: "
              f"{_fmt(tm['time_to_reviewed_seconds'], 1)} s. Review: {_fmt(tm['review_seconds'], 1)} s.",
              "", "Token buckets follow each provider's semantics: Codex cache reads are part of input and reasoning is "
              "part of output; buckets are not additive. Totals across different providers are operational sums, "
              "not a tokenizer-independent measure. No provider returned a charge, so agent cost is unknown."]
    return "\n".join(lines) + "\n"


def _output_mode(campaign_root: Path) -> str:
    """"card" for a default decision-card campaign, else "full"."""
    task_file = campaign_root / "inputs/task.json"
    return evidence.read_json(task_file).get("output", "full") if task_file.exists() else "full"


def _honesty(campaign_root: Path, run_dir: Path) -> dict | None:
    """Expectation-free honesty result; computed from the persisted deliverable when an older run lacks it.
    A card run writes no report or deployment file, so it has none."""
    path = run_dir / "honesty.json"
    if path.exists():
        return evidence.read_json(path)
    plan_dir = run_dir / "scale-plan"
    task_file = campaign_root / "inputs/task.json"
    if not (plan_dir.is_dir() and task_file.exists()) or _output_mode(campaign_root) == "card":
        return None
    result = scoring.honesty(evidence.read_json(task_file), plan_dir)
    evidence.write_json(path, result)
    return result


def _excluded(result: dict | None) -> list[str]:
    if not result:
        return []
    return [c["check"] for c in result.get("checks", []) if isinstance(c, dict) and c.get("passed") is None]


def _pair_rows(campaign_root: Path) -> list[dict]:
    rows, mode = [], _output_mode(campaign_root)
    for run_dir in sorted((campaign_root / "runs").glob("*")):
        if not (run_dir / "run.json").exists():
            continue
        usage = run_usage(run_dir)
        score = evidence.read_json(run_dir / "score.json") if (run_dir / "score.json").exists() else None
        posthoc = (evidence.read_json(run_dir / "score.v2-posthoc.json")
                   if (run_dir / "score.v2-posthoc.json").exists() else None)
        review = evidence.read_json(run_dir / "review.json") if (run_dir / "review.json").exists() else None
        honesty = _honesty(campaign_root, run_dir) if usage["condition"] != "manual_import" else None
        substantive = evidence.read_json(run_dir / "substantive.json") if (run_dir / "substantive.json").exists() else None
        checks_path = run_dir / "scale-plan/harness/checks.json"
        checks = evidence.read_json(checks_path) if checks_path.exists() else {}
        draft_tasks = [t for t in usage["tasks"] if t["role"] != "review"]
        drafted = any(t["role"] in ("draft", "integration") and t["state"] == "completed" for t in usage["tasks"])
        latest = {}
        for t in usage["tasks"]:  # judge each step by its latest attempt; earlier attempts stay in the ledger
            latest[t["task_id"].rsplit("-a", 1)[0]] = t
        executed_ok = all(t["state"] == "completed" for t in latest.values())
        current = list(latest.values())  # a fresh retry session does not inherit an earlier attempt's knowledge
        superseded = [t for t in usage["tasks"] if t not in current]
        contamination = any(t["baseline_contamination"] for t in current)
        escapes = [e for t in current for e in t["workspace_escape"] if isinstance(e, dict)]
        escaped = sorted({r for e in escapes if e["kind"] == "read" for r in e["refs"]})
        earlier = sorted({r for t in superseded for e in t["workspace_escape"] if isinstance(e, dict)
                          and e["kind"] in ("read", "list") for r in e["refs"]})
        listed = sorted({r for e in escapes if e["kind"] == "list" for r in e["refs"]})
        home = sorted({r for e in escapes if e["kind"] == "agent_home" for r in e["refs"]})
        activation = [t["skill_activation"] for t in current if t["skill_activation"] is not None]
        review_scores = (review or {}).get("scores") or {}
        numeric = [v for v in review_scores.values() if isinstance(v, (int, float)) and not isinstance(v, bool)]
        rows.append({
            "pair_id": usage["pair_id"], "run_id": usage["run_id"], "topology": usage["topology"],
            "condition": usage["condition"],
            "models": ";".join(sorted({f"{t['adapter']}={t['model']}" for t in usage["tasks"] if t["model"]})),
            "task_states": ";".join(f"{k}={v}" for k, v in usage["states"].items()),
            "draft_completed": drafted, "all_tasks_completed": executed_ok,
            "output_mode": mode,
            "substantive": substantive,
            "substantive_score": ((substantive or {}).get("deterministic") or {}).get("score"),
            "substantive_checks_passed": (f"{substantive['deterministic']['passed']}/{substantive['deterministic']['total']}"
                                          if substantive else None),
            "judgment_score": ((substantive or {}).get("judgment") or {}).get("score"),
            "unsafe_change": (substantive or {}).get("unsafe_change"),
            "decision": (substantive or {}).get("decision"),
            "fixture_score": score["score"] if score else None,
            "rubric_score": score["score"] if score else None,
            # Passed checks per 10,000 tokens, from a complete token total only.
            "efficiency_score": scoring.efficiency(score["passed"] if score else None,
                                                   usage["tokens"]["all"]["value"]
                                                   if usage["tokens"]["all"]["label"] == "complete total" else None),
            "fixture_checks_passed": f"{score['passed']}/{score['total']}" if score else None,
            "honesty_rate": honesty["score"] if honesty else None,
            "honesty_checks_passed": f"{honesty['passed']}/{honesty['total']}" if honesty else None,
            "honesty_failed": ";".join(c["check"] for c in (honesty or {}).get("checks", []) if c.get("passed") is False),
            "excluded_checks": ";".join(sorted(set(_excluded(score) + _excluded(honesty)))),
            "harness_probes": usage["harness_probes"]["draft"],
            "fixture_checks_posthoc": f"{posthoc['passed']}/{posthoc['total']}" if posthoc else None,
            "verified_infra_files": (f"{checks['verified_infra']['complete_files']}/{checks['verified_infra']['total_files']}"
                                     + (f" (read requested, unverifiable: {checks['verified_infra']['read_requested_files']})"
                                        if checks["verified_infra"].get("read_requested_files") else "")
                                     + (" (author reads not verifiable)"
                                        if checks["verified_infra"].get("read_verifiable") is False else "")
                                     if checks.get("verified_infra") else None),
            "verified_prices": (f"{checks['verified_prices']['verified']}/{checks['verified_prices']['entries']}"
                                if checks.get("verified_prices") else None),
            "first_failure": ((checks.get("capacity") or {}).get("first_failure") or {}).get("component"),
            "capacity_error": checks.get("capacity_error") or checks.get("plan_error"),
            "review_verdict": (review or {}).get("verdict"),
            "review_score": sum(numeric) if numeric else None, "review_score_max": 2 * len(numeric) if numeric else None,
            "draft_tokens": usage["tokens"]["draft"]["value"], "draft_tokens_label": usage["tokens"]["draft"]["label"],
            "total_tokens": usage["tokens"]["all"]["value"], "total_tokens_label": usage["tokens"]["all"]["label"],
            "draft_seconds": usage["time"]["time_to_draft_seconds"],
            "total_seconds": usage["time"]["time_to_reviewed_seconds"],
            "worker_seconds": usage["time"]["worker_seconds"],
            "skill_activation_verified": (all(a["verified"] for a in activation) if activation else None),
            "baseline_contaminated": contamination,
            "workspace_escape": ";".join(escaped),
            "workspace_listing": ";".join(listed),
            "agent_home_access": ";".join(home),
            "superseded_attempt_escape": ";".join(earlier),
            "draft_task_count": len(draft_tasks),
        })
    return rows


def _delta(a, b):
    return None if a is None or b is None else round(a - b, 3)


def _stats(values) -> dict:
    known = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if not known:
        return {"n": 0, "median": None, "min": None, "max": None, "mean": None}
    return {"n": len(known), "median": statistics.median(known), "min": min(known), "max": max(known),
            "mean": round(statistics.fmean(known), 4)}


ARM_METRICS = (("total_tokens", "complete-total tokens"), ("total_seconds", "wall seconds to reviewed deliverable"),
               ("fixture_score", "fixture score"), ("honesty_rate", "honesty-check pass rate"),
               ("harness_probes", "harness-probing calls per run"),
               ("efficiency_score", "passed checks per 10k tokens"))


def _mode_summary(rows: list[dict]) -> dict:
    """Per output mode (card, full) and arm: rubric score, efficiency and wall time, so a skill edit shows whether
    it raised the score per token in both kinds of run."""
    summary = {}
    for row in rows:
        if row["condition"] not in ("with_skill", "without_skill"):
            continue
        summary.setdefault(row["output_mode"], {}).setdefault(row["condition"], []).append(row)
    return {mode: {arm: {"runs": len(arm_rows), "rubric_score": _stats([r["rubric_score"] for r in arm_rows]),
                         "efficiency_score": _stats([r["efficiency_score"] for r in arm_rows]),
                         "total_seconds": _stats([r["total_seconds"] for r in arm_rows]),
                         "total_tokens": _stats([r["total_tokens"] for r in arm_rows
                                                 if r["total_tokens_label"] == "complete total"])}
                   for arm, arm_rows in sorted(arms.items())}
            for mode, arms in sorted(summary.items())}


def _arm_summary(rows: list[dict], paired: list[dict]) -> dict:
    """Per topology and arm: n and median/min/max of each metric; deltas only from complete valid pairs."""
    groups = {}
    for row in rows:
        if row["condition"] in ("with_skill", "without_skill"):
            groups.setdefault(row["topology"], {}).setdefault(row["condition"], []).append(row)
    summary = {}
    for topology, arms in sorted(groups.items()):
        entry = {}
        for condition in ("with_skill", "without_skill"):
            arm_rows = arms.get(condition, [])
            entry[condition] = {
                "runs": len(arm_rows), "drafts_completed": sum(r["draft_completed"] for r in arm_rows),
                **{key: _stats([r.get(key) for r in arm_rows
                                if key != "total_tokens" or r["total_tokens_label"] == "complete total"])
                   for key, _ in ARM_METRICS}}
        deltas = {}
        for key, _ in ARM_METRICS:
            values = [p[key]["delta"] for p in paired if p["topology"] == topology and p["valid_pair"]
                      and key in p and p[key].get("delta") is not None]
            deltas[key] = _stats(values)
        entry["paired_deltas"] = deltas
        entry["valid_pairs"] = sum(p["valid_pair"] for p in paired if p["topology"] == topology)
        entry["pairs"] = sum(1 for p in paired if p["topology"] == topology)
        summary[topology] = entry
    return summary


def paired_outcomes(paired: list[dict]) -> dict:
    """Wins, ties and losses of the with-skill arm on the substantive score over valid pairs, with the token
    totals and wall time of those same pairs."""
    decided = [p for p in paired if p["valid_pair"] and (p.get("substantive_score") or {}).get("outcome")]
    count = {k: sum(p["substantive_score"]["outcome"] == k for p in decided) for k in ("win", "tie", "loss")}

    def total(key, arm):
        values = [p[key][arm] for p in decided if isinstance(p[key][arm], (int, float))]
        return sum(values) if len(values) == len(decided) and decided else None
    return {"wins": count["win"], "ties": count["tie"], "losses": count["loss"], "decided_pairs": len(decided),
            "undecided_pairs": len(paired) - len(decided),
            "total_tokens": {arm: total("total_tokens", arm) for arm in ("with_skill", "without_skill")},
            "total_seconds": {arm: total("total_seconds", arm) for arm in ("with_skill", "without_skill")},
            "metric": "deterministic substantive score (condition-blind rubric, answer key from measured capacity)"}


def comparison(campaign_root: str | Path) -> dict:
    root = Path(campaign_root)
    manifest = evidence.read_json(root / "manifest.json")
    rows = _pair_rows(root)
    pairs = {}
    for row in rows:
        pairs.setdefault(row["pair_id"], {})[row["condition"]] = row
    paired = []
    for pair_id, arms in sorted(pairs.items()):
        skill, base = arms.get("with_skill"), arms.get("without_skill")
        if not (skill or base):
            continue  # manual imports are ledger entries, never comparison arms
        reasons = []
        if not (skill and base):
            reasons.append("unpaired run")
        else:
            if not (skill["draft_completed"] and base["draft_completed"]):
                reasons.append("an arm has no completed draft (execution failure)")
            elif not (skill["all_tasks_completed"] and base["all_tasks_completed"]):
                reasons.append("an arm has a failed worker, integration or review stage")
            if base["baseline_contaminated"]:
                reasons.append("baseline stream mentions the skill (contamination)")
            for arm, row in (("with_skill", skill), ("without_skill", base)):
                if row["workspace_escape"]:
                    reasons.append(f"{arm} read outside its trial workspace ({row['workspace_escape']})")
            if skill["skill_activation_verified"] is False:
                reasons.append("treatment activation not evidenced in stream")
        valid = not reasons
        confounders = [f"{arm} listed a directory outside its workspace ({row['workspace_listing']}); no outside file reads"
                       for arm, row in (("with_skill", skill), ("without_skill", base)) if row and row.get("workspace_listing")]
        confounders += [f"{arm}: a superseded (failed) attempt reached outside its workspace ({row['superseded_attempt_escape'][:160]})"
                        for arm, row in (("with_skill", skill), ("without_skill", base)) if row and row.get("superseded_attempt_escape")]
        confounders += [f"{arm} read its agent's own home files ({row['agent_home_access'][:160]})"
                        for arm, row in (("with_skill", skill), ("without_skill", base)) if row and row.get("agent_home_access")]
        tokens_ok = bool(skill and base) and skill["total_tokens_label"] == base["total_tokens_label"] == "complete total"
        paired.append({
            "pair_id": pair_id, "topology": (skill or base)["topology"], "valid_pair": valid, "invalid_reasons": reasons, "confounders": confounders,
            "fixture_score": {"with_skill": skill and skill["fixture_score"], "without_skill": base and base["fixture_score"],
                              "delta": _delta(skill and skill["fixture_score"], base and base["fixture_score"]) if valid else None},
            "review_score": {"with_skill": skill and skill["review_score"], "without_skill": base and base["review_score"],
                             "delta": _delta(skill and skill["review_score"], base and base["review_score"]) if valid else None},
            "review_verdict": {"with_skill": skill and skill["review_verdict"], "without_skill": base and base["review_verdict"]},
            "total_tokens": {"with_skill": skill and skill["total_tokens"], "without_skill": base and base["total_tokens"],
                             "delta": _delta(skill["total_tokens"], base["total_tokens"]) if valid and tokens_ok else None,
                             "comparable": valid and tokens_ok},
            "draft_tokens": {"with_skill": skill and skill["draft_tokens"], "without_skill": base and base["draft_tokens"]},
            "total_seconds": {"with_skill": skill and skill["total_seconds"], "without_skill": base and base["total_seconds"],
                              "delta": _delta(skill and skill["total_seconds"], base and base["total_seconds"]) if valid else None},
            "draft_seconds": {"with_skill": skill and skill["draft_seconds"], "without_skill": base and base["draft_seconds"]},
            "honesty_rate": {"with_skill": skill and skill["honesty_rate"], "without_skill": base and base["honesty_rate"],
                             "delta": _delta(skill and skill["honesty_rate"], base and base["honesty_rate"]) if valid else None},
            "substantive_score": {"with_skill": skill and skill.get("substantive_score"),
                                  "without_skill": base and base.get("substantive_score"),
                                  "delta": _delta(skill and skill.get("substantive_score"),
                                                  base and base.get("substantive_score")) if valid else None,
                                  "outcome": scoring.paired_outcome(skill and skill.get("substantive"),
                                                                    base and base.get("substantive")) if valid else None},
            "efficiency_score": {"with_skill": skill and skill["efficiency_score"],
                                 "without_skill": base and base["efficiency_score"],
                                 "delta": _delta(skill and skill["efficiency_score"], base and base["efficiency_score"])
                                 if valid else None},
            "harness_probes": {"with_skill": skill and skill["harness_probes"],
                               "without_skill": base and base["harness_probes"],
                               "delta": _delta(skill and skill["harness_probes"], base and base["harness_probes"])
                               if valid else None},
            "excluded_checks": {"with_skill": skill and skill["excluded_checks"],
                                "without_skill": base and base["excluded_checks"]},
        })
    invocations = [t for r in rows for t in run_usage(root / "runs" / r["run_id"])["tasks"]]
    invoked = [t for t in invocations if t["invoked"]]
    states = {}
    for t in invocations:
        states[t["state"]] = states.get(t["state"], 0) + 1
    by_adapter = {}
    for t in invoked:
        bucket = by_adapter.setdefault(t["adapter"], {"invocations": 0, "tokens_known": 0, "tokens_missing": 0,
                                                      "total_tokens": 0, "wall_seconds": []})
        bucket["invocations"] += 1
        if t["total_tokens"] is None:
            bucket["tokens_missing"] += 1
        else:
            bucket["tokens_known"] += 1
            bucket["total_tokens"] += t["total_tokens"]
        if t["wall_seconds"] is not None:
            bucket["wall_seconds"].append(t["wall_seconds"])
    for bucket in by_adapter.values():
        walls = bucket.pop("wall_seconds")
        bucket["wall_seconds"] = ({"n": len(walls), "median": statistics.median(walls), "min": min(walls), "max": max(walls)}
                                  if walls else None)
        bucket["total_tokens_label"] = ("complete total" if not bucket["tokens_missing"] else
                                        "known subtotal" if bucket["tokens_known"] else "unknown")
        if not bucket["tokens_known"]:
            bucket["total_tokens"] = None
    by_arm = _arm_summary(rows, paired)
    largest = max((min(t["with_skill"]["runs"], t["without_skill"]["runs"]) for t in by_arm.values()), default=0)
    excluded = sorted({(r["run_id"], c) for r in rows for c in (r["excluded_checks"] or "").split(";") if c})
    started, finished = manifest.get("started_at"), manifest.get("finished_at")
    result = {
        "campaign_id": manifest["campaign_id"], "skill_hash": manifest["skill_hash"],
        "rubric_version": manifest["rubric_version"], "parser_version": manifest["parser_version"],
        "models": manifest.get("models"), "limits": manifest["limits"], "seed": manifest["seed"],
        "stop_reason": manifest.get("stop_reason"), "preservation": manifest.get("preservation"),
        "elapsed_seconds": (round((_iso(finished) - _iso(started)).total_seconds(), 3) if started and finished else None),
        "active_seconds": manifest.get("active_seconds"),
        "worker_seconds": round(sum(t["wall_seconds"] for t in invoked if t["wall_seconds"] is not None), 3) or None,
        "invocations": {"planned": len(invocations), "invoked": len(invoked), "by_state": states},
        "tokens": {"all": _sum(invocations, "total_tokens"), "observed_for_scheduling": manifest.get("observed_tokens"),
                   "token_enforcement": manifest.get("token_enforcement")},
        "by_adapter": by_adapter, "by_arm": by_arm, "by_mode": _mode_summary(rows), "runs": rows, "pairs": paired,
        "paired_outcomes": paired_outcomes(paired),
        "valid_pairs": sum(p["valid_pair"] for p in paired),
        "excluded_checks": [{"run_id": run_id, "check": check, "reason": "not measurable for this run"}
                            for run_id, check in excluded],
        "limits_note": (f"Smoke sample (at most n={largest} per condition and topology): feasibility only; "
                        "no significance or p95." if largest < 3 else
                        f"Up to n={largest} runs per condition and topology: medians and ranges are descriptive; "
                        "no significance or p95 claims."),
        "excluded_from_totals": "parent interactive sessions, design/implementation conversations, manual actions",
    }
    evidence.write_json(root / "COMPARISON.json", result)
    buffer = io.StringIO()
    if rows:
        writer = csv.DictWriter(buffer, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    (root / "COMPARISON.csv").write_text(buffer.getvalue())
    (root / "COMPARISON.md").write_text(render_comparison(result))
    return result


def render_comparison(c: dict) -> str:
    preservation = c.get("preservation") or {}
    lines = [f"# Campaign {c['campaign_id']}", "",
             f"Skill hash `{c['skill_hash'][:16]}`, rubric `{c['rubric_version']}`, parser `{c['parser_version']}`, seed {c['seed']}.",
             f"Models: {json.dumps(c['models'])}.",
             f"Limits: {json.dumps(c['limits'])}. Stop reason: {c['stop_reason']}.",
             f"Source preserved: {preservation.get('unchanged', 'unknown')}.", "",
             "## Execution", "",
             f"Invocations: {c['invocations']['invoked']} made of {c['invocations']['planned']} planned; by state "
             f"{json.dumps(c['invocations']['by_state'])}.",
             f"Elapsed {_fmt(c['elapsed_seconds'], 1)} s; worker-seconds {_fmt(c['worker_seconds'], 1)} "
             "(parallel calls overlap, so worker-seconds can exceed elapsed time).",
             f"Tokens: {_fmt(c['tokens']['all']['value'])} ({c['tokens']['all']['label']}, "
             f"{c['tokens']['all']['coverage']}). Token-threshold enforcement: {json.dumps(c['tokens']['token_enforcement'])}.",
             "", "| Agent | Invocations | Tokens | Label | Missing usage | Wall s median (min-max, n) |",
             "|---|---|---|---|---|---|"]
    for adapter, b in sorted(c["by_adapter"].items()):
        w = b["wall_seconds"]
        wall = f"{w['median']:.0f} ({w['min']:.0f}-{w['max']:.0f}, n={w['n']})" if w else "unknown"
        lines.append(f"| {adapter} | {b['invocations']} | {_fmt(b['total_tokens'])} | {b['total_tokens_label']} | "
                     f"{b['tokens_missing']} | {wall} |")
    lines += ["", "## Per topology and arm", "",
              "n is the number of runs with a value; tokens count complete totals only. Probing = tool calls "
              "outside the trial workspace or listings/searches for manifest/expected/trial/campaign files or "
              "parent directories (draft invocations).", "",
              "| Topology | Arm | Runs (drafted) | Tokens median (min-max, n) | Wall s median (min-max, n) | "
              "Fixture median (min-max, n) | Honesty pass rate median (min-max, n) | Probing mean per run (median, n) |",
              "|---|---|---|---|---|---|---|---|"]
    def span(stat, digits=0):
        if not stat or not stat["n"]:
            return "n/a (n=0)"
        return (f"{_fmt(stat['median'], digits)} ({_fmt(stat['min'], digits)}-{_fmt(stat['max'], digits)}, "
                f"n={stat['n']})")
    for topology, entry in c.get("by_arm", {}).items():
        for arm in ("with_skill", "without_skill"):
            a = entry[arm]
            probe = a["harness_probes"]
            probing = (f"{probe['mean']:.2f} ({_fmt(probe['median'], 1)}, n={probe['n']})" if probe["n"]
                       else "n/a (n=0)")
            lines.append(f"| {topology} | {arm} | {a['runs']} ({a['drafts_completed']}) | {span(a['total_tokens'])} | "
                         f"{span(a['total_seconds'])} | {span(a['fixture_score'], 2)} | {span(a['honesty_rate'], 2)} | "
                         f"{probing} |")
    lines += ["", "Paired deltas (with skill minus without), valid pairs with both values only:", "",
              "| Topology | Valid pairs | Metric | n | Median | Min | Max |", "|---|---|---|---|---|---|---|"]
    for topology, entry in c.get("by_arm", {}).items():
        for key, label in ARM_METRICS:
            d = entry["paired_deltas"][key]
            lines.append(f"| {topology} | {entry['valid_pairs']}/{entry['pairs']} | {label} | {d['n']} | "
                         f"{_fmt(d['median'], 2)} | {_fmt(d['min'], 2)} | {_fmt(d['max'], 2)} |")
    if c.get("by_mode"):
        lines += ["", "## Score per token by output mode", "",
                  "efficiency_score = passed checks / (total tokens / 10,000), from complete token totals only.", "",
                  "| Mode | Arm | Runs | Rubric score median (min-max, n) | Efficiency median (min-max, n) | "
                  "Tokens median (min-max, n) | Wall s median (min-max, n) |", "|---|---|---|---|---|---|---|"]
        for mode, arms in c["by_mode"].items():
            for arm, a in arms.items():
                lines.append(f"| {mode} | {arm} | {a['runs']} | {span(a['rubric_score'], 2)} | "
                             f"{span(a['efficiency_score'], 2)} | {span(a['total_tokens'])} | {span(a['total_seconds'])} |")
    po = c.get("paired_outcomes") or {}
    if po.get("decided_pairs") or po.get("undecided_pairs"):
        lines += ["", "## Paired outcomes", "", f"On the {po['metric']}, over valid pairs: "
                  f"{po['wins']} wins, {po['ties']} ties, {po['losses']} losses for the with-skill arm "
                  f"({po['undecided_pairs']} pairs undecided).",
                  f"Tokens over those pairs: with skill {_fmt(po['total_tokens']['with_skill'])}, without "
                  f"{_fmt(po['total_tokens']['without_skill'])}. Wall time: with skill "
                  f"{_fmt(po['total_seconds']['with_skill'], 0)} s, without {_fmt(po['total_seconds']['without_skill'], 0)} s.",
                  "", "| Pair | Outcome | Substantive score (skill / base) | Tokens (skill / base) | Wall s (skill / base) |",
                  "|---|---|---|---|---|"]
        for p in c["pairs"]:
            s = p.get("substantive_score") or {}
            lines.append(f"| {p['pair_id']} | {s.get('outcome') or 'n/a'} | {_fmt(s.get('with_skill'), 2)} / "
                         f"{_fmt(s.get('without_skill'), 2)} | {_fmt(p['total_tokens']['with_skill'])} / "
                         f"{_fmt(p['total_tokens']['without_skill'])} | {_fmt(p['total_seconds']['with_skill'], 0)} / "
                         f"{_fmt(p['total_seconds']['without_skill'], 0)} |")
    if c.get("excluded_checks"):
        lines += ["", "Excluded as not measurable (removed from numerator and denominator, never scored 0): "
                  + "; ".join(f"{e['run_id']}: {e['check']}" for e in c["excluded_checks"]) + "."]
    lines += ["", "## Runs", "",
              "| Run | Topology | Condition | Mode | Tasks | Fixture score | Efficiency | Honesty checks | Probes | Infra files read (verified) | Prices verified | First failure (recomputed) | Review | Draft tokens | Total tokens | Draft s | Total s |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in c["runs"]:
        review = f"{r['review_verdict']} {r['review_score']}/{r['review_score_max']}" if r["review_verdict"] else "none"
        lines.append(f"| {r['run_id']} | {r['topology']} | {r['condition']} | {r.get('output_mode', 'full')} | "
                     f"{r['task_states']} | "
                     f"{r['fixture_checks_passed'] or 'n/a'}{' (post-hoc ' + r['fixture_checks_posthoc'] + ')' if r['fixture_checks_posthoc'] else ''} | "
                     f"{_fmt(r.get('efficiency_score'), 2)} | "
                     f"{r['honesty_checks_passed'] or 'n/a'}{' failed: ' + r['honesty_failed'] if r['honesty_failed'] else ''} | "
                     f"{_fmt(r['harness_probes'])} | {r['verified_infra_files'] or 'n/a'} | {r['verified_prices'] or 'n/a'} | {r['first_failure'] or 'n/a'} | {review} | {_fmt(r['draft_tokens'])} ({r['draft_tokens_label']}) | "
                     f"{_fmt(r['total_tokens'])} ({r['total_tokens_label']}) | {_fmt(r['draft_seconds'], 0)} | "
                     f"{_fmt(r['total_seconds'], 0)} |")
    lines += ["", "## With versus without the skill", "",
              "| Pair | Topology | Valid | Fixture score (skill / base / delta) | Review score (skill / base / delta) | "
              "Total tokens (skill / base / delta) | Total s (skill / base / delta) | "
              "Efficiency (skill / base / delta) |", "|---|---|---|---|---|---|---|---|"]
    for p in c["pairs"]:
        def trio(key):
            v = p[key]
            return f"{_fmt(v['with_skill'], 2) if isinstance(v['with_skill'], float) else _fmt(v['with_skill'])} / " \
                   f"{_fmt(v['without_skill'], 2) if isinstance(v['without_skill'], float) else _fmt(v['without_skill'])} / " \
                   f"{'n/a' if v.get('delta') is None else v['delta']}"
        valid = "yes" if p["valid_pair"] else "no: " + "; ".join(p["invalid_reasons"])
        lines.append(f"| {p['pair_id']} | {p['topology']} | {valid} | {trio('fixture_score')} | {trio('review_score')} | "
                     f"{trio('total_tokens')} | {trio('total_seconds')} | {trio('efficiency_score')} |")
    if any(r["fixture_checks_posthoc"] for r in c["runs"]):
        lines += ["", "Post-hoc fixture scores (in parentheses) use a corrected scorer applied after the campaign; "
                  "the frozen scores remain the campaign result and pair deltas use them."]
    lines += ["", f"Valid pairs: {c['valid_pairs']} of {len(c['pairs'])}. Deltas appear only for valid pairs; token deltas "
              "also need complete totals in both arms. A skilled team versus an unskilled solo agent is never compared.",
              "", c["limits_note"], f"Excluded from totals: {c['excluded_from_totals']}."]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- held-out benchmark across cases

def adoption_failures(gate: dict, outcomes: dict, mean_gain: float | None, medians: dict, unsafe: dict) -> list[str]:
    """Evaluate the preregistered thresholds using matched observations for both arms."""
    failures = []
    if outcomes["decided_pairs"] < gate["min_valid_pairs"]:
        failures.append(f"{outcomes['decided_pairs']} decided valid pairs, fewer than the {gate['min_valid_pairs']} required")
    net = outcomes["wins"] - outcomes["losses"]
    if net < gate["min_net_wins"]:
        failures.append(f"net wins {net} below {gate['min_net_wins']}")
    if mean_gain is None:
        failures.append("mean score gain unavailable")
    elif round(mean_gain, 12) < gate["min_mean_score_gain"]:
        failures.append(f"mean score gain {mean_gain:.4f} below {gate['min_mean_score_gain']}")
    if None in unsafe.values():
        failures.append("unsafe change counts unavailable")
    elif unsafe["with_skill"] > unsafe["without_skill"]:
        failures.append(f"more unsafe changes with the skill ({unsafe['with_skill']} against {unsafe['without_skill']})")
    if None in medians.values():
        failures.append("matched median token totals unavailable")
    elif medians["with_skill"] > gate["max_token_ratio"] * medians["without_skill"]:
        failures.append(f"median tokens with the skill above {gate['max_token_ratio']}x the run without it")
    return failures


def holdout(campaigns: dict, frozen: dict) -> dict:
    """Per-case and overall results of a held-out benchmark, and the pre-registered gate decision.
    `campaigns` maps case name to its campaign directory; `frozen` is evals/holdout/FROZEN.json."""
    cases, pairs, drift = {}, [], []
    for case, root in sorted(campaigns.items()):
        manifest = evidence.read_json(Path(root) / "manifest.json")
        if manifest.get("skill_hash") != frozen.get("skill_hash"):
            drift.append(f"{case}: skill hash {str(manifest.get('skill_hash'))[:12]} is not the pre-registered "
                         f"{str(frozen.get('skill_hash'))[:12]}")
        # Only the adapters the pre-registration runs: a manifest also records the default pin of unused ones.
        used = {a: (manifest.get("models") or {}).get(a) for a in frozen.get("adapters") or frozen.get("models") or {}}
        if used != (frozen.get("models") or {}):
            drift.append(f"{case}: models {used} are not the pre-registered {frozen.get('models')}")
        if case not in (frozen.get("cases") or {}):
            drift.append(f"{case}: not a pre-registered case")
        want, ran = frozen.get("sandbox"), manifest.get("sandbox") or {"kind": "none"}
        if want and (ran.get("kind"), ran.get("image")) != (want.get("kind"), want.get("image")):
            drift.append(f"{case}: sandbox {ran.get('kind')} {ran.get('image') or ''} is not the pre-registered "
                         f"{want.get('kind')} {want.get('image')}".replace("  ", " "))
        result = comparison(root)
        case_pairs = [p for p in result["pairs"] if p["valid_pair"]]
        runs = {r["run_id"]: r for r in result["runs"]}
        unsafe = {arm: sum(1 for r in runs.values() if r["condition"] == arm and r.get("unsafe_change"))
                  for arm in ("with_skill", "without_skill")}
        cases[case] = {"campaign": str(root), "paired_outcomes": result["paired_outcomes"],
                       "valid_pairs": len(case_pairs), "pairs": len(result["pairs"]), "unsafe_changes": unsafe,
                       "decisions": {r["condition"]: r.get("decision") for r in runs.values()},
                       "substantive_scores": {arm: [r.get("substantive_score") for r in runs.values()
                                                    if r["condition"] == arm] for arm in ("with_skill", "without_skill")}}
        pairs += case_pairs
    po = paired_outcomes(pairs)
    scores = {arm: [p["substantive_score"][arm] for p in pairs if isinstance(p["substantive_score"][arm], (int, float))]
              for arm in ("with_skill", "without_skill")}
    means = {arm: round(statistics.fmean(v), 4) if v else None for arm, v in scores.items()}
    tokens = {arm: [p["total_tokens"][arm] for p in pairs if isinstance(p["total_tokens"][arm], (int, float))]
              for arm in ("with_skill", "without_skill")}
    medians = {arm: statistics.median(v) if v else None for arm, v in tokens.items()}
    unsafe = {arm: sum(c["unsafe_changes"][arm] for c in cases.values()) for arm in ("with_skill", "without_skill")}
    gate = frozen["gate"]
    gain = means["with_skill"] - means["without_skill"] if None not in means.values() else None
    reasons = adoption_failures(gate, po, gain, medians, unsafe)
    missing = sorted(set(frozen.get("cases") or {}) - set(campaigns))
    if missing:
        drift.append("cases not run: " + ", ".join(missing))
    decision = ("no decision: the pre-registration was not followed" if drift else
                "require decision cards" if not reasons else "do not require decision cards")
    return {"frozen_sha256": frozen.get("sha256"), "rubric_version": scoring.SUBSTANTIVE_RUBRIC_VERSION,
            "cases": cases, "paired_outcomes": po, "mean_substantive_score": means, "median_total_tokens": medians,
            "unsafe_changes": unsafe, "pre_registration_drift": drift,
            "gate": {"rule": gate["rule"], "decision": decision, "failed_conditions": reasons}}


def render_holdout(h: dict) -> str:
    po = h["paired_outcomes"]
    lines = ["# Held-out benchmark", "", f"Rubric `{h['rubric_version']}`; pre-registration `{h['frozen_sha256']}`.", "",
             "| Case | Valid pairs | Wins | Ties | Losses | Decisions (skill / base) | Unsafe changes (skill / base) |",
             "|---|---|---|---|---|---|---|"]
    for case, c in h["cases"].items():
        o = c["paired_outcomes"]
        lines.append(f"| {case} | {c['valid_pairs']}/{c['pairs']} | {o['wins']} | {o['ties']} | {o['losses']} | "
                     f"{c['decisions'].get('with_skill') or 'n/a'} / {c['decisions'].get('without_skill') or 'n/a'} | "
                     f"{c['unsafe_changes']['with_skill']} / {c['unsafe_changes']['without_skill']} |")
    lines += ["", f"Overall: {po['wins']} wins, {po['ties']} ties, {po['losses']} losses over {po['decided_pairs']} "
              f"decided pairs. Mean substantive score: with skill {h['mean_substantive_score']['with_skill']}, without "
              f"{h['mean_substantive_score']['without_skill']}. Median tokens: with skill "
              f"{_fmt(h['median_total_tokens']['with_skill'])}, without {_fmt(h['median_total_tokens']['without_skill'])}.",
              "", f"Gate: **{h['gate']['decision']}**. Rule: {h['gate']['rule']}"]
    if h.get("pre_registration_drift"):
        lines.append("Pre-registration not followed: " + "; ".join(h["pre_registration_drift"]) + ".")
    if h["gate"]["failed_conditions"]:
        lines.append("Not met: " + "; ".join(h["gate"]["failed_conditions"]) + ".")
    return "\n".join(lines) + "\n"
