"""Measure demand on one SQLAlchemy QueuePool with 50 threads and ten slots.

Install SQLAlchemy, then run this file to reproduce checkout-sample.json.
SQLite supplies local connections. The holders release after the snapshot.
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Condition, Event
import json

import sqlalchemy
from sqlalchemy import create_engine
from sqlalchemy.pool import QueuePool


def main():
    engine = create_engine("sqlite://", poolclass=QueuePool, pool_size=10, max_overflow=0,
                           connect_args={"check_same_thread": False})
    changed, release = Condition(), Event()
    waiting = holding = 0

    def request():
        nonlocal waiting, holding
        with changed:
            waiting += 1
            changed.notify_all()
        with engine.connect():
            with changed:
                waiting -= 1
                holding += 1
                changed.notify_all()
            release.wait(15)

    with ThreadPoolExecutor(max_workers=50) as threads:
        futures = [threads.submit(request) for _ in range(50)]
        try:
            with changed:
                if not changed.wait_for(lambda: holding == 10 and waiting == 40, timeout=10):
                    raise RuntimeError("workload did not fill the pool")
                print(json.dumps({"sqlalchemy": sqlalchemy.__version__, "checked_out": engine.pool.checkedout(),
                                  "waiting": waiting}))
        finally:
            release.set()
        for future in futures:
            future.result()
    engine.dispose()


if __name__ == "__main__":
    main()
