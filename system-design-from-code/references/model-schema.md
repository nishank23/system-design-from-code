# model.json and plan.json

`scripts/capacity_calc.py` reads these two files.

## model.json

```json
{
  "name": "shop-api",
  "baseline": { "rps": 40, "data_gb": 25 },
  "scenarios": [1, 10, 100],
  "warn_at": 0.7,
  "components": [
    {
      "name": "postgres connections",
      "type": "concurrency",
      "per_request": 1,
      "hold_ms": 60,
      "limit": 100,
      "limit_source": "max_connections default; infra/rds.tf:14"
    },
    {
      "name": "gunicorn workers",
      "type": "concurrency",
      "per_request": 1,
      "hold_ms": 180,
      "limit": 8,
      "limit_source": "gunicorn.conf.py:3 workers=4, 2 instances"
    },
    {
      "name": "payment API rate limit",
      "type": "throughput",
      "per_request": 0.05,
      "limit": 25,
      "limit_source": "provider docs, checked 2026-11-09"
    },
    {
      "name": "db storage",
      "type": "storage",
      "per_gb": 1,
      "limit": 100,
      "limit_source": "allocated_storage = 100 in infra/rds.tf:9"
    }
  ]
}
```

Component types and how demand is computed at a given load:

| type | demand | use for |
|---|---|---|
| `throughput` | `load * per_request` | rate limits, queue throughput, ops/s ceilings, job time budgets, daily caps |
| `concurrency` | `load * per_request * hold_ms / 1000` units held at once (Little's law) | connection pools, workers, threads, concurrent executions |
| `storage` | `data_gb * per_gb` | disk, table size, memory that grows with data |

`per_request` (or its alias `per_unit`) is the average amount of the component one unit of load uses, weighted across the mix. A component used by 5% of requests has `per_request: 0.05`.

`baseline.rps` still works and means `load` in requests per second. Use `concurrency` only when the load unit is per second, because Little's law needs an arrival rate.

## Batch systems

When a scheduled job drives the load, make the load unit the records one run processes, and express each limit per run or per day so units match the load:

```json
{
  "name": "shiptrack",
  "baseline": { "load": 2000, "load_unit": "shipments per daily run" },
  "components": [
    {
      "name": "daily job time budget",
      "type": "throughput",
      "per_unit": 3.0,
      "limit": 540,
      "limit_source": "timeoutSeconds: 540, functions/index.js:76; 3.0 s per shipment is an assumption"
    },
    {
      "name": "Gmail sends per day",
      "type": "throughput",
      "per_unit": 0.09,
      "limit": 500,
      "limit_source": "Gmail sending limits support page, checked <date>"
    }
  ]
}
```

Here `per_unit: 3.0` means 3 seconds of job time per shipment, so the budget breaks at 540 / 3 = 180 shipments per run.

## plan.json

The costs below are placeholders to show the format, not real prices. In a real plan every cost comes from `prices.json`.

With the model above, gunicorn workers fail first, so step 1 removes that limit; the calculator then shows which component fails next.

```json
{
  "steps": [
    {
      "title": "Run 4 app instances instead of 2",
      "changes": { "gunicorn workers": { "limit": 16 } },
      "monthly_cost_delta_usd": 30.0,
      "price_refs": ["ec2-t4g.medium-ap-south-1"]
    },
    {
      "title": "Move payment calls to a queue worker",
      "changes": {
        "payment API rate limit": { "per_request": 0.0 },
        "gunicorn workers": { "hold_ms": 90 }
      },
      "add_components": [
        { "name": "payment queue worker", "type": "throughput", "per_request": 0.05, "limit": 25, "limit_source": "same provider limit, now off the request path" }
      ],
      "monthly_cost_delta_usd": 0.4,
      "price_refs": ["sqs-standard-requests"]
    }
  ]
}
```

A step whose recurring cost is not yet known uses `"monthly_cost_delta_usd": null` with `"cost_status": "unknown"`. The calculator still applies its capacity changes; cumulative and total cost from that step on are reported as unknown, never zero.

Steps apply in order and accumulate. `changes` overrides fields on existing components. `add_components` adds new ones. `remove_components` (a list of names) deletes them.
