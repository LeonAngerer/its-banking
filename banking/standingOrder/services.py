import uuid
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import DatabaseError, transaction

from account.models import CheckingAccount, SavingsAccount
from businessPartner.models import Customer
from transactionmanagement.models import AuditEvent

from .models import StandingOrder


class StandingOrderService:
    """Creates standing-order instructions. It deliberately does not execute transfers."""

    @staticmethod
    def _audit(*, actor, request_id, outcome, details=None, order=None):
        AuditEvent.objects.create(
            event_type="STANDING_ORDER_CREATE",
            outcome=outcome,
            actor=actor,
            request_id=request_id,
            related_type="StandingOrder" if order else "",
            related_id=str(order.pk) if order else "",
            details=details or {},
        )

    @staticmethod
    def _validation_text(exc):
        if isinstance(exc, ValidationError):
            if hasattr(exc, "message_dict"):
                return "; ".join(
                    f"{field}: {', '.join(messages)}"
                    for field, messages in exc.message_dict.items()
                )[:240]
            return "; ".join(str(message) for message in exc.messages)[:240]
        return str(exc)[:240]

    @classmethod
    def create_order(
        cls,
        *,
        actor,
        customer: Customer,
        source_account_id: int,
        target_account_type: str,
        target_account_id: int,
        amount: Decimal,
        frequency: int,
        first_exec_date,
        end_date=None,
    ) -> StandingOrder:
        request_id = uuid.uuid4()
        order = None
        try:
            with transaction.atomic():
                active_customer = Customer.objects.select_for_update().get(
                    pk=customer.pk,
                    is_deleted=False,
                )
                source = CheckingAccount.objects.select_for_update().filter(
                    pk=source_account_id,
                    customerNumber=active_customer.customer_number,
                    isDeleted=False,
                ).first()
                if source is None:
                    raise ValidationError("The selected source checking account is not available to you.")

                target_models = {
                    "checking": CheckingAccount,
                    "savings": SavingsAccount,
                }
                target_model = target_models.get(target_account_type)
                if target_model is None:
                    raise ValidationError("Only checking or savings accounts can be selected as target.")

                same_bank_customer_numbers = Customer.objects.filter(
                    bank=active_customer.bank,
                    is_deleted=False,
                ).values_list("customer_number", flat=True)
                target = target_model.objects.select_for_update().filter(
                    pk=target_account_id,
                    customerNumber__in=same_bank_customer_numbers,
                    isDeleted=False,
                ).first()
                if target is None:
                    raise ValidationError("The selected target account is unavailable or belongs to another bank.")

                if isinstance(target, CheckingAccount) and target.pk == source.pk:
                    raise ValidationError("Source and target account must be different.")
                if isinstance(target, SavingsAccount) and target.refCheckAcc_id != source.pk:
                    raise ValidationError(
                        "The selected savings account must reference the source checking account."
                    )
                if not amount.is_finite() or amount <= Decimal("0.00"):
                    raise ValidationError("The amount must be greater than zero.")
                if amount != amount.quantize(Decimal("0.01")):
                    raise ValidationError("The amount may contain no more than two decimal places.")
                if frequency < 1:
                    raise ValidationError("The frequency must be at least one month.")
                if end_date is not None and end_date < first_exec_date:
                    raise ValidationError("The end date cannot be before the first execution date.")

                order = StandingOrder(
                    srcAcc=source,
                    targetContentType=ContentType.objects.get_for_model(target),
                    targetObjectId=target.pk,
                    amount=amount,
                    frequency=frequency,
                    firstExecDate=first_exec_date,
                    nextExecDate=first_exec_date,
                    endDate=end_date,
                    isActive=True,
                )
                order.full_clean()
                order.save(force_insert=True)

                # The order and its successful audit record are committed together.
                cls._audit(
                    actor=actor,
                    request_id=request_id,
                    outcome="SUCCESS",
                    order=order,
                    details={
                        "source_account_id": source.pk,
                        "target_account_type": target_account_type,
                        "target_account_id": target.pk,
                        "amount": str(amount),
                        "frequency_months": frequency,
                        "first_execution_date": first_exec_date.isoformat(),
                        "end_date": end_date.isoformat() if end_date else None,
                        "transfer_executed": False,
                    },
                )
            return order

        except (ValidationError, ObjectDoesNotExist, ValueError, TypeError, DatabaseError) as exc:
            # This audit write is deliberately outside the rolled-back transaction.
            cls._audit(
                actor=actor,
                request_id=request_id,
                outcome="REJECTED" if isinstance(exc, ValidationError) else "FAILED",
                details={"reason": cls._validation_text(exc), "transfer_executed": False},
            )
            if isinstance(exc, ValidationError):
                raise
            raise ValidationError("The standing order could not be saved. Check the entered details.") from exc
