#!/usr/bin/env python3
"""Polite Autotrader UK search-results scraper.

Upgraded from https://github.com/Muneeb1030/Autotrader_Web_Scapper:
  * fixes the bug where a logged error broke every later save
  * finds listings and fields with layered selectors instead of one generated CSS class
  * stops with a clear message when the page layout no longer matches (no silent empty output)
  * saves the listing URL and ID, and appends rows to a CSV after every page
  * checks robots.txt, waits between pages with random jitter, backs off on errors,
    stops when it looks blocked, and caps the total number of page loads per run

Run `python auto_trader.py --help` for options.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import random
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path
from urllib import robotparser
from urllib.parse import urlencode, urljoin, urlparse

from bs4 import BeautifulSoup, Tag

BASE_URL = "https://www.autotrader.co.uk"
SEARCH_PATH = "/car-search"
SITE_MAX_PAGES = 100  # Autotrader shows at most 100 pages of results per search

FUEL_TYPES = [
    "Bi Fuel",
    "Diesel",
    "Diesel Hybrid",
    "Diesel Plug-in Hybrid",
    "Electric",
    "Petrol",
    "Petrol Hybrid",
    "Petrol Plug-in Hybrid",
    "Unlisted",
]

# Text that suggests a bot challenge or block page rather than search results.
BLOCK_MARKERS = [
    "access denied",
    "are you a robot",
    "unusual traffic",
    "verify you are human",
    "checking your browser",
    "just a moment",
    "request blocked",
    "pardon our interruption",
    "captcha",
    "too many requests",
    "verification required",  # Fastly bot check (CarGurus)
]

# Block and challenge pages are short. Longer pages that mention a marker in passing are treated as real.
BLOCK_PAGE_MAX_CHARS = 4000

log = logging.getLogger("autotrader")


class BlockedError(RuntimeError):
    """The site served a challenge or block page."""


class SelectorError(RuntimeError):
    """The page layout no longer matches what the parser expects."""


class LoadLimitReached(RuntimeError):
    """The run hit --max-page-loads."""


@dataclass
class Listing:
    listing_id: str | None
    title: str | None
    subtitle: str | None
    price_gbp: int | None
    year: int | None
    mileage: int | None
    fuel_type: str | None
    url: str | None
    full_service_history: str | None = None  # "Y", "N", or blank when unknown
    write_off_category: str | None = None  # "Cat S", "Cat N", ..., "None declared", or blank when unknown
    previous_owners: int | None = None
    seller_type: str | None = None  # "Dealer" or "Private"
    seller_location: str | None = None  # town shown on the listing, e.g. "Watford"
    distance_miles: float | None = None  # from the search postcode
    details_checked: str = "N"  # "Y" when the listing page was visited
    search_postcode: str = ""
    search_make: str = ""
    search_fuel: str = ""
    page: int = 0
    scraped_at: str = ""


CSV_FIELDS = [f.name for f in fields(Listing)]


# --------------------------------------------------------------------------- parsing

DETAILS_LINK = 'a[href*="/car-details/"]'
CARD_SELECTORS = [
    'ul[data-testid="desktop-search"] > li',
    '[data-testid="search-listing"]',
    'article[data-testid*="listing"]',
    'li[data-testid*="listing"]',
]
TITLE_SELECTORS = [
    '[data-testid="search-listing-title"] h3',
    '[data-testid="search-listing-title"]',
    "h3",
    "h2",
]
SUBTITLE_SELECTORS = ['[data-testid="search-listing-subtitle"]', '[data-testid="search-listing-title"] p']
PRICE_SELECTORS = ['[data-testid="search-listing-price"]', '[data-testid*="price"]']
SPECS_SELECTORS = ['ul[data-testid="search-listing-specs"] li', '[data-testid*="specs"] li']

PRICE_RE = re.compile(r"£\s?(\d{1,3}(?:,\d{3})+|\d+)")
MONTHLY_RE = re.compile(r"^\s*(?:p/?m|/\s?mo|per month|a month|pcm|monthly)", re.I)
YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-4]\d)\b")
MILES_RE = re.compile(r"(\d{1,3}(?:,\d{3})+|\d+)\s*miles\b(?!\s*away)", re.I)
LOCATION_RE = re.compile(r"([A-Z][A-Za-z'.-]+(?:[ -][A-Z][A-Za-z'.-]+){0,3})\s*\(\s*(\d+(?:\.\d+)?)\s*miles?\s*\)")
DISTANCE_RE = re.compile(r"\(?(\d+(?:\.\d+)?)\s*miles?\)?\s*away|\((\d+(?:\.\d+)?)\s*miles?\)", re.I)
FSH_RE = re.compile(r"\bfull\s+(?:dealer\s+|manufacturer\s+)?service\s+history\b|\bF\.?S\.?H\b", re.I)
SERVICE_KV_RE = re.compile(r"\bservice\s+history[\s:|]*(full|part(?:ial)?|none|no)\b", re.I)
PART_SERVICE_RE = re.compile(r"\b(?:part(?:ial)?|some)\s+service\s+history\b|\bno\s+service\s+history\b", re.I)
WRITE_OFF_RE = re.compile(r"\bcat(?:egory)?\.?\s*([ABCDNS])\b(?!\w)", re.I)
NO_WRITE_OFF_RE = re.compile(
    r"\bnot\s+(?:been\s+)?(?:recorded\s+as\s+)?written[\s-]off\b|\bwritten[\s-]off\s*:?\s*no\b|\bno\s+write[\s-]off\b", re.I
)
OWNERS_RE = re.compile(
    r"\b(?:previous\s+)?owners?[\s:|]*(\d{1,2})\b|\b(\d{1,2})\s+(?:previous\s+)?owners?\b", re.I
)
PRIVATE_RE = re.compile(r"\bprivate\s+(?:seller|sale|advert)\b", re.I)
DEALER_RE = re.compile(r"\b(?:trade\s+seller|dealer(?:ship)?|dealer\s+rating|customer\s+reviews?|\d+(?:\.\d)?\s+stars?)\b", re.I)
LISTING_ID_RE = re.compile(r"/car-details/(\d+)")
PAGES_RE = re.compile(r"Page\s+\d+\s+of\s+([\d,]+)", re.I)
RESULT_COUNT_RE = re.compile(r"\b([1-9]\d{0,2}(?:,\d{3})*|[1-9]\d*)\s+(?:cars?|results?)\s+(?:found|available|for sale)", re.I)
# Longest names first so "Petrol Plug-in Hybrid" wins over "Petrol".
FUEL_RE = re.compile(
    r"\b(" + "|".join(re.escape(f) for f in sorted(FUEL_TYPES, key=len, reverse=True)) + r")\b",
    re.I,
)


def _text(el: Tag | None) -> str | None:
    if el is None:
        return None
    t = " ".join(el.get_text(" ", strip=True).split())
    return t or None


def _first(card: Tag, selectors: list[str]) -> Tag | None:
    for sel in selectors:
        el = card.select_one(sel)
        if el is not None and _text(el):
            return el
    return None


def _to_int(s: str) -> int:
    return int(s.replace(",", ""))


def find_cards(soup: BeautifulSoup) -> list[Tag]:
    """Return one element per real listing (ads and promos without a car-details link are dropped)."""
    for sel in CARD_SELECTORS:
        cards = [c for c in soup.select(sel) if c.select_one(DETAILS_LINK)]
        if cards:
            return cards
    # Fallback: group car-details links by their nearest list item / article.
    cards: list[Tag] = []
    seen: set[int] = set()
    for a in soup.select(DETAILS_LINK):
        card = a.find_parent(["li", "article"]) or a.parent
        if card is not None and id(card) not in seen:
            seen.add(id(card))
            cards.append(card)
    return cards


def parse_price(card: Tag) -> int | None:
    el = _first(card, PRICE_SELECTORS)
    candidates = [_text(el)] if el else []
    candidates.append(card.get_text(" ", strip=True))
    for text in candidates:
        for m in PRICE_RE.finditer(text or ""):
            if MONTHLY_RE.match(text[m.end():]):
                continue  # skip finance figures like "£199 p/m"
            return _to_int(m.group(1))
    return None


def parse_card(card: Tag, base_url: str = BASE_URL) -> Listing:
    link = card.select_one(DETAILS_LINK)
    url = listing_id = None
    if link is not None and link.get("href"):
        full = urljoin(base_url, link["href"])
        url = full.split("?")[0]
        m = LISTING_ID_RE.search(url)
        listing_id = m.group(1) if m else None

    title = _text(_first(card, TITLE_SELECTORS)) or _text(link)
    subtitle = _text(_first(card, SUBTITLE_SELECTORS))

    spec_items = [t for t in (_text(li) for sel in SPECS_SELECTORS for li in card.select(sel)) if t]
    spec_text = " | ".join(spec_items) if spec_items else card.get_text(" ", strip=True)

    year_m = YEAR_RE.search(spec_text)
    miles_m = MILES_RE.search(spec_text)
    fuel_m = FUEL_RE.search(spec_text)
    fuel = None
    if fuel_m:
        fuel = next(f for f in FUEL_TYPES if f.lower() == fuel_m.group(1).lower())

    extras = parse_extras(card.get_text(" | ", strip=True))
    return Listing(
        **extras,
        listing_id=listing_id,
        title=title,
        subtitle=subtitle,
        price_gbp=parse_price(card),
        year=int(year_m.group(1)) if year_m else None,
        mileage=_to_int(miles_m.group(1)) if miles_m else None,
        fuel_type=fuel,
        url=url,
    )


def parse_extras(text: str, is_details_page: bool = False) -> dict:
    """Service history, write-off category, owners, seller type and distance from free text.

    On a search card, a field that isn't mentioned stays blank (unknown). On a listing
    page (is_details_page=True), a missing FSH or write-off mention is recorded as
    "N" / "None declared", because those pages list them when they apply.
    """
    out: dict = {}
    kv = SERVICE_KV_RE.search(text)
    if kv:
        out["full_service_history"] = "Y" if kv.group(1).lower() == "full" else "N"
    elif FSH_RE.search(text):
        out["full_service_history"] = "Y"
    elif PART_SERVICE_RE.search(text) or is_details_page:
        out["full_service_history"] = "N"

    cat = WRITE_OFF_RE.search(text)
    if cat:
        out["write_off_category"] = f"Cat {cat.group(1).upper()}"
    elif NO_WRITE_OFF_RE.search(text) or is_details_page:
        out["write_off_category"] = "None declared"

    owners = OWNERS_RE.search(text)
    if owners:
        out["previous_owners"] = int(owners.group(1) or owners.group(2))

    if PRIVATE_RE.search(text):
        out["seller_type"] = "Private"
    elif DEALER_RE.search(text):
        out["seller_type"] = "Dealer"

    loc = LOCATION_RE.search(text)
    dist = DISTANCE_RE.search(text)
    if loc:
        out["seller_location"] = loc.group(1)
        out["distance_miles"] = float(loc.group(2))
    elif dist:
        out["distance_miles"] = float(dist.group(1) or dist.group(2))
    return out


DETAIL_FIELDS = ("full_service_history", "write_off_category", "previous_owners", "seller_type")


def needs_details(l: Listing) -> bool:
    return l.url is not None and any(getattr(l, f) is None for f in DETAIL_FIELDS)


def apply_details(l: Listing, html: str) -> int:
    """Fill blank fields from a listing page. Returns how many fields the page gave a real value for."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text(" | ", strip=True)
    found = parse_extras(text)  # what the page actually mentions
    filled = parse_extras(text, is_details_page=True)
    for k, v in filled.items():
        if getattr(l, k) is None:
            setattr(l, k, v)
    l.details_checked = "Y"
    return sum(1 for k in DETAIL_FIELDS if k in found)


