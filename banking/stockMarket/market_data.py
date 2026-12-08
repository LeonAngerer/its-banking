"""Market-data boundary for stock quotes.

The domain depends on the ``MarketDataGateway`` port.  Today the default
adapter reads the ``Stock`` rows maintained in Django Admin; a real provider
adapter can be dropped in later by changing ``MARKET_DATA_ADAPTER`` in
settings (or the environment) without touching the purchase service.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from django.conf import settings
from django.utils import timezone
from django.utils.module_loading import import_string


class MarketDataError(Exception):
    """Raised when a market quote cannot be obtained or is not usable."""


@dataclass(frozen=True)
class MarketQuote:
    isin: str
    price: Decimal
    quoted_at: datetime
    currency: str = "EUR"


class MarketDataGateway(ABC):
    """Port implemented by every market-data adapter."""

    @abstractmethod
    def get_quote(self, isin: str) -> MarketQuote:
        raise NotImplementedError


class DatabaseMarketDataAdapter(MarketDataGateway):
    """Temporary adapter backed by the ``Stock`` rows edited in Django Admin."""

    def get_quote(self, isin: str) -> MarketQuote:
        from stockMarket.models import Stock

        stock = Stock.objects.filter(isin=isin).first()
        if stock is None:
            raise MarketDataError(f"No stock with ISIN {isin} is available.")
        if not stock.price.is_finite() or stock.price <= 0:
            raise MarketDataError(f"No valid quote is available for {isin}.")
        return MarketQuote(
            isin=stock.isin,
            price=stock.price,
            quoted_at=stock.quoteTimestamp or timezone.now(),
        )


def get_market_data_gateway() -> MarketDataGateway:
    """Build the configured adapter.

    ``MARKET_DATA_ADAPTER`` is a dotted path so a real API adapter can be
    selected without changing service code.
    """

    adapter_path = getattr(
        settings,
        "MARKET_DATA_ADAPTER",
        "stockMarket.market_data.DatabaseMarketDataAdapter",
    )
    adapter_class = import_string(adapter_path)
    return adapter_class()
