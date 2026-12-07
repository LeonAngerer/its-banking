import uuid
from datetime import date
from decimal import Decimal

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F, Q


class StandingOrder(models.Model):
    """A recurring transfer instruction; it does not execute a transfer itself."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    srcAcc = models.ForeignKey(
        "account.CheckingAccount",
        on_delete=models.PROTECT,
        related_name="standing_orders",
    )
    # Account is abstract. GenericForeignKey permits the two supported target
    # types while clean() below explicitly rejects custody/other account types.
    targetContentType = models.ForeignKey(
        ContentType,
        on_delete=models.PROTECT,
        limit_choices_to=Q(
            app_label="account",
            model__in=("checkingaccount", "savingsaccount"),
        ),
    )
    targetObjectId = models.PositiveBigIntegerField()
    targetAcc = GenericForeignKey("targetContentType", "targetObjectId")

    amount = models.DecimalField(max_digits=15, decimal_places=2)
    frequency = models.PositiveIntegerField(help_text="Interval in months (minimum 1).")
    nextExecDate = models.DateField()
    endDate = models.DateField(null=True, blank=True)
    isActive = models.BooleanField(default=True)
    firstExecDate = models.DateField()

    class Meta:
        indexes = [
            models.Index(fields=("targetContentType", "targetObjectId")),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=Decimal("0.00")),
                name="standing_order_amount_positive",
            ),
            models.CheckConstraint(
                condition=Q(frequency__gte=1),
                name="standing_order_frequency_months_gte_1",
            ),
            models.CheckConstraint(
                condition=Q(nextExecDate__gte=F("firstExecDate")),
                name="standing_order_next_after_first",
            ),
            models.CheckConstraint(
                condition=Q(endDate__isnull=True) | Q(endDate__gte=F("firstExecDate")),
                name="standing_order_end_after_first",
            ),
        ]

    def clean(self):
        super().clean()
        errors = {}

        source = self.srcAcc if self.srcAcc_id else None
        if source and source.isDeleted:
            errors["srcAcc"] = "The source checking account is no longer active."

        target = self.targetAcc if self.targetContentType_id and self.targetObjectId else None
        if target is None:
            errors["targetAcc"] = "Select an eligible checking or savings account."
        else:
            from account.models import CheckingAccount, SavingsAccount
            from businessPartner.models import Customer

            if not isinstance(target, (CheckingAccount, SavingsAccount)):
                errors["targetAcc"] = "A standing order cannot target a custody account."
            elif target.isDeleted:
                errors["targetAcc"] = "The target account is no longer active."
            elif source:
                if isinstance(target, CheckingAccount) and target.pk == source.pk:
                    errors["targetAcc"] = "Source and target account must be different."
                else:
                    source_owner = Customer.objects.filter(
                        customer_number=source.customerNumber,
                        is_deleted=False,
                    ).first()
                    target_owner = Customer.objects.filter(
                        customer_number=target.customerNumber,
                        is_deleted=False,
                    ).first()
                    if source_owner is None or target_owner is None:
                        errors["targetAcc"] = "The source or target account has no active customer."
                    elif source_owner.bank_id != target_owner.bank_id:
                        errors["targetAcc"] = "The target account must belong to the same bank."

                if isinstance(target, SavingsAccount) and target.refCheckAcc_id != source.pk:
                    errors["targetAcc"] = (
                        "The selected savings account must reference the source checking account."
                    )

        if self.amount is not None and self.amount <= Decimal("0.00"):
            errors["amount"] = "The amount must be greater than zero."
        if self.frequency is not None and self.frequency < 1:
            errors["frequency"] = "The frequency must be at least one month."
        if self.firstExecDate and self.nextExecDate and self.nextExecDate < self.firstExecDate:
            errors["nextExecDate"] = "The next execution date cannot be before the first date."
        if self.endDate and self.firstExecDate and self.endDate < self.firstExecDate:
            errors["endDate"] = "The end date cannot be before the first execution date."

        if errors:
            raise ValidationError(errors)

    def isDue(self, on: date) -> bool:
        """Return whether this active order is due on the supplied date."""
        return (
            self.isActive
            and self.nextExecDate <= on
            and (self.endDate is None or on <= self.endDate)
        )

    def changeSchedule(
        self,
        amount: Decimal,
        frequency: int,
        nextDate: date,
        endDate: date | None = None,
    ) -> None:
        self.amount = amount
        self.frequency = frequency
        self.nextExecDate = nextDate
        self.endDate = endDate
        self.full_clean()
        self.save(update_fields=("amount", "frequency", "nextExecDate", "endDate"))

    def activate(self) -> None:
        self.isActive = True
        self.save(update_fields=("isActive",))

    def deactivate(self) -> None:
        self.isActive = False
        self.save(update_fields=("isActive",))

    def advanceNextExecution(self, nextDate: date) -> None:
        self.nextExecDate = nextDate
        self.full_clean()
        self.save(update_fields=("nextExecDate",))

    def __str__(self) -> str:
        return f"Standing order {self.id}: {self.amount} every {self.frequency} month(s)"
