import os

from sqlalchemy import create_engine

# One uvicorn worker per pod, so one pool per replica.
engine = create_engine(os.environ["DATABASE_URL"], pool_size=10, max_overflow=0)
