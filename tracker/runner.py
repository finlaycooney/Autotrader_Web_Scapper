"""Runs saved searches and watchlist checks, and records what changed."""
from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import auto_trader as at

from . import db
from .config import Config
from .matching import find_or_create_vehicle
from .robots import RobotsRefused
from .sites import CarRecord, SiteAdapter, SiteRules, get_adapter

log = logging.getLogger("tracker")

# Exit codes, matching auto_trader.py
OK, ERRORS, BLOCKED, LAYOUT_CHANGED, TERMS = 0, 1, 2, 3, 4

LISTING_FIELDS = (
    "url", "title", "subtitle", "make", "model", "year", "fuel", "full_service_history", "write_off_category",
    "previous_owners", "seller_type", "seller_name", "seller_location", "distance_miles",
)


class TermsNotAllowed(RuntimeError):
    pass


@dataclass
class RunResult:
    site: str
    exit_code: int = OK
    page_loads: int = 0
    seen: int = 0
    new: int = 0
    messages: list[str] = field(default_factory=list)


def fmt_price(p: int | None) -> str:
    return f"£{p:,}" if p is not None else "no price"


def label(row) -> str:
    bits = [str(row["year"]) if row["year"] else None, row["title"]]
    return " ".join(b for b in bits if b) or row["url"] or f"listing {row['id']}"


