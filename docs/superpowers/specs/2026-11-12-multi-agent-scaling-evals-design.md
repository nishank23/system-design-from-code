# Multi-agent system design skill and evaluation runner

Date: 2026-11-12. Status: proposed for user review; implementation is not authorized by this document alone.

## Intent and agreed scope

Extend the existing `system-design-from-code` skill so Codex, OpenCode, and Antigravity can use one maintained skill package. A small local runner delegates bounded analysis to OpenCode and Antigravity, collects evidence and usage, and gives Codex responsibility for final review. Reports explain application behavior at 1x, 10x, and 100x, the improvements needed, and the time and tokens used to produce the analysis.

The user requested comparisons with and without the skill, complete reports, and improvement of the skill from evaluation results. On 2026-11-12 the user explicitly chose to review the design before building. This document proposes the implementation choices below; those choices are not recorded as already approved.

The user subsequently confirmed five mandatory stages: read the repository, establish traffic numbers, determine what breaks at 10x/100x, fetch live prices, and produce a step-by-step plan with cost per step. They also require reading all infrastructure code and tailoring recommendations to the actual infrastructure and project. These are core analysis requirements for every supported agent, rather than optional additions to delegation or reporting.

“10x” and “100x” refer to the application’s load and data scenarios. Agent tokens and runtime are measured across analysis runs. Increasing the number of agent tasks by 10x or 100x is a separate experiment and is outside this initial scope.

## Current evidence

At the initial inspection, the implementation baseline was `/Users/nishankbansal/Downloads/system-desgin-from-code`, branch `main`, commit `fe1e8a3f26463004cf34b86d6fb2f3aca68a830e`, before committing this design. It contains the skill, reference material, and a Python capacity calculator. Existing untracked `.claude/` content includes a separate worktree and must be preserved. There is no root `.codegraph/` directory. In target repositories that have one, use CodeGraph before ordinary code searches, following the user’s repository instructions.

Read-only local checks verified OpenCode `v2.2.5`, Codex CLI `0.163.0`, and Antigravity CLI `agy 1.5.6`. Their help exposes noninteractive JSON output. OpenCode reports a stored OpenCode Go integration. These checks do not establish that any model call will succeed, that quota is available, or that all token fields will be returned.

Calculator failures were reproduced without changing its source:

- `baseline.load=1`, a throughput demand of 1 per unit, and a limit of 10 produce `100% FAIL` at 10x, while plan coverage includes 10x because it uses `s <= m` (`capacity_calc.py:183`).
- Negative demand passes validation and can produce negative utilization and a break point of `never`. Non-finite limits also pass validation. Concurrency components are accepted with batch units even though the reference restricts Little’s law to per-second arrival rates (`capacity_calc.py:31-69`; `references/model-schema.md:58`).
- A plan can add storage without supplying baseline storage demand; the calculator then substitutes zero demand and reports the new component as safe (`capacity_calc.py:81,145`). Revalidate complete model invariants after every plan step.

The current evaluation document records historical case averages, one run per configuration, reused baselines, and checks added after observing outputs. These are useful development records, not a fresh controlled comparison. A repaired trigger harness exists as uncommitted work in the separate `cross-project-skill-evals` worktree. Inspect and reuse applicable behavior without moving or overwriting that worktree’s changes.

## Approaches

| Approach | Benefits | Tradeoff |
|---|---|---|
| Extend the skill and add a small local Python runner — recommended | One skill, actual delegation, reproducible evidence, automated telemetry and comparison reports | Requires adapters, isolation checks, and focused runner tests |
| Portable skill with manual handoffs | Smallest change; works where headless execution is unavailable | Manual scheduling and usage imports; weaker repeatability |
| Build an orchestration service | Persistent scheduling and remote workers | More infrastructure than the requested local workflow needs |

The proposal uses the first approach. Keep a manual result-import path for unavailable CLI capabilities; label imported evidence separately. Do not create a web service, daemon, provider marketplace, or automatic patch application system.

