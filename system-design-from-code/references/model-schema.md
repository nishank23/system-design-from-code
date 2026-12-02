# model.json and plan.json

Read when writing `model.json` or `plan.json`.

## model.json

```json
{
  "name": "shop-api",
  "baseline": { "load": 40, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second",
                "data_gb": 25, "status": "user-provided", "source": "user reported a peak of 40 rps for shop-api" },
  "scenarios": [1, 10, 100],
  "components": [
    { "name": "gunicorn workers", "type": "concurrency", "per_request": 1, "hold_ms": 180, "limit": 8,
      "limit_source": "4 workers x 2 hosts", "evidence": [{ "cite": "gunicorn.conf.py:3-4", "quote": "workers = 4" }],
      "basis": "assumed", "verify_with": "load test: mean request time" },
    { "name": "db storage", "type": "storage", "per_gb": 1, "limit": 100,
      "evidence": [{ "cite": "infra/rds.tf:9", "quote": "allocated_storage = 100" }] }
  ]
}
```

| type | demand | absolute break point |
|---|---|---|
| `throughput` (rate limits, job budgets, daily caps) | `load * per_request` | `break_load` |
| `concurrency` (pools, workers) | `arrivals/s * per_request * hold_ms / 1000` | `break_arrival_rate` |
| `storage` | `data_gb * per_gb` | `break_data_gb` |
| `memory` (MB on one instance) | `arrivals/s * hold_ms / 1000 * per_request_mb / instances` | `break_arrival_rate` |
| `cache` (a rate limit behind a cache) | `load * per_request * (1 - hit_ratio)` | `break_load` |
| `cpu` (vCPUs on one instance) | `arrivals/s * (per_request * cpu_ms + background_cpu_ms) / 1000 / instances + background_vcpu` | `break_arrival_rate` |

`per_request` (alias `per_unit`) is mix-weighted: used by 5% of requests means `0.05`.

**Connection pools.** For a per-process SQLAlchemy pool attach `checkout_pool` to the concurrency component. Its configured limit is `workers × replicas × (pool_size + max_overflow)`. A zero pool size or unlimited overflow gives no finite pool ceiling. Cite the deployment, engine and handler. Resolve environment and launch overrides first.

- For Gunicorn, set the effective `worker_class` and `threads`. Sync serves one request per process. Gunicorn switches sync to gthread when threads exceed one. Async and custom workers need an observed caller count.
- `simultaneous_per_request` counts overlapping acquisitions. Sequential queries using one connection count once. `additional_per_worker` is the number of simultaneous checkouts by other callers sharing that engine. A positive count needs `additional_evidence` with a source citation and quote. Record zero only after tracing the other callers. Use null for unresolved inputs.
- A per-process snapshot can establish demand directly. Set `contention` to a citation and its verbatim JSON quote containing integer `checked_out` and `waiting` from the same instant and pool. At full occupancy the sum establishes demand demonstrated by that workload. A server-wide session count cannot establish it.
- Set `downstream` to the name of the shared connection-limit component and `reserved_connections` to the single instance-wide reservation (exclude separately modeled clients). Cite the budget. Use the deployment's replica bound in `limit_factors` for autoscaling. The proposed size plus overflow must fit both per-process demand and the downstream budget across the maximum replica count.

