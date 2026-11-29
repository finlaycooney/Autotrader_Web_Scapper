"""Autotrader UK adapter. Parsing comes from auto_trader.py, so selector fixes there apply here too."""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

import auto_trader as at

from .base import CarRecord, ListingPage, jsonld_vehicle

# Saved-search keys that map straight onto Autotrader query parameters.
# Only postcode, make, fuel-type and year-from/to are used by the original scraper. The others are
# Autotrader's usual names but have not been checked against the live site: if one doesn't filter,
# copy the search URL from your browser into the search's `url` instead.
PARAM_NAMES = {
    "postcode": "postcode",
    "make": "make",
    "model": "model",
    "fuel": "fuel-type",
    "year_from": "year-from",
    "year_to": "year-to",
    "price_from": "price-from",
    "price_to": "price-to",
    "max_mileage": "maximum-mileage",
    "radius": "radius",
    "transmission": "transmission",
    "body_type": "body-type",
}

# Listing-page specs, only read next to their label so a stray "within 50 miles" isn't taken as mileage.
LISTING_MILEAGE_RE = re.compile(r"\bmileage[\s:|]*(\d{1,3}(?:,\d{3})+|\d+)\s*miles\b", re.I)
LISTING_YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-4]\d)\s*\(\s*\d{2}\s*reg\s*\)", re.I)

GONE_MARKERS = [
    "no longer available",
    "this advert has been removed",
    "advert is no longer",
    "this car has been sold",
    "vehicle has been sold",
    "page not found",
]


class Autotrader:
    name = "autotrader"
    default_base_url = at.BASE_URL
    hosts = ("autotrader.co.uk",)

    def page_kind(self, url: str) -> str | None:
        """For browser capture: which of the user's open pages hold cars."""
        path = urlparse(url).path
        if "/car-details/" in path:
            return "listing"
        if path.startswith(at.SEARCH_PATH):
            return "search"
        return None

    def search_url(self, search: dict, page: int, base_url: str) -> str:
        if search.get("url"):
            # A search URL copied from the browser: keep its filters, set the page.
            parts = urlparse(search["url"])
            query = [(k, v) for k, v in parse_qsl(parts.query) if k != "page"]
            if page > 1:
                query.append(("page", str(page)))
            base = urlparse(base_url)
            return urlunparse((base.scheme, base.netloc, parts.path, "", urlencode(query), ""))
        params = {}
        for key, param in PARAM_NAMES.items():
            value = search.get(key)
            if value not in (None, ""):
                params[param] = value
        params.update(search.get("extra_params", {}))
        if page > 1:
            params["page"] = page
        return f"{urljoin(base_url, at.SEARCH_PATH)}?{urlencode(params)}"

    def parse_results(self, html: str, url: str, base_url: str) -> tuple[list[CarRecord], int | None]:
        listings, total = at.parse_results_page(html, url, base_url)
        records = [self._record(l) for l in listings if l.listing_id]
        return records, total

    def parse_listing(self, html: str, final_url: str) -> ListingPage:
        structured = jsonld_vehicle(html)
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        text = soup.get_text(" | ", strip=True)
        lowered = text.lower()
        moved_away = final_url and "/car-details/" not in final_url
        if moved_away or any(m in lowered for m in GONE_MARKERS):
            return ListingPage(gone=True)
        price = None
        for m in at.PRICE_RE.finditer(text):
            if not at.MONTHLY_RE.match(text[m.end():]):
                price = at._to_int(m.group(1))
                break
        if price is None:
            price = structured.get("price_gbp")
        fields = at.parse_extras(text, is_details_page=True)
        # Title, year and mileage, so a car first seen on its own page (not in a search) is described.
        title = structured.get("title") or at._text(soup.select_one("h1"))
        if title:
            fields["title"] = title
            fields["make"], fields["model"] = split_title(title)
        for k in ("make", "model", "fuel", "colour", "vin", "seller_name"):
            if structured.get(k):
                fields[k] = structured[k]
        miles = LISTING_MILEAGE_RE.search(text)
        year = LISTING_YEAR_RE.search(text)
        if structured.get("mileage") is not None:
            fields["mileage"] = structured["mileage"]
        elif miles:
            fields["mileage"] = at._to_int(miles.group(1))
        if structured.get("year"):
            fields["year"] = structured["year"]
        elif year:
            fields["year"] = int(year.group(1))
        return ListingPage(gone=False, price_gbp=price, fields=fields)

    def listing_id_from_url(self, url: str) -> str | None:
        m = at.LISTING_ID_RE.search(url or "")
        return m.group(1) if m else None

    @staticmethod
    def _record(l: at.Listing) -> CarRecord:
        make, model = split_title(l.title)
        return CarRecord(
            site="autotrader",
            site_listing_id=l.listing_id,
            url=l.url,
            title=l.title,
            subtitle=l.subtitle,
            make=make,
            model=model,
            year=l.year,
            price_gbp=l.price_gbp,
            mileage=l.mileage,
            fuel=l.fuel_type,
            full_service_history=l.full_service_history,
            write_off_category=l.write_off_category,
            previous_owners=l.previous_owners,
            seller_type=l.seller_type,
            seller_location=l.seller_location,
            distance_miles=l.distance_miles,
        )


# Makes whose names have more than one word, so "Land Rover Defender" splits correctly.
MULTI_WORD_MAKES = ["Alfa Romeo", "Aston Martin", "Land Rover", "Mercedes-Benz", "Rolls-Royce", "Lynk & Co", "DS Automobiles"]


def split_title(title: str | None) -> tuple[str | None, str | None]:
    """'Volkswagen Golf' -> ('Volkswagen', 'Golf'). Autotrader titles start with the make."""
    if not title:
        return None, None
    t = " ".join(title.split())
    for make in MULTI_WORD_MAKES:
        if t.lower().startswith(make.lower() + " ") or t.lower() == make.lower():
            return make, t[len(make):].strip() or None
    head, _, rest = t.partition(" ")
    return head, rest or None
