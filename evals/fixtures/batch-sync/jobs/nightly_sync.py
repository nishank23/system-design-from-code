"""Push changed records to the CRM vendor, one API call per record."""
import time

from jobs.store import changed_records, mark_synced
from jobs.vendor import push

VENDOR_RPS = 10            # vendor API terms: 10 requests/second per API key
VENDOR_DAILY_QUOTA = 1_000_000   # vendor API terms: calls per UTC day
RUN_WINDOW_SECONDS = 6 * 3600    # must finish before the 06:00 business-day start


def main():
    started = time.monotonic()
    for record in changed_records():
        push(record)
        mark_synced(record["id"])
        time.sleep(1 / VENDOR_RPS)
        if time.monotonic() - started > RUN_WINDOW_SECONDS:
            raise SystemExit("sync overran the nightly window")


if __name__ == "__main__":
    main()
