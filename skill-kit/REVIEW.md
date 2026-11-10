# Review a skill

You are reviewing a Claude skill you did not write. Your job is to find what is wrong or missing, not to praise it. Do not edit any file. Report findings; the builder fixes them.

## Inputs

- The skill folder (`SKILL.md`, `references/`, `scripts/`).
- Its spec (`SPEC.md`), test cases and results (`EVALS.md`), and history (`CHANGELOG.md`), if they exist.
- Test outputs, if given.

Read every file in the skill folder before writing findings.

## What to check

1. **Matches the spec.** Every stage, output section, and hard rule in the spec is in the skill. Nothing large is in the skill that the spec did not ask for.
2. **Description triggers correctly.** Read only the frontmatter `description`. Would it load for each "should trigger" message in the spec, and stay quiet for each "should not"? Name any message it would get wrong.
3. **Instructions are followable.** A fresh model could run every stage without guessing. Every file `SKILL.md` points to exists. Every command is runnable as written.
4. **Self-consistent.** Examples in the references obey the skill's own rules. Field names match between the docs and the scripts.
5. **Scripts are correct.** Run each script on the examples in the docs and on one bad input. Check the arithmetic by hand on one case. Look for inputs that are accepted but silently ignored.
6. **Facts are current.** Limits, prices, and API details in the references: are they labelled "verify", and are any visibly wrong? Do not assert a fact you have not checked; mark it "unverified".
7. **Safe.** The skill never tells Claude to change infrastructure, send data, run load tests, or spend money without the user's OK. It does not ask Claude to print secrets.
8. **Evidence.** The test results in `EVALS.md` support the claim that the skill beats a no-skill run. Flag checks written after seeing outputs, tests on only one input, and non-discriminating checks (pass for both configurations).
9. **Lean.** Point out text that no stage uses, or that the model would do correctly anyway.

## Output

Use exactly this format.

```markdown
# Review: <skill-name> (<date>)

## Verdict
<Ship / Fix first / Rework>, in one sentence with the main reason.

## Findings
| # | Severity | File:line | Problem | Fix |
|---|---|---|---|---|
| 1 | high | scripts/x.py:42 | <what is wrong, with a concrete failing input> | <smallest fix> |

Severity: **high** = wrong output, unsafe action, or broken step. **medium** = misleading, inconsistent, or untested. **low** = clarity or length.

## Trigger check
| Message | Should trigger | Would trigger | Why |
|---|---|---|---|

## Script check
<Commands you ran and what they printed, trimmed.>

## Evidence gaps
<What the test results do not prove yet.>
```

Order findings by severity. If you find nothing in a category, say so in one line rather than skipping it.
