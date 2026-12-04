"""Cazoo (www.cazoo.co.uk): now a dealer marketplace. Model pages such as /cars/bmw/alpina/d3/.

Fin checked Cazoo's terms on 2026-12-04 (allowed, as long as robots.txt is obeyed). robots.txt, `User-Agent: *`,
read on 2026-12-04:
- `Disallow: /*?*`: every URL with a query string. So no filters, no sorting and no ?page=2. A search reads the
  first page of a model page only (24 cars at most) and is never counted as complete when the page says there
  are more cars than it shows.
- `Disallow: /cars-for-sale/`: every advert page. Adverts are never opened; everything comes from the cards.
- `Disallow: /cars/*/*/*/*/`: four levels under /cars/ (e.g. /cars/bmw/3-series/petrol/saloon/).
- Plain HTTP requests for robots.txt get a 429 and a Vercel "Security Checkpoint" page, so the tracker reads
  robots.txt in its browser instead (robots_in_browser below). If that fails too, nothing on Cazoo is loaded.

Pages (captured from Fin's Mac on 2026-12-04, in the tracker's browser):
- /cars/bmw/alpina/d3/ (6 cars), /cars/bmw/alpina/b3/ (12), /cars/aston-martin/db9/ (22), /cars/bmw/3-series/ (4,276,
  24 a page). There's no 335i page, and paging is blocked, so the 335i isn't searched here.
- Each card is li[data-testid=search-result] and reads like
  "£6,995 | BMW Alpina | D3 | Immaculate Throughout with FSHistory | 2007 | 151,000 miles | Diesel | 2.0L (200 bhp) |
  Manual | Verified dealer | S G Motors | hull". The page's JSON-LD ItemList names each car in full
  ("Aston Martin DB9 2008 6.0 V12 Volante 2dr Petrol TTronicII Euro 4 (470 bhp)"), which is used as the title.
"""
from __future__ import annotations

import re

from bs4 import BeautifulSoup

from .base import CarRecord, jsonld_list_items
from .generic import CardSite

COUNT_RE = re.compile(r"([\d,]+)\s+Used\b[^<]{0,80}?\bcars? for sale", re.I)
SPEC_RE = re.compile(r"^(?:(?:19|20)\d{2}|[\d,]+ miles|Petrol|Diesel|Hybrid|Electric|Plug-in.*|Manual|Auto(?:matic)?|"
                     r"\d\.\dL.*|Verified dealer|Call|Show number|Message|Video available|Added .* ago|\d+)$", re.I)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


class Cazoo(CardSite):
    name = "cazoo"
    default_base_url = "https://www.cazoo.co.uk"
    listing_re = re.compile(r"cazoo\.co\.uk/cars-for-sale/(\d+)/?$")
    page_param = None  # robots.txt blocks every URL with a query string, ?page= included
    card_selector = "li[data-testid=search-result]"
    make_default = "BMW"
    robots_in_browser = True

    def build_search(self, search: dict):
        """/cars/<make>/<model>/. Alpinas sit under BMW: make = "BMW", model = "Alpina D3" gives /cars/bmw/alpina/d3/."""
        make = search.get("make") or self.make_default
        model = search.get("model") or ""
        parts = [slug(make)] + [slug(w) for w in model.split()] if model else [slug(make)]
        return "/cars/" + "/".join(parts) + "/", []

    def search_url(self, search: dict, page: int, base_url: str) -> str:
        url = super().search_url(search, page, base_url)
        return url.split("?")[0]  # never a query string (a pasted URL with filters loses them)

    def keep(self, rec: CarRecord, search: dict) -> bool:
        return True  # the model page is already one model; the search's car rules do the rest

    def parse_results(self, html, url, base_url):
        records, _ = super().parse_results(html, url, base_url)
        structured = jsonld_list_items(html)
        for rec in records:
            item = structured.get(rec.url) or {}
            if item.get("title"):
                rec.raw["card_title"] = rec.title
                rec.title = " ".join(item["title"].split())
            if item.get("price_gbp"):
                rec.price_gbp = item["price_gbp"]
        return records, 1

    def card_title(self, card) -> str | None:
        return None  # set in refine from the card's own lines

    def refine(self, rec: CarRecord, card, text: str) -> None:
        lines = [t.strip() for t in text.split("|") if t.strip()]
        # "£6,995 | BMW Alpina | D3 | <headline> | 2007 | ...": make+model, variant, then an optional headline.
        i = next((n for n, t in enumerate(lines) if t.startswith("£")), None)
        if i is not None:
            name = lines[i + 1:i + 3]
            rest = lines[i + 3:]
            headline = rest[0] if rest and not SPEC_RE.match(rest[0]) else None
            rec.title = " ".join(name) or None
            rec.raw["headline"] = headline
            if headline:
                rec.subtitle = headline
        # The seller's name and town follow "Verified dealer" (dealers) or the gearbox (others), then maybe a
        # rating ("4.9"), then the Call / Show number / Message buttons.
        if "Verified dealer" in lines:
            start = lines.index("Verified dealer") + 1
        else:
            start = next((n + 1 for n, t in enumerate(lines) if re.fullmatch(r"Manual|Auto(?:matic)?", t, re.I)), len(lines))
        seller = []
        for t in lines[start:]:
            if t in ("Call", "Show number", "Message") or re.fullmatch(r"\d(?:\.\d)?", t):
                break
            seller.append(t)
        if seller:
            rec.seller_name = seller[0]
            rec.seller_location = seller[1].title() if len(seller) > 1 else None
        rec.seller_type = "Dealer" if "Verified dealer" in lines else None
        miles = next((t for t in lines if re.fullmatch(r"[\d,]+ miles", t)), None)
        rec.mileage = int(re.sub(r"\D", "", miles)) if miles else None  # not "LOW MILEAGE | 2004" in a headline
        engine = re.search(r"\b(\d\.\d)L\b", text)
        if engine:
            rec.raw["engine_cc"] = round(float(engine.group(1)) * 1000)

    def partial_results(self, html: str, records: list[CarRecord]) -> bool:
        """True when the page says there are more cars than its cards show (it can't be paged past 24)."""
        soup = BeautifulSoup(html, "html.parser")
        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        h1 = soup.find("h1")
        for text in (title, h1.get_text(" ", strip=True) if h1 else ""):
            m = COUNT_RE.search(text)
            if m:
                return int(m.group(1).replace(",", "")) > len(records)
        return bool(soup.find("a", href=re.compile(r"[?&]page=2\b")))
