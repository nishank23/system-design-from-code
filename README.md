# system-design-from-code

A skill for coding agents (Claude Code, Codex, OpenCode). Point it at a project you already have and ask what breaks first when traffic grows. It reads the code and the infrastructure files, works out the load at which each part runs out, and answers with one decision: keep it as it is, change a setting, add capacity, or measure something first. Ask for the full report and it adds a plan with a monthly cost for each fix.

Every number in the answer points at the line of code it came from, and the sums are done by a script, so you can check them.

## What a run looks like

One of the test projects in this repo is a small API. Its `Dockerfile` starts 4 gunicorn workers, and `app/db.py` gives each worker a pool of 10 database connections. Asked whether it copes with 100 times today's load, the skill answers with a decision card:

```markdown
## Decision: change a setting

- **Why:** database connection pool breaks first at 1000 rps; the target is 2000 rps. `app/db.py:6` sets `pool_size=10, max_overflow=0`.
- **Change:** `app/db.py:6` `pool_size` from `10` to `25`
- **Cost:** unknown
- **Check first:** connections in use at the daily peak, from `pg_stat_activity` on the running database. Above 8 of 10 means this change is not enough.
- **Next limit after this:** database connection limit at 1250 rps, not enough for the 2000 rps target
```

A card is at most 150 words and uses plain names. When the model knows how many people use the system, it gives limits in people and not in requests per second: "between 540,000 and 2,200,000, most likely 1,100,000 active users". The decision is `keep` when every part stays under the warn level at the target, and `measure first` when a number the skill had to assume decides the outcome. On a second run the card adds one line saying what changed since the last one and which source lines explain it.

Ask for the full report and you also get the calculation behind the card:

```text
| Component | Type | Limit | 1x | 10x | 100x | Breaks at (absolute / multiplier) |
|---|---|---|---|---|---|---|
| app DB connection pool | concurrency | 40 | 2% | 20% | 200% FAIL | 1000 arrivals/s / 50.00x |
| Postgres max_connections | concurrency | 50 | 2% | 16% | 160% FAIL | 1250 arrivals/s / 62.50x |

First to fail: app DB connection pool at 50.00x (1000 rps).
```

The limit of 40 is 4 workers times 10 connections, and the model records where it read that:

```json
{ "cite": "app/db.py:6", "quote": "pool_size=10, max_overflow=0" }
```

Then the plan, rechecked after every step:

```text
| Step | Monthly delta | Cumulative delta | Total monthly cost | First to fail after | Breaks at |
|---|---|---|---|---|---|
| 0. Current | USD +0.00 | USD 0.00 | unknown | app DB connection pool | 50.00x (1000 rps) |
| 1. Move Postgres to a larger host with max_connections 300 | USD +40.00 | USD 40.00 | unknown | app DB connection pool | 50.00x (1000 rps) |
| 2. Raise pool_size to 50 per worker | USD +0.00 | USD 40.00 | unknown | app DB connection pool | 250.00x (5000 rps) |
```

The total stays unknown because nobody supplied what the project costs today. The 20 requests per second used as today's load was supplied by the user and is labelled that way. The 40 ms each request holds a connection is an assumption, also labelled, with the load test that would confirm it. The USD 40 comes from an invented test page, not a real provider.

You can reproduce the tables yourself:

```bash
F=tests/fixtures/docker_postgres/artifacts
python3 system-design-from-code/scripts/capacity_calc.py $F/model.json --plan $F/plan.json --prices $F/prices.json
```

## Why I built it

Clients ask "how many users can this handle?" and the usual answer is a guess. General scaling advice starts from a blank whiteboard, but the real limits are already written down in the project: a pool of 10 connections, a job with a 540 second timeout, a daily email cap. I wanted an agent to find those, do the arithmetic, and say plainly which numbers it measured and which it assumed.

It is meant for solo developers and small teams, and for anyone who has just inherited a project and needs to know where it is weak.

## Install

You need `python3` 3.9 or later. There are no packages to install.

```bash
git clone https://github.com/nishank23/system-design-from-code.git
cd system-design-from-code
```

Copy the inner `system-design-from-code/` folder (the one that contains `SKILL.md`) into your agent's skills directory.

```bash
cp -R system-design-from-code ~/.claude/skills/     # Claude Code
cp -R system-design-from-code ~/.codex/skills/      # Codex
```

