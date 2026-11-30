---
name: system-design-from-code
description: Decide how an existing codebase and its infrastructure must change to handle growth. Read repository and infrastructure code, establish traffic and data numbers, calculate 1x/10x/100x bottlenecks, and answer with a decision card; on request, fetch live prices and produce a full report with an ordered plan and cost per step. Use for architecture reviews, capacity plans, scaling roadmaps, or cost-at-scale questions when source is available.
---

# System design from code

Produce an evidence-backed scaling decision for this project. Keep configured intent, measurements, assumptions and unknowns distinct. A capacity model is not a load test.

**Paths.** `<skill>` is the directory that holds this `SKILL.md`. Resolve it once. `<target>` is the repository being analyzed. Use the user's output directory. Otherwise `<out>` is `<target>/.scale-plan/<UTC timestamp>`, a new `.scale-plan/<UTC timestamp>/` run directory. Keep prior runs and source files untouched. Keep secrets out of artifacts and run live tests or change deployments only with permission.

For a full report, costed plan or scaling roadmap, follow [full-report.md](references/full-report.md). Record the start and end of each full-report stage with `python3 "<skill>/scripts/stage.py" start "<stage>" --out <out>` and the same command with `end`.

## Default run: one decision card

Use `card_run.py` for scan, draft and finish. It records stage starts and ends in UTC in `<out>/run.json`. Use the commands below as written, and let each finish. Read `model-schema.md` only when the run models `baseline.users`, a `curve`, a `cache`, a `batch` load, or needs more than one card. Skip script source, `--help`, scratch calculations and full-report artifacts on the default path. The draft supplies computed fields and `finish` runs the artifact checker once on the completed card.

### Default card fast-path

1. `python3 "<skill>/scripts/card_run.py" start --repo <target> --out <out>`. Read the relevant source around the printed candidates and follow overrides. Read any local metrics, logs or exports needed for the workload. Cite the code you actually read. Set each infrastructure file's `read_status` to `complete` in `<out>/infra-coverage.json` once you have read it: the checker fails the card while a file that sets a limit for one of the model's component types is still unread.
2. `python3 "<skill>/scripts/card_run.py" traffic --repo <target> --out <out>`. Write `<out>/model.json`. For timestamped counts, run `python3 "<skill>/scripts/ingest_metrics.py" <export> --timestamp <col> --count <col> --bucket-seconds <n>` (`--rate` for requests per second; `--workload` when missing from the export) and use its `baseline`. Without an export or reported peak, write `"load": null, "status": "unknown"`. Use a numeric assumption only for a hypothetical rate the user requests. If the source also lacks a defensible resource ceiling, set `"components": []`. Cite the relevant handler with a top-level `workload_evidence` object (`cite`, short verbatim `quote`). Leave the breakpoint unknown. Use the user's target, defaulting to `"10x"` and saying so.

