# Scaling, usage, and comparison reports

Use for every final deliverable. Keep application scaling/cost analysis separate from the tokens, time, and cost of producing it. Persist a terminal report even when all tasks block. Do not convert planned checks into completed evidence.

## Scaling artifacts

In the selected output directory write `architecture.md`, `infra-coverage.json`, `model.json`, `capacity.json`, `prices.json`, `plan.json`, and `REPORT.md`. If a stage cannot produce a valid artifact, record its absence and reason instead of fabricating an empty success. Preserve raw evidence/references and source snapshot identity.

`REPORT.md` contains:

1. **Outcome:** observed/configured architecture, first modeled failure, requested target/headroom, recommended cost and stop reason. Label source-based, modeled, measured, assumed, partial, and reviewed status precisely.
2. **Five-stage completion:** stage, status, artifact/evidence, unresolved work. Infrastructure coverage and live-pricing coverage have explicit verdicts.
3. **Current architecture:** environments/resources and critical request/job flows with snapshot-relative `path:line` citations. State deployed-intent versus live evidence and drift limits.
4. **Infrastructure coverage:** discovery boundary, file/read receipt counts, environment resolution, external references, exclusions, unread/unresolved files and impact. Link `infra-coverage.json`. Do not bury partial coverage in a footnote.
5. **Load inputs:** every value/unit, observation window, source/status, source date, sensitivity, and unknown. Daily averages must not be called observed peaks.
6. **1x/10x/100x:** demand/utilization per component, effective limit and source, all breaches, first failure, raw/safe capacity, traffic/storage factors, and uncertainty. State which outcomes require measurement or unavailable limits.
7. **Immediate fixes:** demonstrated correctness/security/availability findings, source, smallest fix, and cost/evidence; separate from capacity steps.
8. **Ordered plan:** overview table and per-step rationale, existing constraint/application path, files/config changes, monthly delta, cumulative delta, resulting monthly total, new bottleneck/capacity/headroom, verification, risk, rollback. Unknown current spend means resulting total/budget compliance is unknown.
9. **Prices and arithmetic:** region/SKU/currency/units, fetched/effective timestamps, source references, quantities/conversions, discounts/minimums/free-tier eligibility, known subtotal versus complete total. Keep one-time work separate from recurring spend.
10. **Optional improvements and unknowns:** justified non-bottleneck fixes, residual risk, missing measurements/evidence, constraints preventing target readiness, and exact stop reason.

Do not invent a safe-load number when qualitative/unknown constraints prevent one. A recommendation must explain why it fits the actual infrastructure; generic service shopping lists do not meet this contract.

## Agent usage ledger

Runner campaigns retain a manifest, frozen inputs, raw events/streams, normalized per-attempt results, per-run `REVIEW.md`, `USAGE.json`, `USAGE.md`, and campaign `COMPARISON.json`, `COMPARISON.csv`, `COMPARISON.md`. Generated real-repository evidence stays local by default in a unique campaign under the ignored workspace directory.

For every scheduled invocation, including worker, integration, review, repair, retry, failure, timeout, and cancellation, record:

- Identity: campaign/run/task/attempt/parent IDs, role/topology/condition, CLI/version, resolved provider/model/revision where exposed, skill hash.
- UTC start/end, monotonic invocation wall seconds, queue wait and time-to-first-output when available; terminal/exit status and failure category.
- Raw provider fields and normalized input/output/reasoning/cache-read/cache-write/total tokens, parser version, evidence references and counter scope/overlap semantics.
- Provider-reported charge if returned, or a separately labeled estimate with dated price/quantity evidence; essential tool denials, artifact validation and review verdict.

Usage comes from recorded provider/harness telemetry, never the worker's prose. Unknown fields are JSON `null`, never zero. Input/output/cache/reasoning buckets may overlap: normalize to disjoint buckets only when semantics are established, never add a cache/reasoning count to a total already containing it. Deduplicate stable events; cumulative updates replace or yield deltas under the parser contract. Do not add final cumulative and step totals for one call. Resolve child inclusion before summing parent and child records.

Report complete totals only with comparable, complete semantics. Otherwise show a **known subtotal**, invocation-count coverage, missing fields, and the reason. If some provider totals are known but bucket definitions differ, preserve native totals with their provenance; do not manufacture a common token breakdown. A heterogeneous token sum is an operational sum across tokenizers, not a model-independent efficiency score. Subscription access does not establish zero-dollar charge.

## Time and cost summaries

Show campaign elapsed time from start to finish separately from summed invocation wall time (**worker-seconds**). Parallel intervals overlap. Report time to draft and time to reviewed deliverable, with integration/review/repair overhead. Unknown intervals stay unknown; no narrative estimates presented as measured durations.

Within explicit CLI/model/topology/case groupings report sample count, median, minimum and maximum; mean/standard deviation only when supported by the sample size, with the convention stated. A smoke sample cannot establish p95 or statistical significance.

Scope totals to the recorded campaign. The parent interactive Codex session, design conversations, manual actions, historical work and prior campaigns are excluded unless their actual telemetry is imported with attribution. Report their availability explicitly; do not invent whole-session usage.

## Comparison report

Follow [evaluation.md](evaluation.md). Give absolute quality scores and failure denominators, valid paired counts, draft versus reviewed outcomes, token/time/cost changes, review overhead, coverage and confounders. Suppress savings percentages when either arm's usage/cost is missing, incompatible, contaminated, or unpaired. Include failed/invalid execution costs in campaign totals even when pairs cannot enter effect calculations.

Prefer a quality/time/token tradeoff table to an invented composite score. Cost per passing report requires comparable complete cost and a stated passing-report denominator. End with evidence status and remaining limits, not an unsupported superiority claim.
