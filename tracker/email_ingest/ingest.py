"""Records the cars from alert emails in the tracker database, as sightings with source 'email'."""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field

from .. import db
from ..config import Config
from ..runner import Tracker, fmt_price, label
from .parse import ParsedAlert, parse_alert

log = logging.getLogger("tracker")

SITE = "autotrader"


class NoFetch:
    """Stands in for a page fetcher. Email ingest must never load a web page, so any attempt is a bug."""

    loads = 0
    current_url = ""

    def get(self, url: str) -> str:
        raise RuntimeError(f"Email ingest tried to load {url}. It must only read emails.")


@dataclass
class IngestResult:
    emails: int = 0        # alert emails read this time
    skipped: int = 0       # already read before, or not an alert
    cars: int = 0
    new: int = 0
    no_cars: list[str] = field(default_factory=list)  # subjects of alert emails where no car was found
    parsed: list[ParsedAlert] = field(default_factory=list)


def sender_ok(sender: str, cfg: dict) -> bool:
    s = sender.lower()
    if any(s == x.lower() or s.endswith("@" + x.lower()) for x in cfg["exclude_senders"]):
        return False
    return any(s == x.lower() or s.endswith("@" + x.lower()) or s.endswith("." + x.lower()) for x in cfg["senders"])


def already_read(conn: sqlite3.Connection, message_id: str) -> bool:
    return conn.execute("SELECT 1 FROM email_messages WHERE message_id = ?", (message_id,)).fetchone() is not None


def ingest(conn: sqlite3.Connection, cfg: Config, mailbox, days: int | None = None, dry_run: bool = False) -> IngestResult:
    ecfg = cfg.email
    days = days or int(ecfg["lookback_days"])
    result = IngestResult()

    alerts: list[ParsedAlert] = []
    for raw in mailbox.messages(days):
        alert = parse_alert(raw)
        if not sender_ok(alert.sender, ecfg) or already_read(conn, alert.message_id):
            result.skipped += 1
            continue
        alerts.append(alert)
    # Oldest first, so each car's price history is built in order.
    alerts.sort(key=lambda a: a.received_at.isoformat() if a.received_at else "")
    result.parsed = alerts
    if dry_run:
        result.emails = len(alerts)
        result.cars = sum(len(a.cars) for a in alerts)
        return result

    search = {"name": ecfg["search_name"], "site": SITE, "source": "email", "alert_new": bool(ecfg["alert_new"])}
    search_id = db.sync_search(conn, search)
    run_id = db.start_run(conn, SITE, search["name"])
    tracker = Tracker(conn, cfg, SITE, NoFetch(), check_terms=False)
    error = None
    try:
        for alert in alerts:
            stamp = alert.received_at.isoformat(timespec="microseconds") if alert.received_at else db.now()
            for car in alert.cars:
                rec = car.record
                rec.raw = {**rec.raw, "email_subject": alert.subject, "email_message_id": alert.message_id}
                if car.was_price_gbp:
                    rec.raw["was_price_gbp"] = car.was_price_gbp
                existing = conn.execute(
                    "SELECT last_seen FROM listings WHERE site = ? AND site_listing_id = ?", (SITE, rec.site_listing_id)
                ).fetchone()
                if existing and existing["last_seen"] and existing["last_seen"] > stamp:
                    log.info("Skipping %s from an older email than what's already recorded.", rec.site_listing_id)
                    continue
                listing_id, is_new = tracker.record(rec, run_id, search, source="email", seen_at=stamp)
                if is_new and car.was_price_gbp and rec.price_gbp is not None:
                    row = conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
                    db.add_event(conn, "price_drop",
                                 f"{label(row)} dropped {fmt_price(car.was_price_gbp)} → {fmt_price(rec.price_gbp)} "
                                 f"({fmt_price(car.was_price_gbp - rec.price_gbp)}, from Autotrader's alert email)",
                                 listing_id, row["vehicle_id"], search["name"], car.was_price_gbp, rec.price_gbp)
                conn.execute(
                    "INSERT INTO listing_searches (listing_id, search_id, first_run_id, last_run_id, missed_runs) "
                    "VALUES (?, ?, ?, ?, 0) ON CONFLICT(listing_id, search_id) DO UPDATE SET "
                    "last_run_id = excluded.last_run_id, missed_runs = 0",
                    (listing_id, search_id, run_id, run_id),
                )
                result.cars += 1
                result.new += is_new
            if not alert.cars:
                result.no_cars.append(alert.subject)
                log.warning("No cars found in the email '%s' (%s). If it's an alert, the parser needs updating.",
                            alert.subject, alert.received_at)
            conn.execute(
                "INSERT INTO email_messages (message_id, received_at, sender, subject, cars, run_id, read_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (alert.message_id, stamp, alert.sender, alert.subject, len(alert.cars), run_id, db.now()),
            )
            conn.commit()
            result.emails += 1
    except Exception as e:
        error = str(e)
        raise
    finally:
        conn.commit()
        db.finish_run(conn, run_id, page_loads=0, listings_seen=result.cars, new_listings=result.new,
                      complete=int(error is None), exit_code=0 if error is None else 1, error=error)
    return result