- Model each service pool as its own component. Match `downstream` by Postgres instance, even if database names on that instance differ. Set `proposed_pool_size` on the web pool when reviewing a specific increase. On the sibling, `peak_sessions` is a citation whose JSON quote contains `client` (sibling component name), `downstream`, `during_peak_of` (web component name), and integer `sessions` for the whole sibling fleet during the web peak. For autoscaling clients include the observed `replicas` in the quote; a sample below the modeled maximum fleet leaves overlap at maximum scale unresolved. Sample sessions by application_name, including idle connections, over a representative peak window. A daily maximum outside that window or a configured pool size cannot establish overlap. Keep the observation absent when unknown.
- Scope a `peak_sessions` observation to the web load with `load` and `load_unit` in its quoted JSON (for example 40 reporting sessions at 20 rps). For a known schedule or replay establishing that the reporting workload overlaps the **target** web peak, cite it separately in `checkout_pool.target_overlap`. Its JSON quote needs `client`, `downstream`, `during_peak_of`, and the target’s numeric `load` and `load_unit`; use `replicas` for a changed fleet. When they match, budget the sibling’s target-scenario concurrent demand, rounding up and capping it at the fleet maximum. Retain any larger evidenced session count. Without target overlap evidence, budget the plausible fleet maximum before claiming a proposed size fits. A legacy unscoped sample covering the whole fleet already bounds that maximum.
- The ceiling is floor((instance limit − reserved slots − simultaneous sibling sessions) / web pools at maximum replicas) − overflow per pool. The caller bound still applies. For uncertain siblings, compare the proposal with the ceiling assuming their full configured fleet overlaps. Preserve a safe proposal; ask for peak-session evidence when overlap decides it.

**Memory.** `limit` is the MB one instance can give to requests (instance memory minus idle footprint); `per_request_mb` is the MB one in-flight request holds for `hold_ms`; `instances` (default 1) shares the in-flight requests evenly. Arrival-rate rules are the same as for `concurrency`.

**Cache.** `limit` is the downstream limit and `hit_ratio` (0 to 1) the share of requests that never reach it; `1` means no downstream demand. A hit ratio is `assumed` unless measured, and a cold or flushed cache sends the full load downstream: model that case with `hit_ratio: 0`. For a pool behind a cache, use `concurrency` and fold the miss ratio into `per_request`.

**Curve.** Optional on any component: `"curve": { "by": "data_gb", "exponent": 1 }` multiplies demand by `data_factor ** exponent` (`"by": "load"` uses `load_factor`), so the per-unit fields are the values at baseline. Example: a query that scans a growing table costs `per_request` now and 10x that at 10x data, so 10x load and data is 100x demand. `exponent` is 0 or more (0 is linear); the baseline value of `by` must be positive. `break_multiplier` and first failure solve `multiplier ** (1 + exponent)`, assuming load and data grow together. The absolute break point solves a curve on the component's own driver and holds the other driver at baseline.

**CPU.** A process with a CPU limit (Compose `cpus`, Kubernetes `limits.cpu`, Cloud Run `cpu`, a VM size) gets a `cpu` component. `limit` is the vCPUs one instance may use; `cpu_ms` is the CPU time one request costs (`per_request`, default 1, counts uses per request); `background_cpu_ms` is CPU time per request spent by background work on the same quota (a job each request enqueues and the same container runs); `background_vcpu` is a constant draw per instance (agents, schedulers); `instances` (default 1) shares the arrivals evenly. The constant draw comes off the quota first, so the break point is `(limit - background_vcpu) * instances / ((per_request * cpu_ms + background_cpu_ms) / 1000)`.

- CPU time is not wall time. A request that waits 40 ms on the database holds a connection for 40 ms but uses a fraction of a millisecond of CPU. `hold_ms` on a `cpu` component is rejected, and the checker fails a `cpu_ms` equal to another component's `hold_ms`.
- CPU-time basis: `measured` needs `cpu_source`, the measurement it comes from (CPU seconds used over requests served, from container metrics, `cpu.stat`, a profiler or APM). Without CPU telemetry the time is `assumed`: give `ranges.cpu_ms` and `verify_with` naming the measurement that replaces it; the calculator then warns that CPU telemetry is missing, and a card about it names that CPU measurement under Check first. Never set `cpu_ms` from a load test's break point to make the model agree with it.
- Quota provenance: `quota_status` is `configured` (read from the repository, the default), `verified` (the live deployment shows it; `deployment.json` must be verified) or `assumed`. Rows carry `cpu_ms`, `cpu_basis`, `cpu_source` and `quota_status`.
- Raising a CPU limit is paid capacity: a plan step declares `provided_by` with `units_per_host` in vCPUs.

