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
from businessPartner.models import BankCard, Customer
from transactionmanagement.models import AuditEvent
from transactionmanagement.services import TransactionManagementService


def _customer_for_user(user):
    try:
        customer = user.customer_profile
    except Customer.DoesNotExist:
        return None
    return customer if not customer.is_deleted else None


@require_http_methods(["GET", "POST"])
def sign_in(request):
    if request.user.is_authenticated:
        return redirect("admin:index" if request.user.is_staff else "atm")
    form = AuthenticationForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.get_user()
        if not user.is_staff and _customer_for_user(user) is None:
            form.add_error(None, "This customer account is unavailable.")
        else:
            login(request, user)
            return redirect("admin:index" if user.is_staff else "atm")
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
                    actor=request.user, customer=customer, card_id=request.POST.get("card_id"),
                    pin=request.POST.get("pin", ""), account_id=0, bank_bic=customer.bank.bic,
                    amount=Decimal("0"), confirm=False,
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
                actor=request.user, customer=customer, card_id=card_id, pin=pin,
                account_id=int(request.POST.get("account_id", "")), bank_bic=request.POST.get("bank_bic", ""),
                amount=amount, confirm=request.POST.get("action") == "confirm",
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
