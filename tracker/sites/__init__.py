"""Site adapters. To add a site, write an adapter (see generic.py and pistonheads.py) and register it here."""
from __future__ import annotations

from urllib.parse import urlparse

from .autotrader import Autotrader
from .base import CarRecord, ListingPage, SiteAdapter, SiteRules
from .carandclassic import CarAndClassic
from .cargurus import CarGurus
from .cazoo import Cazoo
from .classictrader import ClassicTrader
from .collectingcars import CollectingCars
from .dealers import ChilternAston, JustAstons, McGurk, NicholasMee
from .parkers import Parkers
from .pistonheads import PistonHeads
from .theaa import TheAA

ADAPTERS: dict[str, SiteAdapter] = {
    "autotrader": Autotrader(),
    "pistonheads": PistonHeads(),
    "collectingcars": CollectingCars(),
    "carandclassic": CarAndClassic(),
    "parkers": Parkers(),
    "nicholasmee": NicholasMee(),
    "mcgurk": McGurk(),
    "chilternaston": ChilternAston(),
    "justastons": JustAstons(),
    "theaa": TheAA(),
    "classictrader": ClassicTrader(),
    "cazoo": Cazoo(),
    "cargurus": CarGurus(),
}


def get_adapter(name: str) -> SiteAdapter:
    try:
        return ADAPTERS[name]
    except KeyError:
        raise KeyError(f"No adapter for site '{name}'. Known sites: {', '.join(ADAPTERS)}") from None


def _hosts(adapter: SiteAdapter) -> tuple[str, ...]:
    hosts = getattr(adapter, "hosts", None)
    if hosts:
        return tuple(hosts)
    return (urlparse(adapter.default_base_url).hostname or "",)


def adapter_for_url(url: str) -> tuple[str, SiteAdapter] | None:
    """Which site a page URL belongs to, by host name (www. and subdomains included)."""
    host = (urlparse(url).hostname or "").lower()
    for name, adapter in ADAPTERS.items():
        for h in _hosts(adapter):
            h = h.lower().removeprefix("www.")
            if h and (host == h or host.endswith("." + h)):
                return name, adapter
    return None


def page_kind(adapter: SiteAdapter, url: str) -> str | None:
    """'listing' for a single advert, 'search' for a results page, None for anything else.

    Adapters can define page_kind(url) themselves. Otherwise a URL with a listing ID is a listing and
    everything else on the site is treated as a possible results page (parse_results finds no cars on
    pages that aren't).
    """
    custom = getattr(adapter, "page_kind", None)
    if callable(custom):
        return custom(url)
    return "listing" if adapter.listing_id_from_url(url) else "search"


__all__ = ["ADAPTERS", "CarRecord", "ListingPage", "SiteAdapter", "SiteRules", "adapter_for_url", "get_adapter",
           "page_kind"]
