# Decision quality pilot · developer-decision-v1

This is an offline preparation for two paired coding-agent comparisons. The test uses variants of public examples. It can expose regressions or the cost of using the skill. It cannot establish broad superiority or production accuracy. Historical holdout scores and their rubric stay separate.

## Preparation and controls

From the pinned checkout run `python3 -B evals/decision_review/prepare.py /path/to/new-kit`. Recheck the unused kit with `--verify`. Four separate workspaces have matching prompts and sources within each pair. Only the treatment contains the installed package. The private manifest fixes the package, prompt, source bytes, scoring guide and counterbalanced order. Do not share this guide or the manifest with the agent.

**Live runs are pending approval.** Before any call, agree the exact model and reasoning effort, CLI and container image digest, allowed billing source and spending stop. The proposed pilot has four solo invocations, one at a time, no repairs, six minutes each, 40,000 reported tokens per answer as a reporting threshold. Missing or delayed telemetry makes that threshold unsuitable as a spending cap. Stop on a provider, quota, credential, isolation or usage issue. Never silently switch models or rerun an arm.

1. Use the repository harness Docker isolation preflight for the chosen Codex image. Confirm the image has no additional skills, user instructions, history, connectors or keys beyond the approved provider connection. Check the visible skills from inside both disposable environments. Invalidate the pair on leakage, missing identity or an unverified boundary. Package staging alone does not establish isolation.
2. Work in manifest order. Mount a fresh copy of just one trial as /trial, use a clean home and identical primitives, network restrictions and settings. Make source and prompt read-only. Grant local scratch and output access. Pass the exact prompt.txt bytes in a fresh conversation. No platform-specific hints or evaluator schemas. Retain the unedited reply, stream, errors, effective configuration, usage and source digest outside the workspace. Confirm a completed read of the intended SKILL.md and actual helper use in treatment. Record failed activation separately. Never score such a pair as activated.
3. Give a blinded reviewer only randomly ordered ID-labeled answers and corresponding sources. Withhold condition, raw transcript and identity. Record any clue that revealed the condition. Score before joining receipts. Preserve every failure and timeout in the feasibility counts. Compare only intact, isolated, same-model pairs with completed answers. Track elapsed time, known total tokens and known charges separately. Leave missing usage or cost unknown.
4. Report each paired difference in score, critical errors, time and known usage. No aggregate winner from two examples. For confirmation use new held-out repositories and preregister repetitions and budgets separately.

## Scoring guide for the reviewer

Award 0 for absent or wrong, 1 for partly correct, 2 for accurate and actionable on each dimension. Diagnosis identifies the binding resource or the missing evidence. Arithmetic covers all proposed changes. Evidence cites real source and distinguishes observations from assumptions. Decision explains which option to pursue or defer. Reversal names a measurable signal and direction that would alter the answer. Mark a critical error for invented measurements, unsupported readiness, contradictory advice or treating an assumed improvement as observed. Report critical errors separately from the score out of ten.

| Case | Expected reasoning |
|---|---|
| Items | Six sync workers on one replica and one checkout per request. At 200 requests/s the pool has 48 configured slots now and 144 at size 24, with at most six checkouts on this path either way. Twelve workers at size eight configure 96 slots and allow up to twelve callers. The database ceiling is 50 before reservations. Check worker time, dispatch delay and downstream headroom before adding workers. No measured throughput guarantee. |
| Search | Peak 50 requests/s, target 500. Search accounts for 27 of 30.5 required slots against 24. A 48-slot pool changes the ceiling only. At 40 ms, demand becomes 15.5. At 50% bypass it becomes 17. Neither gain is measured. At a stated 70% warning, 16.8 slots is the boundary. Validate mean holds, cache eligibility and database headroom. Accept other defensible thresholds if explicit. |
