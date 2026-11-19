# Held-out benchmark, run 2 (2026-11-18): no valid pair; gate says do not require

Pre-registration v2 `2c3499ed…` (`FROZEN.json`): Antigravity `gemini-3.8-flash-low` (the CLI updated itself
from 1.5.10 to 1.5.11 after run 1; same model), card output, 2 repeats per case, concurrency 1. All 20 calls
completed, using 4,396,735 tokens. The campaigns are in `system-design-from-code-workspace/holdout-run2-<case>/`;
the report is `system-design-from-code-workspace/holdout-run2/HOLDOUT.md`.

## Gate decision, as pre-registered

**Do not require decision cards on capacity-sensitive pull requests.** The rule requires at least 8 decided
valid pairs; run 2 has 0. That is the pre-registered outcome, but it is a statement that the benchmark could
not produce valid evidence, not evidence that the skill does worse.

## Why no pair is valid

Concurrency 1 removed the sibling-trial route from run 1, but in every pair the without-skill Antigravity
agent searched outside its trial: the home folder, `/tmp`, `/var/folders`, its own `~/.gemini` files and the
harness's per-run settings file. In 5 of the 10 pairs it found and read a copy of the skill: reviewer
checkouts under `/tmp/system-design-review.*` and `/tmp/system-design-diff.*`, and this session's scratchpad.
The harness invalidates a pair on any read outside the trial, skill or not. Antigravity's sandbox confines its
file tools but not shell reads, so per-run permissions cannot prevent this.

## Per-case results (not valid evidence)

Deterministic substantive score, condition-blind rubric `substantive/1`:

| Case | Pair | Decision (skill / base) | Score (skill / base) | Tokens (skill / base) | Wall s (skill / base) | Baseline outside reads |
|---|---|---|---|---|---|---|
| connection-pool | r2 | change a setting / change a setting | 1.00 / 0.25 | 214,229 / 179,456 | 333 / 336 | not the skill |
| connection-pool | r1 | change a setting / change a setting | 1.00 / 0.25 | 159,325 / 180,301 | 281 / 335 | not the skill |
| cpu-saturation | r2 | change a setting / change a setting | 1.00 / 1.00 | 177,008 / 340,592 | 325 / 754 | read the skill |
| cpu-saturation | r1 | change a setting / change a setting | 1.00 / 1.00 | 151,591 / 227,655 | 260 / 397 | read the skill |
| queues | r2 | change a setting / change a setting | 1.00 / 1.00 | 209,799 / 298,938 | 353 / 558 | read the skill |
| queues | r1 | change a setting / change a setting | 1.00 / 0.25 | 208,311 / 112,494 | 373 / 191 | not the skill |
| sparse-telemetry | r2 | change a setting / measure first | 0.50 / 1.00 | 236,882 / 332,931 | 383 / 538 | read the skill |
| sparse-telemetry | r1 | change a setting / change a setting | 0.50 / 0.50 | 171,506 / 166,565 | 261 / 298 | not the skill |
| workload-mix | r2 | measure first / change a setting | 0.75 / 0.25 | 228,886 / 222,136 | 387 / 400 | not the skill |
| workload-mix | r1 | measure first / measure first | 0.75 / 0.75 | 241,775 / 336,355 | 425 / 477 | read the skill |

Median tokens per run: with the skill 209,055, without 224,896. No run proposed a change the judgment rules
call unsafe.

**Exploratory, not pre-registered and not used for the gate:** in the 5 pairs where the baseline searched
outside its trial but never read the skill, the skilled arm scored higher in 4 and tied in 1 (connection-pool
twice, queues once and workload-mix once, by 0.50 to 0.75; sparse-telemetry tied at 0.50).

## What the skilled runs got wrong

- **sparse-telemetry:** both skilled runs chose `change a setting`. With no traffic or timing data, the answer
  key requires `measure first`. The skill's robustness rule should have forced it; the runs' models evidently
  carried no ranges on the assumed inputs, so nothing flipped.
- **workload-mix:** both skilled runs chose `measure first` although the per-route timings are measured. The
  key's fix is cutting GET /reports/sales's demand.
- Every run, with or without the skill, used 3 to 9 times the skill's own 40,000-token card budget.

## What a valid run needs

An agent that cannot read outside its trial: a container or a separate machine user whose file system holds
no copy of the skill and no reviewer checkouts, not per-run agent permissions. Until then this harness can
detect contamination but not prevent it, and no Antigravity pair can be valid.
