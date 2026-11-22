import os

from sqlalchemy import create_engine

DATABASE_URL = os.environ["DATABASE_URL"]
# One web process serves the API, so this pool is every connection the API can hold.
engine = create_engine(DATABASE_URL, pool_size=20, max_overflow=0, pool_timeout=5)
