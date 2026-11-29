"""PistonHeads classifieds (www.pistonheads.com/buy).

Checked on 2026-11-29 (from the cloud, through a text-only web reader, not a real browser):
- robots.txt allows /buy/search and /buy/listing/... for all crawlers. It disallows /search, /classifieds/search,
  /api/ (except /api/graphql) and any URL with ?seed=, ?token= or ?Category=. The tracker checks each URL anyway.
- Listing links look like https://www.pistonheads.com/buy/listing/18930262.
- Search results: /buy/search?make-id=14 is Aston Martin. Each card's text runs: price, title, year, body,
  mileage, gearbox, fuel, "Trade seller" or "Private", town.
- The DB9 model filter's URL parameter couldn't be seen. Tick DB9 Coupe and DB9 Volante on the site, copy the
  address bar into the search's `url`. Without it the tracker reads the Aston Martin results and keeps the DB9s.
- Results show 16 cars then "View more". Whether ?page=2 works is unverified; run `python -m tracker probe pistonheads`.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlparse

from bs4 import Tag

from .base import CarRecord
from .generic import CardSite

MAKE_IDS = {"aston martin": 14}  # from the site's own make filter; add others as you find them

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
        if search.get("model_id"):
            query.append(("model-id", str(search["model_id"])))
        query += [(k, str(v)) for k, v in (search.get("extra_params") or {}).items()]
        return self.search_path, query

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
        m = VIEWED_RE.search(text)
        if m:
            shown, total = int(m.group(1).replace(",", "")), int(m.group(2).replace(",", ""))
            if shown:
                page = int(dict(parse_qsl(urlparse(page_url).query)).get("page", "1") or 1)
                per_page = max(1, shown // page) if page > 1 else shown
                return max(1, -(-total // per_page))
        return super().total_pages(soup, text, page_url)


VIEWED_RE = re.compile(r"viewed\s+([\d,]+)\s+of\s+([\d,]+)\s+results", re.I)
