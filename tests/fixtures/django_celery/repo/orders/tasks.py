from shop.celery import app


@app.task
def send_receipt(order_id):
    from orders.models import Order
    from orders.mail import render_and_send

    render_and_send(Order.objects.get(pk=order_id))
