from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from account.models import CustodyAccount, PurchasedStock
from businessPartner.models import Customer
from stockMarket.market_data import MarketDataError
from stockMarket.models import Stock
from stockMarket.services import StockMarketService
from transactionmanagement.models import StockTrade, TradeType
from transactionmanagement.services import TransactionManagementService


def _customer_for_user(user):
    try:
        customer = user.customer_profile
    except Customer.DoesNotExist:
        return None
    return customer if not customer.is_deleted else None


def _base_context(customer):
    today = StockMarketService.trade_date()
    purchased_isins = set(
        StockTrade.objects.filter(
            type=TradeType.BUY,
            customerNumber=customer.customer_number,
            tradeDate=today,
        ).values_list("isin", flat=True)
    )
    return {
        "customer": customer,
        "custody_accounts": CustodyAccount.objects.filter(
            customerNumber=customer.customer_number,
            isDeleted=False,
            refCheckAcc__isDeleted=False,
        ).select_related("refCheckAcc"),
        "stocks": StockMarketService.tradable_stocks(),
        "purchased_isins": purchased_isins,
        "today": today,
        "request_id": uuid.uuid4(),
        "preview": None,
    }


def _sell_context(customer):
    custody_accounts = (
        CustodyAccount.objects.filter(
            customerNumber=customer.customer_number,
            isDeleted=False,
            refCheckAcc__isDeleted=False,
        )
        .select_related("refCheckAcc")
        .order_by("label", "accountNumber")
    )
    lots = (
        PurchasedStock.objects.filter(
            custody_account__customerNumber=customer.customer_number,
            custody_account__isDeleted=False,
            custody_account__refCheckAcc__isDeleted=False,
            remaining_quantity__gt=0,
        )
        .select_related("stock", "custody_account", "custody_account__refCheckAcc")
        .order_by("custody_account__label", "stock__name", "purchase_date", "id")
    )
    holdings = {}
    for lot in lots:
        key = (lot.custody_account_id, lot.stock.isin)
        holding = holdings.get(key)
        if holding is None:
            holding = {
                "custody": lot.custody_account,
                "stock": lot.stock,
                "available": 0,
                "lots": [],
            }
            holdings[key] = holding
        holding["available"] += lot.remaining_quantity
        holding["lots"].append(lot)
    return {
        "customer": customer,
        "custody_accounts": custody_accounts,
        "holdings": list(holdings.values()),
        "request_id": uuid.uuid4(),
        "preview": None,
    }


def _fifo_lots(custody, stock):
    return (
        PurchasedStock.objects.filter(
            custody_account=custody,
            stock=stock,
            remaining_quantity__gt=0,
        )
        .select_related("stock")
        .order_by("purchase_date", "id")
    )


def _lot_allocation(lots, quantity):
    remaining = quantity
    allocation = []
    for lot in lots:
        if remaining <= 0:
            break
        take = min(remaining, lot.remaining_quantity)
        allocation.append(
            {
                "lot": lot,
                "take": take,
                "after": lot.remaining_quantity - take,
            }
        )
        remaining -= take
    return allocation


