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

    @staticmethod
    def tradable_stocks():
        return Stock.objects.filter(quantity__gt=0).order_by("name", "isin")

    @staticmethod
    def trade_date(moment: datetime | None = None):
        """Calendar day used by the 'one BUY per customer and ISIN' rule."""

        return (moment or timezone.now()).astimezone(VIENNA).date()