def parse_total_pages(soup: BeautifulSoup) -> int | None:
    el = soup.select_one('[data-testid="pagination-show"]')
    for text in (_text(el), soup.get_text(" ", strip=True)):
        m = PAGES_RE.search(text or "")
        if m:
            return _to_int(m.group(1))
    return None


def detect_block(html: str, title: str = "") -> str | None:
    """Return the matched marker if the page looks like a block/challenge page."""
    soup = BeautifulSoup(html, "html.parser")
    if find_cards(soup):
        return None  # real results on the page; ignore stray words like "captcha" in scripts
    page_title = title or (soup.title.get_text(" ", strip=True) if soup.title else "")
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    body = soup.get_text(" ", strip=True)
    # "This site is protected by reCAPTCHA" sits on many normal pages with an enquiry form.
    body = re.sub(r"protected by recaptcha|recaptcha (?:privacy|terms)", " ", body, flags=re.I)
    lowered_title = page_title.lower()
    for marker in BLOCK_MARKERS:
        if marker in lowered_title:
            return marker
    if len(body) > BLOCK_PAGE_MAX_CHARS:
        return None  # a full page of content, not a challenge page
    lowered = body.lower()
    for marker in BLOCK_MARKERS:
        if marker in lowered:
            return marker
    return None


def check_parse_quality(listings: list[Listing], url: str) -> None:
    """Fail loudly when a key field is missing on every card: that means a selector broke."""
    if not listings:
        return
    for name in ("url", "title", "price_gbp"):
        if all(getattr(l, name) is None for l in listings):
            raise SelectorError(
                f"Found {len(listings)} listings on {url} but could not read '{name}' from any of them. "
                "Autotrader has probably changed its page layout: update the selectors near the top of "
                "auto_trader.py (see the snapshot saved in debug/)."
            )
    for name in ("year", "mileage", "fuel_type"):
        missing = sum(getattr(l, name) is None for l in listings)
        if missing == len(listings):
            log.warning("No '%s' found on any listing on %s; check SPECS_SELECTORS.", name, url)


