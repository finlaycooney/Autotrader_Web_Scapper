"""Site adapters. To add a site, write an adapter like autotrader.py and register it here."""
from __future__ import annotations

from .autotrader import Autotrader
from .base import CarRecord, ListingPage, SiteAdapter, SiteRules

ADAPTERS: dict[str, SiteAdapter] = {
    "autotrader": Autotrader(),
}


def get_adapter(name: str) -> SiteAdapter:
    try:
        return ADAPTERS[name]
    except KeyError:
        raise KeyError(f"No adapter for site '{name}'. Known sites: {', '.join(ADAPTERS)}") from None


__all__ = ["ADAPTERS", "CarRecord", "ListingPage", "SiteAdapter", "SiteRules", "get_adapter"]
