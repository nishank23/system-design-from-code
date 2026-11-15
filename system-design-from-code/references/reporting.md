# Report contract

Read when writing the final artifacts. Persist a report even when stages block; never present planned checks as completed evidence.

## Artifacts

In the run directory (`.scale-plan/<UTC timestamp>/` unless the user names one) write `architecture.md`, `infra-coverage.json`, `deployment.json`, `model.json`, `capacity.json`, `prices.json` (with saved pages under `pages/`), `plan.json` and `REPORT.md`. If a stage cannot produce a valid artifact, record its absence and reason. `capacity.json` is the calculator's output for the final `model.json`, never edited by hand. `scripts/check_artifacts.py` then writes `checks.json`. Pass it the run directory itself as `--out`: given a parent folder it exits 2 and names the newest run.

Use the skill's scripts for every calculation, check and rendering step (`scan_repo.py`, `ingest_metrics.py`, `capacity_calc.py`, `fetch_prices.py`, `check_prices.py`, `check_artifacts.py`, `render_report.py`). Do not write your own scripts or reimplement theirs; if one cannot do what a step needs, record that as a blocker. Write no sensitivity or costing file either: `"sensitivity": true` in `model.json` puts the what-if table in `capacity.json`, and usage rows there hold the cost per scenario and per price tier.

## REPORT.md

Keep `REPORT.md` to about 3,000 words. Summarise in it and leave the detail in the JSON files, named where a reader needs them: every component row and evidence quote (`model.json`, `capacity.json`), every plan step's full state (`plan.json`), every price record (`prices.json`) and every discovered file (`infra-coverage.json`). Do not paste those files or tables of all their rows into the report.

Start with **For the owner**, before section 1: 3 to 5 plain sentences, no jargon, file paths or multipliers.

- How many active users the system handles today: about N, from `first_failure.break_users`. Without `baseline.users`, write "unknown" and name the one measurement needed; never state or estimate a user number.
- What fails first, in everyday words (what a user would notice), and the first fix with its monthly cost, or "cost unknown".
- How sure the estimate is, repeating the baseline's provenance label: `measured`, `assumed` or `unknown`.

**Ranges.** When `first_failure.assumed_inputs` is not empty, an assumed input drives the first failure, so one number overstates what is known. The headline in section 1 and **For the owner** then give the range: the low and high of `first_failure.break_load_range` as `capacity_calc.py` prints them (for example `500 rps to 2000 rps`), and of `break_users_range` for users ("between about 43,000 and 173,000 active users"); the single value may follow. The checker fails a report that gives only the single point. When `possible_first_failures` lists more than one component, name each as a possible first failure; do not present the first as certain.

The checker reads the whole report for user numbers ("50,000 users", "5k active users"). Without `baseline.users` any such number fails. With it, each must be a count the model gives (today's, a scenario's or a break point's; rounding is fine) and `first_failure.break_users` must appear.

1. **Outcome:** configured architecture, first modeled failure, target and headroom, recommended cost and stop reason. Name `first_failure.component` as written in `model.json` and its absolute break point as `capacity_calc.py` prints it (for example `25 rps`); the checker looks for both. Label each claim measured, documented, modeled, assumed or unknown. With `baseline.users`, add the line "First modeled failure at about N active users" from `first_failure.break_users`, with its status.
2. **Stage status:** each stage `complete`, `partial` or `blocked` with evidence, its artifact, and unresolved work. An independent review of the artifacts is optional; without one, label the report unreviewed.
3. **Current architecture:** environments, resources and critical flows with `path:line` citations. Configured intent versus verified deployment from `deployment.json`; drift unverified unless shown.
4. **Infrastructure coverage:** quote the computed status from `checks.json` (for example `Infrastructure coverage: partial`), discovered versus fully read files, external references, exclusions and their impact.
5. **Load inputs:** each value, unit, window, provenance status and source.
6. **1x/10x/100x:** per scenario, demand, utilization and headroom (default 70%) per component, limit and source, every breach, first failure, uncertainty. With a zero, assumed or unknown baseline, lead with the absolute break point, not a multiplier. Theoretical contention limits name the load test that would confirm them.
7. **Immediate fixes:** demonstrated correctness, security or availability issues, separate from capacity steps.
8. **Ordered plan:** per step: constraint and source, files or configuration changed, fixed monthly delta, cumulative delta, resulting fixed total, usage cost per scenario after the step, new bottleneck, verification, risk, rollback. The plan reaches the largest scenario, or marks remaining steps conditional with their condition. Unknown current spend makes totals and budget compliance unknown. Show fixed cost and usage cost in separate columns and do not add them: recorded spend may already include current usage. With a budget, state `usage_over_budget` (usage cost at the largest scenario against the budget, on its own) next to the fixed-cost budget status.
9. **Prices:** region, SKU, unit, currency, fetch time, source, quantities, known subtotal versus complete total; one-time work apart from recurring spend. Usage cost apart from fixed cost: per entry and scenario, units per month, free units, billable units, rate and cost, with the 730-hour month stated; an unknown price or baseline is shown as unknown, never 0.
10. **Unknowns:** missing measurements and evidence, residual risk, exact stop reason.

Do not invent a safe-load number when limits are unknown.

## Quick run

A quick run (SKILL.md, "Quick mode") writes a short `REPORT.md`, about 400 words: the line "Quick run: no prices, no plan, infrastructure coverage not reviewed", then **For the owner**, the first failure with its break point (and range), each load input with its provenance, the break point of every modelled component, and the unknowns. The rules above on user numbers, ranges, provenance labels and the headline apply unchanged; so does every evidence rule. Do not state a coverage status, a cost or a plan step. `check_artifacts.py --mode quick` fails a report that does not say it is a quick run.

## Closing reply

After the checks, run `python3 scripts/render_report.py <out>` to write `report.html` from the JSON artifacts, then reply in chat with exactly these, in order:

1. The **For the owner** sentences, copied from `REPORT.md`.
2. A table of the three lowest break points from `capacity.json`: component, absolute break point with unit (the low to high range when the row has `break_range`), provenance label. Fewer rows when fewer components have one; unknown stays "unknown".
3. The checker status from `checks.json` (`pass`, or `fail` with the failure count).
4. The paths to `REPORT.md` and `report.html`.

No other prose.

After a quick run, skip `render_report.py` and reply with items 1 to 3 (the status as "pass, quick mode" or "fail, quick mode" with the failure count), the path to `REPORT.md`, and one line offering the full run: live prices, an ordered plan with the cost of each step, and the infrastructure coverage review.

Example: [examples/sample-run/REPORT.md](../examples/sample-run/REPORT.md).