def parse_results_page(html: str, url: str, base_url: str = BASE_URL) -> tuple[list[Listing], int | None]:
    soup = BeautifulSoup(html, "html.parser")
    cards = find_cards(soup)
    total = parse_total_pages(soup)
    if not cards:
        m = RESULT_COUNT_RE.search(soup.get_text(" ", strip=True))
        if m:
            raise SelectorError(
                f"The page says '{m.group(0)}' but no listing cards were found on {url}. "
                "Update CARD_SELECTORS in auto_trader.py (see the snapshot saved in debug/)."
            )
        return [], total
    listings = [parse_card(c, base_url) for c in cards]
    check_parse_quality(listings, url)
    return listings, total


# --------------------------------------------------------------------------- politeness

class Pacer:
    """Waits between page loads, with jitter, exponential backoff and a run-wide cap."""

    def __init__(self, delay: float, jitter: float, max_loads: int, max_backoff: float = 300.0):
        self.delay, self.jitter, self.max_loads, self.max_backoff = delay, jitter, max_loads, max_backoff
        self.loads = 0
        self._last = 0.0

    def wait(self, failures: int = 0) -> None:
        if self.loads >= self.max_loads:
            raise LoadLimitReached(f"Reached --max-page-loads ({self.max_loads}).")
        target = self.delay + random.uniform(0, self.jitter)
        if failures:
            target = min(self.max_backoff, target * (2 ** failures))
            log.info("Backing off %.0f s after %d failure(s).", target, failures)
        remaining = target - (time.monotonic() - self._last)
        if self._last and remaining > 0:
            time.sleep(remaining)
        self._last = time.monotonic()
        self.loads += 1


