#!/usr/bin/env python3
"""Pre-register the held-out benchmark: write evals/holdout/FROZEN.json.

Records, before any paid call: the SHA-256 of every held-out repository (as the harness snapshots it), task,
answer key and reference model; the skill package hash; the model per adapter; the call and token budgets;
the rubric versions; and the decision rule for requiring decision cards on capacity-sensitive pull requests.
tests in evals/tests check the files still match; the held-out report refuses a gate decision when a campaign
ran a different skill or model. Standard library only.
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "harness"))
from scale_agents import evidence, runner, sandbox, scoring  # noqa: E402

CASES = ("cpu-saturation", "connection-pool", "queues", "workload-mix", "sparse-telemetry")
MODELS = {"antigravity": "gemini-3.8-flash-low"}
REPEATS = 2
# Concurrency 1: two trials alive at once let the without-skill agent read the skilled trial's skill copy
# through ".." in run 1. The token threshold is soft (it stops scheduling new calls once passed): run 1 showed
# 150,000 to 410,000 tokens per card run, so 200,000 per case cancelled every second pair.
LIMITS = {"max_calls": 2 * REPEATS, "max_seconds": 7200, "max_tokens": 2_000_000, "call_timeout": 900, "concurrency": 1}
SUPERSEDES = {"sha256": "2c3499ed1e6dfb4de958a27538e8bb75d6467c628423c7e2544622c104ba45de",
              "why": "run 2 produced no valid pair: Antigravity's sandbox confines file tools but not shell reads, "
                     "so the without-skill agent read the home folder, /tmp and /var/folders, in half the pairs a "
                     "copy of the skill; see evals/holdout/results/run-2.md",
              "earlier": {"sha256": "0f54311443dc1ebd26eafa938d7a835aa2cd13ce5c244951053e261b6fe82c7d",
                          "why": "run 1: concurrent trials let the without-skill arm read the skill, and the soft "
                                 "token threshold cancelled every second pair; see evals/holdout/results/run-1.md"}}
# Every trial runs in a container that mounts only its workspace (the skill only in the with-skill arm) and the
# agent CLI's credentials read-only. The image is the base sandbox plus a Linux Antigravity CLI.
SANDBOX = {"kind": "docker", "image": "sdfc-sandbox-antigravity:1", "base_image": sandbox.IMAGE,
           "base_dockerfile_sha256": evidence.digest((sandbox.DOCKERFILE_DIR / "Dockerfile").read_bytes()),
           "dockerfile_sha256": evidence.digest((sandbox.DOCKERFILE_DIR / "antigravity/Dockerfile").read_bytes()),
           # The keyring login of runs 1 and 2 cannot reach a container: agy signs in with a Gemini API key.
           "sign_in": "GEMINI_API_KEY, with per-run settings modelProvider gemini",
           "requires": "isolation verified_by_container in preflight, and the agy CLI on PATH in the image"}
GATE = {
    "min_valid_pairs": 8, "min_net_wins": 3, "min_mean_score_gain": 0.15, "max_token_ratio": 2.0,
    "rule": ("Require decision cards on capacity-sensitive pull requests only if, over the valid pairs of all five "
             "cases: at least 8 pairs are decided; wins minus losses on the deterministic substantive score is at "
             "least 3; the with-skill mean deterministic score exceeds the without-skill mean by at least 0.15; the "
             "with-skill arm proposes no more unsafe changes than the without-skill arm; and the with-skill median "
             "total tokens per pair are at most 2.0x the without-skill median. Otherwise do not require them."),
}


def files(case):
    root = HERE / case
    return {"repo": evidence.manifest(root / "repo", use_git=False)["source_sha256"],
            **{name: evidence.digest((root / f"{name}.json").read_bytes())
               for name in ("task", "answer", "reference-model")}}


def frozen():
    body = {"schema_version": 1, "cases": {case: files(case) for case in CASES}, "skill_hash": runner.skill_hash(),
            "models": MODELS, "adapters": sorted(MODELS), "repeats": REPEATS, "limits_per_case": LIMITS,
            "budget": {"paid_calls": len(CASES) * REPEATS * 2, "soft_token_threshold_per_case": LIMITS["max_tokens"],
                       "soft_token_threshold_total": len(CASES) * LIMITS["max_tokens"]},
            "rubrics": {"substantive": scoring.SUBSTANTIVE_RUBRIC_VERSION, "card": scoring.CARD_RUBRIC_VERSION,
                        "harness": scoring.RUBRIC_VERSION},
            "primary_metric": "deterministic substantive score (condition-blind)", "gate": GATE,
            "sandbox": SANDBOX, "supersedes": SUPERSEDES, "version": 3}
    return {**body, "sha256": evidence.digest(json.dumps(body, sort_keys=True).encode())}


if __name__ == "__main__":
    out = HERE / "FROZEN.json"
    out.write_text(json.dumps(frozen(), indent=1, sort_keys=True) + "\n")
    print(f"wrote {out}")
