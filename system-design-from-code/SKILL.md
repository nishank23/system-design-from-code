---
name: system-design-from-code
description: Review capacity and architecture decisions for an existing system using its source and infrastructure. Use when a developer asks whether a proposed change will help, what breaks under growth, how to handle a traffic or queue target, or what scaling will cost. Return a checked decision card or a requested costed roadmap. Skip diagram-only requests, isolated debugging and greenfield design.
---

# System design from code

Identify the proposed change, workload, target, decision to make and constraints. Answer whether the change helps that workload, even if another resource limits it first. Keep configuration, measurements, assumptions and unknowns distinct.

**Paths.** `<skill>` is the directory that holds this `SKILL.md`. Resolve it once. `<target>` is the repository being analyzed. Use the user's output directory. Otherwise `<out>` is `<target>/.scale-plan/<UTC timestamp>`, a new `.scale-plan/<UTC timestamp>/` run directory. Keep prior runs and source files untouched. Keep secrets out of artifacts and run live tests or change deployments only with permission.

For a full report, costed plan or scaling roadmap, follow [full-report.md](references/full-report.md). Record the start and end of each full-report stage with `python3 "<skill>/scripts/stage.py" start "<stage>" --out <out>` and the same command with `end`.

## Default run: one decision card

Use `card_run.py` for scan, draft and finish. It records stage starts and ends in UTC in `<out>/run.json`. Use the commands below as written, and let each finish. Read `model-schema.md` only when the run models `baseline.users`, a `curve`, a `cache`, a `batch` load, or needs more than one card. Skip script source, `--help`, scratch calculations and full-report artifacts on the default path. The draft supplies computed fields and `finish` runs the artifact checker once on the completed card.

### Default card fast-path

