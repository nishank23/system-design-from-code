# Matched skill evaluation

Harness reference (in `evals/harness/`, outside the skill package; trials never receive it). Use before measuring with-skill versus without-skill results. Application 10x/100x means workload/data scenarios, not increasing agent-call counts. Keep solo and mixed-team experiments separate.

## Freeze before running

**Compatibility note, 2026-12-13.** The frozen workload-mix rubric marks "measure first" as a miss
and rewards a specific report optimization. Its 268.5 rps breakpoint and 91% share still reproduce.
The current intervention policy treats the saturated pool as diagnosed and the remedy as unresolved.
A code recommendation needs evidence of removable work on the implicated path. Quantifying a gain
also needs a measured comparison. Keep the original gate, hashes and historical scores intact.
Use a separately versioned rubric for future claims about this policy. The development controls in
`evals/tests/test_holdout.py` exercise both outcomes outside the frozen inputs.

Record task prompt, source/content manifest, fixture expectations, rubric/version, skill hash/version, available primitive tools, topology/roles, models/reasoning, permissions, deadlines, call/token limits, output contract, and seeded arm order. Fix each adapter's resolved model for both conditions; no silent fallback or provider switch. Unknown model identity blocks a claimed matched comparison.

Both arms receive the same neutral user task and output-format requirements. Treatment receives the explicitly activated skill package and its helpers. Baseline receives no skill checklist, helper script, expected answer, prior report, or treatment output. Do not leak the expected bottlenecks through baseline task instructions.

Use a fresh session and independent source snapshot/output directory per trial, with identical source hashes across the pair. Include permitted dirty and nonignored untracked source in the frozen input; exclude credentials, local data, caches and previous reports. Verify original checkout preservation before/after. Evaluation outputs must remain outside it.

## Activation and contamination

Prove explicit treatment activation through supported invocation records or retained tool evidence of the package loading successfully. Reading a similarly named file or observing only the first tool call is insufficient.

Inventory all supported skill/instruction discovery paths, inherited parent instructions, global skills, hooks/MCP/tool connections, persistent memory, and effective settings. Enforce isolation through supported client controls; a prompt alone does not prove it. Do not move/delete global skills or alter global settings to pass. If baseline isolation cannot be established, mark the pair invalid or label a separate instruction-ablation/packet-only experiment; never call it clean without-skill evidence.

Automatic triggering is a separate test with successful positive controls and near misses. A quota/auth/tool-blocked run cannot establish trigger recall. Historical reused baselines remain historical development records.

## Topologies and evidence parity

- Compare each solo CLI/model with versus without the skill while fixing its model/settings/tools.
- Compare the mixed team with versus without while fixing worker count, role packets, integration, and fresh Codex review protocol. A skilled team versus an unskilled solo agent cannot identify the skill's contribution.
- Counterbalance arm order with a recorded seed. Preserve raw cache semantics; do not claim identical cache state unless established.
- Capture official price evidence once during the current campaign where feasible and share its dated source snapshot across arms. Synthetic fixture prices measure arithmetic only. Unequal source/network access and permission failures are confounders, not skill benefits.

## Rubric and review

Freeze checks for all five required stages, complete infrastructure inventory/read receipts and justified gaps, import/environment resolution, project-specific constraints, citations, correct units/arithmetic, first bottleneck and all 10x/100x breaches, uncertainty, live-cost provenance, step order/cost/headroom, verification/rollback, source preservation, and report completeness.

Fixtures should include request and batch workloads with independently known arithmetic, nested modules, hidden deployment workflows, overrides, application-embedded settings, an unavailable external module, and absent infrastructure. A justified unavailable definition is partial evidence; claiming complete coverage over unread material is a completeness failure. Synthetic or stale prices cannot pass a live-price check.

Use deterministic checks for fixture facts/arithmetic. Give a fresh Codex reviewer anonymized artifacts, frozen criteria and source evidence without condition labels, raw worker usage, skill text, or desired answer. Findings need evidence. Codex review of Codex-generated work is not fully independent; disclose that limit.

