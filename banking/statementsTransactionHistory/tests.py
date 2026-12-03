from datetime import datetime
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from account.models import CheckingAccount
from statementsTransactionHistory.models import Statement
from statementsTransactionHistory.services import StatementService


class MonthlyStatementServiceTests(TestCase):
    def setUp(self):
        self.account = CheckingAccount.objects.create(
            iban="AT000000000000000003", accountNumber="10003", label="Monthly test",
            creationDate=timezone.localdate(), customerNumber=10003,
            balance=Decimal("42.00"), overdraftLimit=Decimal("0.00"),
        )

    def test_period_bounds_cover_exact_calendar_month(self):
        at = timezone.make_aware(datetime(2026, 2, 15, 12, 0, 0))
        start, end = StatementService.period_bounds(at)
        self.assertEqual(start, timezone.make_aware(datetime(2026, 2, 1, 0, 0, 0)))
        self.assertEqual(end, timezone.make_aware(datetime(2026, 2, 28, 23, 59, 59, 999999)))

    def test_statement_is_created_with_account_balance_and_reused(self):
        statement = StatementService.ensure_monthly_statement(self.account)
        same_period = StatementService.ensure_monthly_statement(self.account)
        self.assertEqual(statement.pk, same_period.pk)
        self.assertEqual(statement.openingBalance, Decimal("42.00"))
        self.assertEqual(statement.closingBalance, Decimal("42.00"))
        self.assertEqual(Statement.objects.count(), 1)

    def test_new_month_closes_previous_and_links_successor(self):
        january = timezone.make_aware(datetime(2026, 1, 15, 12, 0, 0))
        february = timezone.make_aware(datetime(2026, 2, 15, 12, 0, 0))
        first = StatementService.ensure_monthly_statement(self.account, at=january)
        second = StatementService.ensure_monthly_statement(self.account, at=february)
        first.refresh_from_db()
        self.assertTrue(first.isClosed)
        self.assertEqual(second.predecessor_id, first.pk)
        self.assertEqual(second.openingBalance, self.account.balance)
        self.assertEqual(Statement.objects.count(), 2)

    def test_monthly_statements_reference_the_account(self):
        statement = StatementService.ensure_monthly_statement(self.account)
        self.assertEqual(statement.accountContentType, ContentType.objects.get_for_model(self.account))
        self.assertEqual(statement.accountObjectId, self.account.pk)

    def test_closed_current_month_cannot_be_reopened(self):
        statement = StatementService.ensure_monthly_statement(self.account)
        statement.close()
        with self.assertRaises(ValidationError):
            StatementService.ensure_monthly_statement(self.account)
