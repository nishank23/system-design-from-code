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

from . import evidence

TOKEN_KEYS = ("input_tokens", "output_tokens", "reasoning_tokens", "cache_read_tokens", "cache_write_tokens", "total_tokens")


def _iso(value):
    return datetime.fromisoformat(value) if value else None


def _records(run_dir: Path) -> list[dict]:
    run = evidence.read_json(run_dir / "run.json")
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
             "| Task | Role | Agent | Model | State | Wall s | First output s | Input | Output | Reasoning | Cache read | Total | Usage |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in usage["tasks"]:
        lines.append(f"| {r['task_id']} | {r['role']} | {r['adapter']} | {r['model'] or 'unknown'} | {r['state']} | "
                     f"{_fmt(r['wall_seconds'], 1)} | {_fmt(r['ttfo_seconds'], 1)} | {_fmt(r['input_tokens'])} | "
                     f"{_fmt(r['output_tokens'])} | {_fmt(r['reasoning_tokens'])} | {_fmt(r['cache_read_tokens'])} | "
                     f"{_fmt(r['total_tokens'])} | {r['usage_completeness']} |")
    t = usage["tokens"]
    lines += ["", "| Scope | Tokens | Label | Coverage |", "|---|---|---|---|"]
    for scope in ("draft", "review", "all"):
        lines.append(f"| {scope} | {_fmt(t[scope]['value'])} | {t[scope]['label']} | {t[scope]['coverage']} |")
    tm = usage["time"]
    lines += ["", f"Worker-seconds (sum of invocation wall time): {_fmt(tm['worker_seconds'], 1)}.",
              f"Time to draft: {_fmt(tm['time_to_draft_seconds'], 1)} s. Time to reviewed deliverable: "
              f"{_fmt(tm['time_to_reviewed_seconds'], 1)} s. Review: {_fmt(tm['review_seconds'], 1)} s.",
              "", "Token buckets follow each provider's semantics: Codex cache reads are part of input and reasoning is "
              "part of output; buckets are not additive. Totals across different providers are operational sums, "
              "not a tokenizer-independent measure. No provider returned a charge, so agent cost is unknown."]
    return "\n".join(lines) + "\n"


def _pair_rows(campaign_root: Path) -> list[dict]:
    rows = []
    for run_dir in sorted((campaign_root / "runs").glob("*")):
        if not (run_dir / "run.json").exists():
            continue
        usage = run_usage(run_dir)
        score = evidence.read_json(run_dir / "score.json") if (run_dir / "score.json").exists() else None
        posthoc = (evidence.read_json(run_dir / "score.v2-posthoc.json")
                   if (run_dir / "score.v2-posthoc.json").exists() else None)
        review = evidence.read_json(run_dir / "review.json") if (run_dir / "review.json").exists() else None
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
            "fixture_score": score["score"] if score else None,
            "fixture_checks_passed": f"{score['passed']}/{score['total']}" if score else None,
            "fixture_checks_posthoc": f"{posthoc['passed']}/{posthoc['total']}" if posthoc else None,
            "verified_infra_files": (f"{checks['verified_infra']['complete_files']}/{checks['verified_infra']['total_files']}"
                                     + (f" (read requested, unverifiable: {checks['verified_infra']['read_requested_files']})"
                                        if checks["verified_infra"].get("read_requested_files") else "")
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
        "by_adapter": by_adapter, "runs": rows, "pairs": paired,
        "valid_pairs": sum(p["valid_pair"] for p in paired),
        "limits_note": "Smoke sample (n=1 per condition and topology): feasibility only; no significance or p95.",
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
    lines += ["", "## Runs", "",
              "| Run | Topology | Condition | Tasks | Fixture score | Infra files read (verified) | Prices verified | First failure (recomputed) | Review | Draft tokens | Total tokens | Draft s | Total s |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in c["runs"]:
        review = f"{r['review_verdict']} {r['review_score']}/{r['review_score_max']}" if r["review_verdict"] else "none"
        lines.append(f"| {r['run_id']} | {r['topology']} | {r['condition']} | {r['task_states']} | "
                     f"{r['fixture_checks_passed'] or 'n/a'}{' (post-hoc ' + r['fixture_checks_posthoc'] + ')' if r['fixture_checks_posthoc'] else ''} | {r['verified_infra_files'] or 'n/a'} | {r['verified_prices'] or 'n/a'} | {r['first_failure'] or 'n/a'} | {review} | {_fmt(r['draft_tokens'])} ({r['draft_tokens_label']}) | "
                     f"{_fmt(r['total_tokens'])} ({r['total_tokens_label']}) | {_fmt(r['draft_seconds'], 0)} | "
                     f"{_fmt(r['total_seconds'], 0)} |")
    lines += ["", "## With versus without the skill", "",
              "| Pair | Topology | Valid | Fixture score (skill / base / delta) | Review score (skill / base / delta) | "
              "Total tokens (skill / base / delta) | Total s (skill / base / delta) |", "|---|---|---|---|---|---|---|"]
    for p in c["pairs"]:
        def trio(key):
            v = p[key]
            return f"{_fmt(v['with_skill'], 2) if isinstance(v['with_skill'], float) else _fmt(v['with_skill'])} / " \
                   f"{_fmt(v['without_skill'], 2) if isinstance(v['without_skill'], float) else _fmt(v['without_skill'])} / " \
                   f"{'n/a' if v.get('delta') is None else v['delta']}"
        valid = "yes" if p["valid_pair"] else "no: " + "; ".join(p["invalid_reasons"])
        lines.append(f"| {p['pair_id']} | {p['topology']} | {valid} | {trio('fixture_score')} | {trio('review_score')} | "
                     f"{trio('total_tokens')} | {trio('total_seconds')} |")
    if any(r["fixture_checks_posthoc"] for r in c["runs"]):
        lines += ["", "Post-hoc fixture scores (in parentheses) use a corrected scorer applied after the campaign; "
                  "the frozen scores remain the campaign result and pair deltas use them."]
    lines += ["", f"Valid pairs: {c['valid_pairs']} of {len(c['pairs'])}. Deltas appear only for valid pairs; token deltas "
              "also need complete totals in both arms. A skilled team versus an unskilled solo agent is never compared.",
              "", c["limits_note"], f"Excluded from totals: {c['excluded_from_totals']}."]
    return "\n".join(lines) + "\n"
