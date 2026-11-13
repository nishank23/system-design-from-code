"""HTTP entry points. Each request borrows one pooled DB connection."""
from app.db import pool
from app.payments import charge


def get_order(order_id):
    # Two indexed reads; connection held ~20 ms (ops/metrics/2026-10-peak.json).
    with pool.connection() as conn:
        order = conn.execute("SELECT * FROM orders WHERE id = %s", (order_id,)).fetchone()
        items = conn.execute("SELECT * FROM order_items WHERE order_id = %s", (order_id,)).fetchall()
    return {"order": order, "items": items}


def checkout(cart):
    # The transaction stays open while the payment provider is called, so the
    # connection is held for the provider round trip (~300 ms) as well.
    with pool.connection() as conn:
        with conn.transaction():
            order_id = conn.execute("INSERT INTO orders (cart) VALUES (%s) RETURNING id", (cart["id"],)).fetchone()[0]
            receipt = charge(cart["total_cents"], idempotency_key=str(order_id))
            conn.execute("UPDATE orders SET receipt = %s WHERE id = %s", (receipt, order_id))
    return {"order_id": order_id}