@login_required
@require_http_methods(["GET", "POST"])
def purchase_stock(request):
    customer = _customer_for_user(request.user)
    if customer is None:
        return HttpResponseForbidden("Customer access is unavailable.")

    context = _base_context(customer)
    if request.method == "GET":
        return render(request, "stockMarket/purchase.html", context)

    try:
        request_id = uuid.UUID(request.POST.get("request_id", ""))
    except (AttributeError, TypeError, ValueError):
        messages.error(request, "This form expired. Please try again.")
        return redirect("buy-stocks")

    action = request.POST.get("action")
    if action == "cancel":
        TransactionManagementService.purchase_stock(
            actor=request.user,
            customer=customer,
            custody_account_id=0,
            isin=request.POST.get("isin", ""),
            quantity=0,
            confirm=False,
            request_id=request_id,
        )
        messages.info(request, "Stock purchase cancelled.")
        return redirect("buy-stocks")

    try:
        custody_account_id = int(request.POST.get("custody_account_id", ""))
        quantity = int(request.POST.get("quantity", ""))
        isin = (request.POST.get("isin") or "").strip().upper()
        custody = context["custody_accounts"].filter(pk=custody_account_id).first()
        if custody is None:
            raise ValidationError("Choose one of your custody accounts.")
        stock = Stock.objects.filter(isin=isin).first()
        if stock is None:
            raise ValidationError("Choose a stock to purchase.")
        if quantity <= 0:
            raise ValidationError("Quantity must be a whole number greater than zero.")

        if action == "preview":
            quote = StockMarketService.get_quote(isin)
            total = (quote.price * quantity).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            if isin in context["purchased_isins"]:
                raise ValidationError("This stock has already been purchased today.")
            if not stock.hasQuantity(quantity):
                raise ValidationError("The requested stock quantity is not available.")
            if not custody.refCheckAcc.canDebit(total):
                raise ValidationError("Insufficient available funds.")
            context.update(
                {
                    "preview": {
                        "custody": custody,
                        "stock": stock,
                        "quote": quote,
                        "quantity": quantity,
                        "total": total,
                    },
                    "request_id": request_id,
                }
            )
            return render(request, "stockMarket/purchase.html", context)

        if action == "confirm":
            expected_price = Decimal(request.POST.get("expected_price", ""))
            success, message = TransactionManagementService.purchase_stock(
                actor=request.user,
                customer=customer,
                custody_account_id=custody_account_id,
                isin=isin,
                quantity=quantity,
                confirm=True,
                expected_price=expected_price,
                request_id=request_id,
            )
            if success:
                trade = (
                    StockTrade.objects.select_related(
                        "stock", "custodyAccount", "custodyAccount__refCheckAcc"
                    )
                    .filter(paymentOperation__requestId=request_id)
                    .first()
                )
                if trade and trade.custodyAccount.customerNumber == customer.customer_number:
                    return redirect("purchase-confirmation", trade_id=trade.pk)
                messages.success(request, message)
                return redirect("stock-holdings")
            messages.error(request, message)
            return redirect("buy-stocks")

        raise ValidationError("Unknown purchase action.")
    except (MarketDataError, ValidationError, InvalidOperation, ValueError, TypeError) as exc:
        messages.error(request, str(exc))
        return redirect("buy-stocks")


