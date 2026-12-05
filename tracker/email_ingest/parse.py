"""Reads the cars out of an Autotrader alert email.

The parser works from the email alone. It never requests a link, because the links point at Autotrader
listing pages (or at a click-tracking redirect to them), which robots.txt blocks.

Each car in an alert is found by its listing link: the link (after undoing any URL encoding a click
tracker adds) contains /car-details/<id>. The card around the link is the largest block that holds no
other car's link, and the car's details are read from that block's text.

Since late 2026 Autotrader's saved-search emails ("Brand-new adverts that match your saved search") send every
link through an opaque click tracker (clicks.autotrader.co.uk/f/a/...), so no listing ID is in the email at all.
For those, each car is found by a link whose text starts with a car make and is followed by a price, and the
car is keyed by its photo's file hash on m.atcdn.co.uk (the same car keeps the same photo across emails).
"""
from __future__ import annotations

import email
import email.policy
import hashlib
from html import unescape
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from urllib.parse import parse_qsl, unquote, urlparse

from bs4 import BeautifulSoup, Tag

import auto_trader as at

from ..sites.autotrader import MULTI_WORD_MAKES, split_title
from ..sites.base import CarRecord

CANONICAL = "https://www.autotrader.co.uk/car-details/{}"
# Car photo on Autotrader's image CDN: .../a/media/{resize}/<hash>.jpg or .../a/media/w480h360/<hash>.jpg
MEDIA_RE = re.compile(r"atcdn\.co\.uk/a/media/(?:[^/?#]+/)*?([0-9a-f]{16,})", re.I)
# "Aston Martin DB9 5.9 Coupe 2dr ..." splits before the engine size into title and subtitle.
ENGINE_SPLIT = re.compile(r"\s(?=\d\.\d\b)")
# Where a car's card ends in the newer emails.
CARD_END = re.compile(r"^(?:view\s+advert|view\s+car|button:|save)\b", re.I)
NO_ID_PREFIX = "email-"

# "was £36,995", "previously £36,995"
WAS_RE = re.compile(r"\b(?:was|previously|from)\s*:?\s*£\s?(\d{1,3}(?:,\d{3})+|\d+)", re.I)
# "reduced by £1,000", "£1,000 price drop", "down £1,000", "price drop of £1,000", "save £1,000"
DROP_RE = re.compile(
    r"(?:reduced\s+by|price\s+drop(?:ped)?\s+(?:of|by)|dropped\s+by|down\s+by|down|save|saving)\s*:?\s*£\s?(\d{1,3}(?:,\d{3})+|\d+)"
    r"|£\s?(\d{1,3}(?:,\d{3})+|\d+)\s+(?:price\s+drop|reduction|less|off|cheaper)",
    re.I,
)
PRICE_DROP_WORDS = re.compile(r"\bprice\s+(?:drop|reduc|change|cut)|\breduced\b|\bnow\s+£", re.I)
# Text that is never a car's title.
NOT_TITLE = re.compile(
    r"^(?:view|see|open|more|details|new|price|was|now|reduced|great|good|fair|high|low|lower|deal|save|"
    r"\d|£|unsubscribe|manage|your|we |you|hi |hello|dear|car details|image|a new|new car|match)",
    re.I,
)


def _known_makes() -> list[str]:
    import json
    from pathlib import Path

    makes = set(MULTI_WORD_MAKES)
    try:
        data = json.loads((Path(at.__file__).parent / "make.json").read_text())
        makes |= {m["displayName"] for m in data if m.get("displayName")}
    except (OSError, ValueError, TypeError):
        pass
    return sorted(makes, key=len, reverse=True)


KNOWN_MAKES = _known_makes()


def _starts_with_make(s: str) -> bool:
    low = s.lower()
    return any(low == m.lower() or low.startswith(m.lower() + " ") for m in KNOWN_MAKES)


@dataclass
class AlertCar:
    record: CarRecord
    was_price_gbp: int | None = None  # the price before a drop, when the email says it
    link: str | None = None           # the link exactly as it appears in the email (may be a click tracker)
    text: str = ""                    # the card's text, kept for debugging


