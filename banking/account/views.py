from decimal import Decimal, InvalidOperation
import uuid

from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import ValidationError
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from account.models import CheckingAccount
from businessPartner.models import BankCard, Customer, Employee
from transactionmanagement.models import AuditEvent, WithdrawalChannel
from transactionmanagement.services import TransactionManagementService
from account.forms import TransferForm


def _customer_for_user(user):
    try:
        customer = user.customer_profile
    except Customer.DoesNotExist:
        return None
    return customer if not customer.is_deleted else None


@require_http_methods(["GET", "POST"])
def sign_in(request):
    if request.user.is_authenticated:
        return redirect("withdrawal-options")
    form = AuthenticationForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.get_user()
        if not user.is_staff and _customer_for_user(user) is None:
            form.add_error(None, "This customer account is unavailable.")
        else:
            login(request, user)
            return redirect("withdrawal-options")
    return render(request, "account/login.html", {"form": form})


@login_required
def sign_out(request):
    logout(request)
    return redirect("login")


@login_required
def accounts(request):
    customer = _customer_for_user(request.user)
    if customer is None:
        return HttpResponseForbidden("Customer access is unavailable.")
    account_groups = customer.getAllAccounts()
    return render(request, "account/accounts.html", {"customer": customer, "account_groups": account_groups})


@login_required
@require_http_methods(["GET", "POST"])
def transfer(request):
    customer = _customer_for_user(request.user)
    if customer is None:
        return HttpResponseForbidden("Customer access is unavailable.")
    request_id = str(uuid.uuid4())
    review = False
    form = TransferForm(request.POST if request.method == "POST" else None, customer=customer)
    if request.method == "POST":
        try:
            request_id = str(uuid.UUID(request.POST.get("request_id", "")))
        except (ValueError, TypeError, AttributeError):
            form.add_error(None, "This transfer request has expired. Please start again.")
        action = request.POST.get("action")
        if not form.errors and action in {"review", "confirm"} and form.is_valid():
            if action == "review":
                review = True
            else:
                source, target = form.cleaned_data["source"], form.cleaned_data["target"]
                success, detail = TransactionManagementService.transfer(
                    actor=request.user, customer=customer,
                    source_type="checking" if isinstance(source, CheckingAccount) else "savings",
                    source_id=source.pk,
                    target_type="checking" if isinstance(target, CheckingAccount) else "savings",
                    target_id=target.pk, amount=form.cleaned_data["amount"],
                    reference=form.cleaned_data["reference"], request_id=uuid.UUID(request_id),
                )
                if success:
                    messages.success(request, detail)
                    return redirect("transfer")
                form.add_error(None, detail)
        elif action not in {"review", "confirm"} and not form.errors:
            form.add_error(None, "Choose an action to continue.")
    return render(request, "account/transfer.html", {
        "customer": customer, "form": form, "request_id": request_id,
        "review": review,
    })


@login_required
def withdrawal_options(request):
    customer = _customer_for_user(request.user)
    employee = _employee_for_user(request.user) if request.user.is_staff else None
    return render(request, "account/withdrawal_options.html", {
        "customer": customer,
        "employee": employee,
        "can_use_atm": customer is not None,
        "can_use_office": employee is not None,
    })


@login_required
@require_http_methods(["GET", "POST"])
def set_card_pin(request):
    customer = _customer_for_user(request.user)
    if customer is None:
        return HttpResponseForbidden("Customer access is unavailable.")
    cards = BankCard.objects.filter(customer=customer, is_active=True, is_locked=False)
    if request.method == "POST":
        card = cards.filter(pk=request.POST.get("card_id")).first()
        pin = request.POST.get("pin", "")
        confirmation = request.POST.get("confirmation", "")
        if card is None or len(pin) != 4 or not pin.isdigit() or pin != confirmation:
            messages.error(request, "Choose a card and enter matching four-digit PINs.")
        else:
            card.set_pin(pin)
            card.save(update_fields=["pin_hash", "failed_pin_attempts", "is_locked"])
            messages.success(request, "Card PIN saved.")
            return redirect("atm")
    return render(request, "account/set_pin.html", {"cards": cards})


