# Common default limits to verify

Read when choosing component limits in Stage 3. These are starting points, not facts: limits change, vary by account and are often adjustable. Confirm each in current provider documentation or the project's config and record the URL and check date.

| Component | Default limit | Notes |
|---|---|---|
| PostgreSQL `max_connections` | 100 | Server default. Managed services set their own. |
| Amazon RDS for PostgreSQL `max_connections` | `LEAST({DBInstanceClassMemory/9531392}, 5000)` | Depends on instance memory. |
| MySQL `max_connections` | 151 | Server default. |
| AWS Lambda concurrent executions | 1,000 per region | Account-level; new accounts may get less. Adjustable. |
| Amazon API Gateway (REST) throttle | 10,000 rps steady, 5,000 burst | Per account per region. Adjustable. |
| Amazon SQS FIFO throughput | 300 messages/s per API action, 3,000 with batching | High-throughput mode raises this. Standard queues are nearly unlimited. |
| DynamoDB per partition | 3,000 RCU and 1,000 WCU | Hot keys hit this before table limits. |
| Linux ephemeral port range | 32768 to 60999 (about 28,000 ports) | Limits outbound connections to one destination IP and port. |
| Redis | Single-threaded command execution | Throughput depends on command mix; measure, do not assume. |
| Cloud Functions for Firebase (2nd gen) timeout | HTTP up to 3,600 s; scheduled and task queue up to 1,800 s; other event-driven up to 540 s | The code's `timeoutSeconds` is the real limit until changed. |
| AWS Lambda timeout | 900 s maximum | Longer batch jobs need Step Functions, SQS fan-out, or a container task. |
| Cloud Logging log entry | 256 KiB per entry | Matters when a job logs its whole run summary in one entry. |
| Gmail sending (consumer account) | About 500 messages per day | Google support page "Gmail sending limits". |
| Google Workspace sending | 2,000 messages per day per user | Lower for trial accounts. |
| Amazon SES sandbox | 200 messages per 24 hours, 1 per second | Request production access before cutting over. |

## Managed database and cache limits by size

Use these with `limit_basis: documented`: `source_url` is the linked page and `checked` its date, 2026-11-27. The size comes from the infrastructure (`instance_class`, `node_type`, `tier`: `scan_repo.py` lists them as `instance_size`). A parameter group or database flag that sets `max_connections` overrides the default; cite it as evidence instead.

Formulas, from their sources:

- RDS for PostgreSQL and Aurora PostgreSQL: `LEAST({DBInstanceClassMemory/9531392}, 5000)`. RDS for MySQL: `{DBInstanceClassMemory/12582880}`, about one connection per 12 MB. `DBInstanceClassMemory` is in bytes and is less than the class's memory, because the operating system and RDS reserve some: the table's values use the full memory, so they are upper bounds, and the running default is lower (AWS gives about 60 for MySQL on `db.t3.micro`, against 85 from 1 GiB). Read the deployed value with `SHOW max_connections;` before a card relies on it.
- Aurora MySQL publishes a value per class instead of a formula; the table quotes it.
- ElastiCache for Redis OSS and Valkey: `maxclients` is 65,000 except on the small types the page lists; `maxmemory`, the bytes available for data, is fixed per node type.
- Cloud SQL for PostgreSQL sets the default from the memory of the largest instance in the chain of primaries: 25 at about 0.5 GB, 50 at about 1.7 GB, 100 from 3.75 to under 6 GB, 200 from 6 to under 7.5 GB, 400 from 7.5 to under 15 GB, 500 from 15 to under 30 GB, 600 from 30 to under 60 GB, 800 from 60 to under 120 GB, and 1,000 at 120 GB or more.

