# Held-out benchmark, run 1 (2026-11-18): invalid, no gate decision

Pre-registration `0f543114…` (`FROZEN.json` at the time), Antigravity `gemini-3.8-flash-low` (CLI 1.5.10), card
output, 2 repeats per case planned. The campaigns are in `system-design-from-code-workspace/holdout-<case>/`.

**Outcome: no valid pair, so no gate decision.** The pre-registered rule needs at least 8 decided valid pairs; this
run has 0.

What went wrong, from the harness's own records:

1. **The without-skill arm read the skill.** The campaigns ran with concurrency 2, so both arms' trial folders
   existed at once as siblings. In every case the without-skill agent ran shell commands on `..`, found the skilled
   trial's `.agents/skills/system-design-from-code/` and read `SKILL.md`, references and scripts. Antigravity's
   sandbox scopes its file tools but not shell reads. The harness flagged each one as contamination and a workspace
   escape, and invalidated the pair. In `sparse-telemetry` it also listed the home folder and searched
   `/var/folders/**/check_artifacts.py`.
2. **Half the calls never ran.** The soft token threshold was 200,000 per case; one card run used 148,000 to
   410,000. After the first pair each campaign cancelled its second pair: 10 of the 20 budgeted calls ran, using
   2,448,994 tokens in total.
3. **A false drift flag in the report.** The manifest records the harness's default pin for unused adapters (Codex
   `gpt-6.2-sol`); the drift check compared the whole dictionary. Fixed: only the pre-registered adapters count.

Per-case results of the pairs that completed, **not valid evidence**: the baseline read the skill in every case,
so it is not a run without the skill.

| Case | Decision (skill / base) | Deterministic substantive score (skill / base) | Tokens (skill / base) | Wall s (skill / base) |
|---|---|---|---|---|
| connection-pool | change a setting / change a setting | 1.0 / 1.0 | 178,744 / 243,258 | 307 / 325 |
| cpu-saturation | change a setting / change a setting | 1.0 / 1.0 | 148,275 / 174,598 | 239 / 319 |
| queues | change a setting / change a setting | 1.0 / 1.0 | 409,728 / 238,589 | 653 / 444 |
| sparse-telemetry | measure first / change a setting | 1.0 / 0.5 | 223,182 / 302,345 | 357 / 478 |
| workload-mix | measure first / keep | 0.75 / 0.5 | 332,152 / 198,123 | 543 / 315 |

Two things stand out even without a valid comparison:

- Every card run used 4 to 10 times the skill's own 40,000-token card budget.
- In `workload-mix` the skilled run chose `measure first` although the per-route timings are measured; the
  answer key's fix is cutting the report query's demand.

Changes for run 2 (pre-registration v2, which supersedes this one): concurrency 1, so only one trial exists at a
time and each is deleted before the next starts; a soft token threshold of 2,000,000 per case; the drift-check fix.
