from django.contrib import admin

from statementsTransactionHistory.models import Statement, Transaction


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


admin.site.register(Transaction, ImmutableAdmin)
