import uuid
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from account.models import CheckingAccount
from businessPartner.models import BankCard, Customer
from statementsTransactionHistory.models import Statement, Transaction
from statementsTransactionHistory.services import StatementService
from transactionmanagement.models import AuditEvent, PaymentKind, PaymentOperation, WithdrawalChannel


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
    def withdraw_cash(cls, *, actor, customer: Customer, account_id: int,
                     amount: Decimal, request_id=None, channel=WithdrawalChannel.ATM,
                     bank_bic=None, payout_confirmed=True, cancelled=False, dispenser=None):
        dispenser = dispenser or SimulatedCashDispenser()
        request_id = request_id or uuid.uuid4()
        event = "OFFICE_WITHDRAWAL" if channel == WithdrawalChannel.OFFICE else "ATM_WITHDRAWAL"
        account = None
        try:
            if not payout_confirmed:
                cls._audit(event=event, outcome="CANCELLED" if cancelled else "FAILED", actor=actor,
                           request_id=request_id, details={"reason": "cancelled" if cancelled else "cash_handover_not_confirmed"})
                return False, "Cash handover was not confirmed."
            if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal("0.01")):
                raise ValidationError("Enter a positive amount with at most two decimal places.")

            with transaction.atomic():
                if customer.is_deleted:
                    raise ValidationError("Customer is unavailable.")
                if channel == WithdrawalChannel.ATM and customer.bank.bic != bank_bic:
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
                statement = StatementService.ensure_monthly_statement(account, at=now, actor=actor)
                account.debit(amount)
                account.save(update_fields=["balance"])
                operation = PaymentOperation.objects.create(
                    kind=PaymentKind.WITHDRAWAL, channel=channel, requestedAmount=amount, executedAt=now, requestId=request_id,
                )
                posting = Transaction.objects.create(
                    id=str(uuid.uuid4()), valueDate=now, description=f"{channel.title()} cash withdrawal", amount=amount,
                    paymentReference=str(operation.pk), remittancePurpose="Cash withdrawal",
                    executionTimestamp=now, sourceAcc=account, statement=statement,
                    paymentOperation=operation, terminalId=dispenser.terminal_id if channel == WithdrawalChannel.ATM else None,
                )
                statement.addTransaction(posting)
                if channel == WithdrawalChannel.ATM and not dispenser.dispense(amount):
                    raise RuntimeError("Cash payout failed.")
                cls._audit(event=event, outcome="SUCCESS", actor=actor,
                           request_id=request_id, account=account, details={"transaction_id": posting.pk})
            return True, "Cash withdrawal completed."
        except (ValidationError, CheckingAccount.DoesNotExist,
                Statement.DoesNotExist, Statement.MultipleObjectsReturned, RuntimeError) as exc:
            cls._audit(event=event, outcome="FAILED", actor=actor, request_id=request_id,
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
            cls._audit(event=event, outcome="FAILED", actor=actor, request_id=request_id,
                       account=account, details={"reason": "integrity_constraint"})
            return False, "The withdrawal could not be completed."
