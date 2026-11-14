# system-design-from-code

An agent skill that plans how an existing system must change to handle growth, grounded in its actual code. It maps the architecture from the repo, finds what breaks first at 1x, 10x and 100x load, fetches current cloud prices, and writes an ordered scaling plan with a monthly cost per step.

## Install

Claude Code:

```bash
cp -R system-design-from-code ~/.claude/skills/
```

Codex:

```bash
cp -R system-design-from-code ~/.codex/skills/
```

Requires `python3`. The skill never changes the target's code; it writes only to a new `.scale-plan/<run>/` directory.

## Use

Ask in plain words inside the target repo, for example:

> What breaks first at 10x and 100x our load? Give me a step-by-step scaling plan with the monthly AWS cost of each step. Don't modify the code.

Output: `REPORT.md`, `architecture.md`, `model.json`, `capacity.json`, `prices.json` (with saved price pages), `plan.json`, `deployment.json`, `infra-coverage.json`. Check a run with:

```bash
python3 system-design-from-code/scripts/check_artifacts.py --repo <repo> --out <repo>/.scale-plan/<run> --since <run start UTC>
python3 system-design-from-code/scripts/check_prices.py <repo>/.scale-plan/<run>/prices.json --since <run start UTC>
```

## Layout

| Folder | Contents |
|---|---|
| `system-design-from-code/` | The installable skill: `SKILL.md`, `references/`, `scripts/` (capacity calculator, price and artifact checkers) |
| `evals/` | Fixtures, tasks, expected answers, offline tests (`python3 -m unittest discover -s evals/tests`) and the multi-agent harness in `evals/harness/` |
| `skill-kit/` | Skill spec, eval history and changelog |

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
