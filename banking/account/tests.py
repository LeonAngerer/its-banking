import uuid
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from account.models import CheckingAccount, CustodyAccount, PurchasedStock
from businessPartner.models import Bank, BankCard, Customer, Employee
from statementsTransactionHistory.models import Statement, Transaction
from statementsTransactionHistory.services import StatementService
from stockMarket.models import Stock
from transactionmanagement.models import AuditEvent
from transactionmanagement.models import PaymentOperation, WithdrawalChannel


class CustomerAndATMIntegrationTests(TestCase):
    password = "Strong-test-password-2026"

    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="10001", password=self.password)
        self.staff = user_model.objects.create_superuser(username="operator", email="operator@example.test", password=self.password)
        self.bank = Bank.objects.create(name="Test Bank", plz="1010", street="Street", city="Vienna", country="AT", bic="TESTATWW")
        self.customer = self.make_customer(10001, self.user)
        self.account = self.make_account(10001, "AT000000000000000001", "10001")
        self.card = BankCard.objects.create(customer=self.customer)
        self.card.set_pin("1234")
        self.card.save()
        self.statement = self.make_statement(self.account)

    def make_customer(self, number, user):
        return Customer.objects.create(first_name="Test", last_name="Customer", plz="1010", city="Vienna",
                                       street="Road", bank=self.bank, salary=Decimal("2000.00"),
                                       customer_number=number, user=user)

    def make_account(self, customer_number, iban, account_number):
        return CheckingAccount.objects.create(iban=iban, accountNumber=account_number, label="Everyday",
                                              creationDate=timezone.localdate(), customerNumber=customer_number,
                                              balance=Decimal("100.00"), overdraftLimit=Decimal("20.00"))

    def make_statement(self, account):
        return StatementService.ensure_for_new_cash_account(account)

    def login_customer(self):
        response = self.client.post(reverse("login"), {"username": "10001", "password": self.password})
        self.assertRedirects(response, reverse("withdrawal-options"))

    def test_customer_login_and_atm_withdrawal_http_flow(self):
        self.login_customer()
        page = self.client.get(reverse("atm"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, self.account.iban)
        response = self.client.post(reverse("atm"), {
            "card_id": str(self.card.pk), "pin": "1234", "bank_bic": self.bank.bic,
            "account_id": str(self.account.pk), "amount": "25.50", "action": "confirm",
            "request_id": page.context["request_id"],
        })
        self.assertRedirects(response, reverse("atm"))
        self.account.refresh_from_db()
        self.statement.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal("74.50"))
        self.assertEqual(self.statement.totalDebit, Decimal("25.50"))
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertTrue(AuditEvent.objects.filter(event_type="ATM_WITHDRAWAL", outcome="SUCCESS").exists())
        self.assertEqual(PaymentOperation.objects.get().channel, WithdrawalChannel.ATM)

    def test_customer_cannot_withdraw_from_another_customers_account(self):
        other_user = get_user_model().objects.create_user(username="10002", password=self.password)
        other_customer = self.make_customer(10002, other_user)
        other_account = self.make_account(10002, "AT000000000000000002", "10002")
        self.make_statement(other_account)
        self.login_customer()
        page = self.client.get(reverse("atm"))
        response = self.client.post(reverse("atm"), {
            "card_id": str(self.card.pk), "pin": "1234", "bank_bic": self.bank.bic,
            "account_id": str(other_account.pk), "amount": "10.00", "action": "confirm",
            "request_id": page.context["request_id"],
        })
        self.assertRedirects(response, reverse("atm"))
        other_account.refresh_from_db()
        self.assertEqual(other_account.balance, Decimal("100.00"))
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertTrue(AuditEvent.objects.filter(event_type="ATM_WITHDRAWAL", outcome="FAILED").exists())

    def test_deleted_customer_cannot_sign_in(self):
        self.customer.is_deleted = True
        self.customer.save(update_fields=["is_deleted"])
        response = self.client.post(reverse("login"), {"username": "10001", "password": self.password})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_unauthenticated_customer_page_redirects_to_login(self):
        response = self.client.get(reverse("accounts"))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('accounts')}")

    def test_customer_profile_updates_only_allowed_fields(self):
        self.login_customer()
        response = self.client.post(reverse("profile"), {
            "first_name": "Updated", "last_name": "Name", "plz": "1020", "city": "Vienna",
            "street": "New Street", "salary": "999999", "customer_number": "10002",
        })
        self.assertRedirects(response, reverse("accounts"))
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.first_name, "Updated")
        self.assertEqual(self.customer.customer_number, 10001)
        self.assertEqual(self.customer.salary, Decimal("2000.00"))

    def test_customer_account_page_hides_soft_deleted_accounts(self):
        self.login_customer()
        self.account.isDeleted = True
        self.account.save(update_fields=["isDeleted"])
        response = self.client.get(reverse("accounts"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.account.iban)

    def test_staff_login_can_reach_admin(self):
        response = self.client.post(reverse("login"), {"username": "operator", "password": self.password})
        self.assertRedirects(response, reverse("withdrawal-options"))
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)

    def test_customer_can_choose_atm_from_withdrawal_screen(self):
        self.login_customer()
        response = self.client.get(reverse("withdrawal-options"))
        self.assertContains(response, reverse("atm"))
        self.assertNotContains(response, reverse("office-withdrawal"))