@login_required
def purchase_confirmation(request, trade_id):
    customer = _customer_for_user(request.user)
    if customer is None:
        return HttpResponseForbidden("Customer access is unavailable.")

    trade = get_object_or_404(
        StockTrade.objects.select_related(
            "stock",
            "custodyAccount",
            "custodyAccount__refCheckAcc",
            "paymentOperation",
        ),
        pk=trade_id,
        type=TradeType.BUY,
    )
    if trade.custodyAccount.customerNumber != customer.customer_number:
        raise Http404()

    holdings = (
        PurchasedStock.objects.filter(
            custody_account=trade.custodyAccount,
            remaining_quantity__gt=0,
        )
        .select_related("stock")
        .order_by("-purchase_date")
    )
    return render(
        request,
        "stockMarket/confirmation.html",
        {
            "customer": customer,
            "trade": trade,
            "holdings": holdings,
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def sell_stock(request):
    customer = _customer_for_user(request.user)
    if customer is None:
        return HttpResponseForbidden("Customer access is unavailable.")

    context = _sell_context(customer)
    if request.method == "GET":
        return render(request, "stockMarket/sell.html", context)

    try:
        request_id = uuid.UUID(request.POST.get("request_id", ""))
    except (AttributeError, TypeError, ValueError):
        messages.error(request, "This form expired. Please try again.")
        return redirect("sell-stocks")

    action = request.POST.get("action")
    if action == "cancel":
        TransactionManagementService.sell_stock(
            actor=request.user,
            customer=customer,
            custody_account_id=0,
            isin=request.POST.get("isin", ""),
            quantity=0,
            confirm=False,
            request_id=request_id,
        )
        messages.info(request, "Stock sale cancelled.")
        return redirect("sell-stocks")

    try:
        custody_account_id = int(request.POST.get("custody_account_id", ""))
        quantity = int(request.POST.get("quantity", ""))
        isin = (request.POST.get("isin") or "").strip().upper()
        custody = context["custody_accounts"].filter(pk=custody_account_id).first()
        if custody is None:
            raise ValidationError("Choose one of your custody accounts.")
        stock = Stock.objects.filter(isin=isin).first()
        if stock is None:
            raise ValidationError("Choose a stock to sell.")
        if quantity <= 0:
            raise ValidationError("Quantity must be a whole number greater than zero.")

        lots = list(_fifo_lots(custody, stock))
        available = sum(lot.remaining_quantity for lot in lots)
        if available < quantity:
            raise ValidationError("You do not hold enough shares of this stock to sell.")

        if action == "preview":
            quote = StockMarketService.get_quote(isin)
            if not quote.price.is_finite() or quote.price <= 0:
                raise MarketDataError(f"No valid quote is available for {isin}.")
            total = (quote.price * quantity).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            context.update(
                {
                    "preview": {
                        "custody": custody,
                        "stock": stock,
                        "quote": quote,
                        "quantity": quantity,
                        "total": total,
                        "available": available,
                        "allocation": _lot_allocation(lots, quantity),
                    },
                    "request_id": request_id,
                }
            )
            return render(request, "stockMarket/sell.html", context)

        if action == "confirm":
            expected_price = Decimal(request.POST.get("expected_price", ""))
            success, message = TransactionManagementService.sell_stock(
                actor=request.user,
                customer=customer,
                custody_account_id=custody_account_id,
                isin=isin,
                quantity=quantity,
                confirm=True,
                expected_price=expected_price,
                request_id=request_id,
            )
            if success:
                trade = (
                    StockTrade.objects.select_related(
                        "stock", "custodyAccount", "custodyAccount__refCheckAcc"
                    )
                    .filter(paymentOperation__requestId=request_id, type=TradeType.SELL)
                    .first()
                )
                if trade and trade.custodyAccount.customerNumber == customer.customer_number:
                    return redirect("sale-confirmation", trade_id=trade.pk)
                messages.success(request, message)
                return redirect("sell-stocks")
            messages.error(request, message)
            return redirect("sell-stocks")

        raise ValidationError("Unknown sale action.")
    except (MarketDataError, ValidationError, InvalidOperation, ValueError, TypeError) as exc:
        messages.error(request, str(exc))
        return redirect("sell-stocks")


@login_required
def sale_confirmation(request, trade_id):
    customer = _customer_for_user(request.user)
    if customer is None:
        return HttpResponseForbidden("Customer access is unavailable.")

    trade = get_object_or_404(
        StockTrade.objects.select_related(
            "stock",
            "custodyAccount",
            "custodyAccount__refCheckAcc",
            "paymentOperation",
        ),
        pk=trade_id,
        type=TradeType.SELL,
    )
    if trade.custodyAccount.customerNumber != customer.customer_number:
        raise Http404()

    holdings = (
        PurchasedStock.objects.filter(
            custody_account=trade.custodyAccount,
            remaining_quantity__gt=0,
        )
        .select_related("stock")
        .order_by("-purchase_date")
    )
    return render(
        request,
        "stockMarket/sale_confirmation.html",
        {
            "customer": customer,
            "trade": trade,
            "holdings": holdings,
        },
    )


@login_required
def holdings(request):
    customer = _customer_for_user(request.user)
    if customer is None:
        return HttpResponseForbidden("Customer access is unavailable.")

    custody_accounts = (
        CustodyAccount.objects.filter(
            customerNumber=customer.customer_number,
            isDeleted=False,
        )
        .select_related("refCheckAcc")
        .order_by("label", "accountNumber")
    )
    lots = (
        PurchasedStock.objects.filter(
            custody_account__customerNumber=customer.customer_number,
            custody_account__isDeleted=False,
            remaining_quantity__gt=0,
        )
        .select_related("stock", "custody_account", "custody_account__refCheckAcc")
        .order_by("custody_account__label", "stock__name", "-purchase_date")
    )
    return render(
        request,
        "stockMarket/holdings.html",
        {
            "customer": customer,
            "custody_accounts": custody_accounts,
            "lots": lots,
        },
    )
