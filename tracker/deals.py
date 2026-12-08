"""Deal score: how many pounds below a fair price each car for sale is, after allowing for what's known about it.

    score = (expected price + history adjustment) - asking price + negotiation room - known costs

- Expected price comes from charts.expected_prices: a model of log price on year, version and mileage, fitted per
  tracked car, with each car left out of its own fit. With fewer than `min_comparables` cars the score is left blank,
  so a thin market never looks like a bargain.
- History adjustment moves the expected price up for cars with full service history / few owners, and down for cars
  without, but only once charts.premiums has measured a premium clearly above zero for that car.
- Negotiation room is a small allowance (`room_pct` of the price) for sellers who look ready to move: listed a long
  time, cut the price twice or more, or relisted after failing to sell.
- Known costs: a diesel too old for Euro 6 pays London's ULEZ charge, so `ulez_penalty_gbp` comes off when
  `ulez = true` in tracker.toml.
- Cars with a write-off category (Cat S/N/C/D) are scored but marked `excluded`, and never alerted: their discount is
  usually deserved.

Everything here works on a pandas frame of adverts (see load_market) so the dashboard and the alert step agree.
"""
from __future__ import annotations

import json
import re
import sqlite3

import pandas as pd

from . import cars as carmod
from . import charts, db

DEFAULTS = {
    "min_comparables": 8,       # fewest cars the expected-price model must be fitted on before a score is shown
    "stale_days_dealer": 60,    # a dealer car listed this long counts as stale
    "stale_days_private": 30,   # the same for a private seller
    "stale_cuts": 2,            # this many price cuts also counts as stale
    "room_pct": 4.0,            # negotiation allowance for stale, cut or relisted cars, as % of the asking price
    "ulez": True,               # Fin is inside London's ULEZ: charge old diesels for it
    "ulez_penalty_gbp": 1500,   # what a non-Euro 6 diesel's ULEZ exposure is worth (about 120 days at £12.50)
    "alert_min_gbp": 1000,      # "good deal" alert when a car scores at least this many pounds ...
    "alert_min_pct": 8.0,       # ... and at least this % below its fair price
}

DIESEL = re.compile(r"\b(diesel|tdi|d[2-5]|\d{3}d|\d\.\dd|skyactiv-?d|citd)\b", re.I)  # d2-d5: Volvo/Alpina; skyactiv-d, citd: Mazda
EURO = re.compile(r"\beuro\s?([1-6])\b", re.I)  # sites such as PistonHeads put the emissions standard in the title
EVENT_KINDS = ("price_drop", "relisted", "back")

MARKET_SQL = f"""
SELECT l.*, (w.vehicle_id IS NOT NULL) AS watched, {db.reference_only('l')} AS reference_only
FROM listings l LEFT JOIN watchlist w ON w.vehicle_id = l.vehicle_id
WHERE l.status != 'pending'
"""


# ---------------------------------------------------------------------------------------------- loading


def search_cars(searches: pd.DataFrame, cars: list) -> dict[str, str]:
    """Search name -> the car named in its config (`car = ...`), for searches that name one. `searches` has name and
    config (JSON) columns."""
    named = {}
    for name, config in zip(searches.get("name", []), searches.get("config", [])):
        try:
            car = json.loads(config or "{}").get("car")
        except ValueError:
            car = None
        found = carmod.by_name(cars, car)
        if found:
            named[name] = found.name
    return named


def assign_cars(df: pd.DataFrame, searches: pd.DataFrame, links: pd.DataFrame, cars: list) -> pd.Series:
    """Which tracked car each advert is: its search's car if the search names one, otherwise read from its title.
    `links` has listing_id and name (from listing_searches)."""
    named = search_cars(searches, cars)
    by_listing: dict[int, str] = {}
    for lid, name in zip(links.get("listing_id", []), links.get("name", [])):
        if name in named:
            by_listing.setdefault(int(lid), named[name])
    return pd.Series([
        by_listing.get(int(r["id"])) or carmod.classify(cars, [r["title"], r["subtitle"], r["make"], r["model"]], r["year"])
        for _, r in df.iterrows()
    ], index=df.index, dtype="object")


