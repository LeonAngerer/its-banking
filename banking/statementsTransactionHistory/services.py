import calendar
from datetime import datetime
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from statementsTransactionHistory.models import Statement
from transactionmanagement.models import AuditEvent


class StatementService:
    """Statement selection, lifecycle, and posting updates."""

    @staticmethod
    def _account_type(account):
        return ContentType.objects.get_for_model(account)

    @staticmethod
    def _one_month_later(moment):
        year = moment.year + (moment.month // 12)
        month = moment.month % 12 + 1
        day = min(moment.day, calendar.monthrange(year, month)[1])
        return moment.replace(year=year, month=month, day=day)

    @staticmethod
    def period_bounds(at):
        local_at = timezone.localtime(at)
        start = timezone.make_aware(datetime(local_at.year, local_at.month, 1))
        last_day = calendar.monthrange(local_at.year, local_at.month)[1]
        end = timezone.make_aware(datetime(local_at.year, local_at.month, last_day, 23, 59, 59, 999999))
        return start, end

    @classmethod
    def get_open_statement(cls, account, value_date, *, for_update=False):
        queryset = Statement.objects.filter(
            accountContentType=cls._account_type(account), accountObjectId=account.pk,
            isClosed=False, startDate__lte=value_date, endDate__gte=value_date,
        )
        if for_update:
            queryset = queryset.select_for_update()
        return queryset.first()

    @classmethod
    def require_open_statement(cls, account, value_date, *, for_update=False):
        queryset = Statement.objects.filter(
            accountContentType=cls._account_type(account), accountObjectId=account.pk,
            isClosed=False, startDate__lte=value_date, endDate__gte=value_date,
        )
        if for_update:
            queryset = queryset.select_for_update()
        return queryset.get()

    @classmethod
    def get_or_create_open_statement(cls, account, now, *, for_update=False):
        """For trade settlement, create a one-month period only when none is open."""
        statement = cls.get_open_statement(account, now, for_update=for_update)
        if statement is not None:
            return statement
        open_statements = Statement.objects.filter(
            accountContentType=cls._account_type(account), accountObjectId=account.pk, isClosed=False,
        )
        if for_update:
            open_statements = open_statements.select_for_update()
        if open_statements.exists():
            raise ValidationError(
                "An open statement exists but does not cover the current date. Ask staff to correct the statement period."
            )
        previous = Statement.objects.filter(
            accountContentType=cls._account_type(account), accountObjectId=account.pk,
            successor__isnull=True,
        ).order_by("-endDate").first()
        return Statement.objects.create(
            accountContentType=cls._account_type(account), accountObjectId=account.pk,
            startDate=now, endDate=cls._one_month_later(now),
            openingBalance=account.balance, closingBalance=account.balance,
            createdAt=now, predecessor=previous,
        )

    @classmethod
    def ensure_monthly_statement(cls, account, *, at=None, actor=None):
        """Return/create the calendar-month cash statement; call inside atomic()."""
        at = at or timezone.now()
        start, end = cls.period_bounds(at)
        key = {"accountContentType": cls._account_type(account), "accountObjectId": account.pk}
        current = Statement.objects.select_for_update().filter(**key, startDate=start, endDate=end).first()
        if current:
            if current.isClosed:
                raise ValidationError("The statement for this calendar month is already closed.")
            return current
        overlap = Statement.objects.select_for_update().filter(
            **key, startDate__lte=end, endDate__gte=start,
        ).first()
        if overlap:
            raise ValidationError("An existing statement overlaps the current calendar month.")
        previous = Statement.objects.select_for_update().filter(
            **key, endDate__lt=start,
        ).order_by("-endDate").first()
        if previous and not previous.isClosed:
            previous.close()
            AuditEvent.objects.create(
                event_type="STATEMENT_CLOSE", outcome="SUCCESS", actor=actor,
                related_type="Statement", related_id=str(previous.pk),
            )
        opening_balance = getattr(account, "balance", Decimal("0.00"))
        statement = Statement.objects.create(
            **key, startDate=start, endDate=end, openingBalance=opening_balance,
            closingBalance=opening_balance, createdAt=at, predecessor=previous,
        )
        AuditEvent.objects.create(
            event_type="STATEMENT_OPEN", outcome="SUCCESS", actor=actor,
            related_type="Statement", related_id=str(statement.pk),
        )
        return statement

    @classmethod
    def ensure_for_new_cash_account(cls, account, *, actor=None):
        with transaction.atomic():
            return cls.ensure_monthly_statement(account, actor=actor)

    @staticmethod
    def record_debit(statement, *, amount, closing_balance):
        if statement.isClosed:
            raise ValidationError("Cannot update a closed statement.")
        statement.debitCount += 1
        statement.totalDebit += amount
        statement.closingBalance = closing_balance
        statement.save(update_fields=["debitCount", "totalDebit", "closingBalance"])

    @staticmethod
    def record_credit(statement, *, amount, closing_balance):
        if statement.isClosed:
            raise ValidationError("Cannot update a closed statement.")
        statement.creditCount += 1
        statement.totalCredit += amount
        statement.closingBalance = closing_balance
        statement.save(update_fields=["creditCount", "totalCredit", "closingBalance"])

    @staticmethod
    def assign_transaction(tx, *, closing_balance):
        if tx.statement is None:
            raise ValidationError("Transaction has no statement.")
        tx.statement.addTransaction(tx)
        if tx.statement.closingBalance != closing_balance:
            raise ValidationError("Statement balance does not match the account balance.")
        return tx.statement
