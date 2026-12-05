from flask import Flask, jsonify
from sqlalchemy import text

from .storage import engine

api = Flask(__name__)


@api.get("/stations/<int:station>")
def forecast(station):
    with engine.connect() as conn:
        reading = conn.execute(text("SELECT id, elevation, forecast FROM stations WHERE id = :station"),
                               {"station": station}).first()
    return jsonify(dict(reading._mapping)) if reading else ("missing", 404)
