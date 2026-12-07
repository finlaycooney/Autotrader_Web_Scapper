"""PistonHeads classifieds (www.pistonheads.com/buy).

Checked on 2026-11-29 (from the cloud, through a text-only web reader, not a real browser):
- robots.txt allows /buy/search and /buy/listing/... for all crawlers. It disallows /search, /classifieds/search,
  /api/ (except /api/graphql) and any URL with ?seed=, ?token= or ?Category=. The tracker checks each URL anyway.
- Listing links look like https://www.pistonheads.com/buy/listing/18930262.
- Search results: /buy/search?make-id=14 is Aston Martin. Each card's text runs: price, title, year, body,
  mileage, gearbox, fuel, "Trade seller" or "Private", town.
- Model filters are model-id=: DB9 Coupe is 218 ("27 Aston Martin DB9 Coupe cars found") and DB9 Volante is
  1162 (from "Search 12 cars" on /buy/aston-martin/db9-volante). Set `model_id` on a search, or use a model
  name from MODEL_IDS. Without one the tracker reads every Aston Martin page and keeps the DB9s.
- Results show 16 cars then "View more". Fin's live probe on 2026-11-29 read page 1 fine (19 cars, 46 pages
  for all Aston Martins); robots.txt allows ?page=2.
- Fin's live probe on 2026-11-30 (DB9 Coupe and Volante pages) showed:
  - The heading says "27 Aston Martin DB9 Coupe cars found". Pages hold 16 cars.
  - 3 featured cards sit at the top of each page. They were the same model as the search (DB9s) and are
    repeated further down the page, so they're kept, once each. (An earlier version dropped them.)
  - The page embeds its data as JSON (<script id="__NEXT_DATA__">, props.pageProps.__APOLLO_STATE__), with
    one "Advert:<id>" object per car (headline, price, year, specificationData.mileage, modelAnalyticsName,
    isFeatured, isPriceOnApplication) and one "Seller:<id>" object (name, location, sellerType). The page's
    own list of advert ids is pageDna.product.ids. The tracker reads cars from that JSON and falls back to
    the card text when it's missing. One coupe card was missed by the card text and is in the JSON.
- Alpina is make-id=2904 (14 cars on 2026-12-04): B3 is model-id=3287 (6-7 cars), D3 is 2908 (3 cars). BMW is
  make-id=17 (about 17,000 cars, so a BMW search needs a model filter or a pasted URL).
- Audi is make-id=15. The S4 is model-id=230 ("Search 104 cars" on /buy/audi/s4, 2026-12-06), every generation and
  both bodies; with fuel-type=PTL, 57 cars (mostly B9s from 2017 on), so the car rules keep the B8/B8.5s.
- Mazda is make-id=34 (about 3,100 cars). PistonHeads splits the MX-5 by generation: "MX-5 Mk3" (the NC) is
  model-id=415 (/buy/mazda/mx-5-mk3, "Search 101 cars" on 2026-12-06), soft top and Roadster Coupe together.
  "MX-5 Mk2" (the NB) is model-id=1273 (/buy/mazda/mx-5-mk2, 14 cars on 2026-12-06). The RX-8 is model-id=419
  (/buy/mazda/rx-8, 6 cars on 2026-12-06).
"""
from __future__ import annotations

import json
import logging
import re
from urllib.parse import parse_qsl, urlencode, urlparse

from bs4 import BeautifulSoup, Tag

import auto_trader as at

from .base import CarRecord
from .generic import CardSite

log = logging.getLogger("tracker")

# From the "Search N cars" links on the site's make and model pages (/buy/bmw, /buy/alpina/b3, ...), 2026-12-04.
# PistonHeads files Alpinas as their own make, not under BMW.
MAKE_IDS = {"aston martin": 14, "audi": 15, "bmw": 17, "mazda": 34, "alpina": 2904}
# PistonHeads splits some models by body style. Keys are lower-case model names a search can use as `model_id`.
# BMW has no 335 model: the F30 is "3 Series F30 [12-19]", model-id=1706, and fuel-type=PTL narrows it to petrol.
MODEL_IDS = {"db9 coupe": 218, "db9 volante": 1162, "alpina b3": 3287, "alpina d3": 2908,
             "audi s4": 230,  # every S4 generation, saloon and Avant together (no separate Avant model), 2026-12-06
             "mazda mx-5 mk3": 415,  # the NC, soft top and Roadster Coupe together, 2026-12-06
             "mazda mx-5 mk2": 1273,  # the NB, 2026-12-06
             "mazda rx-8": 419}

