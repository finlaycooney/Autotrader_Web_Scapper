"""Car & Classic (www.carandclassic.com): classifieds and auctions.

Not checked: the site refused every request from the cloud on 2026-11-29, so its robots.txt, search URLs
and page layout are unverified. The tracker checks robots.txt before every page, so if it disallows
these pages nothing is loaded.

What is known from search-engine results:
- Classified adverts: /car/C1234567 (older ones /l/C1234567). The C-number is the listing ID.
- Auctions: /auctions/<year-make-model-code>, e.g. /auctions/2008-aston-martin-db9-8qEXP8.
- Model pages exist in the form /us/aston-martin/db9/year/2015, so /aston-martin/db9 is the guessed
  default search. Pasting a search URL from your browser as `url` is safer.
"""
from __future__ import annotations

import re

from .base import CarRecord
from .generic import CardSite


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


class CarAndClassic(CardSite):
    name = "carandclassic"
    default_base_url = "https://www.carandclassic.com"
    listing_re = re.compile(r"carandclassic\.com/(?:car|l)/(C\d+)|carandclassic\.com/auctions/([a-z0-9]+(?:-[a-zA-Z0-9]+)+)")
    page_param = "page"

    def listing_id_from_url(self, url: str) -> str | None:
        m = self.listing_re.search(url or "")
        if not m:
            return None
        return m.group(1) or f"auction-{m.group(2)}"

    def build_search(self, search: dict):
        make, model = search.get("make") or self.make_default, search.get("model")
        path = f"/{slug(make)}" + (f"/{slug(model)}" if model else "")
        return path, [(k, str(v)) for k, v in (search.get("extra_params") or {}).items()]

    def parse_card(self, lid: str, url: str, card) -> CarRecord:
        rec = super().parse_card(lid, url, card)
        if lid.startswith("auction-"):
            rec.raw["auction"] = True
            text = card.get_text(" | ", strip=True)
            if re.search(r"winning bid|sold", text, re.I):
                rec.raw["status"] = "sold"
                rec.subtitle = "Sold at auction"
        return rec