1. `python3 "<skill>/scripts/card_run.py" start --repo <target> --out <out>`. Treat scanner candidates as clues. Resolve the effective launch command, overrides, environment and replica count. Trace the selected route or job through branches, resource acquisition and release, shared dependencies and competing callers. Read relevant metrics and cite the sources. In `<out>/infra-coverage.json`, mark `read_status` complete only for files read in full. Read every file with a limit for a modeled component type.
   - If standalone analysis stopped at ambiguity, continue from source in a fresh agent run. A second route or an overridden default can be resolved by tracing the requested path. Ask one focused question only if a distinction the repository cannot settle changes the recommendation. Otherwise state the condition and proceed.
   - Only for saved metrics or a follow-up, read [Agent follow-ups](references/reporting.md#agent-follow-ups-with-saved-measurements). Inspect candidate exports, preserve scope and the original proposal, then use scoped `traffic` with `--service --environment --workload` and the selected evidence. It writes the model for supported imports. Keep hypothetical mixes explicit. Explain what changed against the matching checked run.
2. `python3 "<skill>/scripts/card_run.py" traffic --repo <target> --out <out>`. Unless using a scoped import, write `<out>/model.json`. For timestamped counts, run `python3 "<skill>/scripts/ingest_metrics.py" <export> --timestamp <col> --count <col> --bucket-seconds <n>` (`--rate` for requests per second; `--workload` when missing from the export) and use its `baseline`. Without an export or reported peak, write `"load": null, "status": "unknown"`. Use a numeric assumption only for a hypothetical rate the user requests. If the source also lacks a defensible resource ceiling, set `"components": []`. Cite the relevant handler with a top-level `workload_evidence` object (`cite`, short verbatim `quote`). Leave the breakpoint unknown. Use the user's target, defaulting to `"10x"` and saying so.

```json
{
  "name": "catalog",
  "target": "10x",
  "baseline": {"load": null, "load_unit": "rps", "load_kind": "rate", "rate_basis": "second",
               "status": "unknown", "source": null},
  "components": [
    {"name": "app db pool", "label": "database connection pool", "type": "concurrency",
     "limit": 36, "limit_basis": "evidence", "limit_factors": [3, 12],
     "checkout_pool": {"workers": 3, "replicas": 1, "worker_class": "sync", "threads": 1,
                       "simultaneous_per_request": 1, "additional_per_worker": 0,
                       "pool_size": 12, "max_overflow": 0},
     "per_request": 1, "hold_ms": 1.25, "ranges": {"hold_ms": {"low": 0.63, "high": 2.5}}, "basis": "assumed",
     "verify_with": "pool checkout time per request at peak",
     "evidence": [{"cite": "compose.yaml:7", "quote": "gunicorn --workers 3 catalog:app"},
                  {"cite": "store.py:8", "quote": "pool_size=12, max_overflow=0"},
                  {"cite": "catalog.py:27", "quote": "with engine.connect() as conn:"}]}
  ]
}
```

   - For a bounded Gunicorn/SQLAlchemy pool increase, set `checkout_pool.proposed_pool_size` to the user's number and add top-level `"pool_proposal":{"component":"app db pool","requested_size":16,"caller":"catalog.py:27"}`. Cite the effective launch, engine, handler checkout and downstream database settings. Use the checkout line in the pool evidence for `caller`. Keep the generated context and totals even when another component limits first. Only an endorsed change gets `next.json`.
   - For other proposals, keep any causal reasoning in `model.json` as an optional `proposal_answer` note. It stays outside the checked card. Leave numbers, readiness and action to the calculated fields. Reserve `change` and `next.json` for the recommended action.
   - Only when comparing alternatives, read [Compare proposals](references/reporting.md#compare-proposals). After finish, use `compare_options.py` and include its comparison and decisive measurement after the card.
   - `baseline.status`: `measured` only for a committed export or saved result the checker can replay (outside git, one last modified before the `1 read` stage started); a peak the user reports is `user-provided`, with their words as `source`; otherwise `documented`, `assumed` or `unknown`.
   - `type`: `concurrency` (pools, threads, workers: `per_request`, `hold_ms`), `throughput` (rate limits: `per_request` per unit of load), `cpu` (`limit` in vCPUs, `cpu_ms` CPU time per request, never wall time; one per process with a CPU limit), `memory` or `storage`.
   - `basis`: `measured`, or `assumed`/`theoretical` with a `ranges` low and high for each guessed input and a `verify_with` measurement. Take an unmeasured `cpu_ms` or `hold_ms` from "Assumed CPU and hold times" in [limits.md](references/limits.md) only when nothing in the repository measures it. A thread or worker holds for its whole request: add up every operation it runs, and each awaited external call at up to its effective timeout (the `outbound` lines of the scan; cite the call). How often a branch runs, such as `if (req.body.notify) await sendSms(...)`, is an assumed `per_request` with a range unless a cited measurement gives it.
   - `limit_basis`: `evidence` (the `limit` is the product of `limit_factors`, each a number in an evidence quote), `documented` (`source_url`, `checked`) or `assumed`. `evidence` entries are `{"cite": "path:line", "quote": "<verbatim text>"}`. Use a singular `label` of at most five plain words, such as “request worker capacity”.
   - Trace each checkout through release. Model worker class, threads, replicas and evidenced in-process callers in `checkout_pool`; use null for unknowns. For synchronous request slots, set `worker_dispatch` to null or a cited peak observation. A busy worker may be waiting downstream. Enumerate sibling pools by Postgres instance (`downstream`), count reserved slots once, and distinguish configured maxima from per-client sessions during the web peak. Measure per-worker occupancy and waiters for contention. Read [model-schema.md](references/model-schema.md) only when sizing pools or workers.
   - When requests hold a resource for very different times, give `endpoints` and leave `per_request` and `hold_ms` off the components they use: `"endpoints": [{"name": "GET /reports", "share": 0.3, "components": {"app db pool": {"hold_ms": 180}}}]` (`share` of `baseline.load`, total at most 1; `cpu_ms` for a cpu component).
   - For queued work, trace the enqueue condition, retries, task body, worker launch and effective concurrency. Separate request slots from task slots. Set endpoint `success_rate` and worker use `hold_ms` and `jobs_per_success`. Use `{"value":5,"basis":"assumed","range":{"low":2,"high":10}}` for unmeasured fan-out, or `basis: measured` with a saved observation as `source`.
   - A dominant route identifies where to look. A single producer can account for every job. Preserve a firm diagnosis even when the remedy is `measure first`. Compare removing work with adding slots and check downstream waits first. Keep the draft's queue balance and strict threshold. Name the unaffected resource in `proposal_answer`.
   - Only when source demonstrates removable work, add component `avoidable_work` with `endpoint`, `cite`, verbatim `quote` and `description` of the edit. Read [reporting.md](references/reporting.md) only for a measured comparison. A hypothetical speedup belongs in a separate scenario.
3. `python3 "<skill>/scripts/card_run.py" draft --repo <target> --out <out>`. This writes `<out>/capacity.json` and prints `decision.draft.json`. Rerun after any model edit.
4. **When the peak is null or components are empty, go directly to step 5.** For a scoped import, also go directly to step 5 after reviewing the draft. The generated card already contains the measurement and window. `finish` uses it as written. For other models, copy `<out>/decision.draft.json` to `<out>/decision.json` and fill its null fields; keep the rest, including the decision.
   - `change`: for a setting, `path` (path:line), `setting`, `old` and `new`; for code, its `path` and what the change does; for capacity, the resource. `check_first`: the measurement, where and over what window to read it, and the threshold that reverses the decision.
   - When `draft` requests a threshold, follow its JSON example and derive the value and units from the workload. Keep calculated thresholds and structured outcomes intact, including a null threshold for joint measurements. Fill missing `check_first.source` and `check_first.window`. Keep the entire rendered card within 150 words.
   - Keep the draft's `work` when present. For an exporter or dashboard, give `check_first.metric` the exact published name and configuration evidence. Name unverified flags and give a fallback that measures the same input.
   - For a source-backed code change without a measured comparison, leave the next limit unknown and omit `next.json`. For other concrete changes, write `<out>/next.json` with one step. Example `{"steps":[{"title":"add request workers","changes":{"request workers":{"limit":8}},"monthly_cost_delta":null,"cost_status":"unknown"}]}`. `finish` derives `next_limit` and flags a remaining shortfall. For `measure first`, keep `next_limit` unknown and skip `next.json`. Keep costs null unless supported by billing evidence.
5. `python3 "<skill>/scripts/card_run.py" finish --repo <target> --out <out>`. This renders `decision.md`, checks all evidence and prints the card on success. On failure, fix the reported fields together, rerun `draft` if the model changed, then run `finish` once more.

Reply in chat with the card exactly as `decision.md` holds it, then one line: the checker status (`pass`, or `fail` with the failure count) and an offer of the full report (live prices, an ordered plan with the cost of each step, the infrastructure coverage review). When the user asked about a specific proposal, explain its effect and reversal condition separately in one sentence consistent with the checked decision. Include the comparison only when requested.
