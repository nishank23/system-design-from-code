# System Design from Code

**What would slow down first if your app got 10 times as much traffic?**

This skill gives your AI coding assistant instructions for reviewing your app’s code and settings. It explains where people might have to wait, what you could change and how to check whether that change would help.

[Try the demo](#try-the-demo) · [Install](#install) · [See an example](#worked-example) · [Ask about your app](#ask-your-coding-agent) · [Technical guide](docs/technical-guide.md)

## Try the demo

See what happens when two versions of an online store get the same rush of orders. The demo uses sample code and leaves your project alone. You don’t need a GitHub login, an AI account or a database.

Paste this command into a terminal on macOS, Linux or Windows with WSL. You’ll need Node.js 18+ with `npx`, Git and Python 3.9+.

```bash
npx github:nishank23/system-design-from-code --demo
```

If `npx` asks `Ok to proceed?`, check that it lists `github:nishank23/system-design-from-code`, then type `y` and press Enter. It downloads the demo without installing the skill in your assistant.

Look for **measure first** in the first example and **change a setting** in the second. Both should say `checks: pass (0 failures)`. [See why the answers differ](#worked-example).

<details>
<summary><strong>Try it with Git and Python only</strong></summary>

Run these lines together in Bash. They download a copy into a new folder called `scale-demo` and run the same two examples.

```bash
git clone --depth 1 https://github.com/nishank23/system-design-from-code.git scale-demo &&
  python3 -B scale-demo/system-design-from-code/scripts/card_run.py --demo
```

</details>

<details>
<summary><strong>Watch the demo instead</strong></summary>

![The demo recommends measuring first in one example and testing a larger pool in the other.](docs/demo.gif)

For a version you can click through, open [docs/challenge.html](docs/challenge.html) in a browser after downloading the project. GitHub shows the file’s source.

</details>

## Install

Open a terminal in your app’s folder. To install the skill for your coding assistant, run the command without `--demo`.

```bash
npx github:nishank23/system-design-from-code
```

1. If you see `Ok to proceed?`, check that it lists `github:nishank23/system-design-from-code`. Type `y` and press Enter.
2. Type your assistant’s number and press Enter. Choose **1** for Claude Code, **2** for Codex, **3** for Google Antigravity or **4** for OpenCode (this project only).
3. When you see `installed`, start a new chat in your app and [ask your first question](#ask-your-coding-agent).

You’ll need Node.js 18+ with `npx`, Git and Python 3.9+. [Need help or prefer a ZIP?](docs/technical-guide.md#installation-help)

<details>
<summary><strong>Skip the menu and install for one assistant</strong></summary>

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

Start a new chat and use the [example question](#ask-your-coding-agent).

**OpenCode**

```bash
npx github:nishank23/system-design-from-code --opencode
```

OpenCode installs the skill in the current project only. Open that project in OpenCode and use the [example question](#ask-your-coding-agent).

</details>

## Worked example

Imagine you run an online store. Your app can look up **four orders at a time**. Each lookup uses one connection to the database, where the orders are stored. The app already allows **40 connections**.

Would raising that limit to 100 help customers see their orders faster? Pick an answer.

<details>
<summary><strong>Yes, more connections should help</strong></summary>

More connections help when a lookup has to wait for one. In this example, only four lookups can run at once, so they can use at most four of the 40 connections. The extra 60 would sit unused.

**Check first.** How long does each lookup take? Are orders waiting for a lookup to start?

</details>

<details>
<summary><strong>No, four lookups are still the limit</strong></summary>

Exactly. Changing the database setting leaves the app able to look up four orders at a time. Before changing anything, measure how long each lookup takes and where the other orders wait.

</details>

<details>
<summary><strong>When would more connections help?</strong></summary>

Suppose the app can now start many more lookups at once. In a test of this version, one part of the app used all ten connections available to it while 40 requests waited.

Now there’s a reason to try a higher limit. Check that the database has room, then see if the wait gets shorter. [See the numbers behind both answers](#how-answers-are-checked).

</details>

## Ask your coding agent

Copy this into the chat. You can replace “this app” with a specific feature, like search or checkout.

```text
Use system-design-from-code to review this app.
If traffic grew 10 times, what might slow down first?
Explain why in plain English. Show me the code you used.
Give me one thing I can measure to check your answer.
Don’t change my code.
```

**Don’t know how busy your app gets?** You can still ask. The assistant should explain what it can tell from the code and which number it needs next.

<details>
<summary><strong>I have a traffic number. How do I use it?</strong></summary>

Replace the example numbers with your own. Include the time period so the assistant can work out how busy the app was.

```text
Our busiest five minutes had 9,000 completed orders.
We sent 1,800 receipt emails to the queue in that time.
Could customers have to wait for their receipts if orders doubled?
What else do we need to measure?
```

That works out to 30 orders and six emails added to the queue per second, on average. To estimate the wait, you also need to know how quickly the app can send those emails.

</details>

<details>
<summary><strong>I’m deciding between two fixes</strong></summary>

```text
Use system-design-from-code. Would product search get faster
if we saved common results or made the database lookup faster?
Use the same traffic for both options. Show what you assumed
and what I could measure to choose between them.
```

[Compare changes using the sample store](docs/technical-guide.md#compare-proposed-changes)

</details>

<details>
<summary><strong>I need a plan and a monthly cost estimate</strong></summary>

```text
Use system-design-from-code. What should we change first
if traffic grows 10 times, then 100 times?
Give me a step-by-step plan with monthly AWS costs.
Cite the prices and flag any costs you can’t estimate.
```

Looking up current prices may require internet access. Your actual bill depends on your usage and pricing agreement.

</details>

## Read your answer

The short report is called a **decision card**. Start with its recommendation and the line marked **Check first**.

| If you see | What to do next |
| --- | --- |
| **Keep** | Leave the current setup in place for the traffic you asked about. |
| **Measure first** | Collect the missing information before choosing a fix. |
| **Change a setting** | Test the suggested change and compare the result with what you have today. |

You can ask your assistant to open `decision.md`. It’s saved in your project under `.scale-plan/`, in a new folder for each run.

## How answers are checked

The assistant points to the code it used. Python scripts check the quoted lines and redo the calculations. **A passing check can’t tell you how much traffic your live app will handle.** For that, measure the running app or run a controlled test.

<details>
<summary><strong>See the exact reports from the demo</strong></summary>

The demo starts at 20 requests per second and asks about 2,000. That’s **100×** the starting traffic. The example prompt for your own app asks about **10×**.

![One worker can use a single connection in the first setup. In the second, a sample showed all ten connections busy and forty requests waiting.](docs/pool-comparison.svg)

A worker is a part of the app that handles requests. A pool is a set of connections it can reuse. Both versions start with four workers and a pool of ten connections each.

**First setup.** Each worker handles one request at a time.

## Decision: measure first
- **Why:** request worker capacity has a modeled limit of 1600 rps to 6349 rps. The target is 2000 rps. At 1.4 ms/request, 4 workers reach 70% utilization. 1 replica × 4 workers × 10 slots = 40 configured connections. Per-worker checkout bound: 1 × 1 + 0 = 1 (4 simultaneous across all workers). A larger pool cannot serve another caller. `Dockerfile:6` sets `"--workers", "4"`.
- **Change:** none
- **Cost:** USD 0.00 per month
- **Check first:** mean hold time for request worker capacity from worker request start and finish times over the peak hour. Above 1.4 ms, measure pre-dispatch queue delay versus downstream wait, with CPU and database headroom for request worker capacity before choosing a change.
- **Next limit after this:** unknown

**Second setup.** Each worker can handle up to 50 requests at once. The test recorded waiting requests. The calculation assumes each request holds a connection for 40 milliseconds.

## Decision: change a setting
- **Why:** database connection pool breaks first at 1000 rps; the target is 2000 rps (100x the user-provided baseline of 20 rps). At the assumed 40 ms, the target needs 80 slots. 4 pools of 25 supply 100. 1 replica × 4 workers × 10 slots = 40 configured connections. Per-worker checkout bound: 50 × 1 + 0 = 50 (200 simultaneous across all workers). Sample: 10 checked out, 40 waiting (`checkout-sample.json:1`). Database budget 250 less 10 reserved = 240 across 4 pools. `app/db.py:6` sets `pool_size=10, max_overflow=0`.
- **Change:** `app/db.py:6` `pool_size` from `10` to `25`
- **Cost:** unknown
- **Check first:** peak waiters with all ten slots checked out from SQLAlchemy pool instrumentation per worker over the peak hour. At most 0 waiters, keep the current setting.
- **Next limit after this:** database connection pool at 2500 rps

[Reproduce the sample](tests/fixtures/threaded_postgres/measure.py) · [Check the math](docs/technical-guide.md#understand-the-demo)

</details>

<details>
<summary><strong>Try the original database question or recheck a saved report</strong></summary>

> Use system-design-from-code. Should we raise our checkout pool from 10 to 25 at 10× traffic? Trace the callers, give me a checked card and tell me what would change your answer.

Each run saves its files in `.scale-plan/<UTC timestamp>/`. When checking one report, replace the placeholders in `--out <repo>/.scale-plan/<UTC timestamp>` with your project and its run folder. [See the full command](docs/technical-guide.md#check-a-saved-report).

</details>

## Quick start without an agent

For supported Python projects, you can check one service offline. From the [downloaded skill folder](docs/technical-guide.md#install-from-a-downloaded-copy), replace `./my-service` with the path to your app.

```sh
python3 -B system-design-from-code/scripts/card_run.py analyze --repo ./my-service --target 10x
```

[Supported setups](docs/technical-guide.md#supported-setups) · [Try sample traffic data](docs/technical-guide.md#optional-measurements) · [Compare fixes](docs/technical-guide.md#compare-proposed-changes)

## Evidence so far

In [four early load tests](calibration/README.md), the skill underestimated how much traffic each app could handle when it had only the code. Adding measured CPU time improved the estimates. That’s why the report tells you what to measure.

[See the test results and limits](docs/technical-guide.md#evidence-and-limits) · [Installation help](docs/technical-guide.md#installation-help) · [Run the tests](docs/technical-guide.md#tests) · [MIT license](LICENSE)
