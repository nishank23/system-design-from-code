from flask import Flask, jsonify, request
from sqlalchemy import text

from app.db import engine

app = Flask(__name__)

SEARCH = text(
    "SELECT p.id, p.name, p.price, AVG(r.stars) AS rating FROM products p "
    "LEFT JOIN reviews r ON r.product_id = p.id WHERE p.name ILIKE :term "
    "GROUP BY p.id ORDER BY rating DESC NULLS LAST LIMIT 50"
)


@app.get("/catalog/search")
def search_catalog():
    term = request.args.get("q", "")
    with engine.connect() as conn:
        rows = conn.execute(SEARCH, {"term": f"%{term}%"}).all()
    return jsonify([dict(row._mapping) for row in rows])


@app.get("/orders/<int:order_id>")
def get_order(order_id):
    with engine.connect() as conn:
        row = conn.execute(text("SELECT * FROM orders WHERE id = :id"), {"id": order_id}).one_or_none()
    return (jsonify(dict(row._mapping)), 200) if row else ("", 404)


@app.post("/orders")
def create_order():
    body = request.get_json()
    with engine.begin() as conn:
        order_id = conn.execute(text("INSERT INTO orders (customer_id, total) VALUES (:c, :t) RETURNING id"),
                                {"c": body["customer_id"], "t": body["total"]}).scalar_one()
        conn.execute(text("INSERT INTO order_events (order_id, kind) VALUES (:id, 'created')"), {"id": order_id})
    return jsonify({"id": order_id}), 201