def load_market(conn: sqlite3.Connection, cars: list | None = None) -> pd.DataFrame:
    """Every advert with its car, version, price and mileage (charts.prepare columns) and days listed."""
    cars = cars or carmod.DEFAULT_CARS
    df = pd.read_sql_query(MARKET_SQL, conn)
    if df.empty:
        return df
    searches = pd.read_sql_query("SELECT name, config FROM searches", conn)
    links = pd.read_sql_query(
        "SELECT ls.listing_id, s.name FROM listing_searches ls JOIN searches s ON s.id = ls.search_id", conn)
    df["car"] = assign_cars(df, searches, links, cars)
    df = hide_reference(df)
    if df.empty:
        return df
    first = pd.to_datetime(df["first_seen"], utc=True, format="ISO8601")
    last = pd.to_datetime(df["last_seen"], utc=True, format="ISO8601")
    end = last.where(df["status"] != "active", pd.Timestamp.now(tz="UTC"))
    df["days_listed"] = (end - first).dt.days
    df["name"] = (df["year"].fillna(0).astype(int).astype(str).replace("0", "") + " " + df["title"].fillna("Unknown car")).str.strip()
    return charts.prepare(df, cars)


def hide_reference(df: pd.DataFrame) -> pd.DataFrame:
    """Drop cars that only reference searches found and that aren't one of the tracked cars. A reference search
    that turns up a tracked car (a 335i in an all-3-Series search) keeps it: that's a real find."""
    if "reference_only" not in df:
        return df
    return df[~((df["reference_only"] == 1) & (df["car"] == carmod.OTHER))].copy()


def load_events(conn: sqlite3.Connection) -> pd.DataFrame:
    marks = ", ".join("?" for _ in EVENT_KINDS)
    return pd.read_sql_query(
        f"SELECT kind, listing_id, vehicle_id, old_price, new_price, created_at FROM events WHERE kind IN ({marks})",
        conn, params=EVENT_KINDS)


# ---------------------------------------------------------------------------------------------- scoring


def is_diesel(row) -> bool:
    fuel = row.get("fuel")
    if isinstance(fuel, str) and fuel.strip():
        return fuel.strip().lower().startswith("diesel")
    return any(isinstance(t, str) and DIESEL.search(t) for t in (row.get("title"), row.get("subtitle"), row.get("body")))


def ulez_status(row) -> str | None:
    """'charged' for a diesel before Euro 6 (built before 2015), 'check' where the year alone can't tell, else None.
    Euro 6 became compulsory for new diesels in September 2015; petrol cars need Euro 4 (most from 2006, many earlier)."""
    year = row.get("year")
    if year is None or pd.isna(year):
        return None
    year = int(year)
    if is_diesel(row):
        euro = next((m for t in (row.get("title"), row.get("subtitle")) if isinstance(t, str)
                     for m in EURO.findall(t)), None)
        if euro:  # the title's own Euro standard beats the year (Volvo's Drive-E D4 was Euro 6 from 2014)
            return None if euro == "6" else "charged"
        return "charged" if year <= 2014 else "check" if year == 2015 else None
    return "check" if year < 2006 else None


