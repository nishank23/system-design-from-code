# Antigravity release-candidate preflight · November 30, 2026

**Two checked probe cards, two shell-launch denials, zero holdout calls.** Both agents could read source and write the required files inside the pinned container. The treatment could read the installed skill, but its attempt to launch the skill's Python entry point failed. The campaign stopped before spending its adoption budget. [Probe receipt](PROBE.json) · [Persistent stop and exact commands](STOP.json)

## First failed operation on November 29

The earliest treatment call started at 06:52:01 UTC on the connection-pool case. Stream line 5 records a successful native read of the 59-line skill. At line 6 the agent requested `ls -la /trial && ls -la /trial/source`. Line 7 is marked `DONE`, but its output says `Command failed to run: fork/exec /usr/local/bin/agy: operation not permitted.` The directory listing never ran. Line 10 records the separate denial of an unsandboxed retry. The CLI subsequently reported terminal success with an empty answer. [Verbatim steps, source coordinates and stream digest](NOV29-DIAGNOSIS.json)

The historical parser recorded 19 essential denials and one empty response across 20 calls. Inspection of the tool output found the sandbox-launch error in **all 20 streams**, including the empty-response case. A model listing had established provider access. It had never exercised an agent shell command. The precise kernel policy responsible for the failed launch remains unverified. [November 29 attempt ledger](../antigravity-20261129-47b9ff69/ATTEMPTS.json)

## What worked inside the actual image

Antigravity 1.5.13 ran in image `sha256:aede1dde1ffd33219509a9bbae457392ef41a748e0ff368fecb552920e2c264d`, with `--mode accept-edits --sandbox`. The mounted settings allowed reads in `/trial`, writes in `out` and `scratch`, and `command(*)`. The agent's initialization event reported `permission_mode=request-review`. A single historical replay against a disposable directory containing only a synthetic configuration reproduced the same failed command and error. The replay stopped at that error. [Mounted settings, version and replay](REPRODUCTION.json) · [Raw diagnostic stream](reproduction.jsonl)

The paired preflight used the regular matched-card runner, the pinned model and separate workspaces. Each arm received identical neutral JSON templates. Each had to read and quote a fresh random comment from `service.conf:1` in both outputs. This tests artifact delivery. The supplied templates make the cards unsuitable for judging capacity reasoning.

| Check | Baseline | Treatment |
|---|---|---|
| Native read of source | Line 5 | Line 5 |
| Native writes of model and decision | Lines 12 and 14 | Lines 13 and 15 |
| Skill access | No skill in mounted workspace | Successful native read, line 7 |
| Shell launch | Directory discovery denied, line 7 | Skill helper invocation denied, line 10 |
| Host rendering and independent check against frozen source | Passed | Passed |

Both resulting cards say **keep**. The synthetic target of 10 rps is below the configured limit of 40 rps. The host rendered the retained on-disk JSON after the agent calls ended blocked. Host verification required no further model calls. [Source](service.conf) · [Baseline card](without_skill/decision.md) · [Baseline events](without_skill/events.jsonl) · [Treatment card](with_skill/decision.md) · [Treatment events](with_skill/events.jsonl)

A separate filesystem walk inside each arm searched for the other arm's output marker and the skill. The baseline found neither. Only the treatment found its own skill. Both containers ran as UID 501 with zero effective Linux capabilities, no-new-privileges set, seccomp filter mode, and a read-only root. [Two container isolation receipts](PEER-ISOLATION.json)

## Calls and release gate

| Work | Calls | Provider-reported tokens | Elapsed |
|---|---:|---:|---:|
| Historical command reproduction | 1 | 11,954 | 6.570 s |
| Baseline card probe | 1 | 16,620 | 14.177 s |
| Treatment card probe | 1 | 19,790 | 43.430 s |
| Two-arm probe including setup | 2 | 36,410 | 58.928 s |
| Scored generation | 0 | 0 | No runs |

The fresh skill package is `8844b39ed869a1e7b4feeba5ae44cb4120fe8ecd0f526f42d4e13e6cf54f2b3c`. All five source snapshots, prompt hashes, the model, image, budgets and blind rubrics match the earlier preregistration. The gate requires eight decided valid pairs, three net wins, at least 0.15 mean gain, no additional unsafe changes and median token usage at most 2× baseline. Blind export produced zero review packets. Supported-action counts, score gain, safety comparison and matched token ratio are unknown. Decision cards remain optional on capacity-sensitive PRs. [Pins](FROZEN.json) · [Gate](GATE.json)

## Reproduce

From the repository root, with Docker and the pinned image available, check either retained card without a provider credential.

```sh
record=evals/campaigns/antigravity-20261130-8844b39e
work=$(mktemp -d)
mkdir "$work/source" "$work/card"
cp "$record/service.conf" "$work/source/"
for arm in with_skill without_skill; do
  cp "$record/$arm/model.json" "$record/$arm/decision.json" "$work/card/"
  python3 system-design-from-code/scripts/capacity_calc.py "$work/card/model.json" --format json > "$work/card/capacity.json"
  python3 system-design-from-code/scripts/decision_card.py "$work/card/decision.json"
  python3 system-design-from-code/scripts/check_artifacts.py --repo "$work/source" --out "$work/card" --mode card || exit 1
  cmp "$record/$arm/decision.md" "$work/card/decision.md" || exit 1
done
```

For a new credentialed experiment, export `GEMINI_API_KEY` to the launcher. The diagnostic command makes one model call. The release preflight permits one call per arm and persists the result outside `cases/`. Each separate call with an essential denial counts once, even when the stream contains several tool retries. The second such call writes `STOP.json`. A stopped campaign refuses further generation on resume.

```sh
work=$(mktemp -d)
runner=evals/harness/run_antigravity_holdout.py
python3 -B evals/harness/reproduce_antigravity_denial.py \
  evals/campaigns/antigravity-20261129-47b9ff69/FROZEN.json "$work/diagnosis"
campaign="$work/antigravity-isolated-20261130-8844b39e"
python3 -B "$runner" prepare "$campaign" &&
  cmp evals/campaigns/antigravity-20261130-8844b39e/FROZEN.json "$campaign/FROZEN.json" &&
  python3 -B "$runner" preflight "$campaign" &&
  python3 -B "$runner" run "$campaign"
python3 -B "$runner" gate "$campaign"
```