@dataclass
class ParsedAlert:
    message_id: str
    sender: str
    subject: str
    received_at: datetime | None
    cars: list[AlertCar] = field(default_factory=list)
    price_alert: bool = False  # the email is about price changes rather than new cars


def load_message(raw: bytes) -> EmailMessage:
    return email.message_from_bytes(raw, policy=email.policy.default)


def message_id(msg: EmailMessage) -> str:
    mid = (msg.get("Message-ID") or "").strip()
    if mid:
        return mid
    digest = hashlib.sha1(msg.as_bytes()).hexdigest()
    return f"<sha1-{digest}>"


def received_at(msg: EmailMessage) -> datetime | None:
    try:
        d = parsedate_to_datetime(msg.get("Date"))
    except (TypeError, ValueError):
        return None
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def bodies(msg: EmailMessage) -> tuple[str | None, str | None]:
    html = text = None
    for part in msg.walk():
        if part.is_multipart() or part.get_content_disposition() == "attachment":
            continue
        ctype = part.get_content_type()
        try:
            content = part.get_content()
        except (LookupError, ValueError):
            content = part.get_payload(decode=True).decode("utf-8", "replace")
        if ctype == "text/html" and html is None:
            html = content
        elif ctype == "text/plain" and text is None:
            text = content
    return html, text


def listing_id_from_link(href: str | None) -> str | None:
    """Autotrader listing ID from a link, looking inside click-tracker URLs without following them."""
    if not href:
        return None
    seen = set()
    candidates = [href]
    while candidates:
        h = candidates.pop()
        if h in seen or len(seen) > 20:
            continue
        seen.add(h)
        m = at.LISTING_ID_RE.search(h)
        if m:
            return m.group(1)
        dec = unquote(h)
        if dec != h:
            candidates.append(dec)
        # a tracker may carry the target URL in a query parameter
        for _, v in parse_qsl(urlparse(h).query):
            if "car-details" in v or "%2F" in v or "/" in v:
                candidates.append(v)
    return None


def parse_alert(raw: bytes | EmailMessage) -> ParsedAlert:
    msg = raw if isinstance(raw, EmailMessage) else load_message(raw)
    html, text = bodies(msg)
    parsed = ParsedAlert(
        message_id=message_id(msg),
        sender=parseaddr(msg.get("From") or "")[1].lower(),
        subject=str(msg.get("Subject") or ""),
        received_at=received_at(msg),
    )
    if html:
        parsed.cars = cars_from_html(html)
    if not parsed.cars and text:
        parsed.cars = cars_from_text(text)
    parsed.price_alert = bool(PRICE_DROP_WORDS.search(parsed.subject)) or any(c.was_price_gbp for c in parsed.cars)
    return parsed


# ---------------------------------------------------------------------------------------------- HTML


def cars_from_html(html: str) -> list[AlertCar]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "head", "noscript"]):
        tag.decompose()
    links: dict[str, list[Tag]] = {}
    for a in soup.find_all("a", href=True):
        lid = listing_id_from_link(a["href"])
        if lid:
            links.setdefault(lid, []).append(a)
    cars = []
    for lid, anchors in links.items():
        card = _card_for(anchors, set(links) - {lid})
        cars.append(_car_from_block(lid, card, anchors))
    return cars or _cars_without_ids(soup)


