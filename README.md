# system-design-from-code

An agent skill that plans how an existing system must change to handle growth, grounded in its actual code: it maps the architecture from the repo, finds what breaks first at 1x, 10x and 100x load, fetches current cloud prices, and writes a step-by-step plan with a monthly cost per step.

| Folder | What it is |
|---|---|
| `system-design-from-code/` | The skill (`SKILL.md`, `references/`, `scripts/capacity_calc.py`, `scripts/run_agents.py` multi-agent runner). |
| `evals/` | Fixtures, expected answers (kept outside fixture source), task files and offline tests (`python3 -m unittest discover -s evals/tests`). |
| `skill-kit/` | Docs for building skills with Claude and reviewing them with Fable, plus this skill's spec, evals and changelog. |

## Install

Claude Code:

```bash
cp -R system-design-from-code ~/.claude/skills/
```

Requires `python3` for the calculator script.

Codex, OpenCode, Antigravity (workspace staging; shows a diff before replacing):

```bash
python3 system-design-from-code/scripts/run_agents.py install --workspace <repo> --agents codex,opencode,antigravity
```

Multi-agent runs and with/without benchmarks: see `system-design-from-code/references/orchestration.md`.

## Status

Tested on one Firebase app: passed 14/14 checks vs 68% without the skill. Multi-agent smoke on a Terraform fixture (2026-11-12, n=1): Codex with the skill 11/11 vs 10/11 post-hoc at +25% tokens; team and other solo pairs incomplete. Trigger tuning and tests on other project types are still open; see `skill-kit/system-design-from-code/EVALS.md`.
