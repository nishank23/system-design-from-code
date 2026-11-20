# docker_postgres: a pass for the wrong reason

No miss beyond 2x: predicted 1,000 rps for `app DB connection pool`, measured 1,800 (1,700 / 1,800 / 1,800), ratio 1.8x.

The component was wrong, though. At the break the app container was at 100% of its 1 vCPU and Postgres at 30 to 40%. The pool limit of 40 (4 gunicorn workers x `pool_size` 10) counts connections that synchronous workers cannot use: each worker serves one request at a time, so at most 4 connections are ever checked out. The real first failure is the app's CPU, at about 1 / 1,800 s = 0.55 ms per request, which the model has no component for. The 40 ms `hold_ms` and the overcounted limit happened to land within 2x of it.

An earlier session measured 100 to 300 rps and then 700 to 1,900 rps for this fixture while other work loaded the machine. Those runs disagreed with each other by more than 1.5x and were discarded; `run.py` now marks such a result unreliable.


## CPU, from recorded evidence (2026-11-18)

`calibration/steady.py docker_postgres --rate 600` ran 600 rps for 30 s, a third of the measured break, and read the app container's cgroup CPU counter before and after: 0.654 ms of CPU per request (39% of its 1 vCPU), with a p95 response of 1.25 ms (`calibration/results/docker_postgres.steady.json`). With that CPU time as a `cpu` component (`basis` `measured`) and the connection hold times bounded by the measured response time, the model's first failure is the app container's CPU at 1,528 rps, against 1,800 measured (1.18x); the pool would last past 30,000 rps. `tests/test_calibration.py` builds that model in memory from the locked `model.json` and these files; the locked prediction is not changed.


## Re-modelled from static code with the default ranges (2026-11-20)

`references/limits.md` now gives assumed CPU and hold times by runtime and operation, from the recorded evidence
only. `tests/test_calibration.py` (`DefaultRangeTests`) rebuilds this model in memory from the code and those rows:

- The two CPU limits `scan_repo.py` finds (`compose.override.yml:11`, the api's `cpus: "1"`, and `:25`, the
  database's) each get a `cpu` component citing the line. The locked model has neither, so `check_artifacts.py`
  now fails it: "the repository sets a CPU limit ... that no cpu component cites".
- api: Python, gunicorn sync, Flask, SQLAlchemy, a primary-key query: 0.65 ms of CPU (0.33 to 1.3). Database:
  PostgreSQL, a primary-key query: 0.08 ms (0.04 to 0.16).
- Both connection components: the same Python row's hold time, 1.25 ms (0.63 to 2.5), in place of the assumed 40 ms.

First failure: the app container's CPU at 1,538 rps (769 to 3,030), against 1,800 measured: 1.17x, within 2x and
for the right reason this time. The database's CPU follows at 12,500 rps and the pool at 32,000.

Why it lands: the 0.65 ms row is this stack's own CPU per request, read at 600 rps (a third of the break), not from
the break. The hold time is bounded by the response time recorded at the same rate.

The rows were set from the four calibration stacks themselves, so this re-model checks that the defaults reproduce their sources, not that they transfer to a new stack. That would take a fifth stack, measured after the rows were fixed. The locked prediction is unchanged; `calibration/predictions.sha256` still holds its hash.