**Endpoints.** Optional, when requests differ in what they use: `"endpoints": [{ "name": "POST /checkout", "share": 0.1, "components": { "db pool": { "per_request": 2, "hold_ms": 120 } } }]`. `share` is the endpoint's fraction of `baseline.load` (shares total at most 1). Each entry under `components` names a model component and gives that endpoint's `per_request` (default 1; `per_request_mb` for memory) and, for concurrency and memory, `hold_ms`, for cpu, `cpu_ms`; storage is not per request. The calculator compiles them: the component's `per_request` is the share-weighted sum and its `hold_ms` the mean weighted by each endpoint's checkouts, so demand is exactly the sum of the endpoints' demands. Leave those fields off a compiled component (a value that differs is an error). Every row of a compiled component gains `top_driver` (the endpoint with the largest `share_of_demand`) and `drivers` (all of them); `first_failure` gains its `top_driver`. Cite each endpoint's route and its queries in the component's `evidence`; shares without a measured source are `assumed`.

**Job fan-out.** On a per-second request workload, give the endpoint a `success_rate` from 0 to 1. For the worker resource, give `jobs_per_success` and mean execution `hold_ms`. For example, `POST /api/v1/statuses` with `share: 0.25`, `success_rate: 0.8`, and `"Sidekiq": {"jobs_per_success": {"value": 5, "basis": "assumed", "range": {"low": 2, "high": 10}}, "hold_ms": 15}` models 40 successful posts/s at 200 rps. At five jobs per post, that is 200 jobs/s and three occupied worker slots. Include other jobs separately when they belong to the workload. The calculator varies each fan-out range along with the other unresolved inputs and reports the work at every resource under `endpoint_work`.

For measured fan-out, use `"basis": "measured"` with `source` pointing to a repository JSON observation. The file identifies `endpoint`, `component` and an ISO `window` and records `successful_requests` and `jobs_enqueued` for that window. The checker divides those counts and requires the observation to predate the analysis. An enqueue call in code can establish the path but cannot establish the mean fan-out of live requests.

**Synchronous request workers.** On the concurrency component for request slots, use `per_request: 1` and `worker_dispatch: null` until a trace distinguishes arrival-to-dispatch delay from downstream queueing during service. With a single deployment worker count, supply `worker_dispatch` as a citation whose verbatim JSON quote records one peak window. For example:

```json
{"rps":2000,"workers":4,"mean_worker_ms":1.6,"dispatch_queue_ms":3,"downstream_queue_ms":0,"cpu_utilization":0.40,"database_utilization":0.35}
```

The delays are means over the same requests. CPU and database utilization are fractions of their limiting capacities. Match the observed rate, count and hold time to the model. High occupancy alone calls for tracing the queue. Test more workers when requests wait for dispatch and CPU and database have headroom. Recheck the queue and downstream utilization during the change.