def _cars_without_ids(soup: BeautifulSoup) -> list[AlertCar]:
    """Cars in an email whose links carry no listing ID (see the module docstring)."""
    body = soup.body or soup
    segs = _segments(body)
    items: list[tuple[str, Tag, str]] = []  # title links and car photos, in document order
    for el in body.find_all(["a", "img"]):
        if el.name == "a" and el.get("href"):
            t = " ".join(el.get_text(" ", strip=True).split())
            if t and "£" not in t and len(t) <= 160 and _starts_with_make(t):
                items.append(("title", el, t))
        elif el.name == "img":
            m = MEDIA_RE.search(el.get("src") or "")
            if m:
                items.append(("photo", el, m.group(1).lower()))

    # Each title's card: the text after it up to "View advert" or the next title. A link to the saved search
    # ("aston martin db9") also starts with a make, but has no price in its card, so it is left out.
    titles = [i for i, it in enumerate(items) if it[0] == "title"]
    pos, found = 0, []
    for i in titles:
        text = items[i][2]
        try:
            at_seg = segs.index(text, pos)
        except ValueError:
            continue
        pos = at_seg + 1
        found.append((i, at_seg))
    accepted = []
    for k, (i, at_seg) in enumerate(found):
        stop = found[k + 1][1] if k + 1 < len(found) else len(segs)
        block = []
        for seg in segs[at_seg + 1:min(stop, at_seg + 15)]:
            if CARD_END.match(seg):
                break
            block.append(seg)
        joined = " | ".join(block)
        price, was = _prices(joined)
        if price is None:
            continue
        accepted.append((i, block, joined, price, was))

    keep = {i for i, *_ in accepted}
    cars, seen = [], set()
    for i, block, joined, price, was in accepted:
        full = items[i][2]
        photo = _photo_for(items, i, keep)
        title, subtitle = _split_full_title(full)
        miles_m = at.MILES_RE.search(joined)
        key = photo or hashlib.sha1(f"{full}|{miles_m.group(1) if miles_m else ''}".encode()).hexdigest()
        lid = NO_ID_PREFIX + key[:20]
        if lid in seen:
            continue
        seen.add(lid)
        link = items[i][1].get("href")
        # The year is never in these cards; only look for one in the title, so a price like £2,015 isn't read as it.
        rec = _record(lid, f"{full} | {joined}", title, subtitle, price, url=link, year_text=full)
        rec.raw["listing_id_from"] = "photo" if photo else "title+mileage"
        cars.append(AlertCar(record=rec, was_price_gbp=was, link=link, text=f"{full} | {joined}"))
    return cars


def _split_full_title(full: str) -> tuple[str, str | None]:
    parts = ENGINE_SPLIT.split(full, maxsplit=1)
    return parts[0].strip(), (parts[1].strip() if len(parts) > 1 else None)


def _photo_for(items: list[tuple[str, Tag, str]], i: int, titles: set[int]) -> str | None:
    """The car photo nearest a title: the closest one before it, else after it, without crossing another car."""
    for rng in (range(i - 1, -1, -1), range(i + 1, len(items))):
        for j in rng:
            kind = items[j][0]
            if kind == "title" and j in titles:
                break
            if kind == "photo":
                return items[j][2]
    return None


def _ids_in(el: Tag) -> set[str]:
    return {lid for a in el.find_all("a", href=True) if (lid := listing_id_from_link(a["href"]))}


def _card_for(anchors: list[Tag], other_ids: set[str]) -> Tag:
    """The largest element around a car's links that doesn't hold another car's link."""
    node = anchors[0]
    best = node
    while node.parent is not None and node.parent.name not in ("[document]", "html", "body"):
        parent = node.parent
        if _ids_in(parent) & other_ids:
            break
        node = parent
        best = node
    return best


def _segments(el: Tag) -> list[str]:
    parts = [" ".join(s.split()) for s in el.get_text("\n", strip=True).split("\n")]
    return [p for p in parts if p]


def _car_from_block(lid: str, card: Tag, anchors: list[Tag]) -> AlertCar:
    segs = _segments(card)
    joined = " | ".join(segs)
    price, was = _prices(joined)

    link_texts = [" ".join(a.get_text(" ", strip=True).split()) for a in anchors]
    title, subtitle = _title_subtitle(link_texts + segs, segs)
    rec = _record(lid, joined, title, subtitle, price)
    return AlertCar(record=rec, was_price_gbp=was, link=anchors[0].get("href"), text=joined)


