import requests
from db import session, Order


def run():
    for customer in session.query(Customer).all():
        for page in range(1, 1000):
            rows = requests.get(f'https://erp.example.com/orders?c={customer.id}&p={page}').json()
            if not rows:
                break
            for r in rows:
                session.merge(Order(**r))
            session.commit()
