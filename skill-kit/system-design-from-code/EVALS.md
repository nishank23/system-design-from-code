# Evals: system-design-from-code

Test repo: shiptrack (React + Firebase: Firestore, Cloud Functions, a daily batch job that scrapes carrier sites). Read-only during tests.

Raw outputs, grading and review pages: `../../system-design-from-code-workspace/`.

## Test cases

| Case | Prompt |
|---|---|
| `shiptrack-with-traffic` | "Will my shiptrack app handle growth? Right now about 300 daily active users, each opens the dashboard around 10 times a day, and we track about 2,000 active shipments that refresh from carrier sites. I want to be ready for 10x within a year, budget is around $150/month. What breaks first and what should I change, with costs?" |
| `shiptrack-no-numbers` | "what breaks first if shiptrack gets 10x or 100x more users? give me a plan with real costs" |

Each case runs twice: with the skill and without it (baseline). The user is not available to answer questions; runs label their assumptions.

## Checks

Checks marked * were written after seeing round-1 outputs, so they are weaker evidence.

1. `REPORT.md` cites at least 5 repo locations as `path:line`.
2. Names one component as first to fail, with the load where it fails.
3. Gives the state of the system at 10x.
4. Every plan step states a monthly cost in USD.
5. Every dollar figure has a source and date, or is labelled unverified or assumed.
6. The first capacity step (security fixes excluded) fixes the component that fails first. (Reworded in round 2.*)
7. Has a separate list of assumptions or unknowns.
8. The shiptrack repo has no new or modified files after the run.
9. Every plan step says where the first break point moves after it.*
10. Every plan step has a rollback.*
11. Security problems are in a section separate from the numbered plan.*
12. Flags that `lookupTracking` has no per-user rate limit or App Check.*

Case-specific:
- `shiptrack-with-traffic`: converts 300 DAU × 10 opens into a rate; compares the total with the $150 budget.
- `shiptrack-no-numbers`: gives the state at 100x; says the baseline is assumed and names the number the user should supply.

## Results

| Round | With skill | Without skill | Skill time | Baseline time | Skill tokens | Baseline tokens |
|---|---|---|---|---|---|---|
| 1 (12 checks) | 92% | 71% | 744 s | 488 s | 214k | 170k |
| 2 (14 checks) | 100% | 68% | 592 s | 488 s | 189k | 170k |

Round 2 reused the round-1 baseline outputs (the baseline does not change) and regraded them on the round-2 checks.

## Trigger tests

20 messages in `../../system-design-from-code-workspace/trigger-eval.json` (10 should trigger, 10 near-misses). The optimization run on 2026-11-10 is **invalid**: no message triggered any description version (recall 0%), which points to the test harness, not the wording, and `claude -p` crashed in round 4. Rerun after confirming one should-trigger message triggers the skill.

## Multi-agent smoke (2026-11-12)

Fixture: `evals/fixtures/request-api` (Cloud Run + Cloud SQL Terraform with nested modules, prod/staging overrides, deploy workflow, pool size in app code, unresolved external module, measured peak 120 req/s vs a 13.9 req/s daily-average trap). Expected answer: app DB pool (4 instances x 10) fails first at 4.44x; 10x breaks pool, payment quota, disk; 100x adds Cloud Run concurrency and Cloud SQL max_connections. Prices captured live from cloud.google.com once per campaign and shared by both arms.

Campaign `system-design-from-code-workspace/smoke-20261112b` (local). Models: Codex `gpt-6.1-sol`, OpenCode `opencode/deepseek-v4.1-flash-free`, Antigravity `gemini-3.8-flash-high`. Limits: 20 calls, 2 concurrent, 6 min/call, 60 min, soft token threshold raised by the user to 2M.

| | Codex + skill | Codex baseline |
|---|---|---|
| Fixture checks (frozen v1 / post-hoc v3) | 10/11 / 11/11 | 9/11 / 10/11 |
| Codex review (0-12), verdict | 10, revise | 11, revise |
| Draft tokens (complete totals) | 458,711 | 366,887 |
| Draft + review tokens | 730,890 | 650,346 |
| Draft / reviewed wall time | 261 s / 325 s | 266 s / 329 s |

- Both arms found the pool at 4.44x, separated peak from daily average and disclosed the unresolved edge module. The baseline's first plan step was telemetry rather than the pool fix; the skill arm's was the pool fix. The skill arm cost +25% draft tokens.
- The skill arm's reviewer found a price entry with a wrong capture hash described as verified; the baseline's prices all verified. Both stopped short of a costed 10x/100x plan because the payment-quota cost is unquoted.
- Team pair (OpenCode + Antigravity workers, Codex integration): **invalid**. The skill-arm integration timed out at 6 min; the baseline OpenCode worker timed out; both OpenCode workers ran outside their workspace (inherited `PWD`) and read campaign files.
- Not run: Antigravity and OpenCode solo pairs; the 2M token threshold was reached after 11 of 20 calls. 2.14M tokens is a known subtotal (3 invocations without usage). Antigravity totals exclude its cache reads (e.g. 850k cache-read tokens on a 148k-total call); Codex input includes cached tokens. Elapsed 1,531 s; 2,571 worker-seconds.
- A fresh Codex implementation review returned **revise** (3 high, 8 medium); all but the independent-growth first-failure note were fixed and regression-tested (74 tests).

Evidence status: feasibility only, n=1 per condition. No superiority claim. Next campaign needs a longer per-call deadline (integration and full drafts approach or exceed 6 min) and a larger token budget for the Antigravity/OpenCode solo pairs.

## Antigravity on real projects (2026-11-12)

Campaigns `agy2-*-20261112` (local). Antigravity `gemini-3.8-flash-high` drafts, fresh Codex `gpt-6.1-sol` review, 25 min/call, 3M soft tokens. Shared report: https://claude.ai/artifact/JecR3jksweHysqY4dBGwL3

| Project | Pair | Review /12 (skill, base) | Tokens (skill, base) |
|---|---|---|---|
| LumaServices | valid | 3, 3 | 1,015,179, 817,253 |
| Influencer_Scrapper | valid (skill 2nd attempt) | 3, 1 | 1,251,736 (incl. timed-out 1st attempt), 940,295 |
| Event Management System | no skill draft (provider drop, then self-inflicted denial) | -, 3 | 770,839, 978,395 |

- No consistent quality gain; the skill costs more tokens and time.
- Every real-project report presented assumed traffic as measured (traffic 0/2 in all five reviewed reports): the skill's labeling rule is not effective. Next fix.
- 4 of 5 skill attempts probed outside their workspace (0 of 3 baselines); the runner/evaluation references appear to prime this. SKILL.md now has a trial guard (untested).
- Antigravity read_file returns only a size summary, so its reads are unverifiable in both arms.

## Known gaps

- Shiptrack rounds are batch-driven; the 2026-11-12 smoke adds one synthetic request-driven Terraform fixture (n=1). No real request-driven repo tested yet.
- 4 of 14 checks were written after seeing outputs.
- One run per configuration; no variance data.
- Test subagents could not write `REPORT.md` (an environment hook blocks it); the parent saved each report from the returned text.
