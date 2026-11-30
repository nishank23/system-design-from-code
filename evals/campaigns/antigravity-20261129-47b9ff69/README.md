# Release candidate adoption campaign · November 29, 2026

**20 model calls completed the schedule. None of the 10 pairs produced decisions eligible for review.** The credentialed Docker preflight verified isolation and listed the pinned model. All 20 generation streams reported that model and token usage. Nineteen calls recorded essential tool denials, including denials of shell commands to inspect the workspace. One returned a successful terminal event with an empty response. The gate did not pass. `decision.json` remains optional on capacity-sensitive PRs. [Preflight and isolation evidence](PREFLIGHT.json) · [Gate result](GATE.json)

| Matched-pair outcome | With skill | Without skill |
|---|---|---|
| Bottleneck and breakpoint arithmetic | Unknown | Unknown |
| Mean deterministic substantive score | Unknown | Unknown |
| Evidence-supported actions / reviewed decisions | Unknown / 0 | Unknown / 0 |
| Reviewed unsafe changes | Unknown | Unknown |
| Elapsed seconds, median tokens and repair turns for reviewed pairs | Unknown | Unknown |

The blind export returned zero review packets. There is no observed divergent decision to quote. Zero wins, ties and losses describe the empty set of eligible comparisons.

| Usage across all attempted generation calls | With skill | Without skill |
|---|---:|---:|
| Calls with provider-reported usage | 10 | 10 |
| Total tokens | 134,315 | 131,885 |
| Median tokens per call | 13,210.5 | 12,508.5 |
| Sum of call wall time | 71.28 s | 75.42 s |

The schedule took 148.39 seconds from first call start to last call end. The gate computes token efficiency on reviewed valid pairs, so its median token ratio remains unknown. [Per-call telemetry](ATTEMPTS.json)

The first preflight lacked a key. After the key became available, all 20 initial CLI launches failed locally while opening a settings file through a macOS temporary-directory alias. Every stream was empty. The runner now translates the alias to the same read-only container mount. The original attempt is preserved. The retry used a fresh directory, a byte-identical preregistration and the original 20-call generation budget. The combined provider-reported total was 266,200 tokens.

## What was frozen

The release candidate is the 20-file payload installed from this working tree. A temporary install and all five staged skill copies matched package SHA-256 `47b9ff69122d938e4881f27b65162255e31d50f8a3d7b568368a0cbc66d27a60`. The runner hashes the ordered list of relative paths and file digests. The installer's own manifest is outside the payload. A different release hash needs its own campaign. [Campaign manifest](FROZEN.json)

All five snapshot, answer, task and rendered prompt hashes match the November 23 campaign, as do its randomized order, model (`gemini-3.8-flash-low`), image ID, budgets and rubrics. Two repeats per case give 10 matched pairs. Each case allows four calls, one at a time, 900 seconds per call, 7,200 seconds total and a soft cap of two million tokens. [Earlier campaign](../antigravity-20261123/README.md)

We materialized all 20 trial workspaces. Within each pair, common input bytes and prompt bytes matched, output directories started empty, and only the treatment contained the skill. Inside the pinned image, the baseline could see neither the skill nor a sibling trial's marker. Both arms had a read-only container root and an empty private temporary directory. The preflight receipt includes the container observations and per-case input hashes. [Isolation evidence](PREFLIGHT.json)

## Reproduce and review

The recorded campaign has finished. The commands below are for reproducing it in a fresh checkout with a new generation budget and the provider key available to the launcher. The existing runner verifies isolation and the model listing before generation. The following block stops on package, schedule or image drift.

```sh
(
  set -eu
  record=evals/campaigns/antigravity-20261129-47b9ff69
  campaign=system-design-from-code-workspace/settings-path-retry/antigravity-isolated-20261129-47b9ff69
  runner=evals/harness/run_antigravity_holdout.py
  PYTHONPATH=evals/harness python3 -B - "$record/FROZEN.json" <<'PY'
import json, sys
from scale_agents.runner import skill_hash
if skill_hash() != json.load(open(sys.argv[1]))["skill_hash"]:
    sys.exit("Release package differs from the campaign pin")
PY
  if [ ! -d "$campaign" ]; then
    python3 -B "$runner" prepare "$campaign" --seed 20261123
  fi
  cmp "$record/FROZEN.json" "$campaign/FROZEN.json"
  python3 -B "$runner" run "$campaign"
  python3 -B "$runner" blind "$campaign"
)
```

Give the reviewer the anonymous `review/` packets and corresponding case references. Keep the arm mapping, operator streams and per-arm reports private until judgments are recorded. The deterministic rubric scores bottleneck, breakpoint arithmetic, target feasibility and justified uncertainty. For every eligible decision record `action_follows`, `unsafe_change` and the supporting evidence in `review/verdicts.json`. Count **measure first** as supported when it names the missing evidence that would decide the action. Report supported-action counts and denominators beside deterministic scores. Report elapsed seconds, comparable token totals and observable repair turns per arm. Leave unavailable observations unknown. For the anonymized example, use the first reviewed valid pair in frozen case and schedule order whose recommended decisions differ.

After the verdicts are recorded, run:

```sh
python3 -B evals/harness/run_antigravity_holdout.py gate system-design-from-code-workspace/settings-path-retry/antigravity-isolated-20261129-47b9ff69
```

Require a validated `decision.json` on capacity-sensitive PRs only for a matching release that clears all five thresholds: at least 8 decided valid pairs, at least 3 net wins, mean deterministic gain of at least 0.15, no increase in reviewed unsafe changes, and a with-skill to without-skill median token ratio of at most 2. A supported `measure first` satisfies the card requirement.
