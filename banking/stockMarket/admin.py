from django.contrib import admin

from stockMarket.models import Stock


@admin.register(Stock)
class StockAdmin(admin.ModelAdmin):
    list_display = ("name", "isin", "price", "quantity", "quoteTimestamp")
    list_editable = ("price", "quantity")
    search_fields = ("name", "isin")
