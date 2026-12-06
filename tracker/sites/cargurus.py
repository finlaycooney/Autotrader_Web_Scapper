"""CarGurus UK (www.cargurus.co.uk): a big dealer marketplace (CarGurus also owns PistonHeads).

Fin checked CarGurus's terms on 2026-12-06 (allowed, as long as robots.txt is obeyed). robots.txt, `User-agent: *`,
read on 2026-12-06:
- `Disallow: /details`: every advert page. Adverts are never opened; the results page has everything.
- `Disallow: /search?`, `/Cars/inventorylisting/`, `/Cars/search`, `/Cars/api/`, `/Cars/detailListingJson.action`.
- `Disallow: /Cars/l-*?*page=` (and the same for t-, m-, cl-, spt- pages): page 2 onwards of every list page.
So a search reads page 1 of one list page, e.g. /Cars/l-Used-Aston-Martin-DB9-d2870: 24 cars at most, and a run is
never counted as complete when the page says there are more.

Bot checks: plain HTTP gets a Fastly "Verification Required" page even for robots.txt, so robots.txt is read in the
tracker's browser. In the browser, one results page loaded and every page after it got the same challenge (Fin's
Mac, 2026-12-06). The tracker stops on that page (it's in auto_trader.BLOCK_MARKERS) and never tries to get past it.
That's why [sites.cargurus] sets searches_per_run = 1: each run reads one CarGurus search, taking them in turn
day by day.

Pages are a Remix app. Every car on the page is in the JSON after `window.__remixContext = `, under
state.loaderData["routes/($intl).Cars.$seoPath"].search: totalListings, pageCount and `tiles`. Each tile has the
listing id, price, CarGurus's own valuation (imvPrice) and deal rating, mileage, year, trim, body, colour, gearbox,
days on market, VIN and the dealer's name and town.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlparse, urlunparse

from .base import CarRecord, ListingPage

ROUTE = "routes/($intl).Cars.$seoPath"
MARKER = "window.__remixContext"


def remix_search(html: str) -> dict | None:
    """The `search` object from a CarGurus list page's embedded Remix data, or None if the page has none."""
    i = html.find(MARKER)
    if i < 0:
        return None
    j = html.find("=", i)
    try:
        data, _ = json.JSONDecoder().raw_decode(html[j + 1:].lstrip())
    except ValueError:
        return None
    loader = (data.get("state") or {}).get("loaderData") or {}
    route = loader.get(ROUTE)
    if route is None:  # the route name may change; take whichever route has search results
        route = next((v for v in loader.values() if isinstance(v, dict) and isinstance(v.get("search"), dict)), None)
    search = (route or {}).get("search")
    return search if isinstance(search, dict) else None


def _int(v) -> int | None:
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return None