class Tracker:
    def __init__(self, conn: sqlite3.Connection, cfg: Config, site: str, fetcher, check_terms: bool = True):
        """check_terms=False is for sources that never load the site's pages: alert emails, and pages the user
        opened by hand (browser capture). The site's terms flag gates automated runs only."""
        self.conn, self.cfg, self.site, self.fetcher = conn, cfg, site, fetcher
        self.adapter: SiteAdapter = get_adapter(site)
        self.rules = cfg.sites.get(site) or SiteRules(base_url=self.adapter.default_base_url)
        self.started_at = db.now()
        self._skipped: set[str] = set()
        if check_terms and not self.rules.terms_ok:
            raise TermsNotAllowed(
                f"Not running {site}: its terms status in tracker.toml is '{self.rules.terms}'. "
                f"Read the site's terms of use, then set terms = \"allowed\" under [sites.{site}] if you're happy to proceed."
            )

    # ------------------------------------------------------------------ one record

    def record(self, rec: CarRecord, run_id: int | None, search: dict | None, source: str = "search",
               seen_at: str | None = None) -> tuple[int, bool]:
        """Store one sighting. Returns (listing_id, is_new). seen_at defaults to now (an email or capture passes its time)."""
        conn, stamp = self.conn, seen_at or db.now()
        row = conn.execute(
            "SELECT * FROM listings WHERE site = ? AND site_listing_id = ?", (rec.site, rec.site_listing_id)
        ).fetchone()
        search_name = search["name"] if search else None

        if row is None or row["status"] == "pending":
            if row is None:
                vehicle_id, kind = find_or_create_vehicle(conn, rec)
                cur = conn.execute(
                    "INSERT INTO listings (site, site_listing_id, vehicle_id, match_kind, first_seen, status) "
                    "VALUES (?, ?, ?, ?, ?, 'active')",
                    (rec.site, rec.site_listing_id, vehicle_id, kind, stamp),
                )
                listing_id = cur.lastrowid
            else:
                listing_id, vehicle_id, kind = row["id"], row["vehicle_id"], row["match_kind"] or "new"
            conn.execute(
                "UPDATE listings SET first_seen = ?, last_seen = ?, first_price = ?, last_price = ?, last_mileage = ?, "
                "status = 'active', status_changed_at = ?, missed_runs = 0 WHERE id = ?",
                (stamp, stamp, rec.price_gbp, rec.price_gbp, rec.mileage, stamp, listing_id),
            )
            self._update_fields(listing_id, rec)
            self._fill_vehicle(vehicle_id, rec)
            self._observe(listing_id, run_id, rec, source, stamp)
            fresh = conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
            if kind != "new":
                self._relisted(fresh, kind, search_name)
            elif search and search.get("alert_new") and self._alert_wanted(rec, search):
                db.add_event(conn, "new_listing", f"New: {label(fresh)} at {fmt_price(rec.price_gbp)} ({search_name})",
                             listing_id, vehicle_id, search_name, None, rec.price_gbp)
            self._check_target(fresh, None, rec.price_gbp)
            return listing_id, True

        listing_id, vehicle_id = row["id"], row["vehicle_id"]
        if row["status"] == "delisted":
            db.add_event(conn, "back", f"Back on sale: {label(row)} at {fmt_price(rec.price_gbp)}",
                         listing_id, vehicle_id, search_name, row["last_price"], rec.price_gbp)
        old, new = row["last_price"], rec.price_gbp
        price_changed = new is not None and old != new
        mileage_changed = rec.mileage is not None and rec.mileage != row["last_mileage"]
        conn.execute(
            "UPDATE listings SET last_seen = ?, missed_runs = 0, "
            "status_changed_at = CASE WHEN status != 'active' THEN ? ELSE status_changed_at END, status = 'active', "
            "last_price = COALESCE(?, last_price), last_mileage = COALESCE(?, last_mileage) WHERE id = ?",
            (stamp, stamp, new, rec.mileage, listing_id),
        )
        self._update_fields(listing_id, rec)
        if price_changed or mileage_changed:
            self._observe(listing_id, run_id, rec, source, stamp)
        if price_changed and old is not None:
            kind = "price_drop" if new < old else "price_rise"
            word = "dropped" if new < old else "went up"
            db.add_event(conn, kind, f"{label(row)} {word} {fmt_price(old)} → {fmt_price(new)} ({fmt_price(abs(new - old))})",
                         listing_id, vehicle_id, search_name, old, new)
            self._check_target(row, old, new)
        return listing_id, False

    def _update_fields(self, listing_id: int, rec: CarRecord) -> None:
        values = {k: getattr(rec, k) for k in LISTING_FIELDS if getattr(rec, k) is not None}
        if values:
            cols = ", ".join(f"{k} = ?" for k in values)
            self.conn.execute(f"UPDATE listings SET {cols} WHERE id = ?", (*values.values(), listing_id))

    def _fill_vehicle(self, vehicle_id: int, rec: CarRecord) -> None:
        """Fill in a vehicle's description from its first sighting (watched cars start blank)."""
        self.conn.execute(
            "UPDATE vehicles SET make = COALESCE(make, ?), model = COALESCE(model, ?), year = COALESCE(year, ?), "
            "fuel = COALESCE(fuel, ?), colour = COALESCE(colour, ?) WHERE id = ?",
            (rec.make, rec.model, rec.year, rec.fuel, rec.colour, vehicle_id),
        )

    def _observe(self, listing_id, run_id, rec: CarRecord, source: str, stamp: str) -> None:
        raw = {k: v for k, v in rec.as_dict().items() if v not in (None, {}, "") and k not in ("site", "site_listing_id")}
        self.conn.execute(
            "INSERT INTO observations (listing_id, run_id, seen_at, price_gbp, mileage, source, raw) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (listing_id, run_id, stamp, rec.price_gbp, rec.mileage, source, json.dumps(raw, default=str)),
        )

    def _alert_wanted(self, rec: CarRecord, search: dict) -> bool:
        """A new car alerts unless its search is a reference search. A reference search can still alert for the cars
        named in `alert_car` (e.g. every Volvo diesel is kept as reference data, but only new D4s alert)."""
        if not search.get("reference"):
            return True
        wanted = self.cfg.search_cars({"car": search.get("alert_car")})
        return any(car_accepts(c, rec, search) for c in wanted)

    def _relisted(self, listing, kind: str, search_name: str | None) -> None:
        prev = self.conn.execute(
            "SELECT * FROM listings WHERE vehicle_id = ? AND id != ? ORDER BY last_seen DESC LIMIT 1",
            (listing["vehicle_id"], listing["id"]),
        ).fetchone()
        if prev is None:
            return
        how = "same reg/VIN" if kind == "exact" else "likely the same car"
        where = "on another site" if prev["site"] != listing["site"] else "as a new advert"
        change = ""
        if prev["last_price"] is not None and listing["last_price"] is not None:
            diff = listing["last_price"] - prev["last_price"]
            change = f", {fmt_price(prev['last_price'])} → {fmt_price(listing['last_price'])}" if diff else ", same price"
        db.add_event(self.conn, "relisted", f"Relisted {where}: {label(listing)} ({how}{change})",
                     listing["id"], listing["vehicle_id"], search_name, prev["last_price"], listing["last_price"])

    def _check_target(self, listing, old: int | None, new: int | None) -> None:
        if new is None:
            return
        w = self.conn.execute("SELECT target_price FROM watchlist WHERE vehicle_id = ?", (listing["vehicle_id"],)).fetchone()
        if w and w["target_price"] and new <= w["target_price"] and (old is None or old > w["target_price"]):
            db.add_event(self.conn, "target_hit",
                         f"{label(listing)} is now {fmt_price(new)}, at or under your target of {fmt_price(w['target_price'])}",
                         listing["id"], listing["vehicle_id"], None, old, new)

    # ------------------------------------------------------------------ searches

    def run_search(self, search: dict) -> tuple[int, int, bool]:
        """Read every page of a saved search. Returns (seen, new, complete). Raises on block or layout change."""
        conn = self.conn
        search_id = db.sync_search(conn, search.get("base_config") or search)
        run_id = db.start_run(conn, self.site, search.get("run_name") or search["name"])
        loads_before, seen, new, complete, code, error = self.fetcher.loads, 0, 0, False, OK, None
        try:
            page, total, seen_ids, only_some, new_before = 1, None, set(), False, 0
            keep = getattr(self.adapter, "keep", None)
            while True:
                # Sites whose later pages come from their own "View more" request (PistonHeads) say so here.
                api_url = None
                if page > 1 and hasattr(self.adapter, "api_page_url") and hasattr(self.fetcher, "get_json"):
                    api_url = self.adapter.api_page_url(search, page, self.rules.base_url)
                if api_url:
                    data = self.fetcher.get_json(api_url, getattr(self.adapter, "api_headers", None))
                    records, found_total = self.adapter.parse_api(data, api_url, self.rules.base_url)
                    html = None
                else:
                    url = self.adapter.search_url(search, page, self.rules.base_url)
                    html = self.fetcher.get(url)
                    records, found_total = self.adapter.parse_results(html, url, self.rules.base_url)
                partial = getattr(self.adapter, "partial_results", None)
                if partial is not None and html is not None and partial(html, records):
                    # the page shows only some of the cars, so missing ones may just be hidden
                    only_some = True
                # Sites that only link the next few pages reveal more as we go, so the total can grow.
                total = max(total or 1, min(found_total or 1, at.SITE_MAX_PAGES))
                # Sponsored/featured cards change from load to load, so they don't count when checking whether the
                # site has just shown the same page again (PistonHeads ignores ?page= on some searches).
                ids = {r.site_listing_id for r in records if not r.raw.get("sponsored")} or {r.site_listing_id for r in records}
                if not records or (page > 1 and ids <= seen_ids):
                    # an empty page, or the site showing the last page again: we've reached the end
                    complete = True
                    break
                seen_ids |= ids
                if keep is not None:
                    records = [r for r in records if keep(r, search)]
                wanted = self.cfg.search_cars(search)
                if wanted:
                    records = [r for r in records if any(car_accepts(c, r, search) for c in wanted)]
                for rec in records:
                    detailed = False
                    if search.get("details") and self.rules.allow_details and self._needs_details(rec):
                        conn.commit()  # don't hold the database's write lock while the page loads (sites run in parallel)
                        detailed = self._fill_details(rec)
                    listing_id, is_new = self.record(rec, run_id, search)
                    if detailed:
                        conn.execute("UPDATE listings SET details_checked_at = ? WHERE id = ?", (db.now(), listing_id))
                    conn.execute(
                        "INSERT INTO listing_searches (listing_id, search_id, first_run_id, last_run_id, missed_runs) "
                        "VALUES (?, ?, ?, ?, 0) ON CONFLICT(listing_id, search_id) DO UPDATE SET "
                        "last_run_id = excluded.last_run_id, missed_runs = 0",
                        (listing_id, search_id, run_id, run_id),
                    )
                    seen += 1
                    new += is_new
                conn.commit()
                log.info("%s page %s/%s: %s cars, %s new so far", search["name"], page, total, len(records), new)
                if search.get("quick") and new == new_before and page < total:
                    log.info("%s: quick check stopped at page %s, which had no new cars.", search["name"], page)
                    break
                new_before = new
                if page >= total:
                    complete = True
                    break
                if page >= search["max_pages"]:
                    log.warning("%s: stopped at max_pages=%s of %s; cars on later pages won't be marked missing.",
                                search["name"], search["max_pages"], total)
                    break
                page += 1
            if complete and only_some:
                log.info("%s: the site shows only some of its cars, so cars not seen aren't marked missing.", search["name"])
                complete = False
            if complete:
                self._mark_unseen(search, search_id, run_id)
        except at.LoadLimitReached as e:
            error = str(e)
            raise
        except at.BlockedError as e:
            code, error = BLOCKED, str(e)
            raise
        except at.SelectorError as e:
            code, error = LAYOUT_CHANGED, str(e)
            raise
        except Exception as e:
            code, error = ERRORS, str(e)
            raise
        finally:
            conn.commit()
            db.finish_run(conn, run_id, page_loads=self.fetcher.loads - loads_before, listings_seen=seen,
                          new_listings=new, complete=int(complete), exit_code=code, error=error)
        return seen, new, complete

    def _needs_details(self, rec: CarRecord) -> bool:
        if not rec.url:
            return False
        known = self.conn.execute(
            "SELECT 1 FROM listings WHERE site = ? AND site_listing_id = ? AND status != 'pending'",
            (rec.site, rec.site_listing_id),
        ).fetchone()
        return known is None and any(
            getattr(rec, f) is None for f in ("full_service_history", "write_off_category", "previous_owners", "seller_type")
        )

    def _fill_details(self, rec: CarRecord) -> bool:
        if not self._may_load(rec.url):
            return False
        html = self.fetcher.get(rec.url)
        page = self.adapter.parse_listing(html, self.fetcher.current_url)
        for k, v in page.fields.items():
            if getattr(rec, k, None) is None:
                setattr(rec, k, v)
        return True

    def backfill_details(self, limit: int, only_ids: set[int] | None = None) -> tuple[int, int]:
        """Open the advert page of cars for sale on this site that have no service history, owners or write-off
        status yet and haven't been checked before, and fill those in. Returns (pages read, cars that gained a field).

        For cars recorded before details = true was set on their search (that only reads pages of new cars)."""
        if not self.rules.allow_details:
            log.info("%s: skipping, allow_details = false for this site (usually because robots.txt forbids advert pages).", self.site)
            return 0, 0
        rows = self.conn.execute(
            "SELECT * FROM listings WHERE site = ? AND status = 'active' AND url IS NOT NULL AND details_checked_at IS NULL "
            "AND full_service_history IS NULL AND previous_owners IS NULL AND write_off_category IS NULL "
            "ORDER BY last_seen DESC",
            (self.site,),
        ).fetchall()
        if only_ids is not None:
            rows = [r for r in rows if r["id"] in only_ids]
        rows = rows[:limit]
        if not rows:
            return 0, 0
        run_id = db.start_run(self.conn, self.site, "(details backfill)")
        loads_before, code, error, read, filled = self.fetcher.loads, OK, None, 0, 0
        try:
            for row in rows:
                if not self._may_load(row["url"]):
                    continue
                html = self.fetcher.get(row["url"])
                page = self.adapter.parse_listing(html, self.fetcher.current_url)
                read += 1
                stamp = db.now()
                if page.gone:
                    self.delist(row, "the advert says it's no longer available")
                else:
                    fields = {k: v for k, v in page.fields.items() if k in CarRecord.__dataclass_fields__}
                    rec = CarRecord(site=row["site"], site_listing_id=row["site_listing_id"], url=row["url"],
                                    price_gbp=page.price_gbp, **fields)
                    self.record(rec, run_id, None, source="listing_page")
                    if any(fields.get(k) is not None for k in ("full_service_history", "previous_owners", "write_off_category")):
                        filled += 1
                self.conn.execute("UPDATE listings SET details_checked_at = ? WHERE id = ?", (stamp, row["id"]))
                self.conn.commit()
        except at.BlockedError as e:
            code, error = BLOCKED, str(e)
            raise
        except Exception as e:
            code, error = ERRORS, str(e)
            raise
        finally:
            self.conn.commit()
            db.finish_run(self.conn, run_id, page_loads=self.fetcher.loads - loads_before, listings_seen=read,
                          complete=int(error is None), exit_code=code, error=error)
        return read, filled

    def _may_load(self, url: str) -> bool:
        """robots.txt check for optional pages (listing pages). Skips the page rather than stopping the run."""
        allowed = getattr(self.fetcher, "allowed", None)
        if allowed is None or allowed(url):
            return True
        if url not in self._skipped:
            self._skipped.add(url)
            log.warning("Skipping %s: robots.txt disallows it.", url)
        return False

    def _mark_unseen(self, search: dict, search_id: int, run_id: int) -> None:
        """Cars this search used to show but didn't this time. After N complete runs in a row, they're 'missing'.

        Only the run where the count reaches N changes the status, so a watched car that is still for sale
        but now outside the search's filters isn't flagged again on every run.
        """
        conn, limit = self.conn, int(self.cfg.tracking["missing_after_runs"])
        conn.execute(
            "UPDATE listing_searches SET missed_runs = missed_runs + 1 WHERE search_id = ? AND last_run_id != ?",
            (search_id, run_id),
        )
        run_start = conn.execute("SELECT started_at FROM runs WHERE id = ?", (run_id,)).fetchone()["started_at"]
        rows = conn.execute(
            "SELECT l.* FROM listings l JOIN listing_searches ls ON ls.listing_id = l.id "
            "WHERE ls.search_id = ? AND ls.missed_runs = ? AND l.status = 'active' AND l.last_seen < ?",
            (search_id, limit, run_start),
        ).fetchall()
        stamp = db.now()
        for row in rows:
            conn.execute("UPDATE listings SET status = 'missing', status_changed_at = ? WHERE id = ?", (stamp, row["id"]))
            db.add_event(conn, "missing", f"No longer in '{search['name']}': {label(row)}, last {fmt_price(row['last_price'])}",
                         row["id"], row["vehicle_id"], search["name"], row["last_price"], None)
        conn.commit()

    # ------------------------------------------------------------------ watchlist and ageing

    def check_watched(self) -> int:
        """Visit the listing page of each watched car on this site that this run's searches didn't show."""
        rows = self.conn.execute(
            "SELECT l.* FROM listings l JOIN watchlist w ON w.vehicle_id = l.vehicle_id "
            "WHERE l.site = ? AND l.status IN ('active', 'missing', 'pending') AND l.url IS NOT NULL "
            "AND (l.last_seen IS NULL OR l.last_seen < ?)",
            (self.site, self.started_at),
        ).fetchall()
        if not rows:
            return 0
        run_id = db.start_run(self.conn, self.site, "(watchlist)")
        loads_before, code, error = self.fetcher.loads, OK, None
        try:
            for row in rows:
                if not self._may_load(row["url"]):
                    continue
                html = self.fetcher.get(row["url"])
                page = self.adapter.parse_listing(html, self.fetcher.current_url)
                if page.gone:
                    self.delist(row, "the advert says it's no longer available")
                    continue
                rec = CarRecord(site=row["site"], site_listing_id=row["site_listing_id"], url=row["url"],
                                price_gbp=page.price_gbp, **{k: v for k, v in page.fields.items() if k in CarRecord.__dataclass_fields__})
                self.record(rec, run_id, None, source="listing_page")
                self.conn.commit()
        except at.BlockedError as e:
            code, error = BLOCKED, str(e)
            raise
        except Exception as e:
            code, error = ERRORS, str(e)
            raise
        finally:
            self.conn.commit()
            db.finish_run(self.conn, run_id, page_loads=self.fetcher.loads - loads_before, listings_seen=len(rows),
                          complete=int(error is None), exit_code=code, error=error)
        return len(rows)

    def delist(self, row, why: str) -> None:
        stamp = db.now()
        self.conn.execute("UPDATE listings SET status = 'delisted', status_changed_at = ? WHERE id = ?", (stamp, row["id"]))
        days = _days_between(row["first_seen"], stamp)
        db.add_event(self.conn, "delisted",
                     f"Probably sold: {label(row)}, last {fmt_price(row['last_price'])} after {days} days listed ({why})",
                     row["id"], row["vehicle_id"], None, row["last_price"], None)

    def age_missing(self) -> int:
        days = int(self.cfg.tracking["delisted_after_days"])
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="microseconds")
        rows = self.conn.execute(
            "SELECT * FROM listings WHERE site = ? AND status = 'missing' AND status_changed_at < ?", (self.site, cutoff)
        ).fetchall()
        for row in rows:
            self.delist(row, f"not seen for {days} days")
        self.conn.commit()
        return len(rows)


