from django.db import transaction
from rest_framework import mixins, viewsets
from rest_framework.exceptions import ValidationError

from .models import Order, OrderLine
from .serializers import OrderSerializer


class Orders(mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin,
             viewsets.GenericViewSet):
    serializer_class = OrderSerializer
    queryset = Order.objects.select_related("customer")

    @transaction.atomic
    def perform_create(self, serializer):
        items = self.request.data.get("items")
        if not items:
            raise ValidationError("Items required")
        order, created = Order.objects.get_or_create(
            key=serializer.validated_data["key"],
            defaults={"customer": serializer.validated_data["customer"]},
        )
        if created:
            for item in items:
                OrderLine.objects.create(order=order, sku=item["sku"])
        serializer.instance = order
