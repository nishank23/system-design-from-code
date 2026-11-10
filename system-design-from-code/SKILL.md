---
name: system-design-from-code
description: Plan how an existing system must change to handle growth, grounded in its actual code. Reads the repo (application code and infrastructure files) to map the architecture as it is today, asks for real traffic numbers, computes which component breaks first at 1x, 10x and 100x load, fetches current cloud prices at run time, and produces a step-by-step evolution plan where every step has a monthly cost and a new break point. Use this whenever the user asks "will this scale", "what breaks first", "how do I handle 10x users", "what will this cost at scale", "review my architecture", "system design for my app", "capacity plan", "scaling roadmap", or wants system design advice and has a codebase available, even if they do not mention cost or capacity. Prefer this over generic system-design skills when a repo is present.
---

# System design from code

Generic system-design advice starts from a blank whiteboard. This skill starts from the code that already exists, because the real limits of a system usually live in details a whiteboard never shows: a connection pool of 10, a synchronous call to a third-party API inside a request, sessions kept in process memory, a cron job that scans a whole table.

The output is a plan the user can act on and budget for: each step says what changes, which files it touches, what it costs per month at current prices, and how far it pushes the next break point.

## Workflow

Work through the stages in order. Each stage produces a file under `.scale-plan/` in the repo so the work is inspectable and resumable.

### Stage 1: Map the current system from the code

Goal: an architecture map where every claim points to a file and line.

1. Read infrastructure files first if they exist (Terraform, CDK, CloudFormation, Pulumi, Bicep, serverless.yml, docker-compose, k8s manifests, Procfile, fly.toml, render.yaml, vercel.json). They name the components and their sizes.
2. Then read the application code for the things infrastructure files never show. See `references/code-signals.md` for what to look for per stack. The important ones are: DB connection pool sizes, worker/process/thread counts, synchronous outbound calls inside request handlers, N+1 query patterns, unbounded queries, in-memory state (sessions, caches, rate limiters), file storage on local disk, background jobs and their schedule and timeout, websocket or long-lived connections, and endpoints anyone can call without authentication or a rate limit.
3. Find what actually drives load. In many web apps it is requests per second. In others it is a batch: a scheduled job that processes every record, so the load unit is records per run (shipments, orders, emails, files). Pick the unit that drives the busiest path and use it everywhere: in questions, the model, and the report. Forcing a batch system into requests per second hides its real limit.
4. For each path that matters (the 3 to 5 busiest or most important endpoints and jobs), trace what one unit of load consumes: DB queries, DB connection hold time, cache calls, outbound HTTP calls, seconds of job time, queue messages, emails, bytes stored.
5. Write `.scale-plan/architecture.md`: components, how requests flow between them, the load unit, and the per-unit resource use, each with `path:line` evidence. Mark anything inferred rather than read as `inferred`. List security problems you found in their own section (see the security section of `references/code-signals.md`).

If there is no repo access, say so and fall back to asking the user to describe the architecture. The rest of the workflow still applies, but the report must say the map came from the user, not the code.

### Stage 2: Get real load numbers

Ask the user, one question at a time, starting with the most important. Offer a default with each question so they can answer quickly.

- Current peak load in the unit from Stage 1: requests per second (or daily active users plus requests per user per day, which you convert), or records per batch run.
- Read/write mix for the main endpoints.
- Current data size and growth per month.
- Target: the load they want to plan for, and by when.
- Cloud provider and region, and whether they have committed-use or reserved discounts.
- Monthly budget ceiling, if any.

If they do not know a number, check logs, metrics, or analytics config in the repo for hints. If still unknown, use three scenarios (current estimate, 10x, 100x) and label every result as depending on that assumption. Never hide an assumption inside a number.

### Stage 3: Find what breaks first

1. Build `.scale-plan/model.json` (schema in `references/model-schema.md`). Each component gets a limit and a per-request demand taken from Stage 1.
2. Every limit needs a source: the config value in the code (with `path:line`), or provider documentation (URL and the date you checked). `references/limits.md` lists common defaults worth checking, but verify them, because providers change limits and accounts differ.
3. Run the calculator rather than doing the arithmetic in your head:

   ```bash
   python3 <skill-dir>/scripts/capacity_calc.py .scale-plan/model.json
   ```

   It reports, for each scenario, the utilization of every component, the load multiplier at which each one hits 100%, and the first component to fail.
