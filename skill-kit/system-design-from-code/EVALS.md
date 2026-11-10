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

## Known gaps

- One repo only, and it is batch-driven. Not yet tested on a request-driven web API or a Terraform-heavy project.
- 4 of 14 checks were written after seeing outputs.
- One run per configuration; no variance data.
- Test subagents could not write `REPORT.md` (an environment hook blocks it); the parent saved each report from the returned text.
