from __future__ import annotations

from transactionmanagement.models import AuditEvent


class AuditService:
    """Central audit recording for financial and administrative actions.

    Audit records must not contain secrets (PINs, passwords, tokens).
    Failure audits for rolled-back financial operations must be written outside
    the rolled-back transaction.
    """

    @staticmethod
    def record_attempt(
        *,
        actor,
        action: str,
        outcome: str,
        request_id,
        related_obj=None,
        details=None,
    ):
        return AuditEvent.objects.create(
            event_type=action,
            outcome=outcome,
            actor=actor if getattr(actor, "is_authenticated", False) else None,
            request_id=request_id,
            related_type=related_obj.__class__.__name__ if related_obj else "",
            related_id=str(related_obj.pk) if related_obj else "",
            details=details or {},
        )

    @classmethod
    def record(cls, *, event: str, outcome: str, actor, request_id, account=None, details=None):
        """Compatibility wrapper used by existing service code."""

        return cls.record_attempt(
            actor=actor,
            action=event,
            outcome=outcome,
            request_id=request_id,
            related_obj=account,
            details=details,
        )
