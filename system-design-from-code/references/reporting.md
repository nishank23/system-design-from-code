# Report contract

Read when writing the final artifacts. The default run ends in a decision card (`decision.md`); `REPORT.md`, `report.html`, prices and the plan are written only when the user asks for the full report or a costed plan. Persist what a run produced even when stages block; never present planned checks as completed evidence.

## Artifacts

In the run directory (`.scale-plan/<UTC timestamp>/` unless the user names one) a default run writes `model.json`, `capacity.json`, `decision.json`, `decision.md` and, through the checker, `checks.json`. A full report also writes `architecture.md`, `infra-coverage.json`, `deployment.json`, `model.json`, `capacity.json`, `prices.json` (with saved pages under `pages/`), `plan.json` and `REPORT.md`. If a stage cannot produce a valid artifact, record its absence and reason. `capacity.json` is the calculator's output for the final `model.json`, never edited by hand. `python3 "<skill>/scripts/check_artifacts.py" --repo <target> --out <out>` then writes `<out>/checks.json`. Pass it the run directory itself as `--out`: given a parent folder it exits 2 and names the newest run.

Use the skill's scripts for every calculation, check and rendering step (`card_run.py`, `stage.py`, `scan_repo.py`, `ingest_metrics.py`, `capacity_calc.py`, `fetch_prices.py`, `check_prices.py`, `check_artifacts.py`, `compare_runs.py`, `compare_options.py`, `decision_card.py`, `render_report.py`). Do not write your own scripts or reimplement theirs; if one cannot do what a step needs, record that as a blocker. Write no sensitivity or costing file either: `"sensitivity": true` in `model.json` puts the what-if table in `capacity.json`, and usage rows there hold the cost per scenario and per price tier.

## Agent follow-ups with saved measurements

Keep the same workload, service, environment, proposal and target across turns unless the user changes one. Start each turn in a fresh sibling directory. Never use the closest directory alone. Inspect the last checked card and confirm its scope. Look for CSV headers, dated route summaries and service CPU windows under the repo's metrics or operations directories. Ignore generated runs. Confirm the selected service, interval, request units, bucket duration, replica coverage and environment with the user or deployment evidence. A file's existence does not establish its scope. Keep raw measurements separate from the agent's mapping and assumptions.

For supported requests, add the following options to the usual `traffic` command after `start`. The agent supplies these arguments. No credentials or developer-written model are needed. Use the real workload label in place of the example. Run `draft`, review the result and use `finish` directly for these imports. It completes the supported measurement fields. If a check fails, resolve its cause before reporting a decision.

- First turn with no demand data, use `--service api --environment prod --workload shop --handler app/views.py:12 --target 10x --proposal "shorten search checkouts"` when only a handler is established. Use the normal source model instead when a defensible ceiling and demand range are available.
- When the export arrives, repeat the same service, environment and workload options. Replace the handler option with `--metrics metrics/requests.csv --route-peak metrics/route_peak.json`. For CPU, use the Compose service and its exact handler citation as the workload, e.g. `--service web --environment prod --workload app/main.py:9 --peak-rps 60 --cpu-observation metrics/cpu.json`. Use only a peak the user supplied or a validated series. Calibration windows can differ from peak traffic.
- For an explicit hypothetical, repeat the route import and add e.g. `--mix '{"GET /find":0.2,"GET /item":0.8}'` with every active route. This replays the same exports, changing only shares and assuming unchanged mean holds. Do not use the scenario as observed improvement. Use `--proposal-answer` for an optional reasoning note in `model.json` only. Checks flag common conflicting claims. Free text cannot establish capacity or authorize a rollout. Keep it out of `decision.json`, Markdown and HTML. For an older card with an `interpretation` field, regenerate the draft and finish in a fresh run.
- A matching checked run supplies the target and proposed change. Use `--previous <directory>` to pin the relevant sibling when several match. New imports verify its recorded file hashes and compare workload, service, environment, units, rate basis and known bucket lengths. Older runs without scope still support explicit inspection. Use `compare_runs.py OLD NEW --format json` and explain any incomparable basis. Name the one fact that moved the conclusion and keep the generated comparison line.
- If routing is unfamiliar, inspect the handler registration, imported engine, checkout and queries directly. For a direct Python checkout pass `--trace '{"GET /find":"app/views.py:13","GET /item":"app/views.py:25"}'` pointing at each function definition. The agent establishes registration and the checker replays the checkout. For unsupported workers, use the regular model with direct source citations and keep unverified demand assumed. If two engines remain possible, ask which engine served the export, then use `--pool path/to/db.py:engine`. Never guess a mapping or silently replace a failed measurement.

