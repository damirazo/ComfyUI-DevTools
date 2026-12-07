import math

from rest_framework import viewsets

from .models import Order, OrderLine
from .serializers import OrderSerializer


class Orders(viewsets.ModelViewSet):
    serializer_class = OrderSerializer
    queryset = Order.objects.all()

    def perform_create(self, serializer):
        order = serializer.save()
        for item in self.request.data["items"]:
            OrderLine.objects.create(order=order, **item)
