# orders-api

Order lookup and checkout API. Production runs on Cloud Run in `us-central1`
with a Cloud SQL for PostgreSQL instance; see `infra/` and the deploy workflow.

Usage: about 1.2M order lookups per day (product dashboard, monthly average).
Peak-minute measurements are exported to `ops/metrics/`.
