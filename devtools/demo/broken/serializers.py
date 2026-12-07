from rest_framework import serializers

from .models import Order


class OrderSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source="customer.username", read_only=True)
    key = serializers.CharField(max_length=64)

    class Meta:
        model = Order
        fields = ("id", "key", "customer", "name")
