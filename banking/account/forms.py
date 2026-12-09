from decimal import Decimal

from django import forms

from account.models import CheckingAccount, SavingsAccount
from businessPartner.models import Customer


class TransferForm(forms.Form):
    source_account = forms.ChoiceField(label="From account")
    target_account = forms.ChoiceField(label="To account")
    amount = forms.DecimalField(
        min_value=Decimal("0.01"), max_digits=15, decimal_places=2,
        label="Amount (€)", widget=forms.NumberInput(attrs={"step": "0.01", "min": "0.01"}),
    )
    reference = forms.CharField(label="Payment reference", max_length=255, required=False)

    def __init__(self, *args, customer, **kwargs):
        super().__init__(*args, **kwargs)
        self.customer = customer
        self.accounts = {}
        own_checking = CheckingAccount.objects.filter(
            customerNumber=customer.customer_number, isDeleted=False,
        ).order_by("label", "pk")
        own_savings = SavingsAccount.objects.filter(
            customerNumber=customer.customer_number, isDeleted=False,
        ).select_related("refCheckAcc").order_by("label", "pk")
        target_customer_numbers = Customer.objects.filter(
            bank_id=customer.bank_id, is_deleted=False,
        ).values_list("customer_number", flat=True)
        target_checking = CheckingAccount.objects.filter(
            customerNumber__in=target_customer_numbers, isDeleted=False,
        ).order_by("label", "pk")
        target_savings = SavingsAccount.objects.filter(
            customerNumber__in=target_customer_numbers, isDeleted=False,
        ).select_related("refCheckAcc").order_by("label", "pk")

        self.own_accounts = self._choices(own_checking, own_savings)
        self.target_accounts = self._choices(target_checking, target_savings)
        self.fields["source_account"].choices = self.own_accounts
        self.fields["target_account"].choices = self.target_accounts

    def _choices(self, checking, savings):
        choices = []
        for kind, queryset in (("checking", checking), ("savings", savings)):
            for account in queryset:
                key = f"{kind}:{account.pk}"
                self.accounts[key] = account
                choices.append((key, f"{account.label} · {account.iban}"))
        return choices

    def clean(self):
        cleaned = super().clean()
        source = self.accounts.get(cleaned.get("source_account"))
        target = self.accounts.get(cleaned.get("target_account"))
        if source is None or target is None:
            return cleaned
        if type(source) is type(target) and source.pk == target.pk:
            self.add_error("target_account", "Choose a different account.")
            return cleaned
        if isinstance(source, SavingsAccount) and (
            source.refCheckAcc_id != getattr(target, "pk", None)
            or source.refCheckAcc.customerNumber != source.customerNumber
        ):
            self.add_error("source_account", "Savings accounts can transfer only to their linked checking account.")
        if isinstance(target, SavingsAccount) and (
            target.refCheckAcc_id != getattr(source, "pk", None)
            or target.refCheckAcc.customerNumber != target.customerNumber
        ):
            self.add_error("target_account", "A savings account can receive transfers only from its linked checking account.")
        cleaned["source"] = source
        cleaned["target"] = target
        return cleaned