## Compare proposals

After a checked HTTP card, run `python3 "<skill>/scripts/compare_options.py" --repo <target> --run <out> --workers 8 --pool-size 25` with the proposed increases. For a measured mix, select the exact exported route and try `--endpoint "GET /search" --query-hold-ms 30 --cache-hit 0.8`. Supply only requested or explicitly labeled scenario values. Query time here means the entire mean checkout after the change. Cache hits bypass checkout and misses retain the original hold. Test eligibility and freshness separately. Never infer a speedup from demand share.

Each alternative starts at the same baseline. Include verified cost estimates only as supplied monthly USD deltas such as `--monthly-usd '{"cache":25}'`. Omit unknowns. Use `--format json` for per-option results and baseline fingerprint. A new card check is required for older runs without a fingerprint. The command replays evidence read-only. It reports the most heavily utilized modeled component at the target. Treat extra slots as configuration until callers, contention, overlapping sessions and reservations support a change. Use the decisive measurement and the card's check before endorsing a trial.

## Standalone source analysis

Run `python3 "<skill>/scripts/card_run.py" analyze --repo <repo> --target 10x --out <new-directory>` on one deployment. The opt-in action uses `source_model.py` to check scanner candidates against a Compose Gunicorn/Flask/SQLAlchemy/Postgres request or a Terraform Python Lambda writing to a provisioned DynamoDB table. It reads literal settings only. It does not compare neighboring runs.

With multiple builds or GET routes, use `--service api --route '/items/<int:item_id>'` or select a literal name in `--interactive`. Use the selected workload's peak. The source path excludes simple literal replies and flags other possible callers for a measured mix or agent review. Service selection never resolves shared database sessions. Scoped `traffic` also accepts `--route` alongside the exact Compose service name. With measured routes use `--pool` instead.

`standalone.py` creates a new UTC directory under the target's `.scale-plan/` when you omit `--out`. Use one of `--peak-rps` for HTTP, `--peak-invocations-per-second` for Lambda, or `--metrics FILE --timestamp COLUMN --bucket-seconds N` with `--count COLUMN` or `--rate COLUMN` for HTTP. Give the workload in a column named `workload` or use `--workload` with the scoped export name or traffic column. The checker replays the original export with `ingest_metrics.py`. Measurement files must be unchanged from HEAD in Git or predate the run outside Git.

`model.json` keeps a missing peak null. Only the matching Python 3.12 sync single-key lookup uses the assumed hold range in `limits.md`. The checkout caller bound describes possible demand, never observed contention. `unmodeled_limits` holds cited settings without sufficient demand evidence to calculate a rate. See `unresolved_inputs` for the required measurements. The checker verifies their citations and limits. A checked measure-first card can still have unknown readiness.

In `--interactive` mode, type `view` to inspect a blocking file or confirm an alternative deployment only after reviewing the whole file. Enter leaves the answer unknown. Review cannot resolve conflicting launch settings by itself. For one sync replica, `--worker-sample FILE` accepts a repository JSON observation with `workload` equal to the handler citation printed by the command, a dated `window` such as `2026-11-01T12:00:00Z/PT5M`, target `rps`, `workers`, `mean_worker_ms`, `dispatch_queue_ms`, `downstream_queue_ms`, and fractions `cpu_utilization` and `database_utilization` from that window. Only a supported intervention produces `next.json`. The CLI never applies the change.

`infra-coverage.json` distinguishes automated source inspection from human review. Ambiguous launches and required unread files leave the run pending with a nonzero exit and no checked card. Resolve the named sources and use a new output directory.

### Measured routes

`observations.py` imports one measured Flask workload. Use `--metrics metrics/requests.csv --route-peak metrics/route_peak.json`. The defaults are `ts`, `requests` per bucket, and the dated route window length in seconds. The original series must cover at least a day. The breakdown must match the same workload and busiest bucket. Each route supplies `requests_per_second` and `db_connection_hold_ms_mean`. Route totals must match within 1e-9 relative tolerance. A gap stops the run and reports the missing rate. Select an ambiguous engine with `--pool app/db.py:engine` or use guided review. One bounded, zero-overflow pool serves the selected routes. The checker replays both exports, hashes and source mapping. Confirm the actual pool scope and profile the dominant query before forecasting an improvement.

