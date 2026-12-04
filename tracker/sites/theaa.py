"""AA Cars (www.theaa.com/used-cars): a big dealer marketplace. Model pages such as /used-cars/bmw/alpina.

Fin checked AA Cars' terms on 2026-12-04 (allowed, as long as robots.txt is obeyed). robots.txt, `User-agent: *`,
read on 2026-12-04 from Fin's Mac:
- `Disallow: /used-cars/cardetails*`: every advert page. Adverts are never opened; everything comes from the cards.
- `Disallow: /search*`: the full, paged search results. The "View 8 Used BMW Alpina for sale" link goes there.
- `Disallow: /used-cars/displaycars*`, `*?*mymodelid=` and a few non-car paths.

So the tracker reads the model pages, which are allowed but show only the latest few cars for that model
(captured 2026-12-04: /used-cars/bmw/alpina 6 of 8 cars, /used-cars/aston-martin/db9 3, /used-cars/bmw/3-series
15 of 1,795). /used-cars/bmw/3-series/335 is a 335 model page in the same style. These pages have no page links,
so a run never counts as complete and cars that drop off the page aren't marked missing or sold. AA Cars mostly
adds new arrivals and prices for cars that aren't elsewhere.

Each card is li.vehicle-card: "£36,990 | BMW Alpina | D5 S Bi Turbo | 2019 | 63,861 miles | Diesel | Automatic |
<dealer> | <town>". The page's JSON-LD ItemList has the same cars with name, price, year and mileage.
Alpina titles are often vague ("BMW Alpina 3.0d Saloon 4dr Diesel Switchtronic"), so cars that don't say B3 or D3
don't pass the Alpina rules and aren't kept.
"""
from __future__ import annotations

import re

from bs4 import BeautifulSoup

from .base import CarRecord, jsonld_list_items
from .generic import CardSite, clean_title

COUNT_RE = re.compile(r"\bView\s+([\d,]+)\s+Used\b", re.I)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


class TheAA(CardSite):
    name = "theaa"
    default_base_url = "https://www.theaa.com"
    listing_re = re.compile(r"theaa\.com/used-cars/cardetails/([\w-]+)")
    page_param = None  # the paged results live under /search, which robots.txt disallows
    card_selector = "li.vehicle-card, li.stock-card"  # stock-card: the "HP finance deals" row
    make_default = "BMW"

    def build_search(self, search: dict):
        """/used-cars/<make>/<model>. model = "3 Series 335" gives /used-cars/bmw/3-series/335."""
        make = slug(search.get("make") or self.make_default)
        model = search.get("model") or ""
        m = re.fullmatch(r"(.*?)\s+(\d{3}[a-z]?)", model.strip(), re.I)
        parts = [slug(m.group(1)), m.group(2).lower()] if m else ([slug(model)] if model else [])
        return "/used-cars/" + "/".join([make] + parts), []

    def search_url(self, search: dict, page: int, base_url: str) -> str:
        return super().search_url(search, page, base_url).split("?")[0]

    def keep(self, rec: CarRecord, search: dict) -> bool:
        return True  # the model page is one model already; the search's car rules do the rest

    def card_title(self, card) -> str | None:
        mm = card.select_one(".make-model")
        if mm:
            return clean_title(mm.get_text(" ", strip=True))
        img = card.find("img", alt=True)
        return clean_title(img["alt"]) if img else super().card_title(card)

    def refine(self, rec: CarRecord, card, text: str) -> None:
        rec.seller_type = "Dealer"
        dealer = card.select_one(".dealer")
        if dealer:
            rec.seller_name = dealer.get_text(" ", strip=True)
        loc = card.select_one(".location")
        if loc:
            rec.seller_location = loc.get_text(" ", strip=True)

    def parse_results(self, html, url, base_url):
        records, _ = super().parse_results(html, url, base_url)
        structured = jsonld_list_items(html)
        for rec in records:
            item = structured.get(rec.url) or {}
            # the JSON-LD name can be longer ("BMW Alpina 3.0d Saloon 4dr Diesel Switchtronic Euro 6 (s/s) (350 ps)")
            if item.get("title") and len(item["title"]) > len(rec.title or ""):
                rec.raw["card_title"] = rec.title
                rec.title = " ".join(item["title"].split())
            for k in ("price_gbp", "year", "mileage", "fuel"):
                if item.get(k) and getattr(rec, k) is None:
                    setattr(rec, k, item[k])
        return records, 1

    def partial_results(self, html: str, records: list[CarRecord]) -> bool:
        """Always true: a model page shows only the latest few cars."""
        return True

    def total_on_site(self, html: str) -> int | None:
        m = COUNT_RE.search(BeautifulSoup(html, "html.parser").get_text(" ", strip=True))
        return int(m.group(1).replace(",", "")) if m else None
