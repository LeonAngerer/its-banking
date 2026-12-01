import uuid
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from account.models import CheckingAccount
from businessPartner.models import Bank, BankCard, Customer
from statementsTransactionHistory.models import Statement, Transaction
from transactionmanagement.models import AuditEvent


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
        now = timezone.now()
        return Statement.objects.create(
            accountContentType=ContentType.objects.get_for_model(account), accountObjectId=account.pk,
            startDate=now - timedelta(days=1), endDate=now + timedelta(days=30),
            openingBalance=account.balance, closingBalance=account.balance, createdAt=now,
        )

    def login_customer(self):
        response = self.client.post(reverse("login"), {"username": "10001", "password": self.password})
        self.assertRedirects(response, reverse("atm"))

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
        self.assertRedirects(response, reverse("admin:index"))
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)
