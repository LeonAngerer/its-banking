from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from account.models import CheckingAccount, CustodyAccount
from businessPartner.models import Bank, Customer
from statementsTransactionHistory.models import Statement
from stockMarket.market_data import (
    DatabaseMarketDataAdapter,
    MarketDataError,
    MarketDataGateway,
    MarketQuote,
    get_market_data_gateway,
)
from stockMarket.models import Stock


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
        self.assertRedirects(response, reverse("buy-stocks"))
        self.assertContains(response, "Stock purchase completed.")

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
