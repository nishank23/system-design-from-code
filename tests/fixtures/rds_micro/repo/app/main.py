from flask import Flask, jsonify
from sqlalchemy import text

from app.db import engine

app = Flask(__name__)


@app.get("/items/<int:item_id>")
def get_item(item_id):
    with engine.connect() as conn:
        row = conn.execute(text("SELECT id, name FROM items WHERE id = :id"), {"id": item_id}).one_or_none()
    return (jsonify(dict(row._mapping)), 200) if row else ("", 404)