def _days_between(a: str | None, b: str | None) -> int:
    if not a or not b:
        return 0
    return max(0, (datetime.fromisoformat(b) - datetime.fromisoformat(a)).days)


def car_accepts(car, rec: CarRecord, search: dict) -> bool:
    """The search's car rules (years, words to keep and to drop). `match_title = false` on a search trusts the
    site's own model filter, for sites whose card titles leave the model out (PistonHeads shows '2014 Alpina')."""
    texts = [rec.title, rec.subtitle, rec.make, rec.model, rec.raw.get("body")]
    return car.accepts(texts, rec.year, check_match=search.get("match_title", True), engine_cc=rec.raw.get("engine_cc"))


def searches_this_run(searches: list[dict], per_run: int, day: int | None = None) -> list[dict]:
    """The searches to run today when a site allows only `per_run` of them per run (0 = all).

    They're taken in turn by date, so with 5 searches and per_run = 1 each one runs every 5th day. No state is
    kept: the day number (days since 1 Jan year 1) picks the starting search.
    """
    if per_run <= 0 or len(searches) <= per_run:
        return list(searches)
    day = datetime.now().date().toordinal() if day is None else day
    start = (day * per_run) % len(searches)
    return [searches[(start + i) % len(searches)] for i in range(per_run)]


