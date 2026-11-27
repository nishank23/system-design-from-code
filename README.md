# system-design-from-code

```bash
git clone https://github.com/nishank23/system-design-from-code.git && cd system-design-from-code && ./install.sh --claude
```

Use `--codex` for Codex or `--opencode <project>` for OpenCode. Try it without an agent: `python3 system-design-from-code/scripts/card_run.py --demo`.

![The demo prints a decision card for a small Flask and Postgres API at 100x its traffic](docs/demo.gif)

A skill for coding agents (Claude Code, Codex, OpenCode) that answers one question about a project you already have: **what breaks first when traffic grows?**

It reads the code and infrastructure files, works out where each part runs out, and gives one decision:

- **keep** it as it is
- **change a setting**
- **add capacity**
- **change the code**
- **measure first**

Every number cites the line of code it came from, and a script does the arithmetic, so you can check the answer. Ask for the full report to also get a step-by-step plan with a monthly cost per step.

## Example

A small API runs 4 gunicorn workers (`Dockerfile`), each with a pool of 10 database connections (`app/db.py`). Asked about 100x today's load, the skill answers:

```markdown
## Decision: change a setting

- **Why:** database connection pool breaks first at 1000 rps; the target is 2000 rps. `app/db.py:6` sets `pool_size=10, max_overflow=0`.
- **Change:** `app/db.py:6` `pool_size` from `10` to `25`
- **Cost:** unknown
- **Check first:** connections in use at the daily peak, from `pg_stat_activity` on the running database. Above 8 of 10 means this change is not enough.
- **Next limit after this:** database connection limit at 1250 rps, not enough for the 2000 rps target
```

Reproduce the numbers behind it:

```bash
F=tests/fixtures/docker_postgres/artifacts
python3 system-design-from-code/scripts/capacity_calc.py $F/model.json --plan $F/plan.json --prices $F/prices.json
```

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

Open your agent in the project and ask:

> Will this cope with 10x our load? Don't modify the code.

For the full report with a costed plan:

> What breaks first at 10x and 100x our load? Give me the full report with a step-by-step scaling plan and the monthly AWS cost of each step. Don't modify the code.

**Have traffic data?** Give it a CSV or JSON export of request counts covering at least 24 hours. Without one, the skill asks for your peak or labels its guess as assumed.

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
| `render_report.py` | Builds `report.html` |

Recheck a finished run:

```bash
python3 system-design-from-code/scripts/check_artifacts.py --repo <repo> --out <repo>/.scale-plan/<UTC timestamp> --since <run start UTC>
```

## Limits

This is a calculation, not a load test.

- Break points assume load grows in a straight line. Real systems usually slow down sooner.
- Config shows what was intended, not what is deployed.
- Prices are public list prices, never converted between currencies. Current spend is unknown unless you give it.
- The checker confirms a quoted line exists. It cannot confirm the agent understood it.

## Evidence so far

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