SELLER_RE = re.compile(r"\b(Trade seller|Private(?: seller)?)\b", re.I)
PHONE_RE = re.compile(r"^\+?[\d\s]{9,}$")


class PistonHeads(CardSite):
    name = "pistonheads"
    default_base_url = "https://www.pistonheads.com"
    listing_re = re.compile(r"pistonheads\.com/+buy/listing/(\d+)")
    search_path = "/buy/search"
    page_param = "page"

    def build_search(self, search: dict):
        query = []
        make = (search.get("make") or "").lower()
        if search.get("make_id"):
            query.append(("make-id", str(search["make_id"])))
        elif make in MAKE_IDS:
            query.append(("make-id", str(MAKE_IDS[make])))
        elif make:
            raise ValueError(
                f"pistonheads: no make-id known for '{search['make']}'. Search on the site and paste the URL as `url`."
            )
        model_id = search.get("model_id")
        if isinstance(model_id, str) and not model_id.isdigit():
            try:
                model_id = MODEL_IDS[model_id.lower()]
            except KeyError:
                raise ValueError(f"pistonheads: unknown model_id '{model_id}'. Known: {', '.join(MODEL_IDS)}") from None
        if model_id:
            query.append(("model-id", str(model_id)))
        query += [(k, str(v)) for k, v in (search.get("extra_params") or {}).items()]
        return self.search_path, query

    page_size = 16

    def parse_results(self, html: str, url: str, base_url: str):
        soup = BeautifulSoup(html, "html.parser")
        records = self.records_from_next_data(soup, base_url)
        if not records:
            return super().parse_results(html, url, base_url)
        if all(r.price_gbp is None for r in records) and not any(r.raw.get("price_on_application") for r in records):
            raise at.SelectorError(
                f"{self.name}: found {len(records)} cars in the page data on {url} but no prices on any of them. "
                f"The data layout has probably changed: check tracker/sites/{self.name}.py."
            )
        return records, self.total_pages(soup, soup.get_text(" ", strip=True), url)

    def records_from_next_data(self, soup: BeautifulSoup, base_url: str) -> list[CarRecord]:
        """Cars from the page's embedded JSON, in page order, each once. Empty if the JSON isn't there."""
        tag = soup.find("script", id="__NEXT_DATA__")
        if not tag or not tag.string:
            return []
        try:
            props = json.loads(tag.string)["props"]["pageProps"]
            state = props["__APOLLO_STATE__"]
        except (ValueError, KeyError, TypeError):
            log.warning("%s: couldn't read the page data; reading the cards' text instead.", self.name)
            return []
        adverts = {k.split(":", 1)[1]: v for k, v in state.items() if k.startswith("Advert:") and isinstance(v, dict)}
        ids = ((props.get("pageDna") or {}).get("product") or {}).get("ids") or list(adverts)
        records, seen = [], set()
        for lid in map(str, ids):
            if lid in seen or lid not in adverts:
                continue
            seen.add(lid)
            records.append(self.record_from_advert(lid, adverts[lid], state, base_url))
        return records

    def record_from_advert(self, lid: str, ad: dict, state: dict, base_url: str) -> CarRecord:
        spec = ad.get("specificationData") or {}
        seller = ad.get("seller") or {}
        if "__ref" in seller:  # page data keeps sellers apart; the API puts them inline
            seller = state.get(seller["__ref"], {}) or {}
        poa = bool(ad.get("isPriceOnApplication") or ad.get("isPriceOnAuction"))
        price = ad.get("price") if isinstance(ad.get("price"), (int, float)) and not poa else None
        miles = spec.get("mileage")
        rec = CarRecord(
            site=self.name, site_listing_id=lid, url=f"{base_url.rstrip('/')}/buy/listing/{lid}",
            title=(ad.get("headline") or "").strip() or None,
            make=ad.get("makeAnalyticsName") or None, model=ad.get("modelAnalyticsName") or None,
            year=ad.get("year") if isinstance(ad.get("year"), int) else None,
            price_gbp=int(price) if price else None,
            mileage=int(miles) if isinstance(miles, (int, float)) else None,
            fuel=spec.get("fuelType") or None, colour=spec.get("colour") or None,
            seller_name=seller.get("name") or None,
            seller_location=re.sub(r",\s*United Kingdom$", "", seller.get("location") or "") or None,
        )
        kind = (seller.get("sellerType") or "").lower()
        if kind:
            rec.seller_type = "Dealer" if kind == "trade" else "Private" if kind == "private" else seller["sellerType"]
        if ad.get("isFeatured"):
            rec.raw["featured"] = True
        if spec.get("bodyType"):
            rec.raw["body"] = spec["bodyType"]
        if spec.get("transmissionType"):
            rec.raw["gearbox"] = spec["transmissionType"]
        cc = spec.get("engineSize")
        if isinstance(cc, (int, float)) and cc > 0:
            rec.raw["engine_cc"] = int(cc)
        # Some headlines are just "BMW 3 Series", so the variant line carries the spec: "3.0 Petrol Saloon Auto".
        spec_line = " ".join(str(x) for x in [f"{cc / 1000:.1f}" if rec.raw.get("engine_cc") else None,
                                              spec.get("fuelType"), spec.get("bodyType"), spec.get("transmissionType")] if x)
        if poa:
            rec.raw["price_on_application"] = True
        rec.subtitle = " · ".join(x for x in ["Price on application" if poa else None, spec_line] if x) or None
        return rec

    # Advert pages are server-rendered with the advert's data in an escaped JSON stream, e.g.
    # \"priceProps\":{\"price\":0,\"isPriceOnApplication\":true,...}. Checked on Fin's Mac on 2026-12-07.
    # The page's first £ in the text is the menu's "Car finance under £30k", which was once stored as a £30 price for
    # every "Price on application" car, so the price comes from that data, and a POA car has no price.
    PRICE_PROPS_RE = re.compile(r'priceProps\\*"\s*:\s*\{([^{}]*)\}')

    def parse_listing(self, html: str, final_url: str):
        page = super().parse_listing(html, final_url)
        if not page.gone:
            m = self.PRICE_PROPS_RE.search(html)  # read from the raw page: parsing strips the scripts holding it
            if m:
                page.price_gbp = self.price_from_props(m.group(1))
        return page

    @staticmethod
    def price_from_props(props: str) -> int | None:
        props = props.replace('\\"', '"')
        if re.search(r'"isPriceOn(?:Application|Auction)"\s*:\s*true', props):
            return None
        price = re.search(r'"price"\s*:\s*(\d+(?:\.\d+)?)', props)
        return (int(float(price.group(1))) or None) if price else None

    # ------------------------------------------------------------------ "View more" (pages after the first)
    # PistonHeads ignores ?page= (a live run on 2026-12-04 got page 1 fifteen times). Its "View more" button asks
    # its GraphQL API for the next adverts instead: a GET to /api/graphql, which robots.txt allows (it disallows
    # the rest of /api/). The request is an Apollo persisted query: the URL carries the query's sha256, not its
    # text. Captured from the site on Fin's Mac on 2026-12-04; it works without cookies or a token.
    api_path = "/api/graphql"
    api_hash = "5a85fe24f56372a464d78720750b4e6ac7646d47819b2147509ea7dbcdb7b67b"
    api_headers = {
        "Accept": "application/graphql-response+json,application/json;q=0.9",
        "Content-Type": "application/json",
        "apollographql-client-name": "pistonheads-web",
        "apollographql-client-version": "1.0.0",
    }
    # Search-URL parameters and the API variables they become. Only these were seen on the site; a search URL with
    # any other parameter reads its first page only, rather than guess.
    URL_TO_API = {"make-id": "makeIds", "model-id": "modelIds", "fuel-type": "fuelTypeCodes"}

    def api_variables(self, search: dict, base_url: str) -> dict | None:
        query = parse_qsl(urlparse(self.search_url(search, 1, base_url)).query)
        variables: dict = {"categoryName": "used-cars", "distance": "2147483647"}
        for key, value in query:
            name = self.URL_TO_API.get(key)
            if name is None:
                log.warning("%s: '%s=' in the search URL has no known API equivalent, so only page 1 is read.",
                            self.name, key)
                return None
            variables.setdefault(name, []).append(value)
        return variables

    def api_page_url(self, search: dict, page: int, base_url: str) -> str | None:
        """The "View more" request for one page of results (page 2 and on), or None to load the page itself."""
        variables = self.api_variables(search, base_url)
        if variables is None:
            return None
        variables.update(limit=self.page_size, offset=(page - 1) * self.page_size, numberOfFeaturedAdverts=0)
        extensions = {"persistedQuery": {"version": 1, "sha256Hash": self.api_hash}}
        params = urlencode({"operationName": "SearchPage", "variables": json.dumps(variables, separators=(",", ":")),
                            "extensions": json.dumps(extensions, separators=(",", ":"))})
        return f"{base_url.rstrip('/')}{self.api_path}?{params}"

    def parse_api(self, data: dict, url: str, base_url: str) -> tuple[list[CarRecord], int | None]:
        errors = data.get("errors") or []
        if any("PersistedQueryNotFound" in json.dumps(e) or "PERSISTED_QUERY_NOT_FOUND" in json.dumps(e) for e in errors):
            raise at.SelectorError(
                f"{self.name}: the site no longer knows the saved \"View more\" query. Capture the request again "
                f"and update api_hash in tracker/sites/{self.name}.py."
            )
        page = ((data.get("data") or {}).get("searchPage")) if isinstance(data, dict) else None
        if not isinstance(page, dict) or not isinstance(page.get("adverts"), list):
            raise at.SelectorError(f"{self.name}: unexpected answer from {url}: {json.dumps(data)[:300]}")
        records = [self.record_from_advert(str(ad["id"]), ad, {}, base_url) for ad in page["adverts"]
                   if isinstance(ad, dict) and ad.get("id")]
        total = page.get("total")
        pages = max(1, -(-int(total) // self.page_size)) if isinstance(total, int) else None
        return records, pages

    def refine(self, rec: CarRecord, card: Tag, text: str) -> None:
        chunks = [c.strip() for c in text.split("|") if c.strip()]
        if any(c.lower() == "sponsored" for c in chunks):
            rec.raw["sponsored"] = True
        m = SELLER_RE.search(text)
        if m:
            rec.seller_type = "Dealer" if m.group(1).lower().startswith("trade") else "Private"
            # the town is the next chunk after the seller type that isn't a phone number or a button
            idx = next((i for i, c in enumerate(chunks) if SELLER_RE.fullmatch(c)), None)
            if idx is not None:
                for c in chunks[idx + 1: idx + 3]:
                    if not PHONE_RE.match(c) and c.lower() not in ("request info", "call", "message"):
                        rec.seller_location = c
                        break

    def total_pages(self, soup, text: str, page_url: str):
        """'You've viewed 16 of 732 results' or '27 ... cars found' -> pages of 16. Falls back to ?page= links."""
        page = int(dict(parse_qsl(urlparse(page_url).query)).get("page", "1") or 1)
        h1 = soup.find("h1")
        found = FOUND_RE.search(h1.get_text(" ", strip=True)) if h1 else None
        if found and not (page == 1 and VIEWED_RE.search(text)):
            # the heading's count is the whole search, so it gives the same answer on every page
            return max(1, -(-int(found.group(1).replace(",", "")) // self.page_size))
        m = VIEWED_RE.search(text)
        if m and page == 1:
            # Only page 1's count is used: later pages repeat "viewed 16 of N", which would look like
            # fewer cars a page and inflate the page count (a live run went to "page 5/100").
            shown, total = int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))
            if shown:
                return max(1, -(-total // shown))
        if m:
            return None  # keep the total worked out on page 1
        return super().total_pages(soup, text, page_url)


FOUND_RE = re.compile(r"^([\d,]+)\b.*\bcars?\s+found\b", re.I)
VIEWED_RE = re.compile(r"viewed\s+([\d,]+)\s+of\s+([\d,]+)\s+results", re.I)
