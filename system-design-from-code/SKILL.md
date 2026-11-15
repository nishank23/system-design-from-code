---
name: system-design-from-code
description: Plan how an existing codebase and its infrastructure must change to handle growth. Read repository and infrastructure code, establish traffic and data numbers, calculate 1x/10x/100x bottlenecks, fetch live prices, and produce an ordered plan with cost per step. Use for architecture reviews, capacity plans, scaling roadmaps, or cost-at-scale questions when source is available.
---

# System design from code

Produce an evidence-backed scaling plan for this project. Keep configured intent, verified deployment, modelled capacity, measurements, assumptions and unknowns distinct. A capacity model is not a load test.

Write every artifact to one new run directory, `.scale-plan/<UTC timestamp>/` (for example `.scale-plan/20261115T074400Z/`) unless the user names one; it is `<out>` below. Never overwrite a previous run. Only read the target and write artifacts: do not change code, infrastructure, quotas or deployments, and run no load test against production or third parties without explicit permission. Keep secrets out of artifacts.

Each stage names the reference to read first; it holds that stage's rules and file formats.

Record when each stage starts and ends, in UTC, in `<out>/run.json`: `{"stages": [{"stage": "1 read", "start": "2026-11-15T07:44:00Z", "end": "2026-11-15T07:51:30Z"}]}`. Write the times as you go, not from memory at the end; the checker reports each duration.

## Quick mode

When the user asks only what breaks first, or at how many users, and not for prices or a plan, do a quick run: stages 1 to 3 only. Write `model.json`, `capacity.json` and a short `REPORT.md` that says it is a quick run, then run `python3 scripts/check_artifacts.py --repo <target> --out <out> --mode quick`. Skip prices, the plan, `report.html` and the coverage inventory; trace only the paths the model needs. Every rule on evidence, provenance and ranges still applies. End with the quick "Closing reply" in reporting.md, which offers the full run.

## 1. Read the code and infrastructure

First run `python3 scripts/scan_repo.py <target> --out <out>`: it lists lines that look like capacity settings (pools, workers, concurrency, timeouts, instance counts, memory, CPU, queues, rate limits, storage) with path, line and quote. They are places to look, not findings: read the code around each one and decide, and look for limits it has no name for.

Read [infra-review.md](references/infra-review.md) to inventory infrastructure and write `infra-coverage.json` and `deployment.json`, then [code-signals.md](references/code-signals.md) to trace each critical request or job to the resources it uses. Write `architecture.md`. Model only components the code uses; each cites `path:line` with a verbatim quote in its `evidence`. Config files prove intent only, not what is running or what it costs.

## 2. Establish traffic and data numbers

- Look for logs, metrics and supplied data first. Every input records value, unit, window, source and status: `measured`, `user-provided`, `documented`, `assumed` or `unknown`. Unknown is not zero; a daily average is not a peak.
- For a request-count or rate export (CSV or JSON), run `python3 scripts/ingest_metrics.py <export> --timestamp <col> --count <col> --bucket-seconds <n>` (`--rate <col>` for a rate column, `--users <col>` for daily active users) and paste its `baseline` block into `model.json`.
- It refuses under 24 hours of observed buckets as a peak source and reports gaps and non-numeric rows without filling them; carry its warnings into the report.
- Without measurements, ask one focused question when the user can answer; otherwise model named scenarios (for example "launch: 50 req/s") and name the measurement that would replace each. Never write "current load" or "measured" without a measured source.

## 3. Calculate what breaks at 1x/10x/100x

Read [model-schema.md](references/model-schema.md), write `model.json`, then run `python3 scripts/capacity_calc.py model.json --format json > capacity.json`; rerun it after any model change. Give each assumed input its low and high (`ranges`) and set `"sensitivity": true` for the what-if table. Take limits from effective configuration or current provider documentation; [limits.md](references/limits.md) lists defaults to verify, not account capacity.

## 4. Fetch live prices

Read [pricing.md](references/pricing.md). Fetch official prices during this run, save each page under `<out>/pages/`, write `prices.json`, then run `python3 scripts/check_prices.py <out>/prices.json --since <run start>`. A missing price stays `null`. For AWS, `python3 scripts/fetch_prices.py --provider aws --service <code> --region <region> --filter <name>=<value> ... --out <out>` downloads the bulk feed, saves the matching records and prints the entries.

## 5. Produce an ordered plan with cost per step

- Order steps by the first bottleneck; keep demonstrated correctness, security and availability fixes separate from capacity steps.
- Write `plan.json` and recheck it with `python3 scripts/capacity_calc.py model.json --plan plan.json`. Missing evidence never ends the plan: add a conditional step. Always show 100x outcomes.
- Run `python3 scripts/check_artifacts.py --repo <target> --out <out> --since <run start>`; fix every failure or list it as open in `REPORT.md`.

## Report

Read [reporting.md](references/reporting.md) and write `REPORT.md`. Coverage status is the checker's computed value, never declared.

After the checks, run `python3 scripts/render_report.py <out>` to write `report.html`, then end with the "Closing reply" in reporting.md and nothing else.
