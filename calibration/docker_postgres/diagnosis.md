# docker_postgres: a pass for the wrong reason

No miss beyond 2x: predicted 1,000 rps for `app DB connection pool`, measured 1,800 (1,700 / 1,800 / 1,800), ratio 1.8x.

The component was wrong, though. At the break the app container was at 100% of its 1 vCPU and Postgres at 30 to 40%. The pool limit of 40 (4 gunicorn workers x `pool_size` 10) counts connections that synchronous workers cannot use: each worker serves one request at a time, so at most 4 connections are ever checked out. The real first failure is the app's CPU, at about 1 / 1,800 s = 0.55 ms per request, which the model has no component for. The 40 ms `hold_ms` and the overcounted limit happened to land within 2x of it.

An earlier session measured 100 to 300 rps and then 700 to 1,900 rps for this fixture while other work loaded the machine. Those runs disagreed with each other by more than 1.5x and were discarded; `run.py` now marks such a result unreliable.


## CPU, from recorded evidence (2026-11-18)

`calibration/steady.py docker_postgres --rate 600` ran 600 rps for 30 s, a third of the measured break, and read the app container's cgroup CPU counter before and after: 0.654 ms of CPU per request (39% of its 1 vCPU), with a p95 response of 1.25 ms (`calibration/results/docker_postgres.steady.json`). With that CPU time as a `cpu` component (`basis` `measured`) and the connection hold times bounded by the measured response time, the model's first failure is the app container's CPU at 1,528 rps, against 1,800 measured (1.18x); the pool would last past 30,000 rps. `tests/test_calibration.py` builds that model in memory from the locked `model.json` and these files; the locked prediction is not changed.