def check_robots(base_url: str, sample_url: str) -> float | None:
    """Exit if robots.txt disallows the search path. Returns any Crawl-delay it sets."""
    robots_url = urljoin(base_url, "/robots.txt")
    rp = robotparser.RobotFileParser()
    rp.set_url(robots_url)
    req = urllib.request.Request(robots_url, headers={"User-Agent": "Mozilla/5.0 (robots check)"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            rp.parse(resp.read().decode("utf-8", "replace").splitlines())
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            sys.exit(f"robots.txt at {robots_url} returned {e.code}; treating the site as off-limits.")
        log.warning("robots.txt returned HTTP %s; no rules to apply.", e.code)
        return None
    except OSError as e:
        sys.exit(f"Could not fetch {robots_url} ({e}). Not scraping without checking it.")
    if not rp.can_fetch("*", sample_url):
        sys.exit(
            f"robots.txt at {robots_url} disallows {urlparse(sample_url).path} for generic crawlers. Stopping."
        )
    delay = rp.crawl_delay("*")
    log.info("robots.txt allows %s%s.", urlparse(sample_url).path, f" (crawl-delay {delay}s)" if delay else "")
    return float(delay) if delay else None


# --------------------------------------------------------------------------- browser

def make_driver(browser: str, headless: bool, binary: str | None):
    from selenium import webdriver

    if browser == "firefox":
        opts = webdriver.FirefoxOptions()
        if headless:
            opts.add_argument("-headless")
        if binary:
            opts.binary_location = binary
        driver = webdriver.Firefox(options=opts)
    else:
        opts = webdriver.ChromeOptions()
        if headless:
            opts.add_argument("--headless=new")
        opts.add_argument("--no-sandbox")
        if binary:
            opts.binary_location = binary
        driver = webdriver.Chrome(options=opts)
    driver.set_page_load_timeout(60)
    if not headless:
        driver.set_window_size(1400, 1000)
    return driver


def load(driver, url: str) -> str:
    from selenium.webdriver.support.wait import WebDriverWait

    driver.get(url)
    WebDriverWait(driver, 30).until(lambda d: d.execute_script("return document.readyState") == "complete")
    time.sleep(1.5)  # let client-side rendering settle
    return driver.page_source


# --------------------------------------------------------------------------- scraping

def search_url(base_url: str, postcode: str, make: str, fuel: str, year_from, year_to, page: int) -> str:
    params = {"postcode": postcode, "make": make, "fuel-type": fuel}
    if str(year_from).strip():
        params["year-from"] = year_from
    if str(year_to).strip():
        params["year-to"] = year_to
    if page > 1:
        params["page"] = page
    return f"{urljoin(base_url, SEARCH_PATH)}?{urlencode(params)}"


class Writer:
    def __init__(self, path: Path):
        self.path = path
        self.seen: set[str] = set()
        self.count = 0
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        if not new:
            with path.open(newline="", encoding="utf-8") as f:
                self.seen = {r["listing_id"] or r["url"] for r in csv.DictReader(f)}
        self._f = path.open("a", newline="", encoding="utf-8")
        self._w = csv.DictWriter(self._f, fieldnames=CSV_FIELDS)
        if new:
            self._w.writeheader()

    @staticmethod
    def key(r: Listing) -> str:
        return r.listing_id or r.url or f"{r.title}|{r.price_gbp}|{r.year}|{r.mileage}"

    def is_new(self, r: Listing) -> bool:
        return self.key(r) not in self.seen

    def write(self, rows: list[Listing]) -> int:
        added = 0
        for r in rows:
            key = self.key(r)
            if key in self.seen:
                continue
            self.seen.add(key)
            self._w.writerow(asdict(r))
            added += 1
        self._f.flush()
        self.count += added
        return added

    def close(self):
        self._f.close()


def snapshot(html: str, name: str) -> Path:
    p = Path("debug") / f"{datetime.now():%Y%m%d_%H%M%S}_{re.sub(r'[^A-Za-z0-9]+', '_', name)[:60]}.html"
    p.parent.mkdir(exist_ok=True)
    p.write_text(html, encoding="utf-8")
    return p


def fetch_page(driver, pacer: Pacer, url: str, max_retries: int) -> str:
    """Load a page with backoff on errors. Raises BlockedError on a block page."""
    failures = 0
    while True:
        pacer.wait(failures)
        log.info("GET %s", url)
        try:
            html = load(driver, url)
        except Exception as e:  # timeouts, connection resets, browser errors
            failures += 1
            log.warning("Load failed (%s/%s) for %s: %s", failures, max_retries, url, str(e).splitlines()[0])
            if failures >= max_retries:
                raise
            continue
        marker = detect_block(html, driver.title or "")
        if marker:
            path = snapshot(html, "blocked")
            raise BlockedError(f"Page looks like a block or bot check ('{marker}'): {url}. Saved {path}.")
        return html


class DetailStats:
    pages = 0
    empty_streak = 0


def fetch_details(driver, pacer, args, listings: list[Listing]) -> None:
    """Visit listing pages for fields the search card didn't show. Uses the same pacing and cap."""
    for l in listings:
        html = fetch_page(driver, pacer, l.url, args.max_retries)
        found = apply_details(l, html)
        DetailStats.pages += 1
        DetailStats.empty_streak = 0 if found else DetailStats.empty_streak + 1
        log.debug("Details %s: %s field(s) found", l.url, found)
        if DetailStats.empty_streak >= 10:
            path = snapshot(html, "details_no_fields")
            raise SelectorError(
                "10 listing pages in a row showed no service history, owners, write-off or seller info. "
                f"The listing page layout has probably changed; see {path} and the regexes near the top "
                "of auto_trader.py."
            )


def scrape_search(driver, pacer, writer, args, postcode, make, fuel, year_from, year_to, start_page) -> None:
    page, total = max(1, int(start_page)), None
    while True:
        url = search_url(args.base_url, postcode, make, fuel, year_from, year_to, page)
        html = fetch_page(driver, pacer, url, args.max_retries)
        try:
            listings, found_total = parse_results_page(html, url, args.base_url)
        except SelectorError:
            snapshot(html, f"{make}_{fuel}_p{page}")
            raise
        if total is None:
            total = min(found_total or 1, SITE_MAX_PAGES, page - 1 + args.max_pages)
            log.info("%s / %s: %s page(s) to fetch", make, fuel, total - page + 1)
        if not listings:
            if page == int(start_page) and args.save_empty:
                snapshot(html, f"empty_{make}_{fuel}")
            log.info("No listings on page %s; moving on.", page)
            return
        stamp = datetime.now().isoformat(timespec="seconds")
        for l in listings:
            l.search_postcode, l.search_make, l.search_fuel, l.page, l.scraped_at = postcode, make, fuel, page, stamp
        try:
            if args.details:
                fetch_details(driver, pacer, args, [l for l in listings if writer.is_new(l) and needs_details(l)])
        finally:
            added = writer.write(listings)  # keep this page's rows even if the run stops mid-way
        log.info("Page %s/%s: %s listings, %s new (total %s)", page, total, len(listings), added, writer.count)
        if page >= total:
            return
        page += 1


def load_makes(path: Path, override: str | None) -> list[str]:
    if override:
        return [m.strip() for m in override.split(",") if m.strip()]
    return [e["displayName"] for e in json.loads(path.read_text(encoding="utf-8"))]


def load_config(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        rows = [{k.strip(): (v or "").strip() for k, v in r.items()} for r in csv.DictReader(f)]
    rows = [r for r in rows if r.get("PostalCode")]
    if not rows:
        sys.exit(f"No rows with a PostalCode in {path}.")
    return rows


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default="autotrader_config.csv", help="CSV: PostalCode,PageNumber,year-from,year-to")
    p.add_argument("--makes-file", default="make.json", help="JSON list of {displayName: ...}")
    p.add_argument("--makes", help="Comma-separated makes; overrides --makes-file")
    p.add_argument("--fuels", help=f"Comma-separated fuel types (default: all {len(FUEL_TYPES)})")
    p.add_argument("--output", help="CSV to append to (default: output/autotrader_<timestamp>.csv)")
    p.add_argument("--xlsx", action="store_true", help="Also write an .xlsx copy at the end (needs openpyxl)")
    p.add_argument("--max-pages", type=int, default=SITE_MAX_PAGES, help="Max result pages per search")
    p.add_argument("--max-page-loads", type=int, default=300, help="Stop the run after this many page loads")
    p.add_argument("--delay", type=float, default=6.0, help="Minimum seconds between page loads")
    p.add_argument("--jitter", type=float, default=4.0, help="Extra random 0..N seconds added to each wait")
    p.add_argument("--max-retries", type=int, default=3, help="Attempts per page before stopping the run")
    p.add_argument("--browser", choices=["firefox", "chrome"], default="firefox")
    p.add_argument("--browser-binary", help="Path to the browser executable, if not the default install")
    p.add_argument("--headless", action="store_true", help="Run the browser without a window")
    p.add_argument(
        "--details",
        action="store_true",
        help="Visit each new listing's page to fill service history, write-off, owners and seller type "
        "when the search card doesn't show them. Uses many more page loads (about 1 per listing).",
    )
    p.add_argument("--save-empty", action="store_true", help="Save HTML of searches with no results to debug/")
    p.add_argument("--base-url", default=BASE_URL, help=argparse.SUPPRESS)  # for testing against a mock site
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler("scraper.log", encoding="utf-8")],
    )
    config = load_config(Path(args.config))
    makes = load_makes(Path(args.makes_file), args.makes)
    fuels = [f.strip() for f in args.fuels.split(",")] if args.fuels else FUEL_TYPES
    unknown = [f for f in fuels if f not in FUEL_TYPES]
    if unknown:
        sys.exit(f"Unknown fuel type(s): {unknown}. Choose from {FUEL_TYPES}.")

    first = config[0]
    crawl_delay = check_robots(
        args.base_url, search_url(args.base_url, first["PostalCode"], makes[0], fuels[0], "", "", 1)
    )
    delay = max(args.delay, crawl_delay or 0)
    searches = len(config) * len(makes) * len(fuels)
    log.info(
        "%s search(es); waiting %.1f-%.1f s between pages; stopping after %s page loads.",
        searches, delay, delay + args.jitter, args.max_page_loads,
    )

    out = Path(args.output or f"output/autotrader_{datetime.now():%Y-%m-%d_%H-%M-%S}.csv")
    driver = make_driver(args.browser, args.headless, args.browser_binary)
    writer = Writer(out)
    pacer = Pacer(delay, args.jitter, args.max_page_loads)
    code = 0
    try:
        for row in config:
            for make in makes:
                for fuel in fuels:
                    scrape_search(
                        driver, pacer, writer, args, row["PostalCode"], make, fuel,
                        row.get("year-from", ""), row.get("year-to", ""), row.get("PageNumber") or 1,
                    )
        log.info("Finished all searches.")
    except LoadLimitReached as e:
        log.warning("%s Saved what was collected so far.", e)
    except BlockedError as e:
        log.error("Stopping: %s", e)
        code = 2
    except SelectorError as e:
        log.error("Stopping: %s", e)
        code = 3
    except KeyboardInterrupt:
        log.warning("Interrupted. Saved what was collected so far.")
        code = 130
    except Exception as e:
        log.exception("Stopping after repeated errors: %s", e)
        code = 1
    finally:
        writer.close()
        try:
            driver.quit()
        except Exception:
            pass
    log.info("%s listings written to %s (%s page loads).", writer.count, out, pacer.loads)
    if args.xlsx and writer.count:
        import pandas as pd

        xlsx = out.with_suffix(".xlsx")
        pd.read_csv(out).to_excel(xlsx, index=False)
        log.info("Excel copy written to %s", xlsx)
    return code


if __name__ == "__main__":
    sys.exit(main())