def _listing_history(cars: pd.DataFrame, events: pd.DataFrame | None) -> pd.DataFrame:
    """Per vehicle: days listed (earliest sighting on any site), price cuts and whether it was relisted."""
    vid = cars["vehicle_id"].fillna(-cars["id"]).astype(int)  # a car with no vehicle row stands alone
    out = pd.DataFrame({"vid": vid, "days": pd.to_numeric(cars["days_listed"], errors="coerce")}, index=cars.index)
    out["days"] = out.groupby("vid")["days"].transform("max")
    out["cuts"], out["cut_gbp"], out["relisted"] = 0, 0, False
    if events is not None and not events.empty:
        e = events.dropna(subset=["vehicle_id"]).copy()
        e["vehicle_id"] = e["vehicle_id"].astype(int)
        drops = e[e["kind"] == "price_drop"]
        cuts = drops.groupby("vehicle_id").size()
        cut_gbp = (drops["old_price"] - drops["new_price"]).groupby(drops["vehicle_id"]).sum()
        relisted = set(e.loc[e["kind"].isin(["relisted", "back"]), "vehicle_id"])
        out["cuts"] = out["vid"].map(cuts).fillna(0).astype(int)
        out["cut_gbp"] = out["vid"].map(cut_gbp).fillna(0).astype(int)
        out["relisted"] = out["vid"].isin(relisted)
    return out


def _history_adjustment(fit_cars: pd.DataFrame, prem: pd.DataFrame) -> pd.Series:
    """Log-price shift per car for history factors with a premium clearly above zero (95% range clear of 0)."""
    import numpy as np

    adj = pd.Series(0.0, index=fit_cars.index)
    flags = {f[0]: f[4] for f in charts._flags(fit_cars)}
    for _, r in prem.dropna(subset=["premium_pct"]).iterrows():
        if not r["lo_pct"] > 0 or r["factor"] not in flags:
            continue
        flag = flags[r["factor"]]
        known = flag.dropna()
        if known.empty:
            continue
        share = float(known.astype(bool).mean())
        effect = float(np.log1p(r["premium_pct"] / 100))
        has = flag.map(lambda v: None if v is None or (isinstance(v, float) and pd.isna(v)) else float(bool(v)))
        adj = adj + has.map(lambda h: 0.0 if h is None else (h - share) * effect)
    return adj


SCORE_COLUMNS = ["id", "expected", "fair", "gap_gbp", "history_gbp", "room_gbp", "cost_gbp", "score_gbp", "score_pct",
                 "comparables", "days", "cuts", "cut_gbp", "relisted", "stale", "ulez", "excluded", "flags"]


def score(cars: pd.DataFrame, events: pd.DataFrame | None = None, settings: dict | None = None) -> pd.DataFrame:
    """One row per advert in `cars` (charts.prepare columns, plus days_listed, car and vehicle_id), with its score.

    Scores only cars for sale; fits a separate model for each tracked car in the `car` column."""
    import numpy as np

    s = {**DEFAULTS, **(settings or {})}
    active = cars[cars["status"] == "active"]
    if active.empty:
        return pd.DataFrame(columns=SCORE_COLUMNS)
    hist = _listing_history(active, events)
    rows = []
    groups = active.groupby(active["car"].fillna("Other")) if "car" in active else [("all", active)]
    for _, group in groups:
        fit = charts.expected_prices(group)
        reliable = fit is not None and fit.n >= s["min_comparables"]
        per_car = fit.cars.set_index("id") if fit is not None else pd.DataFrame()
        hist_adj = pd.Series(dtype=float)
        if reliable:
            prem = charts.premiums(group)
            hist_adj = _history_adjustment(fit.cars, prem)
            hist_adj.index = fit.cars["id"].to_numpy()
        for idx, car in group.iterrows():
            h = hist.loc[idx]
            price = car["price"]
            seller = car.get("seller") or "Unknown"
            stale_days = s["stale_days_private"] if seller == "Private" else s["stale_days_dealer"]
            stale = bool((pd.notna(h["days"]) and h["days"] >= stale_days) or h["cuts"] >= s["stale_cuts"] or h["relisted"])
            ulez = ulez_status(car) if s["ulez"] else None
            cat = car.get("write_off_category")
            written_off = isinstance(cat, str) and cat.strip().lower().startswith("cat")
            flags = []
            if written_off:
                flags.append(cat.strip())
            if ulez == "charged":
                flags.append("ULEZ charge (diesel before Euro 6)")
            elif ulez == "check":
                flags.append("Check ULEZ")
            if pd.notna(h["days"]) and h["days"] >= stale_days:
                flags.append(f"Listed {int(h['days'])} days")
            if h["cuts"]:
                flags.append(f"Cut {h['cuts']}x (£{h['cut_gbp']:,})")
            if h["relisted"]:
                flags.append("Relisted")
            row = dict(id=car["id"], comparables=fit.n if fit is not None else len(group), days=h["days"], cuts=h["cuts"],
                       cut_gbp=h["cut_gbp"], relisted=h["relisted"], stale=stale, ulez=ulez, excluded=written_off,
                       expected=np.nan, fair=np.nan, gap_gbp=np.nan, history_gbp=np.nan, room_gbp=np.nan, cost_gbp=np.nan,
                       score_gbp=np.nan, score_pct=np.nan)
            if reliable and car["id"] in per_car.index and pd.notna(price) and price > 0:
                expected = float(per_car.loc[car["id"], "expected"])
                fair = expected * float(np.exp(hist_adj.get(car["id"], 0.0)))
                room = price * s["room_pct"] / 100 if stale else 0.0
                cost = float(s["ulez_penalty_gbp"]) if ulez == "charged" else 0.0
                sc = fair - price + room - cost
                row.update(expected=expected, fair=fair, gap_gbp=expected - price, history_gbp=fair - expected,
                           room_gbp=room, cost_gbp=cost, score_gbp=sc, score_pct=sc / fair * 100)
            elif not reliable:
                flags.append(f"Too few cars to score ({row['comparables']} of {s['min_comparables']})")
            row["flags"] = ", ".join(flags)
            rows.append(row)
    return pd.DataFrame(rows, columns=SCORE_COLUMNS)


