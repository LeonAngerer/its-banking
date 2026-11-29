import uuid
from decimal import Decimal

from django.db import models


class PaymentKind(models.TextChoices):
    TRANSFER = "TRANSFER", "Transfer"
    DEPOSIT = "DEPOSIT", "Deposit"
    WITHDRAWAL = "WITHDRAWAL", "Withdrawal"
    TRADE_SETTLEMENT = "TRADE_SETTLEMENT", "Trade settlement"


class TradeType(models.TextChoices):
    BUY = "BUY", "Buy"
    SELL = "SELL", "Sell"


class PaymentOperation(models.Model):
    """Immutable record of a completed financial operation."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=20, choices=PaymentKind.choices)
    requestedAmount = models.DecimalField(max_digits=15, decimal_places=2)
    sourceIban = models.CharField(max_length=34, null=True, blank=True)
    targetIban = models.CharField(max_length=34, null=True, blank=True)
    sourceBic = models.CharField(max_length=11, null=True, blank=True)
    targetBic = models.CharField(max_length=11, null=True, blank=True)
    executedAt = models.DateTimeField()


class StockTrade(models.Model):
    """Immutable history of a completed buy or sell execution."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    type = models.CharField(max_length=4, choices=TradeType.choices)
    quantity = models.PositiveIntegerField()
    executionPrice = models.DecimalField(max_digits=15, decimal_places=4)
    executedAt = models.DateTimeField()
    custodyAccount = models.ForeignKey(
        "account.CustodyAccount",
        on_delete=models.PROTECT,
        related_name="stock_trades",
    )
    stock = models.ForeignKey(
        "stockMarket.Stock",
        on_delete=models.PROTECT,
        related_name="trades",
    )
    paymentOperation = models.OneToOneField(
        PaymentOperation,
        on_delete=models.PROTECT,
        related_name="stockTrade",
    )

    def getTotalValue(self) -> Decimal:
        ...
