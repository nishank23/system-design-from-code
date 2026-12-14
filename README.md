# System Design from Code

**Would a larger database pool actually help at 10× traffic?** Ask your coding agent to trace a request through your service, check the arithmetic and give you one decision with the measurement that could reverse it.

**[Install for Claude Code, Codex, Antigravity or OpenCode](#install)**

[Try the demo](#try-the-demo) · [Copy a prompt](#ask-your-coding-agent) · [Run without an agent](#quick-start-without-an-agent) · [Compare fixes](#compare-proposed-changes) · [Evidence](#evidence-so-far)

## Try the demo

**4 or 40 connections at once?** One replica runs four synchronous Gunicorn workers. Each worker has its own SQLAlchemy pool with `pool_size=10` and `max_overflow=0`. Each request checks out one connection. There are no other callers.

<details>
<summary><strong>I picked 4</strong></summary>

Correct. Each worker serves one request at a time. Four workers can hold four connections on this path. Raising each pool to 25 still leaves four callers.

</details>

<details>
<summary><strong>I picked 40</strong></summary>

Forty is the configured ceiling across the four pools. Each synchronous worker can use only one connection on this route. Raising the ceiling to 100 still leaves four simultaneous checkouts.

</details>

<details>
<summary><strong>What if each worker has 50 threads?</strong></summary>

Now the pool can block requests. A controlled sample recorded ten occupied slots and forty waiters in one worker. At 2,000 requests/s and an **assumed** 40 ms hold, demand reaches 80 connections. Four pools of 25 fit within the example's 240-connection budget. Try the change and measure peak waiters. [Read both checked cards](#worked-example).

</details>

From the checkout root, run both cases at **100×** using Python 3.9+ alone.

```sh
python3 -B system-design-from-code/scripts/card_run.py --demo
```

Look for **measure first**, then **change a setting**, each with `checks: pass (0 failures)`.

**[Try your own proposal](#install)** in your service repository.

> Use system-design-from-code. Should we raise our checkout pool from 10 to 25 at 10× traffic? Trace the callers, give me a checked card and tell me what would change your answer.

## Install

Use a terminal on macOS, Linux or WSL with **Python 3.9+**. The skill uses the standard library. No package install, database or API key is needed for the demo.

**1. Get this checkout once.** Already have it? Open the folder containing `install.sh` and skip to step 2. Otherwise, sign in with an account that can read the repository, then clone it or choose **Code → Download ZIP** on GitHub and extract it.

```sh
git clone https://github.com/nishank23/system-design-from-code.git
cd system-design-from-code
```

**2. Open your agent below.** Run its command from the folder with `install.sh`. Each installation copies only the skill folder. You can run another agent's command from the same checkout.

<details>
<summary><strong>Claude Code</strong> · personal install</summary>

```sh
sh install.sh --claude
```

Open a new Claude Code session in your **service repository** and send this prompt.

```text
/system-design-from-code What breaks first at 10× traffic?
Trace one request and cite the limiting setting.
Give me a checked card and one measurement to take.
Leave my source unchanged.
```

Installed to `~/.claude/skills/system-design-from-code/`. [Claude Code skills guide](https://code.claude.com/docs/en/skills)

</details>

<details>
<summary><strong>Codex</strong> · personal install</summary>

```sh
sh install.sh --codex
```

Open your **service repository** in a new Codex session. In the CLI, type `/skills` to check discovery or use the skill directly.

```text
$system-design-from-code What breaks first at 10× traffic?
Trace one request and cite the limiting setting.
Give me a checked card and one measurement to take.
Leave my source unchanged.
```

New installs go to `~/.agents/skills/system-design-from-code/`. If your only copy is under `~/.codex/skills/`, the installer updates it in place. [Codex skills guide](https://developers.openai.com/codex/skills/)

</details>

<details>
<summary><strong>Google Antigravity</strong> · App, CLI and IDE</summary>

```sh
sh install.sh --antigravity
```

Start a new conversation in your **service repository**. In the App or CLI, use this slash command. In the IDE, use the [plain-language prompt](#ask-your-coding-agent).

```text
/system-design-from-code What breaks first at 10× traffic?
Trace one request and cite the limiting setting.
Give me a checked card and one measurement to take.
Leave my source unchanged.
```

Installed to `~/.gemini/config/skills/system-design-from-code/`. The CLI also supports `/skills reload`. [Antigravity skills guide](https://antigravity.google/docs/skills/)

</details>

<details>
<summary><strong>OpenCode</strong> · one project</summary>

Replace `../my-service` with the directory of the service you want to analyze.

```sh
sh install.sh --opencode ../my-service
```

Open that project in OpenCode and use the [plain-language prompt](#ask-your-coding-agent). The skill lives under `.opencode/skills/system-design-from-code/` in the project.

</details>

**3. Check the result.** The installer prints `installed` and the destination. After your agent finishes a card, open `decision.md` under `.scale-plan/<UTC timestamp>/` in the service repository. Look for a specific limit, the evidence behind it and a measurement that could change the decision.

<details>
<summary><strong>Update, verify or troubleshoot an install</strong></summary>

- **Update** your checkout with `git pull --ff-only` or extract the newer ZIP into a fresh directory. Rerun the same install command. The installer checks its saved file hashes before replacing a copy.
- **Local edits detected?** Back up your edited skill outside the skills folder before moving it aside. Rerun the installer and review your edits before restoring any of them.
- **No skill in chat?** Check that the printed destination contains `SKILL.md` and `scripts/card_run.py`. Start a new session in the service repository. If two versions appear, check for an older copy in a different skills directory.
- **Clone returns 404?** Check repository access and the Git account used by your terminal. If you can open the repository in your browser, use **Code → Download ZIP**.
- **No Python?** Check `python3 --version` in the same environment your agent uses. Run `sh install.sh --help` to see all targets.
- **Remove** the skill by moving only the printed `system-design-from-code` directory out of the skills folder. Existing reports stay in your service repository.

</details>

## Ask your coding agent

Start with a decision. If the peak is unknown, say so. The agent can trace a limit and tell you which observation would settle the question.

<details open>
<summary><strong>Would more background workers help?</strong></summary>

```text
Use system-design-from-code. Would more background workers
keep receipt emails on time at 10× traffic? I don't know our peak.
Trace the enqueue condition and worker limits.
What should I measure first?
```

Follow up with your own numbers. These sample counts mean 30 successful checkouts/s and six receipt jobs/s.

```text
Our busiest five minutes had 9,000 successful checkouts
and 1,800 receipt jobs enqueued across all replicas.
Does this change your recommendation? Which input is still missing?
```

</details>

<details>
<summary><strong>Should we optimize a query, cache it or resize the pool?</strong></summary>

```text
Use system-design-from-code. Compare a faster search query,
a cache and a larger connection pool at 10× traffic.
Hold the traffic mix constant. Separate measured inputs
from assumptions and tell me what would reverse your choice.
```

[Run this comparison on sample data](#compare-proposed-changes)

</details>

<details>
<summary><strong>What would 10× and 100× cost?</strong></summary>

```text
Use system-design-from-code. What breaks first at 10× and 100× our load?
Give me an ordered scaling plan and the monthly AWS cost of each step.
Cite prices, mark missing costs unknown and leave the code unchanged.
```

A full report can require online pricing sources. The offline demo and calculator need no network access.

</details>

## Worked example

![Four synchronous callers can use four connections across forty configured slots. Fifty threads per worker can exhaust a ten-slot pool.](docs/pool-comparison.svg)

The demo starts at 20 requests/s and models 2,000 requests/s. Both deployments run the same Flask handler. Change the worker model and the recommendation changes with it.

<details>
<summary><strong>Read the synchronous card</strong> · measure first</summary>

## Decision: measure first
- **Why:** request worker capacity has a modeled limit of 1600 rps to 6349 rps. The target is 2000 rps. At 1.4 ms/request, 4 workers reach 70% utilization. 1 replica × 4 workers × 10 slots = 40 configured connections. Per-worker checkout bound: 1 × 1 + 0 = 1 (4 simultaneous across all workers). A larger pool cannot serve another caller. `Dockerfile:6` sets `"--workers", "4"`.
- **Change:** none
- **Cost:** USD 0.00 per month
- **Check first:** mean hold time for request worker capacity from worker request start and finish times over the peak hour. Above 1.4 ms, measure pre-dispatch queue delay versus downstream wait, with CPU and database headroom for request worker capacity before choosing a change.
- **Next limit after this:** unknown

</details>

<details>
<summary><strong>Read the threaded card</strong> · try a larger pool</summary>

## Decision: change a setting
- **Why:** database connection pool breaks first at 1000 rps; the target is 2000 rps (100x the user-provided baseline of 20 rps). At the assumed 40 ms, the target needs 80 slots. 4 pools of 25 supply 100. 1 replica × 4 workers × 10 slots = 40 configured connections. Per-worker checkout bound: 50 × 1 + 0 = 50 (200 simultaneous across all workers). Sample: 10 checked out, 40 waiting (`checkout-sample.json:1`). Database budget 250 less 10 reserved = 240 across 4 pools. `app/db.py:6` sets `pool_size=10, max_overflow=0`.
- **Change:** `app/db.py:6` `pool_size` from `10` to `25`
- **Cost:** unknown
- **Check first:** peak waiters with all ten slots checked out from SQLAlchemy pool instrumentation per worker over the peak hour. At most 0 waiters, keep the current setting.
- **Next limit after this:** database connection pool at 2500 rps

The checkout sample uses SQLite and SQLAlchemy QueuePool. The predicted service rate uses an assumed 40 ms connection hold. [Reproduce the checkout sample](tests/fixtures/threaded_postgres/measure.py)

The checkout sample uses SQLite and SQLAlchemy QueuePool. The projected service rate assumes a 40 ms hold. [Reproduce the sample](tests/fixtures/threaded_postgres/measure.py)

</details>

<details>
<summary><strong>What if the mean worker time changes?</strong> · inspect the calculation</summary>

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

Run the regression test to replay these decisions through the calculator, renderer and checker.

```sh
PYTHONPATH=tests python3 -B -m unittest test_decision_card.PoolCallerTests.test_crossing_sync_worker_threshold_needs_causal_evidence
```

For a measured intervention that helped and still missed its target, see the [whoami CPU card](calibration/whoami/observed-card.md).

</details>

<details>
<summary><strong>Watch the terminal demo</strong></summary>

![Terminal demo showing the synchronous decision and the threaded comparison](docs/demo.gif)

</details>

To play the interactive version offline, open [docs/challenge.html](docs/challenge.html) from your downloaded checkout in a browser. GitHub displays its source.

## Quick start without an agent

From the checkout root, replace `./my-service` with a service directory. This path runs offline with Python 3.9+ and the standard library.

```sh
python3 -B system-design-from-code/scripts/card_run.py analyze --repo ./my-service --target 10x
```

With the sync Flask example and no peak, expect **measure first** and `checks: pass (0 failures)`. The card asks for the busiest minute's request count divided by 60. The terminal prints a guided rerun command. Each run saves its evidence and `decision.md` under the service’s `.scale-plan/<UTC timestamp>/`. Use `--out` to choose a new directory elsewhere.

<details>
<summary><strong>Supply a peak, answer questions or import a CSV</strong></summary>

Choose one command for the type of input you have.

```sh
python3 -B system-design-from-code/scripts/card_run.py analyze --repo ./my-service --target 10x --peak-rps 20
python3 -B system-design-from-code/scripts/card_run.py analyze --repo ./my-service --target 10x --interactive
python3 -B system-design-from-code/scripts/card_run.py analyze --repo ./my-service --target 10x --metrics metrics/peak.csv --timestamp time --count requests --bucket-seconds 3600
```

The supplied 20 requests/s gives a 200 requests/s target and **keep** for the sync example. The CLI labels that peak user-provided. Only `--interactive` asks questions. Press Enter for unknown, type `view` to inspect a file during review, or `q` to cancel.

The last command expects at least 24 hours of hourly counts for one labeled workload. Use `--rate` for requests/s. A measured export must be inside the service directory and match HEAD in Git or predate the run outside Git.

</details>

The standalone analyzer supports literal Compose settings for Gunicorn, Flask, SQLAlchemy and Postgres, or Terraform for Python Lambda and DynamoDB. Lambda uses `--peak-invocations-per-second`. Threaded hold times and DynamoDB write units need separate measurements. For several builds or GET handlers, select the exact Compose service and Flask path with `--service api --route '/items/<int:item_id>'` or use `--interactive`. Supply the peak for that route. Shared database clients and complex handlers still need review. [Input and review details](system-design-from-code/references/reporting.md#standalone-source-analysis) · [Install the agent workflow](#install)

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

In the same terminal as the [sample run](#optional-measurements), compare independent hypotheses against the same checked run. This command reads the card and rechecks its sources without changing the original run.

```sh
python3 -B system-design-from-code/scripts/compare_options.py --repo "$sample/shop" --run "$sample/shop"/.scale-plan/* --endpoint "GET /catalog/search" --query-hold-ms 30 --cache-hit 0.8 --pool-size 60 --workers 8
```

At 500 requests/s, a 30 ms mean search checkout would bring demand to 12.5 slots. If 80% of searches skipped checkout, demand would be 10.7. Both are hypothetical. Increasing the pool to 60 leaves demand at 39.5. The export alone cannot tell us whether more workers help. Profile search first. At this mix the mean hold must drop below 35 ms to stay under 70% utilization without resizing.

For your own card, pass one exact run directory. Add `--format json` for the numbers and assumptions. [Options and cost inputs](system-design-from-code/references/reporting.md#compare-proposals)

## How answers are checked

Each run writes a fresh `.scale-plan/<UTC timestamp>/` directory. Start with `decision.md`. Keep the source and run artifacts together for replay.

| File | Contents |
|---|---|
| `decision.json` | The editable decision and its evidence |
| `decision.md` | The rendered decision card |
| `model.json`, `capacity.json` | Calculation inputs and results |
| `run.json`, `checks.json` | Stage times and check results |
| `REPORT.md`, `report.html` | Full report only: the write-up and a one-page summary for a client |
| `plan.json`, `prices.json`, `pages/` | Full report only: the plan, each price, and a saved copy of its source page |

<details>
<summary><strong>Inspect the scripts and replay a checked card</strong></summary>

These scripts live in `system-design-from-code/scripts/`.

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

After [running the sample](#optional-measurements), recheck its one finished card from the same terminal. The checker accepts `--out <repo>/.scale-plan/<UTC timestamp>`. For your own service, supply its path and one exact run directory. For a full report, use `--mode full`.

```bash
python3 -B system-design-from-code/scripts/check_artifacts.py --mode card --repo "$sample/shop" --out "$sample/shop"/.scale-plan/*
```

</details>

## Limits

- A passing check confirms that cited lines match and calculations replay. A reviewer still needs to verify the interpretation and what is running in production.
- The default model scales demand linearly. Fixed background CPU and explicit growth curves can move the first warning to a different resource from the first saturation. Use a load test to verify the prediction.
- Unknown traffic leaves target utilization and readiness unknown. Supply a peak rate or a traffic export to refine the decision.
- Costs use public list prices in their original currency. Actual spend stays unknown until supplied.
- Agent notes stay in `model.json`. Regenerate older cards containing `interpretation` in a new run before checking them with this version.

## Evidence so far

- **README usability.** A clean-checkout pilot timed the demo and a checked card on a separate upstream repository. The five-person reader test is pending. [Timings, repairs and test protocol](docs/readme-usability.md)
- **Real projects.** Codex named a first limit in each of four open-source projects (akhq, kutt, listmonk, linkding) on 13 November 2026. Nobody load-tested them, and the runs predate the current checks.
- **Load tests.** In [calibration](calibration/README.md), 1 of 4 predictions from source alone landed within 2x. All four were too low, because the assumed time per request was too high. With measured CPU time, two predictions came within 20% of the measured break point.
- **With vs without the skill.** The [held-out benchmark](evals/holdout/README.md) has produced no valid comparison yet.

## Repository

| Folder | Contents |
|---|---|
| `system-design-from-code/` | The skill: `SKILL.md`, `references/`, `scripts/` |
| `tests/` | Script tests and four small test projects |
| `evals/` | Prompts, answer keys and the agent benchmark harness |
| `calibration/` | Docker load tests that score the skill's predictions |

## Tests

Run from the repository root. The Docker sandbox tests use a fake agent and require a running Docker daemon.

```bash
python3 -m unittest discover -s tests            # skill scripts, Python 3.9+
python3 -m unittest discover -s evals/tests      # harness, Python 3.11+
python3 -m unittest discover -s evals/trigger    # trigger runner, Python 3.11+
```

[Back to installation](#install)

## License

[MIT](LICENSE)
