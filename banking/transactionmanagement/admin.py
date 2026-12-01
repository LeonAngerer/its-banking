from django.contrib import admin

from transactionmanagement.models import AuditEvent, PaymentOperation, StockTrade


class ImmutableAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuditEvent)
class AuditEventAdmin(ImmutableAdmin):
    list_display = ("event_type", "outcome", "created_at", "actor", "related_type", "related_id")
    list_filter = ("event_type", "outcome")


admin.site.register(PaymentOperation, ImmutableAdmin)
admin.site.register(StockTrade, ImmutableAdmin)
