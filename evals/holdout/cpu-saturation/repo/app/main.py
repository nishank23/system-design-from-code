import io

from flask import Flask, request, send_file
from PIL import Image

from .db import pool

app = Flask(__name__)


@app.post("/thumbnails")
def thumbnail():
    image = Image.open(request.files["image"].stream)
    image.thumbnail((256, 256), Image.LANCZOS)
    out = io.BytesIO()
    image.convert("RGB").save(out, "JPEG", quality=85)
    with pool.connection() as conn:
        conn.execute("INSERT INTO thumbnails (bytes) VALUES (%s)", (out.tell(),))
    out.seek(0)
    return send_file(out, mimetype="image/jpeg")
