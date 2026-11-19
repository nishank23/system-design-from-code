---
name: system-design-from-code
description: Decide how an existing codebase and its infrastructure must change to handle growth. Read repository and infrastructure code, establish traffic and data numbers, calculate 1x/10x/100x bottlenecks, and answer with a decision card; on request, fetch live prices and produce a full report with an ordered plan and cost per step. Use for architecture reviews, capacity plans, scaling roadmaps, or cost-at-scale questions when source is available.
---

# System design from code

Produce an evidence-backed scaling decision for this project, and the full plan when asked. Keep configured intent, verified deployment, modelled capacity, measurements, assumptions and unknowns distinct. A capacity model is not a load test.

**Paths.** `<skill>` is the directory that holds this `SKILL.md`; run every script as `python3 "<skill>/scripts/<name>.py"`, never `scripts/<name>.py`. `<target>` is the repository analysed, and the working directory for every command. `<out>` is `<target>/.scale-plan/<UTC timestamp>`: write every artifact to that one new run directory, `.scale-plan/<UTC timestamp>/` inside the target (for example `.scale-plan/20261115T074400Z/`), unless the user names one. Pass every artifact by its `<out>/` path. Never overwrite a previous run. Only read the target and write artifacts: do not change code, infrastructure, quotas or deployments, and run no load test against production or third parties without explicit permission. Keep secrets out of artifacts.

Each stage names the reference to read first; it holds that stage's rules and file formats.

Record when each stage starts and ends, in UTC, in `<out>/run.json`. Run `python3 "<skill>/scripts/stage.py" start "<stage>" --out <out>` as a stage begins and `python3 "<skill>/scripts/stage.py" end "<stage>" --out <out>` as it finishes (for example stage `1 read`); it appends the current UTC time, so no time is written by hand or from memory. The file is `{"stages": [{"stage": "1 read", "start": "2026-11-15T07:44:00Z", "end": "2026-11-15T07:51:30Z"}]}`; the checker reports each duration.

## Default run: one decision card

Unless the user asks for the full report or a costed plan, run stages 1 to 3 only and answer with a decision card.

- Set `target` in `model.json` to the load the decision is for: the scenario or multiplier the user named. Without one, ask one question when the user can answer; otherwise use `"10x"` and say so in the card.
- Follow the fast-path below. Read [model-schema.md](references/model-schema.md) or "Decision card" in [reporting.md](references/reporting.md) only when the run models `baseline.users`, a `curve`, a `cache`, a `batch` load, or needs more than one card.
- Run `python3 "<skill>/scripts/check_artifacts.py" --repo <target> --out <out> --mode card`. Fix every failure.
- If an earlier run sits next to `<out>`, run `python3 "<skill>/scripts/compare_runs.py" <out>` and copy its "Since last run:" line into the card.
- Skip prices, the plan, `REPORT.md`, `report.html`, `architecture.md`, `deployment.json` and the coverage inventory; trace only the paths the model needs. Every rule on evidence, provenance and ranges still applies.
- Reply with the card, as the "Closing reply" in reporting.md says, and nothing else.

### Default card fast-path

1. `python3 "<skill>/scripts/scan_repo.py" <target> --out <out> --bootstrap`, then read the code around each candidate the critical path uses (stage 1). `--bootstrap` writes starter `<out>/run.json`, `<out>/deployment.json` (unverified, spend unknown) and `<out>/infra-coverage.json` (every discovered infrastructure file, unread); never write those from scratch.
2. Write `<out>/model.json` in this shape:

