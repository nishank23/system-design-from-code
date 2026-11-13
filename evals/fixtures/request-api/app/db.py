import os

from psycopg_pool import ConnectionPool

# One pool per Cloud Run instance. Production sets DB_POOL_SIZE via Terraform.
pool = ConnectionPool(
    conninfo=os.environ["DATABASE_URL"],
    min_size=2,
    max_size=int(os.environ.get("DB_POOL_SIZE", "5")),  # pool_size per instance
    timeout=2.0,
)
