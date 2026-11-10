# Skill kit

Docs for building Claude skills with one model and reviewing them with another.

- **Build** with Claude (Opus) from a written spec.
- **Review** with Fable (`claude-fable-5-1`), which did not write the skill and so has no stake in it.
- **Test** on real inputs, with and without the skill, before trusting it.

## Files

| File | Who reads it | What it is for |
|---|---|---|
| `SPEC-TEMPLATE.md` | You | Blank spec. Copy it for each new skill. |
| `BUILD.md` | Claude (builder) | Prompt that turns a spec into a skill folder. |
| `REVIEW.md` | Fable (reviewer) | Prompt and rubric for reviewing a skill. |
| `system-design-from-code/SPEC.md` | Both | Filled spec for the first skill. Use it as the worked example. |
| `system-design-from-code/EVALS.md` | Both | Test cases, checks, and results so far. |
| `system-design-from-code/CHANGELOG.md` | Both | What changed in each round and why. |

## Workflow

1. **Spec.** Copy `SPEC-TEMPLATE.md` to `<skill-name>/SPEC.md` and fill it in. Keep it short: the spec says *what* and *why*, the skill says *how*.
2. **Build.** Run Claude with `BUILD.md` and the spec:

   ```bash
   claude --model claude-opus-5-5 "Read skill-kit/BUILD.md and follow it for skill-kit/<skill-name>/SPEC.md"
   ```

3. **Review.** Run Fable with `REVIEW.md` on the built skill:

   ```bash
   claude --model claude-fable-5-1 "Read skill-kit/REVIEW.md and review the skill at <skill-folder> against skill-kit/<skill-name>/SPEC.md"
   ```

4. **Test.** Run each case in `EVALS.md` twice: once with the skill, once without. Grade both against the same checks.
5. **Fix and repeat.** Give the builder the review findings and test results. Log each round in `CHANGELOG.md`. Stop when the review has no high-severity findings and the skill beats the no-skill run on the checks.

## Rules that apply to every skill

- A skill must beat Claude without the skill on real test cases, or it is not worth loading.
- Every number a skill outputs needs a source, or a label saying it is assumed.
- Checks written after seeing outputs are weaker evidence. Mark them in `EVALS.md`.
- The reviewer reads the skill, the spec, and test outputs. It never edits the skill; the builder does.