# ---------------------------------------------------------------------------------------------- alerts


def is_good_deal(r, settings: dict) -> bool:
    s = {**DEFAULTS, **(settings or {})}
    return (not r["excluded"] and pd.notna(r["score_gbp"]) and r["score_gbp"] >= s["alert_min_gbp"]
            and r["score_pct"] >= s["alert_min_pct"])


def record_deal_events(conn: sqlite3.Connection, cfg) -> int:
    """Add a 'good_deal' event for each car for sale that scores past the alert thresholds. A car is announced once
    per asking price, so a further cut that keeps it a deal alerts again, but the same car on the next run doesn't."""
    settings = getattr(cfg, "deals", None) or {}
    market = load_market(conn, getattr(cfg, "cars", None))
    if market.empty:
        return 0
    scored = score(market, load_events(conn), settings)
    if scored.empty:
        return 0
    info = market.set_index("id")
    added = 0
    for _, r in scored.iterrows():
        if not is_good_deal(r, settings):
            continue
        car = info.loc[r["id"]]
        price = int(car["price"])
        seen = conn.execute(
            "SELECT 1 FROM events e JOIN listings l ON l.id = e.listing_id WHERE e.kind = 'good_deal' AND e.new_price = ? "
            "AND (e.listing_id = ? OR (l.vehicle_id IS NOT NULL AND l.vehicle_id = ?))",
            (price, int(r["id"]), None if pd.isna(car["vehicle_id"]) else int(car["vehicle_id"])),
        ).fetchone()
        if seen:
            continue
        extra = f"; {r['flags']}" if r["flags"] else ""
        msg = (f"Good deal: {car['name']} ({car['body']}) at £{price:,} on {charts.site_name(car['site'])}, "
               f"about £{int(r['fair']):,} expected, deal score £{int(r['score_gbp']):,} ({r['score_pct']:.0f}%){extra}"
               + (f" {car['url']}" if isinstance(car.get("url"), str) else ""))
        db.add_event(conn, "good_deal", msg, int(r["id"]), None if pd.isna(car["vehicle_id"]) else int(car["vehicle_id"]),
                     None, int(r["expected"]), price)
        added += 1
    conn.commit()
    return added
