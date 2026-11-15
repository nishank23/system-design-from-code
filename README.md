# system-design-from-code

An agent skill that plans how an existing system must change to handle growth, grounded in its actual code.

Given a repository, the agent:

1. Reads the code and infrastructure files and maps the architecture, citing `path:line` and a verbatim quote for every modelled component.
2. Establishes traffic and data numbers, labelling each `measured`, `user-provided`, `documented`, `assumed` or `unknown`.
3. Calculates what breaks first at 1x, 10x and 100x load.
4. Fetches current prices from official pages and saves the pages it quoted.
5. Writes an ordered scaling plan with a monthly cost per step.

Four standard-library Python scripts keep the agent honest: `ingest_metrics.py` turns a metrics export into a measured baseline (and refuses one too short to hold a peak), `capacity_calc.py` does the arithmetic, `check_prices.py` verifies each price against its saved page, and `check_artifacts.py` checks that every quoted citation is in the source, that `capacity.json` and the report's headline match the calculator, and provenance, infrastructure coverage and plan completeness. The skill never changes the target's code; it writes only to a new run directory, `.scale-plan/<UTC timestamp>/` (for example `.scale-plan/20261115T074400Z/`).

## Install

Requires `python3` 3.9 or later. No packages to install.

```bash
git clone https://github.com/nishank23/system-design-from-code.git
cd system-design-from-code
```

Then copy the inner `system-design-from-code/` folder (the one containing `SKILL.md`) into your agent's skills directory.

Claude Code:

```bash
cp -R system-design-from-code ~/.claude/skills/
```

Codex:

```bash
cp -R system-design-from-code ~/.codex/skills/
```

OpenCode, per project (run from the clone, with `<project>` as the repo you want analysed):

```bash
mkdir -p <project>/.opencode/skills
cp -R system-design-from-code <project>/.opencode/skills/
```

## Use

Ask in plain words inside the target repo, for example:

> What breaks first at 10x and 100x our load? Give me a step-by-step scaling plan with the monthly AWS cost of each step. Don't modify the code.

Output, all in one new directory: `REPORT.md`, `architecture.md`, `model.json`, `capacity.json`, `prices.json` (with saved price pages), `plan.json`, `deployment.json`, `infra-coverage.json` and `checks.json`.

You can recheck a finished run yourself:

```bash
python3 system-design-from-code/scripts/check_artifacts.py --repo <repo> --out <repo>/.scale-plan/<UTC timestamp> --since <run start UTC>
python3 system-design-from-code/scripts/check_prices.py <repo>/.scale-plan/<UTC timestamp>/prices.json --since <run start UTC>
```

## Worked example

The fixture repo in [`tests/fixtures/terraform_lambda/repo`](tests/fixtures/terraform_lambda/repo) is one Lambda function writing to a provisioned DynamoDB table. Its Terraform sets `write_capacity = 25` and `reserved_concurrent_executions = 50`. Run the calculator on the fixture's model and plan:

```bash
F=tests/fixtures/terraform_lambda/artifacts
python3 system-design-from-code/scripts/capacity_calc.py $F/model.json --plan $F/plan.json
```

```text
| Component | Type | Limit | 1x | 10x | Breaks at (absolute / multiplier) |
|---|---|---|---|---|---|
| Lambda reserved concurrency | concurrency | 50 | 0% | 5% | 416.7 arrivals/s / 208.33x |
| DynamoDB write capacity | throughput | 25 | 8% | 80% warn | 25 rps / 12.50x |

First to fail: **DynamoDB write capacity** at 25 rps (12.50x relative to an assumed baseline).

| 0. Current | USD +0.00 | USD 0.00 | unknown | DynamoDB write capacity | 25 rps ... |
| 1. Raise events table write_capacity to 100 | USD +37.50 | USD 37.50 | unknown | DynamoDB write capacity | 100 rps ... |
```

The table is the bottleneck, not the function, and the total stays `unknown` because nobody supplied current spend. The full report for this repo is in [`examples/sample-run/REPORT.md`](system-design-from-code/examples/sample-run/REPORT.md); it extends the same model to 100x with a second, conditional step. The price in that example comes from an invented test page on example.com, not a real vendor rate.

