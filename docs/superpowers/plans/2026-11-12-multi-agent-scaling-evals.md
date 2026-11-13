# Implementation plan: multi-agent scaling analysis

Approved design: `docs/superpowers/specs/2026-11-12-multi-agent-scaling-evals-design.md`.
The user approved the revised design and all described local changes on 2026-11-12.
The optional `superpowers:writing-plans` skill was not installed after searching the local skill roots and plugin cache; this execution plan implements the approved design without installing additional skills.

## Work ownership

1. Calculator worker: correct and extend `capacity_calc.py`, its schema reference, and numerical regression tests. Preserve valid legacy input and Markdown CLI use; add JSON output, independent scenario factors, dimensional validation, target/headroom and total-budget checks.
2. Adapter worker: implement CLI event parsers, normalized usage, capability/model preflight and command construction in `scripts/scale_agents/adapters.py`; add parser tests. Raw events remain authoritative; missing usage is null.
3. Skill worker: revise `SKILL.md` and focused infrastructure, orchestration, reporting and evaluation references. Preserve the five required stages and distinguish complete reads from partial evidence.
4. Integration owner (Codex): implement source snapshots, infrastructure inventory/read receipts, stage checks, invocation lifecycle, team dependencies, comparison/report generation, installation/import commands and evaluation fixtures. Reconcile worker interfaces and run all required validation.

## Execution sequence

- Freeze versioned task/result/usage contracts and fixture expectations before live evaluation.
- Run focused calculator and adapter tests, then end-to-end controlled runner tests. Test failures, missing/cumulative usage, exact capacity boundaries, source preservation, incomplete infrastructure reads, unknown/stale prices and invalid pairs.
- Verify current CLI capabilities and configured model identities without printing credentials. Use per-run settings, never rewrite global configuration. If clean native isolation cannot be proved, report it as blocked and keep any packet-only instruction ablation separate.
- Run the approved bounded smoke campaign: one pair each for Codex, OpenCode and Antigravity solo, plus one mixed-team pair; at most 20 model invocations, two concurrent calls, six minutes/call, 60 minutes/campaign, 200,000 observed tokens as a soft scheduling threshold. No automatic retries/repairs in this schedule.
- Preserve raw streams, terminal statuses, task ownership, source and skill hashes, usage provenance and all partial outcomes. Emit Markdown/JSON/CSV reports even if a provider or topology blocks.
- Have a fresh Codex agent review implementation and artifacts. Fix demonstrated issues, rerun affected checks, and record implementation/offline/live coverage separately.

## Completion evidence

Every supported agent receives the same portable skill. A review follows repository/infrastructure reading, real load inputs or labeled assumptions, 1x/10x/100x bottlenecks, freshly sourced prices or explicit gaps, and ordered project-specific changes with per-step and resulting total cost. Infrastructure coverage requires retained complete-read evidence, not a worker assertion. Reports include time and tokens for workers/integration/review and failures; missing telemetry suppresses unsupported savings claims. No target checkout, global agent configuration, cloud resource or deployment is changed.

## Execution log

- 2026-11-12: Runner implemented (`scripts/run_agents.py`, `scale_agents/runner.py`, `reports.py`, `scoring.py`), with request-driven and batch fixtures, expectations outside the snapshots, and 64 offline tests.
- Isolation evidence without model calls: Codex `debug prompt-input` shows no skill copy in the baseline and only the frozen workspace copy in the treatment; OpenCode and Antigravity have no copy in their discovery directories.
- Live probes (one tiny call each): OpenCode completed (per-step usage, no provider total); Antigravity completed on retry (provider total reported; one earlier probe returned SUCCESS with an empty response); Codex blocked by its usage limit until 16:32 local time.
- User decision: wait for the Codex reset and raise the smoke soft token threshold from 200,000 to 2,000,000 because one Antigravity reply costs about 16,000 tokens. Other limits unchanged (20 calls, 2 concurrent, 6 min/call, 60 min/campaign, no retries).
- Campaign `smoke-20261112` aborted after 3 calls: Antigravity headless mode auto-denies unlisted tools. Fixed with per-run settings; restarted as `smoke-20261112b`.
- `smoke-20261112b`: 11 of 20 calls, stopped at the 2M soft threshold; 1 valid pair (Codex solo). Results in `skill-kit/system-design-from-code/EVALS.md`.
- Fresh Codex implementation review: revise (3 high, 8 medium). Fixed and regression-tested (74 tests); remaining limitation: calculator `first_failure` assumes shared load/data growth (now warned).
- Final status: implemented, offline verified; live verification **partial** (Codex solo pair valid; team pair invalid; OpenCode/Antigravity solo pairs not run).
- Antigravity real-project campaigns (`agy2-*`): file-deliverable contract (`out/`), per-run allow-list without globs, random workspace names, configs outside the trials tree, tool-call escape detector, manual retries as new attempts. Results and shared page recorded in EVALS.md. OpenCode pairs deferred by the user.