OpenCode loads skills per project. Run this from the clone, with `<project>` as the repo you want analysed:

```bash
mkdir -p <project>/.opencode/skills
cp -R system-design-from-code <project>/.opencode/skills/
```

## Use

Open your agent inside the project and ask in your own words:

> Will this cope with 10x our load? Don't modify the code.

That gets you a decision card. For the report, the prices and the plan, ask for them:

> What breaks first at 10x and 100x our load? Give me the full report with a step-by-step scaling plan and the monthly AWS cost of each step. Don't modify the code.

If you have real traffic data, give the agent a CSV or JSON export of request counts covering at least 24 hours. It uses the measured peak in place of a guess. Without data, it asks you one question or uses a named scenario and labels it as assumed.

The skill only reads your project. Everything it writes goes into a new folder for that run, `.scale-plan/<UTC timestamp>/` (for example `.scale-plan/20261115T074400Z/`), so an earlier run is never overwritten:

| File | What it is |
|---|---|
| `decision.md` | The decision card |
| `model.json`, `capacity.json` | The inputs and results of the calculation |
| `run.json` | When each stage started and ended |
| `checks.json` | The result of the checks below, with how long each stage took |

The full report adds:

| File | What it is |
|---|---|
| `REPORT.md` | The full report. It opens with a few plain sentences for a non-technical reader. |
| `report.html` | The same numbers on one page, with a bar per component. Made to be sent to a client. |
| `plan.json` | The ordered plan, rechecked by the calculator after every step |
| `prices.json`, `pages/` | Each price used, with a saved copy of the page it came from |
| `architecture.md`, `deployment.json`, `infra-coverage.json` | What the agent found in the repo and which files it read |

## How the answer is checked

An agent can write a confident answer that is wrong. Nine small scripts, all standard-library Python, do the mechanical work and limit how wrong it can be.

| Script | What it does |
|---|---|
| `scan_repo.py` | Lists the lines that look like capacity settings, so the agent knows where to start reading. It proposes; the agent still reads the code and decides. With `--bootstrap` it also writes the starter `run.json`, `deployment.json` and `infra-coverage.json`; `--brief` prints one line per candidate line instead of JSON, without timeouts (the default card run uses it). |
| `stage.py` | Writes the UTC start and end of each stage into `run.json`, so durations come from the clock and not from memory |
| `capacity_calc.py` | Does all the arithmetic, so no number is worked out in the agent's head. With `--emit-card` it drafts the decision card: everything the numbers decide is filled in, and the agent writes only the change, the check and the next limit. |
| `ingest_metrics.py` | Turns a metrics export into a measured peak and average. It refuses an export shorter than 24 hours as a peak. |
| `fetch_prices.py` | Gets official prices and saves exactly what was quoted, with its hash and fetch time: the AWS bulk feed (read as a stream, so a 500 MB feed does not fill memory), the Azure Retail Prices API, or any official page by URL with the excerpt checked on it. If the download fails or the price is not on the page it says so and writes nothing. |
| `check_prices.py` | Confirms each price appears on the saved copy of the page it is said to come from |
| `check_artifacts.py` | Confirms each quoted line is in the file at the cited place, that the saved results match a fresh calculation, and that the card and the report say what those results say: the decision, the break point, the old value of a setting to change |
| `compare_runs.py` | Says what changed between two runs (first failure, break point, cost) and which cited source lines explain it. With `--baseline` it compares a run with an approved one for sign-off: it refuses runs that measure load differently, tells a target edit apart from a real capacity change, lists the evidence gaps, and sets an exit code a CI job can gate on. |
| `render_report.py` | Builds `report.html` from the result files only |

You can rerun the checks on a finished run:

```bash
python3 system-design-from-code/scripts/check_artifacts.py --repo <repo> --out <repo>/.scale-plan/<UTC timestamp> --since <run start UTC>
```

## What it cannot tell you

This is a calculation, not a load test.

- The break points assume load grows in a straight line unless the model says otherwise. Real systems usually slow down before they reach the calculated limit.
- A relative target uses the measured peak or the peak you supply. With unknown traffic the card says `measure first`. For a 10× target and a modeled limit of 25 requests per second, measure whether today's peak reaches 2.5 requests per second.
- Config files show what was intended, not what is deployed. Current spend stays unknown unless you supply it.
- Prices are public list prices. Negotiated rates are not applied, free units and volume tiers only when the run recorded them, and currencies are never converted.
- The checker confirms a quoted line exists where the agent says it does. It cannot confirm the agent understood that line.
- The checker confirms every infrastructure file is listed. It cannot confirm the agent read each one in full.

