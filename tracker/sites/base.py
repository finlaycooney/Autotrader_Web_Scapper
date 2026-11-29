"""What every site adapter provides, and the common record they all produce."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Protocol

TERMS_ALLOWED = "allowed"
TERMS_STATUSES = ("allowed", "unchecked", "not allowed")


@dataclass
class CarRecord:
    """One car as seen on one site at one moment. Any field a site doesn't show stays None."""

    site: str
    site_listing_id: str
    url: str | None = None
    title: str | None = None
    subtitle: str | None = None
    make: str | None = None
    model: str | None = None
    year: int | None = None
    price_gbp: int | None = None
    mileage: int | None = None
    fuel: str | None = None
    colour: str | None = None
    reg: str | None = None
    vin: str | None = None
    full_service_history: str | None = None
    write_off_category: str | None = None
    previous_owners: int | None = None
    seller_type: str | None = None
    seller_name: str | None = None
    seller_location: str | None = None
    distance_miles: float | None = None
    raw: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class ListingPage:
    """What a site's listing (details) page tells us."""

    gone: bool = False  # the advert has been removed or sold
    price_gbp: int | None = None
    fields: dict = field(default_factory=dict)  # extra CarRecord fields found on the page


@dataclass
class SiteRules:
    """Per-site politeness settings and terms status. Set in tracker.toml under [sites.<name>]."""

    base_url: str
    terms: str = "unchecked"  # "allowed", "unchecked" or "not allowed"
    delay: float = 6.0
    jitter: float = 4.0
    max_page_loads: int = 300
    max_retries: int = 3
    allow_details: bool = True

    @property
    def terms_ok(self) -> bool:
        return self.terms == TERMS_ALLOWED


class SiteAdapter(Protocol):
    name: str
    default_base_url: str

    def search_url(self, search: dict, page: int, base_url: str) -> str:
        """URL for one page of a saved search."""

    def parse_results(self, html: str, url: str, base_url: str) -> tuple[list[CarRecord], int | None]:
        """Cars on a results page, plus the total number of pages if shown."""

    def parse_listing(self, html: str, final_url: str) -> ListingPage:
        """Read a single listing page."""

    def listing_id_from_url(self, url: str) -> str | None:
        """The site's own listing ID from a listing URL."""


def normalise_reg(reg: str | None) -> str | None:
    if not reg:
        return None
    r = re.sub(r"[^A-Za-z0-9]", "", reg).upper()
    return r or None