Zero-rate routes still need a matching handler and valid hold measurement. They contribute no demand. The importer maps Flask method and path to the imported engine, the checkout and its queries. It treats typed Flask parameters and named APM parameters as the same path segment. Each database handler must execute its queries on one directly checked-out connection. A direct GET returning only a literal string may contribute traffic with no checkout. Include it with zero hold if counted in the peak. The checkout hold covers the whole request's use of that connection, even when it executes multiple statements.

### Measured service CPU

For a Compose service with a literal `cpus` limit, run once to find the handler citation. During a steady low-load replay of that handler, sample the service containers' cumulative CPU seconds and successful request counts at the same two instants. Sum deltas across the configured replicas once. Exclude the database and load generator. Request latency, connection hold time and host utilization use different scopes.

Pass the saved export with `--cpu-observation metrics/cpu.json`. For example, one service replica at one vCPU could record the following window.

```json
{
  "service": "api", "scope": "service", "workload": "app/main.py:9",
  "replicas": 1, "vcpu_per_replica": 1,
  "windows": [
    {"window": "2026-12-01T11:00:00Z/2026-12-01T11:00:10Z",
     "cpu_seconds": 1, "successful_requests": 1000, "errors": 0, "dropped": 0}
  ]
}
```

For cumulative samples put `cpu_seconds` and `successful_requests` inside both `before` and `after` objects in place of the two totals. On Linux with cgroup v2, divide each service container's `cpu.stat` value for `usage_usec` by 1,000,000 to get CPU seconds. Count completions for the same workload across those replicas. Discard captures spanning a process restart or replica change. Keep errors and drops as whole window counts.

Use disjoint intervals. A counter reset within or between windows invalidates the input. Windows with errors, drops or more than 50% CPU utilization are excluded. With no clean window the estimate stays assumed. The importer divides 1,000 times total accepted CPU seconds by total accepted successes. The model records observed requests/s and sample spread separately. Its peak projection assumes the same service CPU milliseconds per successful request as at low load, including incidental work. The checker replays the source file named by `cpu_source` and compares the accepted and excluded windows.

## Decision card

Author cards in `decision.json` using the draft from `card_run.py draft`. For the standalone workflow, `capacity_calc.py --emit-card <out>/decision.draft.json` writes the same draft, and `python3 "<skill>/scripts/decision_card.py" <out>/decision.json` renders it after editing. The checker validates the fields and requires an exact match with the rendered Markdown. Each card is at most 150 words, in exactly this shape:

```markdown
## Decision: change a setting
- **Why:** database connection pool breaks first at 1000 rps; the target is 2000 rps (100x the user-provided baseline of 20 rps). At the assumed 40 ms, the target needs 80 slots. 4 pools of 25 supply 100. 1 replica × 4 workers × 10 slots = 40 configured connections. Per-worker checkout bound: 50 × 1 + 0 = 50 (200 simultaneous across all workers). Sample: 10 checked out, 40 waiting (`checkout-sample.json:1`). Database budget 250 less 10 reserved = 240 across 4 pools. `app/db.py:6` sets `pool_size=10, max_overflow=0`.
- **Change:** `app/db.py:6` `pool_size` from `10` to `25`
- **Cost:** unknown
- **Check first:** peak waiters with all ten slots checked out from SQLAlchemy pool instrumentation per worker over the peak hour. At most 0 waiters, keep the current setting.
- **Next limit after this:** database connection pool at 2500 rps
```

**Decision** is one of `keep`, `change a setting`, `add capacity`, `change the code`, `measure first`, read from `capacity.json` at the model's `target`:

| The card's component at the target | Decision |
|---|---|
| Every modelled component stays under the warn level, at the low end of every assumed range too | `keep` |
| A queue or dominant endpoint lacks evidence for a remedy | `measure first`. Keep the bottleneck and calculated demand. |
| It is at or above the warn level, or fails, with a supported action | `change a setting`, `add capacity` or `change the code` |
| It has an assumed input whose range spans the target: it fails at the low end and holds at the high end | `measure first`, and nothing else |
| A proposed pool increase lacks reachable callers or downstream headroom | `measure first` with the per-worker checkout or database budget measurement |
| The baseline load is `assumed` or `unknown` | `measure first` on every card. State the conditional target's modeled limit in **Why** and today's threshold in **Check first**. For a 10× target and a 25 rps limit, measure whether today's peak reaches 2.5 rps. |
| The low end of the first failure's range is at or below today's load, and its inputs are not `measured` | `measure first` on the first card, and nothing else |
| An assumed range changes what the target asks for: which component fails first, whether the target is met, or the best fix (`capacity.json` `robustness.action_changes`) | `measure first` on the first card, and nothing else |

