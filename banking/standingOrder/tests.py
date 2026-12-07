from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from account.models import CheckingAccount
from businessPartner.models import Bank, Customer
from transactionmanagement.models import AuditEvent, PaymentOperation
from statementsTransactionHistory.models import Transaction

from .models import StandingOrder
from .services import StandingOrderService


class StandingOrderCreationTests(TestCase):
    def setUp(self):
        self.bank = Bank.objects.create(
            name="Example Bank",
            plz="1010",
            street="Main Street 1",
            city="Vienna",
            country="Austria",
            bic="EXAMPLATXXX",
        )
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="10001", password="test-password-123")
        self.customer = Customer.objects.create(
            first_name="Test",
            last_name="Customer",
            plz="1010",
            city="Vienna",
            street="Customer Street 1",
            bank=self.bank,
            salary=Decimal("3000.00"),
            customer_number=10001,
            user=self.user,
        )
        self.source = CheckingAccount.objects.create(
            iban="AT001111111111111111",
            accountNumber="10000001",
            label="Main account",
            creationDate=date(2026, 1, 1),
            customerNumber=self.customer.customer_number,
            balance=Decimal("500.00"),
            overdraftLimit=Decimal("100.00"),
        )
        self.target = CheckingAccount.objects.create(
            iban="AT002222222222222222",
            accountNumber="10000002",
            label="Savings transfer destination",
            creationDate=date(2026, 1, 1),
            customerNumber=self.customer.customer_number,
            balance=Decimal("100.00"),
            overdraftLimit=Decimal("0.00"),
        )

    def test_create_saves_instruction_without_executing_transfer(self):
        order = StandingOrderService.create_order(
            actor=self.user,
            customer=self.customer,
            source_account_id=self.source.pk,
            target_account_type="checking",
            target_account_id=self.target.pk,
            amount=Decimal("25.00"),
            frequency=1,
            first_exec_date=date(2027, 1, 5),
        )

        self.assertTrue(StandingOrder.objects.filter(pk=order.pk).exists())
        self.assertEqual(order.nextExecDate, date(2027, 1, 5))
        self.source.refresh_from_db()
        self.target.refresh_from_db()
        self.assertEqual(self.source.balance, Decimal("500.00"))
        self.assertEqual(self.target.balance, Decimal("100.00"))
        self.assertEqual(PaymentOperation.objects.count(), 0)
        self.assertEqual(Transaction.objects.count(), 0)
        self.assertTrue(
            AuditEvent.objects.filter(
                event_type="STANDING_ORDER_CREATE",
                outcome="SUCCESS",
                related_id=str(order.pk),
            ).exists()
        )

    def test_rejects_target_at_another_bank_and_audits_rejection(self):
        other_bank = Bank.objects.create(
            name="Other Bank",
            plz="1020",
            street="Other Street 1",
            city="Vienna",
            country="Austria",
            bic="OTHERATXXXX",
        )
        other_customer = Customer.objects.create(
            first_name="Other",
            last_name="Customer",
            plz="1020",
            city="Vienna",
            street="Other Street 1",
            bank=other_bank,
            salary=Decimal("2500.00"),
            customer_number=10002,
        )
        other_target = CheckingAccount.objects.create(
            iban="AT003333333333333333",
            accountNumber="20000001",
            label="Other bank account",
            creationDate=date(2026, 1, 1),
            customerNumber=other_customer.customer_number,
            balance=Decimal("0.00"),
            overdraftLimit=Decimal("0.00"),
        )

        with self.assertRaises(ValidationError):
            StandingOrderService.create_order(
                actor=self.user,
                customer=self.customer,
                source_account_id=self.source.pk,
                target_account_type="checking",
                target_account_id=other_target.pk,
                amount=Decimal("25.00"),
                frequency=1,
                first_exec_date=date(2027, 1, 5),
            )

        self.assertEqual(StandingOrder.objects.count(), 0)
        self.assertTrue(
            AuditEvent.objects.filter(
                event_type="STANDING_ORDER_CREATE",
                outcome="REJECTED",
            ).exists()
        )

    def test_view_requires_review_then_confirmation(self):
        self.client.force_login(self.user)
        url = reverse("standing-order-create")
        form_data = {
            "source_account": str(self.source.pk),
            "target_account": f"checking:{self.target.pk}",
            "amount": "30.00",
            "frequency": "1",
            "first_exec_date": "2027-02-01",
        }

        preview = self.client.post(url, {**form_data, "action": "preview"})
        self.assertEqual(preview.status_code, 200)
        self.assertTrue(preview.context["confirm"])
        self.assertEqual(StandingOrder.objects.count(), 0)

        created = self.client.post(url, {**form_data, "action": "confirm"})
        self.assertEqual(created.status_code, 302)
        self.assertEqual(StandingOrder.objects.count(), 1)
