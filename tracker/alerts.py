"""Sends new events (price drops, targets hit, sold, relisted, new listings) to your phone or inbox.

Channels, set in tracker.toml under [alerts]:
  console  print them (default)
  ntfy     push to the ntfy app (https://ntfy.sh). Set ntfy_topic to a long random name: anyone who knows it can read it.
  email    send one email per run. Needs TRACKER_SMTP_HOST, TRACKER_SMTP_PORT, TRACKER_SMTP_USER and
           TRACKER_SMTP_PASSWORD in the environment, and email_to in tracker.toml.
  none     store events only (they still show on the dashboard's Changes page)
"""
from __future__ import annotations

import logging
import os
import smtplib
import sqlite3
import urllib.request
from email.message import EmailMessage

log = logging.getLogger("tracker")

WATCHLIST_ONLY = {"price_drop", "price_rise", "missing", "delisted", "back", "relisted"}


def pending(conn: sqlite3.Connection, alerts: dict, deals: dict | None = None) -> list[sqlite3.Row]:
    """Events not yet sent that pass the [alerts] filters. Good-deal events are sent whatever [alerts] events lists,
    unless [deals] alert = false, so an older tracker.toml gets them without edits."""
    rows = conn.execute(
        "SELECT e.*, (w.vehicle_id IS NOT NULL) AS watched FROM events e "
        "LEFT JOIN watchlist w ON w.vehicle_id = e.vehicle_id WHERE e.notified = 0 ORDER BY e.id"
    ).fetchall()
    wanted = set(alerts.get("events") or [])
    if (deals or {}).get("alert", True):
        wanted.add("good_deal")
    scope_all = alerts.get("price_drop_scope") == "all"
    min_drop = int(alerts.get("min_drop_gbp") or 0)
    out = []
    for e in rows:
        if e["kind"] not in wanted:
            continue
        if e["kind"] in WATCHLIST_ONLY and not e["watched"] and not (scope_all and e["kind"] == "price_drop"):
            continue
        if e["kind"] == "price_drop" and e["old_price"] and e["new_price"] and e["old_price"] - e["new_price"] < min_drop:
            continue
        out.append(e)
    return out


def send(conn: sqlite3.Connection, alerts: dict, deals: dict | None = None) -> int:
    """Send pending events and mark every unsent event as handled. Returns how many were sent."""
    events = pending(conn, alerts, deals)
    channel = alerts.get("channel", "console")
    if events:
        lines = [e["message"] for e in events]
        if channel == "console":
            for line in lines:
                print(f"ALERT {line}")
        elif channel == "ntfy":
            _ntfy(alerts, events)
        elif channel == "email":
            _email(alerts, lines)
        elif channel != "none":
            raise ValueError(f"Unknown alerts channel '{channel}'. Use console, ntfy, email or none.")
    conn.execute("UPDATE events SET notified = 1 WHERE notified = 0")
    conn.commit()
    return len(events)


def _ntfy(alerts: dict, events) -> None:
    topic = alerts.get("ntfy_topic")
    if not topic:
        raise ValueError("Set ntfy_topic under [alerts] in tracker.toml.")
    url = f"{alerts.get('ntfy_server', 'https://ntfy.sh').rstrip('/')}/{topic}"
    for e in events:
        title = {"price_drop": "Price drop", "target_hit": "Target price hit", "delisted": "Probably sold",
                 "relisted": "Relisted", "new_listing": "New listing"}.get(e["kind"], e["kind"].replace("_", " ").title())
        req = urllib.request.Request(url, data=e["message"].encode("utf-8"), headers={"Title": title, "Tags": "car"})
        with urllib.request.urlopen(req, timeout=20):
            pass


def _email(alerts: dict, lines: list[str]) -> None:
    to = alerts.get("email_to")
    host = os.environ.get("TRACKER_SMTP_HOST")
    if not (to and host):
        raise ValueError("Email alerts need email_to in tracker.toml and TRACKER_SMTP_HOST etc. in the environment.")
    msg = EmailMessage()
    msg["Subject"] = f"Car tracker: {len(lines)} update(s)"
    msg["From"] = os.environ.get("TRACKER_SMTP_USER", to)
    msg["To"] = to
    msg.set_content("\n".join(f"- {l}" for l in lines))
    with smtplib.SMTP(host, int(os.environ.get("TRACKER_SMTP_PORT", "587")), timeout=30) as s:
        s.starttls()
        if os.environ.get("TRACKER_SMTP_USER"):
            s.login(os.environ["TRACKER_SMTP_USER"], os.environ.get("TRACKER_SMTP_PASSWORD", ""))
        s.send_message(msg)
