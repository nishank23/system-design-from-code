# Code signals that set capacity limits

Read this during Stage 1. Each section says what to search for and what limit it creates. Record what you find with `path:line`.

## Database connections

The most common first failure in small and mid-size systems.

- Pool size: `pool_size`, `max_overflow` (SQLAlchemy), `connectionLimit` (mysql2), `max` (node-postgres `Pool`), `pool:` in `database.yml` (Rails), `CONN_MAX_AGE` (Django, which has no pool by default before 5.1), `maximumPoolSize` (HikariCP), `connection_limit` in Prisma URLs, `SetMaxOpenConns` (Go `database/sql`).
- Total connections = pool size x processes x instances. Compare with the database's `max_connections`.
- Hold time: a connection is held for the whole transaction. Long transactions, or outbound HTTP calls made inside a transaction, multiply hold time.
- Serverless functions (Lambda, Vercel, Cloud Functions) open connections per instance. Without a proxy (RDS Proxy, PgBouncer, Prisma Accelerate, Neon/Supabase pooler) they exhaust `max_connections` quickly.

## Request concurrency

- Process and worker counts: `workers` / `threads` (Gunicorn, Puma, Uvicorn), `WEB_CONCURRENCY`, `pm2` instances, `cluster` module, `GOMAXPROCS`.
- Gunicorn `sync` workers and Unicorn handle one request per worker at a time. Concurrency = workers.
- Node.js runs JavaScript on one thread per process. CPU-heavy work in a handler blocks every request on that process.
- Max concurrency per instance and instance count: `max_instances`, `minReplicas`/`maxReplicas`, autoscaling configs, Lambda `reserved_concurrent_executions`.

## Work done per request

- N+1 queries: loops that call the ORM (`for x in items: x.related`, `.map(async x => await db...)`), missing `select_related`/`prefetch_related`/`include`/`joins`/`preload`.
- Unbounded queries: list endpoints without `LIMIT`/pagination, `findAll()`, `SELECT *` on growing tables.
- Missing indexes: columns used in `WHERE`/`ORDER BY`/`JOIN` in hot queries that have no index in migrations or schema files.
- Synchronous outbound calls inside handlers: HTTP clients (`requests`, `axios`, `fetch`, `httpx`, `net/http`) to payment, email, AI, or other third-party APIs. The third party's rate limit becomes your limit, and its latency becomes your connection hold time.
- AI/LLM calls: provider rate limits (requests and tokens per minute) and per-token cost often break before servers do.

## State that blocks horizontal scaling

- In-memory sessions (default `express-session` MemoryStore, Flask default cookie sessions are fine, server-side file sessions are not).
- In-process caches (`lru_cache`, `node-cache`, module-level dicts) that become inconsistent across instances.
- In-process rate limiters and locks.
- Files written to local disk (uploads, generated reports) instead of object storage.
- WebSocket servers without a shared pub/sub (Redis, managed service) for fan-out across instances.

## Background work

- Cron jobs and schedulers: how often they run and whether they scan whole tables.
- Queues: which broker (SQS, RabbitMQ, Redis, Kafka, Cloud Tasks), consumer count, and whether work that could be async runs inside the request instead.
- Emails, webhooks, image processing, exports done synchronously in a request.

## Batch and scheduled jobs

- A job that loops over every user or record one at a time (`for ... await`, serial `forEach`) inside one invocation has a hard ceiling: records per run = timeout / seconds per record. Find the timeout setting (`timeoutSeconds`, Lambda `timeout`, `maxDuration`) and the platform maximum (see `limits.md`).
- When a job is killed by its timeout, the records at the end of the list are skipped on every run, often with no error logged. Look for a "completed" log line and whether anything retries.
- Emails sent inside the same loop share its fate and its sending cap.
- One log entry holding the whole run summary grows with the record count and can pass the log entry size limit.

## Security and abuse that multiply load

Report these in their own section. They are problems at any load, and anyone who finds them can push the system past every limit in the model.

- HTTP endpoints with no authentication check, especially ones that trigger expensive work (a full job run, scraping, emails) or return other users' data. In Firebase and Cloud Run, `onRequest` functions with no `invoker` option are public by default.
- Callable or API endpoints that do expensive outbound work with no per-user rate limit, App Check, or captcha.
- Responses that include other users' emails, IDs, or records.
- Secrets read from plain environment variables in code that also logs request or response bodies.

## Storage growth

- Tables that grow per event (logs, audit, analytics, messages) and have no retention or partitioning.
- Object storage growth per user or per upload.
- Egress: large files or media served directly from the app instead of a CDN. Egress is often the largest surprise cost.