## Results so far

On 13 November 2026 I ran Codex CLI 0.163.0 (`gpt-6.1-sol`) once on each of four open-source projects, with the prompt above. The skill was not named in the prompt and loaded on its own all four times.

| Project | Stack | First limit it found |
|---|---|---|
| [akhq](https://github.com/tchiotludo/akhq) | Java, Kafka, Helm | Per-tail Kafka consumers run out of memory near 21 req/s |
| [kutt](https://github.com/thedevs-network/kutt) | Node, Postgres, Redis | Visit-analytics workers saturate near 175 req/s |
| [listmonk](https://github.com/knadh/listmonk) | Go, Postgres | Campaign workers (`app.concurrency 10`) and the database pool (`max_open: 25`) |
| [linkding](https://github.com/sissbruecker/linkding) | Python, Django | Background job queue near 5 req/s with 2 uWSGI processes |

All four runs passed the checks as they were on that date, and none modified the project. No traffic data was supplied, so every baseline was labelled as assumed.

Three things to know before you rely on that table:

- The runs are older than the current checks. At the time a citation only had to point at a line that exists; it now has to quote that line. The runs have not been repeated since.
- Nobody has load-tested these projects to confirm the limits. Four small test services have been; see Calibration below.
- In the one side-by-side test so far (one fixture, one run each), Codex with the skill and Codex without it both found the right first limit. The skill run put the fix first in its plan and passed one more automated check, but used about 25% more tokens and a reviewer scored it 10 out of 12 against 11 for the run without the skill. One run each proves nothing in either direction.

## Calibration: checking predictions against load tests

`calibration/` runs four small services under Docker on your own machine, load-tests each one, and compares the break point it measures with the one the skill predicted. It only ever sends traffic to `127.0.0.1`.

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

### How a prediction is made

Each prediction is written before its service is first started, as the skill would write it, from the source alone:

- **The model.** Every capacity setting in the code goes into `model.json`: pools, threads, workers. Any time the code cannot give, such as how long a request holds a connection, is an assumption with a range.
- **The prediction.** `capacity_calc.py` turns the model into `capacity.json`. Its first failure is the prediction.
- **Two exceptions:**
  - `docker_postgres` uses the test fixture's existing analysis.
  - `rails_sidekiq` reuses the test fixture's code. Its new model covers the code the stack actually runs, which includes the overlay described below.

`calibration/predictions.sha256` holds each `capacity.json` hash from before any measurement. `summary.py` marks any prediction edited after that as CHANGED and exits 1. A miss is never fixed by editing the prediction; it is explained in `calibration/<fixture>/diagnosis.md`.

### How a break point is measured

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

### How a result is scored

- **PASS** when prediction and measurement are within 2x of each other.
- **FAIL** otherwise. A run that never broke still counts: when even the lower bound of the measurement is more than 2x from the prediction, the result is FAIL.
- **INCONCLUSIVE** when the ramp ended before the break and the lower bound cannot decide it.
- **Unreliable** when the three runs are more than 1.5x apart. `summary.py` lists unreliable results but leaves them out of the pass rate.

Results depend on the machine, and k6 shares the Docker VM with the services. Close heavy applications first. In this repository's first session, background work on the Mac produced runs from 100 to 1,900 rps for the same service; those were discarded.

### Results so far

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

## Repository layout

| Folder | Contents |
|---|---|
| `system-design-from-code/` | The skill you install: `SKILL.md`, `references/`, `scripts/` and an example report |
| `tests/` | Tests for the scripts, with four small test projects |
| `evals/` | Test prompts, expected answers, and the harness that runs agents with and without the skill |
| `calibration/` | Runs a test project under Docker, load-tests it on localhost and scores the skill's prediction; results in `calibration/results/` |

## Tests

```bash
python3 -m unittest discover -s tests            # the skill's scripts, Python 3.9+
python3 -m unittest discover -s evals/tests      # harness, Python 3.11+
python3 -m unittest discover -s evals/trigger    # trigger runner, Python 3.11+
```

All three run offline.

## Licence

[MIT](LICENSE)