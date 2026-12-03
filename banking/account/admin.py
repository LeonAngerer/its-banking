from django.contrib import admin
from django.db.models import QuerySet

from account.models import CheckingAccount, CustodyAccount, PurchasedStock, SavingsAccount
from statementsTransactionHistory.services import StatementService
from transactionmanagement.models import AuditEvent


class SoftDeleteAccountAdmin(admin.ModelAdmin):
    list_display = ("accountNumber", "label", "customerNumber", "isDeleted")
    list_filter = ("isDeleted",)
    search_fields = ("accountNumber", "iban", "customerNumber", "label")
    def get_readonly_fields(self, request, obj=None):
        fields = list(super().get_readonly_fields(request, obj))
        if any(f.name == "balance" for f in self.model._meta.fields):
            fields.append("balance")
        return fields

    def delete_model(self, request, obj):
        obj.isDeleted = True
        obj.save(update_fields=["isDeleted"])
        AuditEvent.objects.create(event_type="ACCOUNT_SOFT_DELETE", outcome="SUCCESS", actor=request.user,
                                  related_type=self.model.__name__, related_id=str(obj.pk))

    def delete_queryset(self, request, queryset: QuerySet):
        for obj in queryset:
            self.delete_model(request, obj)

    def save_model(self, request, obj, form, change):
        reference = getattr(obj, "refCheckAcc", None)
        if reference is not None and reference.customerNumber != obj.customerNumber:
            from django.core.exceptions import ValidationError
            raise ValidationError("A savings or custody account must reference the same customer's checking account.")
        super().save_model(request, obj, form, change)
        if not change and isinstance(obj, (CheckingAccount, SavingsAccount)):
            StatementService.ensure_for_new_cash_account(obj, actor=request.user)
        AuditEvent.objects.create(event_type="ACCOUNT_CHANGE", outcome="SUCCESS", actor=request.user,
                                  related_type=self.model.__name__, related_id=str(obj.pk))


admin.site.register(CheckingAccount, SoftDeleteAccountAdmin)
admin.site.register(SavingsAccount, SoftDeleteAccountAdmin)
admin.site.register(CustodyAccount, SoftDeleteAccountAdmin)
admin.site.register(PurchasedStock)