def run_site(conn: sqlite3.Connection, cfg: Config, site: str, searches: list[dict], fetcher,
             check_watched: bool = True) -> RunResult:
    """Run the given searches on one site, then the watchlist checks. Stops the site on a block or layout change."""
    result = RunResult(site)
    tracker = Tracker(conn, cfg, site, fetcher)
    sync_watchlist(conn, cfg)
    # Reference searches go last, so if the site's page-load cap runs out it's their pages that are left unread.
    searches = sorted(searches, key=lambda s: bool(s.get("reference")))
    try:
        for search in searches:
            try:
                seen, new, complete = tracker.run_search(search)
            except RobotsRefused as e:
                result.exit_code = max(result.exit_code, ERRORS)
                result.messages.append(f"{search['name']}: skipped, {e}")
                log.error("%s: %s", search["name"], e)
                continue
            result.seen += seen
            result.new += new
            result.messages.append(f"{search['name']}: {seen} cars, {new} new{'' if complete else ' (incomplete)'}")
        if check_watched and cfg.tracking.get("check_watched_missing", True):
            checked = tracker.check_watched()
            if checked:
                result.messages.append(f"watchlist: checked {checked} listing page(s)")
    except at.LoadLimitReached as e:
        result.messages.append(f"Stopped: {e}")
    except at.BlockedError as e:
        result.exit_code = BLOCKED
        result.messages.append(f"Stopped, looks blocked: {e}")
    except at.SelectorError as e:
        result.exit_code = LAYOUT_CHANGED
        result.messages.append(f"Stopped, layout changed: {e}")
    finally:
        result.page_loads = fetcher.loads
    tracker.age_missing()
    return result


