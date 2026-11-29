"""Aston Martin specialist dealers. Each one has a single stock page listing every car, so these adapters
read that page and keep the cars whose title matches the search's model (for example DB9).

Checked on 2026-11-29 (from the cloud, through a text-only web reader, not a real browser):

McGurk (mcgurk.com, WordPress)
- robots.txt only blocks /wp-admin/, some /wp-content/uploads/ folders and ?add-to-cart= URLs.
- Stock: /used-aston-martins-for-sale/ (37 cars, 2 DB9 Volantes, both RESERVED). Adverts: /aston-martin-for-sale/<slug>/.
- Sold stock: /used-aston-martins-for-sale/recently-sold/ (372 cars, 12 a page at .../page/2/), with sold prices.
  Use `stock = "sold"` on a search to read it.

Chiltern Aston Centre (chilternaston.co.uk, WordPress)
- robots.txt is the same as McGurk's.
- Stock: /aston-martin-sales/for-sale/ (11 cars, no DB9 today). Adverts: /car/<year>-<slug>/.
  Cards say "Price: £39,850" or "Price: Deposit Taken".

Nicholas Mee (nicholasmee.co.uk, Keyloop/NetDirector)
- robots.txt disallows */search/*, */vehicle-search/*, */enquiry/*, */api/*, */ajax/* and *order=*.
  The stock page and adverts are allowed. Its search page is not, so it isn't used.
- Stock: /aston-martin-car-sales/ says 24 cars but shows a few and loads the rest with a "Load More" button.
  The tracker doesn't click it, so it may see only the first cars. Adverts: /aston-martin-car-sales/<id>-<slug>/.

Just Astons (justastons.co.uk, WordPress)
- robots.txt is the same as McGurk's.
- Stock: /used-car-sales/ (4 cars, no DB9 today). Adverts: /listings/<slug>/. Prices look like "£27 000".
  Several advert fields on this site are template placeholders, so only title, price, year and mileage are used.
"""
from __future__ import annotations

import re

from bs4 import BeautifulSoup, Tag

from .base import CarRecord
from .generic import CardSite, first_price

PRICE_LABEL_RE = re.compile(r"\b(?:total\s+)?price\b[\s:|]*(£?\s?\d[\d, ]*(?:\.\d{2})?)", re.I)


def labelled_price(text: str) -> int | None:
    """'Price: £39,850', 'Price: 124,850.00' or 'Total Price | £42,850.00'."""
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
    stock_path = "/aston-martin-car-sales/"

    def refine(self, rec: CarRecord, card: Tag, text: str) -> None:
        m = re.search(r"\bPrevious Owners\b[\s|:]*(\d+)", text, re.I)
        if m:
            rec.previous_owners = int(m.group(1))


class JustAstons(DealerSite):
    name = "justastons"
    seller_name = "Just Astons"
    location = "Macclesfield"
    default_base_url = "https://justastons.co.uk"
    listing_re = re.compile(r"justastons\.co\.uk/listings/([^/?#]+)")
    stock_path = "/used-car-sales/"

    def refine_listing(self, page, soup, text):
        # Condition, body, stock number and EV fields on this site's adverts are template placeholders.
        for k in ("full_service_history", "write_off_category", "previous_owners"):
            page.fields.pop(k, None)
