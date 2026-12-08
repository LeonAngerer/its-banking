import uuid
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from account.models import CheckingAccount, CustodyAccount, PurchasedStock
from businessPartner.models import Bank, Customer
from statementsTransactionHistory.models import Statement, Transaction
from stockMarket.market_data import (
    DatabaseMarketDataAdapter,
    MarketDataError,
    MarketDataGateway,
    MarketQuote,
    get_market_data_gateway,
)
from stockMarket.models import Stock
from stockMarket.services import StockMarketService
from transactionmanagement.models import StockTrade, TradeType


class StaticGateway(MarketDataGateway):
    def get_quote(self, isin):
        return MarketQuote(isin=isin, price=Decimal("1.0000"), quoted_at=timezone.now())


class StockModelTests(TestCase):
    def test_inventory_checks_and_price_update(self):
        stock = Stock.objects.create(
            name="Example AG", price=Decimal("10.0000"), quantity=5,
            isin="AT0000000001",
        )

        self.assertTrue(stock.hasQuantity(5))
        self.assertFalse(stock.hasQuantity(6))
        self.assertFalse(stock.hasQuantity(0))

        stock.decreaseQuantity(2)
        self.assertEqual(stock.quantity, 3)
        with self.assertRaises(ValidationError):
            stock.decreaseQuantity(4)

        stock.updatePrice(Decimal("11.2500"), timezone.now())
        self.assertEqual(stock.price, Decimal("11.2500"))
        self.assertIsNotNone(stock.quoteTimestamp)
        with self.assertRaises(ValidationError):
            stock.updatePrice(Decimal("0"), timezone.now())

    def test_increase_quantity_validates_input(self):
        stock = Stock.objects.create(
            name="Example AG", price=Decimal("10.0000"), quantity=5,
            isin="AT0000000001",
        )

        stock.increaseQuantity(3)
        self.assertEqual(stock.quantity, 8)
        for quantity in (0, -1, Decimal("1.5"), True):
            with self.assertRaises(ValidationError):
                stock.increaseQuantity(quantity)
        self.assertEqual(stock.quantity, 8)


class DatabaseMarketDataAdapterTests(TestCase):
    def test_quote_comes_from_stock_row(self):
        quoted_at = timezone.now()
        stock = Stock.objects.create(
            name="Example AG", price=Decimal("12.3400"), quantity=10,
            isin="AT0000000001", quoteTimestamp=quoted_at,
        )

        quote = DatabaseMarketDataAdapter().get_quote(stock.isin)

        self.assertEqual(quote.isin, stock.isin)
        self.assertEqual(quote.price, Decimal("12.3400"))
        self.assertEqual(quote.quoted_at, quoted_at)
        self.assertEqual(quote.currency, "EUR")

    def test_unknown_or_invalid_quote_raises(self):
        with self.assertRaises(MarketDataError):
            DatabaseMarketDataAdapter().get_quote("UNKNOWN")
        Stock.objects.create(
            name="No price", price=Decimal("0.0000"), quantity=1,
            isin="AT0000000002",
        )
        with self.assertRaises(MarketDataError):
            DatabaseMarketDataAdapter().get_quote("AT0000000002")

    @override_settings(MARKET_DATA_ADAPTER="stockMarket.tests.StaticGateway")
    def test_configured_adapter_is_swappable(self):
        self.assertIsInstance(get_market_data_gateway(), StaticGateway)


