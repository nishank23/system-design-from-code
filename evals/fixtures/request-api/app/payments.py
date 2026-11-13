import os

import requests

# Contract with the payment provider (order form 2026-03, section 4.2):
# 100 charge requests per second per merchant account; excess returns HTTP 429.
PAYMENT_RPS_LIMIT = 100
PAYMENT_URL = os.environ.get("PAYMENT_URL", "https://payments.example.com/v1/charges")


def charge(amount_cents, idempotency_key):
    response = requests.post(PAYMENT_URL, json={"amount": amount_cents},
                             headers={"Idempotency-Key": idempotency_key}, timeout=5)
    response.raise_for_status()
    return response.json()["receipt_id"]
