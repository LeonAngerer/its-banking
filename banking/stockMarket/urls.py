from django.urls import path

from . import views

urlpatterns = [
    path("purchase/", views.purchase_stock, name="buy-stocks"),
    path("sell/", views.sell_stock, name="sell-stocks"),
    path("holdings/", views.holdings, name="stock-holdings"),
    path(
        "purchases/<uuid:trade_id>/confirmation/",
        views.purchase_confirmation,
        name="purchase-confirmation",
    ),
    path(
        "sales/<uuid:trade_id>/confirmation/",
        views.sale_confirmation,
        name="sale-confirmation",
    ),
]
