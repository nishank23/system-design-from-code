# Full report: stages 1 to 5

Read this only when the user asks for the full report, a costed plan or a scaling roadmap; a default card run follows the fast-path in SKILL.md. Paths (`<skill>`, `<target>`, `<out>`) and stage timing are as SKILL.md defines them. Each stage names the reference to read first; it holds that stage's rules and file formats.

## 1. Read the code and infrastructure

First run `python3 "<skill>/scripts/scan_repo.py" <target> --out <out>`: it lists lines that look like capacity settings (pools, workers, concurrency, timeouts, instance counts, memory, CPU, queues, rate limits, storage) with path, line and quote. They are places to look, not findings: read the code around each one and decide, and look for limits it has no name for.

Read [infra-review.md](infra-review.md) to inventory infrastructure and write `infra-coverage.json` and `deployment.json`, then [code-signals.md](code-signals.md) to trace each critical request or job to the resources it uses. Write `architecture.md`. Code right after a `path:line` citation in `architecture.md` or `REPORT.md` is a quote: copy it verbatim; the checker compares it with the cited lines. Model only components the code uses; each cites `path:line` with a verbatim quote in its `evidence`. Config files prove intent only, not what is running or what it costs.

## 2. Establish traffic and data numbers

- Look for logs, metrics and supplied data first. Every input records value, unit, window, source and status: `measured`, `user-provided`, `documented`, `assumed` or `unknown`. For a measured baseline, the source must also identify the workload and establish the observed peak. Use `user-provided` for a reported peak. Unknown is not zero; a daily average is not a peak.
- For a request-count or rate export (CSV or JSON), run `python3 "<skill>/scripts/ingest_metrics.py" <export> --timestamp <col> --count <col> --bucket-seconds <n>` (`--rate <col>` for a rate column, `--users <col>` for daily active users). Use the export's `workload` column or give `--workload` the scoped export name, directory or traffic column. Copy its `baseline` block with the full `observation` into `<out>/model.json`.
- It refuses under 24 hours of observed buckets as a peak source and reports gaps and non-numeric rows without filling them; carry its warnings into the report.
- For a relative growth target, use the peak for that workload from an actual reading or the user. If neither is available, ask for it or model a named conditional scenario. State the target's modeled limit and the peak to check today. An instrumentation dependency supplies no observed traffic.

## 3. Calculate what breaks at 1x/10x/100x

Read [model-schema.md](model-schema.md), write `<out>/model.json`, then run `python3 "<skill>/scripts/capacity_calc.py" <out>/model.json --format json > <out>/capacity.json`; rerun it after any model change. When `model.json` has `usage_costs`, add `--prices <out>/prices.json`. Give each component a plain `label`, each assumed input its low and high (`ranges`), and set `"sensitivity": true` for the what-if table. A limit must follow from the numbers in its evidence quotes (`limit_factors`), or be marked `documented` or `assumed` (`limit_basis`). Take limits from effective configuration or current provider documentation; [limits.md](limits.md) lists defaults to verify, not account capacity.

## 4. Fetch live prices (full report only)

Read [pricing.md](pricing.md). Fetch official prices during this run, save each page under `<out>/pages/`, write `<out>/prices.json`, then run `python3 "<skill>/scripts/check_prices.py" <out>/prices.json --since <run start>`. A missing price stays `null`. Get each price with `python3 "<skill>/scripts/fetch_prices.py"`: `--provider aws` (bulk feed, streamed) or `--provider azure` (Retail Prices API) with `--service`, `--region` and `--filter <name>=<value>`, or `--url <official page> --id ... --price ... --excerpt "<verbatim text>"` for any other provider. It saves the page, records its hash and fetch time, and prints the entries; never hash a page by hand.

## 5. Produce an ordered plan with cost per step (full report only)

- Order steps by the first bottleneck; keep demonstrated correctness, security and availability fixes separate from capacity steps.
- A step that raises a thread, connection, memory or storage limit declares what provides it and what that costs (`provided_by` in model-schema.md); a limit raised for free on the same hosts is not a plan.
- Write `<out>/plan.json` and recheck it with `python3 "<skill>/scripts/capacity_calc.py" <out>/model.json --plan <out>/plan.json --prices <out>/prices.json` (it prints the plan; `<out>/capacity.json` stays the run without the plan). Missing evidence never ends the plan: add a conditional step. A step that changes a component whose limit is an environment variable's default in the code (`ENV.fetch('WEB_CONCURRENCY') { 2 }`) names each variable: its title sets it (`WEB_CONCURRENCY=4`), or it is conditional on the deployed value with a condition that names it. Always show 100x outcomes.
- Run `python3 "<skill>/scripts/check_artifacts.py" --repo <target> --out <out> --since <run start>`; fix every failure or list it as open in `REPORT.md`.

## Report (full report only)

Read [reporting.md](reporting.md) and write `<out>/REPORT.md` and `<out>/decision.json`, then render `<out>/decision.md` with `decision_card.py`. Coverage status is the checker's computed value, never declared.

After the checks, run `python3 "<skill>/scripts/render_report.py" <out>` to write `report.html`, then end with the "Closing reply" in reporting.md and nothing else.