| Service | Size | Memory | Default limit | Source |
| --- | --- | --- | --- | --- |
| RDS for PostgreSQL | `db.t4g.micro` | 1 GiB | at most 112 | [formula](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_Limits.html#RDS_Limits.MaxConnections), [memory](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.DBInstanceClass.Summary.html) |
| RDS for PostgreSQL | `db.t4g.small` | 2 GiB | at most 225 | [formula](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_Limits.html#RDS_Limits.MaxConnections), [memory](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.DBInstanceClass.Summary.html) |
| RDS for PostgreSQL | `db.t4g.medium` | 4 GiB | at most 450 | [formula](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_Limits.html#RDS_Limits.MaxConnections), [memory](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.DBInstanceClass.Summary.html) |
| RDS for PostgreSQL | `db.t4g.large` | 8 GiB | at most 901 | [formula](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_Limits.html#RDS_Limits.MaxConnections), [memory](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.DBInstanceClass.Summary.html) |
| RDS for PostgreSQL | `db.m6g.large` | 8 GiB | at most 901 | [formula](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_Limits.html#RDS_Limits.MaxConnections), [memory](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.DBInstanceClass.Summary.html) |
| RDS for PostgreSQL | `db.m6g.xlarge` | 16 GiB | at most 1,802 | [formula](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_Limits.html#RDS_Limits.MaxConnections), [memory](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.DBInstanceClass.Summary.html) |
| RDS for PostgreSQL | `db.r6g.large` | 16 GiB | at most 1,802 | [formula](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_Limits.html#RDS_Limits.MaxConnections), [memory](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.DBInstanceClass.Summary.html) |
| RDS for MySQL | `db.t4g.micro` | 1 GiB | at most 85 | [formula](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_Limits.html#RDS_Limits.MaxConnections), [memory](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.DBInstanceClass.Summary.html) |
| RDS for MySQL | `db.t4g.medium` | 4 GiB | at most 341 | [formula](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_Limits.html#RDS_Limits.MaxConnections), [memory](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.DBInstanceClass.Summary.html) |
| RDS for MySQL | `db.m6g.large` | 8 GiB | at most 682 | [formula](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_Limits.html#RDS_Limits.MaxConnections), [memory](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.DBInstanceClass.Summary.html) |
| RDS for MySQL | `db.r6g.large` | 16 GiB | at most 1,365 | [formula](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_Limits.html#RDS_Limits.MaxConnections), [memory](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.DBInstanceClass.Summary.html) |
| Aurora PostgreSQL | `db.t4g.medium` | 4 GiB | at most 450 | [formula](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/AuroraPostgreSQL.Managing.html#AuroraPostgreSQL.Managing.MaxConnections), [memory](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.DBInstanceClass.Summary.html) |
| Aurora PostgreSQL | `db.r6g.large` | 16 GiB | at most 1,802 | [formula](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/AuroraPostgreSQL.Managing.html#AuroraPostgreSQL.Managing.MaxConnections), [memory](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.DBInstanceClass.Summary.html) |
| Aurora MySQL | `db.t4g.medium` | 4 GiB | 90 | [table](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/AuroraMySQL.Managing.Performance.html#AuroraMySQL.Managing.MaxConnections) |
| Aurora MySQL | `db.t4g.large` | 8 GiB | 135 | [table](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/AuroraMySQL.Managing.Performance.html#AuroraMySQL.Managing.MaxConnections) |
| Aurora MySQL | `db.r6g.large` | 16 GiB | 1,000 | [table](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/AuroraMySQL.Managing.Performance.html#AuroraMySQL.Managing.MaxConnections) |
| Aurora MySQL | `db.r6g.xlarge` | 32 GiB | 2,000 | [table](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/AuroraMySQL.Managing.Performance.html#AuroraMySQL.Managing.MaxConnections) |
| ElastiCache for Redis OSS or Valkey | `cache.t3.micro` | 0.5 GiB (536,870,912 bytes) `maxmemory` | 20,000 `maxclients` | [node-type parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html) |
| ElastiCache for Redis OSS or Valkey | `cache.t4g.micro` | 0.5 GiB (536,870,912 bytes) `maxmemory` | 20,000 `maxclients` | [node-type parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html) |
| ElastiCache for Redis OSS or Valkey | `cache.t3.small` | 1.37 GiB (1,471,026,299 bytes) `maxmemory` | 46,000 `maxclients` | [node-type parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html) |
| ElastiCache for Redis OSS or Valkey | `cache.t3.medium` | 3.09 GiB (3,317,862,236 bytes) `maxmemory` | 46,000 `maxclients` | [node-type parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html) |
| ElastiCache for Redis OSS or Valkey | `cache.m6g.large` | 6.38 GiB (6,854,542,746 bytes) `maxmemory` | 65,000 `maxclients` | [node-type parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html) |
| ElastiCache for Redis OSS or Valkey | `cache.r6g.large` | 13.07 GiB (14,037,181,030 bytes) `maxmemory` | 65,000 `maxclients` | [node-type parameters](https://docs.aws.amazon.com/AmazonElastiCache/latest/dg/ParameterGroups.Engine.html) |
| Cloud SQL for PostgreSQL | `db-f1-micro` | 0.6 GB | 25 | [max_connections by memory](https://docs.cloud.google.com/sql/docs/postgres/flags) |
| Cloud SQL for PostgreSQL | `db-g1-small` | 1.7 GB | 50 | [max_connections by memory](https://docs.cloud.google.com/sql/docs/postgres/flags) |
| Cloud SQL for PostgreSQL | `db-custom-1-3840` | 3.75 GB | 100 | [max_connections by memory](https://docs.cloud.google.com/sql/docs/postgres/flags) |
| Cloud SQL for PostgreSQL | `db-custom-2-7680` | 7.5 GB | 400 | [max_connections by memory](https://docs.cloud.google.com/sql/docs/postgres/flags) |
| Cloud SQL for PostgreSQL | `db-custom-4-15360` | 15 GB | 500 | [max_connections by memory](https://docs.cloud.google.com/sql/docs/postgres/flags) |
| Cloud SQL for MySQL | any tier | from the tier | not published per tier | [flags](https://docs.cloud.google.com/sql/docs/mysql/flags): read `SHOW VARIABLES LIKE "max_connections";` |

## Threads and workers per vCPU

Starting points for `provided_by.units_per_host` when a plan step raises a thread, worker or connection limit and nothing in the repository or a measurement says what one host can carry. These are assumptions, not measurements: common practice for the runtime, not a provider's limit. Label a number taken from here `assumed`, give it a range, and name the measurement that replaces it (CPU and memory per process at peak, queue latency).

| Runtime | Assumed units per vCPU | What bounds it |
|---|---|---|
| Puma (Rails, MRI) | 1 worker process per vCPU; 3 to 5 threads per worker for I/O-bound requests | The interpreter lock: more threads add waiting, not CPU. Memory per worker is often the earlier limit. |
| Sidekiq (MRI) | 1 process per vCPU; 5 to 25 threads per process for I/O-bound jobs, 1 to 5 for CPU-bound jobs | The interpreter lock, memory per process, and one database connection per thread. |
| gunicorn sync workers | 2 to 4 workers per vCPU; one request per worker | Memory per worker. |
| gunicorn gthread or uWSGI threads | 1 to 2 workers per vCPU; 2 to 8 threads per worker | The interpreter lock for CPU work; threads help only while requests wait on I/O. |
| Node.js | 1 process per vCPU; thousands of I/O-bound requests in flight, a few CPU-bound ones | One event loop per process: any CPU-bound request delays every other. |
| Go, JVM (thread pools) | 50 to 200 blocking I/O threads per vCPU; about 1 runnable thread per vCPU for CPU-bound work | Memory per thread and what the threads wait on: usually the database pool. |
| PostgreSQL connections | 25 to 100 active connections per vCPU-sized instance step; several times that idle | Memory per backend process. A pooler raises client connections, not active queries. |

A limit that implies far more than these per vCPU (2,500 job threads on a 2 vCPU host) is not capacity until a measurement shows it. Raising a thread count also raises what those threads use: one database connection each, and memory per thread.

## Assumed CPU and hold times by runtime and operation

Starting values for `cpu_ms` and `hold_ms` when nothing in the repository measures them. Every number comes from
the four calibration stacks (`calibration/results/*.json`, each case's `diagnosis.md`), measured on one machine:
Docker Desktop's Linux VM on an Apple silicon laptop, each service limited to the vCPUs shown in its compose file,
the database or cache on the same Docker network. Label each `assumed` (`basis`), keep its range, and name the
measurement that replaces it (`verify_with`): container CPU seconds over requests served, the pool's checkout time.
Never pick a value inside a range to match a load test.

How a row was set. One recording: the value is that recording, the range half to double it. Two recordings: the
range spans them and the value is their geometric middle. A recording read from a ramp's break point (marked
*break*) is an upper bound (the CPU was saturated, or the pool full, at that rate), so it may be pessimistic. The
half-to-double width is a convention, not a measured spread: repeated ramps agreed within 15%, but other hardware,
versions and payloads were not measured. All four stacks were fitted with these rows, so they are not independent
checks of them.

| Runtime | Operation | CPU ms per request (low / value / high) | Hold ms (low / value / high) | Recorded evidence |
|---|---|---|---|---|
| Python 3.12, gunicorn sync, Flask, SQLAlchemy | primary-key query | 0.33 / 0.65 / 1.3 | 0.63 / 1.25 / 2.5 | docker_postgres, steady 600 rps: app CPU 0.654 ms per request; p95 response 1.25 ms bounds the connection hold |
| Go, net/http, database/sql with pgx | primary-key query | 0.04 / 0.08 / 0.16 | 0.37 / 0.74 / 1.5 | go_pool, *break*: app at about 110% of 1 vCPU at 13,500 rps (0.081 ms); 10 connections at 13,500 rps (0.74 ms) |
| Node.js 22, Express | key-value read (two pipelined Redis commands) | 0.075 / 0.15 / 0.3 | none: an event loop's time is CPU | node_redis, *break*: 1 vCPU at 100% at 6,750 rps (0.148 ms) |
| Ruby, Rails on Puma | ORM write (create a row, enqueue a job, render JSON) | 1.3 / 2.7 / 5.4 | 2 / 4 / 8 | rails_sidekiq, steady 150 rps: web CPU 2.676 ms per request; Rails logged a median of 2 ms and a p95 of 4 ms |
| Ruby, Sidekiq | ORM job (find a row, bulk insert) | 0.81 / 1.6 / 3.3 | 2 / 4 / 8 | rails_sidekiq, steady: worker CPU 1.625 ms per job; Sidekiq logged a median of 2 ms and a p95 of 4 ms |
| PostgreSQL 16 server | primary-key query | 0.04 / 0.08 / 0.16 | none | docker_postgres, steady: 0.160 ms per query (psycopg); go_pool, *break*: 65 to 150% of 1 vCPU at 13,500 to 15,500 rps (0.04 to 0.10 ms, pgx) |
| PostgreSQL 16 server | ORM write request (the insert, then its job's read and bulk insert) | 0.49 / 0.97 / 1.9 | none | rails_sidekiq, steady: 0.975 ms per request |
| Redis 7 | key-value read (two commands) | 0.008 / 0.016 / 0.032 | none | node_redis, *break*: about 11% of 1 vCPU at 6,750 rps |
| Redis 7 | Sidekiq job enqueued and run (every command it takes) | 0.1 / 0.19 / 0.39 | none | rails_sidekiq, steady: 0.193 ms per request |
| nginx 1.27 | reverse proxy, upstream connection closed per request | 0.09 / 0.18 / 0.37 | none | rails_sidekiq, steady: 0.183 ms per request |
| any | template render | no recorded evidence | no recorded evidence | no calibration stack renders a template |
| any | awaited HTTP call to an external service | no recorded evidence | assumed: 100 / the geometric middle of 100 and T / T, where T is the call's effective timeout in ms (60 s gives 100 / 2,400 / 60,000) | a convention, not a measurement: no calibration stack calls an external service |

- **Every process with a CPU limit gets a `cpu` component** (`limit` in vCPUs, `cpu_ms` from the row for its
  runtime and operation, evidence citing the limit line). `check_artifacts.py` fails a model when `scan_repo.py`
  finds a CPU limit (a `cpu` or `cpus` setting, not a Kubernetes request or a recorded metric) that no `cpu`
  component cites. The database, cache and proxy processes count too. In all four stacks an app container's CPU
  was at its limit at the break.
- **One event loop** (Node.js): the process runs one request on the CPU at a time, so its limit is CPU. Model it as
  a `cpu` component whose `limit` is the smaller of its quota and its process count; not as a concurrency
  component with a hold time.
- **Synchronous workers** (gunicorn sync, Puma with one thread): a worker serves one request at a time, so one checkout per handler uses at most one connection in each private pool. Count nested checkouts and other
  callers that share that pool. Multiply by workers and replicas only for the deployment-wide total.
- **A thread or worker holds for the whole request.** Each row's hold is the whole request's time in its
  calibration stack, for that one operation only. A web thread, worker or job slot is held for everything its
  request does: add the time of each operation the request runs (queries, renders, CPU), and each external call
  at up to its effective timeout (`scan_repo.py --kind outbound` lists the calls and their timeouts). Never take one row as the
  hold of a request that does more, or a row for another operation: a request that runs many queries or calls
  another service holds far longer than the 4 ms of the Rails row.
- **A limit read from an environment default** (`ENV.fetch('WEB_CONCURRENCY') { 2 }`, `os.getenv("WORKERS",
  "4")`, `${POOL:-10}`) is what the code falls back to, not what the deployment runs. Cite the line where the
  deployment sets the variable when the repository has one. Otherwise `check_artifacts.py` accepts only
  `measure first` for that first failure, with a Check first that reads the deployed value.
- **An awaited external HTTP call** holds its thread, instance slot and any connection until it returns, for up
  to its effective timeout: the call's own timeout, or else the timeout of the function or request it runs in.
  `scan_repo.py --kind outbound` lists each call (`fetch`, `axios`, `requests`, `httpx`, `Net::HTTP`, Go's
  `http.Client`) with that timeout and the line that sets it. The table's row for it is a convention, not a
  measurement: a 100 ms low end, the timeout as the high end, and their geometric middle as the value. Mark the
  hold `assumed`, cite the call and the timeout line in the component's evidence, and name the provider's measured
  latency as `verify_with`. `check_artifacts.py` fails a `concurrency` component whose evidence cites the call (or
  a call of the function it sits in) when its `hold_ms` high end is below that timeout. Setting a shorter timeout
  on the call is how the code lowers the high end.
- **A template render** has no row: the calibration recorded none. Give it a range from the code and name its
  measurement. A render costs at least the CPU of the runtime's row above, on top of it.

## Platform and API defaults

Same framing: starting points, not facts. Each row was read from the linked official page on the check date; plans, tiers and numbers change, so re-read the source before using a row and record your own check date. Limits that could not be confirmed on an official page are left out, not guessed.

| Component | Default limit | Notes | Source | Checked |
|---|---|---|---|---|
| Vercel Functions duration (fluid compute) | Default 300 s on all plans. Maximum 300 s on Hobby, 800 s on Pro and Enterprise | Fluid compute is on by default. 1,800 s extended maximum is beta, Pro and Enterprise, set per function. The code's `maxDuration` is the real limit. | https://vercel.com/docs/functions/limitations | 2026-11-15 |
| Vercel Functions concurrency | Auto-scales up to 30,000 on Hobby and Pro, 100,000+ on Enterprise | 1,024 file descriptors shared across concurrent executions. | https://vercel.com/docs/functions/limitations | 2026-11-15 |
| Vercel Functions payload | 4.5 MB request or response body | Over the limit returns 413 `FUNCTION_PAYLOAD_TOO_LARGE`. Does not apply to streamed responses. | https://vercel.com/docs/functions/limitations | 2026-11-15 |
| Supabase database max connections | Nano and Micro 60; Small 90; Medium 120; Large 160; XL 240; 2XL 380; 4XL 480; 8XL 490; 12XL and 16XL 500 | By compute size. Recommended values; adjustable through `max_connections`. | https://supabase.com/docs/guides/platform/compute-and-disk | 2026-11-15 |
| Supabase pooler max clients | Nano and Micro 200; Small 400; Medium 600; Large 800; XL 1,000; 2XL 1,500; 4XL 3,000; 8XL 6,000; 12XL 9,000; 16XL 12,000 | Client connections the pooler accepts, not connections to Postgres. | https://supabase.com/docs/guides/platform/compute-and-disk | 2026-11-15 |
| Supabase pooler default pool size | Nano to Medium 15; Large and XL 20; 2XL 25; 4XL 32; 8XL 64; 12XL 96; 16XL 128 | Per database role, not per project; applies to both the shared pooler (Supavisor) and the dedicated pooler (PgBouncer). Adjustable. | https://supabase.com/docs/guides/database/connection-management | 2026-11-15 |
| Cloud Run concurrency per instance | Default 80 (console) or 80 times the vCPU count (gcloud CLI, Terraform); maximum 1,000 | The service's configured `concurrency` is the real limit. | https://docs.cloud.google.com/run/docs/about-concurrency | 2026-11-15 |
| Cloud Run max instances | Default 100 per revision | Regional quota caps the value you can set: 100 per project and region by default, adjustable. | https://docs.cloud.google.com/run/docs/configuring/max-instances | 2026-11-15 |
| Cloud Run request timeout | Default 300 s; maximum 3,600 s | Services only. | https://docs.cloud.google.com/run/docs/configuring/request-timeout | 2026-11-15 |
| Render Postgres max connections | Under 8 GB RAM 100; 8 to under 16 GB 200; 16 to under 32 GB 400; 32 GB and up 500 | By compute plan memory. Legacy instance types: 97, 197 or 397. | https://render.com/docs/postgresql-creating-connecting | 2026-11-15 |
| Render Postgres connection pooling (PgBouncer) | `max_client_conn` 30,000; pool to the database is `max_connections` minus 10 | 10 connections are reserved for direct and internal use. Not available on free databases. | https://render.com/docs/postgresql-connection-pooling | 2026-11-15 |
| Render free web service | Spins down after 15 minutes without inbound traffic; about one minute to spin up; 750 free instance hours per workspace per month | Single instance only. Free Postgres: 1 GB storage, expires 30 days after creation. | https://render.com/docs/free | 2026-11-15 |
| Render cron job run | Stopped after 12 hours | Use a background worker for longer tasks. | https://render.com/docs/cronjobs | 2026-11-15 |
| Fly.io service concurrency | `soft_limit` 20, no `hard_limit`, type `connections` | Defaults when `fly.toml` does not set them. The app's `fly.toml` is the real limit. | https://docs.fly.io/apps/concurrency | 2026-11-15 |
| Cloudflare Workers requests | Free 100,000 per day; Paid no limit | No general per-second request limit. | https://developers.cloudflare.com/workers/platform/limits/ | 2026-11-15 |
| Cloudflare Workers CPU time per HTTP request | Free 10 ms; Paid 30 s default, up to 5 min | CPU time, not wall time; HTTP request wall time has no limit. | https://developers.cloudflare.com/workers/platform/limits/ | 2026-11-15 |
| Cloudflare Workers memory | 128 MB per isolate | Free and Paid. | https://developers.cloudflare.com/workers/platform/limits/ | 2026-11-15 |
| Cloudflare Workers subrequests | Free 50 per request; Paid 10,000 per request by default | 6 simultaneous outgoing connections per request on both plans. | https://developers.cloudflare.com/workers/platform/limits/ | 2026-11-15 |
| Cloudflare Workers request body | 100 MB on Free and Pro; 200 MB on Business; up to 5 GB on Enterprise | Set by the zone's Cloudflare plan, not the Workers plan. | https://developers.cloudflare.com/workers/platform/limits/ | 2026-11-15 |
| Cloudflare Workers Cron Triggers | Free 5 per account; Paid 250. 15 min wall time per run | Paid CPU time per run: 30 s for intervals under 1 hour, 15 min otherwise. Queue consumers and Durable Object alarms also get 15 min. | https://developers.cloudflare.com/workers/platform/limits/ | 2026-11-15 |
| Heroku router request timeout | 30 s for the first response byte, then a rolling 55 s window per byte | Not configurable. Longer work belongs in a worker dyno. | https://devcenter.heroku.com/articles/limits | 2026-11-15 |
| Heroku router request line and headers | 8 KB per line | Longer lines are dropped before reaching the dyno. | https://devcenter.heroku.com/articles/limits | 2026-11-15 |
| Heroku dyno scale | `eco` and `basic`: one running dyno per process type; `eco` apps: two running dynos in total | Other types scale higher, subject to account payment history. | https://devcenter.heroku.com/articles/limits | 2026-11-15 |
| Heroku dyno memory (Common Runtime) | Eco, Basic, Standard-1X 0.5 GB; Standard-2X 1 GB; Performance-M 2.5 GB; Performance-L 14 GB; Performance-L-RAM 30 GB; Performance-XL 62 GB; Performance-2XL 126 GB | Eco, Basic, Standard-1X and Standard-2X restart with R15 at two times quota. | https://devcenter.heroku.com/articles/dyno-types | 2026-11-15 |
| Heroku Postgres connection limit | Essential-0 and Essential-1 20; Essential-2 40; Standard-0 and Premium-0 200; Standard-2 and Premium-2 and above 500 | Per plan. Advanced tier limits are per instance and documented separately. | https://devcenter.heroku.com/articles/heroku-postgres-plans | 2026-11-15 |
| Heroku Platform API | 4,500 calls per hour | Matters for deploy and scaling automation, not app traffic. | https://devcenter.heroku.com/articles/limits | 2026-11-15 |
| MongoDB Atlas Free and Flex connections | 500 per cluster | | https://www.mongodb.com/docs/atlas/reference/free-shared-limitations/ and https://www.mongodb.com/docs/atlas/reference/flex-limitations/ | 2026-11-15 |
| MongoDB Atlas dedicated connections (general class) | M10 1,500; M20 and M30 3,000; M40 6,000; M50 16,000; M60 32,000; M80 96,000 on AWS, 64,000 on Azure and GCP; M140 96,000; M200 and above 128,000 | Per node, or per `mongos` on sharded clusters. Atlas reserves a few connections per node. Low-CPU class values differ. | https://www.mongodb.com/docs/atlas/reference/atlas-limits/ | 2026-11-15 |
| Stripe API global rate limit | 100 requests per second in live mode; 25 in a sandbox | Per account. Individual endpoints default to 25 per second. 50 in-progress requests in live mode. Returns 429 with a `Stripe-Rate-Limited-Reason` header. | https://docs.stripe.com/rate-limits | 2026-11-15 |
| Stripe API per-resource limits | Files 20 reads and 20 writes per second; Search 20 reads per second; Payouts 15 creates per second; 1,000 updates per PaymentIntent per hour | Subscriptions: 10 new invoices per subscription per minute, 20 per day. | https://docs.stripe.com/rate-limits | 2026-11-15 |
| OpenAI API rate limits | Set per usage tier and per model, as RPM and TPM. Published ranges: Build 5,000 RPM and 1,000,000 to 2,000,000 TPM; Launch 10,000 RPM and 4,000,000 to 10,000,000 TPM; Grow 15,000 to 30,000 RPM and 40,000,000 to 180,000,000 TPM | Applied at organization and project level. The account's real numbers are under Settings > Organization > Limits; use those. Returns 429. | https://developers.openai.com/api/docs/guides/rate-limits | 2026-11-15 |
| OpenAI API monthly usage limit | Free $100; Build $500; Launch $5,000; Grow $200,000 | Tier rises with total credit purchases ($5, $100, $500). Spend cap, separate from rate limits; a hard spend limit also returns 429. | https://developers.openai.com/api/docs/guides/rate-limits | 2026-11-15 |

For anything else, search the provider's documentation for "quotas" or "limits" and record the source.
