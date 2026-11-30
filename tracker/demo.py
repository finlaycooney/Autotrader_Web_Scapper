"""Builds a demo database with made-up DB9 history, so the dashboard can be tried before any real runs.

Every car, price and listing ID in it is invented. The dashboard shows a banner when it opens this database.
"""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db

DEMO_SEARCH = "demo-aston-martin-db9"
TOWNS = ["Reading", "Leeds", "Guildford", "Bristol", "Manchester", "Cheltenham", "Edinburgh", "Norwich", "Watford"]
VARIANTS = ["5.9 V12 Touchtronic", "5.9 V12 Volante Touchtronic", "5.9 V12 Manual", "6.0 V12 Touchtronic II"]
# (site, advert URL pattern, share of cars, seller type when the site only lists dealer stock). The URLs are invented.
SITES = [
    ("pistonheads", "https://www.pistonheads.com/buy/listing/{}", 5, None),
    ("autotrader", "https://www.autotrader.co.uk/car-details/{}", 5, None),
    ("carandclassic", "https://www.carandclassic.com/car/{}", 3, None),
    ("collectingcars", "https://collectingcars.com/for-sale/{}", 2, "Private"),
    ("justastons", "https://www.justastons.com/stock/{}", 2, "Dealer"),
    ("mcgurk", "https://www.mcgurk.com/aston-martin-for-sale/{}", 1, "Dealer"),
    ("nicholasmee", "https://www.nicholasmee.co.uk/stock/{}", 1, "Dealer"),
]


