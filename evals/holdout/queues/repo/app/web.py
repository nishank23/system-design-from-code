from flask import Flask, request

from .tasks import send_welcome

app = Flask(__name__)


@app.post("/signups")
def signup():
    email = request.json["email"]
    send_welcome.delay(email)
    return {"ok": True}, 201