```json
{
  "name": "items-api",
  "target": "10x",
  "baseline": {"load": null, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second",
               "status": "unknown", "source": null},
  "components": [
    {"name": "app db pool", "label": "database connection pool", "type": "concurrency",
     "limit": 40, "limit_basis": "evidence", "limit_factors": [4, 10],
     "checkout_pool": {"workers": 4, "replicas": 1, "worker_class": "sync", "threads": 1,
                       "simultaneous_per_request": 1, "additional_per_worker": 0,
                       "pool_size": 10, "max_overflow": 0},
     "per_request": 1, "hold_ms": 1.25, "ranges": {"hold_ms": {"low": 0.63, "high": 2.5}}, "basis": "assumed",
     "verify_with": "pool checkout time per request at peak",
     "evidence": [{"cite": "Dockerfile:6", "quote": "\"--workers\", \"4\""},
                  {"cite": "app/db.py:6", "quote": "pool_size=10, max_overflow=0"},
                  {"cite": "app/main.py:11", "quote": "with engine.connect() as conn:"}]}
  ]
}
```

   - `baseline.status`: `measured` only for a committed export or saved result the checker can replay (outside git, one last modified before the `1 read` stage started); a peak the user reports is `user-provided`, with their words as `source`; otherwise `documented`, `assumed` or `unknown`.
   - `type`: `concurrency` (pools, threads, workers: `per_request`, `hold_ms`), `throughput` (rate limits: `per_request` per unit of load), `cpu` (`limit` in vCPUs, `cpu_ms` CPU time per request, never wall time; one per process with a CPU limit), `memory` or `storage`.
   - `basis`: `measured`, or `assumed`/`theoretical` with a `ranges` low and high for each guessed input and a `verify_with` measurement. Take an unmeasured `cpu_ms` or `hold_ms` from "Assumed CPU and hold times" in [limits.md](references/limits.md) only when nothing in the repository measures it. A thread or worker holds for its whole request: add up every operation it runs, and each awaited external call at up to its effective timeout (the `outbound` lines of the scan; cite the call). How often a branch runs, such as `if (req.body.notify) await sendSms(...)`, is an assumed `per_request` with a range unless a cited measurement gives it.
   - `limit_basis`: `evidence` (the `limit` is the product of `limit_factors`, each a number in an evidence quote), `documented` (`source_url`, `checked`) or `assumed`. `evidence` entries are `{"cite": "path:line", "quote": "<verbatim text>"}`; `label` is the owner's plain words, at most 5.
   - Trace each checkout through release. Model worker class, threads, replicas and evidenced in-process callers in `checkout_pool`; use null for unknowns. For synchronous request slots, set `worker_dispatch` to null or a cited peak observation. A busy worker may be waiting downstream. Enumerate sibling pools by Postgres instance (`downstream`), count reserved slots once, and distinguish configured maxima from per-client sessions during the web peak. Measure per-worker occupancy and waiters for contention. Read [model-schema.md](references/model-schema.md) only when sizing pools or workers.
   - When requests hold a resource for very different times, give `endpoints` and leave `per_request` and `hold_ms` off the components they use: `"endpoints": [{"name": "GET /reports", "share": 0.3, "components": {"app db pool": {"hold_ms": 180}}}]` (`share` of `baseline.load`, total at most 1; `cpu_ms` for a cpu component).
   - For queued work, set endpoint `success_rate` and worker use `hold_ms` and `jobs_per_success`. Use `{"value":5,"basis":"assumed","range":{"low":2,"high":10}}` for unmeasured fan-out, or `basis: measured` with a saved observation as `source`.
3. `python3 "<skill>/scripts/card_run.py" draft --repo <target> --out <out>`. This writes `<out>/capacity.json` and prints `decision.draft.json`. Rerun after any model edit.
4. **When the peak is null or components are empty, go directly to step 5.** The generated card already contains the measurement and window. `finish` uses it as written. For other models, copy `<out>/decision.draft.json` to `<out>/decision.json` and fill its null fields; keep the rest, including the decision.
   - `change`: for a setting, `path` (path:line), `setting`, `old` and `new`; for code, its `path` and what the change does; for capacity, the resource. `check_first`: the measurement, where and over what window to read it, and the threshold that reverses the decision.
   - If `check_first.outcome` is an object, keep it and the computed measurement and threshold. Fill in `check_first.source` and `check_first.window` before rendering.
   - Keep the draft's `work` when present. For an exporter or dashboard, give `check_first.metric` the exact published name and configuration evidence. Name unverified flags and give a fallback that measures the same input.
   - For a concrete change, write `<out>/next.json` with one step. Example `{"steps":[{"title":"add request workers","changes":{"request workers":{"limit":8}},"monthly_cost_delta":null,"cost_status":"unknown"}]}`. `finish` derives `next_limit` and flags a remaining shortfall. For `measure first`, keep `next_limit` unknown and skip `next.json`. Keep costs null unless supported by billing evidence.
5. `python3 "<skill>/scripts/card_run.py" finish --repo <target> --out <out>`. This renders `decision.md`, checks all evidence and prints the card on success. On failure, fix the reported fields together, rerun `draft` if the model changed, then run `finish` once more.

Reply in chat with the card exactly as `decision.md` holds it, then one line: the checker status (`pass`, or `fail` with the failure count) and an offer of the full report (live prices, an ordered plan with the cost of each step, the infrastructure coverage review). No other prose.
