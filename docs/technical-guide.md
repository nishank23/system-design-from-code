# Technical guide

[Start here](../README.md) · [Example questions](examples.md) · [Installation help](#installation-help) · [Run offline](#quick-start-without-an-agent) · [Compare changes](#compare-proposed-changes) · [Verify a report](#check-a-saved-report) · [Tests](#tests)

You can [install with one command](../README.md#install) from your app’s folder. For the Python examples below, use a [downloaded copy](#install-from-a-downloaded-copy) and Python 3.9+. A coding assistant uses its own account, permissions and usage limits.

## Installation help

The [demo](../README.md#try-the-demo) and installer work without a GitHub login. Use macOS, Linux or Windows with WSL.

| What you need | How to check |
| --- | --- |
| Node.js 18 or newer with npx | `node --version` and `npx --version` |
| Python 3.9 or newer | `python3 --version` |
| Git | `git --version` |

If you don’t have Node.js or Git, [use a ZIP file](#install-from-a-downloaded-copy).

To see your choices without installing the skill, run the following command.

```bash
npx github:nishank23/system-design-from-code --help
```

For OpenCode, run the command in your project folder or give the installer a path, for example `npx github:nishank23/system-design-from-code --opencode "../my app"`.

| Assistant | Where to find the installed `SKILL.md` |
| --- | --- |
| [Claude Code](https://code.claude.com/docs/en/skills) | `~/.claude/skills/system-design-from-code/` |
| [Codex](https://developers.openai.com/codex/skills/) | `~/.agents/skills/system-design-from-code/` |
| [Google Antigravity](https://antigravity.google/docs/skills/) | `~/.gemini/config/skills/system-design-from-code/` |
| OpenCode | `.opencode/skills/system-design-from-code/` inside the app you selected |

Here, `~` means your home folder. The installer updates an existing Codex copy in `~/.codex/skills/` if that’s your only copy.

### Troubleshooting and updates

- **Can’t download?** Check that Git can read the repository with `git ls-remote https://github.com/nishank23/system-design-from-code.git HEAD`. If the GitHub page opens in your browser but Git fails, use the [download option](#install-from-a-downloaded-copy).
- **Can’t see the skill?** Check that the folder printed by the installer contains both `SKILL.md` and `scripts/card_run.py`. Open your app in a new chat. In Codex CLI, try `/skills`. In Antigravity CLI, use `/skills reload`. If you see two copies, check the older skills directories.
- **Updating?** Repeat the [npx command](../README.md#install) and choose the same assistant. If you installed from a downloaded copy, get a fresh ZIP or run `git pull --ff-only` in your clone and repeat the steps below. The installer compares file hashes and stops if it detects local changes.
- **Local changes?** Back up the edited copy outside the skills folder before moving it aside. Reinstall, then review your edits before restoring them.
- **Removing the skill?** Move only the installed `system-design-from-code` folder out of the skills directory. Your project’s reports stay in place.

### Install from a downloaded copy

If you don’t have Node.js or prefer to work offline, open the [project on GitHub](https://github.com/nishank23/system-design-from-code), select **Code → Download ZIP** and unzip it. You can also use an existing Git clone. Open a terminal in the folder that contains `install.sh` and `README.md`.

Choose one command. For OpenCode, replace `../my app` with the path to your project.

| Assistant | Command |
| --- | --- |
| Claude Code | `sh install.sh --claude` |
| Codex | `sh install.sh --codex` |
| Google Antigravity | `sh install.sh --antigravity` |
| OpenCode | `sh install.sh --opencode "../my app"` |

To try the demo offline without installing the skill, run this command in the same folder.

```sh
python3 -B system-design-from-code/scripts/card_run.py --demo
```

## Understand the demo

The [two sample reports](../README.md#how-answers-are-checked) use the same Flask handler and a supplied starting rate of 20 requests per second. Both ask about 100 times that rate.

| Input | What it tells you |
| --- | --- |
| Configuration | Four Gunicorn workers have ten SQLAlchemy connections each, with no overflow. |
| Observation | In a controlled [threaded sample](../tests/fixtures/threaded_postgres/measure.py) using SQLite and QueuePool, ten connections were busy and forty callers waited in one process. |
| Assumption | The synchronous worker time of 0.63–2.5 ms per request comes from calibration. Replace it with the observed mean during your busiest hour. The threaded example assumes a 40 ms database hold. |
| Calculation | Four synchronous workers reach 70% utilization at `4 × 0.70 / 2,000 = 1.4 ms` per request. In the threaded case, `2,000 × 0.040 = 80` connections are needed on average. |

### What if each request takes 1.6 ms?

At 2,000 requests per second, `2,000 × 0.0016 / 4 = 80%`. Distinguish the delay **before** a worker takes a request from the time it spends waiting **inside** the request. These three examples use constructed observations.

| What you measure at the same peak | What to try |
| --- | --- |
| 3 ms waiting for a worker, zero downstream queue time, CPU at 40% and database at 35% | Try five workers. With the same service time, utilization falls to `3.2 / 5 = 64%`. Recheck the queues and database. |
| No wait for a worker, 1.2 ms waiting downstream and database at 100% | Keep four workers and investigate the database queue. |
| Only the request rate, worker count and mean duration | Measure the two waits separately, alongside CPU and database utilization. |

Replay all three decisions through the calculator, renderer and checker.

```sh
PYTHONPATH=tests python3 -B -m unittest test_decision_card.PoolCallerTests.test_crossing_sync_worker_threshold_needs_causal_evidence
```

A [historical test](../calibration/docker_postgres/diagnosis.md) with a one-vCPU quota saturated the app CPU at about 1,800 requests per second. The [whoami CPU card](../calibration/whoami/observed-card.md) shows an improvement that still missed its target.

## Supported setups

You can review two types of Python projects without an AI assistant.

- **Flask and Postgres.** Use literal Compose settings for Gunicorn, Flask, SQLAlchemy and Postgres. For multiple builds or routes, select one with `--service api --route '/items/<int:item_id>'` or use `--interactive`. Supply traffic for that route. Threaded connection hold times need separate observations. Shared databases and complex handlers may need manual review.
- **Python Lambda and DynamoDB.** Use Terraform and supply `--peak-invocations-per-second`. Measure DynamoDB write units separately.

For other architectures, ask your coding assistant to [trace the workload](../README.md#ask-your-coding-agent). [Source analysis requirements](../system-design-from-code/references/reporting.md#standalone-source-analysis)

### Quick start without an agent

Open a terminal in the [downloaded folder](#install-from-a-downloaded-copy). Replace `./my-service` with the path to your project. This checks what might happen at ten times the traffic.

```bash
python3 -B system-design-from-code/scripts/card_run.py analyze --repo ./my-service --target 10x
```

If the current traffic is unknown, the report explains what to measure. The command saves the result in a new folder under `.scale-plan/` in your project.

### Supply a peak rate

If you know how many requests arrived during the busiest minute, divide that count by 60. For example, 1,200 requests in a minute gives an average of 20 requests per second.

Choose one command below and replace `./my-service` with your service directory.

```sh
python3 -B system-design-from-code/scripts/card_run.py analyze --repo ./my-service --target 10x --peak-rps 20
python3 -B system-design-from-code/scripts/card_run.py analyze --repo ./my-service --target 10x --interactive
python3 -B system-design-from-code/scripts/card_run.py analyze --repo ./my-service --target 10x --metrics metrics/peak.csv --timestamp time --count requests --bucket-seconds 3600
```

The first command models 200 requests per second at the target. It returns **keep** on the synchronous Flask example. The supplied value is labeled user-provided.

Only the second command asks questions. Press Enter for unknown, type `view` to inspect a file during review or `q` to cancel.

The third expects at least 24 hours of hourly counts for one labeled workload. For requests per second use `--rate`. Keep measured exports inside the service directory. In a Git repository they must match the current commit. Outside Git they must predate the run.

## Optional measurements

For a Flask API with a traffic series and matching per-route connection holds, try the raw exports on a fresh copy.

```sh
sample=$(mktemp -d)
cp -R tests/fixtures/measured_routes/repo "$sample/shop"
python3 -B system-design-from-code/scripts/card_run.py analyze --repo "$sample/shop" --target 10x --metrics metrics/requests.csv --route-peak metrics/route_peak.json
```

Expect a busiest-hour mean of 50 requests/s and a modeled demand of 39.5 connections for 20 slots at 10×. Search accounts for 91% of demand. [Export fields and pool selection](../system-design-from-code/references/reporting.md#measured-routes)

For a Python 3.12 sync service with a Compose `cpus` quota, add `--cpu-observation metrics/cpu.json` to the quick start. Capture service CPU seconds and successful requests over the same low-load windows. The CLI shows the sample spread, headroom warning and modeled saturation separately when CPU limits the target. [CPU capture and export format](../system-design-from-code/references/reporting.md#measured-service-cpu)

## Compare proposed changes

In the same terminal as the [sample run](#optional-measurements), compare each proposed change against the same report. This command reads the card and rechecks its sources without changing the original run.

```sh
python3 -B system-design-from-code/scripts/compare_options.py --repo "$sample/shop" --run "$sample/shop"/.scale-plan/* --endpoint "GET /catalog/search" --query-hold-ms 30 --cache-hit 0.8 --pool-size 60 --workers 8
```

At 500 requests/s, a 30 ms mean search checkout would bring demand to 12.5 slots. If 80% of searches skipped checkout, demand would be 10.7. Both are hypothetical. Increasing the pool to 60 leaves demand at 39.5. The export alone cannot tell us whether more workers help. Profile search first. At this mix the mean hold must drop below 35 ms to stay under 70% utilization without resizing.

For your own card, pass one exact run directory. Add `--format json` for the numbers and assumptions. [Options and cost inputs](../system-design-from-code/references/reporting.md#compare-proposals)

## Check a saved report

Open `.scale-plan/` in your project. Each review has its own folder named after the time it ran. Open `decision.md` in the folder you want to check.

| If the report says | What to do next |
| --- | --- |
| **Keep** | Leave the current setup in place for the traffic you asked about. |
| **Measure first** | Use the **Check first** line to collect the missing information. |
| **Change a setting** or **Change the code** | Test the proposed change and compare it with the current version at the same traffic level. |
| **Add capacity** | Check how much extra capacity would help and what it would cost. |

Keep the source and the run folder together. Use `--out` to save a new run elsewhere.

After the [sample run](#optional-measurements), run this in the same terminal. The fresh sample has exactly one report. For your own project, replace the wildcard with one exact run directory. Use `--mode full` for a full report.

```sh
python3 -B system-design-from-code/scripts/check_artifacts.py --mode card --repo "$sample/shop" --out "$sample/shop"/.scale-plan/*
```

| File | Contents |
|---|---|
| `decision.json` | The editable decision and its evidence |
| `decision.md` | The rendered decision card |
| `model.json`, `capacity.json` | Calculation inputs and results |
| `run.json`, `checks.json` | Stage times and check results |
| `REPORT.md`, `report.html` | Full report with the write-up and a one-page summary for a client |
| `plan.json`, `prices.json`, `pages/` | Full report with the plan, each price, and a saved copy of its source page |

Agent notes stay in `model.json`. For older cards containing `interpretation`, regenerate the draft in a fresh run before rechecking it.

### Scripts

These scripts live in [system-design-from-code/scripts](../system-design-from-code/scripts/).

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

## Evidence and limits

The model assumes demand grows in proportion to traffic by default. Fixed background CPU use and explicit growth curves can make one component reach the warning threshold first and a different component run out of capacity first. Unknown traffic leaves target utilization and readiness unknown. The cost model uses list prices in their original currency. Actual spend remains unknown until supplied.

- **README usability.** A clean-checkout pilot timed the demo and a checked card on a separate upstream repository. The five-person reader test is pending. [Timings, repairs and test protocol](readme-usability.md)
- **Real projects.** Codex named a first limit in each of four open-source projects (akhq, kutt, listmonk, linkding) on 13 November 2026. Nobody load-tested them, and the runs predate the current checks.
- **Load tests.** In [calibration](../calibration/README.md), 1 of 4 predictions from source alone landed within 2x. All four were too low, because the assumed time per request was too high. With measured CPU time, two predictions came within 20% of the measured break point.
- **With vs without the skill.** The [held-out benchmark](../evals/holdout/README.md) has produced no valid comparison yet.

## Repository

| Folder | Contents |
|---|---|
| [system-design-from-code/](../system-design-from-code/) | The instructions, reference guides and Python scripts your assistant uses |
| [bin/](../bin/) | The menu you see when you run the installer |
| [docs/](./) | [Example questions](examples.md), guides and the [interactive demo](challenge.html) you can open locally |
| [tests/](../tests/) | Automated tests and [sample projects](../tests/fixtures/) |
| [evals/](../evals/) | Prompts, answer keys and [how the comparisons work](../evals/harness/EVALUATION.md) |
| [calibration/](../calibration/README.md) | Load tests that compare predictions with measurements |

## Tests

Run from the repository root. The Docker sandbox tests use a fake agent and require a running Docker daemon.

```bash
python3 -m unittest discover -s tests            # skill scripts, Python 3.9+
python3 -m unittest discover -s evals/tests      # harness, Python 3.11+
python3 -m unittest discover -s evals/trigger    # trigger runner, Python 3.11+
```

[Back to the README](../README.md)
