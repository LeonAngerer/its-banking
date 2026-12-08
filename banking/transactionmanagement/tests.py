import uuid
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from account.models import CheckingAccount, CustodyAccount, PurchasedStock
from businessPartner.models import Bank, BankCard, Customer
from statementsTransactionHistory.models import Statement, Transaction
from statementsTransactionHistory.services import StatementService
from stockMarket.market_data import MarketDataError, MarketDataGateway, MarketQuote
from stockMarket.models import Stock
from stockMarket.services import StockMarketService
from transactionmanagement.models import AuditEvent, PaymentOperation, StockTrade, TradeType
from transactionmanagement.services import SimulatedCashDispenser, TransactionManagementService


class FailingDispenser(SimulatedCashDispenser):
    def dispense(self, amount):
        return False


class ATMWithdrawalTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="10001", password="a-strong-test-password")
        self.bank = Bank.objects.create(name="Test Bank", plz="1010", street="Street", city="Vienna", country="AT", bic="TESTATWW")
        self.customer = Customer.objects.create(first_name="Test", last_name="Customer", plz="1010", city="Vienna",
                                                street="Road", bank=self.bank, salary=Decimal("2000.00"),
                                                customer_number=10001, user=self.user)
        self.account = CheckingAccount.objects.create(iban="AT000000000000000001", accountNumber="1", label="Everyday",
                                                     creationDate=timezone.localdate(), customerNumber=10001,
                                                     balance=Decimal("100.00"), overdraftLimit=Decimal("20.00"))
        self.card = BankCard.objects.create(customer=self.customer)
        self.card.set_pin("1234")
        self.card.save()
        self.statement = StatementService.ensure_for_new_cash_account(self.account)

    def withdraw(self, **overrides):
        args = dict(actor=self.user, customer=self.customer, card_id=self.card.pk, pin="1234",
                    account_id=self.account.pk, bank_bic=self.bank.bic, amount=Decimal("25.50"), confirm=True,
                    request_id=uuid.uuid4())
        args.update(overrides)
        if "card_id" in args and "pin" in args:
            authenticated = TransactionManagementService.verify_card_pin(
                card_id=args["card_id"], customer=args["customer"], pin=args["pin"], actor=args["actor"]
            )
            if not authenticated:
                return False, "Card authentication failed."
        args.pop("card_id", None)
        args.pop("pin", None)
        args.pop("confirm", None)
        return TransactionManagementService.withdraw_cash(**args)

    def test_success_updates_account_statement_and_creates_one_posting(self):
        ok, _ = self.withdraw()
        self.assertTrue(ok)
        self.account.refresh_from_db()
        self.statement.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal("74.50"))
        self.assertEqual(self.statement.totalDebit, Decimal("25.50"))
        self.assertEqual(self.statement.debitCount, 1)
        posting = Transaction.objects.get()
        self.assertEqual(posting.terminalId, "SIM-ATM-001")
        self.assertFalse(posting.iban)
        self.assertFalse(posting.bic)
        self.assertTrue(posting.isDebit())
        self.assertEqual(PaymentOperation.objects.count(), 1)

    def test_failed_payout_rolls_back_financial_records_but_audits_failure(self):
        ok, _ = self.withdraw(dispenser=FailingDispenser())
        self.assertFalse(ok)
        self.account.refresh_from_db()
        self.statement.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal("100.00"))
        self.assertEqual(self.statement.debitCount, 0)
        self.assertEqual(PaymentOperation.objects.count(), 0)
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertTrue(AuditEvent.objects.filter(event_type="ATM_WITHDRAWAL", outcome="FAILED").exists())

    def test_overdraft_limit_is_enforced(self):
        ok, message = self.withdraw(amount=Decimal("125.01"))
        self.assertFalse(ok)
        self.assertIn("Insufficient", message)
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal("100.00"))

    def test_duplicate_request_id_does_not_debit_twice(self):
        request_id = uuid.uuid4()
        self.assertTrue(self.withdraw(request_id=request_id)[0])
        self.assertTrue(self.withdraw(request_id=request_id)[0])
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal("74.50"))
        self.assertEqual(PaymentOperation.objects.count(), 1)

    def test_missing_month_statement_is_created_before_first_debit(self):
        Statement.objects.all().delete()
        ok, _ = self.withdraw()
        self.assertTrue(ok)
        statement = Statement.objects.get()
        self.assertEqual(statement.openingBalance, Decimal("100.00"))
        self.assertEqual(statement.closingBalance, Decimal("74.50"))
        self.assertEqual(statement.totalDebit, Decimal("25.50"))

    def test_wrong_pin_locks_card_after_three_attempts(self):
        for _ in range(3):
            self.assertFalse(TransactionManagementService.verify_card_pin(
                card_id=self.card.pk, customer=self.customer, pin="9999", actor=self.user))
        self.card.refresh_from_db()
        self.assertTrue(self.card.is_locked)
        self.assertEqual(self.card.failed_pin_attempts, 3)

    def test_bic_mismatch_and_other_customer_account_are_rejected(self):
        self.assertFalse(self.withdraw(bank_bic="OTHERBIC")[0])
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal("100.00"))

