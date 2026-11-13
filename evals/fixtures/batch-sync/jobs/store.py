import sqlite3

DB_PATH = "/var/lib/batch-sync/state.sqlite"   # 30 GB today on a 100 GB volume


def changed_records():
    with sqlite3.connect(DB_PATH) as db:
        yield from db.execute("SELECT * FROM customers WHERE synced_at < updated_at")


def mark_synced(record_id):
    with sqlite3.connect(DB_PATH) as db:
        db.execute("UPDATE customers SET synced_at = CURRENT_TIMESTAMP WHERE id = ?", (record_id,))
