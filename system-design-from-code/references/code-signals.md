# Code signals that determine capacity

Read when tracing request and job paths in Stage 1, after discovering infrastructure with [infra-review.md](infra-review.md). Record actual source ranges and effective configuration, not defaults remembered from another framework version.

For each critical request or job, trace entry point, authentication, data access, external calls, state changes and completion/retry, in its deployed-intent environment. Filenames or a dependency file alone do not establish behavior. For each number you model, record `{"cite": "path:line", "quote": "<the text there that states it>"}` in the component's `evidence`: cite the lines that set the value, not the file or block around them, and copy the quote verbatim.

## Database connections and queries

- Find pool/overflow settings (`pool_size`, `max_overflow`, `connectionLimit`, `maximumPoolSize`, `SetMaxOpenConns`, Prisma parameters), processes and replicas. Follow environment overrides.
- Potential connections = pools per process × processes per instance × instance cap + jobs. Compare with the database limit minus reserved headroom. A proxy does not fix long transactions.
- Arrival rate × hold seconds predicts average occupancy, not latency. HTTP calls inside transactions extend hold time: a 300 ms payment call inside a checkout transaction holds a connection 300 ms longer than the query needs. When endpoints hold a resource for very different times, model them as `endpoints` so `top_driver` shows which one to fix, and consider moving the call out of the transaction (`change the code`) before growing the pool.
- N+1 loops, missing pagination and unindexed predicates are source evidence of extra work; claiming observed slowness needs a query plan or measurement.

## CPU

- A container, pod or VM with a CPU limit caps throughput at limit / CPU time per request, however many workers or threads it runs: more workers than vCPUs add waiting, not CPU. Model it as a `cpu` component.
- CPU time per request is the work the process does itself (serialising, templating, ORM, TLS), not the time it waits; read it from CPU metrics, never from response time.
- Background work in the same container (an in-process job queue, a sidecar) draws on the same quota: `background_cpu_ms` per request, or `background_vcpu` when constant.

## Request concurrency

- Follow worker/thread/process counts, instance bounds, per-instance concurrency, CPU/memory, timeouts and autoscaler settings into the effective environment.
- Do not assume one request per worker or that every async call releases a scarce resource; read the runtime.
- Count outbound calls per unit, timeouts, retries and provider quotas. For LLM paths: model, token budgets, requests/tokens per minute, caching; say which quota is documented versus account-verified.

## State and horizontal scaling

Locate server-side sessions, in-process caches, locks/rate limiters, local file writes, WebSocket membership and scheduler leaders. Decide whether more replicas stay correct. Recommend shared storage or pub/sub only when the path needs it, with consistency and failure consequences.

## Background and batch work

- Trace schedulers, queue producers/consumers, retries/dead letters, checkpoints, idempotency and overlapping runs.
- Serial ceiling = execution window ÷ seconds per record, minus startup, retries and upstream limits. Do not infer skipped records without evidence.
- A queue changes latency, not upstream quota. Compare production versus consumption rate, backlog and drain time.

## Storage, network and recovery

Trace bytes per record, retention, backups, replication and indexes; model data growth separately when it differs from traffic. Check transfer paths, CDN headers, cross-region traffic, NAT and egress. Absence of backup or alerting config in scope does not prove none exists.

## Security and correctness

Report demonstrated issues separately from scale steps: authorization, expensive public actions, rate limits, input bounds, webhook verification, secrets, logged payloads. Cite the reachable path, exposure, smallest fix and verification. Verify platform access rules from configuration and documentation rather than handler names.
