"""Aston Martin specialist dealers. Each one has a single stock page listing every car, so these adapters
read that page and keep the cars whose title matches the search's model (for example DB9).

Checked on 2026-11-29 from the cloud through a text-only reader, then probed live from Fin's Mac the same day:

McGurk (mcgurk.com, WordPress)
- robots.txt only blocks /wp-admin/, some /wp-content/uploads/ folders and ?add-to-cart= URLs.
- Stock: /used-aston-martins-for-sale/ (37 cars, 2 DB9 Volantes, both RESERVED). Adverts: /aston-martin-for-sale/<slug>/.
  WooCommerce prints the price as "£" and "42,850.00" in separate elements, which the price reader allows for.
- Sold stock: /used-aston-martins-for-sale/recently-sold/ (372 cars, 12 a page at .../page/2/), with sold prices.
  Use `stock = "sold"` on a search to read it.

Chiltern Aston Centre (chilternaston.co.uk, WordPress)
- robots.txt is the same as McGurk's.
- Stock: /aston-martin-sales/for-sale/ (11 cars, no DB9 today). Adverts: /car/<year>-<slug>/.
  Cards say "Price: £39,850" or "Price: Deposit Taken".

Nicholas Mee (nicholasmee.co.uk, Keyloop/NetDirector)
- robots.txt disallows */search/*, */vehicle-search/*, */enquiry/*, */api/*, */ajax/* and *order=*.
  The stock page and adverts are allowed. Its search page is not, so it isn't used.
- Stock: /aston-martin-car-sales/ says "24 Matching Vehicles" and all 24 cards are in the page as loaded
  (div.list-item.listing). The "Load More" button is for the filter options and is hidden, so nothing
  needs clicking. A featured carousel above the list repeats some cars and is ignored. Each card carries
  its make, model, mileage and year as JSON (data-vehicle-context) and its reg as a "reg-..." class.
  Adverts: /aston-martin-car-sales/<id>-<slug>/.

Just Astons (justastons.co.uk, WordPress)
- robots.txt is the same as McGurk's.
- Stock: /used-car-sales/ (4 cards, one marked sold, no DB9 today). Adverts: /listings/<slug>/.
  Cards are div.listing-list-loop, with data-price, data-mileage, a "<year>-<n>" class and listing_is_sold.
  The card heading is a template placeholder (a DB7 reads "Aston Martin 2004 Vantage 330"), so the title
  comes from the photo's alt text. Slugs can be stale too (a V8 Vantage lives at /listings/volkswagen-e-golf/).
  Several advert-page fields are placeholders as well, so only title, price, year and mileage are used.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from .autotrader import split_title
from .base import CarRecord
from .generic import CardSite, clean_title, first_price

PRICE_LABEL_RE = re.compile(r"\b(?:total\s+)?price\b[\s:|]*(£?\s?\d[\d, ]*(?:\.\d{2})?)", re.I)


def labelled_price(text: str) -> int | None:
    """'Price: £39,850', 'Price: 124,850.00' or 'Total Price | £42,850.00'."""
    text = re.sub(r"£[\s|]+(?=\d)", "£", text)
    m = PRICE_LABEL_RE.search(text)
    if m:
        digits = re.sub(r"\.\d{2}$", "", m.group(1).strip())
        digits = re.sub(r"[^\d]", "", digits)
        if digits:
            return int(digits)
    return first_price(text)


class DealerSite(CardSite):
    seller_type = "Dealer"
    page_param = None  # one stock page
    skip_statuses = ("sold",)
    stock_path = "/"
    sold_path: str | None = None

    def build_search(self, search: dict):
        if search.get("stock") == "sold":
            if not self.sold_path:
                raise ValueError(f"{self.name} has no sold-stock page.")
            return self.sold_path, []
        return self.stock_path, []

    def parse_card(self, lid, url, card):
        rec = super().parse_card(lid, url, card)
        text = card.get_text(" | ", strip=True)
        price = labelled_price(text)
        if price is not None:
            rec.price_gbp = price
        rec.seller_location = rec.seller_location or self.location
        return rec

    location: str | None = None

    def listing_price(self, soup: BeautifulSoup, text: str) -> int | None:
        return labelled_price(text)


class McGurk(DealerSite):
    name = "mcgurk"
    seller_name = "McGurk Performance Cars"
    location = "Kineton"
    default_base_url = "https://mcgurk.com"
    listing_re = re.compile(r"mcgurk\.com/aston-martin-for-sale/([^/?#]+)")
    stock_path = "/used-aston-martins-for-sale/"
    sold_path = "/used-aston-martins-for-sale/recently-sold/"

    skip_statuses = ()  # filtered in parse_results, because the sold page is all "SOLD" cards

    def with_page(self, path, query, page):
        if page > 1:
            path = path.rstrip("/") + f"/page/{page}/"
        return path, query

    def total_pages(self, soup, text, page_url):
        best = None
        for a in soup.find_all("a", href=True):
            m = re.search(r"/page/(\d+)/?", a["href"])
            if m:
                best = max(best or 0, int(m.group(1)))
        return best

    def parse_results(self, html, url, base_url):
        records, total = super().parse_results(html, url, base_url)
        if "/recently-sold" in url:
            for r in records:
                r.raw["status"] = "sold"
                r.subtitle = "Sold"
        else:
            records = [r for r in records if r.raw.get("status") != "sold"]
        return records, total


class ChilternAston(DealerSite):
    name = "chilternaston"
    seller_name = "Chiltern Aston Centre"
    location = "Hemel Hempstead"
    default_base_url = "https://www.chilternaston.co.uk"
    listing_re = re.compile(r"chilternaston\.co\.uk/car/([^/?#]+)")
    stock_path = "/aston-martin-sales/for-sale/"
    prices_optional = True  # "Price: Deposit Taken" cards have no figure


class NicholasMee(DealerSite):
    name = "nicholasmee"
    seller_name = "Nicholas Mee & Co"
    location = "Hatfield"
    default_base_url = "https://www.nicholasmee.co.uk"
    # /aston-martin-car-sales/20901089-aston-martin-db6-mk2-vantage/ (the ID is the number before the slug).
    # Enquiry links (/aston-martin-car-sales/enquiry/...) don't match, and robots.txt disallows them anyway.
    listing_re = re.compile(r"nicholasmee\.co\.uk/aston-martin-car-sales/(\d{5,})-[^/?#]*")
    # The stock list. A "featured" carousel above it repeats some of the same cars with less detail.
    card_selector = "div.list-item.listing[data-vehicle-id]"
    stock_path = "/aston-martin-car-sales/"

    def card_title(self, card: Tag) -> str | None:
        t = card.select_one("div.title")  # "<span class=year>2011</span> <span class=make>Aston Martin</span> ..."
        if t and t.get_text(strip=True):
            return " ".join(t.get_text(" ", strip=True).split())
        return super().card_title(card)

    def refine(self, rec: CarRecord, card: Tag, text: str) -> None:
        m = re.search(r"\bPrevious Owners\b[\s|:]*(\d+)", text, re.I)
        if m:
            rec.previous_owners = int(m.group(1))
        holder = card if card.has_attr("data-vehicle-context") else card.find(attrs={"data-vehicle-context": True})
        try:
            ctx = json.loads(holder["data-vehicle-context"]) if holder else {}
        except ValueError:
            ctx = {}
        if ctx.get("ve_ma"):
            rec.make = ctx["ve_ma"]
        if ctx.get("ve_mo"):
            rec.model = " ".join(x for x in (ctx["ve_mo"], ctx.get("ve_va")) if x)
        # The card's own figures come first: a "POA" car still carries a price in its data, but it isn't shown.
        if rec.mileage is None and isinstance(ctx.get("ve_mi"), (int, float)):
            rec.mileage = int(ctx["ve_mi"])
        if rec.year is None and isinstance(ctx.get("ve_mo_ye"), int):
            rec.year = ctx["ve_mo_ye"]
        rec.colour = rec.colour or ctx.get("ve_co") or None
        rec.fuel = ctx.get("ve_ft") or rec.fuel
        reg = next((c[4:] for c in (holder.get("class") or []) if c.startswith("reg-")), None) if holder else None
        if reg:
            rec.reg = reg.upper()


class JustAstons(DealerSite):
    name = "justastons"
    seller_name = "Just Astons"
    location = "Macclesfield"
    default_base_url = "https://justastons.co.uk"
    listing_re = re.compile(r"justastons\.co\.uk/listings/([^/?#]+)")
    card_selector = "div.listing-list-loop"  # the stock grid; the "special offers" strip repeats some cars
    stock_path = "/used-car-sales/"

    def parse_card(self, lid, url, card):
        rec = super().parse_card(lid, url, card)
        if not card.has_attr("data-price"):
            return rec
        # The visible card title is a template placeholder (a DB7 shows "Aston Martin 2004 Vantage 330"); the
        # photo's alt text is the real one. Price, mileage, year and sold status are in the card's attributes.
        img = card.find("img", alt=True)
        if img and img["alt"].strip():
            rec.title = clean_title(img["alt"])
            rec.make, rec.model = split_title(rec.title)
        if card["data-price"].isdigit():
            rec.price_gbp = int(card["data-price"])
        if (card.get("data-mileage") or "").isdigit():
            rec.mileage = int(card["data-mileage"])
        classes = card.get("class") or []
        y = next((int(c[:4]) for c in classes if re.fullmatch(r"(?:19|20)\d{2}-\d+", c)), None)
        if y:
            rec.year = y
        if "listing_is_sold" in classes:
            rec.raw["status"] = "sold"
            rec.subtitle = "Sold"
        elif rec.raw.get("status") == "sold":  # the word "Sold" elsewhere on an active card
            rec.raw.pop("status")
            rec.subtitle = None
        return rec

    def refine_listing(self, page, soup, text):
        # Condition, body, stock number and EV fields on this site's adverts are template placeholders.
        for k in ("full_service_history", "write_off_category", "previous_owners"):
            page.fields.pop(k, None)
