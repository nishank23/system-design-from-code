# Spec: <skill-name>

## Problem
<One paragraph. What goes wrong today when Claude does this task without the skill?>

## Already exists
<Skills, tools, or products that cover part of this, and what each one misses. Link them.>

## What the skill does
<Numbered stages, one line each. Inputs, then work, then output.>

## Triggers
- Should trigger: <3 to 5 realistic user messages>
- Should not trigger: <3 to 5 near-misses that share words but need something else>

## Output
<Exact file names and the section headings of the main output.>

## Hard rules
<Things the skill must never do (safety, cost, data). One line each, with the reason.>

## Bundled files
| Path | Purpose |
|---|---|
| `SKILL.md` | Workflow and output format. Under 500 lines. |
| `references/<name>.md` | <What it holds and when SKILL.md tells Claude to read it.> |
| `scripts/<name>` | <Deterministic work the skill should not do in its head.> |

## Done when
- <Observable check 1, written so a grader can mark it pass or fail>
- <Observable check 2>
- Beats a no-skill run on the test cases in `EVALS.md`.

## Non-goals
<What the skill deliberately does not do.>
