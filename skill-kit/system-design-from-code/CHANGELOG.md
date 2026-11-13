# Changelog: system-design-from-code

## Round 4 (2026-11-13): lean skill, honesty in code, harness outside the package
Matched trials showed no consistent quality gain, 12-24% more tokens, assumed traffic reported as measured, host/tier/$0 spend assumed from config, unproven "complete" coverage, a plan stopping before 100x, and skill-arm agents probing the harness.
- **No harness knowledge in the skill.** `run_agents.py`, `scale_agents/`, `evaluation.md` and `orchestration.md` moved to `evals/harness/`; SKILL.md has no evaluation, runner or provider references; a test fails if the copied package contains harness terms.
- **Honesty enforced in code.** New `scripts/check_artifacts.py` checks `path:line` citations per component, traffic provenance wording, the new `deployment.json` (configured intent vs verified deployment, spend unknown by default), computes infrastructure coverage itself, requires a plan that reaches the largest scenario, and requires `verify_with` for theoretical contention limits. New `scripts/check_prices.py` replaces the runner's `check-prices`; the harness reuses it.
- **Calculator.** `baseline.status`/`source`; zero baseline allowed with absolute break points (`break_load`, `break_arrival_rate`, `break_data_gb`) and labelled multipliers; conditional steps; unknown spend no longer stops a plan; `plan_complete`, `reaches_max_scenario`, `max_scenario_ready`.
- **Leaner.** SKILL.md 75 to ~44 lines; detailed rules moved into the matching references; every reference opens with "Read when ...".
- **Harness measurement.** Expectation-free honesty checks for every case, probing counts per arm, unverifiable reads excluded instead of scored 0, per-arm medians over repeats.

## Round 3 (2026-11-12): multi-agent runner and smoke campaign
- **Five mandatory stages and full infrastructure coverage** (read repo + all infra, traffic numbers, 1x/10x/100x breaks, live prices, step plan with cost per step), with `infra-review.md`, `reporting.md`, `orchestration.md`, `evaluation.md`.
- **Runner** `scripts/run_agents.py`: Codex, OpenCode and Antigravity trials in disposable workspaces, Codex integration and fresh Codex review, per-invocation token/time ledger, with/without comparisons, live preflight, resume, install, import.
- **Calculator:** exact failure boundary, 70% readiness, independent traffic/storage factors, budget checks; a step with an unquoted price takes `monthly_cost_delta_usd: null` + `cost_status: "unknown"` and makes later totals unknown, never zero.
- **From the smoke campaign:** `check-prices` helper (a skill-arm price entry had a wrong capture hash yet was described as verified); Little's law needs mean, not p50, residence time; unquoted steps stay in the plan.
- **Harness fixes found live:** Antigravity headless denies unlisted tools (per-run allow-list); OpenCode used inherited `PWD`, not the process cwd, and left its workspace (now pinned, and escapes invalidate pairs); line-number stripping swallowed newlines; trial paths leaked condition labels; usage could be lost if artifact collection failed; token limit checked only between pairs.

Result (n=1, Codex solo, request fixture): see `EVALS.md` "Multi-agent smoke".

## Round 2 (2026-11-10)
Fixes from round-1 results:
- **Security first.** Security problems get a "Fix first" section outside the capacity order; plan step 1 must fix the first break. All round-1 runs had put the security fix as step 1 of the capacity plan.
- **Security and batch signals.** `code-signals.md` gained "Security and abuse that multiply load" and "Batch and scheduled jobs". The baseline had found abuse risks the skill missed.
- **Any load unit.** The calculator takes `baseline.load` and `load_unit`; `per_unit` is an alias of `per_request`; `baseline.rps` still works. Round-1 runs had to treat "rps" as "active shipments".
- **Limits.** `limits.md` gained job timeouts (Firebase, Lambda), the 256 KiB log entry limit, and Gmail, Workspace and SES sandbox caps.
- **Faster pricing.** Fetch only what the plan needs, each source once, one fallback, then mark unverified.
- **Report template.** Added "Plan overview" and "Also worth doing".
- **Bug fix after the run.** `per_unit` inside a plan step's `changes` was ignored; now normalized. Regression-tested.

Result: 100% vs 68% baseline; skill time 592 s (was 744 s).

## Round 1 (2026-11-09)
First draft: five-stage workflow, 4 references, `capacity_calc.py`.
- Fixed a schema example that contradicted the skill's own ordering rule (it fixed Postgres first while workers failed first).

Result: 92% vs 71% baseline; skill 52% slower than baseline.

## Trigger evaluation repair (2026-11-10)

- Added an isolated Claude Code runner with a known positive control, multi-turn detection and explicit errors. Archived case 6 confirms the existing description can launch the skill.
- The live comparison stopped at the account quota. The descriptions have no valid comparative scores yet. See [EVALS.md](EVALS.md#trigger-tests).

## Open

- Rerun the clean wording comparison after the Claude usage limit resets.
- Test on a request-driven API and a Terraform project.
