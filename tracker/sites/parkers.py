"""Parkers used cars for sale (www.parkers.co.uk/<make>/<model>/for-sale/).

Checked on 2026-11-29 (from the cloud, through a text-only web reader, not a real browser):
- robots.txt is `User-agent: *` / `Allow: /`, so every page is allowed for the tracker. (Named crawlers such
  as Googlebot and AhrefsBot are blocked; that group doesn't apply.)
- /aston-martin/db9/car-for-sale says "Parkers has 32 for sale from trusted dealers". Cards read like
  "Aston Martin DB9 Coupe (2008/08) | V12 2d Auto | Automatic | 2008/08 | Petrol | 64,165 miles | £28,970".
  Dealer name and town weren't in the text.
- Paging uses ?page=N (seen on /aston-martin/for-sale/?page=6).
- The advert link format couldn't be seen (the reader returned text only). The adapter assumes advert
  links contain "for-sale" and a numeric ID of 6+ digits. If not, the run stops with "layout changed"
  and saves the page; run `python -m tracker probe parkers-db9` and fix listing_re below.

Parkers' valuations (/aston-martin/db9/used-prices) aren't adverts, so they aren't tracked here. Free,
they show only two ranges: the cheapest version (V12 Volante, £9,030 to £18,310) and the top version
(V12 GT Volante, £30,690 to £57,105). Per-version and mileage-adjusted values cost money.
"""
from __future__ import annotations

import re

import auto_trader as at

from .base import CarRecord
from .generic import CardSite

COUNT_RE = re.compile(r"\bhas\s+([\d,]+)\s+for\s+sale\b", re.I)
PLATE_RE = re.compile(r"\((\d{4})/(\d{2})\)")


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


class Parkers(CardSite):
    name = "parkers"
    default_base_url = "https://www.parkers.co.uk"
    listing_re = re.compile(r"parkers\.co\.uk/[^?#]*?(?:for-sale|car-for-sale|cars-for-sale|used-car)[^?#]*?/(\d{6,})(?:[/?#]|$)")
    page_param = "page"

    def build_search(self, search: dict):
        make, model = search.get("make") or self.make_default, search.get("model")
        path = f"/{slug(make)}/" + (f"{slug(model)}/" if model else "") + "for-sale/"
        return path, [(k, str(v)) for k, v in (search.get("extra_params") or {}).items()]

    def refine(self, rec: CarRecord, card, text: str) -> None:
        m = PLATE_RE.search(rec.title or text)
        if m:
            rec.year = int(m.group(1))
            rec.raw["plate"] = m.group(2)
        rec.seller_type = rec.seller_type or "Dealer"  # Parkers lists dealer stock

    def parse_results(self, html, url, base_url):
        records, total = super().parse_results(html, url, base_url)
        if not records:
            m = COUNT_RE.search(re.sub(r"\s+", " ", html))
            if m and int(m.group(1).replace(",", "")) > 0 and "page=" not in url:
                raise at.SelectorError(
                    f"parkers: the page says it has {m.group(1)} for sale but no advert links matched on {url}. "
                    "Update listing_re in tracker/sites/parkers.py."
                )
        return records, total
