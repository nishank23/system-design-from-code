---
name: system-design-from-code
description: Decide how an existing codebase and its infrastructure must change to handle growth. Read repository and infrastructure code, establish traffic and data numbers, calculate 1x/10x/100x bottlenecks, and answer with a decision card; on request, fetch live prices and produce a full report with an ordered plan and cost per step. Use for architecture reviews, capacity plans, scaling roadmaps, or cost-at-scale questions when source is available.
---

# System design from code

Produce an evidence-backed scaling decision for this project. Keep configured intent, measurements, assumptions and unknowns distinct. A capacity model is not a load test.

**Paths.** `<skill>` is the directory that holds this `SKILL.md`; run every script as `python3 "<skill>/scripts/<name>.py"`. `<target>` is the repository analysed, and the working directory for every command. `<out>` is `<target>/.scale-plan/<UTC timestamp>`: one new run directory, `.scale-plan/<UTC timestamp>/` inside the target (for example `.scale-plan/20261115T074400Z/`), unless the user names one. Never overwrite a previous run. Only read the target and write artifacts: change no code, infrastructure or deployment, and run no load test against production or third parties without permission. Keep secrets out of artifacts.

Record when each stage starts and ends, in UTC, in `<out>/run.json`: run `python3 "<skill>/scripts/stage.py" start "<stage>" --out <out>` as a stage begins and `python3 "<skill>/scripts/stage.py" end "<stage>" --out <out>` as it ends (stages `1 read`, `2 traffic`, `3 calculate`), so no time is written by hand. The file is `{"stages": [{"stage": "1 read", "start": "2026-11-15T07:44:00Z", "end": "2026-11-15T07:51:30Z"}]}`.

For the full report, a costed plan or a scaling roadmap, read [full-report.md](references/full-report.md) and follow it instead of the section below.

## Default run: one decision card

Unless the user asks for the full report or a costed plan, run stages 1 to 3 only and answer with a decision card. Everything a card run needs is in this section: read no reference, no script source and no `--help`. Read model-schema.md only when the run models `baseline.users`, a `curve`, a `cache`, a `batch` load, or needs more than one card. Every rule on evidence, provenance and ranges still applies; skip prices, the plan, `REPORT.md` and the coverage review.

### Default card fast-path

1. `python3 "<skill>/scripts/scan_repo.py" <target> --out <out> --bootstrap --brief`. It writes starter `run.json`, `deployment.json` and `infra-coverage.json` (never write those yourself) and prints one line per candidate setting: `path:line setting=value | quote`. Candidates are places to look, not findings: read the code around the ones on the request path, and any metrics, logs or exports in the repository.
2. Write `<out>/model.json`. For a relative target, multiply the measured peak for the same workload and window, or the peak the user supplied. For timestamped CSV or JSON counts, run `python3 "<skill>/scripts/ingest_metrics.py" <export> --timestamp <col> --count <col> --bucket-seconds <n>`. Use `--rate` for requests per second. Supply a single series with a `workload` column, or use `--workload` to name the service or route identified by the export filename, directory or traffic column. Copy the complete accepted `baseline`, including its `observation`. A telemetry dependency, instrumentation or a latency chart alone supplies no traffic rate. If the peak is missing, ask for it when possible. Otherwise label any numeric input as a hypothetical scenario with status `assumed` or `unknown`. Keep the target conditional. Use the user's scenario or multiplier, defaulting to `"10x"` and saying so. This example assumes the user supplied 20 rps.

