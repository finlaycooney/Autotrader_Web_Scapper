"""Collecting Cars online auctions (collectingcars.com).

Checked on 2026-11-29 from the cloud through a text-only reader, then probed live from Fin's Mac the same day
(both searches read correctly; each lot is a <li> in the results grid, next to promo tiles):
- robots.txt allows everything for `*` except /cdn-cgi/ and two form pages, with Crawl-delay: 1. It blocks
  named AI crawlers, which doesn't apply to the tracker (it checks the `*` group).
- Live auctions: /buy?query=db9 ("1 lot" today). Each card reads like
  "2007 Aston Martin DB9 - 21,390 Miles | Current bid £11,750 | 2 days | United Kingdom | Norfolk | 30 Bids".
- Results: /sold?query=db9 (102 lots, about 40 a page, ?page=2). Cards read like
  "Sold | 2007 Aston Martin DB9 | Sold £21,001 | 02/11/2026 | United Kingdom | Norfolk".
  Many say "Sign in to view sold price" instead; those are recorded with no price.
- Lot pages: /for-sale/<year-make-model-n>. The slug is the listing ID, and it stays the same when a live
  lot ends, so a car's bids and its final price land on the same listing.

The price recorded for a live lot is the current bid, not an asking price. raw["status"] says which.
Set `stage = "sold"` on a search to read results instead of live auctions.
"""
from __future__ import annotations

import re

from bs4 import BeautifulSoup, Tag

from .autotrader import split_title
from .base import CarRecord, ListingPage
from .generic import CardSite, first_price, mileage, visible_text

BIDS_RE = re.compile(r"\b(\d+)\s+Bids?\b", re.I)
DATE_RE = re.compile(r"\b(\d{2})/(\d{2})/(20\d{2})\b")
SOLD_PRICE_RE = re.compile(r"\bSold\s*(?:for)?\s*[|:]?\s*£\s?([\d,]+)", re.I)
BID_RE = re.compile(r"\b(?:current\s+bid|bid\s+to|high\s+bid|winning\s+bid)\s*[|:]?\s*£\s?([\d,]+)", re.I)
TIME_LEFT_RE = re.compile(r"\b(\d+\s+(?:days?|hours?|mins?|minutes?)|\d{1,2}:\d{2}:\d{2})\b", re.I)


class CollectingCars(CardSite):
    name = "collectingcars"
    default_base_url = "https://collectingcars.com"
    listing_re = re.compile(r"collectingcars\.com/for-sale/([a-z0-9][a-z0-9-]*)")
    page_param = "page"
    prices_optional = True  # sold prices are often hidden behind a sign-in

    def build_search(self, search: dict):
        query = search.get("query") or " ".join(x for x in (search.get("model"),) if x) or search.get("make", "")
        path = "/sold" if search.get("stage") == "sold" else "/buy"
        return path, [("query", query.lower())]

    def parse_card(self, lid: str, url: str, card: Tag) -> CarRecord:
        rec = super().parse_card(lid, url, card)
        # Titles start with the year ("2004 ALPINA (E46) B3 S COUPE - 41,000 Miles"), so split after it.
        bare = re.sub(r"^\s*(?:19|20)\d{2}\s+", "", re.sub(r"\s+-\s+[\d,.]+k?\s+(?:miles|km)\b.*$", "", rec.title or "", flags=re.I))
        if bare:
            rec.make, rec.model = split_title(bare)
        text = card.get_text(" | ", strip=True)
        rec.price_gbp = None
        sold = SOLD_PRICE_RE.search(text)
        bid = BID_RE.search(text)
        if re.search(r"^\s*sold\b|\|\s*sold\b", text, re.I):
            rec.raw["status"] = "sold"
            rec.subtitle = "Sold"
            if sold:
                rec.price_gbp = int(sold.group(1).replace(",", ""))
            if re.search(r"sign in to view", text, re.I):
                rec.raw["price_hidden"] = True
            d = DATE_RE.search(text)
            if d:
                rec.raw["ended"] = f"{d.group(3)}-{d.group(2)}-{d.group(1)}"
        elif re.search(r"coming soon", text, re.I):
            rec.raw["status"] = "coming soon"
            rec.subtitle = "Coming soon"
        else:
            rec.raw["status"] = "live"
            rec.subtitle = "Current bid"
            rec.price_gbp = int(bid.group(1).replace(",", "")) if bid else first_price(text)
            left = TIME_LEFT_RE.search(text)
            if left:
                rec.raw["time_left"] = left.group(1)
        b = BIDS_RE.search(text)
        if b:
            rec.raw["bids"] = int(b.group(1))
        m = re.search(r"United Kingdom\s*\|\s*([A-Z][A-Za-z .'-]+)", text)
        if not m:  # live cards today: "... | 2 days | Norfolk | 40 Bids", with no "United Kingdom"
            m = re.search(r"\|\s*([A-Z][A-Za-z .'-]+?)\s*\|\s*\d+\s+Bids?\b", text)
        if m:
            rec.seller_location = m.group(1).strip()
        return rec

    def keep(self, rec: CarRecord, search: dict) -> bool:
        """With no live lots for a query, /buy shows past (sold) ones instead; those belong to the sold search."""
        if search.get("stage") != "sold" and rec.raw.get("status") == "sold":
            return False
        return super().keep(rec, search)

    def parse_listing(self, html: str, final_url: str) -> ListingPage:
        """An ended auction keeps its page. A sold lot is reported as gone, with its final price if shown."""
        soup = BeautifulSoup(html, "html.parser")
        text = visible_text(soup)
        if final_url and self.listing_id_from_url(final_url) is None:
            return ListingPage(gone=True)
        fields = {}
        m = mileage(text)
        if m is not None:
            fields["mileage"] = m
        page = ListingPage(gone=False, price_gbp=self.listing_price(soup, text), fields=fields)
        if re.search(r"this one's sold|\bsold\b", " ".join(text.split("|")[:30]), re.I):
            page.gone = True
        return page

    def listing_price(self, soup, text: str) -> int | None:
        m = SOLD_PRICE_RE.search(text) or BID_RE.search(text)
        return int(m.group(1).replace(",", "")) if m else None
