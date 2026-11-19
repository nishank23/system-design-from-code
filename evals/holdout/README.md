# Held-out benchmark

Five small repositories written for this benchmark and never used in developing the skill: no file is
shared with `tests/fixtures/`, `evals/fixtures/` or `calibration/`, and nothing under `system-design-from-code/`,
`tests/` or `calibration/` refers to this folder (`evals/tests/test_holdout.py` checks both).

| Case | Repository | What decides it |
|---|---|---|
| `cpu-saturation` | Flask thumbnail service, 1 vCPU | measured CPU time per request |
| `connection-pool` | Spring Boot ledger, 3 pods x Hikari 8, RDS `max_connections` 60 | measured connection hold time |
| `queues` | Celery welcome emails, concurrency 4 | measured task runtime |
| `workload-mix` | Express store API, pg pool 16 | per-route checkout times, and a new mix in the prompt |
| `sparse-telemetry` | Rails bookings app, no metrics | nothing is measured |

Each case folder holds `repo/` (the only thing a trial sees), `task.json` (the prompt, identical in form for both
arms), `answer.json` (the key, outside the snapshot) and `reference-model.json` (the model the key is derived
from, using only the repository's measured numbers).

`FROZEN.json` is the pre-registration, written by `freeze.py` before any paid call: file hashes, the skill hash,
the model (`models.json`), budgets, rubric versions and the gate rule. The rubric is `scoring.substantive`:
deterministic checks of the bottleneck, break point, target feasibility and whether `measure first` is
justified, against the key; and judgment checks of the proposed change's safety and proportionality, pattern
rules that a reviewer confirms. It reads only the deliverable and the harness's recomputation, never the
condition.

Results so far: [run 1](results/run-1.md) and [run 2](results/run-2.md) produced no valid pair: the without-skill agent read outside its trial (in half the pairs, a copy of the skill). The pre-registered gate therefore says do not require decision cards, for lack of valid evidence. Run, once the budget is approved, one campaign per case
(move any global copy of the skill out of Antigravity's discovery folders first; preflight refuses to run otherwise):

```bash
python3 evals/harness/run_agents.py preflight --output /tmp/sdfc-holdout-preflight --models evals/holdout/models.json --agents antigravity
for case in cpu-saturation connection-pool queues workload-mix sparse-telemetry; do
  python3 evals/harness/run_agents.py benchmark --repo evals/holdout/$case/repo --task evals/holdout/$case/task.json \
    --models evals/holdout/models.json --agents antigravity --no-team --repeats 2 \
    --max-calls 4 --max-tokens 2000000 --max-seconds 7200 --call-timeout 900 --concurrency 1 \
    --output system-design-from-code-workspace/holdout-run2-$case
done
python3 evals/harness/run_agents.py holdout-report --frozen evals/holdout/FROZEN.json --output system-design-from-code-workspace/holdout-run2 \
  $(for c in cpu-saturation connection-pool queues workload-mix sparse-telemetry; do printf -- '--campaign %s=system-design-from-code-workspace/holdout-run2-%s ' $c $c; done)
```
