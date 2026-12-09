import uuid
from decimal import ROUND_HALF_UP, Decimal

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from account.models import CheckingAccount, CustodyAccount, PurchasedStock, SavingsAccount
from businessPartner.models import BankCard, Customer
from statementsTransactionHistory.models import Statement, Transaction
from statementsTransactionHistory.services import StatementService
from stockMarket.market_data import MarketDataError
from stockMarket.models import Stock
from stockMarket.services import StockMarketService
from transactionmanagement.audit import AuditService
from transactionmanagement.models import (
    WithdrawalChannel,
    PaymentKind,
    PaymentOperation,
    StockTrade,
    TradeType,
)


class SimulatedCashDispenser:
    terminal_id = "SIM-ATM-001"

    def dispense(self, amount: Decimal) -> bool:
        """Simulation boundary; a real hardware adapter can replace this later."""
        return True


class TransactionManagementService:
    @staticmethod
    def _audit(*, event: str, outcome: str, actor, request_id, account=None, details=None):
        return AuditService.record(
            event=event,
            outcome=outcome,
            actor=actor,
            request_id=request_id,
            account=account,
            details=details,
        )

    @classmethod
    def buyStock(cls, **kwargs):
        """Diagram-aligned alias for ``purchase_stock`` (additive, no duplicate logic)."""

        return cls.purchase_stock(**kwargs)

    @classmethod
    def sellStock(cls, **kwargs):
        """Diagram-aligned alias for ``sell_stock`` (additive, no duplicate logic)."""

        return cls.sell_stock(**kwargs)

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

                statement = StatementService.get_or_create_open_statement(
                    checking, now, for_update=True
                )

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
                StatementService.record_debit(
                    statement, amount=total, closing_balance=checking.balance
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
    def sell_stock(cls, *, actor, customer: Customer, custody_account_id: int, isin: str,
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
                cls._audit(event="STOCK_SALE", outcome="CANCELLED", actor=actor,
                           request_id=request_id, details=details)
                return False, "Stock sale cancelled."
            if customer.is_deleted:
                raise ValidationError("Customer access is unavailable.")
            if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
                raise ValidationError("Quantity must be a whole number greater than zero.")
            isin = (isin or "").strip().upper()
            if not isin:
                raise ValidationError("Choose a stock to sell.")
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
                    if (
                        previous_trade is not None
                        and previous_trade.type == TradeType.SELL
                        and previous_trade.custodyAccount_id == custody.pk
                    ):
                        return True, "This stock sale was already processed."
                    raise ValidationError("The request identifier is already in use.")

                stock = Stock.objects.select_for_update().get(isin=isin)
                lots = list(
                    PurchasedStock.objects.select_for_update().filter(
                        custody_account=custody,
                        stock=stock,
                        remaining_quantity__gt=0,
                    ).order_by("purchase_date", "id")
                )
                if sum(lot.remaining_quantity for lot in lots) < quantity:
                    raise ValidationError(
                        "You do not hold enough shares of this stock to sell."
                    )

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

                now = timezone.now()
                trade_date = StockMarketService.trade_date(now)
                statement = StatementService.get_or_create_open_statement(
                    checking, now, for_update=True
                )

                checking.credit(total)
                checking.save(update_fields=["balance"])
                stock.increaseQuantity(quantity)
                stock.save(update_fields=["quantity"])

                operation = PaymentOperation.objects.create(
                    kind=PaymentKind.TRADE_SETTLEMENT,
                    requestedAmount=total,
                    targetIban=checking.iban,
                    targetBic=customer.bank.bic,
                    executedAt=now,
                    requestId=request_id,
                )
                trade = StockTrade.objects.create(
                    type=TradeType.SELL,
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
                remaining = quantity
                reduced_lot_ids = []
                for lot in lots:
                    if remaining <= 0:
                        break
                    take = min(remaining, lot.remaining_quantity)
                    lot.reduceQuantity(take)
                    lot.save(update_fields=["remaining_quantity"])
                    reduced_lot_ids.append(lot.pk)
                    remaining -= take
                if remaining > 0:
                    raise ValidationError("Not enough shares are available.")

                posting = Transaction.objects.create(
                    id=str(uuid.uuid4()),
                    valueDate=now,
                    description=f"Stock sale: {stock.name[:200]} ({stock.isin})"[:255],
                    amount=total,
                    paymentReference=str(operation.pk),
                    remittancePurpose=f"{quantity} x {stock.name[:200]} @ {quote.price}"[:255],
                    executionTimestamp=now,
                    targetAcc=checking,
                    statement=statement,
                    paymentOperation=operation,
                )
                StatementService.record_credit(
                    statement, amount=total, closing_balance=checking.balance
                )
                cls._audit(
                    event="STOCK_SALE",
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
                        "lot_ids": reduced_lot_ids,
                    },
                )
            return True, "Stock sale completed."
        except (ValidationError, MarketDataError, Stock.DoesNotExist,
                CustodyAccount.DoesNotExist, CheckingAccount.DoesNotExist) as exc:
            cls._audit(event="STOCK_SALE", outcome="FAILED", actor=actor,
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
                if (
                    existing_trade is not None
                    and existing_trade.type == TradeType.SELL
                    and existing_trade.custodyAccount.customerNumber
                    == customer.customer_number
                ):
                    return True, "This stock sale was already processed."
            cls._audit(event="STOCK_SALE", outcome="FAILED", actor=actor,
                       request_id=request_id, account=checking,
                       details={**details, "reason": "integrity_constraint"})
            return False, "The stock sale could not be completed."

    @classmethod
    def transfer(cls, *, actor, customer: Customer, source_type: str, source_id: int,
                 target_type: str, target_id: int, amount: Decimal, reference: str = "",
                 request_id=None):
        """Transfer funds between eligible same-bank cash accounts atomically."""
        request_id = request_id or uuid.uuid4()
        source = target = None
        event = "ACCOUNT_TRANSFER"
        try:
            if not isinstance(amount, Decimal) or not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal("0.01")):
                raise ValidationError("Enter a positive amount with at most two decimal places.")
            model_by_type = {"checking": CheckingAccount, "savings": SavingsAccount}
            if source_type not in model_by_type or target_type not in model_by_type:
                raise ValidationError("Choose eligible cash accounts.")
            if not actor.is_authenticated or customer.user_id != actor.pk:
                raise ValidationError("Customer access is unavailable.")

            with transaction.atomic():
                customer = Customer.objects.select_for_update().get(pk=customer.pk, user=actor, is_deleted=False)
                source_model, target_model = model_by_type[source_type], model_by_type[target_type]
                account_specs = sorted(
                    ((source_model, source_id), (target_model, target_id)),
                    key=lambda pair: (pair[0]._meta.db_table, pair[1]),
                )
                locked = {}
                for model, account_id in account_specs:
                    locked[(model, account_id)] = model.objects.select_for_update().get(pk=account_id, isDeleted=False)
                source = locked[(source_model, source_id)]
                target = locked[(target_model, target_id)]
                if source.pk == target.pk and source_model is target_model:
                    raise ValidationError("Choose two different accounts.")
                if source.customerNumber != customer.customer_number:
                    raise ValidationError("The source account does not belong to you.")
                target_customer = Customer.objects.filter(
                    customer_number=target.customerNumber, bank_id=customer.bank_id, is_deleted=False,
                ).first()
                if target_customer is None:
                    raise ValidationError("The destination account is unavailable for transfer.")
                existing = PaymentOperation.objects.filter(requestId=request_id).first()
                if existing:
                    if (existing.kind == PaymentKind.TRANSFER and existing.sourceIban == source.iban
                            and existing.targetIban == target.iban and existing.requestedAmount == amount):
                        return True, "This transfer was already processed."
                    raise ValidationError("This request identifier has already been used.")
                if isinstance(source, SavingsAccount) and (
                    source.refCheckAcc_id != target.pk or source.refCheckAcc.customerNumber != source.customerNumber
                ):
                    raise ValidationError("Savings accounts can transfer only to their linked checking account.")
                if isinstance(target, SavingsAccount) and (
                    target.refCheckAcc_id != source.pk or target.refCheckAcc.customerNumber != target.customerNumber
                ):
                    raise ValidationError("A savings account can receive transfers only from its linked checking account.")
                if not source.canDebit(amount):
                    raise ValidationError("Insufficient available funds.")

                now = timezone.now()
                source_statement = StatementService.ensure_monthly_statement(source, at=now, actor=actor)
                target_statement = StatementService.ensure_monthly_statement(target, at=now, actor=actor)
                source.debit(amount)
                target.credit(amount)
                source.save(update_fields=["balance"])
                target.save(update_fields=["balance"])
                operation = PaymentOperation.objects.create(
                    kind=PaymentKind.TRANSFER, requestedAmount=amount,
                    sourceIban=source.iban, targetIban=target.iban,
                    sourceBic=customer.bank.bic, targetBic=customer.bank.bic,
                    executedAt=now, requestId=request_id,
                )
                purpose = (reference or "").strip()
                source_posting = Transaction.objects.create(
                    id=str(uuid.uuid4()), valueDate=now, description=f"Transfer to {target.label}"[:255],
                    amount=amount, paymentReference=str(operation.pk), remittancePurpose=purpose,
                    executionTimestamp=now, sourceAcc=source, statement=source_statement,
                    paymentOperation=operation, iban=target.iban, bic=customer.bank.bic,
                )
                target_posting = Transaction.objects.create(
                    id=str(uuid.uuid4()), valueDate=now, description=f"Transfer from {source.label}"[:255],
                    amount=amount, paymentReference=str(operation.pk), remittancePurpose=purpose,
                    executionTimestamp=now, targetAcc=target, statement=target_statement,
                    paymentOperation=operation, iban=source.iban, bic=customer.bank.bic,
                )
                source_statement.addTransaction(source_posting)
                target_statement.addTransaction(target_posting)
                cls._audit(event=event, outcome="SUCCESS", actor=actor, request_id=request_id,
                           account=source, details={"payment_operation_id": str(operation.pk), "target_iban": target.iban})
            return True, "Transfer completed successfully."
        except (ValidationError, Customer.DoesNotExist, CheckingAccount.DoesNotExist,
                SavingsAccount.DoesNotExist, Statement.DoesNotExist,
                Statement.MultipleObjectsReturned) as exc:
            cls._audit(event=event, outcome="REJECTED", actor=actor, request_id=request_id,
                       account=source, details={"reason": str(exc)[:240]})
            return False, str(exc)
        except IntegrityError:
            existing = PaymentOperation.objects.filter(requestId=request_id, kind=PaymentKind.TRANSFER).first()
            if existing and source and target and existing.sourceIban == source.iban and existing.targetIban == target.iban and existing.requestedAmount == amount:
                return True, "This transfer was already processed."
            cls._audit(event=event, outcome="FAILED", actor=actor, request_id=request_id,
                       account=source, details={"reason": "integrity_constraint"})
            return False, "The transfer could not be completed."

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
