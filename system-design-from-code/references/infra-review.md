# Complete infrastructure review

Use during Stage 1. The goal is complete source coverage within a declared boundary and a resolved effective environment, not a guess at live deployment from top-level filenames.

## Discover scope before reading

Record source snapshot identity, root, capture time, HEAD/dirty state when available, included paths and hashes, and exclusions. Include current first-party changes and source files when the task permits; do not silently substitute `git archive HEAD` for a dirty checkout. If `.codegraph/` exists, consult CodeGraph first, then reconcile against a filesystem/source manifest because an index can omit untracked, hidden, or recently changed definitions. Without an index, use normal inventory tools.

Inventory every first-party deployment root and environment, including hidden directories. Search beyond names such as `infra/`. Discover these only where present:

- Terraform/CDK/CloudFormation/Pulumi/Bicep and local modules/templates, provisioners, policies, and generated-first-party templates used as deployment inputs.
- Containers, Compose, Kubernetes/Helm/Kustomize, serverless/runtime/Firebase/Hosting configuration, ingress/CDN/network/storage resources, autoscaling, CPU/memory/concurrency/timeouts, and region/size selection.
- Build/deploy scripts and CI/CD workflows, environment overlays, variables/defaults, deployment arguments, runtime imports and overrides.
- Application-embedded infrastructure declarations/settings, database schemas/migrations/indexes/rules, jobs/queues, observability, retention, backups/recovery.

Read relevant manifests, entry points, and application paths so each resource maps to workload and state. A repository can contain alternatives, examples, tests, and obsolete deployment intent. Classify them; do not add mutually exclusive environments together.

Exclude credentials, secret-bearing state, dependency caches, generated third-party dependencies, previous reports, and unrelated data from task packets. Document the discovery boundary and exclusions. First-party infrastructure code cannot be silently excluded because it is inconvenient or large. Treat symlinks as boundaries; do not follow a link outside the authorized source scope.

## Read every in-scope definition and close references

Read all discovered first-party infrastructure files fully, not only matching lines. Follow local imports/modules, templates, shell commands, application imports, env-file references, variable resolution, overlays, and deploy-time arguments. Resolve effective values and precedence with source evidence. A variable's default does not establish its deployed override.

Track remote modules, submodules, external templates, and resources outside the checkout separately with pinned version/digest where available. Read their actual definitions when accessible within scope. A module name does not prove which resources it creates. Inaccessible source, unknown active environment, or missing material configuration remains a gap.

Maintain two independent records:

1. **Inventory/interpretation:** what exists, classification/environment, resources/dependencies, resolved values, and unresolved inputs.
2. **Read receipts:** retained tool evidence identifying content hash, returned line/byte ranges, truncation status, reader/task identity, and evidence reference. Split/paginate large files. Verify that the union of nontruncated delivered ranges covers the file. A command exit code, file-open event, agent-written `fully_read`, or hash alone is not evidence its contents were delivered to the reader.

CodeGraph symbol excerpts cover their returned ranges only. A truncated tool preview is a partial read even when the underlying command read the whole file. Reconcile assigned files and receipt coverage after workers finish; close unowned/unread files before claiming completeness.

## infra-coverage.json

Record a version, snapshot ID, declared scope/environments, discovery method/boundary, and overall status. Each file entry contains:

- Snapshot-relative path and content hash; classification (`deployed-intent`, `alternative-environment`, `example/test`, or `unresolved`) and environment.
- Whole-file versus partial read status, file extent, covered ranges, retained tool/evidence references, and truncation gaps.
- Resources, dependency/reference targets, effective configuration sources/precedence, unresolved inputs, and owner when delegated.

Track external references and exclusions separately; link each material gap to the affected limit, recommendation, or price. Recheck manifest/hash identities at integration so a replaced file or changed snapshot does not inherit old receipts.

## Coverage verdict

| Status | Meaning |
|---|---|
| `complete` | All discovered in-scope first-party infrastructure is fully read with receipts, and material referenced definitions and configuration inputs are resolved. This proves source review, not deployed state. |
| `partial` | Any material unread/truncated file, missing receipt, external definition, active-environment ambiguity, unknown override, or unresolved configuration remains. Name each gap and its effect. |
| `absent` | No infrastructure definitions found within the recorded discovery boundary. State inferred hosting assumptions and what external evidence is needed. |

When deployment observation is available, record it independently and compare with configured intent. Without it, state that drift is unverified. Complete source coverage cannot establish that a deployment script ran.

## Recommend from the actual constraint

Every recommendation cites the current resource/configuration and application path, explains the constraint, names the smallest viable change, and calculates capacity and costs with source/uncertainty. Assess relevant interactions: replicas multiplied by per-process pools; autoscaling versus quotas; producer/consumer rates; batch duration versus schedule overlap; state/recovery; retention and egress growth.

Prefer justified configuration, query/index, batching, pagination, caching, or retention fixes. Propose a new service or redesign only when requirements justify its cost and operational burden; explain why cheaper options fail. Separate immediate correctness/availability issues, scale-triggered steps, and optional improvements. A 100x scenario alone does not justify another cloud, microservices, or Kubernetes.
