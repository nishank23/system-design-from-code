# docker_postgres: a pass for the wrong reason

No miss beyond 2x: predicted 1,000 rps for `app DB connection pool`, measured 1,800 (1,700 / 1,800 / 1,800), ratio 1.8x.

The component was wrong, though. At the break the app container was at 100% of its 1 vCPU and Postgres at 30 to 40%. The pool limit of 40 (4 gunicorn workers x `pool_size` 10) counts connections that synchronous workers cannot use: each worker serves one request at a time, so at most 4 connections are ever checked out. The real first failure is the app's CPU, at about 1 / 1,800 s = 0.55 ms per request, which the model has no component for. The 40 ms `hold_ms` and the overcounted limit happened to land within 2x of it.

An earlier session measured 100 to 300 rps and then 700 to 1,900 rps for this fixture while other work loaded the machine. Those runs disagreed with each other by more than 1.5x and were discarded; `run.py` now marks such a result unreliable.
