"""Parkers used cars for sale (www.parkers.co.uk/<make>/<model>/for-sale/).

Checked live on 2026-11-29 from Fin's Mac, in the tracker's browser:
- robots.txt (`User-agent: *`) disallows `/*usedcfs` and `/*?*_qs=*`. That blocks every advert page
  (/aston-martin/db9/coupe/v12-2d-auto/for-sale/usedcfs-917674580596127/) and the full results list
  (/cars-for-sale/search-results/?_qs=...). Neither is ever loaded.
- The model page /aston-martin/db9/for-sale/ is allowed. It says "Parkers has 18 for sale" but shows only
  12 cards, with no page links. Cards read like
  "Aston Martin DB9 Coupe (2007/07) | 50 | V12 2d Auto | Automatic | 2007/07 | Petrol | 64,316 miles | £23,495".
  Dealer name and town aren't on the card.
- So the tracker reads the cards on that one page and takes the listing ID from each card's (blocked) advert
  link without opening it. Because the page shows only some of the cars, a Parkers run never counts as
  complete, so cars that drop off the page aren't marked missing or sold.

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
    listing_re = re.compile(r"parkers\.co\.uk/[^?#]*/for-sale/usedcfs-(\d{6,})")
    page_param = None  # one model page; the paged results list is disallowed by robots.txt

    def build_search(self, search: dict):
        make, model = search.get("make") or self.make_default, search.get("model")
        path = f"/{slug(make)}/" + (f"{slug(model)}/" if model else "") + "for-sale/"
        return path, [(k, str(v)) for k, v in (search.get("extra_params") or {}).items()]

    card_selector = "ul.cfs-hub__results__list > li"

    def card_title(self, card) -> str | None:
        t = card.select_one(".cfs-result-item__title__text")
        return " ".join(t.get_text(" ", strip=True).split()) if t else super().card_title(card)

    def refine(self, rec: CarRecord, card, text: str) -> None:
        variant = card.select_one(".cfs-result-item__detail-block__derivative")
        if variant:
            rec.subtitle = variant.get_text(" ", strip=True)  # "V12 Volante 2d Auto": the title always says Coupe
        # The photo's alt text names the dealer: "Aston Martin DB9 (04-18) V12 2d Auto For Sale - Acme Cars Ltd, Congleton"
        img = card.find("img", alt=True)
        m = re.search(r"\bFor Sale\s*-\s*(.+?)(?:,\s*([^,]+))?\s*$", img["alt"]) if img else None
        if m:
            rec.seller_name = m.group(1).strip()
            if m.group(2):
                rec.seller_location = m.group(2).strip()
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

    def partial_results(self, html: str, records: list[CarRecord]) -> bool:
        """True when the page says there are more cars than it shows, so cars not seen can't be marked missing."""
        m = COUNT_RE.search(re.sub(r"\s+", " ", html))
        return bool(m) and len(records) < int(m.group(1).replace(",", ""))
