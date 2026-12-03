import calendar
from datetime import datetime, time
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from statementsTransactionHistory.models import Statement
from transactionmanagement.models import AuditEvent


class StatementService:
    @staticmethod
    def period_bounds(at):
        local_at = timezone.localtime(at)
        start = timezone.make_aware(datetime(local_at.year, local_at.month, 1, 0, 0, 0))
        last_day = calendar.monthrange(local_at.year, local_at.month)[1]
        end = timezone.make_aware(datetime(local_at.year, local_at.month, last_day, 23, 59, 59, 999999))
        return start, end

    @classmethod
    def ensure_monthly_statement(cls, account, *, at=None, actor=None):
        """Return this account's open calendar-month statement, creating it if needed.

        Call inside the caller's transaction after locking the account row.
        """
        at = at or timezone.now()
        start, end = cls.period_bounds(at)
        content_type = ContentType.objects.get_for_model(account)
        key = {"accountContentType": content_type, "accountObjectId": account.pk}
        current = Statement.objects.select_for_update().filter(
            **key, startDate=start, endDate=end,
        ).first()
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
            **key,
            startDate=start,
            endDate=end,
            openingBalance=opening_balance,
            closingBalance=opening_balance,
            createdAt=at,
            predecessor=previous,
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
