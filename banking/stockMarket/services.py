from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from django.utils import timezone

from stockMarket.market_data import (
    MarketDataGateway,
    MarketQuote,
    get_market_data_gateway,
)
from stockMarket.models import Stock

VIENNA = ZoneInfo("Europe/Vienna")


class StockMarketService:
    """Stock-market reads and the per-day purchase boundary."""

    @staticmethod
    def get_quote(isin: str, gateway: MarketDataGateway | None = None) -> MarketQuote:
        return (gateway or get_market_data_gateway()).get_quote(isin)

    @classmethod
    def getQuote(cls, isin: str, gateway: MarketDataGateway | None = None) -> MarketQuote:
        """Diagram-aligned alias for ``get_quote``."""

        return cls.get_quote(isin, gateway=gateway)

    @staticmethod
    def findStock(isin: str):
        """Return a stock by ISIN or None (diagram-aligned helper)."""

        return Stock.objects.filter(isin=isin).first()

    @staticmethod
    def refreshPrice(stock: Stock, gateway: MarketDataGateway | None = None) -> MarketQuote:
        """Fetch a quote and update the stored stock price/timestamp."""

        quote = (gateway or get_market_data_gateway()).get_quote(stock.isin)
        if stock.price != quote.price or stock.quoteTimestamp != quote.quoted_at:
            stock.updatePrice(quote.price, quote.quoted_at)
            stock.save(update_fields=["price", "quoteTimestamp"])
        return quote

    @staticmethod
    def calculatePurchaseValue(price, quantity):
        from decimal import Decimal, ROUND_HALF_UP

        return (Decimal(str(price)) * int(quantity)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

    @staticmethod
    def tradable_stocks():
        return Stock.objects.filter(quantity__gt=0).order_by("name", "isin")

    @staticmethod
    def trade_date(moment: datetime | None = None):
        """Calendar day used by the 'one BUY per customer and ISIN' rule."""

        return (moment or timezone.now()).astimezone(VIENNA).date()