class CarGurus:
    name = "cargurus"
    default_base_url = "https://www.cargurus.co.uk"
    robots_in_browser = True
    listing_re = re.compile(r"cargurus\.co\.uk/(?:[^?#]*/)?details/(\d+)")

    def search_url(self, search: dict, page: int, base_url: str) -> str:
        """Page 1 of the search's list page, without a query string.

        Set `path` (e.g. "/Cars/l-Used-Aston-Martin-DB9-d2870") or paste the page as `url`. Any query string is
        dropped: page= is disallowed by robots.txt, and other parameters haven't been checked.
        """
        base = urlparse(base_url)
        if search.get("url"):
            path = urlparse(search["url"]).path
        elif search.get("path"):
            path = "/" + search["path"].lstrip("/")
        else:
            raise ValueError(f"CarGurus search '{search.get('name')}' needs a path, e.g. /Cars/l-Used-Aston-Martin-DB9-d2870")
        return urlunparse((base.scheme, base.netloc, path, "", "", ""))

    def listing_id_from_url(self, url: str) -> str | None:
        m = self.listing_re.search(url or "")
        return m.group(1) if m else None

    def page_kind(self, url: str) -> str | None:
        if self.listing_id_from_url(url):
            return "listing"
        return "search" if urlparse(url).path.startswith("/Cars/") else None

    def parse_results(self, html: str, url: str, base_url: str) -> tuple[list[CarRecord], int | None]:
        import auto_trader as at

        search = remix_search(html)
        if search is None:
            raise at.SelectorError(
                f"cargurus: no embedded search data ({MARKER}) on {url}. The page layout has probably changed: "
                f"check tracker/sites/cargurus.py."
            )
        records = [self.tile_record(t, base_url) for t in search.get("tiles") or []]
        records = [r for r in records if r is not None]
        if records and all(r.price_gbp is None for r in records):
            raise at.SelectorError(f"cargurus: found {len(records)} cars on {url} but no prices. Check tracker/sites/cargurus.py.")
        return records, 1  # later pages are disallowed by robots.txt

    def tile_record(self, tile: dict, base_url: str) -> CarRecord | None:
        if not str(tile.get("type", "")).startswith("LISTING"):
            return None  # adverts, banners and other non-car tiles
        d = tile.get("data") or {}
        lid = d.get("id")
        if lid is None:
            return None
        onto = d.get("ontologyDto") or {}
        price = d.get("priceDto") or {}
        seller = d.get("sellerDto") or {}
        miles = d.get("mileage") or {}
        mileage = _int(miles.get("value"))
        if mileage is not None and str(miles.get("unit", "")).upper().startswith("K"):
            mileage = round(mileage * 0.621371)
        seller_type = {"DEALER": "Dealer", "PRIVATE": "Private"}.get(str(seller.get("sellerType", "")).upper())
        colour = (d.get("exteriorColor") or {}).get("name")
        return CarRecord(
            site=self.name,
            site_listing_id=str(lid),
            url=f"{base_url.rstrip('/')}/details/{lid}",
            title=d.get("yearMakeModelTrim") or d.get("listingTitle"),
            make=onto.get("makeName"),
            model=onto.get("modelName"),
            year=_int(onto.get("carYear")),
            price_gbp=_int(price.get("current")),
            mileage=mileage,
            fuel=_fuel(d.get("engineName")),
            colour=colour if colour and colour.lower() != "unknown" else None,
            vin=d.get("vin") or None,
            seller_type=seller_type,
            seller_name=seller.get("serviceProviderName"),
            seller_location=seller.get("city"),
            distance_miles=None,  # CarGurus's distance is from its own default location, not Fin's
            raw={
                "model_id": onto.get("modelId"),
                "trim": onto.get("trimName"),
                "body": onto.get("bodyTypeName"),
                "transmission": d.get("transmission"),
                "engine": d.get("engineName"),
                "days_on_market": d.get("daysOnMarket"),
                "deal_rating": d.get("dealRating"),
                "cargurus_valuation": _int(d.get("imvPrice") or price.get("expected")),
                "postcode": seller.get("postalCode"),
                "inclusion": d.get("inclusionType"),
            },
        )

    def keep(self, rec: CarRecord, search: dict) -> bool:
        """With model_id set (e.g. "d2870" for the DB9), keep only that model's cars; the car rules do the rest."""
        want = search.get("model_id")
        return not want or rec.raw.get("model_id") == want

    def partial_results(self, html: str, records: list[CarRecord]) -> bool:
        """True when the site has more cars than this one page shows (page 2 is off limits)."""
        search = remix_search(html) or {}
        total = _int(search.get("totalListings"))
        shown = sum(1 for t in search.get("tiles") or [] if str(t.get("type", "")).startswith("LISTING"))
        return total is None or total > shown

    def total_on_site(self, html: str) -> int | None:
        return _int((remix_search(html) or {}).get("totalListings"))

    def parse_listing(self, html: str, final_url: str) -> ListingPage:
        """Advert pages are disallowed by robots.txt, so this is only used for pages Fin opens by hand."""
        return ListingPage(gone=False)


def _fuel(engine: str | None) -> str | None:
    if not engine:
        return None
    for word in ("Petrol", "Diesel", "Hybrid", "Electric"):
        if word.lower() in engine.lower():
            return word
    return None
