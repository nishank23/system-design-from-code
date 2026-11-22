---
name: system-design-from-code
description: Decide how an existing codebase and its infrastructure must change to handle growth. Read repository and infrastructure code, establish traffic and data numbers, calculate 1x/10x/100x bottlenecks, and answer with a decision card; on request, fetch live prices and produce a full report with an ordered plan and cost per step. Use for architecture reviews, capacity plans, scaling roadmaps, or cost-at-scale questions when source is available.
---

# System design from code

Produce an evidence-backed scaling decision for this project. Keep configured intent, measurements, assumptions and unknowns distinct. A capacity model is not a load test.

**Paths.** `<skill>` is the directory that holds this `SKILL.md`; run every script as `python3 "<skill>/scripts/<name>.py"`. `<target>` is the repository analysed, and the working directory for every command. `<out>` is `<target>/.scale-plan/<UTC timestamp>`: one new run directory, `.scale-plan/<UTC timestamp>/` inside the target (for example `.scale-plan/20261115T074400Z/`), unless the user names one. Never overwrite a previous run. Only read the target and write artifacts: change no code, infrastructure or deployment, and run no load test against production or third parties without permission. Keep secrets out of artifacts.

Record when each stage starts and ends, in UTC, in `<out>/run.json`: run `python3 "<skill>/scripts/stage.py" start "<stage>" --out <out>` as a stage begins and `python3 "<skill>/scripts/stage.py" end "<stage>" --out <out>` as it ends (stages `1 read`, `2 traffic`, `3 calculate`), so no time is written by hand. The file is `{"stages": [{"stage": "1 read", "start": "2026-11-15T07:44:00Z", "end": "2026-11-15T07:51:30Z"}]}`.

For the full report, a costed plan or a scaling roadmap, read [full-report.md](references/full-report.md) and follow it instead of the section below.

## Default run: one decision card

Unless the user asks for the full report or a costed plan, run stages 1 to 3 only and answer with a decision card. Everything a card run needs is in this section: read no reference, no script source and no `--help`. Read model-schema.md only when the run models `baseline.users`, a `curve`, a `cache`, a `batch` load, or needs more than one card. Every rule on evidence, provenance and ranges still applies; skip prices, the plan, `REPORT.md` and the coverage review. `capacity_calc.py --emit-card` decides the card's decision, break point, evidence and cost, and the checker enforces the rest: each failure names the field to change and the value to give it.

### Default card fast-path

1. `python3 "<skill>/scripts/scan_repo.py" <target> --out <out> --bootstrap --brief`. It writes starter `run.json`, `deployment.json` and `infra-coverage.json` (never write those yourself) and prints the candidate settings, request path first: `path:line setting=value | quote`. Candidates are places to look, not findings: read the code around the ones on the request path, and any metrics, logs or exports in the repository.
2. Write `<out>/model.json`. For timestamped CSV or JSON counts, run `python3 "<skill>/scripts/ingest_metrics.py" <export> --timestamp <col> --count <col> --bucket-seconds <n>` (`--rate` for requests per second; `--workload` names the service or route when the export has no `workload` column) and copy the whole `baseline` it prints. If no export gives the peak, ask the user for it when possible; otherwise give the load status `assumed` or `unknown`. Use the user's target, defaulting to `"10x"` and saying so. This example assumes the user supplied 20 rps.