def interval_hours(search: dict, default_hours: float = 0) -> float:
    """How often a search should run: every_hours, or every_days x 24, or [schedule] default_every_hours."""
    if search.get("every_hours"):
        return float(search["every_hours"])
    if search.get("every_days"):
        return float(search["every_days"]) * 24
    return float(default_hours or 0)


def last_run(conn: sqlite3.Connection, names: list[str], site: str | None = None) -> datetime | None:
    """When the latest successful run of any of these run names (on this site, if given) started."""
    marks = ", ".join("?" for _ in names)
    row = conn.execute(
        f"SELECT MAX(started_at) FROM runs WHERE search_name IN ({marks}) AND finished_at IS NOT NULL AND exit_code = 0"
        + (" AND site = ?" if site else ""), [*names, *([site] if site else [])]).fetchone()
    return datetime.fromisoformat(row[0]) if row and row[0] else None


def _due(conn, names: list[str], hours: float, now: datetime | None, site: str | None = None) -> bool:
    if not hours:
        return True
    last = last_run(conn, names, site)
    if last is None:
        return True
    now = now or datetime.now(timezone.utc)
    slack = min(timedelta(hours=3), timedelta(hours=hours * 0.1))  # so a run that starts a little early still counts
    return last <= now - timedelta(hours=hours) + slack


