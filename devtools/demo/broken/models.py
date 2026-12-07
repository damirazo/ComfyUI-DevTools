from django.db import models


class Order(models.Model):
    key = models.CharField(max_length=64, unique=True)
    customer = models.ForeignKey("auth.User", on_delete=models.PROTECT)


class OrderLine(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE)
    sku = models.CharField(max_length=64)
