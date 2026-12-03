from django import forms
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.db import transaction
from decimal import Decimal

from account.models import CheckingAccount
from statementsTransactionHistory.services import StatementService
from businessPartner.models import Bank, BankBranch, BankCard, Customer, Employee
from transactionmanagement.models import AuditEvent


class CustomerOpeningForm(forms.ModelForm):
    account_type = forms.ChoiceField(choices=(("checking", "Checking"),))
    account_iban = forms.CharField(max_length=34)
    account_number = forms.CharField(max_length=34)
    account_label = forms.CharField(max_length=255)
    overdraft_limit = forms.DecimalField(max_digits=15, decimal_places=2, required=False, initial=0, min_value=Decimal("0.00"))

    class Meta:
        model = Customer
        fields = ("first_name", "last_name", "plz", "city", "street", "bank", "salary", "customer_number")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    form = CustomerOpeningForm
    list_display = ("customer_number", "first_name", "last_name", "bank", "is_deleted")
    search_fields = ("customer_number", "first_name", "last_name")
    list_filter = ("is_deleted", "bank")
    readonly_fields = ("user",)

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        if not change:
            user_model = get_user_model()
            obj.user = user_model.objects.create_user(username=str(obj.customer_number), password=None)
            obj.user.set_unusable_password()
            obj.user.save(update_fields=["password"])
            AuditEvent.objects.create(event_type="CUSTOMER_USER_PROVISION", outcome="SUCCESS", actor=request.user,
                                      related_type="User", related_id=str(obj.user.pk))
        super().save_model(request, obj, form, change)
        AuditEvent.objects.create(event_type="CUSTOMER_CHANGE", outcome="SUCCESS", actor=request.user,
                                  related_type="Customer", related_id=str(obj.pk))

    @transaction.atomic
    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        if not change:
            data = form.cleaned_data
            kind = data["account_type"]
            common = dict(iban=data["account_iban"], accountNumber=data["account_number"],
                          label=data["account_label"], creationDate=__import__("datetime").date.today(),
                          customerNumber=form.instance.customer_number)
            account = CheckingAccount.objects.create(**common, overdraftLimit=data.get("overdraft_limit") or 0)
            StatementService.ensure_for_new_cash_account(account, actor=request.user)
            AuditEvent.objects.create(event_type="ACCOUNT_OPEN", outcome="SUCCESS", actor=request.user,
                                      related_type="CheckingAccount", related_id=str(account.pk))

    def delete_model(self, request, obj):
        obj.is_deleted = True
        obj.save(update_fields=["is_deleted"])
        for card in obj.cards.all():
            card.is_active = False
            card.save(update_fields=["is_active"])
            AuditEvent.objects.create(event_type="BANK_CARD_DEACTIVATE", outcome="SUCCESS", actor=request.user,
                                      related_type="BankCard", related_id=str(card.pk))
        if obj.user_id:
            obj.user.is_active = False
            obj.user.save(update_fields=["is_active"])
        AuditEvent.objects.create(event_type="CUSTOMER_SOFT_DELETE", outcome="SUCCESS", actor=request.user,
                                  related_type="Customer", related_id=str(obj.pk))

    def delete_queryset(self, request, queryset):
        for obj in queryset.select_related("user"):
            self.delete_model(request, obj)


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ("employee_number", "first_name", "last_name", "bank", "user")
    search_fields = ("employee_number", "first_name", "last_name")


@admin.register(BankCard)
class BankCardAdmin(admin.ModelAdmin):
    list_display = ("id", "customer", "is_active", "is_locked", "failed_pin_attempts")
    readonly_fields = ("pin_hash", "failed_pin_attempts", "created_at")
    actions = ["reset_card_lock"]
    exclude = ("pin_hash",)

    @admin.action(description="Reset lock and failed PIN count")
    def reset_card_lock(self, request, queryset):
        for card in queryset:
            card.reset_lock()
            card.save(update_fields=["is_locked", "failed_pin_attempts"])
            AuditEvent.objects.create(event_type="BANK_CARD_LOCK_RESET", outcome="SUCCESS", actor=request.user,
                                      related_type="BankCard", related_id=str(card.pk))

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        AuditEvent.objects.create(event_type="BANK_CARD_CHANGE", outcome="SUCCESS", actor=request.user,
                                  related_type="BankCard", related_id=str(obj.pk))


admin.site.register(Bank)
admin.site.register(BankBranch)
