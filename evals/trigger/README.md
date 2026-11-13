# Trigger evaluation

Run from the repository root with Claude Code installed and an authenticated account. The runner copies a small synthetic repo into a temporary directory, installs one description as a project `SKILL.md`, and uses a read-only tool list. User settings, external MCP servers and session persistence are excluded. The same model, turn budget and trial count apply to each wording variant.

Run the known-positive control by itself.

```sh
python3 evals/trigger/run_trigger_eval.py \
  --description-file evals/trigger/desc-v0.txt --smoke-only
```

Compare the shipped wording, the separately drafted wording and the three proposals from the invalid optimizer run.

```sh
out=system-design-from-code-workspace/trigger-comparison
mkdir -p "$out"
for version in v0 v1 opt-round-2 opt-round-3 opt-round-4; do
  python3 evals/trigger/run_trigger_eval.py \
    --description-file "evals/trigger/desc-$version.txt" \
    --out "$out/$version.json" || break
done
```

Each run starts by testing baseline case 6, the 100× traffic question. A hit requires a matching target `Skill` tool result without an error. Reading the skill file does not count. The eight-turn ceiling bounds legitimate misses. Missing discovery, timeouts and CLI errors invalidate a run, produce a nonzero exit and suppress the summary. Bulk runs cancel pending trials once an error arrives.

The 20-case set has 10 positives and 10 near-misses. Each case has two trials by default. Recall counts a positive case as covered if at least one trial hits, so compare raw positive hit rates and false positive rates too. The historical proposals were drafted using this dataset, so results on it are descriptive rather than independent validation.

```sh
python3 -m unittest discover -s evals/trigger -v
```

[Results and diagnosis](../../skill-kit/system-design-from-code/EVALS.md#trigger-tests)