def _title_subtitle(candidates: list[str], segs: list[str]) -> tuple[str | None, str | None]:
    """Title: the first text that starts with a car make, else the first that looks like a name.
    Subtitle: the line after the title, when it's a description (engine, trim) rather than price or specs."""
    title = next((c for c in candidates if c and _starts_with_make(c) and "£" not in c), None)
    if title is None:
        title = next((c for c in candidates if c and _looks_like_title(c)), None)
    subtitle = None
    if title in segs:
        nxt = segs[segs.index(title) + 1:segs.index(title) + 2]
        if nxt and _looks_like_subtitle(nxt[0]):
            subtitle = nxt[0]
    return title, subtitle


def _looks_like_subtitle(s: str) -> bool:
    return (3 <= len(s) <= 120 and "£" not in s and not at.MILES_RE.search(s) and not at.YEAR_RE.match(s)
            and not re.match(r"(?:view|see|open|more|details)\b", s, re.I) and bool(re.search(r"[A-Za-z]{2}", s)))


def _looks_like_title(s: str) -> bool:
    if len(s) < 3 or len(s) > 90 or "£" in s or NOT_TITLE.match(s):
        return False
    if at.MILES_RE.search(s) or re.fullmatch(r"[\d\s|,.()a-z/-]*", s, re.I) and not re.search(r"[A-Z]", s):
        return False
    return bool(re.search(r"[A-Za-z]{2}", s))


def _prices(text: str) -> tuple[int | None, int | None]:
    """(asking price, previous price). The asking price is the first £ figure that isn't finance,
    a 'was' price or a drop amount."""
    skip: set[int] = set()
    was = None
    for m in WAS_RE.finditer(text):
        was = was or at._to_int(m.group(1))
        skip.add(m.start(1))
    drop = None
    for m in DROP_RE.finditer(text):
        g = 1 if m.group(1) else 2
        drop = drop or at._to_int(m.group(g))
        skip.add(m.start(g))
    price = None
    for m in at.PRICE_RE.finditer(text):
        if m.start(1) in skip or at.MONTHLY_RE.match(text[m.end():]):
            continue
        price = at._to_int(m.group(1))
        break
    if was is None and drop is not None and price is not None:
        was = price + drop
    if was is not None and price is not None and was <= price:
        was = None  # not a drop after all
    return price, was


def _record(lid: str, text: str, title: str | None, subtitle: str | None, price: int | None,
            url: str | None = None, year_text: str | None = None) -> CarRecord:
    year_m = at.YEAR_RE.search(text if year_text is None else year_text)
    miles_m = at.MILES_RE.search(text)
    fuel_m = at.FUEL_RE.search(text)
    fuel = next((f for f in at.FUEL_TYPES if fuel_m and f.lower() == fuel_m.group(1).lower()), None)
    make, model = split_title(title)
    extras = {k: v for k, v in at.parse_extras(text).items() if k in CarRecord.__dataclass_fields__}
    return CarRecord(
        site="autotrader",
        site_listing_id=lid,
        url=url or CANONICAL.format(lid),
        title=title,
        subtitle=subtitle,
        make=make,
        model=model,
        year=int(year_m.group(1)) if year_m else None,
        price_gbp=price,
        mileage=at._to_int(miles_m.group(1)) if miles_m else None,
        fuel=fuel,
        raw={"from": "email"},
        **extras,
    )


# ---------------------------------------------------------------------------------------------- text


def cars_from_text(text: str) -> list[AlertCar]:
    """Fallback for a plain-text alert: each listing link ends the block of lines that describe it."""
    lines = [" ".join(unescape(line).split()) for line in text.splitlines()]
    cars, block, seen = [], [], set()
    for line in lines:
        urls = re.findall(r"https?://\S+", line)
        lid = next((x for x in (listing_id_from_link(u.rstrip(">)]")) for u in urls) if x), None)
        stripped = re.sub(r"<?https?://\S+", "", line).strip()
        if stripped:
            block.append(stripped)
        if lid:
            if lid not in seen and block:
                seen.add(lid)
                joined = " | ".join(block)
                price, was = _prices(joined)
                title, subtitle = _title_subtitle(block, block)
                cars.append(AlertCar(_record(lid, joined, title, subtitle, price), was, urls[0], joined))
            block = []
    return cars
