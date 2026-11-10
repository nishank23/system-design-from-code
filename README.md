# system-design-from-code

An agent skill that plans how an existing system must change to handle growth, grounded in its actual code: it maps the architecture from the repo, finds what breaks first at 1x, 10x and 100x load, fetches current cloud prices, and writes a step-by-step plan with a monthly cost per step.

| Folder | What it is |
|---|---|
| `system-design-from-code/` | The skill (`SKILL.md`, `references/`, `scripts/capacity_calc.py`). |
| `skill-kit/` | Docs for building skills with Claude and reviewing them with Fable, plus this skill's spec, evals and changelog. |

## Install

Claude Code:

```bash
cp -R system-design-from-code ~/.claude/skills/
```

Requires `python3` for the calculator script.

## Status

Tested on one Firebase app: passed 14/14 checks vs 68% without the skill. Trigger tuning and tests on other project types are still open; see `skill-kit/system-design-from-code/EVALS.md`.