class OfficeWithdrawalIntegrationTests(CustomerAndATMIntegrationTests):
    def setUp(self):
        super().setUp()
        self.employee = Employee.objects.create(first_name="Office", last_name="Operator", plz="1010",
                                                city="Vienna", street="Street", bank=self.bank,
                                                salary=Decimal("3000"), employee_number=20001, user=self.staff)

    def test_staff_without_employee_profile_is_denied(self):
        self.client.force_login(get_user_model().objects.create_superuser(
            username="unlinked", email="unlinked@example.test", password=self.password
        ))
        self.assertEqual(self.client.get(reverse("office-withdrawal")).status_code, 403)

    def test_staff_can_choose_office_withdrawal(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("withdrawal-options"))
        self.assertContains(response, reverse("office-withdrawal"))
        self.assertNotContains(response, reverse("atm"))

    def test_successful_office_withdrawal_records_employee_actor_and_office_channel(self):
        self.client.force_login(self.staff)
        page = self.client.post(reverse("office-withdrawal"), {
            "action": "lookup", "customer_id": str(self.customer.pk), "request_id": str(uuid.uuid4()),
        })
        self.assertContains(page, "checked the customer's ID in person")
        request_id = page.context["request_id"]
        page = self.client.post(reverse("office-withdrawal"), {
            "action": "attest", "id_checked": "yes", "customer_id": str(self.customer.pk),
            "request_id": request_id,
        })
        self.assertContains(page, self.account.iban)
        response = self.client.post(reverse("office-withdrawal"), {
            "action": "handover", "cash_handed_over": "yes", "customer_id": str(self.customer.pk),
            "account_id": str(self.account.pk), "amount": "25.50", "request_id": request_id,
        })
        self.assertRedirects(response, reverse("office-withdrawal"))
        self.account.refresh_from_db()
        self.statement.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal("74.50"))
        self.assertEqual(self.statement.totalDebit, Decimal("25.50"))
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertIsNone(Transaction.objects.get().terminalId)
        operation = PaymentOperation.objects.get()
        self.assertEqual(operation.channel, WithdrawalChannel.OFFICE)
        self.assertEqual(AuditEvent.objects.filter(event_type="OFFICE_WITHDRAWAL", outcome="SUCCESS").get().actor, self.staff)
        self.assertEqual(AuditEvent.objects.filter(event_type="OFFICE_ID_ATTESTATION", outcome="SUCCESS").get().actor, self.staff)

    def test_unconfirmed_handover_does_not_book_withdrawal(self):
        self.client.force_login(self.staff)
        request_id = str(uuid.uuid4())
        response = self.client.post(reverse("office-withdrawal"), {
            "action": "handover", "customer_id": str(self.customer.pk), "account_id": str(self.account.pk),
            "amount": "25.50", "request_id": request_id,
        })
        self.assertRedirects(response, reverse("office-withdrawal"))
        self.account.refresh_from_db()
        self.statement.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal("100.00"))
        self.assertEqual(self.statement.debitCount, 0)
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertEqual(PaymentOperation.objects.count(), 0)
        self.assertTrue(AuditEvent.objects.filter(event_type="OFFICE_WITHDRAWAL", outcome="FAILED").exists())

    def test_office_customer_lookup_is_scoped_to_employee_bank(self):
        other_bank = Bank.objects.create(name="Other", plz="1010", street="Street", city="Vienna", country="AT", bic="OTHERATWW")
        other_customer = Customer.objects.create(first_name="Other", last_name="Customer", plz="1010", city="Vienna",
                                                 street="Road", bank=other_bank, salary=Decimal("2000"),
                                                 customer_number=30001)
        self.client.force_login(self.staff)
        page = self.client.post(reverse("office-withdrawal"), {
            "action": "lookup", "customer_id": str(other_customer.pk), "request_id": str(uuid.uuid4()),
        })
        self.assertContains(page, "Customer was not found at your bank.")
        self.assertTrue(AuditEvent.objects.filter(event_type="OFFICE_ID_ATTESTATION", outcome="REJECTED").exists())

class CustodyAccountDomainTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="10099", password="a-strong-test-password"
        )
        bank = Bank.objects.create(
            name="Test Bank", plz="1010", street="Street", city="Vienna",
            country="AT", bic="TESTATWW",
        )
        self.customer = Customer.objects.create(
            first_name="Custody", last_name="Owner", plz="1010", city="Vienna",
            street="Road", bank=bank, salary=Decimal("2000.00"),
            customer_number=10099, user=user,
        )
        self.checking = CheckingAccount.objects.create(
            iban="AT000000000000000099", accountNumber="99", label="Everyday",
            creationDate=timezone.localdate(), customerNumber=10099,
            balance=Decimal("0.00"), overdraftLimit=Decimal("0.00"),
        )
        self.custody = CustodyAccount.objects.create(
            iban="AT000000000000000098", accountNumber="98", label="Securities",
            creationDate=timezone.localdate(), customerNumber=10099,
            refCheckAcc=self.checking,
        )
        self.stock = Stock.objects.create(
            name="Example AG", price=Decimal("10.0000"), quantity=10,
            isin="AT0000000001",
        )
        self.other_stock = Stock.objects.create(
            name="Other AG", price=Decimal("5.0000"), quantity=10,
            isin="AT0000000002",
        )

    def make_lot(self, quantity, remaining, days_ago=0, stock=None):
        return PurchasedStock.objects.create(
            custody_account=self.custody,
            stock=stock or self.stock,
            purchase_date=timezone.now() - timedelta(days=days_ago),
            purchase_price=Decimal("8.0000"),
            purchase_quantity=quantity,
            remaining_quantity=remaining,
        )

    def test_get_quantity_and_can_sell_sum_remaining_lots(self):
        self.make_lot(5, 5, days_ago=2)
        self.make_lot(4, 0, days_ago=1)

        self.assertEqual(self.custody.getQuantity(self.stock.isin), 5)
        self.assertTrue(self.custody.canSell(self.stock.isin.lower(), 5))
        self.assertFalse(self.custody.canSell(self.stock.isin, 6))
        self.assertFalse(self.custody.canSell(self.stock.isin, 0))
        self.assertFalse(self.custody.canSell(self.stock.isin, Decimal("1.5")))
        self.assertFalse(self.custody.canSell(self.other_stock.isin, 1))
        self.assertFalse(self.custody.canSell("", 1))

    def test_get_holdings_returns_fifo_lots_without_empty_lots(self):
        older = self.make_lot(2, 2, days_ago=2)
        newer = self.make_lot(3, 1, days_ago=1)
        self.make_lot(1, 0, days_ago=3)

        self.assertEqual(list(self.custody.getHoldings()), [older, newer])
