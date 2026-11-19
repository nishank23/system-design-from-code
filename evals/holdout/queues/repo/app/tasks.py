import os

import requests
from celery import Celery

celery = Celery("mailer", broker=os.environ["REDIS_URL"])


@celery.task(acks_late=True)
def send_welcome(email):
    # The provider call is synchronous: the worker slot waits for it.
    requests.post("https://api.mail.example.com/v1/send", json={"to": email, "template": "welcome"}, timeout=10)
