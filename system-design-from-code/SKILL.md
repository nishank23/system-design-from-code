---
name: system-design-from-code
description: Plan how an existing codebase and its infrastructure must change to handle growth. Read repository and infrastructure code, establish traffic and data numbers, calculate 1x/10x/100x bottlenecks, fetch live prices, and produce an ordered plan with cost per step. Use for architecture reviews, capacity plans, scaling roadmaps, or cost-at-scale questions when source is available.
---

# System design from code

Produce an evidence-backed scaling plan for this project. Keep configured intent, verified deployment, modelled capacity, measurements, assumptions and unknowns distinct. A capacity model is not a load test.

Write every artifact to one new output directory (`.scale-plan/` unless the user names one); never overwrite a previous run. Only read the target and write artifacts: do not change code, infrastructure, quotas or deployments, and run no load test against production or third parties without explicit permission. Keep secrets out of artifacts.

## 1. Read the code and infrastructure

- Read [infra-review.md](references/infra-review.md) when inventorying infrastructure or writing `infra-coverage.json` and `deployment.json`. Read [code-signals.md](references/code-signals.md) when tracing a request or job into the resources it uses.
- Trace entry points and critical request/job paths to the resources they consume. Model only components the code uses; every modelled component cites `path:line` in its `evidence`.
- Write `architecture.md`, `infra-coverage.json` (read status per file) and `deployment.json`: configured intent (host, plan tier, region, with `path:line`) versus verified deployment. Config files prove intent only. Deployment stays `unverified` and current spend `null` with status `unknown` unless the user or a live source supplies them.
- Coverage status is computed by `scripts/check_artifacts.py` (stage 5), never declared.

## 2. Establish traffic and data numbers

- Look for logs, metrics and supplied data first. Every input records value, unit, window, source and status: `measured`, `user-provided`, `documented`, `assumed` or `unknown`. Unknown is not zero; a daily average is not a peak.
- Without measurements, ask one focused question when the user can answer; otherwise model named scenarios (for example "launch: 50 req/s") and name the measurement that would replace each. Never write "current load" or "measured" without a measured source.

## 3. Calculate what breaks at 1x/10x/100x

- Read [model-schema.md](references/model-schema.md) when writing `model.json` or `plan.json`. Set `baseline.status` and `baseline.source`. Run `python3 scripts/capacity_calc.py model.json --format json > capacity.json`.
- Take limits from effective configuration or current provider documentation. Read [limits.md](references/limits.md) when looking for a default to verify; it is not account capacity.
- Report every breach, the first failure, utilisation and headroom (default 70%) per scenario. With a zero, assumed or unknown baseline, lead with the absolute break point, not a multiplier.
- Contention limits (pools, workers, locks, concurrency) derived from configuration are theoretical: set `basis: "theoretical"` and name the load test that would confirm each in `verify_with`.

## 4. Fetch live prices

Read [pricing.md](references/pricing.md) when pricing. Fetch official prices during this run, save each page under `<out>/pages/`, write `prices.json`, then run `python3 scripts/check_prices.py <out>/prices.json --since <run start>`. Downgrade every entry it does not verify; never call one live. A missing price stays `null`.

## 5. Produce an ordered plan with cost per step

- Separate demonstrated correctness, security and availability fixes from capacity steps. Order steps by the first bottleneck; prefer the smallest configuration, query/index, batching, caching or retention change. A new service needs a demonstrated requirement.
- Write `plan.json` and recheck it with `python3 scripts/capacity_calc.py model.json --plan plan.json`. Missing evidence never ends the plan: add a `"status": "conditional"` step with its `condition`, `"monthly_cost_delta_usd": null` and `"cost_status": "unknown"`. The only valid early stops are target met or over budget; always show 100x outcomes.
- Each step states constraint and source, files or configuration changed, monthly delta and total, next bottleneck, verification, risk and rollback. Keep implementation effort apart from recurring spend.
- Run `python3 scripts/check_artifacts.py --repo <target> --out <out> --since <run start>`. It checks citations, provenance, `deployment.json`, coverage and plan completeness; fix every failure or list it as open in `REPORT.md`.

## Report

Read [reporting.md](references/reporting.md) when writing `REPORT.md`. Give each stage `complete`, `partial` or `blocked` with evidence, and quote the checker's computed coverage status. An independent review of the artifacts is optional; without one, label the report unreviewed.
