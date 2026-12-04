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
- Alpina is make-id=2904 (14 cars on 2026-12-04): B3 is model-id=3287 (6-7 cars), D3 is 2908 (3 cars). BMW is
  make-id=17 (about 17,000 cars, so a BMW search needs a model filter or a pasted URL).
- Sponsored cards can be any model, so they're left out of model-filtered searches. The same car also
  appears as a normal card in its own model's search.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlparse

from bs4 import Tag

from .base import CarRecord
from .generic import CardSite

# From the "Search N cars" links on the site's make and model pages (/buy/bmw, /buy/alpina/b3, ...), 2026-12-04.
# PistonHeads files Alpinas as their own make, not under BMW.
MAKE_IDS = {"aston martin": 14, "bmw": 17, "alpina": 2904}
# PistonHeads splits some models by body style. Keys are lower-case model names a search can use as `model_id`.
# The BMW 335's model-id isn't linked from any page a text reader could see (listings head it "BMW 335", but
# /buy/bmw/335 just shows every BMW), so that search takes a pasted `url` instead.
MODEL_IDS = {"db9 coupe": 218, "db9 volante": 1162, "alpina b3": 3287, "alpina d3": 2908}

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

    def keep(self, rec: CarRecord, search: dict) -> bool:
        if rec.raw.get("sponsored") and (search.get("model_id") or search.get("url")):
            return False
        return super().keep(rec, search)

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
        """'You've viewed 16 of 732 results' -> 46 pages. Falls back to any ?page= links."""
        page = int(dict(parse_qsl(urlparse(page_url).query)).get("page", "1") or 1)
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


VIEWED_RE = re.compile(r"viewed\s+([\d,]+)\s+of\s+([\d,]+)\s+results", re.I)
