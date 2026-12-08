import calendar
import uuid
from decimal import ROUND_HALF_UP, Decimal

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from account.models import CheckingAccount, CustodyAccount, PurchasedStock
from businessPartner.models import BankCard, Customer
from statementsTransactionHistory.models import Statement, Transaction
from stockMarket.market_data import MarketDataError
from stockMarket.models import Stock
from stockMarket.services import StockMarketService
from transactionmanagement.models import (
    AuditEvent,
    PaymentKind,
    PaymentOperation,
    StockTrade,
    TradeType,
)


def _one_month_later(moment):
    year = moment.year + (moment.month // 12)
    month = moment.month % 12 + 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)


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

    @staticmethod
    def _get_or_create_statement(*, account, now):
        """Return the open statement covering ``now``, creating one if needed."""

        account_type = ContentType.objects.get_for_model(account)
        open_statements = Statement.objects.select_for_update().filter(
            accountContentType=account_type,
            accountObjectId=account.pk,
            isClosed=False,
        )
        statement = open_statements.filter(startDate__lte=now, endDate__gte=now).first()
        if statement is not None:
            return statement
        if open_statements.exists():
            raise ValidationError(
                "An open statement exists but does not cover the current date. "
                "Ask staff to correct the statement period."
            )
        previous = Statement.objects.filter(
            accountContentType=account_type,
            accountObjectId=account.pk,
            successor__isnull=True,
        ).order_by("-endDate").first()
        return Statement.objects.create(
            accountContentType=account_type,
            accountObjectId=account.pk,
            startDate=now,
            endDate=_one_month_later(now),
            openingBalance=account.balance,
            closingBalance=account.balance,
            createdAt=now,
            predecessor=previous,
        )

    @classmethod
    def purchase_stock(cls, *, actor, customer: Customer, custody_account_id: int, isin: str,
                       quantity: int, confirm: bool, expected_price: Decimal | None = None,
                       request_id=None, gateway=None):
        request_id = request_id or uuid.uuid4()
        checking = None
        details = {
            "isin": isin,
            "quantity": quantity if isinstance(quantity, int) else str(quantity),
        }
        try:
            if not confirm:
                cls._audit(event="STOCK_PURCHASE", outcome="CANCELLED", actor=actor,
                           request_id=request_id, details=details)
                return False, "Stock purchase cancelled."
            if customer.is_deleted:
                raise ValidationError("Customer access is unavailable.")
            if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
                raise ValidationError("Quantity must be a whole number greater than zero.")
            isin = (isin or "").strip().upper()
            if not isin:
                raise ValidationError("Choose a stock to purchase.")
            if expected_price is not None and (
                not isinstance(expected_price, Decimal)
                or not expected_price.is_finite()
                or expected_price <= 0
            ):
                raise ValidationError("The displayed price is invalid.")

            with transaction.atomic():
                custody = CustodyAccount.objects.select_for_update().select_related(
                    "refCheckAcc"
                ).get(
                    pk=custody_account_id,
                    customerNumber=customer.customer_number,
                    isDeleted=False,
                )
                checking = CheckingAccount.objects.select_for_update().get(
                    pk=custody.refCheckAcc_id,
                    customerNumber=customer.customer_number,
                    isDeleted=False,
                )

                previous_operation = PaymentOperation.objects.filter(requestId=request_id).first()
                if previous_operation is not None:
                    try:
                        previous_trade = previous_operation.stockTrade
                    except StockTrade.DoesNotExist:
                        previous_trade = None
                    if previous_trade is not None and previous_trade.custodyAccount_id == custody.pk:
                        return True, "This stock purchase was already processed."
                    raise ValidationError("The request identifier is already in use.")

                stock = Stock.objects.select_for_update().get(isin=isin)
                now = timezone.now()
                trade_date = StockMarketService.trade_date(now)
                already_bought_today = StockTrade.objects.filter(
                    type=TradeType.BUY,
                    customerNumber=customer.customer_number,
                    isin=stock.isin,
                    tradeDate=trade_date,
                ).exists()
                if already_bought_today:
                    raise ValidationError("This stock has already been purchased today.")
                if not stock.hasQuantity(quantity):
                    raise ValidationError("The requested stock quantity is not available.")

                quote = StockMarketService.get_quote(stock.isin, gateway=gateway)
                if not quote.price.is_finite() or quote.price <= 0:
                    raise MarketDataError(f"No valid quote is available for {stock.isin}.")
                if expected_price is not None and quote.price != expected_price:
                    raise ValidationError(
                        "The price changed. Review the new quote and confirm again."
                    )
                if stock.price != quote.price or stock.quoteTimestamp != quote.quoted_at:
                    stock.updatePrice(quote.price, quote.quoted_at)
                    stock.save(update_fields=["price", "quoteTimestamp"])
                total = (quote.price * quantity).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                if not checking.canDebit(total):
                    raise ValidationError("Insufficient available funds.")

                statement = cls._get_or_create_statement(account=checking, now=now)

                checking.debit(total)
                checking.save(update_fields=["balance"])
                stock.decreaseQuantity(quantity)
                stock.save(update_fields=["quantity"])

                operation = PaymentOperation.objects.create(
                    kind=PaymentKind.TRADE_SETTLEMENT,
                    requestedAmount=total,
                    sourceIban=checking.iban,
                    sourceBic=customer.bank.bic,
                    executedAt=now,
                    requestId=request_id,
                )
                trade = StockTrade.objects.create(
                    type=TradeType.BUY,
                    quantity=quantity,
                    executionPrice=quote.price,
                    executedAt=now,
                    custodyAccount=custody,
                    stock=stock,
                    paymentOperation=operation,
                    customerNumber=customer.customer_number,
                    isin=stock.isin,
                    tradeDate=trade_date,
                )
                PurchasedStock.objects.create(
                    custody_account=custody,
                    stock=stock,
                    purchase_date=now,
                    purchase_price=quote.price,
                    purchase_quantity=quantity,
                    remaining_quantity=quantity,
                )
                posting = Transaction.objects.create(
                    id=str(uuid.uuid4()),
                    valueDate=now,
                    description=f"Stock purchase: {stock.name[:200]} ({stock.isin})"[:255],
                    amount=total,
                    paymentReference=str(operation.pk),
                    remittancePurpose=f"{quantity} x {stock.name[:200]} @ {quote.price}"[:255],
                    executionTimestamp=now,
                    sourceAcc=checking,
                    statement=statement,
                    paymentOperation=operation,
                )
                statement.debitCount += 1
                statement.totalDebit += total
                statement.closingBalance = checking.balance
                statement.save(
                    update_fields=["debitCount", "totalDebit", "closingBalance"]
                )
                cls._audit(
                    event="STOCK_PURCHASE",
                    outcome="SUCCESS",
                    actor=actor,
                    request_id=request_id,
                    account=checking,
                    details={
                        "transaction_id": posting.pk,
                        "trade_id": str(trade.pk),
                        "custody_account_id": custody.pk,
                        "isin": stock.isin,
                        "quantity": quantity,
                        "price": str(quote.price),
                        "total": str(total),
                    },
                )
            return True, "Stock purchase completed."
        except (ValidationError, MarketDataError, Stock.DoesNotExist,
                CustodyAccount.DoesNotExist, CheckingAccount.DoesNotExist) as exc:
            cls._audit(event="STOCK_PURCHASE", outcome="FAILED", actor=actor,
                       request_id=request_id, account=checking,
                       details={**details, "reason": str(exc)[:240]})
            return False, str(exc)
        except IntegrityError:
            existing = PaymentOperation.objects.filter(requestId=request_id).first()
            if existing is not None:
                try:
                    existing_trade = existing.stockTrade
                except StockTrade.DoesNotExist:
                    existing_trade = None
                if existing_trade is not None and (
                    existing_trade.custodyAccount.customerNumber
                    == customer.customer_number
                ):
                    return True, "This stock purchase was already processed."
            cls._audit(event="STOCK_PURCHASE", outcome="FAILED", actor=actor,
                       request_id=request_id, account=checking,
                       details={**details, "reason": "integrity_constraint"})
            return False, "The stock purchase could not be completed."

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