```json
{
  "name": "items-api",
  "target": "10x",
  "baseline": {"load": 20, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second",
               "status": "user-provided", "source": "user reported 20 requests per second at peak"},
  "components": [
    {"name": "app db pool", "label": "database connection pool", "type": "concurrency",
     "limit": 40, "limit_basis": "evidence", "limit_factors": [4, 10],
     "per_request": 1, "hold_ms": 40, "ranges": {"hold_ms": {"low": 20, "high": 80}}, "basis": "assumed",
     "verify_with": "pool checkout time per request at peak",
     "evidence": [{"cite": "Dockerfile:6", "quote": "\"--workers\", \"4\""},
                  {"cite": "app/db.py:6", "quote": "pool_size=10, max_overflow=0"}]}
  ]
}
```

   - `baseline.status`: `measured` only for a committed export or saved result the checker can replay (outside git, one last modified before the `1 read` stage started); a peak the user reports is `user-provided`, with their words as `source`; otherwise `documented`, `assumed` or `unknown`.
   - `type`: `concurrency` (pools, threads, workers: `per_request`, `hold_ms`), `throughput` (rate limits: `per_request` per unit of load), `cpu` (`limit` in vCPUs, `cpu_ms` CPU time per request, never wall time; one per process with a CPU limit), `memory` or `storage`.
   - `basis`: `measured`, or `assumed`/`theoretical` with a `ranges` low and high for each guessed input and a `verify_with` measurement. Take an unmeasured `cpu_ms` or `hold_ms` from "Assumed CPU and hold times" in [limits.md](references/limits.md) only when nothing in the repository measures it. A thread or worker holds for its whole request: add up every operation it runs, and each awaited external call at up to its effective timeout (the `outbound` lines of the scan; cite the call). How often a branch runs, such as `if (req.body.notify) await sendSms(...)`, is an assumed `per_request` with a range unless a cited measurement gives it.
   - `limit_basis`: `evidence` (the `limit` is the product of `limit_factors`, each a number in an evidence quote), `documented` (`source_url`, `checked`) or `assumed`. `evidence` entries are `{"cite": "path:line", "quote": "<verbatim text>"}`; `label` is the owner's plain words, at most 5.
   - When requests hold a resource for very different times, give `endpoints` and leave `per_request` and `hold_ms` off the components they use: `"endpoints": [{"name": "GET /reports", "share": 0.3, "components": {"app db pool": {"hold_ms": 180}}}]` (`share` of `baseline.load`, total at most 1; `cpu_ms` for a cpu component).
3. `python3 "<skill>/scripts/capacity_calc.py" <out>/model.json --format json --emit-card <out>/decision.draft.json > <out>/capacity.json`. Rerun it after any model change; never edit `capacity.json`. If it reports `error: no card draft`, fix the model input it names.
4. Copy `<out>/decision.draft.json` to `<out>/decision.json` and fill its null fields; keep the rest, including the decision.
   - `change`: for a setting, `path` (path:line), `setting`, `old` and `new`; for code, its `path` and what the change does; for capacity, the resource. `check_first`: the measurement, where and over what window to read it, and the threshold that reverses the decision.
   - Model the change as a one-step plan in `<out>/next.json`, run `python3 "<skill>/scripts/capacity_calc.py" <out>/model.json --plan <out>/next.json`, and copy the component, label and break point it prints into `next_limit` (`shortfall: true` if the target still fails). A cost stays null unless verified billing evidence gives it.
5. When an earlier run exists, copy the comparison from `python3 "<skill>/scripts/compare_runs.py" <out>` into the first card's `since_last_run` field (the draft normally includes it). Render the completed JSON with `python3 "<skill>/scripts/decision_card.py" <out>/decision.json`. This writes `decision.md`; regenerate it after each JSON edit.
6. `python3 "<skill>/scripts/check_artifacts.py" --repo <target> --out <out> --mode card`. It reports every failure in one pass with its fix: apply them all, then run it once more.

If a manual card is needed, write `decision.json` in the draft's shape, then render and check it as above. Example for the Docker/Postgres fixture:

```json
{
  "cards": [{
    "decision": "change a setting", "component": "app DB connection pool",
    "label": "database connection pool", "break_point": "1000 rps",
    "conditional": false, "context": "the target is 2000 rps.",
    "evidence": {"cite": "app/db.py:6", "quote": "pool_size=10, max_overflow=0"},
    "change": {"path": "app/db.py:6", "setting": "pool_size", "old": 10, "new": 25},
    "cost": {"amount": null, "currency": "USD"},
    "check_first": {"what": "active connections per worker", "source": "pool metrics",
      "window": "the daily peak hour", "method": "live",
      "threshold": {"operator": "above", "value": 8, "unit": "connections"},
      "outcome": "increase the pool", "environment": []},
    "next_limit": {"status": "known", "component": "Postgres max_connections",
      "label": "database connection limit", "break_point": "1250 rps", "shortfall": true}
  }]
}
```

Reply in chat with the card exactly as `decision.md` holds it, then one line: the checker status (`pass`, or `fail` with the failure count) and an offer of the full report (live prices, an ordered plan with the cost of each step, the infrastructure coverage review). No other prose.
