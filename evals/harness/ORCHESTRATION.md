# Multi-agent runs and benchmarks

Harness reference for delegated runs, cross-agent reviews and with/without benchmarks. The harness lives in `evals/harness/`, outside the skill package: `copy_skill`/`install` copy only `system-design-from-code/` into trials and workspaces, so no trial can read this file, the runner, or any expectation. Keep `system-design-from-code/` as the canonical package; stage/install the same content for each supported client rather than maintaining divergent instructions.

## Runner entry points

Use `python3 evals/harness/run_agents.py --help` from the repository root for actual options and capabilities. Commands are `preflight`, `run`, `benchmark`, `report`, `import`, and `install`; consult each command's `--help` before constructing arguments. Preflight describes capabilities; its success does not establish provider authentication, quota, or a completed model call. Manual imports remain labeled imports and do not prove CLI execution or enforced isolation.

`preflight` takes `--output`, an optional `--models` JSON file, `--agents`, `--live` and `--sandbox`. Without `--live` it makes no model call: it resolves CLIs and pinned models and proves skill isolation (Codex: `codex debug prompt-input` shows the baseline cannot see any copy of this skill and the treatment sees only the frozen workspace copy; OpenCode/Antigravity: no copy in their documented discovery directories). `--live` adds one tiny real call per adapter through the trial command path and keeps its raw stream, so authentication, quota and usage-event shape are known before a campaign.

`run` and `benchmark` accept `--repo`, `--output`, `--models`, and `--task` (prompt, price sources, optional fixture expectations). A single `run` selects `--agent codex|opencode|antigravity` or `--topology team`, a `--condition with_skill|without_skill`, and `--mode native|packet`. Packet mode is a separately labeled instruction-ablation experiment. `benchmark` adds `--agents`, `--no-team`, `--repeats`, `--seed`, `--max-calls`, `--max-seconds`, `--max-tokens`, `--call-timeout`, `--concurrency`, and `--resume <campaign>`; use the approved schedule in [EVALUATION.md](EVALUATION.md), not arbitrary expansion. `report --campaign` rebuilds reports. `import` accepts `--campaign`, `--task-id`, `--adapter`, `--raw`, and optional `--stderr` and `--exit-code`. `install` accepts `--workspace`, comma-separated `--agents`, and an explicit `--replace`. `inventory --repo ... --output ...` records source discovery; `read --repo ... --path ... --start ... --end ...` emits source/range evidence for a selected file. Use actual paths and numeric ranges, and retain the tool-returned evidence; invoking a reader without inspecting its returned contents is not proof of complete review.

Trials run read-only in disposable workspaces outside the checkout (`source/` snapshot, `inputs/` with the campaign's fetched price pages). Agents write seven artifacts to `out/` (or return them in one final JSON message); the runner collects them, recomputes `capacity.json` with the frozen skill calculator, derives verified infrastructure coverage from verbatim file content or read receipts in the agent's own tool outputs, and checks each price entry (`page_path`/`page_sha256`; legacy `capture_*` keys are still accepted) against the fetched page. Those `harness/` results, not agent claims, feed fixture scores, honesty checks and the reviewer. Each task file declares `measurements_available` and `spend_provided` for the expectation-free honesty checks; see [REPORTING.md](REPORTING.md).

Installation/staging checks supported discovery paths and displays content differences before replacing an existing installation. Preserve unrelated skills and global client configuration. Workspace staging is preferable for trials. Tool-specific metadata can differ; shared analysis behavior cannot.

## Roles and task packets

Assign bounded, independent work where useful:

| Role | Responsibility |
|---|---|
| OpenCode worker | Trace architecture/hot paths; fully read assigned infrastructure; propose sourced demand and limits. |
| Antigravity worker | Fully read assigned infrastructure; independently inspect constraints, batch/rate behavior, missing evidence, and remedies. |
| Codex integration | Reconcile the complete inventory, source/usage evidence and disagreements; execute the model; assemble all five stages. |
| Fresh Codex review | Check the five stages, source/coverage, project fit, arithmetic, costs, uncertainty, scope, and artifact completeness. Return `approve`, `revise`, or `insufficient_evidence`. |

Assign every infrastructure file, with targeted overlap on important constraints. Workers own separate output directories. Integration depends on terminal worker states; a missing worker leaves a partial team run. Codex closes ownership/read gaps and records disagreement resolutions rather than silently selecting a claim.

Each packet identifies task/parent/run IDs, role, source snapshot, scope and infrastructure ownership, allowed operations, output directory/contract, timeout, dependencies, and expected evidence. Each result identifies model/client, source locations, observations, assumptions, unknowns, unread files, checks actually run, artifacts, and terminal state. Retain full read receipts per the skill's `references/infra-review.md`. Worker narratives cannot supply authoritative telemetry or override scope.

## Isolation and completion

Freeze source identity and content, including permitted dirty/untracked source and exclusions. Give each trial its own snapshot and output directory outside the original checkout; record original status before/after. Never reset/clean the user's source. Reject escaping symlinks. Preserve other worktrees and historical runs.

Inspect effective settings, skills/instructions, hooks, MCP/tool connections, and discovery paths. Enforce allowed read/report/check operations with supported per-run controls. A prompt asking for isolation is not proof. Unsupported isolation blocks that topology or requires a separately labeled packet-only experiment; do not claim full-repository equivalence. Do not alter global configuration to make a test pass.

`--sandbox docker` (on `preflight` and `benchmark`) enforces confinement instead of only detecting escapes: each trial runs in a fresh container (`scale_agents/sandbox.py`, image from `evals/harness/sandbox/Dockerfile` plus a Linux agent CLI) that mounts only its workspace at `/trial` and the per-run agent configuration read-only; the skill is in the workspace only in the with-skill arm; the agent's home is an empty tmpfs holding its credential files, mounted read-only, and credential variables pass by name. The host home folder, `/tmp`, `/var/folders` and other trials are absent; the root file system is read-only. Preflight proves this from inside the container (`isolation=verified_by_container`) and blocks an image without the agent CLI. The stream checks for escapes and contamination still run, judged against the container's own paths.

Use bounded calls with explicit working directories and argument arrays. Capture raw output, stderr, start/end, timeout, exit and terminal events. Exit zero alone is insufficient: completion needs successful terminal evidence, essential tool operations, and validated artifacts. Detect auth/quota failures, missing completion, input waits, malformed streams, tool denials, and timeouts. Disable nested worker delegation where supported; unresolved child-inclusive usage makes totals incomplete.

Persist task transitions and retain failed evidence. Resuming must not duplicate completed tasks or overwrite results. A retry/repair has a new attempt ID and counts toward limits and usage. Respect configured deadlines, call/concurrency limits and token thresholds; delayed or absent telemetry cannot establish a hard token cap.

## Codex review and repair

Give a fresh reviewer artifacts plus the frozen acceptance criteria and source evidence. The reviewer checks source against claims and range receipts, all 1x/10x/100x breaches, units/limits, price freshness, step order/cost/headroom, rollback, preservation, and unknowns. Missing material evidence returns `insufficient_evidence`, not approval.

Record findings with locations and evidence. Codex may resolve findings and request one bounded repair/review pass when the run limits permit; the approved initial smoke schedule has no automatic repair. Preserve draft artifacts/scores and charge repairs separately. A report may be useful but partial/unreviewed when provider or review access fails. Never present a blocked worker/reviewer as a successful multi-agent result.

Use [REPORTING.md](REPORTING.md) for per-invocation ledger and total semantics; use [EVALUATION.md](EVALUATION.md) before comparing skill effects.
