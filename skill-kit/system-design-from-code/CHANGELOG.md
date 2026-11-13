# Changelog: system-design-from-code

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

## Open
- Rerun trigger optimization (round on 2026-11-10 was invalid).
- Test on a request-driven API and a Terraform project.