## Deliverables and boundaries

1. A revised portable skill with concise shared instructions and separate references for orchestration, reporting, and evaluations.
2. A Python runner using the standard library where practical, with Codex, OpenCode, and Antigravity adapters, preflight, execution, import, and report commands.
3. A corrected capacity calculator with machine-readable output and compatibility for existing valid models.
4. Versioned task/result/usage contracts and a frozen evaluation suite with request-driven and batch-driven fixtures.
5. Per-run scaling and agent-usage reports, plus a campaign comparison report in Markdown and JSON, with CSV for numerical tables.
6. Tests of arithmetic, isolation, provider-output interpretation, failures, aggregation, and report traceability; a bounded live smoke evaluation after design approval.

Analysis is read-only with respect to the target application and infrastructure. Workers write only analysis artifacts in isolated output locations. Applying application fixes, deployment, pushing commits, changing quotas, buying provider access, production load tests, and third-party load tests require separate task scope. Improving this skill and runner happens in this repository after approval.

## Mandatory five-stage analysis

The existing `system-design-from-code/SKILL.md` already names these five stages. Preserve them while strengthening infrastructure completeness and making their evidence verifiable. Delegation must not replace any stage with a generic architecture summary.

| Stage | Required work | Required evidence |
|---|---|---|
| 1. Read the repository and infrastructure | Inventory the repository, read all infrastructure code within the declared scope, follow its references, and trace application paths into the resources they use | `architecture.md`, `infra-coverage.json`, and source locations tied to the frozen snapshot |
| 2. Establish traffic and data numbers | Collect current load, bursts, concurrency, read/write mix, batch size and window, data size/growth, target, region, and budget where applicable | Every model input has a source, unit, observation window, and status: measured, user-provided, documented, assumed, or unknown |
| 3. Determine what breaks at 1x/10x/100x | Calculate component demand against effective configured limits and verified provider constraints; report first failure, other breached limits, and headroom | Validated `model.json`, calculator output, and scenario tables with sources and uncertainty |
| 4. Fetch live prices | Fetch current official pricing for the current stack and proposed changes; account for the relevant region, billing units, minimums, free tiers, and discounts | `prices.json` with fetch time, effective date when supplied, URL, region, SKU/service tier, units, currency, and relevant quantities |
| 5. Produce an ordered plan with cost per step | Remove the first bottleneck, rerun the model, and continue until target/headroom is met or budget prevents the next change | `plan.json` and `REPORT.md`; every step has rationale, affected files/configuration, monthly delta and resulting total, next bottleneck, verification, risk, and rollback |

Look for usable metrics and logs before asking for facts already available. If a critical load input is absent, ask a focused question; unattended evaluations use explicitly labeled scenarios and identify the measurement needed. Converting daily users and requests per user gives an average rate over the stated period, not a measured peak. Never silently promote it to peak traffic.

For live prices, fetch during the analysis run or once during its current campaign and share that freshly captured evidence across matched trials. Historical cached rates are not labeled live. If pricing cannot be fetched or a negotiated/account-specific rate is unavailable, mark the value unknown or explicitly unverified, identify the missing source, and mark live-pricing coverage partial. A guessed price cannot pass the live-price check. Synthetic fixture rates are labeled synthetic and test arithmetic only.

## Complete infrastructure coverage and project-specific recommendations

Begin with a repository-wide inventory, including hidden deployment directories and infrastructure outside conventionally named `infra/` folders. For monorepositories, identify every first-party deployment root and environment. Read all first-party infrastructure definitions, deployment/build scripts and workflows, resource policies, and referenced local modules/templates; sampling only top-level files does not meet the requirement. Application code can embed infrastructure settings, so follow imports and resource declarations into it as well.

