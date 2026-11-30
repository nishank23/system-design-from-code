# Calibration: checking predictions against load tests

`calibration/` runs local Docker load tests against `127.0.0.1`. The four fixtures below supplied the original calibration data. A separate prospective study tested a service that supplied none of the skill's defaults. [Traefik whoami study](whoami/README.md)

| Fixture | Stack | Limits per container |
|---|---|---|
| `docker_postgres` | Python, gunicorn (4 sync workers), SQLAlchemy, Postgres | app 1 vCPU / 512 MB, Postgres 1 vCPU / 1 GB |
| `rails_sidekiq` | Rails (Puma 2 x 5), Sidekiq (10 threads), Postgres, Redis, the fixture's nginx | web, worker, Postgres 1 vCPU / 1 GB each; Redis 0.5 vCPU / 256 MB; nginx 0.5 vCPU / 128 MB |
| `node_redis` | Node.js, Express, one Redis connection | app 1 vCPU / 512 MB, Redis 1 vCPU / 512 MB |
| `go_pool` | Go `net/http`, `database/sql` pool of 10, Postgres | app 1 vCPU / 512 MB, Postgres 1 vCPU / 1 GB |

You need Docker with Compose v2. k6 does not need to be installed.

```bash
python3 calibration/run.py docker_postgres   # or rails_sidekiq, node_redis, go_pool
python3 calibration/summary.py
```

## How a prediction is made

Each prediction is written before its service is first started, as the skill would write it, from the source alone:

- **The model.** Every capacity setting in the code goes into `model.json`: pools, threads, workers. Any time the code cannot give, such as how long a request holds a connection, is an assumption with a range.
- **The prediction.** `capacity_calc.py` turns the model into `capacity.json`. Its first failure is the prediction.
- **Two exceptions:**
  - `docker_postgres` uses the test fixture's existing analysis.
  - `rails_sidekiq` reuses the test fixture's code. Its new model covers the code the stack actually runs, which includes the overlay described below.

`calibration/predictions.sha256` holds each `capacity.json` hash from before any measurement. `summary.py` marks any prediction edited after that as CHANGED and exits 1. A miss is never fixed by editing the prediction; it is explained in `calibration/<fixture>/diagnosis.md`.

## How a break point is measured

`calibration/<fixture>/calibration.json` names:

- the compose files;
- the prediction's `capacity.json`;
- the request to send;
- the rate ramp;
- optionally a probe. For `rails_sidekiq` the probe is Sidekiq's queue latency.

`run.py` then works through these steps:

1. **Start the stack.** It reads each container's CPU and memory limit back and stops if one has none. Test-fixture files are never edited, because the saved analyses cite their line numbers. Instead:
   - an override file adds the limits, the localhost-only port and seed data;
   - for `rails_sidekiq`, `calibration/rails_sidekiq/overlay/` adds what the fixture lacks to boot.
2. **Ramp the load three times.** Each run executes `calibration/k6/ramp.js` from the `grafana/k6` image, inside the app container's network namespace, sending to `127.0.0.1`. The rate rises in equal 10-second steps until a step breaks. A step breaks when any of these happens:
   - p95 latency passes 500 ms;
   - more than 1% of requests fail;
   - k6 has to drop requests;
   - the probe passes its limit (2 s of queue latency).
3. **Record container usage.** `docker stats` runs throughout, to show which container ran out.
4. **Score the result.** It takes the median of the three runs, removes the containers and volumes, and writes `calibration/results/<fixture>.json`.

## How a result is scored

- **PASS** when prediction and measurement are within 2x of each other.
- **FAIL** otherwise. A run that never broke still counts: when even the lower bound of the measurement is more than 2x from the prediction, the result is FAIL.
- **INCONCLUSIVE** when the ramp ended before the break and the lower bound cannot decide it.
- **Unreliable** when the three runs are more than 1.5x apart. `summary.py` lists unreliable results but leaves them out of the pass rate.

Results depend on the machine, and k6 shares the Docker VM with the services. Close heavy applications first. In this repository's first session, background work on the Mac produced runs from 100 to 1,900 rps for the same service; those were discarded.

## Results so far

Measured on 17 November 2026: Docker Desktop with 8 vCPUs and 6.8 GB, on an Apple Silicon Mac.

| Fixture | Predicted first failure | Predicted rps | Measured rps (3 runs) | Ratio | Verdict |
|---|---|---|---|---|---|
| `docker_postgres` | app DB connection pool | 1,000 | 1,800 (1,700 / 1,800 / 1,800) | 1.8x | PASS |
| `rails_sidekiq` | Sidekiq database pool | 167 | 375 (375 / 375 / 325) | 2.25x | FAIL |
| `node_redis` | Node event loop | 1,000 | 6,750 (6,750 / 6,750 / 6,500) | 6.75x | FAIL |
| `go_pool` | Go database pool | 2,000 | at least 15,500 (15,500 / 13,500 / none by 16,000) | at least 7.75x | FAIL |

Pass rate: 1 of 4. Every prediction was too low. Each miss traces to an assumed time per request that was too high:

| Fixture | Assumed | Measured |
|---|---|---|
| `rails_sidekiq` | Sidekiq job holds a connection for 30 ms | at most 13 ms |
| `node_redis` | 1 ms of CPU per request | about 0.15 ms |
| `go_pool` | each query holds a connection for 5 ms | at most 0.65 ms |

Two of the four first failures were also the wrong part:

- In `docker_postgres` (a pass) and `rails_sidekiq`, the app container's CPU ran out first.
- The skill has no CPU component, so it cannot predict that limit.

Each fixture's `diagnosis.md` gives the evidence.

The skill now has a `cpu` component type, for any process with a CPU limit. Its CPU time comes from a measurement, or is marked assumed with a range and the measurement that replaces it. `calibration/steady.py NAME --rate N` records CPU time per request at a steady rate well below saturation. It reads the cgroup CPU counter over the requests served, plus the services' logged request and job times. With that evidence the model finds CPU first in both cases the static prediction missed:

| Fixture | Predicted, CPU from the steady run | Measured |
|---|---|---|
| `docker_postgres` | 1,528 rps | 1,800 rps |
| `rails_sidekiq` | 374 rps | 375 rps |

`tests/test_calibration.py` builds these models in memory and checks that the locked predictions are unchanged.

What this says about the skill: it reads the right settings from the code, but its break points are only as good as the assumed hold times. Here those assumptions were 2 to 8 times too pessimistic, which is why "measure first" matters. Two improvements follow from these results:

- a CPU component for any process with a CPU limit;
- hold times measured from the running system instead of assumed.

## Prospective test on an independent service

Traefik whoami v1.10.3 served `GET /api` under a 0.10-vCPU quota. The skill first requested CPU time per request, then recommended 0.20 vCPU. Both forecasts were frozen before the saturation ramps. Rates below are median first failing **offered requests per second** across three runs per setting.

| Test | Baseline CPU attribution | Source-only range, 625–2,500 | Low-load range, 44.04–78.06 | Doubling CPU |
|---|---|---|---|---|
| Primary, 400-rps steps | Hit, 3/3 windows | Miss, 400 | Miss, 400 | Miss, 400 at both quotas |
| Conditional, 40-rps steps | Hit, 2/3 windows | Miss, 80 | Miss, 80 | Hit, 80 to 200 |

The finer baseline passed 40 and failed at 80 in every run. The exact onset inside that gap remains inconclusive. After the change, all three runs passed 160 and broke before the 1,600 target. The fine-grid counters were inconclusive about which resource saturated after the change. [Case study and raw evidence](whoami/README.md) · [Reproduction commands](whoami/reproduce.md)