```json
{
  "name": "items-api",
  "target": "10x",
  "baseline": {"load": 20, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second",
               "status": "assumed", "source": "scenario: 20 requests per second at peak"},
  "components": [
    {"name": "app db pool", "label": "database connection pool", "type": "concurrency",
     "limit": 40, "limit_basis": "evidence", "limit_factors": [4, 10],
     "per_request": 1, "hold_ms": 40, "ranges": {"hold_ms": {"low": 20, "high": 80}}, "basis": "assumed",
     "evidence": [{"cite": "Dockerfile:6", "quote": "\"--workers\", \"4\""},
                  {"cite": "app/db.py:6", "quote": "pool_size=10, max_overflow=0"}]}
  ]
}
```

   - `type`: `concurrency` (pools, threads, workers: needs `per_request` and `hold_ms`), `throughput` (rate limits: `per_request` per unit of load), `cpu` (a CPU quota: `limit` in vCPUs, `cpu_ms` CPU time per request, never the request's wall time), `memory` or `storage`.
   - Any process with a CPU limit gets a `cpu` component. Without CPU telemetry, `cpu_ms` is `assumed` with `ranges.cpu_ms` and a `verify_with` CPU measurement; with it, `basis` `measured` and `cpu_source`. See "CPU" in model-schema.md for background work on the same quota.
   - `limit_basis`: `evidence` when the limit is the product of `limit_factors` and each factor is a number in an evidence quote; `documented` with `source_url` and `checked` (YYYY-MM-DD); or `assumed`.
   - `ranges`: a low and high for every assumed `hold_ms` or `per_request`; it needs `basis` `assumed` or `theoretical`.
   - `evidence`: each `cite` is `path:line` or `path:start-end` (at most 40 lines), and its `quote` is copied verbatim from those lines (at least 8 non-space characters).
   - `label`: the plain words an owner would use; the card names components only by label.
3. `python3 "<skill>/scripts/capacity_calc.py" <out>/model.json --format json --emit-card <out>/decision.draft.md > <out>/capacity.json`. Rerun it after any model change.
4. Copy `<out>/decision.draft.md` to `<out>/decision.md`. The draft already holds the decision, the Why line (label, break point, citation or basis), the Cost and, after an earlier run, the Since last run line: leave those as they are. Replace only the `<fill: ...>` fields:
   - **Change:** for `change a setting`, `path:line`, `setting`, old value, new value, each in backticks; for `add capacity`, the exact resource. `keep` and `measure first` drafts already say `none`.
   - **Check first:** one measurement and the number that reverses the decision.
   - **Next limit after this:** write the change as a one-step plan in `<out>/next.json`, run `python3 "<skill>/scripts/capacity_calc.py" <out>/model.json --plan <out>/next.json`, and copy the label and break point of its new first failure. A `keep` draft already has it.

   If `--emit-card` prints `error: no card draft`, write the card by hand in the same shape. The draft is these 6 lines (plus `- **Since last run:** ...` as a 7th when `compare_runs.py` has one):

```markdown
## Decision: <keep | change a setting | add capacity | change the code | measure first>
- **Why:** <label> breaks first at <break point as capacity_calc.py prints it>; the target is <target load>. `<path:line>` sets `<quoted text>`.
- **Change:** `<path:line>` `<setting>` from `<old value>` to `<new value>` (for keep: none)
- **Cost:** <USD 0.00 per month for a setting change | unknown>
- **Check first:** <one measurement the running system already gives, and how to read it>. <Above or below a number> means <the decision reverses>.
- **Next limit after this:** <label> at <break point>
```

   - How the draft decides: `keep` when every component stays under the warn level at the target, at the low end of every range too; `measure first` when an assumed range changes the first failure, whether the target is met or the best fix (`capacity.json` `robustness`), or when the first failure's low end is at or below today's load (then Check first names no load test); otherwise `change a setting`, `add capacity` or `change the code`. The draft picks a setting or capacity; switch to `change the code` when cutting demand is the smaller change (Change then gives the `path:line` of the code and what changes there).
   - For `measure first`, Change is `none` and Cost is `USD 0.00 per month`, and Check first gives the deciding metric, where to read it (or what to instrument), the window, and the threshold the draft prints. A wide range that changes none of those three keeps the concrete action.
   - At most 150 words. An `assumed` limit cites no file and says "assumed"; a `documented` one gives its `source_url`.
   - When the next limit still fails at the target, say so ("not enough for the target") or add a card for it; the checker applies `<out>/next.json` to tell.
   - Model `endpoints` (see model-schema.md) when requests hold a resource for very different times, such as a slow external call inside a database transaction. When one endpoint has at least half of a component's demand, the draft names it; weigh cutting its hold time or calls against raising the limit.

Stages 4 and 5 and the Report section are for the full report: run them only when the user asks for the full report, a costed plan or a scaling roadmap.

## 1. Read the code and infrastructure

First run `python3 "<skill>/scripts/scan_repo.py" <target> --out <out>`: it lists lines that look like capacity settings (pools, workers, concurrency, timeouts, instance counts, memory, CPU, queues, rate limits, storage) with path, line and quote. They are places to look, not findings: read the code around each one and decide, and look for limits it has no name for.

Read [infra-review.md](references/infra-review.md) to inventory infrastructure and write `infra-coverage.json` and `deployment.json`, then [code-signals.md](references/code-signals.md) to trace each critical request or job to the resources it uses. Write `architecture.md`. Model only components the code uses; each cites `path:line` with a verbatim quote in its `evidence`. Config files prove intent only, not what is running or what it costs.

## 2. Establish traffic and data numbers

- Look for logs, metrics and supplied data first. Every input records value, unit, window, source and status: `measured`, `user-provided`, `documented`, `assumed` or `unknown`. Unknown is not zero; a daily average is not a peak.
- For a request-count or rate export (CSV or JSON), run `python3 "<skill>/scripts/ingest_metrics.py" <export> --timestamp <col> --count <col> --bucket-seconds <n>` (`--rate <col>` for a rate column, `--users <col>` for daily active users) and paste its `baseline` block into `<out>/model.json`.
- It refuses under 24 hours of observed buckets as a peak source and reports gaps and non-numeric rows without filling them; carry its warnings into the report.
- Without measurements, ask one focused question when the user can answer; otherwise model named scenarios (for example "launch: 50 req/s") and name the measurement that would replace each. Never write "current load" or "measured" without a measured source.

## 3. Calculate what breaks at 1x/10x/100x

For the full report, read [model-schema.md](references/model-schema.md) (a default card run follows the fast-path above), write `<out>/model.json`, then run `python3 "<skill>/scripts/capacity_calc.py" <out>/model.json --format json > <out>/capacity.json`; rerun it after any model change. When `model.json` has `usage_costs`, add `--prices <out>/prices.json`. Give each component a plain `label`, each assumed input its low and high (`ranges`), and set `"sensitivity": true` for the what-if table. A limit must follow from the numbers in its evidence quotes (`limit_factors`), or be marked `documented` or `assumed` (`limit_basis`). Take limits from effective configuration or current provider documentation; [limits.md](references/limits.md) lists defaults to verify, not account capacity.

## 4. Fetch live prices (full report only)

Read [pricing.md](references/pricing.md). Fetch official prices during this run, save each page under `<out>/pages/`, write `<out>/prices.json`, then run `python3 "<skill>/scripts/check_prices.py" <out>/prices.json --since <run start>`. A missing price stays `null`. Get each price with `python3 "<skill>/scripts/fetch_prices.py"`: `--provider aws` (bulk feed, streamed) or `--provider azure` (Retail Prices API) with `--service`, `--region` and `--filter <name>=<value>`, or `--url <official page> --id ... --price ... --excerpt "<verbatim text>"` for any other provider. It saves the page, records its hash and fetch time, and prints the entries; never hash a page by hand.

## 5. Produce an ordered plan with cost per step (full report only)

- Order steps by the first bottleneck; keep demonstrated correctness, security and availability fixes separate from capacity steps.
- A step that raises a thread, connection, memory or storage limit declares what provides it and what that costs (`provided_by` in model-schema.md); a limit raised for free on the same hosts is not a plan.
- Write `<out>/plan.json` and recheck it with `python3 "<skill>/scripts/capacity_calc.py" <out>/model.json --plan <out>/plan.json --prices <out>/prices.json` (it prints the plan; `<out>/capacity.json` stays the run without the plan). Missing evidence never ends the plan: add a conditional step. Always show 100x outcomes.
- Run `python3 "<skill>/scripts/check_artifacts.py" --repo <target> --out <out> --since <run start>`; fix every failure or list it as open in `REPORT.md`.

## Report (full report only)

Read [reporting.md](references/reporting.md) and write `<out>/REPORT.md` and `<out>/decision.md`. Coverage status is the checker's computed value, never declared.

After the checks, run `python3 "<skill>/scripts/render_report.py" <out>` to write `report.html`, then end with the "Closing reply" in reporting.md and nothing else.