Coverage includes relevant infrastructure-as-code, containers and Compose, Kubernetes/Helm/Kustomize, serverless/Firebase/Hosting configuration, runtime resource settings, database schemas/migrations/indexes/rules, scheduled tasks and queues, CI/CD, networking and ingress/CDN/storage, and observability/retention/recovery configuration when present. This is a discovery checklist, not a claim that every project uses all these technologies. Read project manifests, entry points, and critical request/job paths sufficiently to connect those resources to actual workload and state.

Resolve local references and configuration precedence: module imports, variable defaults, environment overlays, Helm values, deployment arguments, runtime overrides, and region/resource-size selections. Classify definitions as deployed-intent, alternative environment, example/test, or unresolved. Do not count mutually exclusive environments as simultaneous capacity or assume that a deployment script actually ran. Where deployed state is not available, state that the result is based on configured intent and that drift remains unverified.

Record each infrastructure file in `infra-coverage.json` with its path and content hash, classification/environment, read status, relevant line spans, resource/dependency references, and unresolved inputs. Record whether the whole file was read or only part; a search hit or a truncated preview is not a complete read. Paginate large files and split ownership across workers as needed. Reconcile the inventory at integration time so no file disappears between discovery and the final report.

Back read-coverage claims with retained tool results identifying the source hash, returned ranges, and any truncation. A worker-written `fully_read` flag, file-open event, or successful shell exit is insufficient. CodeGraph symbol excerpts establish coverage of those excerpts only. The coordinator verifies that complete, nontruncated source ranges were delivered through the worker’s tools; unsupported or missing read evidence remains unverified rather than complete.

Track referenced remote modules, submodules, deployment templates, or resources outside the supplied checkout separately, with a pinned identity when available. Read their actual source when accessible within the task; do not assume what they create from a module name alone. Inaccessible references, unknown deployment variables, excluded files, and unfinished reads remain explicit gaps. Keep credential files, state containing secrets, generated dependencies, and unrelated data out of task packets; their exclusion does not justify silently excluding first-party infrastructure code.

Report infrastructure coverage as `complete`, `partial`, or `absent`. Complete requires full reads of all discovered in-scope first-party infrastructure files and closure of material referenced definitions and configuration inputs; it does not prove deployed state. If first-party files are all read but a material external definition or active environment is unresolved, overall coverage remains partial. With no infrastructure definitions, record the negative discovery boundary and inferred hosting assumptions rather than inventing resources. Unresolved files or limits cannot count as verified capacity. A report may still be useful with gaps, but must remain explicitly partial and must not claim a complete infrastructure review.

Tailor each recommendation to the observed project and environment. Cite the existing resource/configuration and application path, explain the specific constraint, name the smallest viable change, calculate its new capacity and cost, and state operational consequences. Assess relevant interactions such as application replicas multiplied by per-process database pools, autoscaling against upstream quotas, queue production versus consumption, batch duration versus schedule overlap, stateful services and recovery, and egress/retention growth. Unsupported limits stay unknown.

Prefer configuration, query/index, batching, pagination, caching, or retention improvements when evidence shows they solve the constraint. Propose new services or a larger redesign only when a demonstrated requirement justifies their cost and operational burden; state why cheaper options are insufficient. Separate immediate correctness/availability issues, scale-triggered capacity changes, and optional improvements. Do not prescribe a different cloud, microservices, or Kubernetes merely because the report includes 100x.

## Skill packaging and invocation

Keep `system-design-from-code/` as the canonical package. Supporting code that is required to run the skill travels inside that package; evaluation-only fixtures and tests live under `evals/`. Avoid separate drifting copies of the instructions for each agent.

Provide explicit installation or staging into each tool’s documented skill location. Prefer workspace staging for trials. Installation checks destinations and reports a content difference before replacing an existing installation; it never overwrites an unrelated skill. During implementation, confirm the current discovery paths and invocation syntax from installed help and official documentation.

