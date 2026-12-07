"""What every site adapter provides, and the common record they all produce."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Protocol

# No car the tracker follows sells for less than this. A smaller figure is a misread (a "£30k" in a site's menu) or an
# opening auction bid, so it's never stored as a price and never reaches the price model or the deal score.
MIN_PRICE_GBP = 500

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
    # Most pages in any 24 hours across all runs (0: no daily limit). Lets the tracker run often, each run taking
    # what's left of the day's allowance, so the total a site sees stays what you chose.
    daily_page_loads: int = 0
    max_retries: int = 3
    allow_details: bool = True
    # Read robots.txt in the tracker's browser when plain HTTP gets a bot checkpoint instead (Cazoo). Set by the
    # site's adapter; see tracker/robots.py.
    robots_in_browser: bool = False
    # Run at most this many of the site's searches per `python -m tracker run`, taking them in turn day by day
    # (0 = all). For sites that bot-check after a page or two (CarGurus). Searches named with --search always run.
    searches_per_run: int = 0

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


VEHICLE_TYPES = {"car", "vehicle", "motorvehicle", "product"}


def jsonld_vehicle(html: str) -> dict:
    """CarRecord fields from a page's schema.org JSON-LD (Car / Vehicle / Product), if it has any.

    Many car sites embed this for search engines. It's a cheap, layout-proof source of title, price,
    mileage and year that any adapter can use.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except ValueError:
            continue
        for item in _walk(data):
            types = item.get("@type")
            types = {t.lower() for t in (types if isinstance(types, list) else [types]) if isinstance(t, str)}
            if not types & VEHICLE_TYPES:
                continue
            out = _vehicle_fields(item)
            if out.get("price_gbp") or out.get("mileage") or out.get("year"):
                return out
    return {}


def _walk(data):
    if isinstance(data, list):
        for d in data:
            yield from _walk(d)
    elif isinstance(data, dict):
        yield data
        for key in ("@graph", "itemOffered", "mainEntity"):
            if key in data:
                yield from _walk(data[key])


def _num(v) -> int | None:
    if isinstance(v, dict):
        v = v.get("value")
    if v is None:
        return None
    m = re.search(r"\d[\d,]*(?:\.\d+)?", str(v))
    return int(float(m.group(0).replace(",", ""))) if m else None


def _name(v) -> str | None:
    if isinstance(v, dict):
        v = v.get("name")
    return str(v).strip() or None if v else None


def _vehicle_fields(item: dict) -> dict:
    out: dict = {}
    if _name(item.get("name")):
        out["title"] = _name(item["name"])
    if _name(item.get("brand")) or _name(item.get("manufacturer")):
        out["make"] = _name(item.get("brand")) or _name(item.get("manufacturer"))
    if _name(item.get("model")):
        out["model"] = _name(item["model"])
    year = _num(item.get("vehicleModelDate") or item.get("productionDate") or item.get("modelDate"))
    if year and 1900 < year < 2100:
        out["year"] = year
    miles = item.get("mileageFromOdometer")
    if miles is not None:
        unit = (miles.get("unitCode") or miles.get("unitText") or "") if isinstance(miles, dict) else ""
        n = _num(miles)
        if n is not None:
            out["mileage"] = round(n / 1.609344) if str(unit).upper() in ("KMT", "KM") else n
    if _name(item.get("fuelType")):
        out["fuel"] = _name(item["fuelType"])
    if _name(item.get("color")):
        out["colour"] = _name(item["color"])
    if item.get("vehicleIdentificationNumber"):
        out["vin"] = str(item["vehicleIdentificationNumber"])
    offers = item.get("offers")
    offers = offers[0] if isinstance(offers, list) and offers else offers
    if isinstance(offers, dict):
        currency = (offers.get("priceCurrency") or "GBP").upper()
        price = _num(offers.get("price") or offers.get("lowPrice"))
        if price and currency == "GBP":
            out["price_gbp"] = price
        if _name(offers.get("seller")):
            out["seller_name"] = _name(offers["seller"])
    return out


def jsonld_list_items(html: str) -> dict[str, dict]:
    """{advert url: CarRecord fields} for every car in a results page's schema.org ItemList.

    AA Cars, Cazoo and Classic Trader all list the cars on a results page this way, with name, price, year and
    mileage. Reading it is more robust than the card markup. URLs are returned without query string or #.
    """
    from bs4 import BeautifulSoup

    out: dict[str, dict] = {}
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except ValueError:
            continue
        for node in _walk_lists(data):
            for el in node.get("itemListElement") or []:
                item = el.get("item") if isinstance(el, dict) else None
                if not isinstance(item, dict) or not item.get("url"):
                    continue
                url = str(item["url"]).split("#")[0].split("?")[0]
                out[url] = _vehicle_fields(item)
    return out


def _walk_lists(data):
    if isinstance(data, list):
        for d in data:
            yield from _walk_lists(d)
    elif isinstance(data, dict):
        if data.get("@type") == "ItemList":
            yield data
        for key in ("@graph", "mainEntity"):
            if key in data:
                yield from _walk_lists(data[key])