4. Sanity-check the result against the code. If the calculator says Redis fails first but the code barely uses Redis, the model is wrong, not the system.

### Stage 4: Fetch current prices

Prices change and model memory goes stale, so every price in the plan must be fetched during this run. Follow `references/pricing.md`: prefer a connected pricing MCP server, otherwise query the provider's public pricing API. Record each price with its source URL, region, SKU, and fetch time in `.scale-plan/prices.json`.

Fetch only what the plan needs: the services the plan adds or grows, plus the free-tier limits of services that stay free. Fetch each pricing page or API once and take every price you need from it; look in `prices.json` before fetching again. Price fetching is the slowest stage, so do not price components that cost nothing at the target load.

If a price cannot be fetched, write the number you believe but mark it `unverified` in the report, and say why it could not be fetched.

### Stage 5: Build the step-by-step plan

1. Security problems come first and sit outside the capacity order. An endpoint anyone can call without authentication, or one that returns other users' data, is a problem at any load, and an attacker can also use it to push the system past every limit in the model. Put these in the report's "Fix first" section, not in the numbered capacity steps, and do not put them in `plan.json` unless they change a limit.
2. Then fix the first break point, re-run the model, and fix the next one. Order capacity steps by which limit is hit first, not by which change is most interesting. Step 1 of the plan must remove the first break point. Cheap configuration changes (pool size, worker count, timeout, quota increase) usually come before redesigns, and the plan should show that.
3. Write each step into `.scale-plan/plan.json` (schema in `references/model-schema.md`) and verify the plan with:

   ```bash
   python3 <skill-dir>/scripts/capacity_calc.py .scale-plan/model.json --plan .scale-plan/plan.json
   ```

   This applies the steps one by one and reports the new first-failing component and the cumulative monthly cost after each step. Use its numbers in the report.
4. Stop adding steps once the target load from Stage 2 is covered with headroom (all components under 70% at target), or when the next step would exceed the user's budget. Say which of the two happened.

## Report

Write `.scale-plan/REPORT.md` with this structure:

```markdown
# Scaling plan: <system name>

## Summary
Current safe load: <X> <load unit>. First break: <component> at <multiplier>x (<X> <load unit>).
Target: <Y> <load unit> by <date>. Plan: <N> steps, +$<total>/month at <region> prices fetched <date>.

## Fix first: security
<each security problem: what it exposes, path:line, the fix, cost. "None found" if none.>

## Plan overview
<the calculator's plan-check table: step, monthly delta, cumulative, first to fail after, breaks at>

## Also worth doing
<cheap fixes found in the code that are not on the capacity path (cache headers, pagination, retention), one line each with path:line>


## Current architecture
<diagram or list of components and flows, each with path:line evidence>

## Load inputs
<table of every number used, with source: user, logs, or assumption>

## Break points
<table: component, limit (source), utilization at 1x / 10x / 100x, breaks at>

## Plan
### Step 1: <title>
- Why: <which limit this removes>
- Change: <what to do>
- Files: <paths to edit>
- Cost: +$<n>/month (<SKU>, <region>, <source>, fetched <time>)
- After this step: first break moves to <component> at <multiplier>x
- Rollback: <how to undo>
- Risk: <what could go wrong>

## Unknowns and assumptions
<everything inferred, unverified, or assumed, and how to confirm it>
```

## Rules

- Never run load tests against production or third-party APIs without the user's explicit OK. Load tests cost money and can cause outages.
- Never change infrastructure, quotas, or cloud settings during the review. This skill produces a plan; the user decides what to apply.
- Every number in the report has a source. A number without a source is a guess, and the report must label it as one.
- Keep the plan to the target the user gave. Planning for 100x when they need 3x wastes their money and attention; show 100x in the break-point table, but only plan for it if asked.
