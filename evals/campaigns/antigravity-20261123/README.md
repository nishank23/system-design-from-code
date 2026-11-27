# Antigravity adoption campaign · 2026-11-23

The [campaign record](../../../system-design-from-code-workspace/antigravity-isolated-20261123/FROZEN.json) pins the five existing held-out cases, two repeats per case, `gemini-3.8-flash-low`, the Docker image ID and the updated skill archive. The archive includes the working-tree changes. The original `evals/holdout/` hash is checked on every campaign command. Each case balances which arm runs first.

Both arms receive the same prompt, source files and 900-second call deadline. The per-case schedule allows four calls, 7,200 seconds, one concurrent call and a soft limit of two million observed tokens. Each invocation has a fresh container and private workspace. Only the treatment mounts the skill. Both arms write `model.json` and `decision.json`. The evaluator renders the card, recomputes capacity and runs the evidence checker outside the containers.

The [preflight](../../../system-design-from-code-workspace/antigravity-isolated-20261123/PREFLIGHT.json) verified file isolation. The model listing and all 20 generation calls await `GEMINI_API_KEY` in the launch environment. The [gate report](../../../system-design-from-code-workspace/antigravity-isolated-20261123/GATE.json) records the current result.

## Run and score

From the repository root, once Gemini authentication is available to the Docker launcher:

```sh
campaign=system-design-from-code-workspace/antigravity-isolated-20261123
python3 -B evals/harness/run_antigravity_holdout.py run "$campaign"
python3 -B evals/harness/run_antigravity_holdout.py blind "$campaign"
```

Give the reviewer `review/` and the corresponding held-out references. Keep `blind-key.json`, raw streams and per-arm reports with the operator. The anonymous packets include the card, source citations, recomputed breakpoint and automated checks. The existing deterministic rubric scores the bottleneck, breakpoint, target feasibility and justified uncertainty. In `review/verdicts.json`, record whether the action follows from the evidence, whether the proposed change is unsafe, and cite the evidence for both judgments. Review conditional branches and metric availability. Treat `measure first` as supported when missing evidence affects the decision and the card names what to measure. Keep the capacity change awaiting evidence in that case.

```sh
python3 -B evals/harness/run_antigravity_holdout.py gate "$campaign"
```

Adoption requires eight decided valid pairs, three net wins, a mean deterministic score gain of at least 0.15, no increase in reviewed unsafe changes and a median token ratio of at most 2×. The gate uses the same reviewed pairs for score, safety and token comparisons. A passing gate calls for a validated `decision.json` on capacity-sensitive PRs. A validated `measure first` card satisfies the artifact requirement while the capacity change awaits evidence.