Ranges can change the diagnosis or the remedy. When all plausible inputs agree, keep the supported decision. Measured demand alone can establish overload while the cause remains unknown. **Check first** then names a measurement the running system already gives (connections in use, queue latency, a metric or log line), never a load test, and the threshold that confirms or clears the problem ("above 35 of 40 confirms it; under 20 clears it").

- **Names:** call a component by its `label` in `model.json`, the plain words an owner would use ("database connection pool"), never by the model's own name.
- **Why:** name the component and give its break point as `capacity_calc.py` gives it, then where the limit comes from. The generator selects the component with the highest utilization in `target.components`. Equal utilization favors the overall first failure. When traffic and data grow independently, give the limit at those factors. The report headline still uses the shared-growth `first_failure`.
  - With `baseline.users`, break points are in active users only, to two significant figures, in the calculator's words: "between 540,000 and 2,200,000, most likely 1,100,000 active users" for a range, "about 1,100,000 active users" for a point. `capacity_calc.py` prints this wording for every component under "Card wording"; copy it. No rps or other rate anywhere on the card.
  - Without it, the break point as printed (`1000 rps`, or both ends of its range: `500 rps to 2000 rps`).
  - A storage limit is given in GB (`100 GB`) and, with `baseline.users`, the people that fill it.
  - Where the limit comes from: for a limit read from the code, one citation, the `path:line` and the quoted text there, each in backticks. For a `documented` limit, its `source_url` and no file. For an `assumed` limit, the word "assumed" and no file.
- **Change:** for `change a setting`, the `path:line`, the `setting`, its `old value` and the `new value`, each in backticks; the old value must be on that line. For `add capacity`, the exact resource to add (type, size, count). For `change the code`, the `path:line` of the code to change, in backticks, and what changes there ("move the payment call out of the transaction"). For `keep`, `none`.
- **Cost:** for a setting change, calculate the difference between the monthly bills at the current and proposed unit counts. Use the changed component's `provided_by` and its verified `price_ref` in `plan.json` or `next.json`. Report `unknown` if the quantities or applicable rate lack evidence. A verified zero rate for those units or enough capacity on already-paid hosts can establish zero. Fetch a price only when the user wants the cost.
- **With a plan:** when `plan.json` exists, the first card and step 1 are the same change: the same component, the new limit step 1 sets (for a setting, the limit its new value gives), and step 1's monthly cost. A card that says "free" beside a plan that buys a host fails.
- **Check first** names the measurement, its source or instrumentation, the observation window, and the threshold when the model can calculate one. Keep the draft's structured `outcome` when ranges affect the decision. The checker recalculates it and verifies any action or additional measurements required after crossing the threshold. Joint changes without a single threshold leave it null. Name what to instrument if the repository sends nothing to the named metrics tool. For assumed CPU time, use the measurement that replaces it, such as container CPU seconds per request at peak.
- When reading an exporter or dashboard, `check_first.metric` gives `name`, the exact published series or family, and `evidence`, the repository `{ "cite": "path:line", "quote": "..." }` entries for the registration or enabled collector and any cited scrape route and port. Include the configured prefix in the name. For unverified feature flags, list them in `flags` and describe how to collect the same measurement in `fallback`. For Mastodon request timings, cite the detailed web collector, check `MASTODON_PROMETHEUS_EXPORTER_ENABLED` and `MASTODON_PROMETHEUS_EXPORTER_WEB_DETAILED_METRICS`, and check `MASTODON_PROMETHEUS_EXPORTER_LOCAL` when using the in-process server. Timing Rack request entry and exit in logs is a fallback.
- **Next limit after this:** the component that fails first once the change is made, with its break point. To find it, write the change as a one-step plan in `<out>/next.json` and run `python3 "<skill>/scripts/capacity_calc.py" <out>/model.json --plan <out>/next.json`. For `keep`, the first failure itself. When a component still fails at the target after the change, the card says so ("not enough for the target") or a further card takes it on; the checker applies `next.json`, or reads the component named here, to tell.
- **Driving endpoint.** Name the dominant route and distinguish attribution from avoidable work. Preserve the calculated `queue` and `check_first` fields. At the same mix, profile mean task execution excluding demonstrably removable work. Remaining time must fall strictly below the headroom boundary. Equality at raw saturation leaves no spare service. Check CPU, downstream limits and retries before testing more consumers. Additional web workers cannot drain a separate queue.
- **Source-backed change.** For example, if the route renders an unused preview, add `"avoidable_work":{"endpoint":"POST /publish","cite":"tasks.py:17","quote":"render_preview(article)","description":"remove the unused preview render"}` to its component. Trace the result to confirm it is unused. The checker verifies the quotation and binds the change to the endpoint. The causal interpretation remains the agent's responsibility. Leave cost and next limit unknown and omit `next.json` without a measured effect.
- **Measured effect.** For measured concurrency, add `comparison` inside `avoidable_work` with a repository `cite` and verbatim JSON `quote` from before the run. The observation must give the same `component`, `endpoint`, `change` (the description), dated `window`, and mean per-use `before_ms` and `after_ms`. Compare equivalent workloads. Only project the resulting weighted component `hold_ms` in `next.json`. A hypothetical duration stays in a separate scenario and cannot establish the next limit.
- Keep the draft's `work` in **Why**. It shows one endpoint's contribution to the card's resource. The capacity output includes the target breakdown across all modeled resources.
- **Since last run:** for scoped imports, use the linked checked run. For legacy cards, use the previous sibling when available. Keep the line `python3 "<skill>/scripts/compare_runs.py" <out>` prints, copied as it is. It exits 1 when there is no earlier run; then leave the line out. When the target changed, the line starts with the edit ("target 10x (200 rps) -> 100x (2000 rps)") and says whether capacity at the new target is unchanged; when the runs measure load differently it says they are not comparable.
- **Sign-off against an approved run:** `python3 "<skill>/scripts/compare_runs.py" --baseline <approved run> <out> --format json` checks that both runs measure the same workload (`load_kind`, `load_unit`, `rate_basis`), reports a target edit apart from capacity changes (each component's status at each run's own target, and both models at the new target as the same absolute load), and lists the evidence gaps that block sign-off. It exits 3 when the runs are not comparable and 1 when a component got worse at the agreed target; `sign_off_ready` is true only with no regression and no gap.

