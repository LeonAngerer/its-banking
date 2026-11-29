from datetime import datetime
from decimal import Decimal

from django.db import models


class Stock(models.Model):
    name = models.CharField(max_length=255)
    price = models.DecimalField(max_digits=15, decimal_places=4)
    quantity = models.PositiveIntegerField()
    isin = models.CharField(max_length=12, unique=True)
    quoteTimestamp = models.DateTimeField(null=True, blank=True)

    def hasQuantity(self, quantity: int) -> bool:
        ...

    def decreaseQuantity(self, quantity: int) -> None:
        ...

    def updatePrice(self, price: Decimal, at: datetime) -> None:
        ...

    def __str__(self) -> str:
        return f"{self.name} ({self.isin})"