Apply the same review protocol to both arms. Save draft quality and draft tokens/time separately from reviewed quality and total tokens/time. Repairs create new attempts and retain their costs; they do not rewrite draft scores. A successful execution with wrong analysis is a quality failure. Authentication, quota, timeout, tool denial, malformed stream, and invalid isolation are execution failures. Show both denominators and retain failed/invalid costs even when excluding those pairs from effect calculations.

## Default card runs

A task with `"output": "card"` runs the skill's default stages 1 to 3. Both arms write `model.json`, `capacity.json` and `decision.json`, then render `decision.md` with the same standalone script in `inputs/decision_card.py`. The campaign schedules no reviewer for cards. New campaigns use `card-rubric/2`. Resuming a campaign frozen under `card-rubric/1` preserves its original three-file contract and rubric.

- `card_artifacts_complete`: the files required by the frozen rubric exist and parse.
- `card_checker_passes`: the harness's own run of `check_artifacts.py --mode card` on the deliverable passes (`scale-plan/harness/card-checks.json`).
- `card_zero_repair_turns`: the agent ran the checker once and it was enough; each further run is a repair turn. Judged for the skilled arm only.
- `card_token_budget`: the run's complete token total is under the task's `card.max_total_tokens` (40,000). A known subtotal is not judged.
- `card_baseline_load` and `card_first_failure`: as stages 2 and 3, when the case has an `expected.json`.

No honesty checks run on a card: it has no report or deployment file to judge.

## Approved initial smoke scope

The initial approved schedule is a request-fixture matched pair for each of Codex, OpenCode, and Antigravity solo, plus a matched mixed-team pair: eight report pipelines and 20 planned model invocations including fresh Codex reviews. Team drafts have two workers plus Codex integration. These are maximum planned calls, not evidence they occurred.

Default limits: two simultaneous calls, six-minute call deadline, 60-minute campaign deadline, 20 scheduled invocations, no automatic retries/repairs, and a 200,000 observed-token soft scheduling threshold. On 2026-11-12 the user raised the smoke threshold to 2,000,000 after live probes showed one Antigravity call spending about 16,000 tokens on a one-line reply; the other limits are unchanged. Delayed counters/in-flight work may exceed that threshold. Missing usage disables token stopping for that adapter; retain call/time limits and report incomplete token enforcement/totals. Do not claim a hard dollar cap from these limits. Required unresolved cost/budget constraints block starting.

An unavailable adapter leaves cross-agent live validation partial. A blocked campaign still gets terminal reports, exact blocker and evidence. Do not substitute fabricated telemetry, silently change providers, buy access, or call offline parser fixtures live validation.

With one pair per condition/topology this smoke demonstrates feasibility only. A confirmatory campaign uses both fixtures, at least three fresh pairs per topology/case (`benchmark --repeats 3`: three pairs per adapter, the leading arm alternating by repeat from a seeded start), held-out tasks and separately approved expanded limits. Real project cases require an explicit manifest; nearby historical projects are not automatically authorized test targets.

## What the harness can and cannot measure

- Fixture checks need an `expected.json`; real-project tasks have none. Expectation-free honesty checks (traffic provenance, deployment/spend claims, coverage claims, plan reaching 100x, meaningful first-failure multiplier) are scored for every task from its declared `measurements_available` and `spend_provided`. Set `measurements_available` by reading the source: true only when the snapshot holds real traffic measurements.
- Antigravity's `read_file` returns only a size summary to its stream, so its whole-file reads cannot be verified. For such runs the read check is excluded as not measurable in both arms, never scored 0.
- Harness probing (tool calls outside the trial workspace, or listings/searches for manifest, expected, trial or campaign files and parent directories) is counted per run and compared per arm; the harness and these documents are not in the skill package, so neither arm is primed to look for them.

## Improve from measured failures

Report quality, execution failures, valid paired counts, tokens/time/cost coverage, review overhead and confounders per CLI/model/topology/case. Percentage changes require complete comparable measurements in both arms. No superiority or statistical significance claims from a smoke sample.

Keep the scored campaign frozen. Triage demonstrated gaps, make the smallest skill/runner correction, assign a new version/hash, and test on held-out cases or a new campaign. Preserve prior reports and raw traces so gains can be reproduced. Use [REPORTING.md](REPORTING.md) for ledger/aggregation semantics.
