# rails_sidekiq: why the prediction missed

**Wrong input:** `sidekiq database pool` `hold_ms` 30 (range 10 to 100, assumed): each job held its connection for at most 13 ms, so the predicted first failure never happened. The model also had no component for the web tier's CPU, which was the real limit.

| | rps |
|---|---|
| Predicted first failure: `sidekiq database pool` | 167 (range 50 to 500) |
| Measured break, median of 375 / 375 / 325 | 375 |
| Ratio | 2.25x, prediction too low |

What the measurement shows, at the break in every run:

- The Sidekiq `push` queue latency read at the end of each step stayed at 0 to 0.003 s. With 5 database connections in the Sidekiq process and 375 jobs per second arriving, a job can hold a connection for at most 5 / 375 s = 13 ms, not the assumed 30 ms. Even the range's 10 ms low end was close to that bound. `sidekiq job threads` (10 threads, same 30 ms) was further from failing.
- The web container was at 100% of its 1 vCPU while the worker was at about 58%, Postgres at about 40% and Redis under 11%. The step broke on p95 latency, not on queue latency. So the first failure was the web tier's CPU: about 1 / 375 s = 2.7 ms of CPU per request on one vCPU. The model has no CPU component, so it could not predict this.
- `puma request threads` `hold_ms` 50 was also too high: Rails logged a median of 4 ms and a p95 of 10 ms per request at 50 rps. That component is predicted at 200 rps, but CPU ran out before 10 threads did.

What a model would need: a measured job time (Sidekiq's `elapsed`) instead of an assumed one, and a CPU component for any process with a CPU limit, with CPU milliseconds per request as its input.

## The harness changed once, and why

The first measurement sent k6 straight to Puma over keep-alive connections. It broke at 50 to 75 rps while Rails logged 4 ms per request and the web container used 25% CPU. Repeating 50 rps and then 150 rps with `Connection: close` gave a p95 of 6 ms and 4 ms. The delay was Puma 6.6.1's handling of many persistent connections, not the application. The fixture deploys nginx in front of Puma (`dist/nginx.conf`), whose default proxy settings close each upstream connection. So the stack now runs that nginx config, unchanged, in front of Puma, and k6 sends to nginx. The prediction was not touched; `calibration/predictions.sha256` holds its hash from before any run.


## CPU, from recorded evidence (2026-11-18)

`calibration/steady.py rails_sidekiq --rate 150` ran 150 rps for 30 s, 40% of the measured break, and read each container's cgroup CPU counter before and after (`calibration/results/rails_sidekiq.steady.json`): the web container used 2.676 ms of CPU per request (40% of its 1 vCPU) and the worker 1.625 ms per job. Rails logged requests at a median of 2 ms and a p95 of 4 ms; Sidekiq logged jobs at a median of 2 ms and a p95 of 4 ms, so the Sidekiq database pool (5 connections) lasts to about 1,250 rps, not the predicted 167. With those measurements, the model's first failure is the web container's CPU at 374 rps, against 375 measured; the worker's CPU follows at 615 rps. `tests/test_calibration.py` builds that model in memory from the locked `model.json` and these files; the locked prediction is not changed.


## Re-modelled from static code with the default ranges (2026-11-20)

`references/limits.md` now gives assumed CPU and hold times by runtime and operation, from the recorded evidence
only. `tests/test_calibration.py` (`DefaultRangeTests`) rebuilds this model in memory from the code and those rows:

- All five CPU limits in `docker-compose.yml` (`:22` web, `:35` worker, `:45` nginx, `:54` Postgres, `:62` Redis)
  each get a `cpu` component citing the line. The locked model has none, so `check_artifacts.py` now fails it.
- web: Rails on Puma, an ORM write (create a row, enqueue a job, render JSON): 2.7 ms of CPU (1.3 to 5.4). worker:
  Sidekiq, an ORM job (find a row, bulk insert): 1.6 ms (0.81 to 3.3). nginx proxying: 0.18 ms. Postgres for the
  write and its job: 0.97 ms. Redis for the enqueued job: 0.19 ms.
- Puma threads and the web pool take the Rails row's hold time; Sidekiq threads and its pool the Sidekiq row's:
  4 ms each (2 to 8), in place of the assumed 50, 10, 30 and 30 ms.

First failure: the web container's CPU at 370 rps (185 to 769), against 375 measured: 1.01x. Then the worker's CPU
at 625, Postgres's CPU at 1,031 and the Sidekiq pool at 1,250.

Why it lands: the 2.7 ms row is this stack's own web CPU per request, read at 150 rps (40% of the break), not from
the break. The hold times are the p95s Rails and Sidekiq logged at that rate.

The rows were set from the four calibration stacks themselves, so this re-model checks that the defaults reproduce their sources, not that they transfer to a new stack. That would take a fifth stack, measured after the rows were fixed. The locked prediction is unchanged; `calibration/predictions.sha256` still holds its hash.