**Queueing.** Optional `"queueing": "mmc"` on a concurrency component treats its `limit` as servers in an M/M/c queue (Erlang C; Kingman's approximation is its heavy-traffic limit): latency rises before the pool is exhausted. Each row gains `latency` (`servers`, `wait_probability`, `mean_latency_multiplier`, `p95_latency_multiplier`: p95 of wait plus hold time over the unloaded p95); `capacity.json` gains `latency_by_utilization` (the p95 multiplier at 70%, 80%, 90% and 95% utilization) and, with a `target`, `p95_latency_multiplier_at_target`. A multiplier is `null` when demand reaches the limit: the queue never drains. It assumes random arrivals and exponential hold times; bursty traffic or long-tailed hold times wait longer, so treat it as a floor and confirm with pool wait time from the running system.

**Baseline.** Set `status` and `source`. A `measured` baseline requires a source-backed `observation` identifying the peak value, unit, workload and window. For a saved log or dashboard result, cite the lines in `source` and copy their `workload`, `window_start`, `window_end` and verbatim `quote` into `observation`. Use `user-provided` for a reported peak. Other statuses are `documented`, `assumed` and `unknown` (the default). With no peak, use `"load": null, "status": "unknown"`. If the reviewed source also supplies no defensible resource ceiling, set `components` to an empty array and cite the handler with `workload_evidence: {"cite":"path:line","quote":"verbatim text"}`. The resource, breakpoint and threshold remain unknown. A relative target with a missing peak has no absolute load. Its traffic-dependent utilization and readiness are null. For an explicitly requested hypothetical peak, supply its numeric value with status `assumed`. A numeric `load` may be 0: multipliers become null; absolute break points are the result. `first_failure.multiplier_basis` names what the multiplier is relative to. Legacy `baseline.rps` means a positive per-second `load`.

**Target.** Optional `target` gives the scenario name (`"10x"`), a multiplier (`50`) or independent factors (`{ "name": "launch", "load_factor": 50, "data_factor": 10 }`). Use the measured or user-provided baseline for the same workload. With an assumed or unknown baseline, each target component's `conditional_limit` gives its unit, its `at_target` range and the earliest value `today` that can reach that range after growth. A null threshold means the model gives no finite threshold for that driver.

**Measured baseline from an export.** `python3 "<skill>/scripts/ingest_metrics.py" <export> --timestamp <col> (--count <col> | --rate <col>) --bucket-seconds <n> [--users <col>]` reads a CSV (header row) or a `.json` list of objects and prints JSON. Run it from the analysed repository with a repository-relative path, so `source` resolves.

A saved JSON peak summary can serve directly as `source` when the file itself identifies the workload, rate and dated `window`. For example, a named workload can supply `peak_requests_per_second`. For endpoints sharing one explicitly identified peak window, the checker sums their `requests_per_second`.

- Columns: `--timestamp` is each bucket's start (ISO 8601 or Unix seconds; no offset means UTC); `--count` is requests in the bucket, `--rate` is requests per second; `--bucket-seconds` is the bucket size.
- Output: `peak_rps` (the busiest bucket's average rate, so bursts inside a bucket are higher), `average_rps` (over observed buckets only), `peak_to_average`, `window_start`, `window_end`, `sample_count`, `gaps`, `rejected_rows`, `warnings`, `peak_source` and `baseline`.
- Give the single series a `workload` column, or pass `--workload shop-api` for a series scoped by its path (such as `ops/shop-api/requests.csv` or `ops/shop-api.csv`) or traffic column. Copy the complete `baseline`. Its `observation` retains the workload, window, columns and bucket size so the checker can reproduce the peak. Its `source` cites CSV line numbers (header is line 1) or 1-based JSON list positions. Add `data_gb` yourself.
- Under 24 hours of observed buckets do not cover one daily cycle, so their maximum is not a peak: `baseline` is `null`, `peak_source.reason` says why, and the exit code is 1. Gaps do not count toward the 24 hours. Use a longer export, or a named scenario with status `assumed`.
- Gaps and rows with an unreadable timestamp or a non-numeric, negative or blank value are listed and left out, never filled or interpolated. Report them with the baseline. Duplicate timestamps or rows closer together than the bucket size are an error (exit 2): export one series, one row per bucket.
- `--users <col>` (daily active users on each row) adds `baseline.users` with `active_users` (the column's mean), `requests_per_user_per_day` and a measured `peak_to_average`, which together reproduce `peak_rps`.
- A measured peak as `load` overstates `usage_costs`, which read `load` as the month's average; with `--users` the cost uses average load instead.

**Users.** Optional `baseline.users`: `{ "active_users": 21600, "requests_per_user_per_day": 10, "peak_to_average": 2, "status": "measured", "source": "ops/analytics.csv:4" }`. Peak load in rps = `active_users * requests_per_user_per_day / 86400 * peak_to_average`; omit `load`, or give one within 1% of it (anything else is rejected). The model must be per second, not batch. `status` and `source` follow the baseline rules. `peak_to_average` (at least 1) is `assumed` unless `peak_to_average_status` says otherwise, and the derived load takes the weaker of the two statuses, so an assumed ratio makes the baseline `assumed`. Every component row and `first_failure` then report `break_users` = `active_users * break_multiplier`, which assumes users, load and data grow together.

**Component evidence.** `evidence` is a list of `{ "cite": "path:line" or "path:start-end", "quote": "<verbatim text>" }`. Copy the quote from the cited lines as written. `check_artifacts.py` fails a bare string, a missing quote, a quote it cannot find in those lines (only whitespace is normalised), a quote with fewer than 8 non-space characters, and a cited range spanning more than 40 lines. Components a plan step adds (`add_components`) follow the same rule. Optional `basis` (`measured`, `documented`, `theoretical`, `assumed`) and `verify_with` (the measurement that would confirm the number) pass through to every output row. Contention limits (pools, workers, locks, concurrency) derived from configuration are `"basis": "theoretical"`; `verify_with` names the load test that would confirm each.

**Robustness.** With a `target` and any `ranges`, `capacity.json` gains `robustness`, whether or not `sensitivity` is set. It tests the stated inputs, the low and high ends of all ranges and of each range alone, and each contender at its highest demand with its rivals at their lowest. Each case gives the first failure, `target_ready`, and the action at the target. When one input can change the action with the others at their stated values, `deciding_input` gives the comparison direction and threshold. Its `outcome` gives the action supported across the crossed interval and the remaining ranges. When those cases call for different actions, the outcome is `measure first` with the additional `measurements`, and `changes_to` is null. When a combination of ranges changes the action and no one input does so on its own, `robustness.measurements` lists the inputs to measure.

**Ranges.** A component with `basis` `assumed` or `theoretical` may give a low and high for each input that is a guess, beside the value: `"hold_ms": 40, "ranges": { "hold_ms": { "low": 20, "high": 80 } }`. Inputs: `hold_ms`, `per_request`, `per_request_mb`, `hit_ratio`; `low <= value <= high`, and a plan step that changes the value changes its range with it. Give a range for every assumed input that could plausibly be off by half or more. When the load itself is a guess (`baseline.status` `assumed` or `unknown`), the checker requires a range on every assumed or theoretical `hold_ms`, `cpu_ms`, `per_request` and `hit_ratio`. A guessed time or ratio needs two different ends. A count read from the code can have equal ends.

- The row gains `break_range` (`low`, `value`, `high`, in the row's break-point unit; `value` is the break point at the stated input) and, with `baseline.users`, `break_users_range`. `low` is the earliest break: the highest `hold_ms`, `per_request` and `per_request_mb`, the lowest `hit_ratio`. `null` at `high` means no demand in that case.
- `first_failure` gains `break_load_range`, `break_users_range`, `assumed_inputs` (the ranged inputs of the first component) and `possible_first_failures`: every component whose range starts at or below the high end of the first one's, lowest break point first, each with its `break_load` range.
- A model with no `ranges` gives the output it always did.

**Sensitivity.** Optional `"sensitivity": true` (or a list of factors; `true` is `[0.5, 2]`; any other value is kept as your own notes and adds nothing) adds a `sensitivity` list to the output: one row per component input (`limit`, `per_request`, `per_request_mb`, `per_gb`, `hold_ms`, `hit_ratio`) and case, with one input changed and the rest as written. A ranged input is taken at its `low` and `high`, any other at each factor. Each row has `component`, `input`, `case`, `value`, `break_load`, `break_multiplier`, `break_users` (with `baseline.users`) and `first_failure` under that change. Use it for any "what if this number is wrong" table; do not write a sensitivity or costing file of your own.

**Label.** Optional `label`: what a decision card calls the component, in plain words an owner would use (`"database connection pool"`, not `"sidekiq default (5x25)"`): letters and spaces, at most 5 words. A card can only name a component that has one.

**Where a limit comes from.** `check_artifacts.py` fails a limit that claims code evidence its quotes do not contain. `limit_basis` says which of three it is:

- `evidence` (the default): the limit is a number in the component's evidence quotes, or the product of `limit_factors`, each of which is a number in those quotes: `"limit": 40, "limit_factors": [4, 10]` with quotes `"--workers", "4"` and `pool_size=10`. A unit conversion (60, 1000, 1024, 3600, 86400) may be a factor. Quote the lines that hold every factor.
  - One factor may be a replica bound, when infrastructure scales the process that holds the pool (Kubernetes HPA `minReplicas`/`maxReplicas`, ECS `desired_count`/`max_capacity`, Cloud Run `max_instances`, Lambda reserved concurrency): `{"replicas": 2, "max_replicas": 6, "cite": "k8s/hpa.yaml:7-8", "quote": "minReplicas: 2\n  maxReplicas: 6"}`. `replicas` is the count the limit uses, and its own quote must contain it; `max_replicas` (default `replicas`) is the most it can scale to. `capacity_calc.py` checks that the factors, with the bound as `replicas`, multiply to the limit. Scaling out multiplies the pool but not a limit every replica shares, such as the database's `max_connections`: when the per-replica limit times `max_replicas` exceeds a component of the same type with no replica bound, the card is about that shared limit (`capacity_calc.shared_limit`), and the checker fails a card about the pool.
- `documented`: the limit is a provider's or product's published figure. Needs `source_url` and `checked` (`YYYY-MM-DD`, the day you read it).
- `assumed`: nothing in the code or the documentation gives it. Say so; give the input a range where one applies.

A limit you derived by subtraction, by a rule of thumb or from memory is `assumed`. A card cites a file only for an `evidence` limit.

**Rules.**
- Use per-second arrival rates for concurrency math; never substitute records per run for arrivals per second.
- Little's law needs mean residence/hold time; a p50 latency understates it under skew, so label a median-based hold as an assumption (`basis`) and name the measurement that replaces it (`verify_with`).
- Separate traffic and storage scenario factors when appropriate (`{"name": "more data", "load_factor": 1, "data_factor": 10}`); disclose a shared linear multiplier when used.
- Zero modelled demand means no demand in that scenario, not unlimited capacity.

**capacity.json** is the unedited output of `python3 "<skill>/scripts/capacity_calc.py" <out>/model.json --format json > <out>/capacity.json` for the final `model.json`. Rerun it after every model change: the checker recomputes `first_failure` and every scenario row and fails a missing or stale file.

**First failure** ranks by the load at which each component breaks (`first_failure.break_load`), matching multiplier order when load > 0. With load 0, throughput, cache and per-second concurrency or memory rank by absolute break point; read storage from its rows.

**Batch systems.** Load unit is records per run (`"load_kind": "batch"`); limits are per run or per day. A 540 s job budget at `per_unit: 3.0` s per record breaks at 180 records per run. Concurrency needs `baseline.execution_rate_per_second` and `execution_rate_source`.

## Usage costs

Optional `usage_costs` price what grows with load. Plan step deltas stay fixed monthly amounts and are never mixed with them.

```json
"usage_costs": [
  { "name": "function invocations", "price_ref": "fn-per-million", "per_request": 0.000001, "free_units_per_month": 2 },
  { "name": "table storage", "price_ref": "table-gb-month", "per_gb": 1 }
]
```

- Exactly one of `per_request` (alias `per_unit`: billed units per unit of load) or `per_gb` (billed units per GB of `data_gb`). `price_ref` is a `prices.json` `id`; its `unit_price` is per billed unit, and `free_units_per_month` (default 0) is in billed units.
- Units per month = load per month x `per_request`, at 730 hours per month (`rate_basis` second x 2,628,000, minute x 43,800, hour x 730, day x 30.42). Batch models need `baseline.runs_per_month`. `load` is taken as the month's average, so a peak baseline overstates the cost. With `baseline.users`, units come from average load instead: `active_users * requests_per_user_per_day * 30.42` (730 / 24 days) x `per_request`; `peak_to_average` does not affect cost.
- Cost = `max(0, units - free) x unit_price`. Every scenario row gets `usage_costs` and `monthly_usage_cost`, before and after each plan step.
- A price entry with `tiers` is billed across them: billable units (after free units) fill each tier up to its `up_to` at that tier's `unit_price`, and the usage row lists `tiers` with the `units` and `cost` in each. Units beyond a last tier that has an `up_to` have no quoted price, so the cost is `null` (`unknown price`).
- Unknown is `null`, never 0: `baseline.status` `unknown`, no `runs_per_month`, rate basis or `data_gb`, or a missing or `null` price. A total is `null` when any entry is unknown or entries cite more than one currency.
- Pass prices with `--prices <out>/prices.json` (or `analyze(model, plan, prices)`); without them every usage cost is unknown.
- In a plan step, `usage_costs` replaces entries of the same name or adds new ones, and `remove_usage_costs` (names) deletes.
- Budget checks cover fixed cost only: `budget_status` and `budget_exceeded` never include usage. With `usage_costs`, the plan result and every step also give `max_scenario_usage_cost` (usage cost per month at the largest scenario) and `usage_over_budget`: `true` when that usage cost alone exceeds `monthly_budget`, `null` when there is no budget, the cost is unknown or its currency differs from the plan's. It sits next to `total_monthly_cost`; the two are never added, and the flag never stops the plan.

## plan.json

Costs come from `prices.json`; values below are placeholders.

```json
{
  "target": "100x", "currency": "USD",
  "steps": [
    { "title": "Run 4 app instances", "changes": { "gunicorn workers": { "limit": 16 } },
      "monthly_cost_delta": 30.0, "price_refs": ["ec2-t4g.medium"] },
    { "title": "Move payment calls to a queue", "status": "conditional",
      "condition": "payment latency dominates request time",
      "changes": { "gunicorn workers": { "hold_ms": 90 } },
      "add_components": [ { "name": "queue worker", "type": "throughput", "per_request": 0.05, "limit": 25 } ],
      "monthly_cost_delta": null, "cost_status": "unknown" }
  ]
}
```

Steps accumulate in order: `changes` overrides fields, `add_components` adds, `remove_components` (names) deletes.

**Capacity is paid for.** A step that raises the limit of a `concurrency`, `memory` or `storage` component says what provides the new limit:

```json
"provided_by": { "background job threads": { "units_per_host": 50, "count": 3, "existing_count": 1, "price_ref": "container-m" } }
```

- `units_per_host`: what one host, node, container or volume carries after the step (threads, connections, MB, GB). `count`: how many there are after the step. `existing_count` (default 0): how many of those already run and are already paid for. `price_ref`: the `prices.json` entry for one of them, hourly or monthly; needed whenever `count` is above `existing_count`.
- The checker fails a step when `units_per_host x count` is below the new limit, and when its `monthly_cost_delta` is below `(count - existing_count) x unit price`, times 730 for an hourly price. An unknown step cost is not compared.
- Components served by the same hosts each declare them; the cost is compared for each on its own, not summed.
- A setting raised on hosts that already run (`count` equal to `existing_count`) costs nothing, but `units_per_host` still has to be believable: [limits.md](limits.md) has assumed threads and workers per vCPU. More threads on the same host also need the database connections and memory those threads use.
- When exactly one component is raised, `provided_by` may be the inner object alone.
- For a billed setting, `existing_count × units_per_host` gives the current limit and `count × units_per_host` gives the proposed limit. Set the component's `price_ref` to its verified rate and include it in the step's `price_refs`. For example, a provisioned write capacity unit supplies one unit of limit. Raising 25 units to 100 at USD 0.50 per unit-month costs an extra USD 37.50 per month. The card checker rejects a declared `monthly_cost_delta` that disagrees with the calculation. If the billed quantities or their rate cannot be established, the card says `unknown`.

- `currency` (ISO code, default `USD`) is the currency of `monthly_cost_delta`, `baseline_monthly_cost` and `monthly_budget`, and must match every cited price; nothing is converted. Each `*_usd` name (`monthly_cost_delta_usd`, ...) is a legacy alias: a field given in both forms with different values is rejected, and USD results repeat each money key under its `*_usd` name.
- Unknown cost: `null` with `"cost_status": "unknown"`; totals become unknown, never zero.
- `"status": "conditional"` plus a non-empty `condition` (the evidence that triggers or confirms it) marks a step resting on missing evidence; it still applies. Missing evidence never ends a plan: add such a step with `"monthly_cost_delta": null` and `"cost_status": "unknown"` when its cost is unknown too.
- Unknown baseline spend never stops a plan (`budget_status: unknown`).
- Early stops are only `target_ready` (target met), `budget_exceeded` or `baseline_over_budget`; otherwise `steps_exhausted`.
- `plan_complete` is true on those stops, or when every scenario has headroom in the final state. Otherwise add steps, conditional when evidence is missing.
