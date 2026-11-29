"""Reads the cars out of an Autotrader alert email.

The parser works from the email alone. It never requests a link, because the links point at Autotrader
listing pages (or at a click-tracking redirect to them), which robots.txt blocks.

Each car in an alert is found by its listing link: the link (after undoing any URL encoding a click
tracker adds) contains /car-details/<id>. The card around the link is the largest block that holds no
other car's link, and the car's details are read from that block's text.
"""
from __future__ import annotations

import email
import email.policy
import hashlib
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
    return cars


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


def _record(lid: str, text: str, title: str | None, subtitle: str | None, price: int | None) -> CarRecord:
    year_m = at.YEAR_RE.search(text)
    miles_m = at.MILES_RE.search(text)
    fuel_m = at.FUEL_RE.search(text)
    fuel = next((f for f in at.FUEL_TYPES if fuel_m and f.lower() == fuel_m.group(1).lower()), None)
    make, model = split_title(title)
    extras = {k: v for k, v in at.parse_extras(text).items() if k in CarRecord.__dataclass_fields__}
    return CarRecord(
        site="autotrader",
        site_listing_id=lid,
        url=CANONICAL.format(lid),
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
    lines = [" ".join(line.split()) for line in text.splitlines()]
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
