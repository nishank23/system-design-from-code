# model.json and plan.json

Read when writing `model.json` or `plan.json`.

## model.json

```json
{
  "name": "shop-api",
  "baseline": { "load": 40, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second",
                "data_gb": 25, "status": "measured", "source": "ops/metrics.csv:2" },
  "scenarios": [1, 10, 100],
  "components": [
    { "name": "gunicorn workers", "type": "concurrency", "per_request": 1, "hold_ms": 180, "limit": 8,
      "limit_source": "4 workers x 2 hosts", "evidence": ["gunicorn.conf.py:3-4"], "basis": "assumed", "verify_with": "load test: mean request time" },
    { "name": "db storage", "type": "storage", "per_gb": 1, "limit": 100,
      "evidence": ["infra/rds.tf:9"] }
  ]
}
```

| type | demand | absolute break point |
|---|---|---|
| `throughput` (rate limits, job budgets, daily caps) | `load * per_request` | `break_load` |
| `concurrency` (pools, workers) | `arrivals/s * per_request * hold_ms / 1000` | `break_arrival_rate` |
| `storage` | `data_gb * per_gb` | `break_data_gb` |

`per_request` (alias `per_unit`) is mix-weighted: used by 5% of requests means `0.05`.

**Baseline.** `status`: `measured`, `user-provided`, `documented`, `assumed` or `unknown` (missing: `unknown`); `measured` requires `source`. `load` may be 0: multipliers become null; absolute break points are the result. `first_failure.multiplier_basis` names what the multiplier is relative to. Legacy `baseline.rps` means a positive per-second `load`.

**Component evidence.** Optional `evidence` (`"path:line"` or `"path:start-end"` strings), `basis` (`measured`, `documented`, `theoretical`, `assumed`) and `verify_with` (the measurement that would confirm the number) pass through to every output row.

**Rules.**
- Use per-second arrival rates for concurrency math; never substitute records per run for arrivals per second.
- Little's law needs mean residence/hold time; a p50 latency understates it under skew, so label a median-based hold as an assumption (`basis`) and name the measurement that replaces it (`verify_with`).
- Separate traffic and storage scenario factors when appropriate (`{"name": "more data", "load_factor": 1, "data_factor": 10}`); disclose a shared linear multiplier when used.
- Zero modelled demand means no demand in that scenario, not unlimited capacity.

**First failure** ranks by the load at which each component breaks (`first_failure.break_load`), matching multiplier order when load > 0. With load 0, throughput and per-second concurrency rank by absolute break point; read storage from its rows.

**Batch systems.** Load unit is records per run (`"load_kind": "batch"`); limits are per run or per day. A 540 s job budget at `per_unit: 3.0` s per record breaks at 180 records per run. Concurrency needs `baseline.execution_rate_per_second` and `execution_rate_source`.

## plan.json

Costs come from `prices.json`; values below are placeholders.

```json
{
  "target": "100x",
  "steps": [
    { "title": "Run 4 app instances", "changes": { "gunicorn workers": { "limit": 16 } },
      "monthly_cost_delta_usd": 30.0, "price_refs": ["ec2-t4g.medium"] },
    { "title": "Move payment calls to a queue", "status": "conditional",
      "condition": "payment latency dominates request time",
      "changes": { "gunicorn workers": { "hold_ms": 90 } },
      "add_components": [ { "name": "queue worker", "type": "throughput", "per_request": 0.05, "limit": 25 } ],
      "monthly_cost_delta_usd": null, "cost_status": "unknown" }
  ]
}
```

Steps accumulate in order: `changes` overrides fields, `add_components` adds, `remove_components` (names) deletes.

- Unknown cost: `null` with `"cost_status": "unknown"`; totals become unknown, never zero.
- `"status": "conditional"` plus a non-empty `condition` (the evidence that triggers or confirms it) marks a step resting on missing evidence; it still applies.
- Unknown baseline spend never stops a plan (`budget_status: unknown`).
- Early stops are only `target_ready`, `budget_exceeded` or `baseline_over_budget`; otherwise `steps_exhausted`.
- `plan_complete` is true on those stops, or when the final state covers `max_scenario` with headroom. Otherwise add steps, conditional when evidence is missing.
