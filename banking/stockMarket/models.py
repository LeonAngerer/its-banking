from datetime import datetime
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models


class Stock(models.Model):
    name = models.CharField(max_length=255)
    price = models.DecimalField(max_digits=15, decimal_places=4)
    quantity = models.PositiveIntegerField()
    isin = models.CharField(max_length=12, unique=True)
    quoteTimestamp = models.DateTimeField(null=True, blank=True)

    def hasQuantity(self, quantity: int) -> bool:
        return isinstance(quantity, int) and quantity > 0 and self.quantity >= quantity

    def decreaseQuantity(self, quantity: int) -> None:
        if not self.hasQuantity(quantity):
            raise ValidationError("The requested stock quantity is not available.")
        self.quantity -= quantity

    def increaseQuantity(self, quantity: int) -> None:
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise ValidationError("Quantity must be a whole number greater than zero.")
        self.quantity += quantity

    def updatePrice(self, price: Decimal, at: datetime) -> None:
        if not price.is_finite() or price <= 0:
            raise ValidationError("A stock price must be a positive number.")
        self.price = price
        self.quoteTimestamp = at

    def __str__(self) -> str:
        return f"{self.name} ({self.isin})"