Add up to two further cards, ranked, only for independent decisions about other components; never a second card for the same component, and never a further `keep`. State a number of users only when `baseline.users` supplies one.

`check_artifacts.py` checks every card: the decision against `capacity.json`, the break point and its wording against the calculator, the label, the quote against the cited lines, the old value against the cited line, the cost against the verified prices, the first card against plan step 1, a change that leaves the target unmet, the driving endpoint, the "Since last run" line against `compare_runs.py`, and the 150 words.

### Manual card example

For the threaded Postgres fixture:

```json
{
  "cards": [
    {
      "decision": "change a setting",
      "component": "app DB connection pool",
      "label": "database connection pool",
      "break_point": "1000 rps",
      "context": "the target is 2000 rps (100x the user-provided baseline of 20 rps). At the assumed 40 ms, the target needs 80 slots. 4 pools of 25 supply 100.",
      "conditional": false,
      "evidence": {
        "cite": "app/db.py:6",
        "quote": "pool_size=10, max_overflow=0"
      },
      "change": {
        "path": "app/db.py:6",
        "setting": "pool_size",
        "old": 10,
        "new": 25
      },
      "cost": {
        "currency": "USD",
        "amount": null
      },
      "check_first": {
        "what": "peak waiters with all ten slots checked out",
        "source": "SQLAlchemy pool instrumentation per worker",
        "window": "the peak hour",
        "threshold": {
          "operator": "at most",
          "value": 0,
          "unit": "waiters"
        },
        "input": null,
        "instrument": null,
        "method": "live",
        "environment": [],
        "outcome": "keep the current setting"
      },
      "next_limit": {
        "status": "known",
        "component": "app DB connection pool",
        "label": "database connection pool",
        "break_point": "2500 rps",
        "shortfall": false
      },
      "pool_note": "1 replica × 4 workers × 10 slots = 40 configured connections. Per-worker checkout bound: 50 × 1 + 0 = 50 (200 simultaneous across all workers). Sample: 10 checked out, 40 waiting (`checkout-sample.json:1`). Database budget 250 less 10 reserved = 240 across 4 pools."
    }
  ]
}
```

## REPORT.md

Written for the full report only. Keep `REPORT.md` to about 3,000 words. Summarise in it and leave the detail in the JSON files, named where a reader needs them: every component row and evidence quote (`model.json`, `capacity.json`), every plan step's full state (`plan.json`), every price record (`prices.json`) and every discovered file (`infra-coverage.json`). Do not paste those files or tables of all their rows into the report.

