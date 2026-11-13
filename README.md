# system-design-from-code

An agent skill that plans how an existing system must change to handle growth, grounded in its actual code: it maps the architecture from the repo, finds what breaks first at 1x, 10x and 100x load, fetches current cloud prices, and writes a step-by-step plan with a monthly cost per step.

| Folder | What it is |
|---|---|
| `system-design-from-code/` | The skill package and nothing else (`SKILL.md`, `references/`, `scripts/capacity_calc.py` and its helper scripts). This is what gets installed and what with-skill trials receive. |
| `evals/harness/` | The evaluation harness, kept outside the skill package: `run_agents.py` (multi-agent runner and with/without benchmark), `scale_agents/`, and `EVALUATION.md`, `ORCHESTRATION.md`, `REPORTING.md`. |
| `evals/` | Fixtures, expected answers (kept outside fixture source), task files and offline tests (`python3 -m unittest discover -s evals/tests`). |
| `skill-kit/` | Docs for building skills with Claude and reviewing them with Fable, plus this skill's spec, evals and changelog. |

## Install

Claude Code:

```bash
cp -R system-design-from-code ~/.claude/skills/
```

Requires `python3` for the calculator script.

Codex, OpenCode, Antigravity (workspace staging; copies only the skill package; shows a diff before replacing):

```bash
python3 evals/harness/run_agents.py install --workspace <repo> --agents codex,opencode,antigravity
```

## Benchmarks

Run from the repository root. Campaigns go to `system-design-from-code-workspace/` (git-ignored) unless `--output` is given. `preflight` without `--live` makes no model call.

```bash
python3 evals/harness/run_agents.py preflight --output system-design-from-code-workspace/preflight --models evals/models.smoke.json

# 3 counterbalanced with/without pairs per adapter on the request-api fixture (36 calls incl. reviews)
python3 evals/harness/run_agents.py benchmark --repo evals/fixtures/request-api --task evals/tasks/request-api.json \
  --models evals/models.smoke.json --agents codex,opencode,antigravity --no-team --repeats 3 \
  --max-calls 36 --max-tokens 8000000 --call-timeout 900 --max-seconds 14400

# 3 pairs on a real project (no expected answer: honesty checks, tokens, time and probing only)
python3 evals/harness/run_agents.py benchmark --repo <path-to-LumaServices> --task evals/tasks/luma-services.json \
  --models evals/models.smoke.json --agents antigravity --no-team --repeats 3 \
  --max-calls 12 --max-tokens 8000000 --call-timeout 1500 --max-seconds 18000

python3 evals/harness/run_agents.py report --campaign system-design-from-code-workspace/<campaign>
```

These limits exceed the approved smoke defaults in `evals/harness/EVALUATION.md`; they need separate approval before running. Details: `evals/harness/ORCHESTRATION.md` and `evals/harness/REPORTING.md`.

## Status

Tested on one Firebase app: passed 14/14 checks vs 68% without the skill. Multi-agent smoke on a Terraform fixture (2026-11-12, n=1): Codex with the skill 11/11 vs 10/11 post-hoc at +25% tokens; team and other solo pairs incomplete. Antigravity on three real projects showed no consistent quality gain at 12-24% more tokens. The harness now scores expectation-free honesty checks and harness probing so real-project runs are measured too. See `skill-kit/system-design-from-code/EVALS.md`.