@login_required
@require_http_methods(["GET", "POST"])
def atm(request):
    customer = _customer_for_user(request.user)
    if customer is None:
        return HttpResponseForbidden("Customer access is unavailable.")
    cards = BankCard.objects.filter(customer=customer, is_active=True, is_locked=False).exclude(pin_hash="")
    account_rows = CheckingAccount.objects.filter(customerNumber=customer.customer_number, isDeleted=False)
    request_id = str(uuid.uuid4())
    if request.method == "POST":
        try:
            if request.POST.get("action") == "cancel":
                TransactionManagementService.withdraw_cash(
                    actor=request.user, customer=customer, account_id=0,
                    amount=Decimal("0"), channel=WithdrawalChannel.ATM, payout_confirmed=False,
                    cancelled=True,
                    request_id=uuid.UUID(request.POST.get("request_id", "")),
                )
                messages.info(request, "Withdrawal cancelled.")
                return redirect("atm")
            card_id = request.POST.get("card_id")
            pin = request.POST.get("pin", "")
            if not TransactionManagementService.verify_card_pin(card_id=card_id, customer=customer, pin=pin, actor=request.user):
                raise ValidationError("Card PIN is incorrect or the card is locked.")
            amount = Decimal(request.POST.get("amount", "0"))
            success, message = TransactionManagementService.withdraw_cash(
                actor=request.user, customer=customer,
                account_id=int(request.POST.get("account_id", "")), bank_bic=request.POST.get("bank_bic", ""),
                amount=amount, channel=WithdrawalChannel.ATM,
                request_id=uuid.UUID(request.POST.get("request_id", "")),
            )
            (messages.success if success else messages.error)(request, message)
        except (ValidationError, InvalidOperation, ValueError, TypeError) as exc:
            messages.error(request, str(exc))
        return redirect("atm")
    return render(request, "account/atm.html", {
        "customer": customer,
        "cards": cards,
        "accounts": account_rows,
        "bank_bic": customer.bank.bic,
        "request_id": request_id,
    })


def _employee_for_user(user):
    try:
        return user.employee_profile
    except Employee.DoesNotExist:
        return None


