# Build a skill from a spec

You are building a Claude skill. Read the spec you were given, then produce the skill folder it describes.

## Steps

1. **Read the spec.** If a section is empty or unclear, ask before building. Do not invent requirements.
2. **Check what exists.** Search skill directories (skills.sh, GitHub) for skills that already do this. If one covers the spec, say so and stop.
3. **Write `SKILL.md`.**
   - Frontmatter: `name` (kebab-case) and `description`. The description is the only thing Claude sees when deciding to load the skill, so it says what the skill does *and* the situations and phrases that should trigger it. Write it slightly pushy: Claude tends to under-use skills.
   - Body: the workflow as numbered stages, then the exact output format, then rules. Explain *why* each rule exists instead of writing MUST in capitals.
   - Keep it under 500 lines. Move long reference material to `references/` and say in `SKILL.md` exactly when to read each file.
4. **Write scripts** for anything deterministic: arithmetic, parsing, validation. A script runs the same way every time; Claude doing math in its head does not. Standard library only unless the spec allows dependencies. Every script validates its input and fails with a clear message.
5. **Test the scripts** on the examples in the reference docs, plus one bad input.
6. **Write test cases** into the spec's `EVALS.md`: 2 or 3 realistic prompts, and checks a grader can mark pass or fail.
7. **Report** what you built, what you tested, and what you could not test.

## Quality bar

- Every claim the skill tells Claude to make needs a source or an "assumed" label.
- No step should send data anywhere, change infrastructure, or spend money without the user's OK.
- Prefer one clear path over options and modes the spec did not ask for.
- Examples in the docs must be consistent with the skill's own rules. Reviewers check this.

## Folder layout

```
<skill-name>/
├── SKILL.md
├── references/   # read on demand
└── scripts/      # run, not read
```
