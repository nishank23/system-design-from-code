import os

from sqlalchemy import create_engine

# One pool per gunicorn worker process.
engine = create_engine(os.environ["DATABASE_URL"], pool_size=30, max_overflow=0)
