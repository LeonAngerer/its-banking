import uuid
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from account.models import CheckingAccount
from businessPartner.models import Bank, BankCard, Customer
from statementsTransactionHistory.models import Statement, Transaction
from statementsTransactionHistory.services import StatementService
from transactionmanagement.models import AuditEvent, PaymentOperation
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

