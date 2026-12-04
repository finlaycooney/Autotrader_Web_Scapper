"""Classic Trader (www.classic-trader.com/uk): an enthusiast and classic marketplace, UK and Europe.

Fin checked Classic Trader's terms on 2026-12-04 (allowed, as long as robots.txt is obeyed). Its robots.txt has
no active rules (every line is commented out), so results pages, ?page=N and adverts are all allowed.

Pages (captured from Fin's Mac on 2026-12-04, in the tracker's browser):
- Search: /uk/cars/search/<make>/<model>, e.g. /uk/cars/search/alpina/b3 ("9 offers found"). A generation can be
  added: /uk/cars/search/alpina/b3/e92. Later pages are ?page=N.
- Model slugs are Classic Trader's own: the DB9 is "db-9" (/aston-martin/db9 shows every Aston). A slug it
  doesn't know shows the whole make, so the search's car rules matter. /bmw/335i also shows every BMW.
- Adverts: /uk/cars/listing/<make>/<model>/<version>/<year>/<id>.
- Cards read "2003 | ALPINA B3 S | <headline> | £27,939 | Dealer | Manufacturer code | E46 | Body style | Coupe |
  Mileage (read) | 196,000 km | Power (kW/hp) | 224 / 305 | ...". Prices are shown in pounds, converted from the
  seller's currency (most sellers are in Germany), and mileage is often in km. The chassis code (E46, E92, G20)
  is added to the title so the Alpina rules can tell generations apart and leave out G20s.
- The page's JSON-LD ItemList lists the same cars with name, price, model year and mileage.
"""
from __future__ import annotations

import re

from .base import CarRecord, jsonld_list_items
from .generic import CardSite, mileage as read_mileage

OFFERS_RE = re.compile(r"\b([\d,.]+)\s+offers?\s+found\b", re.I)
SPEC_LABELS = ("Manufacturer code", "Body style", "Mileage (read)", "Power (kW/hp)", "Fuel", "Transmission")


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


class ClassicTrader(CardSite):
    name = "classictrader"
    default_base_url = "https://www.classic-trader.com"
    listing_re = re.compile(r"classic-trader\.com/uk/cars/listing/[^/?#]+/[^/?#]+/[^/?#]+/\d{4}/(\d+)")
    page_param = "page"
    make_default = "Alpina"

    def build_search(self, search: dict):
        """/uk/cars/search/<make>/<model>[/<generation>]. Use Classic Trader's slug as model (DB9 is "db-9")."""
        parts = [slug(search.get("make") or self.make_default)]
        if search.get("model"):
            model = slug(search["model"])
            # Classic Trader writes Aston's DB models with a hyphen: DB9 is db-9 (db9 shows every Aston)
            model = re.sub(r"^db(\d+)$", r"db-\1", model) if parts[0] == "aston-martin" else model
            parts.append(model)
        if search.get("generation"):
            parts.append(slug(search["generation"]))
        return "/uk/cars/search/" + "/".join(parts), []

    def keep(self, rec: CarRecord, search: dict) -> bool:
        return True  # an unknown slug shows the whole make, so filtering is left to the search's car rules

    def parse_card(self, lid: str, url: str, card) -> CarRecord:
        rec = super().parse_card(lid, url, card)
        lines = [t.strip() for t in card.get_text("|", strip=True).split("|") if t.strip()]
        specs = {}
        for i, t in enumerate(lines[:-1]):
            if t in SPEC_LABELS:
                specs[t] = lines[i + 1]
        # "2003 | ALPINA B3 S | <headline> | £27,939": year, then the name
        lines = [t for t in lines if t != "Report"]
        if len(lines) >= 2 and re.fullmatch(r"(?:18|19|20)\d{2}", lines[0]):
            y = int(lines[0])
            rec.year = y if y > 1900 else None  # "1900" means not given
            name = lines[1]
            headline = lines[2] if len(lines) > 2 and not lines[2].startswith("£") else None
        else:
            name, headline = rec.title, None
        code, body = specs.get("Manufacturer code"), specs.get("Body style")
        rec.title = " ".join(x for x in (name, code if code and code != "Not provided" else None) if x)
        rec.subtitle = headline
        rec.raw.update({"chassis": code, "body": body, "power": specs.get("Power (kW/hp)")})
        if "Mileage (read)" in specs:
            rec.mileage = read_mileage(specs["Mileage (read)"]) if specs["Mileage (read)"] != "Not provided" else None
        rec.seller_type = "Dealer" if "Dealer" in lines else ("Private" if "Private" in lines else None)
        return rec

    def parse_results(self, html, url, base_url):
        records, total = super().parse_results(html, url, base_url)
        structured = jsonld_list_items(html)
        for rec in records:
            item = structured.get(rec.url) or {}
            if rec.price_gbp is None and item.get("price_gbp"):
                rec.price_gbp = item["price_gbp"]
            if rec.mileage is None and item.get("mileage") and item["mileage"] < 1_000_000:  # "not given" is a huge number
                rec.mileage = item["mileage"]
            if rec.year is None and item.get("year") and item["year"] > 1900:
                rec.year = item["year"]
        return records, total
