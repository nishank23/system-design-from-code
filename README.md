# Four sync Gunicorn workers, `pool_size=10`. Can this route use 4 or 40 connections at once?

One replica. Gunicorn runs with `--workers 4`. Each worker has its own pool with `max_overflow=0`. Each request takes one checkout at `with engine.connect() as conn:`. No other callers share the pool.

**Four.** Each worker handles one request at a time. Raising the pool from 10 to 25 takes the configured maximum from 40 to 100. The route still has four callers.

**Would you try 25 with 50 threads per worker?** A local sample found 10 slots occupied and 40 callers waiting in one worker. At an assumed 40 ms per checkout, the target needs 80 slots. The threaded database budget allows 240. Now a trial of 100 slots makes sense.

System Design from Code is a coding-agent skill. **[Try your own proposed change](#install)** in your service repo.

> Use system-design-from-code. Should we raise our checkout pool from 10 to 25 at 10× traffic? Trace the callers, give me a checked card and tell me what would change your answer.

The built-in demo uses **100×** (20 → 2,000 requests/s). Run from the checkout root with Python 3.9+ alone.

```sh
python3 -B system-design-from-code/scripts/card_run.py --demo
```

Look for **measure first**, then **change a setting**, each with `checks: pass (0 failures)`.

[Both cards](#worked-example) · [Offline quick start and supported stacks](#quick-start-without-an-agent) · [Measurements](#optional-measurements) · [Limits](#limits) · [Evidence](#evidence-so-far)

## Ask your coding agent

If traffic is unknown, start with the decision you need.

> Would more background workers keep receipt emails on time at 10×? I don't know our peak. What can you tell from the deployment and what should I measure?

Then follow up with a measurement.

> Our busiest five minutes yesterday had 9,000 successful checkouts and 1,800 receipt jobs enqueued across all replicas. Does that change your recommendation?

The agent traces the running configuration and workload, then uses Python to compute limits and check a short decision card. Ask for a full report when you need an ordered plan and prices. [Run offline without an agent](#quick-start-without-an-agent)

## Quick start without an agent

From this checkout, replace `./my-service` with one service's directory. The command runs offline with Python 3.9+ and the standard library.

```sh
python3 -B system-design-from-code/scripts/card_run.py analyze --repo ./my-service --target 10x
```

With the sync Flask example and no peak, expect **measure first** and `checks: pass (0 failures)`. The card asks for the busiest minute's request count divided by 60. The terminal prints a guided rerun command. Each run saves its evidence and `decision.md` under the service’s `.scale-plan/<UTC timestamp>/`. Use `--out` to choose a new directory elsewhere.

```sh
python3 -B system-design-from-code/scripts/card_run.py analyze --repo ./my-service --target 10x --peak-rps 20
python3 -B system-design-from-code/scripts/card_run.py analyze --repo ./my-service --target 10x --interactive
python3 -B system-design-from-code/scripts/card_run.py analyze --repo ./my-service --target 10x --metrics metrics/peak.csv --timestamp time --count requests --bucket-seconds 3600
```

The supplied 20 requests/s gives a 200 requests/s target and **keep** for the sync example. The CLI labels that peak user-provided. Only `--interactive` asks questions. Press Enter for unknown, type `view` to inspect a file during review, or `q` to cancel.

The last command expects at least 24 hours of hourly counts for one labeled workload. Use `--rate` for requests/s. A measured export must be inside the service directory and match HEAD in Git or predate the run outside Git.

Supported deployments use literal Compose settings for Gunicorn, Flask, SQLAlchemy and Postgres, or Terraform for Python Lambda and DynamoDB. Lambda uses `--peak-invocations-per-second`. Threaded hold times and DynamoDB write units need separate measurements. For several builds or GET handlers, select the exact Compose service and Flask path with `--service api --route '/items/<int:item_id>'` or use `--interactive`. Supply the peak for that route. Shared database clients and complex handlers still need review. [Input and review details](system-design-from-code/references/reporting.md#standalone-source-analysis) · [Install the agent workflow](#install)

### Optional measurements

For a Flask API with a traffic series and matching per-route connection holds, try the raw exports on a fresh copy.

```sh
sample=$(mktemp -d)
cp -R tests/fixtures/measured_routes/repo "$sample/shop"
python3 -B system-design-from-code/scripts/card_run.py analyze --repo "$sample/shop" --target 10x --metrics metrics/requests.csv --route-peak metrics/route_peak.json
```

Expect a busiest-hour mean of 50 requests/s and a modeled demand of 39.5 connections for 20 slots at 10×. Search accounts for 91% of demand. [Export fields and pool selection](system-design-from-code/references/reporting.md#measured-routes)

For a Python 3.12 sync service with a Compose `cpus` quota, add `--cpu-observation metrics/cpu.json` to the quick start. Capture service CPU seconds and successful requests over the same low-load windows. The CLI shows the sample spread, headroom warning and modeled saturation separately when CPU limits the target. [CPU capture and export format](system-design-from-code/references/reporting.md#measured-service-cpu)

### Compare proposed changes

On the measured example above, compare independent hypotheses against the same checked run. This command reads the card and rechecks its sources without changing the original run.

```sh
python3 -B system-design-from-code/scripts/compare_options.py --repo "$sample/shop" --run "$sample/shop"/.scale-plan/* --endpoint "GET /catalog/search" --query-hold-ms 30 --cache-hit 0.8 --pool-size 60 --workers 8
```

At 500 requests/s, a 30 ms mean search checkout would bring demand to 12.5 slots. If 80% of searches skipped checkout, demand would be 10.7. Both are hypothetical. Increasing the pool to 60 leaves demand at 39.5. The export alone cannot tell us whether more workers help. Profile search first. At this mix the mean hold must drop below 35 ms to stay under 70% utilization without resizing.

For your own card, pass one exact run directory. Add `--format json` for the numbers and assumptions. [Options and cost inputs](system-design-from-code/references/reporting.md#compare-proposals)

## Worked example

Four synchronous Gunicorn workers each have a SQLAlchemy pool of ten. This Flask route checks out one connection per request. It can use **four connections at once**. Here is the checked card when the example pushes a supplied peak of 20 requests/s to 2,000 (100×).

## Decision: measure first
- **Why:** request worker capacity has a modeled limit of 1600 rps to 6349 rps. The target is 2000 rps. At 1.4 ms/request, 4 workers reach 70% utilization. 1 replica × 4 workers × 10 slots = 40 configured connections. Per-worker checkout bound: 1 × 1 + 0 = 1 (4 simultaneous across all workers). A larger pool cannot serve another caller. `Dockerfile:6` sets `"--workers", "4"`.
- **Change:** none
- **Cost:** USD 0.00 per month
- **Check first:** mean hold time for request worker capacity from worker request start and finish times over the peak hour. Above 1.4 ms, measure pre-dispatch queue delay versus downstream wait, with CPU and database headroom for request worker capacity before choosing a change.
- **Next limit after this:** unknown

**Reproduce the demo.** From the root of this checkout, run this with Python 3.9+.

```sh
python3 system-design-from-code/scripts/card_run.py --demo
```

Both cards should end with `checks: pass (0 failures)`. The demo needs neither an agent nor a database.

![Terminal demo showing the synchronous decision and the threaded comparison](docs/demo.gif)

## What the numbers mean

- **Configured** values come from repository settings, such as four workers and ten slots per pool. A setting describes the intended deployment.
- **Measured** values cite an observation and its scope. In the threaded example, a controlled single-process checkout sample recorded ten occupied slots and forty waiting callers.
- **Assumed** values carry a range. The synchronous worker hold time of 0.63–2.5 ms/request comes from calibration. Replace it with mean worker time during the peak hour.
- **Calculated** values follow from those inputs. Four workers × one active request × one checkout gives four simultaneous connections. At 2,000 requests/s, four workers reach 70% utilization at `4 × 0.70 / 2,000 = 1.4 ms/request`.

The 20 requests/s baseline is supplied by the example user. In a historical load test with a one-vCPU app quota, the app CPU saturated at about 1,800 requests/s. [Calibration diagnosis](calibration/docker_postgres/diagnosis.md)

### What if mean worker time reaches 1.6 ms?

At 2,000 requests/s, `2,000 × 0.0016 / 4 = 80%`. Three constructed observations exercise the same workflow. Dispatch delay is time **before** a worker takes a request. Downstream wait occurs **inside** the measured 1.6 ms.

| Evidence in the same peak window | Action |
|---|---|
| 3 ms mean dispatch delay, zero downstream queue time, CPU at 40%, database at 35% | Trial five workers. At unchanged service time, `3.2 / 5 = 64%`. Check dispatch delay and downstream headroom during the trial. |
| Zero dispatch delay, 1.2 ms mean downstream queue time, database at 100% | Keep four workers and investigate the database queue. |
| Only the rate, worker count and mean worker time | Measure arrival-to-dispatch delay and in-worker downstream wait alongside CPU and database utilization. |

Replay these three decisions through the calculator, renderer and checker:

```sh
PYTHONPATH=tests python3 -B -m unittest test_decision_card.PoolCallerTests.test_crossing_sync_worker_threshold_needs_causal_evidence
```

For a measured intervention that helped and still missed its target, see the [whoami CPU card](calibration/whoami/observed-card.md).

### What changes with 50 threads per worker?

This version runs the same handler and targets the same 2,000 requests/s. Fifty threads can contend for ten slots in a worker.

## Decision: change a setting
- **Why:** database connection pool breaks first at 1000 rps; the target is 2000 rps (100x the user-provided baseline of 20 rps). At the assumed 40 ms, the target needs 80 slots. 4 pools of 25 supply 100. 1 replica × 4 workers × 10 slots = 40 configured connections. Per-worker checkout bound: 50 × 1 + 0 = 50 (200 simultaneous across all workers). Sample: 10 checked out, 40 waiting (`checkout-sample.json:1`). Database budget 250 less 10 reserved = 240 across 4 pools. `app/db.py:6` sets `pool_size=10, max_overflow=0`.
- **Change:** `app/db.py:6` `pool_size` from `10` to `25`
- **Cost:** unknown
- **Check first:** peak waiters with all ten slots checked out from SQLAlchemy pool instrumentation per worker over the peak hour. At most 0 waiters, keep the current setting.
- **Next limit after this:** database connection pool at 2500 rps

The checkout sample uses SQLite and SQLAlchemy QueuePool. The predicted service rate uses an assumed 40 ms connection hold. [Reproduce the checkout sample](tests/fixtures/threaded_postgres/measure.py)

## Install

Needs `python3` 3.9+. No packages.

```bash
git clone https://github.com/nishank23/system-design-from-code.git
cd system-design-from-code
```

Install the inner `system-design-from-code/` folder (the one with `SKILL.md`) into your agent's skills folder:

```bash
./install.sh --claude              # ~/.claude/skills
./install.sh --codex               # ~/.codex/skills
./install.sh --opencode <project>  # <project>/.opencode/skills: OpenCode loads skills per project
```

Rerunning it updates a copy it installed. It refuses to overwrite a copy whose files have changed since, or one it did not install that differs from this checkout: move that copy aside first.

## Use

Use the prompt above for a single card. For a full report with a costed plan, ask:

> What breaks first at 10x and 100x our load? Give me the full report with a step-by-step scaling plan and the monthly AWS cost of each step. Don't modify the code.

**If your peak is unknown, say so.** The card can calculate a resource breakpoint and the present-day peak that would reach it at 10×. It asks how to measure the missing peak and leaves dependent target utilization and readiness unknown. Supply a traffic export or your observed peak on the next run. You can also explicitly request a hypothetical rate.

The skill only reads your project. Each run writes to a new folder, `.scale-plan/<UTC timestamp>/` (for example `.scale-plan/20261115T074400Z/`):

| File | Contents |
|---|---|
| `decision.json` | The editable decision and its evidence |
| `decision.md` | The rendered decision card |
| `model.json`, `capacity.json` | Calculation inputs and results |
| `run.json`, `checks.json` | Stage times and check results |
| `REPORT.md`, `report.html` | Full report only: the write-up and a one-page summary for a client |
| `plan.json`, `prices.json`, `pages/` | Full report only: the plan, each price, and a saved copy of its source page |

## How answers are checked

Standard-library Python scripts in `system-design-from-code/scripts/` do the mechanical work:

| Script | Job |
|---|---|
| `scan_repo.py` | Lists lines that look like capacity settings |
| `stage.py` | Records when each stage starts and ends |
| `capacity_calc.py` | Does all the arithmetic and drafts the decision card |
| `ingest_metrics.py` | Turns a metrics export into a measured peak |
| `fetch_prices.py`, `check_prices.py` | Fetch official prices and confirm each one is on its saved page |
| `check_artifacts.py` | Confirms quotes match the cited lines and the card matches the numbers |
| `compare_runs.py` | Explains what changed since the last run |
| `compare_options.py` | Replays one checked HTTP card and compares independent proposed changes |
| `render_report.py` | Builds `report.html` |

Recheck a finished card from the skill checkout. Substitute the analyzed repository, the output directory and the run start time from `run.json`. For a full report, use `--mode full`.

```bash
python3 system-design-from-code/scripts/check_artifacts.py --mode card --repo <repo> --out <repo>/.scale-plan/<UTC timestamp> --since <run start UTC>
```

## Limits

This is a calculation, not a load test.

- Break points assume load grows in a straight line. Real systems usually slow down sooner.
- Config shows what was intended, not what is deployed.
- Prices are public list prices, never converted between currencies. Current spend is unknown unless you give it.
- The checker confirms a quoted line exists. It cannot confirm the agent understood it.

## Evidence so far

- **README usability:** a clean-checkout pilot timed the demo and a checked card on a separate upstream repository. The five-person reader test is pending. [Timings, repairs and test protocol](docs/readme-usability.md)
- **Real projects:** Codex named a first limit in each of four open-source projects (akhq, kutt, listmonk, linkding) on 13 November 2026. Nobody load-tested them, and the runs predate the current checks.
- **Load tests:** in [calibration](calibration/README.md), 1 of 4 predictions from source alone landed within 2x. All four were too low, because the assumed time per request was too high. With measured CPU time, two predictions came within 20% of the measured break point.
- **With vs without the skill:** the [held-out benchmark](evals/holdout/README.md) has produced no valid comparison yet.

## Repository

| Folder | Contents |
|---|---|
| `system-design-from-code/` | The skill: `SKILL.md`, `references/`, `scripts/` |
| `tests/` | Script tests and four small test projects |
| `evals/` | Prompts, answer keys and the agent benchmark harness |
| `calibration/` | Docker load tests that score the skill's predictions |

## Tests

All offline:

```bash
python3 -m unittest discover -s tests            # skill scripts, Python 3.9+
python3 -m unittest discover -s evals/tests      # harness, Python 3.11+
python3 -m unittest discover -s evals/trigger    # trigger runner, Python 3.11+
```

## Licence

[MIT](LICENSE)
