"""Browser capture: record cars from pages the user opened by hand, sent by the Chrome extension.

Nothing here fetches a page. The extension reads the page the user has open and posts a copy of it to
a small server on 127.0.0.1; the site's own adapter parses it, and the cars are stored exactly like a
tracker run would store them (source 'browser'). The same captures can also be imported from a JSON
file exported by the extension, for when the server wasn't running.

Run it with `python -m tracker capture`.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import auto_trader as at

from . import alerts, db
from . import cars as carmod
from .config import Config
from .runner import Tracker
from .sites import ADAPTERS, CarRecord, adapter_for_url, page_kind

log = logging.getLogger("tracker.capture")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_BODY = 30 * 1024 * 1024  # a stripped results page is well under 1 MB
SOURCE = "browser"
RUN_NAME = "(browser)"
EXTENSION_ORIGINS = ("chrome-extension://", "moz-extension://", "safari-web-extension://")
VERSION = 1


@dataclass
class Outcome:
    ok: bool
    site: str | None = None
    kind: str | None = None
    cars: int = 0
    new: int = 0
    price_changes: int = 0
    skipped_older: int = 0
    skipped_other: int = 0                                # cars that aren't one of the tracked cars, not stored
    by_car: dict[str, int] = field(default_factory=dict)  # tracked car name -> cars stored from this page
    message: str = ""
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


def normalise_time(value: str | None) -> str:
    """An ISO time from the extension, as UTC in the same format db.now() uses. Future times become now."""
    now = datetime.now(timezone.utc)
    if not value:
        return now.isoformat(timespec="microseconds")
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return now.isoformat(timespec="microseconds")
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return min(t.astimezone(timezone.utc), now).isoformat(timespec="microseconds")


class Ingestor:
    """Stores captures. Keeps one 'run' row per site for its lifetime, so the Runs page isn't flooded."""

    def __init__(self, conn: sqlite3.Connection, cfg: Config, save_html: Path | None = None,
                 debug_dir: Path = Path("debug"), send_alerts: bool = True):
        self.conn, self.cfg = conn, cfg
        self.save_html, self.debug_dir, self.send_alerts = save_html, debug_dir, send_alerts
        self.trackers: dict[str, Tracker] = {}
        self.runs: dict[str, dict] = {}
        self.total = Outcome(ok=True)

    def _tracker(self, site: str) -> Tracker:
        if site not in self.trackers:
            self.trackers[site] = Tracker(self.conn, self.cfg, site, fetcher=None, check_terms=False)
            run_id = db.start_run(self.conn, site, RUN_NAME)
            self.runs[site] = {"id": run_id, "seen": 0, "new": 0}
        return self.trackers[site]

    def ingest(self, capture: dict) -> Outcome:
        url = (capture.get("url") or "").strip()
        html = capture.get("html") or ""
        found = adapter_for_url(url)
        if not url or not found:
            return Outcome(ok=False, message=f"No site adapter for {url or 'a capture without a URL'}.")
        site, adapter = found
        kind = page_kind(adapter, url)
        if kind is None:
            return Outcome(ok=True, site=site, message="Not a results or listing page; nothing to read.")
        if not html:
            return Outcome(ok=False, site=site, kind=kind, message="The capture had no page content.")
        seen_at = normalise_time(capture.get("captured_at"))
        if self.save_html:
            self._save(self.save_html, site, kind, html)
        tracker = self._tracker(site)
        try:
            if kind == "listing":
                out = self._listing(tracker, site, adapter, url, html, seen_at)
            else:
                out = self._search(tracker, site, adapter, url, html, seen_at)
        except (at.SelectorError, at.BlockedError) as e:
            path = self._save(self.debug_dir, site, kind, html)
            self.conn.rollback()
            return Outcome(ok=False, site=site, kind=kind, message=f"{e} Page saved to {path}.")
        self.conn.commit()
        run = self.runs[site]
        run["seen"] += out.cars
        run["new"] += out.new
        db.finish_run(self.conn, run["id"], listings_seen=run["seen"], new_listings=run["new"], exit_code=0)
        for k in ("cars", "new", "price_changes", "skipped_older", "skipped_other"):
            setattr(self.total, k, getattr(self.total, k) + getattr(out, k))
        for name, n in out.by_car.items():
            self.total.by_car[name] = self.total.by_car.get(name, 0) + n
        if self.send_alerts:
            try:
                alerts.send(self.conn, self.cfg.alerts, self.cfg.deals)
            except Exception as e:  # events stay in the database; the next run sends them
                log.error("Couldn't send alerts: %s", e)
        return out

    # ------------------------------------------------------------------ page kinds

    def _search(self, tracker, site, adapter, url, html, seen_at) -> Outcome:
        base_url = tracker.rules.base_url
        records, _ = adapter.parse_results(html, url, base_url)
        out = Outcome(ok=True, site=site, kind="search")
        for rec in records:
            self._record(tracker, rec, seen_at, out)
        out.message = search_message(out)
        return out

    def _listing(self, tracker, site, adapter, url, html, seen_at) -> Outcome:
        out = Outcome(ok=True, site=site, kind="listing")
        lid = adapter.listing_id_from_url(url)
        if not lid:
            out.ok, out.message = False, f"Couldn't find the listing ID in {url}."
            return out
        page = adapter.parse_listing(html, url)
        row = self.conn.execute("SELECT * FROM listings WHERE site = ? AND site_listing_id = ?", (site, lid)).fetchone()
        if page.gone:
            if row is not None and row["status"] not in ("delisted", "pending"):
                tracker.delist(row, "you opened the advert and it said it's no longer available")
                out.message = "Advert has gone; marked as probably sold."
            else:
                out.message = "Advert has gone."
            return out
        fields = {k: v for k, v in page.fields.items() if k in CarRecord.__dataclass_fields__}
        if page.price_gbp is None and not fields.get("title"):
            out.message = "The page hadn't finished loading (no title or price found)."
            return out
        rec = CarRecord(site=site, site_listing_id=lid, url=url.split("?")[0].split("#")[0], price_gbp=page.price_gbp,
                        **fields)
        self._record(tracker, rec, seen_at, out)
        if out.skipped_other:
            out.message = "Not one of your tracked cars, so not recorded."
        else:
            car = next(iter(out.by_car), "car")
            out.message = f"New {car} recorded." if out.new else f"{car} updated."
        return out

    def _record(self, tracker: Tracker, rec: CarRecord, seen_at: str, out: Outcome) -> None:
        row = self.conn.execute(
            "SELECT last_seen, last_price FROM listings WHERE site = ? AND site_listing_id = ?",
            (rec.site, rec.site_listing_id),
        ).fetchone()
        if row is not None and row["last_seen"] and row["last_seen"] > seen_at:
            out.skipped_older += 1  # an imported capture older than what we already know
            return
        car = carmod.classify(self.cfg.cars, [rec.title, rec.subtitle, rec.make, rec.model], rec.year,
                              engine_cc=rec.raw.get("engine_cc"))
        if car == carmod.OTHER and row is None and not self.cfg.capture.get("keep_other"):
            out.skipped_other += 1  # e.g. a 330d on a BMW results page: not a tracked car, and not stored before
            return
        _, is_new = tracker.record(rec, self.runs[rec.site]["id"], None, source=SOURCE, seen_at=seen_at)
        out.cars += 1
        out.new += is_new
        out.by_car[car] = out.by_car.get(car, 0) + 1
        if row is not None and rec.price_gbp is not None and row["last_price"] not in (None, rec.price_gbp):
            out.price_changes += 1

    @staticmethod
    def _save(folder: Path, site: str, kind: str, html: str) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        path = folder / f"capture-{site}-{kind}-{stamp}.html"
        path.write_text(html, encoding="utf-8")
        return path


