# Spec: system-design-from-code

Skill folder: `../../system-design-from-code/`

## Problem
Generic system-design advice starts from a blank whiteboard. Real limits live in the code: a pool of 10 connections, a serial job with a 540 s timeout, a Gmail send cap. Without the skill, Claude finds some of these but gives no break point per component, does not re-check the plan after each step, and mixes fetched prices with remembered ones.

## Already exists
Searched 2026-11-09. None covers the whole pipeline.

| Tool | Covers | Misses |
|---|---|---|
| yujimoronaga `capacity-engineering` skill | Load intake, break points | Reads infra files only, no prices, no costed plan |
| Cost.dev / Infracost | Live prices | Infra files only, no load model |
| AWS Transform | Code scan, cost | Only AI-workload moves to Bedrock |
| Gemini Cloud Assist + Application Design Center | Architecture from intent | No repo scan, GCP only |
| StackGen, Klotho | Infra from app code | No load model, no cost plan |
| Pricing MCP servers (awslabs, cloudcost-mcp, opencloudcosts) | Live prices | Pricing only; reused by this skill |

## What the skill does
1. Map the current system from the repo: infra files, then app code. Every claim has `path:line`.
2. Pick the load unit (requests per second, or records per batch run) and get real numbers from the user.
3. Model each component's limit and per-unit demand; run `scripts/capacity_calc.py` for break points at 1x, 10x, 100x.
4. Fetch current prices for what the plan adds or grows.
5. Build a step-by-step plan; the calculator re-checks the first break point and cumulative cost after each step.

## Triggers
- Should trigger: "what breaks first if traffic goes 100x", "is our rails app ready for black friday", "go through the repo and give me a scaling plan with costs", "our nightly job takes 4 hours and we're adding customers", "firebase bill jumped and usage will triple".
- Should not trigger: system design interview questions with no repo, writing load tests, pricing one Terraform change, debugging a live outage, team capacity planning, choosing a database for a new app.

## Output
Files in `.scale-plan/`: `architecture.md`, `model.json`, `prices.json`, `plan.json`, `REPORT.md`.

`REPORT.md` sections, in order: Summary, Fix first: security, Plan overview, Also worth doing, Current architecture, Load inputs, Break points, Plan (each step: why, change, files, cost, after this step, rollback, risk), Unknowns and assumptions.

## Hard rules
- No load tests against production or third-party APIs without the user's OK: they cost money and can cause outages.
- No changes to infrastructure, quotas, or cloud settings: the skill plans, the user applies.
- Every number has a source or an "assumed" label.
- Security problems go first, outside the capacity order. Plan step 1 removes the first break point.
- Plan only to the user's target; show 100x in the table but do not plan for it unless asked.

## Bundled files
| Path | Purpose |
|---|---|
| `SKILL.md` | Five-stage workflow, report template, rules. |
| `references/code-signals.md` | What to grep for: pools, workers, N+1, sync calls, batch jobs, security and abuse. |
| `references/limits.md` | Default limits to verify (DB connections, Lambda, API Gateway, job timeouts, email caps). |
| `references/pricing.md` | Where to fetch prices, how to record them, how to keep fetching fast. |
| `references/model-schema.md` | `model.json` and `plan.json` formats, including batch systems. |
| `scripts/capacity_calc.py` | Break points per scenario; `--plan` re-checks after each step. Standard library only. |

## Done when
- Report cites at least 5 `path:line` locations.
- Names the first component to fail and the load where it fails.
- Every plan step has a monthly cost, a new break point, and a rollback.
- Every price has a source URL and fetch date, or an "unverified" label.
- Security problems are in their own section; plan step 1 fixes the first break.
- Beats a no-skill run on the cases in `EVALS.md`.

## Non-goals
- Running load tests or applying changes.
- Greenfield or interview designs.
- Ongoing cost monitoring (FinOps dashboards).
