from decimal import Decimal

from django import forms
from account.models import CheckingAccount, SavingsAccount
from businessPartner.models import Customer


class StandingOrderCreateForm(forms.Form):
    source_account = forms.ModelChoiceField(
        queryset=CheckingAccount.objects.none(),
        label="Source checking account",
        empty_label="Select source account",
    )
    target_account = forms.ChoiceField(
        choices=(),
        label="Target account",
        help_text="Only eligible accounts at your bank are shown.",
    )
    amount = forms.DecimalField(
        max_digits=15,
        decimal_places=2,
        min_value=Decimal("0.01"),
        label="Amount (€)",
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0.01", "placeholder": "0.00"}),
    )
    frequency = forms.IntegerField(
        min_value=1,
        initial=1,
        label="Interval (months)",
        help_text="For example, 1 means every month and 3 means every three months.",
        widget=forms.NumberInput(attrs={"min": "1", "step": "1"}),
    )
    first_exec_date = forms.DateField(
        label="First execution date",
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        input_formats=["%Y-%m-%d"],
    )
    end_date = forms.DateField(
        label="Optional end date",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        input_formats=["%Y-%m-%d"],
    )

    def __init__(self, *args, customer: Customer, **kwargs):
        super().__init__(*args, **kwargs)
        self.customer = customer
        self.source_accounts = CheckingAccount.objects.filter(
            customerNumber=customer.customer_number,
            isDeleted=False,
        ).order_by("accountNumber")
        self.fields["source_account"].queryset = self.source_accounts

        bank_customer_numbers = Customer.objects.filter(
            bank=customer.bank,
            is_deleted=False,
        ).values_list("customer_number", flat=True)
        target_checking = CheckingAccount.objects.filter(
            customerNumber__in=bank_customer_numbers,
            isDeleted=False,
        ).order_by("accountNumber")
        target_savings = SavingsAccount.objects.filter(
            customerNumber__in=bank_customer_numbers,
            isDeleted=False,
        ).order_by("accountNumber")

        choices = [("", "Select target account")]
        choices.extend(
            (f"checking:{account.pk}", f"Checking · {account.label} · ending {account.iban[-4:]}")
            for account in target_checking
        )
        choices.extend(
            (f"savings:{account.pk}", f"Savings · {account.label} · ending {account.iban[-4:]}")
            for account in target_savings
        )
        self.fields["target_account"].choices = choices

    def clean(self):
        cleaned = super().clean()
        source = cleaned.get("source_account")
        raw_target = cleaned.get("target_account")
        first_date = cleaned.get("first_exec_date")
        end_date = cleaned.get("end_date")

        target = None
        if raw_target:
            try:
                account_type, raw_id = raw_target.split(":", 1)
                account_id = int(raw_id)
            except (ValueError, AttributeError):
                self.add_error("target_account", "Select a valid target account.")
            else:
                if account_type == "checking":
                    target = CheckingAccount.objects.filter(
                        pk=account_id,
                        isDeleted=False,
                    ).first()
                elif account_type == "savings":
                    target = SavingsAccount.objects.filter(
                        pk=account_id,
                        isDeleted=False,
                    ).first()
                if target is None:
                    self.add_error("target_account", "The selected target account is unavailable.")
                else:
                    cleaned["target_account_object"] = target
                    cleaned["target_account_type"] = account_type
                    cleaned["target_account_id"] = account_id

        if source and target:
            if isinstance(target, CheckingAccount) and target.pk == source.pk:
                self.add_error("target_account", "Source and target account must be different.")
            if isinstance(target, SavingsAccount) and target.refCheckAcc_id != source.pk:
                self.add_error(
                    "target_account",
                    "The selected savings account must reference the source checking account.",
                )

            target_owner = Customer.objects.filter(
                customer_number=target.customerNumber,
                is_deleted=False,
            ).first()
            if target_owner is None or target_owner.bank_id != self.customer.bank_id:
                self.add_error("target_account", "The target account must belong to the same bank.")

        if first_date and end_date and end_date < first_date:
            self.add_error("end_date", "The end date cannot be before the first execution date.")

        return cleaned