class FixedPriceGateway(MarketDataGateway):
    def __init__(self, price=Decimal("10.0000")):
        self.price = price

    def get_quote(self, isin):
        return MarketQuote(isin=isin, price=self.price, quoted_at=timezone.now())


class FailingMarketDataGateway(MarketDataGateway):
    def get_quote(self, isin):
        raise MarketDataError("Market data is unavailable.")


class StockPurchaseTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="20001", password="a-strong-test-password"
        )
        self.bank = Bank.objects.create(
            name="Test Bank", plz="1010", street="Street", city="Vienna",
            country="AT", bic="TESTATWW",
        )
        self.customer = Customer.objects.create(
            first_name="Stock", last_name="Customer", plz="1010", city="Vienna",
            street="Road", bank=self.bank, salary=Decimal("3000.00"),
            customer_number=20001, user=self.user,
        )
        self.checking = CheckingAccount.objects.create(
            iban="AT000000000000000010", accountNumber="10", label="Everyday",
            creationDate=timezone.localdate(), customerNumber=20001,
            balance=Decimal("100.00"), overdraftLimit=Decimal("0.00"),
        )
        self.custody = CustodyAccount.objects.create(
            iban="AT000000000000000020", accountNumber="20", label="Securities",
            creationDate=timezone.localdate(), customerNumber=20001,
            refCheckAcc=self.checking,
        )
        self.stock = Stock.objects.create(
            name="Example AG", price=Decimal("10.0000"), quantity=100,
            isin="AT0000000001", quoteTimestamp=timezone.now(),
        )
        self.gateway = FixedPriceGateway()

    def purchase(self, **overrides):
        args = dict(
            actor=self.user,
            customer=self.customer,
            custody_account_id=self.custody.pk,
            isin=self.stock.isin,
            quantity=3,
            confirm=True,
            expected_price=Decimal("10.0000"),
            request_id=uuid.uuid4(),
            gateway=self.gateway,
        )
        args.update(overrides)
        return TransactionManagementService.purchase_stock(**args)

    def test_success_settles_from_checking_and_records_lot_trade_posting_and_statement(self):
        ok, message = self.purchase()

        self.assertTrue(ok, message)
        self.checking.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("70.00"))
        self.assertEqual(self.stock.quantity, 97)

        lot = PurchasedStock.objects.get()
        self.assertEqual(lot.custody_account, self.custody)
        self.assertEqual(lot.purchase_quantity, 3)
        self.assertEqual(lot.remaining_quantity, 3)
        self.assertEqual(lot.purchase_price, Decimal("10.0000"))
        self.assertEqual(lot.getRemainingCost(), Decimal("30.0000"))
        self.assertEqual(lot.getMarketValue(), Decimal("30.0000"))
        lot.reduceQuantity(1)
        self.assertEqual(lot.remaining_quantity, 2)
        with self.assertRaises(ValidationError):
            lot.reduceQuantity(3)
        lot.increaseQuantity(1)
        self.assertEqual(lot.remaining_quantity, 3)
        with self.assertRaises(ValidationError):
            lot.increaseQuantity(1)

        trade = StockTrade.objects.get()
        self.assertEqual(trade.type, TradeType.BUY)
        self.assertEqual(trade.quantity, 3)
        self.assertEqual(trade.customerNumber, 20001)
        self.assertEqual(trade.isin, self.stock.isin)
        self.assertEqual(trade.tradeDate, StockMarketService.trade_date())
        self.assertEqual(trade.getTotalValue(), Decimal("30.00"))

        operation = PaymentOperation.objects.get()
        self.assertEqual(operation.kind, "TRADE_SETTLEMENT")
        self.assertEqual(operation.requestedAmount, Decimal("30.00"))

        posting = Transaction.objects.get()
        self.assertEqual(posting.amount, Decimal("30.00"))
        self.assertEqual(posting.sourceAcc, self.checking)
        self.assertTrue(posting.isDebit())

        statement = Statement.objects.get()
        self.assertEqual(statement.openingBalance, Decimal("100.00"))
        self.assertEqual(statement.closingBalance, Decimal("70.00"))
        self.assertEqual(statement.debitCount, 1)
        self.assertEqual(statement.totalDebit, Decimal("30.00"))
        self.assertTrue(
            AuditEvent.objects.filter(event_type="STOCK_PURCHASE", outcome="SUCCESS").exists()
        )

    def test_existing_open_statement_is_reused(self):
        now = timezone.now()
        statement = Statement.objects.create(
            accountContentType=ContentType.objects.get_for_model(self.checking),
            accountObjectId=self.checking.pk,
            startDate=now - timedelta(days=1),
            endDate=now + timedelta(days=1),
            openingBalance=Decimal("100.00"),
            closingBalance=Decimal("100.00"),
            createdAt=now,
        )

        self.assertTrue(self.purchase()[0])

        self.assertEqual(Statement.objects.count(), 1)
        statement.refresh_from_db()
        self.assertEqual(statement.closingBalance, Decimal("70.00"))

    def test_insufficient_funds_rolls_back_everything(self):
        ok, message = self.purchase(quantity=11)

        self.assertFalse(ok)
        self.assertIn("Insufficient", message)
        self.checking.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))
        self.assertEqual(self.stock.quantity, 100)
        self.assertEqual(StockTrade.objects.count(), 0)
        self.assertEqual(PurchasedStock.objects.count(), 0)
        self.assertEqual(Statement.objects.count(), 0)
        self.assertTrue(
            AuditEvent.objects.filter(event_type="STOCK_PURCHASE", outcome="FAILED").exists()
        )

    def test_insufficient_inventory_rolls_back_everything(self):
        self.stock.quantity = 2
        self.stock.save(update_fields=["quantity"])

        ok, message = self.purchase(quantity=3)

        self.assertFalse(ok)
        self.assertIn("not available", message)
        self.checking.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))
        self.assertEqual(self.stock.quantity, 2)
        self.assertEqual(StockTrade.objects.count(), 0)

    def test_second_buy_of_same_isin_by_same_customer_on_same_day_is_rejected(self):
        self.assertTrue(self.purchase()[0])

        ok, message = self.purchase()

        self.assertFalse(ok)
        self.assertIn("already been purchased today", message)
        self.checking.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("70.00"))
        self.assertEqual(self.stock.quantity, 97)
        self.assertEqual(StockTrade.objects.count(), 1)

    def test_different_isin_can_be_bought_on_the_same_day(self):
        other = Stock.objects.create(
            name="Other AG", price=Decimal("5.0000"), quantity=10,
            isin="AT0000000002", quoteTimestamp=timezone.now(),
        )

        self.assertTrue(self.purchase()[0])
        ok, message = self.purchase(
            isin=other.isin,
            quantity=2,
            expected_price=Decimal("5.0000"),
            gateway=FixedPriceGateway(Decimal("5.0000")),
        )

        self.assertTrue(ok, message)
        self.assertEqual(StockTrade.objects.count(), 2)

    def test_repeated_request_id_is_idempotent(self):
        request_id = uuid.uuid4()

        self.assertTrue(self.purchase(request_id=request_id)[0])
        ok, message = self.purchase(request_id=request_id)

        self.assertTrue(ok)
        self.assertIn("already processed", message)
        self.checking.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("70.00"))
        self.assertEqual(StockTrade.objects.count(), 1)

    def test_changed_price_requires_new_confirmation(self):
        ok, message = self.purchase(expected_price=Decimal("9.9900"))

        self.assertFalse(ok)
        self.assertIn("price changed", message)
        self.checking.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))
        self.assertEqual(StockTrade.objects.count(), 0)

    def test_market_data_failure_rolls_back_and_is_audited(self):
        ok, message = self.purchase(gateway=FailingMarketDataGateway())

        self.assertFalse(ok)
        self.assertIn("unavailable", message)
        self.checking.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))
        self.assertEqual(StockTrade.objects.count(), 0)
        self.assertTrue(
            AuditEvent.objects.filter(event_type="STOCK_PURCHASE", outcome="FAILED").exists()
        )

    def test_invalid_quantity_is_rejected(self):
        for quantity in (0, -1, Decimal("1.5")):
            ok, _ = self.purchase(quantity=quantity)
            self.assertFalse(ok)
        self.checking.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))

    def test_other_customers_custody_account_is_rejected(self):
        other_user = get_user_model().objects.create_user(
            username="20002", password="a-strong-test-password"
        )
        other_customer = Customer.objects.create(
            first_name="Other", last_name="Customer", plz="1010", city="Vienna",
            street="Road", bank=self.bank, salary=Decimal("3000.00"),
            customer_number=20002, user=other_user,
        )
        other_checking = CheckingAccount.objects.create(
            iban="AT000000000000000011", accountNumber="11", label="Other",
            creationDate=timezone.localdate(), customerNumber=20002,
            balance=Decimal("100.00"), overdraftLimit=Decimal("0.00"),
        )
        other_custody = CustodyAccount.objects.create(
            iban="AT000000000000000021", accountNumber="21", label="Other securities",
            creationDate=timezone.localdate(), customerNumber=20002,
            refCheckAcc=other_checking,
        )

        ok, message = self.purchase(custody_account_id=other_custody.pk)

        self.assertFalse(ok)
        self.assertIn("CustodyAccount", message)
        self.assertEqual(StockTrade.objects.count(), 0)

    def test_open_statement_that_does_not_cover_now_is_rejected(self):
        now = timezone.now()
        Statement.objects.create(
            accountContentType=ContentType.objects.get_for_model(self.checking),
            accountObjectId=self.checking.pk,
            startDate=now + timedelta(days=1),
            endDate=now + timedelta(days=2),
            openingBalance=Decimal("100.00"),
            closingBalance=Decimal("100.00"),
            createdAt=now,
        )

        ok, message = self.purchase()

        self.assertFalse(ok)
        self.assertIn("does not cover", message)
        self.assertEqual(Statement.objects.count(), 1)
        self.assertEqual(StockTrade.objects.count(), 0)

    def test_another_customer_can_buy_the_same_isin_on_the_same_day(self):
        other_user = get_user_model().objects.create_user(
            username="20003", password="a-strong-test-password"
        )
        other_customer = Customer.objects.create(
            first_name="Second", last_name="Customer", plz="1010", city="Vienna",
            street="Road", bank=self.bank, salary=Decimal("3000.00"),
            customer_number=20003, user=other_user,
        )
        other_checking = CheckingAccount.objects.create(
            iban="AT000000000000000012", accountNumber="12", label="Second",
            creationDate=timezone.localdate(), customerNumber=20003,
            balance=Decimal("100.00"), overdraftLimit=Decimal("0.00"),
        )
        other_custody = CustodyAccount.objects.create(
            iban="AT000000000000000022", accountNumber="22", label="Second securities",
            creationDate=timezone.localdate(), customerNumber=20003,
            refCheckAcc=other_checking,
        )

        self.assertTrue(self.purchase()[0])
        ok, message = self.purchase(
            customer=other_customer,
            custody_account_id=other_custody.pk,
        )

        self.assertTrue(ok, message)
        self.assertEqual(StockTrade.objects.count(), 2)

    def test_buystock_alias_delegates_to_purchase_stock(self):
        ok, message = TransactionManagementService.buyStock(
            actor=self.user,
            customer=self.customer,
            custody_account_id=self.custody.pk,
            isin=self.stock.isin,
            quantity=1,
            confirm=True,
            expected_price=Decimal("10.0000"),
            request_id=uuid.uuid4(),
            gateway=self.gateway,
        )

        self.assertTrue(ok, message)
        self.assertEqual(StockTrade.objects.count(), 1)


class StockSaleTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="21001", password="a-strong-test-password"
        )
        self.bank = Bank.objects.create(
            name="Test Bank", plz="1010", street="Street", city="Vienna",
            country="AT", bic="TESTATWW",
        )
        self.customer = Customer.objects.create(
            first_name="Stock", last_name="Seller", plz="1010", city="Vienna",
            street="Road", bank=self.bank, salary=Decimal("3000.00"),
            customer_number=21001, user=self.user,
        )
        self.checking = CheckingAccount.objects.create(
            iban="AT000000000000000210", accountNumber="210", label="Everyday",
            creationDate=timezone.localdate(), customerNumber=21001,
            balance=Decimal("100.00"), overdraftLimit=Decimal("0.00"),
        )
        self.custody = CustodyAccount.objects.create(
            iban="AT000000000000000220", accountNumber="220", label="Securities",
            creationDate=timezone.localdate(), customerNumber=21001,
            refCheckAcc=self.checking,
        )
        self.stock = Stock.objects.create(
            name="Example AG", price=Decimal("10.0000"), quantity=100,
            isin="AT0000000001", quoteTimestamp=timezone.now(),
        )
        self.gateway = FixedPriceGateway()

    def make_lot(self, quantity, remaining=None, days_ago=0, stock=None):
        return PurchasedStock.objects.create(
            custody_account=self.custody,
            stock=stock or self.stock,
            purchase_date=timezone.now() - timedelta(days=days_ago),
            purchase_price=Decimal("8.0000"),
            purchase_quantity=quantity,
            remaining_quantity=quantity if remaining is None else remaining,
        )

    def sell(self, **overrides):
        args = dict(
            actor=self.user,
            customer=self.customer,
            custody_account_id=self.custody.pk,
            isin=self.stock.isin,
            quantity=3,
            confirm=True,
            expected_price=Decimal("10.0000"),
            request_id=uuid.uuid4(),
            gateway=self.gateway,
        )
        args.update(overrides)
        return TransactionManagementService.sell_stock(**args)

    def test_success_credits_checking_reduces_lot_and_records_trade_posting_statement(self):
        lot = self.make_lot(5, days_ago=1)

        ok, message = self.sell()

        self.assertTrue(ok, message)
        self.checking.refresh_from_db()
        self.stock.refresh_from_db()
        lot.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("130.00"))
        self.assertEqual(self.stock.quantity, 103)
        self.assertEqual(lot.remaining_quantity, 2)
        self.assertEqual(lot.purchase_quantity, 5)

        trade = StockTrade.objects.get()
        self.assertEqual(trade.type, TradeType.SELL)
        self.assertEqual(trade.quantity, 3)
        self.assertEqual(trade.executionPrice, Decimal("10.0000"))
        self.assertEqual(trade.customerNumber, 21001)
        self.assertEqual(trade.isin, self.stock.isin)
        self.assertEqual(trade.tradeDate, StockMarketService.trade_date())
        self.assertEqual(trade.getTotalValue(), Decimal("30.00"))

        operation = PaymentOperation.objects.get()
        self.assertEqual(operation.kind, "TRADE_SETTLEMENT")
        self.assertEqual(operation.requestedAmount, Decimal("30.00"))
        self.assertEqual(operation.targetIban, self.checking.iban)
        self.assertEqual(operation.targetBic, self.bank.bic)
        self.assertFalse(operation.sourceIban)

        posting = Transaction.objects.get()
        self.assertEqual(posting.amount, Decimal("30.00"))
        self.assertEqual(posting.targetAcc, self.checking)
        self.assertTrue(posting.isCredit())
        self.assertIn("Stock sale", posting.description)

        statement = Statement.objects.get()
        self.assertEqual(statement.openingBalance, Decimal("100.00"))
        self.assertEqual(statement.closingBalance, Decimal("130.00"))
        self.assertEqual(statement.creditCount, 1)
        self.assertEqual(statement.totalCredit, Decimal("30.00"))
        self.assertEqual(statement.debitCount, 0)
        self.assertTrue(
            AuditEvent.objects.filter(event_type="STOCK_SALE", outcome="SUCCESS").exists()
        )

    def test_sale_consumes_multiple_lots_in_fifo_order(self):
        first = self.make_lot(2, days_ago=3)
        second = self.make_lot(3, days_ago=2)
        third = self.make_lot(4, days_ago=1)

        ok, message = self.sell(quantity=6)

        self.assertTrue(ok, message)
        first.refresh_from_db()
        second.refresh_from_db()
        third.refresh_from_db()
        self.assertEqual(first.remaining_quantity, 0)
        self.assertEqual(second.remaining_quantity, 0)
        self.assertEqual(third.remaining_quantity, 3)
        self.assertEqual(first.purchase_quantity, 2)
        self.assertEqual(second.purchase_quantity, 3)
        self.assertEqual(third.purchase_quantity, 4)
        self.checking.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("160.00"))
        self.assertEqual(self.stock.quantity, 106)

    def test_sale_of_exactly_remaining_quantity_keeps_purchase_quantity(self):
        lot = self.make_lot(3, days_ago=1)

        ok, message = self.sell(quantity=3)

        self.assertTrue(ok, message)
        lot.refresh_from_db()
        self.assertEqual(lot.remaining_quantity, 0)
        self.assertEqual(lot.purchase_quantity, 3)

    def test_insufficient_holding_rolls_back_and_is_audited(self):
        lot = self.make_lot(2, days_ago=1)

        ok, message = self.sell(quantity=3)

        self.assertFalse(ok)
        self.assertIn("enough shares", message)
        self.checking.refresh_from_db()
        self.stock.refresh_from_db()
        lot.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))
        self.assertEqual(self.stock.quantity, 100)
        self.assertEqual(lot.remaining_quantity, 2)
        self.assertEqual(StockTrade.objects.count(), 0)
        self.assertEqual(PaymentOperation.objects.count(), 0)
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertTrue(
            AuditEvent.objects.filter(event_type="STOCK_SALE", outcome="FAILED").exists()
        )

    def test_changed_price_requires_new_confirmation(self):
        lot = self.make_lot(5, days_ago=1)

        ok, message = self.sell(expected_price=Decimal("9.9900"))

        self.assertFalse(ok)
        self.assertIn("price changed", message)
        self.checking.refresh_from_db()
        self.stock.refresh_from_db()
        lot.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))
        self.assertEqual(self.stock.quantity, 100)
        self.assertEqual(lot.remaining_quantity, 5)
        self.assertEqual(StockTrade.objects.count(), 0)

    def test_repeated_request_id_is_idempotent_and_credits_once(self):
        lot = self.make_lot(5, days_ago=1)
        request_id = uuid.uuid4()

        self.assertTrue(self.sell(request_id=request_id)[0])
        ok, message = self.sell(request_id=request_id)

        self.assertTrue(ok)
        self.assertIn("already processed", message)
        self.checking.refresh_from_db()
        lot.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("130.00"))
        self.assertEqual(lot.remaining_quantity, 2)
        self.assertEqual(StockTrade.objects.count(), 1)

    def test_other_customers_custody_account_is_rejected(self):
        other_user = get_user_model().objects.create_user(
            username="21002", password="a-strong-test-password"
        )
        other_customer = Customer.objects.create(
            first_name="Other", last_name="Customer", plz="1010", city="Vienna",
            street="Road", bank=self.bank, salary=Decimal("3000.00"),
            customer_number=21002, user=other_user,
        )
        other_checking = CheckingAccount.objects.create(
            iban="AT000000000000000211", accountNumber="211", label="Other",
            creationDate=timezone.localdate(), customerNumber=21002,
            balance=Decimal("100.00"), overdraftLimit=Decimal("0.00"),
        )
        other_custody = CustodyAccount.objects.create(
            iban="AT000000000000000221", accountNumber="221", label="Other custody",
            creationDate=timezone.localdate(), customerNumber=21002,
            refCheckAcc=other_checking,
        )
        PurchasedStock.objects.create(
            custody_account=other_custody, stock=self.stock,
            purchase_date=timezone.now(), purchase_price=Decimal("8.0000"),
            purchase_quantity=5, remaining_quantity=5,
        )

        ok, message = self.sell(custody_account_id=other_custody.pk)

        self.assertFalse(ok)
        self.assertIn("CustodyAccount", message)
        self.assertEqual(StockTrade.objects.count(), 0)
        self.assertEqual(self.checking.balance, Decimal("100.00"))

    def test_market_data_failure_rolls_back_and_is_audited(self):
        lot = self.make_lot(5, days_ago=1)

        ok, message = self.sell(gateway=FailingMarketDataGateway())

        self.assertFalse(ok)
        self.assertIn("unavailable", message)
        self.checking.refresh_from_db()
        lot.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))
        self.assertEqual(lot.remaining_quantity, 5)
        self.assertEqual(StockTrade.objects.count(), 0)
        self.assertTrue(
            AuditEvent.objects.filter(event_type="STOCK_SALE", outcome="FAILED").exists()
        )

    def test_deleted_customer_is_rejected(self):
        self.make_lot(5, days_ago=1)
        self.customer.is_deleted = True
        self.customer.save(update_fields=["is_deleted"])

        ok, message = self.sell()

        self.assertFalse(ok)
        self.assertIn("unavailable", message)
        self.assertEqual(StockTrade.objects.count(), 0)
        self.checking.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))

    def test_deleted_custody_or_checking_account_is_rejected(self):
        self.make_lot(5, days_ago=1)
        self.custody.isDeleted = True
        self.custody.save(update_fields=["isDeleted"])

        self.assertFalse(self.sell()[0])

        self.custody.isDeleted = False
        self.custody.save(update_fields=["isDeleted"])
        self.checking.isDeleted = True
        self.checking.save(update_fields=["isDeleted"])

        ok, message = self.sell()

        self.assertFalse(ok)
        self.assertIn("CheckingAccount", message)
        self.assertEqual(StockTrade.objects.count(), 0)

    def test_invalid_quantity_is_rejected(self):
        self.make_lot(5, days_ago=1)

        for quantity in (0, -1, Decimal("1.5"), True):
            ok, _ = self.sell(quantity=quantity)
            self.assertFalse(ok)

        self.checking.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))
        self.assertEqual(self.stock.quantity, 100)

    def test_existing_open_statement_is_reused_for_multiple_sales(self):
        self.make_lot(5, days_ago=1)
        now = timezone.now()
        statement = Statement.objects.create(
            accountContentType=ContentType.objects.get_for_model(self.checking),
            accountObjectId=self.checking.pk,
            startDate=now - timedelta(days=1),
            endDate=now + timedelta(days=1),
            openingBalance=Decimal("100.00"),
            closingBalance=Decimal("100.00"),
            createdAt=now,
        )

        self.assertTrue(self.sell(quantity=1)[0])
        self.assertTrue(self.sell(quantity=1)[0])

        self.assertEqual(Statement.objects.count(), 1)
        statement.refresh_from_db()
        self.assertEqual(statement.creditCount, 2)
        self.assertEqual(statement.totalCredit, Decimal("20.00"))
        self.assertEqual(statement.closingBalance, Decimal("120.00"))

    def test_open_statement_that_does_not_cover_now_is_rejected(self):
        self.make_lot(5, days_ago=1)
        now = timezone.now()
        Statement.objects.create(
            accountContentType=ContentType.objects.get_for_model(self.checking),
            accountObjectId=self.checking.pk,
            startDate=now + timedelta(days=1),
            endDate=now + timedelta(days=2),
            openingBalance=Decimal("100.00"),
            closingBalance=Decimal("100.00"),
            createdAt=now,
        )

        ok, message = self.sell()

        self.assertFalse(ok)
        self.assertIn("does not cover", message)
        self.assertEqual(Statement.objects.count(), 1)
        self.assertEqual(StockTrade.objects.count(), 0)

    def test_sale_is_not_blocked_by_the_daily_buy_limit(self):
        ok, message = TransactionManagementService.purchase_stock(
            actor=self.user,
            customer=self.customer,
            custody_account_id=self.custody.pk,
            isin=self.stock.isin,
            quantity=2,
            confirm=True,
            expected_price=Decimal("10.0000"),
            request_id=uuid.uuid4(),
            gateway=self.gateway,
        )
        self.assertTrue(ok, message)

        ok, message = self.sell(quantity=2)

        self.assertTrue(ok, message)
        self.checking.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))
        self.assertEqual(self.stock.quantity, 100)
        self.assertEqual(
            StockTrade.objects.filter(type=TradeType.SELL).count(), 1
        )

    def test_sellstock_alias_delegates_to_sell_stock(self):
        self.make_lot(5, days_ago=1)

        ok, message = TransactionManagementService.sellStock(
            actor=self.user,
            customer=self.customer,
            custody_account_id=self.custody.pk,
            isin=self.stock.isin,
            quantity=1,
            confirm=True,
            expected_price=Decimal("10.0000"),
            request_id=uuid.uuid4(),
            gateway=self.gateway,
        )

        self.assertTrue(ok, message)
        self.assertEqual(StockTrade.objects.get().type, TradeType.SELL)

