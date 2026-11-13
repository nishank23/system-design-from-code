# Report contract

Read when writing the final artifacts. Persist a report even when stages block; never present planned checks as completed evidence.

## Artifacts

In the output directory write `architecture.md`, `infra-coverage.json`, `deployment.json`, `model.json`, `capacity.json`, `prices.json` (with saved pages under `pages/`), `plan.json` and `REPORT.md`. If a stage cannot produce a valid artifact, record its absence and reason. Then run `scripts/check_artifacts.py`, which writes `checks.json`; fix every failure it prints, or state it in REPORT.md as an open failure.

## REPORT.md

1. **Outcome:** configured architecture, first modeled failure, target and headroom, recommended cost and stop reason. Label each claim measured, documented, modeled, assumed or unknown.
2. **Stage status:** each stage, its artifact, and unresolved work.
3. **Current architecture:** environments, resources and critical flows with `path:line` citations. Configured intent versus verified deployment from `deployment.json`; drift unverified unless shown.
4. **Infrastructure coverage:** quote the computed status from `checks.json` (for example `Infrastructure coverage: partial`), discovered versus fully read files, external references, exclusions and their impact. Never claim complete coverage the checker did not compute.
5. **Load inputs:** each value, unit, window, and provenance (`measured`, `user-provided`, `documented`, `assumed`, `unknown`) with its source. Only inputs with a measurement source may be called measured or current traffic; daily averages are not peaks.
6. **1x/10x/100x:** demand and utilization per component, limit and source, breaches, first failure, uncertainty. Theoretical contention limits name the load test that would confirm them.
7. **Immediate fixes:** demonstrated correctness, security or availability issues, separate from capacity steps.
8. **Ordered plan:** per step: constraint and code path, change, monthly delta, cumulative delta, resulting total, new bottleneck, verification, risk, rollback. The plan reaches the largest scenario, or marks remaining steps conditional with their condition. Unknown current spend makes totals and budget compliance unknown.
9. **Prices:** region, SKU, unit, currency, fetch time, source, quantities, known subtotal versus complete total; one-time work apart from recurring spend.
10. **Unknowns:** missing measurements and evidence, residual risk, exact stop reason.

Do not invent a safe-load number when limits are unknown. Each recommendation explains why it fits the actual infrastructure.