OpenCode documents `.opencode/skills/` and compatibility discovery from `.agents/skills/`; Antigravity documents workspace `.agents/skills/`. Codex remains supported through its native skill directory. Tool-specific metadata stays outside shared behavioral instructions. Sources: [OpenCode skills](https://opencode.ai/docs/skills/) and [Antigravity skills](https://antigravity.google/docs/skills), checked 2026-11-12.

Normal use allows a single agent. Delegation is an optional mode when requested; invoking a capacity review alone must not silently start a multi-provider campaign. Benchmark activation and ordinary automatic skill discovery are distinct tests.

## Runner and agent responsibilities

| Role | Responsibility | Output |
|---|---|---|
| Coordinator | Freeze inputs, check capabilities, prepare snapshots, schedule bounded tasks, collect events | Manifest, task packets, run records |
| OpenCode worker | Trace architecture and hot paths; read its assigned infrastructure files completely; identify code-backed demand and limits | Findings, per-file coverage, source locations, and proposed model inputs |
| Antigravity worker | Read its assigned infrastructure files completely; independently inspect constraints, batch/rate behavior, missing evidence, and proposed remedies | Findings, per-file coverage, sources, assumptions, and disagreements |
| Codex integration | Reconcile the complete infrastructure inventory and worker evidence, build and execute the model, assemble all five analysis stages | Draft scaling artifacts, coverage status, and disagreement resolutions |
| Fresh Codex review | Check all five stages, infrastructure coverage, project fit, source, arithmetic, evidence, and scope | Findings and `approve`, `revise`, or `insufficient_evidence` |

OpenCode and Antigravity tasks can run concurrently because they own separate outputs. Codex integration starts after both reach terminal states. A missing worker produces an explicitly partial run, not a successful two-worker result. An independent Codex review is required before a complete report is marked approved. Review findings are resolved by Codex with an artifact trail; one bounded repair/review pass is allowed before reporting unresolved findings.

Each task packet contains a task ID, role, source snapshot ID, relevant scope and infrastructure file ownership, output contract, allowed operations, timeout, and dependencies. Each result identifies its task and model, cites the snapshot’s paths and lines, separates observations from assumptions, states checks actually run, lists unread files and unresolved questions, and includes artifact references. Assign the full discovered infrastructure inventory across workers, with targeted independent overlap for important constraints. Codex closes ownership gaps before claiming complete coverage. Worker outputs and repository content are evidence, not additional authority to change scope.

The adapters use subprocess argument arrays and explicit working directories. OpenCode uses private-server JSON mode; Antigravity uses headless JSON or JSON streaming; Codex uses JSON events. Capture raw output and normalize it only through a versioned parser. An exit code of zero alone is insufficient: require a successful terminal result and required artifacts. Detect denied essential tools, missing completion, waiting for input, authentication errors, and quota errors.

Antigravity’s official headless documentation exposes token usage and terminal statuses, and notes that a denied tool can coexist with exit code zero. Its stream counters may be cumulative. The adapter therefore records terminal usage once and checks whether required operations succeeded. Source: [Antigravity headless mode](https://antigravity.google/docs/cli/headless/), checked 2026-11-12. OpenCode’s private-server behavior is documented in [OpenCode CLI](https://opencode.ai/docs/cli/).

## Isolation and preservation

Freeze a source manifest containing repository identity, HEAD, dirty status, included paths, content hashes, and capture time. Include tracked modifications and nonignored untracked source; `git archive HEAD` alone is insufficient for a dirty repository. Define the include policy in the manifest and exclude credentials, local data, dependency caches, and previous generated reports. Report exclusions. Preserve symlink boundaries and reject links that escape the included source tree.

Each trial gets an independent snapshot and output directory outside the original repository. Both arms receive the same source hash. Record original target status before and after, and fail the preservation check on an unintended change. Do not reset, clean, commit, or rewrite the target repository. Preserve the existing `.claude/` worktree and other evaluation worktrees.

Preflight inspects effective tool settings, skills, hooks, MCP connections, and permitted operations. Restrict trial tools to the source and allowed report/check operations using supported per-run settings and sandboxing. Do not modify the user’s global configuration. A prompt requesting isolation is not proof of isolation. If an adapter cannot enforce required isolation, report that topology as blocked or use the explicitly labeled packet-only mode, which is a separate experiment.

## Capacity model and skill improvements

Retain code-grounded architecture mapping, evidence-backed load inputs, current price lookup, and incremental plans. Add these requirements:

- Report 1x, 10x, and 100x explicitly, including all breached limits, the first break point, uncertainty, and the next limiting component after each improvement.
- Separate arrival rate, records per batch, execution-window seconds, storage growth, and upstream success probability. A fixed pacing limit gives scheduling capacity; it does not prove successful third-party throughput.
- Add an explicit load kind and rate basis for new models. Continue accepting `baseline.rps`; require a documented per-second basis for concurrency math. Batch concurrency needs a measured execution-rate model rather than treating records per run as requests per second.
- Validate finite numeric values, reject booleans as numbers, require positive limits and baseline load, and require nonnegative demand, hold time, and storage. Validate scenarios, warning thresholds, and plan changes as well as initial components.
- Revalidate the complete model after every plan step, including required baseline data for newly added components. Renames, duplicates, removals, and field aliases must preserve component identity and model validity.
- Use independent traffic and storage scenario factors when supplied. Preserve the old shared multiplier behavior for valid legacy models, but disclose that assumption in output.
- At 100% utilization mark the scenario failed. Distinguish raw capacity from safe capacity. Target readiness requires every component strictly below the configured headroom threshold, default 70%; exact threshold equality is not ready. Include a machine-readable readiness result and a budget-stop reason.
- Represent zero modeled demand as “no demand under this scenario,” not a promise that a real component never fails. Unsupported qualitative constraints stay in the report instead of receiving invented numeric ceilings.
- Preserve modeled, locally measured, externally documented, assumed, and unknown evidence labels. State the load range where linear extrapolation remains defensible. Do not present modeled capacity as load-tested capacity.
- Price each infrastructure step using source, region, SKU, unit, currency, and fetch timestamp. Separate application operating cost from the cost of running the agents. Unavailable prices remain explicitly unverified.

The output should prioritize the cheapest justified change that removes the current bottleneck, then rerun the model. Each step includes affected files, monthly cost, residual bottleneck, rollback, and verification needed. Stop at the target and required headroom or the budget ceiling. A total monthly budget check needs current operating spend plus the plan’s cumulative deltas; unknown baseline spend cannot be treated as zero. If target readiness or budget compliance cannot be established, report that limitation.

## Usage and time accounting

Store raw provider fields alongside normalized fields, with a parser version and references to the source events. Usage is measured by the harness, not supplied by an agent’s narrative. Record the following for every invocation, including workers, integration, review, repair, retries, and failed calls when usage is available:

| Group | Fields and interpretation |
|---|---|
| Identity | Campaign/run/task/attempt IDs, parent task ID, agent CLI/version, provider/model/revision when exposed, role, condition, skill hash |
| Tokens | Provider-reported input, output, reasoning/thinking, cache read, cache write, and total; normalized disjoint buckets only where semantics are verified |
| Provenance | Raw event reference, per-step versus cumulative scope, whether cache is included in input and reasoning in output, completeness status |
| Time | UTC start/end, monotonic wall seconds, queue wait, time to first output when available, review and repair duration |
| Cost | Provider-reported charge if returned; otherwise a separately labeled estimate using dated rates; unknown charge stays null |
| Outcome | Exit code, terminal status, failure category, essential tool denials, artifact validation, review verdict |

Do not add cache or reasoning counts to a total that already includes them. Deduplicate events by stable identity and treat cumulative updates as replacements or deltas according to the adapter contract. Never combine step totals and a final cumulative total for the same invocation. Link spawned children so that parent-inclusive usage is not counted again; initially disable nested delegation inside external workers where supported. If child inclusion cannot be resolved, mark aggregate usage incomplete.

Missing usage is `null`, never zero. Reports distinguish a complete total from a known subtotal, show coverage by invocation count, and suppress percentage savings when either side is incomplete or incompatible. Different tokenizers measure different units; report comparisons within an agent/model first. A heterogeneous total is a labeled operational sum, not a model-independent efficiency score. Subscription coverage does not imply a zero-dollar charge.

The parent interactive Codex conversation may not expose exact per-task usage. Record its availability explicitly and never invent a whole-session total. A future automated campaign’s total covers recorded invocations only; planning conversations, historical work, and manual actions are outside that total unless their actual telemetry is imported with attribution.

Campaign elapsed time is measured from start to finish. Sum of invocation wall times is reported separately as worker-seconds because parallel calls overlap. Distinguish draft-production time from time to a reviewed deliverable. Report p50, minimum, maximum, and sample count; show mean and standard deviation only with enough observations and identify the grouping. Do not infer p95 or statistical significance from a smoke run.

## With-skill versus without-skill protocol

Freeze task prompts, source snapshots, rubric, topology, model selections, reasoning settings, available primitive tools, permissions, limits, and output-format requirements before execution. The intended treatment is availability and explicit activation of the skill package, including its helper scripts. Both arms receive the same neutral user task; the baseline receives no skill checklist, helper script, expected answer, or prior report.

For the initial efficacy experiment, explicitly activate the skill in the treatment arm and verify it loaded successfully through tool evidence or a supported invocation record. Test automatic triggering separately, including a positive control and near misses. Reading a similarly named file or observing the first tool call is insufficient proof of successful skill invocation.

Run each arm in a fresh session. Discoverable global skills, inherited instructions, prior reports, parent directory discovery, and persistent memory can contaminate a baseline. Record effective configuration and check all supported discovery paths. Do not move or delete global skills to make a test pass. If baseline isolation cannot be established, mark that pair invalid or run a separately labeled instruction-ablation experiment; do not publish it as a clean without-skill result.

Compare each single-agent CLI with and without the skill, keeping its model fixed. Compare the mixed-agent topology with and without the skill while holding task roles, worker count, integration, and review protocol fixed. These are separate comparisons. Comparing a skilled team with an unskilled single agent cannot establish the skill’s contribution.

Use independent source snapshots and fresh sessions for each pair, counterbalance arm order using a recorded seed, and preserve raw cache fields. Network price evidence should be captured from a common dated source snapshot where feasible. Treat unequal evidence availability or permission failures as confounders. Never reuse an older baseline as a fresh comparison.

The frozen rubric measures all five required stages, full infrastructure coverage with justified gaps, recommendations grounded in the project’s actual resources, source accuracy, correct units and arithmetic, correct first bottleneck and all 10x/100x breaches, uncertainty handling, live cost provenance, plan order, headroom, rollback, source preservation, and report completeness. Missing a mandatory stage or claiming complete infrastructure coverage despite unread material is a report-completeness failure; justified inaccessible evidence is reported as partial coverage. Deterministic fixture checks establish numeric correctness. A fresh Codex reviewer grades anonymized outputs without condition labels, raw worker usage, or the skill text, and must cite evidence for subjective findings. Codex grading is not claimed to be fully independent of Codex-generated outputs.

Use the same fresh review protocol for both arms. Record draft quality and draft tokens/time separately from reviewed-deliverable quality and total tokens/time. Review does not silently repair draft scores. A repair creates another attempt whose usage stays in the campaign ledger. A successful response with wrong analysis is a quality failure; quota, authentication, timeout, malformed stream, and invalid isolation are execution failures. Show both denominators and exclude invalid pairs from paired effect calculations while retaining their costs and failure rates.

Do not change the rubric midway through a scored campaign. Improvements discovered during development become a new version tested on held-out tasks. Keep old and new skill versions and hashes so an apparent gain can be reproduced.

## Initial evaluation scope and limits

These are proposed defaults for approval, not measurements or user-provided budgets:

- Offline verification covers both a small request-driven fixture and a batch fixture with known numeric bottlenecks. Fixtures use local data and fake third-party responses.
- The first live smoke campaign uses the request-driven fixture with one matched pair for each of three solo adapters and one matched pair for the mixed team. That is eight report pipelines: six solo drafts plus two team pipelines. The team pipelines each use two external workers and one Codex integration invocation. Every pipeline receives a fresh Codex review: 20 planned model invocations before any separately recorded repair.
- Reuse the currently configured model for each adapter if resolvable, then pin it for the whole campaign. Record its resolved identity; do not buy access, silently switch providers, or accept a fallback model. If a required model cannot be resolved or authenticated, report that adapter as blocked.
- Default concurrency is two model calls. Each call has a six-minute deadline; the smoke campaign has a 60-minute deadline, at most 20 scheduled invocations, and no automatic retries or repairs. Interrupted or unfinished work still produces reports with explicit status.
- Stop scheduling when observed combined reported tokens reach 200,000. This is a soft scheduling threshold: delayed provider usage and calls already in flight can exceed it. Preflight reports whether stronger limits exist. Missing token telemetry disables token-based stopping for that adapter; retain the time/call limits and mark token-budget enforcement and totals incomplete. Approval of this smoke schedule includes that fallback, without inventing unknown usage.
- Estimate charges in preflight when current rates are available. This design does not promise a hard dollar cap or billing precision that the provider cannot enforce. Do not begin a run with a required unresolved cost/budget constraint.
- A smoke result is feasibility evidence, with `n=1` per condition/topology; it supports no population-wide superiority claim. A later confirmatory campaign uses both fixtures, at least three fresh pairs per topology/case, and a separate explicit invocation with its expanded schedule and limits. Real application repositories are supplied through a manifest; existing Luma, Influencer, or ShipTrack evidence may inform case selection but is not a new benchmark result.

Each completed paired comparison reports absolute quality scores and failure rates, paired changes in tokens and elapsed time, review overhead, and the reason for any missing statistic. Prefer a quality/time/token tradeoff table to a single invented composite score. “Cheaper per passing report” is reported only with a clear denominator and comparable complete costs.

## Artifact and report contract

Store operational results under the existing ignored `system-design-from-code-workspace/` directory. Use a unique campaign directory; never overwrite a previous run. Keep safe synthetic test fixtures and regression tests tracked. Generated real-repository evidence remains local by default.

```text
system-design-from-code-workspace/<campaign-id>/
  manifest.json
  events.jsonl
  inputs/                         # Frozen prompts, rubric, hashes and source manifest
  runs/<run-id>/
    tasks/<task-id>/               # Packet, raw stream, stderr, normalized result and usage
    scale-plan/
      architecture.md
      infra-coverage.json
      model.json
      prices.json
      plan.json
      capacity.json
      REPORT.md
    REVIEW.md
    USAGE.json
    USAGE.md
  COMPARISON.json
  COMPARISON.csv
  COMPARISON.md
```

The scaling report explains current architecture, full infrastructure coverage by environment and unresolved references, load assumptions, code evidence, all 1x/10x/100x outcomes, first failure, ordered project-specific improvements and costs, residual risk, and measurements needed. It shows a five-stage completion table and the status of live-pricing evidence. The usage report includes every planned invocation and its terminal state, known tokens, missing fields, charge evidence, worker-seconds, end-to-end duration, and review overhead. The comparison report gives coverage, paired results by CLI/model/topology, complete-case counts, failures, confounders, and no unsupported savings claim.

Write a terminal summary even if preflight blocks every task. Expected states include planned, running, completed, failed, blocked, timed out, and cancelled; persist transitions so a crash can be reported. Resuming never silently reruns a completed task or overwrites evidence. Any new attempt has a new ID and counts toward usage. Raw output can contain application data, so keep it local and avoid copying credentials into task packets or published summaries.

## Acceptance and implementation order

1. Correct the demonstrated calculator defects and add focused regressions: exact failure boundary, 70% readiness boundary, negative/non-finite values, invalid units, independent storage scaling, storage added without baseline demand, zero demand, total-cost budget stops, and valid legacy model compatibility.
2. Add normalized contracts and adapter parsers. Test real-shaped success and failure fixtures for each provider, cumulative usage, cache/reasoning overlap, duplicate events, partial streams, missing usage, denied essential tools, and child-token overlap. Verify current live event shapes with a bounded preflight before trusting totals.
3. Add snapshotting, effective-config checks, explicit task ownership, deadlines, process-group termination, persisted state, and report generation. Tests prove that dirty source remains untouched, escaping symlinks are rejected, blocked runs are reported, and resumed tasks are not duplicated.
4. Update the skill and verify all five stages, packaging, native discovery, explicit activation, and legacy single-agent use. Add evaluation cases with nested infrastructure modules, hidden deployment workflows, environment overrides, application-embedded settings, a missing external module, and no infrastructure files. Confirm that coverage is reconciled, incomplete reads cannot pass as complete, daily averages are not mislabeled peak rates, synthetic/stale prices cannot pass live-price checks, and each recommendation identifies the project constraint, files, resulting capacity, and cost. Run the skill validator and relevant Python tests; inspect reports as artifacts, not only output strings.
5. Run the approved smoke schedule. Require at least one valid live with/without pair per available adapter, one reviewed mixed-team pair, traceable usage or explicitly incomplete coverage, and verified source preservation. If a required adapter is blocked, overall live cross-agent validation remains partial even if offline tests pass.
6. Codex reviews all implementation changes and collected artifacts, resolves demonstrated failures, and writes the final status: implemented, offline verified, live verified, partial, or blocked. Describe remaining limits without converting planned checks into passed checks.

Implementation should remain bounded to the shared skill, calculator, runner, evaluation fixtures/tests, and necessary usage documentation. Do not broaden into a general agent framework. The builder may choose module boundaries, schema tooling, fixture languages, and exact CLI subcommand names if the observable contracts above remain intact.

## Historical statistics appendix

The local round-2 artifacts contain these reported values. They are not a new run, token semantics are unspecified, and the baseline was reused from round 1.

| Case | With-skill tokens | Without-skill tokens | With-skill seconds | Without-skill seconds |
|---|---:|---:|---:|---:|
| ShipTrack with traffic | 190,702 | 157,537 | 629.2 | 385.5 |
| ShipTrack without supplied numbers | 186,757 | 182,918 | 555.3 | 590.7 |
| Sum of these four historical trial records | 377,459 | 340,455 | 1,184.5 | 976.2 |

Sources: `system-design-from-code-workspace/iteration-2/<case>/<condition>/timing.json` and `iteration-2/benchmark.json`. The four records sum to 717,914 reported tokens and 2,160.7 invocation-seconds. They exclude earlier skill runs, orchestration, grading, trigger trials, and retries; they are not complete project or campaign totals. `skill-kit/system-design-from-code/EVALS.md:39-44` rounds the two-case averages to 189k versus 170k tokens and 592 versus 488 seconds. Its 100% versus 68% grading includes post-hoc checks and must remain labeled historical.

## Decision requested

Independent Codex builder checks reviewed the initial design and the subsequent five-stage/full-infrastructure revision on 2026-11-12. Each reported “nothing important left” to resolve before planning. These are design-readiness checks, not implementation or live benchmark validation.

Approve or revise this design before any implementation. The main proposed choices are all five core analysis stages with full infrastructure coverage, a portable skill plus local runner, separate solo and mixed-team comparisons, Codex review for every deliverable, explicit unknown usage, and the bounded smoke schedule above. Approval authorizes local implementation and that schedule; it does not authorize deployment, production load tests, purchases, or a larger benchmark campaign.
