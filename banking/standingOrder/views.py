from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from account.models import CheckingAccount
from businessPartner.models import Customer

from .forms import StandingOrderCreateForm
from .models import StandingOrder
from .services import StandingOrderService


def _customer_for_user(user):
    try:
        customer = user.customer_profile
    except Customer.DoesNotExist:
        return None
    return customer if not customer.is_deleted else None


@login_required
@require_http_methods(["GET", "POST"])
def create_standing_order(request):
    customer = _customer_for_user(request.user)
    if customer is None:
        return HttpResponseForbidden("Customer access is unavailable.")

    initial = {"first_exec_date": timezone.localdate(), "frequency": 1}
    form = StandingOrderCreateForm(
        request.POST or None,
        customer=customer,
        initial=initial if request.method == "GET" else None,
    )
    confirm = False

    if request.method == "POST":
        action = request.POST.get("action")
        if form.is_valid():
            if action == "preview":
                confirm = True
            elif action == "confirm":
                data = form.cleaned_data
                try:
                    order = StandingOrderService.create_order(
                        actor=request.user,
                        customer=customer,
                        source_account_id=data["source_account"].pk,
                        target_account_type=data["target_account_type"],
                        target_account_id=data["target_account_id"],
                        amount=data["amount"],
                        frequency=data["frequency"],
                        first_exec_date=data["first_exec_date"],
                        end_date=data["end_date"],
                    )
                except ValidationError as exc:
                    for message in exc.messages:
                        form.add_error(None, message)
                else:
                    messages.success(
                        request,
                        f"Standing order {str(order.pk)[:8]} was created successfully. No transfer was executed.",
                    )
                    return redirect("standing-order-create")
        elif action == "confirm":
            messages.error(request, "Please correct the highlighted fields before confirming.")

    orders = StandingOrder.objects.filter(
        srcAcc__customerNumber=customer.customer_number,
    ).select_related("srcAcc", "targetContentType").order_by("-firstExecDate", "-id")

    return render(
        request,
        "standingOrder/create.html",
        {
            "customer": customer,
            "form": form,
            "confirm": confirm,
            "orders": orders,
            "checking_account_count": CheckingAccount.objects.filter(
                customerNumber=customer.customer_number,
                isDeleted=False,
            ).count(),
        },
    )
