"""Site adapters. To add a site, write an adapter (see generic.py and pistonheads.py) and register it here."""
from __future__ import annotations

from .autotrader import Autotrader
from .base import CarRecord, ListingPage, SiteAdapter, SiteRules
from .carandclassic import CarAndClassic
from .collectingcars import CollectingCars
from .dealers import ChilternAston, JustAstons, McGurk, NicholasMee
from .parkers import Parkers
from .pistonheads import PistonHeads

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
}


def get_adapter(name: str) -> SiteAdapter:
    try:
        return ADAPTERS[name]
    except KeyError:
        raise KeyError(f"No adapter for site '{name}'. Known sites: {', '.join(ADAPTERS)}") from None


__all__ = ["ADAPTERS", "CarRecord", "ListingPage", "SiteAdapter", "SiteRules", "get_adapter"]
