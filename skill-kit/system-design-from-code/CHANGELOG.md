# Changelog: system-design-from-code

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
