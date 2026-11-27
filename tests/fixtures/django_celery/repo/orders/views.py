from django.http import JsonResponse

from orders.models import Order
from orders.tasks import send_receipt


def create_order(request):
    order = Order.objects.create(total=request.POST["total"])
    if request.POST.get("receipt"):
        send_receipt.delay(order.pk)
    return JsonResponse({"id": order.pk}, status=201)
