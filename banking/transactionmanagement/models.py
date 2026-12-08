import uuid
from decimal import ROUND_HALF_UP, Decimal

from django.db import models
from django.conf import settings


class PaymentKind(models.TextChoices):
    TRANSFER = "TRANSFER", "Transfer"
    DEPOSIT = "DEPOSIT", "Deposit"
    WITHDRAWAL = "WITHDRAWAL", "Withdrawal"
    TRADE_SETTLEMENT = "TRADE_SETTLEMENT", "Trade settlement"


class TradeType(models.TextChoices):
    BUY = "BUY", "Buy"
    SELL = "SELL", "Sell"


class WithdrawalChannel(models.TextChoices):
    ATM = "ATM", "ATM"
    OFFICE = "OFFICE", "Office"


class PaymentOperation(models.Model):
    """Immutable record of a completed financial operation."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=20, choices=PaymentKind.choices)
    channel = models.CharField(max_length=10, choices=WithdrawalChannel.choices, null=True, blank=True)
    requestedAmount = models.DecimalField(max_digits=15, decimal_places=2)
    sourceIban = models.CharField(max_length=34, null=True, blank=True)
    targetIban = models.CharField(max_length=34, null=True, blank=True)
    sourceBic = models.CharField(max_length=11, null=True, blank=True)
    targetBic = models.CharField(max_length=11, null=True, blank=True)
    executedAt = models.DateTimeField()
    requestId = models.UUIDField(default=uuid.uuid4, editable=False, null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["requestId"], condition=models.Q(requestId__isnull=False), name="unique_payment_request_id")]


class AuditEvent(models.Model):
    event_type = models.CharField(max_length=80)
    outcome = models.CharField(max_length=20)
    created_at = models.DateTimeField(auto_now_add=True)
    request_id = models.UUIDField(default=uuid.uuid4, db_index=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    related_type = models.CharField(max_length=100, blank=True)
    related_id = models.CharField(max_length=100, blank=True)
    details = models.JSONField(default=dict, blank=True)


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
    # Denormalised snapshots so the daily BUY rule can be enforced by the database.
    customerNumber = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    isin = models.CharField(max_length=12, blank=True)
    tradeDate = models.DateField(null=True, blank=True, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["customerNumber", "isin", "tradeDate"],
                condition=models.Q(
                    type=TradeType.BUY,
                    customerNumber__isnull=False,
                    tradeDate__isnull=False,
                ),
                name="unique_daily_stock_buy_per_customer_isin",
            )
        ]

    def getTotalValue(self) -> Decimal:
        return (self.executionPrice * self.quantity).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
