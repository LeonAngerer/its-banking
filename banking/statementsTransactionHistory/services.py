from __future__ import annotations

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError

from statementsTransactionHistory.models import Statement


class StatementService:
    """Statement selection and posting updates.

    TransactionManagementService orchestrates financial operations and owns the
    transaction boundary/locks; this service encapsulates statement-specific
    rules.
    """

    @staticmethod
    def _account_type(account):
        return ContentType.objects.get_for_model(account)

    @classmethod
    def get_open_statement(cls, account, value_date, *, for_update=False):
        """Return the open statement covering value_date, or None."""

        account_type = cls._account_type(account)
        queryset = Statement.objects.filter(
            accountContentType=account_type,
            accountObjectId=account.pk,
            isClosed=False,
        )
        if for_update:
            queryset = queryset.select_for_update()
        return queryset.filter(startDate__lte=value_date, endDate__gte=value_date).first()

    @classmethod
    def require_open_statement(cls, account, value_date, *, for_update=False):
        """Return the open statement covering value_date or raise.

        This preserves the ATM behavior: a missing/mismatched open statement is an
        error and no statement is auto-created.
        """

        account_type = cls._account_type(account)
        queryset = Statement.objects.filter(
            accountContentType=account_type,
            accountObjectId=account.pk,
            isClosed=False,
            startDate__lte=value_date,
            endDate__gte=value_date,
        )
        if for_update:
            queryset = queryset.select_for_update()
        return queryset.get()

    @classmethod
    def get_or_create_open_statement(cls, account, now, *, for_update=False):
        """Return an open statement covering now, creating one when missing.

        This preserves stock-purchase behavior: if no open statement exists at all
        for the account, create one from now to one calendar month later. If an
        open statement exists but does not cover now, fail explicitly so staff can
        correct the period instead of creating an overlapping statement.
        """

        statement = cls.get_open_statement(account, now, for_update=for_update)
        if statement is not None:
            return statement

        account_type = cls._account_type(account)
        open_statements = Statement.objects.filter(
            accountContentType=account_type,
            accountObjectId=account.pk,
            isClosed=False,
        )
        if for_update:
            open_statements = open_statements.select_for_update()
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
            endDate=cls._one_month_later(now),
            openingBalance=account.balance,
            closingBalance=account.balance,
            createdAt=now,
            predecessor=previous,
        )

    @staticmethod
    def _one_month_later(moment):
        import calendar

        year = moment.year + (moment.month // 12)
        month = moment.month % 12 + 1
        day = min(moment.day, calendar.monthrange(year, month)[1])
        return moment.replace(year=year, month=month, day=day)

    @staticmethod
    def record_debit(statement, *, amount, closing_balance):
        statement.debitCount += 1
        statement.totalDebit += amount
        statement.closingBalance = closing_balance
        statement.save(update_fields=["debitCount", "totalDebit", "closingBalance"])

    @staticmethod
    def record_credit(statement, *, amount, closing_balance):
        statement.creditCount += 1
        statement.totalCredit += amount
        statement.closingBalance = closing_balance
        statement.save(update_fields=["creditCount", "totalCredit", "closingBalance"])

    @classmethod
    def assign_transaction(cls, tx, *, closing_balance):
        """Update the statement that already owns the transaction posting."""

        statement = tx.statement
        if statement is None:
            raise ValueError("Transaction has no statement.")
        if tx.isCredit():
            cls.record_credit(statement, amount=tx.amount, closing_balance=closing_balance)
        else:
            cls.record_debit(statement, amount=tx.amount, closing_balance=closing_balance)
        return statement
