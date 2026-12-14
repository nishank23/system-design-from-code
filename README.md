# System Design from Code

**If your app got 10 times as much traffic, what would slow down first?**

This skill helps your AI coding assistant find where users might have to wait. It shows you the relevant code and suggests what to measure before you change anything.

[Try the demo](#try-the-demo) · [Install](#install) · [Ask about your app](#ask-your-coding-agent) · [Explore the repository](#explore-the-repository)

## Try the demo

Try it on a sample store without an AI account or a project of your own. Run this in a terminal with Node.js 18+, Git and Python 3.9+.

```bash
npx github:nishank23/system-design-from-code --demo
```

You should see **measure first**, then **change a setting**. Both examples should say `checks: pass (0 failures)`. [See why the answers differ](#worked-example) or [watch the demo](docs/demo.gif).

<details>
<summary>Setup help and a way to run the demo without Node.js</summary>

Use macOS, Linux or Windows with WSL. If `npx` asks `Ok to proceed?`, check that it lists `github:nishank23/system-design-from-code`, then type `y` and press Enter.

**Have Git and Python only?** Paste both lines into Bash. They download the project into a new `scale-demo` folder and run the same demo.

```bash
git clone --depth 1 https://github.com/nishank23/system-design-from-code.git scale-demo &&
  python3 -B scale-demo/system-design-from-code/scripts/card_run.py --demo
```

</details>

## Install

Open a terminal in your app’s folder and run this command.

```bash
npx github:nishank23/system-design-from-code
```

Choose your assistant by number and press Enter.

1. Claude Code
2. Codex
3. Google Antigravity
4. OpenCode (this project only)

<details>
<summary>Skip the menu and install directly</summary>

**Claude Code**

```bash
npx github:nishank23/system-design-from-code --claude
```

In a new chat, type `/system-design-from-code` followed by your question.

**Codex**

```bash
npx github:nishank23/system-design-from-code --codex
```

In a new chat, type `$system-design-from-code` followed by your question.

**Google Antigravity**

```bash
npx github:nishank23/system-design-from-code --antigravity
```

**OpenCode**

```bash
npx github:nishank23/system-design-from-code --opencode
```

</details>

[Installation help](docs/technical-guide.md#installation-help) · [Install from a ZIP](docs/technical-guide.md#install-from-a-downloaded-copy)

## Ask your coding agent

When you see `installed`, start a new chat in your project and paste this question.

```text
Use system-design-from-code to review this app.
If traffic grew 10 times, what might slow down first?
Show me the code and explain it in plain English.
What should I measure first? Don’t change my code.
```

You can ask even if you don’t know how busy your app gets. Look for **Check first** in the answer to find out what to measure.

[More questions to try](docs/examples.md) · [Find your saved report](docs/technical-guide.md#check-a-saved-report)

## Worked example

**Would more database connections make orders load faster?** In the demo, each order lookup needs one connection.

| What the demo says | Why |
| --- | --- |
| **Measure first** | The first store can look up only four orders at once. It already allows 40 connections. Extra connections would sit idle. Check how long each lookup takes. |
| **Change a setting** | In the second store, one part of the app used all ten of its connections while 40 requests waited. If the database has room, test a higher limit and compare wait times. |

[Try the store quiz](docs/examples.md#the-store-quiz) · [See the math](docs/technical-guide.md#understand-the-demo)

## How answers are checked

The skill checks the quoted code and the math. **Only testing your running app can show how much traffic it handles.** In [four early tests](calibration/README.md), estimates based on code alone were all too low.

<details>
<summary>Read the two original demo reports</summary>

The demo starts at 20 requests per second and asks about 2,000. That’s 100 times the starting traffic. Both examples have four workers, each with ten database connections. A worker is the part of the app that handles a request.

![One worker uses at most one connection in the first version. In the second, all ten connections were busy and 40 requests waited.](docs/pool-comparison.svg)

**First store** · Each worker handles one request at a time.

## Decision: measure first
- **Why:** request worker capacity has a modeled limit of 1600 rps to 6349 rps. The target is 2000 rps. At 1.4 ms/request, 4 workers reach 70% utilization. 1 replica × 4 workers × 10 slots = 40 configured connections. Per-worker checkout bound: 1 × 1 + 0 = 1 (4 simultaneous across all workers). A larger pool cannot serve another caller. `Dockerfile:6` sets `"--workers", "4"`.
- **Change:** none
- **Cost:** USD 0.00 per month
- **Check first:** mean hold time for request worker capacity from worker request start and finish times over the peak hour. Above 1.4 ms, measure pre-dispatch queue delay versus downstream wait, with CPU and database headroom for request worker capacity before choosing a change.
- **Next limit after this:** unknown

**Second store** · Each worker can handle up to 50 requests at once. The calculation assumes each request holds a connection for 40 milliseconds.

## Decision: change a setting
- **Why:** database connection pool breaks first at 1000 rps; the target is 2000 rps (100x the user-provided baseline of 20 rps). At the assumed 40 ms, the target needs 80 slots. 4 pools of 25 supply 100. 1 replica × 4 workers × 10 slots = 40 configured connections. Per-worker checkout bound: 50 × 1 + 0 = 50 (200 simultaneous across all workers). Sample: 10 checked out, 40 waiting (`checkout-sample.json:1`). Database budget 250 less 10 reserved = 240 across 4 pools. `app/db.py:6` sets `pool_size=10, max_overflow=0`.
- **Change:** `app/db.py:6` `pool_size` from `10` to `25`
- **Cost:** unknown
- **Check first:** peak waiters with all ten slots checked out from SQLAlchemy pool instrumentation per worker over the peak hour. At most 0 waiters, keep the current setting.
- **Next limit after this:** database connection pool at 2500 rps

[Reproduce the measurement](tests/fixtures/threaded_postgres/measure.py) · [See test results and limits](docs/technical-guide.md#evidence-and-limits)

</details>

<details>
<summary>Ask the original database question or check a saved report</summary>

> Use system-design-from-code. Should we raise our checkout pool from 10 to 25 at 10× traffic? Trace the callers, give me a checked card and tell me what would change your answer.

Each review saves `decision.md` in a new `.scale-plan/<UTC timestamp>/` folder. To [check a saved report](docs/technical-guide.md#check-a-saved-report), use `--out <repo>/.scale-plan/<UTC timestamp>`. Replace `<repo>` with your project path and `<UTC timestamp>` with the folder name.

</details>

## Explore the repository

| I want to… | Start here |
| --- | --- |
| See the instructions my assistant follows | [SKILL.md](system-design-from-code/SKILL.md) |
| Check a Python service without an AI assistant | [Offline guide](docs/technical-guide.md#quick-start-without-an-agent) |
| See how the numbers are calculated | [Python scripts](docs/technical-guide.md#scripts) |
| Try a sample project | [Walkthrough](docs/technical-guide.md#optional-measurements) and [sample apps](tests/fixtures/) |
| Check the evidence | [Load tests](calibration/README.md) and [agent evaluations](evals/holdout/README.md) |

[Technical guide](docs/technical-guide.md) · [Run the tests](docs/technical-guide.md#tests) · [MIT license](LICENSE)