```json
{
  "name": "items-api",
  "target": "10x",
  "baseline": {"load": 20, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second",
               "status": "user-provided", "source": "user reported 20 requests per second at peak"},
  "components": [
    {"name": "app db pool", "label": "database connection pool", "type": "concurrency",
     "limit": 40, "limit_basis": "evidence", "limit_factors": [4, 10],
     "per_request": 1, "hold_ms": 40, "ranges": {"hold_ms": {"low": 20, "high": 80}}, "basis": "assumed",
     "verify_with": "pool checkout time per request at peak",
     "evidence": [{"cite": "Dockerfile:6", "quote": "\"--workers\", \"4\""},
                  {"cite": "app/db.py:6", "quote": "pool_size=10, max_overflow=0"}]}
  ]
}
```

   - Use `baseline.status: measured` only when the cited evidence identifies the observed peak value, unit, workload and time window. The checker replays supported exports. A saved JSON peak summary can serve directly as `source` when it identifies the workload, request rate and dated window. For another source, cite lines in a saved log or dashboard result with `source: path:start-end`. Set `observation.workload`, `window_start`, `window_end` and `quote` from those lines, for example `items-api 2026-10-01 to 2026-10-02 observed peak 20 rps`. A Dockerfile can establish a worker count. A dashboard URL alone cannot establish a peak. Use `user-provided` for a peak the user reports, and name the user as the source. Other statuses are `documented`, `assumed` and `unknown`.
   - `type`: `concurrency` (pools, threads, workers: `per_request`, `hold_ms`), `throughput` (rate limits: `per_request` per unit of load), `cpu` (`limit` in vCPUs, `cpu_ms` CPU time per request, never wall time, with `cpu_source` when measured; every process with a CPU limit gets one, citing the limit line, and the checker fails a CPU limit no `cpu` component cites), `memory` or `storage`.
   - `basis` of the inputs: `measured` (no `ranges`), or `assumed`/`theoretical` with `ranges`: a low and high for each guessed `hold_ms`, `cpu_ms`, `per_request` or `hit_ratio`; equal ends only for a count read from the code. A component that is not measured names its `verify_with` measurement. Take an unmeasured `cpu_ms` or `hold_ms` and its range from "Assumed CPU and hold times" in [limits.md](references/limits.md) only when nothing in the repository measures it. A thread or worker holds for its whole request: its `hold_ms` adds up every operation the request runs, and each external call at up to its timeout (`scan_repo.py --kind timeout`), never one row alone. Keep how often a branch runs apart from what it does when taken: code such as `if (req.body.notify) await sendSms(...)` fixes one message per taken branch, but the share of requests that take it is an assumed `per_request` with a range unless a cited measurement supplies it.
   - `limit_basis`: `evidence` when `limit` is the product of `limit_factors` and each factor is a number in an evidence quote (a number an environment lookup falls back to, such as `ENV.fetch('WEB_CONCURRENCY') { 2 }`, is only the code's default: cite where the deployment sets the variable, or the card is `measure first`); `documented` with `source_url` and `checked` (YYYY-MM-DD); or `assumed`.
   - `evidence`: `cite` is `path:line` or `path:start-end` (at most 40 lines); `quote` is copied verbatim from those lines, at least 8 non-space characters.
   - `label`: the plain words an owner would use (letters and spaces, at most 5 words); the card names components only by label.
   - When requests hold a resource for very different times, give `endpoints` and leave `per_request` and `hold_ms` off the components they use: `"endpoints": [{"name": "GET /reports", "share": 0.3, "components": {"app db pool": {"hold_ms": 180}}}]` (`share` of `baseline.load`, total at most 1; `cpu_ms` for a cpu component).
3. `python3 "<skill>/scripts/capacity_calc.py" <out>/model.json --format json --emit-card <out>/decision.draft.md > <out>/capacity.json`. Rerun it after any model change; never edit `capacity.json`.
4. Copy the draft to `<out>/decision.md`. The card names the component with the highest utilization in `capacity.json` at the requested `target`, including when traffic and data grow independently. Keep its decision, Why and Cost. A concrete capacity proposal in `next.json` or the first plan step can also supply the remaining fields. Replace only the `<fill: ...>` fields:
   - **Change:** `change a setting`: `path:line`, `setting`, old value, new value, each in backticks. `add capacity`: the exact resource. `change the code`: the `path:line` of the code and what changes there.
   - **Check first:** give the live measurement, its source or instrumentation, observation window and threshold. For unknown traffic, keep the modeled limit at the target in **Why** and today's measurement threshold in **Check first**. With a 25 rps limit and 10× traffic growth, a peak of 2.5 rps today reaches that limit at the target.
   - **Next limit after this:** write the change as a one-step plan in `<out>/next.json` (`{"steps": [{"step": 1, "title": "...", "changes": {"<component name>": {"limit": 100}}, "monthly_cost_delta": null, "cost_status": "unknown"}]}`), run `python3 "<skill>/scripts/capacity_calc.py" <out>/model.json --plan <out>/next.json`, and copy the label and break point of its new first failure. If that still fails at the target, add "not enough for the target".
   - **Cost:** for a billed setting, record its current and proposed billed counts in the component's `provided_by` (`existing_count`, `count`, `units_per_host`). Link its `price_ref` to the applicable verified rate in the step's `price_refs`. At a flat monthly rate, moving from 25 to 100 units at USD 0.50 costs an extra USD 37.50 per month. The checker compares the declared `monthly_cost_delta` with the calculated amount. Use `unknown` when the quantities or rate lack evidence. A verified zero rate or a setting that fits on already-paid hosts can establish zero. Rerun `--emit-card` after recording the evidence in `next.json` or step 1 of `plan.json`.
5. If an earlier run sits next to `<out>`, run `python3 "<skill>/scripts/compare_runs.py" <out>` and add its "Since last run:" line as a 7th line.
6. `python3 "<skill>/scripts/check_artifacts.py" --repo <target> --out <out> --mode card`. It reports every failure in one pass, each saying what to change: fix them all, then run it once more.

Choose `measure first` whenever today's load is assumed or unknown. Also measure first when an assumed range changes the first failure, target readiness or fix (`capacity.json` `robustness`), when an unmeasured first failure's low end is at or below today's load, or when its limit comes from an environment variable's fallback. Choose `keep` when every component stays under the warn level at the target, including the low end of every range. Otherwise choose `change the code` when one endpoint holds at least half the failing component's demand, or `change a setting` or `add capacity` as applicable.

If `--emit-card` prints `error: no card draft`, write the card by hand, at most 150 words; an `assumed` limit cites no file and says "assumed", a `documented` one gives its `source_url`:

```markdown
## Decision: <keep | change a setting | add capacity | change the code | measure first>
- **Why:** <label> breaks first at <break point as capacity_calc.py prints it>; the target is <target load>. `<path:line>` sets `<quoted text>`.
- **Change:** `<path:line>` `<setting>` from `<old value>` to `<new value>` (for keep: none)
- **Cost:** <verified monthly delta | unknown>
- **Check first:** <one measurement the running system already gives, and how to read it>. <Above or below a number> means <the decision reverses>.
- **Next limit after this:** <label> at <break point>
```

Reply in chat with the card exactly as `decision.md` holds it, then one line: the checker status (`pass`, or `fail` with the failure count) and an offer of the full report (live prices, an ordered plan with the cost of each step, the infrastructure coverage review). No other prose.
