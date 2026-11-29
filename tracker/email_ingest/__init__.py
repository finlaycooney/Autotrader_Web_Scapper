"""Feeds the tracker from Autotrader saved-search alert emails instead of the website.

Autotrader's robots.txt blocks its search and listing pages, so the tracker never loads them. Instead,
Autotrader's own alert emails (new cars and price changes for a saved search) are read from your mailbox
and recorded in the same database the scrapers use, so the dashboard and alerts work the same way.

Nothing here makes a request to autotrader.co.uk, and links in the emails are never followed.
"""
from .ingest import IngestResult, ingest
from .parse import AlertCar, parse_alert

__all__ = ["AlertCar", "IngestResult", "ingest", "parse_alert"]