class StockPurchaseHttpTests(TestCase):
    password = "Strong-test-password-2026"

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="30001", password=self.password
        )
        self.bank = Bank.objects.create(
            name="Test Bank", plz="1010", street="Street", city="Vienna",
            country="AT", bic="TESTATWW",
        )
        self.customer = Customer.objects.create(
            first_name="Web", last_name="Customer", plz="1010", city="Vienna",
            street="Road", bank=self.bank, salary=Decimal("3000.00"),
            customer_number=30001, user=self.user,
        )
        self.checking = CheckingAccount.objects.create(
            iban="AT000000000000000030", accountNumber="30", label="Everyday",
            creationDate=timezone.localdate(), customerNumber=30001,
            balance=Decimal("100.00"), overdraftLimit=Decimal("0.00"),
        )
        self.custody = CustodyAccount.objects.create(
            iban="AT000000000000000040", accountNumber="40", label="Securities",
            creationDate=timezone.localdate(), customerNumber=30001,
            refCheckAcc=self.checking,
        )
        self.stock = Stock.objects.create(
            name="Example AG", price=Decimal("10.0000"), quantity=100,
            isin="AT0000000001", quoteTimestamp=timezone.now(),
        )
        self.client.force_login(self.user)

    def test_customer_can_preview_and_confirm_a_purchase(self):
        page = self.client.get(reverse("buy-stocks"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, self.custody.iban)
        self.assertContains(page, self.stock.isin)

        request_id = "11111111-1111-4111-8111-111111111111"
        preview = self.client.post(
            reverse("buy-stocks"),
            {
                "action": "preview",
                "request_id": request_id,
                "custody_account_id": self.custody.pk,
                "isin": self.stock.isin,
                "quantity": "3",
            },
        )
        self.assertEqual(preview.status_code, 200)
        self.assertContains(preview, "Confirm purchase")
        self.assertContains(preview, "30.00")

        response = self.client.post(
            reverse("buy-stocks"),
            {
                "action": "confirm",
                "request_id": request_id,
                "custody_account_id": self.custody.pk,
                "isin": self.stock.isin,
                "quantity": "3",
                "expected_price": "10.0000",
            },
            follow=True,
        )

        trade = StockTrade.objects.get(type=TradeType.BUY)
        self.assertRedirects(
            response, reverse("purchase-confirmation", args=[trade.pk])
        )
        self.assertContains(response, "Purchase confirmation")
        self.assertContains(response, "Example AG")
        self.assertContains(response, "30.00")
        self.assertContains(response, "Updated holdings")

        self.checking.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("70.00"))
        self.assertEqual(self.stock.quantity, 97)
        self.assertEqual(
            Statement.objects.get(accountObjectId=self.checking.pk).totalDebit,
            Decimal("30.00"),
        )

    def test_preview_rejects_an_amount_above_available_funds(self):
        response = self.client.post(
            reverse("buy-stocks"),
            {
                "action": "preview",
                "request_id": "22222222-2222-4222-8222-222222222222",
                "custody_account_id": self.custody.pk,
                "isin": self.stock.isin,
                "quantity": "11",
            },
            follow=True,
        )
        self.assertContains(response, "Insufficient available funds.")
        self.checking.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))

    def test_deleted_custody_account_is_not_listed(self):
        self.custody.isDeleted = True
        self.custody.save(update_fields=["isDeleted"])
        response = self.client.get(reverse("buy-stocks"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No custody accounts are available.")

    def test_holdings_page_shows_customer_lots(self):
        PurchasedStock.objects.create(
            custody_account=self.custody,
            stock=self.stock,
            purchase_date=timezone.now(),
            purchase_price=Decimal("10.0000"),
            purchase_quantity=3,
            remaining_quantity=3,
        )

        response = self.client.get(reverse("stock-holdings"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Example AG")
        self.assertContains(response, "remaining 3 of 3")
        self.assertContains(response, "Securities")

    def test_confirmation_page_is_only_visible_to_owner(self):
        trade_user = get_user_model().objects.create_user(
            username="30002", password=self.password
        )
        other_customer = Customer.objects.create(
            first_name="Other", last_name="Customer", plz="1010", city="Vienna",
            street="Road", bank=self.bank, salary=Decimal("3000.00"),
            customer_number=30002, user=trade_user,
        )
        other_checking = CheckingAccount.objects.create(
            iban="AT000000000000000031", accountNumber="31", label="Other",
            creationDate=timezone.localdate(), customerNumber=30002,
            balance=Decimal("100.00"), overdraftLimit=Decimal("0.00"),
        )
        other_custody = CustodyAccount.objects.create(
            iban="AT000000000000000041", accountNumber="41", label="Other custody",
            creationDate=timezone.localdate(), customerNumber=30002,
            refCheckAcc=other_checking,
        )
        # Create a trade owned by the other customer via service.
        from transactionmanagement.services import TransactionManagementService
        from stockMarket.market_data import DatabaseMarketDataAdapter

        ok, _ = TransactionManagementService.purchase_stock(
            actor=trade_user,
            customer=other_customer,
            custody_account_id=other_custody.pk,
            isin=self.stock.isin,
            quantity=1,
            confirm=True,
            expected_price=Decimal("10.0000"),
            request_id=uuid.uuid4(),
            gateway=DatabaseMarketDataAdapter(),
        )
        self.assertTrue(ok)
        trade = StockTrade.objects.get()

        response = self.client.get(reverse("purchase-confirmation", args=[trade.pk]))
        self.assertEqual(response.status_code, 404)

    def test_holdings_page_empty_state(self):
        response = self.client.get(reverse("stock-holdings"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No stock holdings are available.")


class StockSaleHttpTests(TestCase):
    password = "Strong-test-password-2026"

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="31001", password=self.password
        )
        self.bank = Bank.objects.create(
            name="Test Bank", plz="1010", street="Street", city="Vienna",
            country="AT", bic="TESTATWW",
        )
        self.customer = Customer.objects.create(
            first_name="Web", last_name="Seller", plz="1010", city="Vienna",
            street="Road", bank=self.bank, salary=Decimal("3000.00"),
            customer_number=31001, user=self.user,
        )
        self.checking = CheckingAccount.objects.create(
            iban="AT000000000000000310", accountNumber="310", label="Everyday",
            creationDate=timezone.localdate(), customerNumber=31001,
            balance=Decimal("100.00"), overdraftLimit=Decimal("0.00"),
        )
        self.custody = CustodyAccount.objects.create(
            iban="AT000000000000000320", accountNumber="320", label="Securities",
            creationDate=timezone.localdate(), customerNumber=31001,
            refCheckAcc=self.checking,
        )
        self.stock = Stock.objects.create(
            name="Example AG", price=Decimal("10.0000"), quantity=100,
            isin="AT0000000001", quoteTimestamp=timezone.now(),
        )
        self.lot = PurchasedStock.objects.create(
            custody_account=self.custody,
            stock=self.stock,
            purchase_date=timezone.now(),
            purchase_price=Decimal("8.0000"),
            purchase_quantity=5,
            remaining_quantity=5,
        )
        self.client.force_login(self.user)

    def test_sell_page_lists_custody_account_and_holdings(self):
        page = self.client.get(reverse("sell-stocks"))

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, self.custody.iban)
        self.assertContains(page, self.stock.isin)
        self.assertContains(page, "available 5")
        self.assertContains(page, "5 of 5 remaining")

    def test_preview_shows_total_and_fifo_allocation_without_mutation(self):
        response = self.client.post(
            reverse("sell-stocks"),
            {
                "action": "preview",
                "request_id": "33333333-3333-4333-8333-333333333333",
                "custody_account_id": self.custody.pk,
                "isin": self.stock.isin,
                "quantity": "2",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Confirm sale")
        self.assertContains(response, "20.00")
        self.assertContains(response, "Lots consumed (FIFO)")
        self.assertContains(response, "take 2 of 5 remaining")

        self.checking.refresh_from_db()
        self.stock.refresh_from_db()
        self.lot.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))
        self.assertEqual(self.stock.quantity, 100)
        self.assertEqual(self.lot.remaining_quantity, 5)
        self.assertEqual(StockTrade.objects.count(), 0)

    def test_confirm_completes_sale_and_shows_confirmation(self):
        response = self.client.post(
            reverse("sell-stocks"),
            {
                "action": "confirm",
                "request_id": "44444444-4444-4444-8444-444444444444",
                "custody_account_id": self.custody.pk,
                "isin": self.stock.isin,
                "quantity": "3",
                "expected_price": "10.0000",
            },
            follow=True,
        )

        trade = StockTrade.objects.get(type=TradeType.SELL)
        self.assertRedirects(
            response, reverse("sale-confirmation", args=[trade.pk])
        )
        self.assertContains(response, "Stock sale confirmation")
        self.assertContains(response, "Example AG")
        self.assertContains(response, "30.00")
        self.assertContains(response, "Updated holdings")

        self.checking.refresh_from_db()
        self.stock.refresh_from_db()
        self.lot.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("130.00"))
        self.assertEqual(self.stock.quantity, 103)
        self.assertEqual(self.lot.remaining_quantity, 2)
        self.assertEqual(self.lot.purchase_quantity, 5)
        self.assertTrue(Transaction.objects.get().isCredit())

    def test_confirm_rejects_more_than_the_held_quantity(self):
        response = self.client.post(
            reverse("sell-stocks"),
            {
                "action": "confirm",
                "request_id": "55555555-5555-4555-8555-555555555555",
                "custody_account_id": self.custody.pk,
                "isin": self.stock.isin,
                "quantity": "6",
                "expected_price": "10.0000",
            },
            follow=True,
        )

        self.assertContains(response, "enough shares")
        self.checking.refresh_from_db()
        self.stock.refresh_from_db()
        self.lot.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))
        self.assertEqual(self.stock.quantity, 100)
        self.assertEqual(self.lot.remaining_quantity, 5)
        self.assertEqual(StockTrade.objects.count(), 0)

    def test_foreign_custody_account_is_not_listed_or_accepted(self):
        other_user = get_user_model().objects.create_user(
            username="31002", password=self.password
        )
        other_customer = Customer.objects.create(
            first_name="Other", last_name="Seller", plz="1010", city="Vienna",
            street="Road", bank=self.bank, salary=Decimal("3000.00"),
            customer_number=31002, user=other_user,
        )
        other_checking = CheckingAccount.objects.create(
            iban="AT000000000000000311", accountNumber="311", label="Other",
            creationDate=timezone.localdate(), customerNumber=31002,
            balance=Decimal("100.00"), overdraftLimit=Decimal("0.00"),
        )
        other_custody = CustodyAccount.objects.create(
            iban="AT000000000000000321", accountNumber="321", label="Other custody",
            creationDate=timezone.localdate(), customerNumber=31002,
            refCheckAcc=other_checking,
        )
        other_lot = PurchasedStock.objects.create(
            custody_account=other_custody, stock=self.stock,
            purchase_date=timezone.now(), purchase_price=Decimal("8.0000"),
            purchase_quantity=5, remaining_quantity=5,
        )

        page = self.client.get(reverse("sell-stocks"))
        self.assertNotContains(page, other_custody.iban)

        response = self.client.post(
            reverse("sell-stocks"),
            {
                "action": "preview",
                "request_id": "66666666-6666-4666-8666-666666666666",
                "custody_account_id": other_custody.pk,
                "isin": self.stock.isin,
                "quantity": "1",
            },
            follow=True,
        )

        self.assertContains(response, "Choose one of your custody accounts")
        other_lot.refresh_from_db()
        self.assertEqual(other_lot.remaining_quantity, 5)
        self.assertEqual(StockTrade.objects.count(), 0)

    def test_cancel_does_not_sell(self):
        response = self.client.post(
            reverse("sell-stocks"),
            {
                "action": "cancel",
                "request_id": "77777777-7777-4777-8777-777777777777",
                "custody_account_id": self.custody.pk,
                "isin": self.stock.isin,
                "quantity": "2",
            },
            follow=True,
        )

        self.assertContains(response, "Stock sale cancelled.")
        self.checking.refresh_from_db()
        self.lot.refresh_from_db()
        self.assertEqual(self.checking.balance, Decimal("100.00"))
        self.assertEqual(self.lot.remaining_quantity, 5)
        self.assertEqual(StockTrade.objects.count(), 0)

    def test_deleted_customer_is_forbidden(self):
        self.customer.is_deleted = True
        self.customer.save(update_fields=["is_deleted"])

        response = self.client.get(reverse("sell-stocks"))

        self.assertEqual(response.status_code, 403)

    def test_sale_confirmation_is_only_visible_to_owner(self):
        other_user = get_user_model().objects.create_user(
            username="31003", password=self.password
        )
        other_customer = Customer.objects.create(
            first_name="Second", last_name="Seller", plz="1010", city="Vienna",
            street="Road", bank=self.bank, salary=Decimal("3000.00"),
            customer_number=31003, user=other_user,
        )
        other_checking = CheckingAccount.objects.create(
            iban="AT000000000000000312", accountNumber="312", label="Second",
            creationDate=timezone.localdate(), customerNumber=31003,
            balance=Decimal("100.00"), overdraftLimit=Decimal("0.00"),
        )
        other_custody = CustodyAccount.objects.create(
            iban="AT000000000000000322", accountNumber="322", label="Second custody",
            creationDate=timezone.localdate(), customerNumber=31003,
            refCheckAcc=other_checking,
        )
        PurchasedStock.objects.create(
            custody_account=other_custody, stock=self.stock,
            purchase_date=timezone.now(), purchase_price=Decimal("8.0000"),
            purchase_quantity=5, remaining_quantity=5,
        )
        from transactionmanagement.services import TransactionManagementService

        ok, message = TransactionManagementService.sell_stock(
            actor=other_user,
            customer=other_customer,
            custody_account_id=other_custody.pk,
            isin=self.stock.isin,
            quantity=1,
            confirm=True,
            expected_price=Decimal("10.0000"),
            request_id=uuid.uuid4(),
        )
        self.assertTrue(ok, message)
        trade = StockTrade.objects.get(type=TradeType.SELL)

        response = self.client.get(reverse("sale-confirmation", args=[trade.pk]))

        self.assertEqual(response.status_code, 404)

    def test_sell_page_empty_state_without_holdings(self):
        self.lot.delete()

        response = self.client.get(reverse("sell-stocks"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No stock holdings are available.")

    def test_deleted_custody_account_is_not_listed(self):
        self.custody.isDeleted = True
        self.custody.save(update_fields=["isDeleted"])

        response = self.client.get(reverse("sell-stocks"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "No stock holdings are available.")
        self.assertNotContains(response, self.custody.iban)
