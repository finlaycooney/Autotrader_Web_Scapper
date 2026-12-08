"""The cars being tracked, and how to tell which one an advert is.

Each car has words its adverts must mention (`match`), words that rule an advert out (`exclude`), a range of
model years, and an optional split used by the dashboard to tell versions apart (Coupe/Volante for the DB9,
B3/D3 and Saloon/Touring for the Alpinas, M Sport or not for the 335i, B8/B8.5 and Saloon/Avant for the
Audi S4, NC1/NC2/NC3 and soft top/Roadster Coupe for the MX-5 NC, NB1/NB2 for the MX-5 NB,
Series 1/Series 2 and R3 for the RX-8, the model (V40, XC60, ...) for the Volvo D4, and GG/GH/GJ/GL, MPS and Saloon/Hatchback/Estate for the
Mazda 6).

A saved search names its car with `car = "BMW 335i (F30)"`. The runner then keeps only the adverts that pass
that car's rules, and the dashboard files every car from that search under it. Cars that came in without a
search car (Autotrader alert emails, the browser extension) are sorted by their title instead.

The defaults below can be changed, or more cars added, with [[cars]] sections in tracker.toml:

    [[cars]]
    name = "BMW 335i (F30)"
    year_to = 2016                    # replaces just this field of the built-in definition
    exclude = ["gran turismo"]        # replaces the built-in exclude list
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Iterable

OTHER = "Other"


def _rx(pattern: str) -> re.Pattern:
    """A plain word or phrase matches as whole words ("335i" won't match "1335i"); anything else is a regex."""
    if re.fullmatch(r"[\w\s.-]+", pattern):
        words = r"\s*".join(re.escape(w) for w in pattern.split())
        return re.compile(rf"(?<![a-z0-9]){words}(?![a-z0-9])", re.I)
    return re.compile(pattern, re.I)


@dataclass
class Car:
    name: str
    match: list[str] = field(default_factory=list)       # any one of these must appear
    require: list[str] = field(default_factory=list)     # and all of these
    exclude: list[str] = field(default_factory=list)     # none of these may appear
    year_from: int | None = None
    year_to: int | None = None
    variants: dict[str, str] = field(default_factory=dict)  # label -> word/regex, first match wins (e.g. B3, D3)
    bodies: dict[str, str] = field(default_factory=dict)    # label -> word/regex, first match wins
    default_body: str = ""                                  # label when no body matches
    # Generations, oldest first: {"label": "E90", "match": r"\be9[0-3]\b", "year_from": 2007, "year_to": 2012}.
    # The chassis code in the title wins; otherwise the model year picks one.
    generations: list[dict] = field(default_factory=list)
    # [min, max] engine size in cc. An advert whose title leaves the model out ("BMW 3 Series") still matches when the
    # site gives an engine size in this range. Exclusions and years still apply.
    engine_cc: list[int] = field(default_factory=list)

    def _found(self, patterns: Iterable[str], hay: str) -> list[bool]:
        return [bool(_rx(p).search(hay)) for p in patterns]

    def matches_text(self, hay: str) -> bool:
        return (not self.match or any(self._found(self.match, hay))) and all(self._found(self.require, hay))

    def excluded(self, hay: str) -> bool:
        return any(self._found(self.exclude, hay))

    def year_ok(self, year) -> bool:
        if year is None or year != year:  # unknown (None or NaN) years are given the benefit of the doubt
            return True
        y = int(year)
        return (self.year_from is None or y >= self.year_from) and (self.year_to is None or y <= self.year_to)

    def engine_ok(self, cc) -> bool:
        return bool(self.engine_cc) and isinstance(cc, (int, float)) and self.engine_cc[0] <= cc <= self.engine_cc[1]

    def accepts(self, texts: Iterable, year=None, check_match: bool = True, engine_cc=None) -> bool:
        """Whether an advert is this car. `check_match=False` trusts the site's own model filter for the match words
        (useful where a site's card title leaves the model out), but still applies exclusions and years."""
        hay = haystack(texts)
        matched = not check_match or self.matches_text(hay) or self.engine_ok(engine_cc)
        return matched and not self.excluded(hay) and self.year_ok(year)

    def generation(self, texts: Iterable, year=None) -> str:
        hay = haystack(texts)
        for g in self.generations:
            if g.get("match") and _rx(g["match"]).search(hay):
                return g["label"]
        if year is not None and year == year:
            for g in self.generations:
                if (g.get("year_from") or 0) <= int(year) <= (g.get("year_to") or 9999):
                    return g["label"]
        return ""

    def split(self, texts: Iterable, year=None) -> str:
        """The label the dashboard uses to tell versions of this car apart, e.g. 'B3 F30', 'D3 E90' or 'Volante'."""
        texts = list(texts)
        hay = haystack(texts)
        variant = next((label for label, p in self.variants.items() if _rx(p).search(hay)), "")
        body = next((label for label, p in self.bodies.items() if _rx(p).search(hay)), self.default_body)
        return " ".join(x for x in (variant, self.generation(texts, year), body) if x) or self.name


def haystack(texts: Iterable) -> str:
    return " ".join(t for t in texts if isinstance(t, str))


OPEN_TOP = r"\b(volante|convertible|roadster|cabrio(let)?|spyder|spider)\b"

DEFAULT_CARS = [
    Car(
        name="Aston Martin DB9",
        match=["db9"],
        bodies={"Volante": OPEN_TOP},
        default_body="Coupe",
    ),
    # F30-era 335i: the 3 Series saloon (F30), Touring (F31) and Gran Turismo (F34) with the N55 straight six, sold
    # in the UK from 2012 until the 340i took over in late 2015 (a few first registered in 2016). Fin added the
    # Touring and GT on 2026-12-04. The E90/E92/E93 335i overlaps 2012-2013, so coupes and convertibles are ruled
    # out (the F30-era 2-door is the 435i), along with diesels and Alpinas. The E91 Touring is ruled out by name
    # where the title says so; otherwise only by year (it ended in 2012).
    Car(
        name="BMW 335i (F30)",
        match=["335i", r"\b335\b(?!\s*d)"],
        # Autotrader often says "2dr" rather than coupe/convertible (E92/E93); ActiveHybrid 3 is a different model.
        exclude=["335d", "coupe", "convertible", "cabrio",
                 r"\b2\s?dr\b", r"\b2[\s-]door\b", "activehybrid", "active hybrid", "hybrid",
                 "alpina", r"\be9[0-3]\b", r"\bf3[236]\b", r"\bg2[01]\b", "diesel",
                 r"\b(?:3[1-4][0-9]|m?1[2-4]0)(?!5)[id]\b(?<!335i)"],  # other models: 340i, 330i, 320d, M140i...
        year_from=2012,
        year_to=2016,
        engine_cc=[2975, 2985],  # the 335i's N55 is 2979 cc; the 340i's B58 is 2998 cc (one seller put 2990)
        variants={"M Sport": r"\bm\s?sport\b"},
        bodies={"Touring": r"\b(touring|estate|f31)\b", "GT": r"\b(gran\s?turismo|gt|f34)\b"},
        default_body="Saloon",
    ),
    # E90-era 335i: the E90 saloon and E91 Touring with the N54 (2006-2010) or N55 (2010-2012) straight six. Fin
    # added these on 2026-12-04 after looking at a 2009 E90. Coupes (E92) and convertibles (E93) are left out, as are
    # the 335d, hybrids and Alpinas. A 2012 car is filed as an F30 unless its title says E90/E91.
    Car(
        name="BMW 335i (E90)",
        match=["335i", r"\b335\b(?!\s*d)"],
        exclude=["335d", "coupe", "convertible", "cabrio", r"\b2\s?dr\b", r"\b2[\s-]door\b", "activehybrid",
                 "active hybrid", "hybrid", "alpina", r"\be9[23]\b", r"\bf3[0-6]\b", r"\bg2[01]\b", "diesel",
                 "gran turismo", r"\bgt\b", r"\b(?:3[1-4][0-9]|m?1[2-4]0)(?!5)[id]\b(?<!335i)"],
        year_from=2006,
        year_to=2012,
        engine_cc=[2975, 2985],  # N54 and N55 are both 2979 cc
        variants={"M Sport": r"\bm\s?sport\b"},
        bodies={"Touring": r"\b(touring|estate|e91)\b"},
        default_body="Saloon",
    ),
    # Alpina B3 and D3, every generation up to the F30/F31 (Fin, 2026-12-04: the older ones too, not the newer G20).
    # E36 B3 (1993-99), E46 B3/B3 S and D3 (1999-2006), E90-E93 B3 Biturbo/B3 S/GT3 and D3 (2005-2012), F30/F31
    # B3 Biturbo/B3 S and D3 Biturbo (2013-2019). The G20/G21 B3 and D3 S came in late 2019, so they're ruled out
    # by name where the title says G20/G21, and by year from 2020. B4/D4 are 4 Series.
    Car(
        name="Alpina B3/D3",
        match=[r"\b[bd]3(\s?s|\s?gt3?)?\b"],
        require=["alpina"],
        exclude=[r"\b[bd]4\b", r"\bg2[01]\b", r"\bd3\s?s\b"],
        year_to=2019,
        variants={"B3": r"\bb3", "D3": r"\bd3"},
        generations=[
            {"label": "E36", "match": r"\be36\b", "year_to": 1999},
            {"label": "E46", "match": r"\be46\b", "year_from": 2000, "year_to": 2005},
            {"label": "E90", "match": r"\be9[0-3]\b", "year_from": 2006, "year_to": 2012},
            {"label": "F30", "match": r"\bf3[01]\b", "year_from": 2013, "year_to": 2019},
        ],
    ),
    # Audi S4 B8 and B8.5: the 3.0 supercharged V6 (333 PS) saloon and Avant, 2009-2016 (Fin, 2026-12-06). The B8
    # facelift (B8.5) went on sale in the UK early in 2012. The B9 S4 that followed (from late 2016) has a 3.0 *turbo*
    # V6 and an 8-speed Tiptronic, while the B8 had S tronic or a manual, so "Tiptronic" rules out the odd 2016-plate
    # B9 the years let in. Older S4s (B5 2.7 biturbo, B6/B7 4.2 V8, the cabriolets), the RS4 and the diesel B9.5 are
    # left out. Titles often say "Audi A4 S4", which matches.
    Car(
        name="Audi S4 (B8)",
        match=["s4"],
        exclude=[r"\bb[5-7]\b", r"\bb9(\.5)?\b", "rs4", "rs 4", "2.7", "4.2", "v8", "biturbo", "cabriolet", "cabrio",
                 "convertible", "tdi", "diesel", r"\btip\s?tronic\b"],
        year_from=2009,
        year_to=2016,
        bodies={"Avant": r"\b(avant|estate|5\s?dr?)\b"},
        default_body="Saloon",
        generations=[
            {"label": "B8", "match": r"\bb8\b(?!\.5)", "year_from": 2009, "year_to": 2011},
            {"label": "B8.5", "match": r"\bb8\.5\b", "year_from": 2012, "year_to": 2016},
        ],
    ),
    # Mazda MX-5 NC (the third generation, "Mk3"): 2005-2015, 1.8 and 2.0, soft-top Roadster and the folding-hardtop
    # Roadster Coupe (RC) (Fin, 2026-12-06). NC1 to late 2008, the NC2 facelift ("Mk3.5") from 2009, the NC3 ("Mk3.75")
    # from late 2012. The NA/NB (1.6 and 1.8, to 2005) and the ND (1.5 and 2.0 SKYACTIV, and the RF, from late 2015)
    # are ruled out by name where the title says so, otherwise by year. Parkers files every NC as "MX-5 Convertible",
    # so "convertible" can't mark the soft top; PistonHeads tags the RC "Coupe" and the soft top "Convertible".
    Car(
        name="Mazda MX-5 (NC)",
        match=["mx-5", "mx5", r"\bmx\s5\b"],
        exclude=[r"\bn[abd]\d?\b", r"\bmk\s?[124]\b", r"\bmark\s?[124]\b", "1.5", "1.6", "skyactiv", "rf", "eunos",
                 r"\bse-?l\b", r"\bsport\s?nav\b", "launch edition"],  # ND-only trims (the NC3 has Sport Tech Nav)
        year_from=2005,
        year_to=2015,
        bodies={"Roadster Coupe": r"\b(roadster\s?coupe|coupe|rc|prht|power\s?retractable|retractable\s?hard\s?top)\b"},
        default_body="Roadster",
        generations=[
            {"label": "NC1", "match": r"\bnc\s?1\b", "year_from": 2005, "year_to": 2008},
            {"label": "NC2", "match": r"\b(nc\s?2|mk\s?3\.5)\b", "year_from": 2009, "year_to": 2012},
            {"label": "NC3", "match": r"\b(nc\s?3|mk\s?3\.75)\b", "year_from": 2013, "year_to": 2015},
        ],
    ),
    # Mazda MX-5 NB (the second generation, "Mk2"): 1998-2005, 1.6 and 1.8 (Fin, 2026-12-06). NB1 to 2000, the NB2
    # facelift ("Mk2.5", Parkers' "(01)" versions) from 2001. Nearly all are roadsters; the rare Japanese-market Coupe
    # is kept and split out. The NA (pop-up lamps, "Eunos", to early 1998) and the NC/ND (2.0, Roadster Coupe,
    # Powershift, RF, SKYACTIV) are ruled out by name where the title says so, otherwise by year. A 2005 1.8 with no
    # other clue passes both the NB and NC rules; the search it came from decides.
    Car(
        name="Mazda MX-5 (NB)",
        match=["mx-5", "mx5", r"\bmx\s5\b"],
        exclude=[r"\bn[acd]\d?\b", r"\bmk\s?[134]\b", r"\bmark\s?[134]\b", "1.5", "2.0", "2.0i", "skyactiv", "rf",
                 "eunos", "pop-up", "pop up", "roadster coupe", "powershift", r"\bse-?l\b", r"\bsport\s?nav\b"],
        year_from=1998,
        year_to=2005,
        bodies={"Coupe": r"\bcoupe\b"},
        default_body="Roadster",
        generations=[
            {"label": "NB1", "match": r"\bnb\s?1\b", "year_from": 1998, "year_to": 2000},
            {"label": "NB2", "match": r"\bnb\s?2\b|\bmk\s?2\.5\b|\(01\)", "year_from": 2001, "year_to": 2005},
        ],
    ),
    # Mazda RX-8: 2003-2012, the 1.3 twin-rotor Renesis coupe with four doors, 192 or 231 PS (Fin, 2026-12-06). UK sales
    # ended in 2010; the years run to 2012 for late registrations. Series 1 to 2008, the Series 2 facelift (and the R3)
    # from late 2008. Sites list the rotary as 1.3 or 2.6.
    Car(
        name="Mazda RX-8",
        match=["rx-8", "rx8", r"\brx\s8\b"],
        exclude=["rx-7", "rx7", "rx-vision"],
        year_from=2003,
        year_to=2012,
        variants={"R3": r"\br3\b"},
        generations=[
            {"label": "Series 1", "match": r"\b(series\s?1|s1)\b", "year_from": 2003, "year_to": 2008},
            {"label": "Series 2", "match": r"\b(series\s?2|s2|r3)\b", "year_from": 2009, "year_to": 2012},
        ],
    ),
    # Volvo D4: the 2.0 diesel badge across every Volvo model (Fin, 2026-12-07: "all", plus other Volvos as reference
    # data). The 5-cylinder D4 (2010-2014, also a 2.4 in the XC60/XC90/V70/S80) and the 4-cylinder Drive-E D4 (2014
    # on, Euro 6) until the B4 mild hybrid replaced it in 2020-2021. Alpina also sells a D4 (BMW 4 Series), so Alpina
    # and BMW are ruled out. Split by model; longer names come first so "V60 Cross Country" isn't filed as V60.
    Car(
        name="Volvo D4",
        match=[r"\bd4\b"],
        exclude=["alpina", "bmw", r"\bbiturbo\b", r"\b[bt][3-8]\b", r"\bd[235]\b"],
        year_from=2010,
        year_to=2021,
        variants={
            "V40 Cross Country": r"\bv40\s?(cross\s?country|cc)\b", "V60 Cross Country": r"\bv60\s?(cross\s?country|cc)\b",
            "V90 Cross Country": r"\bv90\s?(cross\s?country|cc)\b",
            **{m.upper(): rf"\b{m}\b" for m in ("v40", "s60", "v60", "v70", "xc60", "xc70", "xc90", "s80", "s90", "v90",
                                                "xc40")},
        },
    ),
    # Mazda 6: every generation (Fin, 2026-12-08, "add the mazda6"), petrol and diesel. GG 2002-2007 (with the MPS),
    # GH 2008-2012, GJ 2013-2017 and the GL facelift from 2018 until UK sales ended. Saloon, hatchback (GG/GH only)
    # and estate ("Tourer"). Sites write it "Mazda 6" or "Mazda6"; the 2025 electric Mazda 6e is a different car.
    Car(
        name="Mazda 6",
        match=["mazda 6"],  # also matches "Mazda6", but not "Mazda 6e" or "Mazda 626"
        exclude=[r"\b6e\b"],
        year_from=2002,
        variants={"MPS": r"\bmps\b"},
        bodies={"Estate": r"\b(estate|tourer|wagon)\b", "Hatchback": r"\bhatch(back)?\b", "Saloon": r"\b(saloon|4\s?dr)\b"},
        generations=[
            {"label": "GG", "match": r"\bgg\b", "year_from": 2002, "year_to": 2007},
            {"label": "GH", "match": r"\bgh\b", "year_from": 2008, "year_to": 2012},
            {"label": "GJ", "match": r"\bgj\b", "year_from": 2013, "year_to": 2017},
            {"label": "GL", "match": r"\bgl\b", "year_from": 2018, "year_to": None},
        ],
    ),
]


def load(raw: list[dict] | None) -> list[Car]:
    """The built-in cars, with any [[cars]] entries from tracker.toml merged in by name (or added)."""
    cars = {c.name: c for c in DEFAULT_CARS}
    known = set(Car.__dataclass_fields__)
    for entry in raw or []:
        entry = dict(entry)
        name = entry.get("name")
        if not name:
            raise ValueError("Each [[cars]] entry needs a name.")
        unknown = set(entry) - known
        if unknown:
            raise ValueError(f"[[cars]] '{name}': unknown field(s) {', '.join(sorted(unknown))}.")
        for key in ("match", "require", "exclude"):
            if isinstance(entry.get(key), str):
                entry[key] = [entry[key]]
        cars[name] = replace(cars[name], **entry) if name in cars else Car(**entry)
    return list(cars.values())


def by_name(cars: list[Car], name: str | None) -> Car | None:
    if not name:
        return None
    for c in cars:
        if c.name.lower() == str(name).lower():
            return c
    return None


def classify(cars: list[Car], texts: Iterable, year=None, engine_cc=None) -> str:
    """The first car whose rules an advert passes, or 'Other'."""
    texts = list(texts)
    for c in cars:
        if c.accepts(texts, year, engine_cc=engine_cc):
            return c.name
    return OTHER
