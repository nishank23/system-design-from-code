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
