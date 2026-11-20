# go_pool: why the prediction missed

**Wrong input:** `go database pool` `hold_ms` 5 (range 2 to 20, assumed): each query held its connection for at most 0.65 ms.

| | rps |
|---|---|
| Predicted first failure: `go database pool` | 2,000 (range 500 to 5,000) |
| Measured break | at least 15,500: runs broke at 15,500 and 13,500; the third had not broken at the ramp's 16,000 top |
| Ratio | at least 7.75x, prediction too low |

Ten connections serving at least 13,500 requests per second means each request held a connection for at most 10 / 13,500 s = 0.74 ms, and at most 0.65 ms at 15,500. The model assumed 5 ms. A primary-key `SELECT` over a connection inside the same Docker network costs a fraction of a millisecond; the 5 ms figure, and even its 2 ms low end, belonged to a slower network or a heavier query.

At these rates the app was at about 110% of its 1 vCPU (the sampling is coarse) and Postgres at 65 to 150%. k6 itself runs on the same Docker VM and was not limited, so above roughly 13,000 rps the load generator competes for the same cores. Treat the exact break point as uncertain; the lower bound alone already misses by more than 2x.

What a model would need: the pool's wait and hold times from `db.Stats()` (`WaitCount`, `WaitDuration`, `InUse`) on the running service, instead of an assumed hold time.


## Re-modelled from static code with the default ranges (2026-11-20)

`references/limits.md` now gives assumed CPU and hold times by runtime and operation, from the recorded evidence
only. `tests/test_calibration.py` (`DefaultRangeTests`) rebuilds this model in memory from the code and those rows:

- The two CPU limits in `compose.override.yml` (`:8` api, `:12` database, `cpus: "1"` each) each get a `cpu`
  component citing the line. The locked model has neither, so `check_artifacts.py` now fails it.
- api: Go, net/http, database/sql with pgx, a primary-key query: 0.08 ms of CPU (0.04 to 0.16). Database:
  PostgreSQL, a primary-key query: 0.08 ms (0.04 to 0.16).
- Both connection components: the Go row's hold time, 0.74 ms (0.37 to 1.5), in place of the assumed 5 ms.

First failure: the app container's CPU at 12,500 rps (6,250 to 25,000), tied with the database's CPU, then the pool
at 13,514. Measured: 15,500, the median of the three runs (one had not broken at the ramp's 16,000 top, so the
median is the middle broken run whatever that run's own break was). Ratio 1.24x, within 2x.

Why it lands, and why that proves little: there is no steady-rate CPU measurement for this stack. The Go CPU row
(1.1 vCPU over 13,500 rps) and the hold row (10 connections over 13,500 rps) are both read from this stack's own
break, so the re-model restates that break as an upper bound; it could hardly miss. Only the PostgreSQL row is
shared with another stack (docker_postgres, measured at a steady rate).

The rows were set from the four calibration stacks themselves, so this re-model checks that the defaults reproduce their sources, not that they transfer to a new stack. That would take a fifth stack, measured after the rows were fixed. The locked prediction is unchanged; `calibration/predictions.sha256` still holds its hash.
