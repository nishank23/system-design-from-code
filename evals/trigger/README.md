# Trigger evaluation

Run from the repository root with Claude Code installed and an authenticated account. The runner copies a small synthetic repo into a temporary directory, installs one description as a project `SKILL.md`, and uses a read-only tool list. User settings, external MCP servers and session persistence are excluded. The same model, turn budget and trial count apply to each wording.

Run the known-positive control by itself. Without `--description-file` the runner tests the description shipped in `system-design-from-code/SKILL.md`.

```sh
python3 evals/trigger/run_trigger_eval.py --smoke-only
```

Compare another wording by putting it in a text file. The control still uses the shipped description unless `--control-description-file` is given.

```sh
python3 evals/trigger/run_trigger_eval.py \
  --description-file <candidate.txt> --out <result.json>
```

Each run starts by testing baseline case 6, the 100× traffic question. A hit requires a matching target `Skill` tool result without an error. Reading the skill file does not count. The eight-turn ceiling bounds legitimate misses. Missing discovery, timeouts and CLI errors invalidate a run, produce a nonzero exit and suppress the summary. Bulk runs cancel pending trials once an error arrives.

The 20-case set has 10 positives and 10 near-misses. Each case has two trials by default. Recall counts a positive case as covered if at least one trial hits, so compare raw positive hit rates and false positive rates too. A wording drafted using this dataset gets descriptive results on it, not independent validation.

```sh
python3 -m unittest discover -s evals/trigger -v
```

[Results and diagnosis](../../skill-kit/system-design-from-code/EVALS.md#trigger-tests)
