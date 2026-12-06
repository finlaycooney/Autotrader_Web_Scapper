"""SQLite storage. Every sighting is kept, so history, charts and alerts can be rebuilt at any time."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS vehicles (
    id INTEGER PRIMARY KEY,
    reg TEXT UNIQUE,
    vin TEXT UNIQUE,
    make TEXT, model TEXT, year INTEGER, fuel TEXT, colour TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS listings (
    id INTEGER PRIMARY KEY,
    site TEXT NOT NULL,
    site_listing_id TEXT NOT NULL,
    url TEXT,
    vehicle_id INTEGER REFERENCES vehicles(id),
    match_kind TEXT,                 -- 'exact' (reg/VIN), 'likely' (fingerprint) or 'new'
    title TEXT, subtitle TEXT, make TEXT, model TEXT, year INTEGER, fuel TEXT,
    full_service_history TEXT, write_off_category TEXT, previous_owners INTEGER,
    seller_type TEXT, seller_name TEXT, seller_location TEXT, distance_miles REAL,
    first_price INTEGER, last_price INTEGER, last_mileage INTEGER,
    first_seen TEXT, last_seen TEXT,
    status TEXT NOT NULL DEFAULT 'active',   -- 'active', 'missing', 'delisted', or 'pending' (watched, not yet seen)
    status_changed_at TEXT,
    missed_runs INTEGER NOT NULL DEFAULT 0,
    UNIQUE (site, site_listing_id)
);

CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    run_id INTEGER REFERENCES runs(id),
    seen_at TEXT NOT NULL,
    price_gbp INTEGER,
    mileage INTEGER,
    source TEXT NOT NULL DEFAULT 'search',   -- 'search', 'listing_page' or 'email'
    raw TEXT
);
CREATE INDEX IF NOT EXISTS observations_listing ON observations(listing_id, seen_at);

CREATE TABLE IF NOT EXISTS searches (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    site TEXT NOT NULL,
    config TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS listing_searches (
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    search_id INTEGER NOT NULL REFERENCES searches(id),
    first_run_id INTEGER, last_run_id INTEGER,
    missed_runs INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (listing_id, search_id)
);

CREATE TABLE IF NOT EXISTS watchlist (
    vehicle_id INTEGER PRIMARY KEY REFERENCES vehicles(id),
    note TEXT,
    target_price INTEGER,
    added_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'dashboard'  -- 'config', 'cli' or 'dashboard'
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    site TEXT NOT NULL,
    search_name TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    page_loads INTEGER DEFAULT 0,
    listings_seen INTEGER DEFAULT 0,
    new_listings INTEGER DEFAULT 0,
    complete INTEGER DEFAULT 0,       -- 1 when every page of the search was read
    exit_code INTEGER,
    error TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL,               -- new_listing, price_drop, price_rise, target_hit, missing, delisted, relisted, back
    listing_id INTEGER REFERENCES listings(id),
    vehicle_id INTEGER REFERENCES vehicles(id),
    search_name TEXT,
    old_price INTEGER, new_price INTEGER,
    message TEXT NOT NULL,
    notified INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS events_created ON events(created_at);

CREATE TABLE IF NOT EXISTS email_messages (   -- alert emails already read, so each is recorded once
    message_id TEXT PRIMARY KEY,
    received_at TEXT,
    sender TEXT,
    subject TEXT,
    cars INTEGER NOT NULL DEFAULT 0,
    run_id INTEGER REFERENCES runs(id),
    read_at TEXT NOT NULL
);
"""


def reference_only(alias: str = "l") -> str:
    """SQL that is true for a listing found only by reference searches (`reference = true`): cars collected to
    train the price model, not cars Fin is tracking. Listings from emails or the browser extension, which have no
    search, are never reference-only."""
    return (f"(EXISTS (SELECT 1 FROM listing_searches rs WHERE rs.listing_id = {alias}.id) AND NOT EXISTS ("
            f"SELECT 1 FROM listing_searches rs JOIN searches rq ON rq.id = rs.search_id WHERE rs.listing_id = {alias}.id "
            f"AND COALESCE(json_extract(rq.config, '$.reference'), 0) = 0))")


def page_loads_since(conn: sqlite3.Connection, site: str, since: str) -> int:
    """Pages a site has loaded in runs that started at or after `since` (an ISO time), for daily budgets."""
    row = conn.execute("SELECT COALESCE(SUM(page_loads), 0) FROM runs WHERE site = ? AND started_at >= ?", (site, since)).fetchone()
    return int(row[0])


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def connect(path: Path | str) -> sqlite3.Connection:
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    # Sites can run in parallel threads, each with its own connection: writers wait for each other (up to 60 s)
    # instead of failing with "database is locked".
    conn = sqlite3.connect(str(path), timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 60000")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")  # lets the dashboard read while a run writes
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Columns added after the first release. SQLite can't add a column IF NOT EXISTS, so check first."""
    have = {r["name"] for r in conn.execute("PRAGMA table_info(listings)")}
    if "details_checked_at" not in have:  # when the advert page was last read for history/owners/write-off
        conn.execute("ALTER TABLE listings ADD COLUMN details_checked_at TEXT")
        conn.commit()


def sync_search(conn: sqlite3.Connection, search: dict) -> int:
    conn.execute(
        "INSERT INTO searches (name, site, config, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(name) DO UPDATE SET site = excluded.site, config = excluded.config, updated_at = excluded.updated_at",
        (search["name"], search["site"], json.dumps(search, default=str), now()),
    )
    return conn.execute("SELECT id FROM searches WHERE name = ?", (search["name"],)).fetchone()["id"]


def start_run(conn: sqlite3.Connection, site: str, search_name: str | None) -> int:
    cur = conn.execute("INSERT INTO runs (site, search_name, started_at) VALUES (?, ?, ?)", (site, search_name, now()))
    conn.commit()
    return cur.lastrowid


def finish_run(conn, run_id: int, **values) -> None:
    values["finished_at"] = now()
    cols = ", ".join(f"{k} = ?" for k in values)
    conn.execute(f"UPDATE runs SET {cols} WHERE id = ?", (*values.values(), run_id))
    conn.commit()


def add_event(conn, kind: str, message: str, listing_id=None, vehicle_id=None, search_name=None,
              old_price=None, new_price=None) -> None:
    conn.execute(
        "INSERT INTO events (created_at, kind, listing_id, vehicle_id, search_name, old_price, new_price, message) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (now(), kind, listing_id, vehicle_id, search_name, old_price, new_price, message),
    )


def is_watched(conn, vehicle_id: int | None) -> bool:
    if vehicle_id is None:
        return False
    return conn.execute("SELECT 1 FROM watchlist WHERE vehicle_id = ?", (vehicle_id,)).fetchone() is not None


def watch(conn, vehicle_id: int, note: str | None = None, target_price: int | None = None, source: str = "dashboard") -> None:
    conn.execute(
        "INSERT INTO watchlist (vehicle_id, note, target_price, added_at, source) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(vehicle_id) DO UPDATE SET note = COALESCE(excluded.note, note), "
        "target_price = COALESCE(excluded.target_price, target_price)",
        (vehicle_id, note, target_price, now(), source),
    )
    conn.commit()


def unwatch(conn, vehicle_id: int) -> None:
    conn.execute("DELETE FROM watchlist WHERE vehicle_id = ?", (vehicle_id,))
    conn.commit()
