"""Shared parsing for sites whose results pages are a list of cards, each linking to one car.

Rather than depend on CSS class names (which change often and couldn't be checked from here), a card is
found from its link: every element whose href matches the site's listing-URL pattern marks one car, and
the card is the largest element around that link which doesn't also contain a different car. The card's
text is then read with the same price, year and mileage patterns as the Autotrader scraper.

A site adapter subclasses CardSite and sets a few attributes. See pistonheads.py for an example.
"""
from __future__ import annotations

import logging
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup, Tag

import auto_trader as at

from .autotrader import split_title
from .base import CarRecord, ListingPage

log = logging.getLogger("tracker")

# "£27 000" (space as the thousands separator) and "£42,850.00" as well as "£28,970"
PRICE_RE = re.compile(r"£\s?(\d{1,3}(?:[, ]\d{3})+|\d+)(?:\.\d{2})?")
# "64,165 miles", "65000mi", "35K Miles"
MILES_RE = re.compile(r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(k)?\s*(?:miles?|mi)\b(?!\s*away)", re.I)
KM_RE = re.compile(r"(\d{1,3}(?:,\d{3})+|\d+)\s*(k)?\s*(?:km|kilometres|kilometers)\b", re.I)
# "Mileage: 5400", "Mileage | 41,000 miles"
MILEAGE_LABEL_RE = re.compile(r"\bmileage\b[\s:|]*(\d{1,3}(?:,\d{3})+|\d+)", re.I)
YEAR_LABEL_RE = re.compile(r"\b(?:year|registered|first registered)\b[\s:|]*((?:19|20)\d{2})\b", re.I)
NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
OWNERS_LABEL_RE = re.compile(
    r"\b(?:previous\s+)?owners?\b[\s:|]*(\d{1,2})\b"
    r"|\b(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:previous\s+|former\s+)?owners?\b",
    re.I,
)


def owners(text: str) -> int | None:
    m = OWNERS_LABEL_RE.search(text)
    if not m:
        return None
    v = (m.group(1) or m.group(2)).lower()
    return int(v) if v.isdigit() else NUMBER_WORDS[v]
COLOUR_LABEL_RE = re.compile(r"\b(?:exterior\s+)?colou?r\b[\s:|]+([A-Z][A-Za-z -]{2,30}?)(?=\s*\||\s*$|\s{2})", re.I)

STATUS_WORDS = {
    "sold": re.compile(r"\bsold\b(?!\s+(?:as|with|by|on|new|in)\b)", re.I),
    "reserved": re.compile(r"\breserved\b", re.I),
    "deposit taken": re.compile(r"\bdeposit\s+taken\b", re.I),
    "under offer": re.compile(r"\bunder\s+offer\b", re.I),
    "sale agreed": re.compile(r"\bsale\s+agreed\b", re.I),
}

GONE_MARKERS = [
    "no longer available",
    "this advert has been removed",
    "advert has expired",
    "this listing has ended",
    "page not found",
    "this vehicle has been sold",
    "this car has been sold",
    "sorry, this car is no longer",
]


def to_int(s: str) -> int:
    return int(re.sub(r"[^\d]", "", s))


def first_price(text: str) -> int | None:
    """The first £ figure that isn't a monthly finance payment or a rounded "£30k" (menus like "Car finance under
    £30k" are never a car's price)."""
    text = re.sub(r"£[\s|]+(?=\d)", "£", text)  # "£ | 42,850.00" when the symbol is in its own element
    for m in PRICE_RE.finditer(text):
        after = text[m.end():]
        if not at.MONTHLY_RE.match(after) and not re.match(r"\s?[kKmM]\b", after):
            return to_int(m.group(1))
    return None


def mileage(text: str) -> int | None:
    m = MILEAGE_LABEL_RE.search(text)
    if m:
        return to_int(m.group(1))
    m = MILES_RE.search(text)
    if m:
        n = float(m.group(1).replace(",", ""))
        return int(n * 1000) if m.group(2) else int(n)
    m = KM_RE.search(text)
    if m:
        n = float(m.group(1).replace(",", "")) * (1000 if m.group(2) else 1)
        return int(round(n * 0.621371))
    return None


def year(*texts: str | None) -> int | None:
    for t in texts:
        if not t:
            continue
        m = YEAR_LABEL_RE.search(t) or at.YEAR_RE.search(t)
        if m:
            return int(m.group(1))
    return None


def status(text: str) -> str | None:
    for name, pattern in STATUS_WORDS.items():
        if pattern.search(text):
            return name
    return None


def visible_text(el: Tag, sep: str = " | ") -> str:
    for tag in el.find_all(["script", "style", "noscript", "svg"]):
        tag.decompose()
    return el.get_text(sep, strip=True)


def clean_title(s: str | None) -> str | None:
    if not s:
        return None
    s = re.sub(r"^\s*(?:sold|reserved|featured|sponsored|deposit taken|under offer)\b[\s:|-]*", "", s, flags=re.I)
    s = " ".join(s.split())
    return s or None


class CardSite:
    """Base class for card-list sites. Subclasses set the attributes below and may override any hook."""

    name = ""
    default_base_url = ""
    listing_re: re.Pattern  # matched against the absolute listing URL; group 1 is the site's listing ID
    search_path = "/"  # results page for a search without a pasted `url`
    page_param: str | None = "page"  # query parameter for the page number, or None for one-page stock lists
    seller_type: str | None = None  # "Dealer" for dealer sites
    seller_name: str | None = None
    skip_statuses: tuple[str, ...] = ()  # card statuses to leave out of results (e.g. "sold" for dealer stock)
    filter_model_locally = True  # keep only cards whose title contains the search's model
    listing_path_re: re.Pattern | None = None  # final URL must match this, or the listing counts as gone
    make_default = "Aston Martin"
    # CSS selector for one car's card, where a site's markup has been checked. Without it (or when it
    # matches nothing) cards are found from their links, as described at the top of this file.
    card_selector: str | None = None

    # ------------------------------------------------------------------ URLs

    def search_url(self, search: dict, page: int, base_url: str) -> str:
        if search.get("url"):
            parts = urlparse(search["url"])
            base = urlparse(base_url)
            path, query = parts.path, [(k, v) for k, v in parse_qsl(parts.query) if k != self.page_param]
        else:
            path, query = self.build_search(search)
            base = urlparse(base_url)
        path, query = self.with_page(path, query, page)
        return urlunparse((base.scheme, base.netloc, path, "", urlencode(query), ""))

    def build_search(self, search: dict) -> tuple[str, list[tuple[str, str]]]:
        """(path, query pairs) for a search defined by its fields. Override per site."""
        return self.search_path, list(search.get("extra_params", {}).items())

    def with_page(self, path: str, query: list, page: int) -> tuple[str, list]:
        if page > 1 and self.page_param:
            query = query + [(self.page_param, str(page))]
        return path, query

    def listing_id_from_url(self, url: str) -> str | None:
        m = self.listing_re.search(url or "")
        return m.group(1) if m else None

    # ------------------------------------------------------------------ results pages

    def find_cards(self, soup: BeautifulSoup, base_url: str) -> list[tuple[str, str, Tag]]:
        """(listing_id, absolute url, card element) for each car on the page, in page order."""
        if self.card_selector:
            cards, seen = [], set()
            for card in soup.select(self.card_selector):
                for a in card.find_all("a", href=True):
                    url = urljoin(base_url, a["href"]).split("#")[0].split("?")[0]
                    lid = self.listing_id_from_url(url)
                    if lid:
                        if lid not in seen:
                            seen.add(lid)
                            cards.append((lid, url, card))
                        break
            if cards:
                return cards
            log.warning("%s: no '%s' cards on the page; finding cars from their links instead.", self.name, self.card_selector)
        by_id: dict[str, tuple[str, list[Tag]]] = {}
        for a in soup.find_all("a", href=True):
            url = urljoin(base_url, a["href"]).split("#")[0]
            lid = self.listing_id_from_url(url)
            if lid:
                by_id.setdefault(lid, (url.split("?")[0], []))[1].append(a)
        cards = []
        for lid, (url, anchors) in by_id.items():
            card = self._card_for(anchors[0], lid)
            cards.append((lid, url, card))
        return cards

    def _card_for(self, anchor: Tag, lid: str) -> Tag:
        node = anchor
        for _ in range(8):
            if node.name in ("li", "article"):
                break  # a list item or article is a whole card; above it are its neighbours (adverts, promos)
            parent = node.parent
            if parent is None or parent.name in ("body", "html", "[document]"):
                break
            ids = {self.listing_id_from_url(urljoin(self.default_base_url, a["href"])) for a in parent.find_all("a", href=True)}
            ids.discard(None)
            if ids - {lid}:
                break
            node = parent
        return node

    def card_title(self, card: Tag) -> str | None:
        for level in ("h1", "h2", "h3", "h4", "h5"):
            h = card.find(level)
            if h and h.get_text(strip=True) and not re.fullmatch(r"view details|find out more", h.get_text(strip=True), re.I):
                return clean_title(h.get_text(" ", strip=True))
        texts = [a.get_text(" ", strip=True) for a in card.find_all("a")] + [card.get_text(" ", strip=True)]
        texts = [t for t in texts if t and not re.fullmatch(r"(view details|find out more|enquire now|request info)\W*", t, re.I)]
        return clean_title(max(texts, key=len)[:120]) if texts else None

    def parse_card(self, lid: str, url: str, card: Tag) -> CarRecord:
        title = self.card_title(card)
        text = visible_text(BeautifulSoup(str(card), "html.parser"))
        make, model = split_title(title)
        rec = CarRecord(
            site=self.name, site_listing_id=lid, url=url, title=title, make=make, model=model,
            year=year(title, text), price_gbp=first_price(text), mileage=mileage(text),
            seller_type=self.seller_type, seller_name=self.seller_name,
        )
        st = status(text)
        if st:
            rec.raw["status"] = st
            rec.subtitle = st.capitalize()
        fuel = at.FUEL_RE.search(text)
        if fuel:
            rec.fuel = fuel.group(0).title()
        self.refine(rec, card, text)
        return rec

    def refine(self, rec: CarRecord, card: Tag, text: str) -> None:
        """Site-specific extras. Override as needed."""

    def total_pages(self, soup: BeautifulSoup, text: str, page_url: str) -> int | None:
        """Highest page number linked from this page, if the site paginates by URL."""
        if not self.page_param:
            return None
        best = None
        for a in soup.find_all("a", href=True):
            q = dict(parse_qsl(urlparse(a["href"]).query))
            v = q.get(self.page_param, "")
            if v.isdigit():
                best = max(best or 0, int(v))
        m = at.PAGES_RE.search(text)
        if m:
            best = max(best or 0, to_int(m.group(1)))
        return best

    def parse_results(self, html: str, url: str, base_url: str) -> tuple[list[CarRecord], int | None]:
        soup = BeautifulSoup(html, "html.parser")
        cards = self.find_cards(soup, base_url)
        text = soup.get_text(" ", strip=True)
        records = [self.parse_card(lid, u, c) for lid, u, c in cards]
        records = [r for r in records if r.raw.get("status") not in self.skip_statuses]
        if not cards:
            m = at.RESULT_COUNT_RE.search(text)
            if m and to_int(m.group(1)) > 0:
                raise at.SelectorError(
                    f"{self.name}: the page says '{m.group(0)}' but no links to listings were found on {url}. "
                    f"The site's listing URLs may have changed: update listing_re in tracker/sites/{self.name}.py."
                )
        elif all(r.price_gbp is None for r in records) and not self.prices_optional:
            raise at.SelectorError(
                f"{self.name}: found {len(records)} cars on {url} but no prices on any of them. "
                f"The layout has probably changed: check tracker/sites/{self.name}.py."
            )
        return records, self.total_pages(soup, text, url)

    prices_optional = False  # True where many cards legitimately show no price (e.g. sold auctions)

    def keep(self, rec: CarRecord, search: dict) -> bool:
        """Whether a card belongs in this search. Dealer stock pages list every model, so filter by title."""
        words = search.get("title_contains")
        if words is None and self.filter_model_locally and search.get("model"):
            words = [search["model"]]
        if not words:
            return True
        if isinstance(words, str):
            words = [words]
        hay = re.sub(r"[^a-z0-9]", "", f"{rec.title or ''} {rec.model or ''}".lower())
        return any(re.sub(r"[^a-z0-9]", "", w.lower()) in hay for w in words)

    # ------------------------------------------------------------------ listing pages

    def parse_listing(self, html: str, final_url: str) -> ListingPage:
        soup = BeautifulSoup(html, "html.parser")
        text = visible_text(soup)
        lowered = text.lower()
        moved = final_url and self.listing_id_from_url(final_url) is None
        if moved or any(m in lowered for m in GONE_MARKERS):
            return ListingPage(gone=True)
        fields = at.parse_extras(text, is_details_page=True)
        fields = {k: v for k, v in fields.items() if v is not None and k in CarRecord.__dataclass_fields__}
        m = mileage(text)
        if m is not None:
            fields["mileage"] = m
        o = owners(text)
        if o is not None and "previous_owners" not in fields:
            fields["previous_owners"] = o
        h1 = soup.find("h1")
        y = year(h1.get_text(" ", strip=True) if h1 else None, text)
        if y:
            fields["year"] = y
        if self.seller_type:
            fields["seller_type"] = self.seller_type
        st = status(" ".join(text.split("|")[:40]))  # only near the top, so "sold new in 2008" doesn't count
        if st == "sold":
            return ListingPage(gone=True)
        page = ListingPage(gone=False, price_gbp=self.listing_price(soup, text), fields=fields)
        self.refine_listing(page, soup, text)
        return page

    def listing_price(self, soup: BeautifulSoup, text: str) -> int | None:
        return first_price(text)

    def refine_listing(self, page: ListingPage, soup: BeautifulSoup, text: str) -> None:
        """Site-specific extras for listing pages."""