def build(path: Path, cars: int = 40, days: int = 90, seed: int = 9) -> Path:
    rnd = random.Random(seed)
    if path.exists():
        path.unlink()
    conn = db.connect(path)
    today = datetime.now(timezone.utc).replace(hour=7, minute=0, second=0, microsecond=0)
    iso = lambda d: d.isoformat(timespec="microseconds")
    search = {"name": DEMO_SEARCH, "site": "autotrader", "make": "Aston Martin", "model": "DB9"}
    conn.execute("INSERT INTO searches (name, site, config, updated_at) VALUES (?, 'autotrader', ?, ?)",
                 (DEMO_SEARCH, json.dumps(search), iso(today)))
    search_id = conn.execute("SELECT id FROM searches").fetchone()[0]

    run_ids = {}
    for d in range(days, -1, -1):
        when = today - timedelta(days=d)
        cur = conn.execute(
            "INSERT INTO runs (site, search_name, started_at, finished_at, page_loads, listings_seen, new_listings, complete, exit_code) "
            "VALUES ('autotrader', ?, ?, ?, ?, ?, ?, 1, 0)",
            (DEMO_SEARCH, iso(when), iso(when + timedelta(minutes=2)), rnd.randint(2, 4), 0, 0),
        )
        run_ids[d] = cur.lastrowid

    def event(kind, when, lid, vid, msg, old=None, new=None):
        conn.execute(
            "INSERT INTO events (created_at, kind, listing_id, vehicle_id, search_name, old_price, new_price, message, notified) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (iso(when), kind, lid, vid, DEMO_SEARCH, old, new, msg),
        )

    listing_ids = []
    for i in range(cars):
        year = rnd.randint(2004, 2016)
        age = 2026 - year
        mileage = max(8000, int(rnd.gauss(4200 * age, 9000)))
        base = 19000 + (year - 2004) * 2600 - mileage * 0.08 + rnd.randint(-2500, 4000)
        price = int(round(base / 250.0) * 250)
        start = rnd.randint(5, days)
        life = rnd.randint(10, 80)
        gone = rnd.random() < 0.45 and start - life > 0
        end = start - life if gone else 0
        town = rnd.choice(TOWNS)
        site, url, _, forced = rnd.choices(SITES, weights=[x[2] for x in SITES])[0]
        seller = forced or ("Private" if rnd.random() < 0.3 else "Dealer")
        variant = rnd.choice(VARIANTS)
        price += (3000 if "Volante" in variant else 0) + (-2500 if seller == "Private" else 0)
        # drawn here in the same order as before, so the rest of the demo stays as it was
        fsh = rnd.choice(["Y", "Y", "N", None])
        cat = rnd.choice([None, None, None, "Cat S"]) if seller == "Private" else None
        owners = rnd.randint(1, 6)
        price = int(round((price * (1.06 if fsh == "Y" else 1) * (0.8 if cat else 1) + (1500 if owners <= 3 else 0)) / 250.0) * 250)
        cur = conn.execute("INSERT INTO vehicles (make, model, year, fuel, created_at) VALUES ('Aston Martin', 'DB9', ?, 'Petrol', ?)",
                           (year, iso(today - timedelta(days=start))))
        vid = cur.lastrowid
        lid_site = str(202600000000000 + 1000 * i + rnd.randint(1, 999))
        cur = conn.execute(
            "INSERT INTO listings (site, site_listing_id, url, vehicle_id, match_kind, title, subtitle, make, model, year, fuel, "
            "full_service_history, write_off_category, previous_owners, seller_type, seller_location, distance_miles, "
            "first_seen, status) VALUES (?, ?, ?, ?, 'new', 'Aston Martin DB9', ?, 'Aston Martin', 'DB9', ?, 'Petrol', "
            "?, ?, ?, ?, ?, ?, ?, 'active')",
            (site, lid_site, url.format(lid_site), vid, variant, year,
             fsh, cat or ("None declared" if fsh else None), owners, seller, town, rnd.randint(3, 380), iso(today - timedelta(days=start))),
        )
        lid = cur.lastrowid
        listing_ids.append((lid, vid))
        first_price, last_seen = price, None
        conn.execute(
            "INSERT INTO listing_searches (listing_id, search_id, first_run_id, last_run_id) VALUES (?, ?, ?, ?)",
            (lid, search_id, run_ids[start], run_ids[end]),
        )
        prev = None
        for d in range(start, end - 1, -1):
            when = today - timedelta(days=d)
            if prev is not None and rnd.random() < 0.06:
                price = int(round(price * rnd.uniform(0.93, 0.985) / 250.0) * 250)
            if price != prev:
                conn.execute(
                    "INSERT INTO observations (listing_id, run_id, seen_at, price_gbp, mileage, source) VALUES (?, ?, ?, ?, ?, 'search')",
                    (lid, run_ids[d], iso(when), price, mileage),
                )
                if prev is None:
                    event("new_listing", when, lid, vid, f"New: {year} Aston Martin DB9 at £{price:,} ({DEMO_SEARCH})", None, price)
                else:
                    event("price_drop", when, lid, vid, f"{year} Aston Martin DB9 dropped £{prev:,} → £{price:,} (£{prev - price:,})", prev, price)
                prev = price
            last_seen = when
        status = "delisted" if gone else "active"
        changed = today - timedelta(days=max(0, end - 3)) if gone else today - timedelta(days=start)
        conn.execute(
            "UPDATE listings SET first_price = ?, last_price = ?, last_mileage = ?, last_seen = ?, status = ?, status_changed_at = ? "
            "WHERE id = ?",
            (first_price, price, mileage, iso(last_seen), status, iso(changed), lid),
        )
        if gone:
            event("delisted", changed, lid, vid,
                  f"Probably sold: {year} Aston Martin DB9, last £{price:,} after {start - end} days listed", price, None)

    active = [x for x in listing_ids
              if conn.execute("SELECT status FROM listings WHERE id = ?", (x[0],)).fetchone()[0] == "active"]
    # Dealers often advertise the same car on PistonHeads too: copy a few dealer-site adverts there, same car and prices.
    dealer_sites = [x[0] for x in SITES if x[3] == "Dealer"]
    copied = [x for x in active if conn.execute("SELECT site FROM listings WHERE id = ?", (x[0],)).fetchone()[0] in dealer_sites][:3]
    for lid, vid in copied:
        new_id = "9" + conn.execute("SELECT site_listing_id FROM listings WHERE id = ?", (lid,)).fetchone()[0][1:]
        cur = conn.execute(
            "INSERT INTO listings (site, site_listing_id, url, vehicle_id, match_kind, title, subtitle, make, model, year, fuel, "
            "full_service_history, write_off_category, previous_owners, seller_type, seller_location, distance_miles, "
            "first_price, last_price, last_mileage, first_seen, last_seen, status, status_changed_at) "
            "SELECT 'pistonheads', ?, ?, vehicle_id, 'exact', title, subtitle, make, model, year, fuel, full_service_history, "
            "write_off_category, previous_owners, seller_type, seller_location, distance_miles, first_price, last_price, "
            "last_mileage, first_seen, last_seen, status, status_changed_at FROM listings WHERE id = ?",
            (new_id, SITES[0][1].format(new_id), lid))
        conn.execute("INSERT INTO observations (listing_id, run_id, seen_at, price_gbp, mileage, source) "
                     "SELECT ?, run_id, seen_at, price_gbp, mileage, source FROM observations WHERE listing_id = ?", (cur.lastrowid, lid))
        conn.execute("INSERT INTO listing_searches (listing_id, search_id, first_run_id, last_run_id) "
                     "SELECT ?, search_id, first_run_id, last_run_id FROM listing_searches WHERE listing_id = ?", (cur.lastrowid, lid))
    for lid, vid in active[:4]:
        last = conn.execute("SELECT last_price FROM listings WHERE id = ?", (lid,)).fetchone()[0]
        conn.execute("INSERT INTO watchlist (vehicle_id, note, target_price, added_at, source) VALUES (?, ?, ?, ?, 'config')",
                     (vid, "Demo car", int(last * 0.92 / 500) * 500, iso(today - timedelta(days=20))))
    conn.execute("UPDATE runs SET listings_seen = ?", (len(active),))
    conn.commit()
    conn.close()
    return path
