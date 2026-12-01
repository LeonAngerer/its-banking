from django.contrib import admin

from statementsTransactionHistory.models import Statement, Transaction
from transactionmanagement.models import AuditEvent


class ImmutableAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Statement)
class StatementAdmin(ImmutableAdmin):
    def has_add_permission(self, request):
        return request.user.has_perm("statementsTransactionHistory.add_statement")

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        AuditEvent.objects.create(event_type="STATEMENT_OPEN", outcome="SUCCESS", actor=request.user,
                                  related_type="Statement", related_id=str(obj.pk))


admin.site.register(Transaction, ImmutableAdmin)