@login_required
@require_http_methods(["GET", "POST"])
def office_withdrawal(request):
    employee = _employee_for_user(request.user) if request.user.is_staff else None
    if employee is None:
        return HttpResponseForbidden("Office withdrawal access requires a linked employee profile.")

    stage = "lookup"
    customers = Customer.objects.filter(bank=employee.bank, is_deleted=False).order_by(
        "last_name", "first_name", "customer_number"
    )
    accounts = CheckingAccount.objects.none()
    selected_customer = None
    request_id = str(uuid.uuid4())
    if request.method == "POST":
        try:
            request_id = str(uuid.UUID(request.POST.get("request_id") or request_id))
        except (ValueError, TypeError, AttributeError):
            messages.error(request, "Invalid request reference. Start the withdrawal again.")
            return redirect("office-withdrawal")
        action = request.POST.get("action")
        if action == "lookup":
            customer = customers.filter(pk=request.POST.get("customer_id")).first()
            if customer is None:
                AuditEvent.objects.create(event_type="OFFICE_ID_ATTESTATION", outcome="REJECTED",
                                          actor=request.user, request_id=uuid.UUID(request_id),
                                          details={"reason": "customer_not_found_in_employee_bank"})
                messages.error(request, "Customer was not found at your bank.")
            else:
                selected_customer = customer
                stage = "attestation"
        elif action == "attest":
            customer = Customer.objects.filter(pk=request.POST.get("customer_id"), bank=employee.bank,
                                               is_deleted=False).first()
            verified = request.POST.get("id_checked") == "yes"
            AuditEvent.objects.create(event_type="OFFICE_ID_ATTESTATION",
                                      outcome="SUCCESS" if customer and verified else "REJECTED",
                                      actor=request.user, request_id=uuid.UUID(request_id),
                                      related_type="Customer" if customer else "",
                                      related_id=str(customer.pk) if customer else "",
                                      details={"id_checked_in_person": bool(customer and verified)})
            if customer and verified:
                selected_customer = customer
                accounts = CheckingAccount.objects.filter(customerNumber=customer.customer_number,
                                                          isDeleted=False).order_by("accountNumber")
                stage = "withdrawal"
            else:
                messages.error(request, "Confirm that you checked the customer's ID in person.")
        elif action in {"handover", "cancel"}:
            customer = Customer.objects.filter(pk=request.POST.get("customer_id"), bank=employee.bank,
                                               is_deleted=False).first()
            attested = customer is not None and AuditEvent.objects.filter(
                event_type="OFFICE_ID_ATTESTATION", outcome="SUCCESS", actor=request.user,
                request_id=uuid.UUID(request_id), related_type="Customer", related_id=str(customer.pk),
                details__id_checked_in_person=True,
            ).exists()
            handover = action == "handover" and request.POST.get("cash_handed_over") == "yes"
            if customer is None or not attested:
                messages.error(request, "Complete customer lookup and ID attestation before continuing.")
                if action == "cancel":
                    AuditEvent.objects.create(event_type="OFFICE_WITHDRAWAL", outcome="CANCELLED", actor=request.user,
                                              request_id=uuid.UUID(request_id))
                else:
                    AuditEvent.objects.create(event_type="OFFICE_WITHDRAWAL", outcome="FAILED", actor=request.user,
                                              request_id=uuid.UUID(request_id),
                                              details={"reason": "customer_not_found_or_id_not_attested"})
            else:
                try:
                    amount = Decimal(request.POST.get("amount", "0"))
                    success, message = TransactionManagementService.withdraw_cash(
                        actor=request.user, customer=customer,
                        account_id=int(request.POST.get("account_id", "")), amount=amount,
                        channel=WithdrawalChannel.OFFICE, payout_confirmed=handover,
                        cancelled=action == "cancel",
                        request_id=uuid.UUID(request_id),
                    )
                    (messages.success if success else messages.error)(request, message)
                except (ValidationError, InvalidOperation, ValueError, TypeError) as exc:
                    AuditEvent.objects.create(event_type="OFFICE_WITHDRAWAL", outcome="FAILED", actor=request.user,
                                              request_id=uuid.UUID(request_id), details={"reason": str(exc)[:240]})
                    messages.error(request, str(exc))
            return redirect("office-withdrawal")
        return render(request, "account/office_withdrawal.html", {
            "employee": employee, "stage": stage, "selected_customer": selected_customer,
            "customers": customers, "accounts": accounts, "request_id": request_id,
        })
    return render(request, "account/office_withdrawal.html", {
        "employee": employee, "stage": stage, "selected_customer": selected_customer,
        "customers": customers, "accounts": accounts, "request_id": request_id,
    })


@login_required
@require_http_methods(["GET", "POST"])
def update_profile(request):
    customer = _customer_for_user(request.user)
    if customer is None:
        return HttpResponseForbidden("Customer access is unavailable.")
    editable = ("first_name", "last_name", "plz", "city", "street")
    if request.method == "POST":
        for field in editable:
            value = request.POST.get(field, getattr(customer, field)).strip()
            if len(value) > Customer._meta.get_field(field).max_length:
                messages.error(request, f"{field.replace('_', ' ').title()} is too long.")
                return render(request, "account/profile.html", {"customer": customer}, status=400)
            setattr(customer, field, value)
        customer.save(update_fields=editable)
        AuditEvent.objects.create(event_type="CUSTOMER_PROFILE_UPDATE", outcome="SUCCESS", actor=request.user,
                                  related_type="Customer", related_id=str(customer.pk))
        messages.success(request, "Profile updated.")
        return redirect("accounts")
    return render(request, "account/profile.html", {"customer": customer})
