import uuid
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from account.models import CheckingAccount
from businessPartner.models import BankCard, Customer
from statementsTransactionHistory.models import Statement, Transaction
from transactionmanagement.models import AuditEvent, PaymentKind, PaymentOperation


class SimulatedCashDispenser:
    terminal_id = "SIM-ATM-001"

    def dispense(self, amount: Decimal) -> bool:
        """Simulation boundary; a real hardware adapter can replace this later."""
        return True


class TransactionManagementService:
    @staticmethod
    def _audit(*, event: str, outcome: str, actor, request_id, account=None, details=None):
        AuditEvent.objects.create(
            event_type=event,
            outcome=outcome,
            actor=actor if getattr(actor, "is_authenticated", False) else None,
            request_id=request_id,
            related_type=account.__class__.__name__ if account else "",
            related_id=str(account.pk) if account else "",
            details=details or {},
        )

    @classmethod
    def verify_card_pin(cls, *, card_id, customer: Customer, pin: str, actor):
        request_id = uuid.uuid4()
        with transaction.atomic():
            card = BankCard.objects.select_for_update().select_related("customer").filter(
                pk=card_id, customer=customer, is_active=True
            ).first()
            if card is None or card.customer.is_deleted:
                cls._audit(event="ATM_PIN_AUTH", outcome="REJECTED", actor=actor, request_id=request_id)
                return False
            if card.is_locked or not card.pin_hash:
                cls._audit(event="ATM_PIN_AUTH", outcome="REJECTED", actor=actor, request_id=request_id, details={"reason": "locked_or_unset"})
                return False
            if card.check_pin(pin):
                card.failed_pin_attempts = 0
                card.save(update_fields=["failed_pin_attempts"])
                cls._audit(event="ATM_PIN_AUTH", outcome="SUCCESS", actor=actor, request_id=request_id)
                return True
            card.failed_pin_attempts += 1
            if card.failed_pin_attempts >= 3:
                card.failed_pin_attempts = 3
                card.is_locked = True
            card.save(update_fields=["failed_pin_attempts", "is_locked"])
            cls._audit(event="ATM_PIN_AUTH", outcome="REJECTED", actor=actor, request_id=request_id, details={"reason": "incorrect_pin"})
            return False

    @classmethod
    def withdraw_cash(cls, *, actor, customer: Customer, card_id, pin: str, account_id: int,
                     bank_bic: str, amount: Decimal, confirm: bool, request_id=None, dispenser=None):
        dispenser = dispenser or SimulatedCashDispenser()
        request_id = request_id or uuid.uuid4()
        account = None
        try:
            if not confirm:
                cls._audit(event="ATM_WITHDRAWAL", outcome="CANCELLED", actor=actor, request_id=request_id)
                return False, "Withdrawal cancelled."
            if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal("0.01")):
                raise ValidationError("Enter a positive amount with at most two decimal places.")

            with transaction.atomic():
                card = BankCard.objects.select_for_update().select_related("customer").get(
                    pk=card_id, customer=customer, is_active=True
                )
                if customer.is_deleted or card.is_locked or not card.check_pin(pin):
                    raise ValidationError("Card authentication failed.")
                if customer.bank.bic != bank_bic:
                    raise ValidationError("Selected institution does not match your bank.")
                account = CheckingAccount.objects.select_for_update().get(
                    pk=account_id, customerNumber=customer.customer_number, isDeleted=False
                )
                account_type = ContentType.objects.get_for_model(account)
                already_posted = Transaction.objects.filter(
                    paymentOperation__requestId=request_id,
                    statement__accountContentType=account_type,
                    statement__accountObjectId=account.pk,
                ).exists()
                if already_posted:
                    return True, "This withdrawal was already processed."
                if not account.canDebit(amount):
                    raise ValidationError("Insufficient available funds.")

                now = timezone.now()
                account.debit(amount)
                account.save(update_fields=["balance"])
                statement = Statement.objects.select_for_update().filter(
                    accountContentType=account_type,
                    accountObjectId=account.pk, isClosed=False, startDate__lte=now, endDate__gte=now,
                ).get()
                operation = PaymentOperation.objects.create(
                    kind=PaymentKind.WITHDRAWAL, requestedAmount=amount, executedAt=now, requestId=request_id,
                )
                posting = Transaction.objects.create(
                    id=str(uuid.uuid4()), valueDate=now, description="ATM cash withdrawal", amount=amount,
                    paymentReference=str(operation.pk), remittancePurpose="Cash withdrawal",
                    executionTimestamp=now, sourceAcc=account, statement=statement,
                    paymentOperation=operation, terminalId=dispenser.terminal_id,
                )
                statement.debitCount += 1
                statement.totalDebit += amount
                statement.closingBalance = account.balance
                statement.save(update_fields=["debitCount", "totalDebit", "closingBalance"])
                if not dispenser.dispense(amount):
                    raise RuntimeError("Cash payout failed.")
                cls._audit(event="ATM_WITHDRAWAL", outcome="SUCCESS", actor=actor,
                           request_id=request_id, account=account, details={"transaction_id": posting.pk})
            return True, "Cash withdrawal completed."
        except (ValidationError, BankCard.DoesNotExist, CheckingAccount.DoesNotExist,
                Statement.DoesNotExist, Statement.MultipleObjectsReturned, RuntimeError) as exc:
            cls._audit(event="ATM_WITHDRAWAL", outcome="FAILED", actor=actor, request_id=request_id,
                       account=account, details={"reason": str(exc)[:240]})
            return False, str(exc)
        except IntegrityError:
            account_type = ContentType.objects.get_for_model(CheckingAccount)
            if account is not None and Transaction.objects.filter(
                paymentOperation__requestId=request_id,
                statement__accountContentType=account_type,
                statement__accountObjectId=account.pk,
            ).exists():
                return True, "This withdrawal was already processed."
            cls._audit(event="ATM_WITHDRAWAL", outcome="FAILED", actor=actor, request_id=request_id,
                       account=account, details={"reason": "integrity_constraint"})
            return False, "The withdrawal could not be completed."