## Limits

A capacity model is not a load test. Read every number this skill produces with that in mind.

- **Break points are arithmetic, not measurements.** Demand is modelled as linear in load unless you add a `curve`. Real systems degrade before the modelled limit, and contention limits derived from configuration are labelled `theoretical` until a load test confirms them.
- **The baseline is usually assumed.** Without metrics in the repo or from you, load is a named scenario, and multipliers are relative to that guess. The absolute break point (for example "25 rps") is the more reliable number.
- **Config shows intent, not what is running.** Deployment stays `unverified` and current spend stays unknown unless you supply evidence from outside the repo.
- **Prices are public list prices.** They do not reflect negotiated rates, free-tier eligibility or tiered pricing, and currencies are never converted. `check_prices.py` proves a quote matches the page the agent saved, not that the page is still current.
- **Coverage is partly self-reported.** The checker verifies that every infrastructure file it finds is listed, not that the agent actually read it in full.
- **The agent can still be wrong.** The checkers catch quotes that are not in the cited lines, stale capacity results, a headline the calculator does not support, unverified prices and incomplete plans. They cannot tell whether a quoted line means what the model says it means.

## Layout

| Folder | Contents |
|---|---|
| `system-design-from-code/` | The installable skill: `SKILL.md`, `references/`, `scripts/` (calculator, price and artifact checkers) and `examples/` |
| `tests/` | Tests for the skill's scripts, with three fixture repos and the artifacts each should produce |
| `evals/` | `evals.json` (trigger prompts and the artifacts each should produce), fixtures, tasks, known answers, offline tests and the multi-agent harness in `evals/harness/` |
| `skill-kit/system-design-from-code/` | Skill spec, evaluation history and changelog |

## Tests

```bash
python3 -m unittest discover -s tests                # the skill's scripts, Python 3.9+
python3 -m unittest discover -s evals/tests          # harness, Python 3.11+
python3 -m unittest discover -s evals/trigger        # trigger runner, Python 3.11+
```

All three run offline. CI runs the first on Python 3.9 and 3.12 and the other two on 3.12.

## Results on real GitHub projects (Codex, 2026-11-13)

Codex CLI 0.163.0 with `gpt-6.1-sol`, one fresh session per repo, prompt as above (the skill was not named; it triggered on its own in all 4). Results were rechecked independently with the skill's own checkers.

| Repo | Stack | `check_artifacts.py` | Prices | Valid `path:line` citations | First bottleneck found |
|---|---|---|---|---|---|
| [akhq](https://github.com/tchiotludo/akhq) | Java, Kafka, Helm | pass | complete | 10/10 | Per-tail Kafka consumers exhaust memory near 21 req/s |
| [kutt](https://github.com/thedevs-network/kutt) | Node, Postgres, Redis | pass | complete | 11/11 | Visit-analytics workers saturate near 175 req/s |
| [listmonk](https://github.com/knadh/listmonk) | Go, Postgres | pass | complete | 16/16 | Campaign workers (`app.concurrency 10`) and DB pool (`max_open: 25`) |
| [linkding](https://github.com/sissbruecker/linkding) | Python, Django | pass | complete | 11/11 | Background job queue near 5 req/s with 2 uWSGI processes |

In every run the baseline load was labelled `assumed` (no metrics were supplied), deployment stayed `unverified`, unknown costs stayed `null` rather than $0, and the target code was left unmodified.

Known issues:

- Running several Codex sessions in parallel exhausts the usage quota quickly; run them one at a time.
- `codex exec resume` has no `-s` flag. Pass `-c sandbox_mode="workspace-write"` or a resumed session cannot write its artifacts.
- When current spend is unknown, linkding's plan left `monthly_cost_delta_usd` null on every step; the estimate is only in `reference_cost.reference_delta_usd`.
- Codex wrote its own helper scripts into the output directory.

Earlier evaluations (Firebase app, Terraform fixture, Antigravity runs) are in `skill-kit/system-design-from-code/EVALS.md`.

## License

[MIT](LICENSE)
