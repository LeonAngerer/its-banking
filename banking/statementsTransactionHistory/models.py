from datetime import datetime
from decimal import Decimal

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models


class Statement(models.Model):
    accountContentType = models.ForeignKey(
        ContentType,
        on_delete=models.PROTECT,
        related_name="account_statements",
    )
    accountObjectId = models.PositiveBigIntegerField()
    account = GenericForeignKey("accountContentType", "accountObjectId")

    startDate = models.DateTimeField()
    endDate = models.DateTimeField()
    openingBalance = models.DecimalField(max_digits=15, decimal_places=2)
    closingBalance = models.DecimalField(max_digits=15, decimal_places=2)
    creditCount = models.PositiveIntegerField(default=0)
    totalCredit = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal("0.00"))
    debitCount = models.PositiveIntegerField(default=0)
    totalDebit = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal("0.00"))
    createdAt = models.DateTimeField()
    isClosed = models.BooleanField(default=False)
    predecessor = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="successor",
    )

    def containsValueDate(self, date: datetime) -> bool:
        return self.startDate <= date <= self.endDate

    def addTransaction(self, tx: "Transaction") -> None:
        if self.isClosed:
            raise ValidationError("Cannot add a transaction to a closed statement.")
        if tx.statement_id != self.pk or not self.containsValueDate(tx.valueDate):
            raise ValidationError("Transaction does not belong to this statement period.")
        if tx.isDebit():
            self.debitCount += 1
            self.totalDebit += tx.amount
        else:
            self.creditCount += 1
            self.totalCredit += tx.amount
        self.closingBalance = self.calculateClosingBalance()
        self.save(update_fields=["debitCount", "totalDebit", "creditCount", "totalCredit", "closingBalance"])

    def calculateClosingBalance(self) -> Decimal:
        credits = Decimal("0.00")
        debits = Decimal("0.00")
        for tx in self.transactions.all():
            if tx.isCredit():
                credits += tx.amount
            else:
                debits += tx.amount
        return self.openingBalance + credits - debits

    def close(self) -> None:
        if self.isClosed:
            return
        calculated = self.calculateClosingBalance()
        if calculated != self.closingBalance:
            raise ValidationError("Statement closing balance does not match its postings.")
        self.isClosed = True
        self.save(update_fields=["isClosed"])


class Transaction(models.Model):
    id = models.CharField(max_length=255, primary_key=True)
    valueDate = models.DateTimeField()
    description = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=15, decimal_places=2)
    paymentReference = models.CharField(max_length=255)
    remittancePurpose = models.CharField(max_length=255)
    executionTimestamp = models.DateTimeField()
    terminalId = models.CharField(max_length=80, null=True, blank=True)

    sourceAccContentType = models.ForeignKey(
        ContentType,
        on_delete=models.PROTECT,
        related_name="source_transactions",
        null=True,
        blank=True,
    )
    sourceAccObjectId = models.PositiveBigIntegerField(null=True, blank=True)
    sourceAcc = GenericForeignKey("sourceAccContentType", "sourceAccObjectId")

    targetAccContentType = models.ForeignKey(
        ContentType,
        on_delete=models.PROTECT,
        related_name="target_transactions",
        null=True,
        blank=True,
    )
    targetAccObjectId = models.PositiveBigIntegerField(null=True, blank=True)
    targetAcc = GenericForeignKey("targetAccContentType", "targetAccObjectId")

    iban = models.CharField(max_length=34, null=True, blank=True)
    bic = models.CharField(max_length=11, null=True, blank=True)
    statement = models.ForeignKey(
        Statement,
        on_delete=models.PROTECT,
        related_name="transactions",
    )
    paymentOperation = models.ForeignKey(
        "transactionmanagement.PaymentOperation",
        on_delete=models.PROTECT,
        related_name="transactions",
    )

    def isCredit(self) -> bool:
        account = self.statement.account
        source_matches = self.sourceAcc is not None and self.sourceAcc == account
        target_matches = self.targetAcc is not None and self.targetAcc == account
        if source_matches == target_matches:
            raise ValueError("Transaction must match exactly one statement account side.")
        return target_matches

    def isDebit(self) -> bool:
        return not self.isCredit()