def search_message(out: Outcome) -> str:
    """'3 car(s) recorded (2 BMW 335i (F30), 1 Alpina B3/D3), 1 new. 12 other cars skipped.'"""
    if not out.cars and not out.skipped_other:
        return "No cars found on this page yet."
    parts = ", ".join(f"{n} {name}" for name, n in sorted(out.by_car.items(), key=lambda kv: -kv[1]))
    msg = f"{out.cars} car(s) recorded" + (f" ({parts})" if parts else "") + f", {out.new} new."
    if out.skipped_other:
        msg += f" {out.skipped_other} other car(s) skipped (not tracked)."
    return msg


# ---------------------------------------------------------------------- file import


def load_export(path: Path) -> list[dict]:
    """Captures from a file the extension exported: {"captures": [...]} or a bare list."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    captures = data.get("captures", []) if isinstance(data, dict) else data
    if not isinstance(captures, list):
        raise ValueError(f"{path} doesn't look like an export from the extension.")
    return sorted((c for c in captures if isinstance(c, dict)), key=lambda c: c.get("captured_at") or "")


def import_file(conn, cfg: Config, path: Path, **kwargs) -> Outcome:
    ing = Ingestor(conn, cfg, **kwargs)
    for c in load_export(path):
        out = ing.ingest(c)
        if not out.ok:
            ing.total.errors.append(f"{c.get('url')}: {out.message}")
    t = ing.total
    t.ok = not t.errors
    t.message = f"{t.cars} car sighting(s), {t.new} new, {t.price_changes} price change(s)" + (
        f", {t.skipped_older} older than what's stored" if t.skipped_older else "") + (
        f", {t.skipped_other} not tracked cars skipped" if t.skipped_other else "")
    return t


# ---------------------------------------------------------------------- local server


def origin_allowed(origin: str | None) -> bool:
    """Only the extension (or a local tool sending no Origin) may post. Web pages always send their Origin."""
    return not origin or origin.startswith(EXTENSION_ORIGINS)


def make_handler(ingestor: Ingestor):
    class Handler(BaseHTTPRequestHandler):
        server_version = "tracker-capture/1"

        def log_message(self, fmt, *args):  # route through logging, quietly
            log.debug("%s %s", self.address_string(), fmt % args)

        def _send(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self):  # no CORS: web pages can't preflight their way in
            self._send(403, {"ok": False, "message": "Not allowed."})

        def do_GET(self):
            if not origin_allowed(self.headers.get("Origin")):
                return self._send(403, {"ok": False, "message": "Not allowed."})
            if self.path.rstrip("/") in ("", "/status"):
                sites = [{"name": n, "hosts": list(getattr(a, "hosts", ()))} for n, a in ADAPTERS.items()]
                return self._send(200, {"ok": True, "version": VERSION, "sites": sites,
                                        "database": str(ingestor.cfg.database), "session": ingestor.total.as_dict()})
            self._send(404, {"ok": False, "message": "Unknown path."})

        def do_POST(self):
            if not origin_allowed(self.headers.get("Origin")):
                return self._send(403, {"ok": False, "message": "Not allowed."})
            if self.path.rstrip("/") != "/capture":
                return self._send(404, {"ok": False, "message": "Unknown path."})
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._send(415, {"ok": False, "message": "Send JSON."})
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY:
                return self._send(413, {"ok": False, "message": "Body missing or too large."})
            try:
                body = json.loads(self.rfile.read(length))
            except ValueError:
                return self._send(400, {"ok": False, "message": "Bad JSON."})
            captures = body.get("captures") if isinstance(body, dict) and "captures" in body else [body]
            results = []
            for c in captures if isinstance(captures, list) else []:
                if not isinstance(c, dict):
                    continue
                try:
                    out = ingestor.ingest(c)
                except Exception as e:  # keep serving; report it to the extension
                    log.exception("Capture failed for %s", c.get("url"))
                    ingestor.conn.rollback()
                    out = Outcome(ok=False, message=f"Tracker error: {e}")
                level = logging.INFO if out.ok else logging.WARNING
                log.log(level, "%s %s %s: %s", out.site or "?", out.kind or "", _short(c.get("url")), out.message)
                results.append(out.as_dict())
            self._send(200, {"ok": all(r["ok"] for r in results), "results": results})

    return Handler


def _short(url: str | None) -> str:
    return re.sub(r"^https?://(www\.)?", "", url or "")[:90]


def serve(conn, cfg: Config, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, **kwargs) -> None:
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("The capture server only listens on this computer (127.0.0.1).")
    ingestor = Ingestor(conn, cfg, **kwargs)
    server = HTTPServer((host, port), make_handler(ingestor))  # one thread: SQLite connections aren't shared
    print(f"Capture server listening on http://{host}:{port} and writing to {cfg.database}.")
    print("Browse Autotrader in Chrome as usual; cars on the pages you open are recorded. Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        t = ingestor.total
        print(f"Stopped. This session: {t.cars} car sighting(s), {t.new} new, {t.price_changes} price change(s).")