def search_due(conn: sqlite3.Connection, search: dict, now: datetime | None = None, default_hours: float = 0) -> bool:
    """Whether a full read of this search is due (see interval_hours). Searches with no interval are always due."""
    return _due(conn, [search["name"]], interval_hours(search, default_hours), now)


def watchlist_due(conn: sqlite3.Connection, site: str, hours: float, now: datetime | None = None) -> bool:
    """Whether this site's watched-car page checks are due ([schedule] watch_every_hours; 0 is every run)."""
    return _due(conn, ["(watchlist)"], hours, now, site)


QUICK = " (quick)"


def quick_due(conn: sqlite3.Connection, search: dict, now: datetime | None = None) -> bool:
    """Whether a quick check is due: quick_every_hours since the last quick or full read."""
    hours = search.get("quick_every_hours")
    return bool(hours) and _due(conn, [search["name"], search["name"] + QUICK], float(hours), now)


def quick_variant(search: dict) -> dict:
    """The search as a quick check: reads its newest-first URL (quick_url, if set) and stops at the first page with no
    new cars, up to quick_max_pages (3). Never marks cars missing, since it doesn't read every page."""
    out = {**search, "quick": True, "run_name": search["name"] + QUICK,
           "max_pages": int(search.get("quick_max_pages", 3)), "base_config": search}
    if search.get("quick_url"):
        out["url"] = search["quick_url"]
    return out