Start with **For the owner**, before section 1: 3 to 5 plain sentences, no jargon, file paths or multipliers.

- How many active users the system handles today: about N, from `first_failure.break_users`. Without `baseline.users`, write "unknown" and name the one measurement needed; never state or estimate a user number.
- What fails first, in everyday words (what a user would notice), and the first fix with its monthly cost, or "cost unknown".
- How sure the estimate is, repeating the baseline's provenance label: `measured`, `assumed` or `unknown`.

**Ranges.** When `first_failure.assumed_inputs` is not empty, an assumed input drives the first failure, so one number overstates what is known. The headline in section 1 and **For the owner** then give the range: the low and high of `first_failure.break_load_range` as `capacity_calc.py` prints them (for example `500 rps to 2000 rps`), and of `break_users_range` for users ("between about 43,000 and 173,000 active users"); the single value may follow. The checker fails a report that gives only the single point. When `possible_first_failures` lists more than one component, name each as a possible first failure; do not present the first as certain.

The checker reads the whole report for user numbers ("50,000 users", "5k active users"). Without `baseline.users` any such number fails. With it, each must be a count the model gives (today's, a scenario's or a break point's; rounding is fine) and `first_failure.break_users` must appear.

1. **Outcome:** configured architecture, first modeled failure, target and headroom, recommended cost and stop reason. Name `first_failure.component` as written in `model.json` and its absolute break point as `capacity_calc.py` prints it (for example `25 rps`); the checker looks for both. Label each claim measured, documented, modeled, assumed or unknown. With `baseline.users`, add the line "First modeled failure at about N active users" from `first_failure.break_users`, with its status.
2. **Stage status:** each stage `complete`, `partial` or `blocked` with evidence, its artifact, and unresolved work. An independent review of the artifacts is optional; without one, label the report unreviewed.
3. **Current architecture:** environments, resources and critical flows with `path:line` citations. Configured intent versus verified deployment from `deployment.json`; drift unverified unless shown.
4. **Infrastructure coverage:** quote the computed status from `checks.json` (for example `Infrastructure coverage: partial`), discovered versus fully read files, external references, exclusions and their impact.
5. **Load inputs:** each value, unit, window, provenance status and source.
6. **1x/10x/100x:** per scenario, demand, utilization and headroom (default 70%) per component, limit and source, every breach, first failure, uncertainty. With a zero, assumed or unknown baseline, lead with the absolute break point, not a multiplier. Theoretical contention limits name the load test that would confirm them.
7. **Immediate fixes:** demonstrated correctness, security or availability issues, separate from capacity steps.
8. **Ordered plan:** per step: constraint and source, files or configuration changed, fixed monthly delta, cumulative delta, resulting fixed total, usage cost per scenario after the step, new bottleneck, verification, risk, rollback. The plan reaches the largest scenario, or marks remaining steps conditional with their condition. Unknown current spend makes totals and budget compliance unknown. Show fixed cost and usage cost in separate columns and do not add them: recorded spend may already include current usage. With a budget, state `usage_over_budget` (usage cost at the largest scenario against the budget, on its own) next to the fixed-cost budget status.
9. **Prices:** region, SKU, unit, currency, fetch time, source, quantities, known subtotal versus complete total; one-time work apart from recurring spend. Usage cost apart from fixed cost: per entry and scenario, units per month, free units, billable units, rate and cost, with the 730-hour month stated; an unknown price or baseline is shown as unknown, never 0.
10. **Unknowns:** missing measurements and evidence, residual risk, exact stop reason.

Do not invent a safe-load number when limits are unknown.

## Closing reply

**Default run.** Reply in chat with the card or cards exactly as `decision.md` holds them, then one line: the checker status from `checks.json` (`pass`, or `fail` with the failure count) and an offer of the full report (live prices, an ordered plan with the cost of each step, the infrastructure coverage review). No other prose.

**Full report.** After the checks, run `python3 "<skill>/scripts/render_report.py" <out>` to write `report.html` from the JSON artifacts, then reply in chat with exactly these, in order, after the card:

1. The **For the owner** sentences, copied from `REPORT.md`.
2. A table of the three lowest break points from `capacity.json`: component, absolute break point with unit (the low to high range when the row has `break_range`), provenance label. Fewer rows when fewer components have one; unknown stays "unknown".
3. The checker status from `checks.json` (`pass`, or `fail` with the failure count).
4. The paths to `REPORT.md` and `report.html`.

No other prose.

Example: [examples/sample-run/REPORT.md](../examples/sample-run/REPORT.md).
