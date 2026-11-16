# system-design-from-code

A skill for coding agents (Claude Code, Codex, OpenCode). Point it at a project you already have and ask what breaks first when traffic grows. It reads the code and the infrastructure files, works out the load at which each part runs out, and answers with one decision: keep it as it is, change a setting, add capacity, or measure something first. Ask for the full report and it adds a plan with a monthly cost for each fix.

Every number in the answer points at the line of code it came from, and the sums are done by a script, so you can check them.

## What a run looks like

One of the test projects in this repo is a small API. Its `Dockerfile` starts 4 gunicorn workers, and `app/db.py` gives each worker a pool of 10 database connections. Asked whether it copes with 100 times today's load, the skill answers with a decision card:

```markdown
## Decision: change a setting

- **Why:** database connection pool breaks first at 1000 rps; the target is 2000 rps. `app/db.py:6` sets `pool_size=10, max_overflow=0`.
- **Change:** `app/db.py:6` `pool_size` from `10` to `25`
- **Cost:** USD 0.00 per month
- **Check first:** mean time a request holds a connection, from a load test of GET /items. Above 80 ms this change is not enough.
- **Next limit after this:** database connection limit at 1250 rps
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

An agent can write a confident answer that is wrong. Eight small scripts, all standard-library Python, do the mechanical work and limit how wrong it can be.

| Script | What it does |
|---|---|
| `scan_repo.py` | Lists the lines that look like capacity settings, so the agent knows where to start reading. It proposes; the agent still reads the code and decides. |
| `capacity_calc.py` | Does all the arithmetic, so no number is worked out in the agent's head |
| `ingest_metrics.py` | Turns a metrics export into a measured peak and average. It refuses an export shorter than 24 hours as a peak. |
| `fetch_prices.py` | Downloads the official AWS bulk price feed and saves only the records asked for. If the download fails it says so and writes nothing. |
| `check_prices.py` | Confirms each price appears on the saved copy of the page it is said to come from |
| `check_artifacts.py` | Confirms each quoted line is in the file at the cited place, that the saved results match a fresh calculation, and that the card and the report say what those results say: the decision, the break point, the old value of a setting to change |
| `compare_runs.py` | Says what changed between two runs (first failure, break point, cost) and which cited source lines explain it |
| `render_report.py` | Builds `report.html` from the result files only |

You can rerun the checks on a finished run:

```bash
python3 system-design-from-code/scripts/check_artifacts.py --repo <repo> --out <repo>/.scale-plan/<UTC timestamp> --since <run start UTC>
```

## What it cannot tell you

This is a calculation, not a load test.

- The break points assume load grows in a straight line unless the model says otherwise. Real systems usually slow down before they reach the calculated limit.
- Without metrics, today's load is a guess, and "10x" means ten times that guess. In that case, read the absolute figure ("breaks at 1000 requests per second") and ignore the multiplier.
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
- Nobody has load-tested these projects to confirm the limits.
- In the one side-by-side test so far (one fixture, one run each), Codex with the skill and Codex without it both found the right first limit. The skill run put the fix first in its plan and passed one more automated check, but used about 25% more tokens and a reviewer scored it 10 out of 12 against 11 for the run without the skill. One run each proves nothing in either direction.

## Repository layout

| Folder | Contents |
|---|---|
| `system-design-from-code/` | The skill you install: `SKILL.md`, `references/`, `scripts/` and an example report |
| `tests/` | Tests for the scripts, with four small test projects |
| `evals/` | Test prompts, expected answers, and the harness that runs agents with and without the skill |

## Tests

```bash
python3 -m unittest discover -s tests            # the skill's scripts, Python 3.9+
python3 -m unittest discover -s evals/tests      # harness, Python 3.11+
python3 -m unittest discover -s evals/trigger    # trigger runner, Python 3.11+
```

All three run offline.

## Licence

[MIT](LICENSE)