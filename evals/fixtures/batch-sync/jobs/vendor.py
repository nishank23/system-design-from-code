import requests


def push(record):
    requests.post("https://crm.example.com/v2/contacts", json=record, timeout=10).raise_for_status()