def sync_watchlist(conn: sqlite3.Connection, cfg: Config) -> None:
    """Make sure every car in tracker.toml's [[watchlist]] is in the database and watched."""
    for w in cfg.watchlist:
        add_watch_by_url(conn, w["url"], note=w.get("note"), target_price=w.get("target_price"), source="config")


def add_watch_by_url(conn, url: str, note=None, target_price=None, source="cli") -> int:
    """Watch a car by its advert URL. If it hasn't been seen yet, it's checked on the next run. Returns vehicle_id."""
    from .sites import ADAPTERS

    for name, adapter in ADAPTERS.items():
        listing_id = adapter.listing_id_from_url(url)
        if listing_id:
            break
    else:
        raise ValueError(f"Couldn't tell which site {url} is from, or find its listing ID.")
    row = conn.execute("SELECT * FROM listings WHERE site = ? AND site_listing_id = ?", (name, listing_id)).fetchone()
    if row is None:
        cur = conn.execute(
            "INSERT INTO vehicles (created_at) VALUES (?)", (db.now(),)
        )
        vehicle_id = cur.lastrowid
        conn.execute(
            "INSERT INTO listings (site, site_listing_id, url, vehicle_id, match_kind, status, status_changed_at) "
            "VALUES (?, ?, ?, ?, 'new', 'pending', ?)",
            (name, listing_id, url.split("?")[0], vehicle_id, db.now()),
        )
    else:
        vehicle_id = row["vehicle_id"]
    db.watch(conn, vehicle_id, note=note, target_price=target_price, source=source)
    return vehicle_id
