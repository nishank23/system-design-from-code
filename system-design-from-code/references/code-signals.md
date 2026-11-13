# Code signals that determine capacity

Read during Stage 1 after discovering infrastructure with [infra-review.md](infra-review.md). If `.codegraph/` exists, reach for CodeGraph before source searches. Record actual source ranges and effective configuration, not a default remembered from another framework version. A symbol excerpt is not a full-file read receipt.

For each critical request or job, trace entry point, authentication, work/data access, external calls, state changes, and completion/retry. Relate the path to its deployed-intent environment. Reading filenames or a dependency manifest alone does not establish behavior.

## Database connections and query work

- Find pool/overflow settings, client creation, connection lifetime, processes and replicas. Examples of search terms: `pool_size`, `max_overflow`, `connectionLimit`, `maximumPoolSize`, `SetMaxOpenConns`, Prisma connection parameters, and driver `Pool` configuration. Follow imports and environment overrides before selecting effective values.
- Maximum potential connections depend on pools per process, processes per instance, instance caps, auxiliary jobs, and any proxy. Compare the same environment with database limits and reserved/admin headroom. A proxy does not eliminate long transactions or expensive queries.
- Measure or label connection hold time. HTTP calls within a transaction and long transactions extend it. Multiplying arrival rate by hold seconds predicts average occupancy, not a latency guarantee.
- Inspect loops issuing ORM calls, relation loading, missing pagination, full scans, and predicates/sorts/joins against schemas, migrations, and indexes. Query-plan or measurement evidence is needed to claim observed slowness; an N+1 pattern is source evidence of additional calls.

## Request work and concurrency

- Follow worker/thread/process counts, instance bounds, per-instance concurrency, CPU/memory limits, timeouts, ingress limits, and autoscaler configuration into their effective environment.
- CPU-heavy synchronous handlers, blocking I/O, bounded worker pools, request-body limits, and long-lived requests can constrain throughput differently. Use the actual worker/runtime implementation; do not assume every worker handles one request or every asynchronous call releases a scarce resource.
- Count weighted outbound HTTP calls per unit, latency/timeout/retries/backoff, provider quotas, and idempotency. A third-party success rate is distinct from a configured request pacing rate.
- For LLM paths, inspect model selection, token budgets, concurrency, requests/tokens per minute, output limits, caching, and pricing. State which quota is documented versus account-verified.

## State and horizontal scaling

- Locate server-side sessions, in-process caches, locks/rate limiters, local filesystem writes, WebSocket membership, scheduler leaders, and connection-local state.
- Determine whether more replicas preserve correctness and whether persistence survives replacement. Cookie-based sessions and shared storage differ from per-process state; identify the actual backend.
- Shared pub/sub, object storage, cache, or distributed locking is a recommendation only when the path needs it. Explain consistency, invalidation, failure, and recovery consequences before proposing a new service.

## Background, queued, and batch work

- Trace schedulers and CI-triggered jobs, queue producers/consumers, retries/dead letters, checkpointing, idempotency, concurrency, and overlapping runs. Follow queue policy/configuration and scheduler time zone.
- For serial work, a finite execution window divided by seconds per record gives a modeled records-per-run ceiling. Account for startup, pagination, retries, parallelism bounds, and upstream limits. Do not infer skipped records or silent failures without evidence of completion and resume behavior.
- Compare production versus consumption rate and backlog growth; moving work to a queue changes request latency but does not increase the upstream service's quota. Include drain time and delivery semantics.
- Inspect pagination order and checkpoints: repeated scans can starve late records. Logging a full batch summary can grow with load; verify platform limits before claiming a breach.

## Storage, networking, and recovery

- Trace bytes per record/event/upload, retention, deletion, backups, replication, indexes, and temporary data. Model data growth independently from request growth where warranted.
- Inspect object transfer paths, CDN/cache headers, cross-region/zone traffic, NAT, ingress/egress, connection reuse, and payload size. Include the billed path and units in costs.
- Read database/storage recovery, backup schedules/retention, failover, observability, alerting, and log retention settings when present. Absence in the declared source scope is not proof no external mechanism exists.

## Security, abuse, and correctness

Report demonstrated issues separately from scale-triggered changes. Check authentication and per-record authorization, expensive public actions, rate limits, input bounds, webhook verification, secret handling, and logged payloads. Verify framework/platform access behavior from configuration and current documentation rather than declaring all endpoints public from a handler name.

For each issue cite the reachable path, what it exposes, evidence limits, smallest remedy, and cost/verification. Do not turn a capacity review into unrelated hardening or prescribe services without a project-backed constraint.
