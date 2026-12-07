"""Command line: python -m tracker <command>. Run `python -m tracker --help` for details."""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from . import alerts, config as config_mod, db
from .fetcher import BrowserFetcher, RobotsRefused
from .runner import (TERMS, TermsNotAllowed, add_watch_by_url, quick_due, quick_variant, run_site, search_due,
                     searches_this_run, sync_watchlist)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m tracker", description="Track car prices over time.")
    p.add_argument("--config", default=str(config_mod.DEFAULT_PATH), help="Path to tracker.toml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", help="Run saved searches and watchlist checks (what the daily schedule calls)")
    r.add_argument("--search", action="append", help="Only this saved search (repeatable). Default: all of them")
    r.add_argument("--site", help="Only searches on this site")
    r.add_argument("--max-page-loads", type=int, help="Override the site's page-load cap for this run")
    r.add_argument("--show-browser", action="store_true", help="Show the browser window instead of running headless")
    r.add_argument("--no-alerts", action="store_true", help="Record events but don't send them")

    w = sub.add_parser("watch", help="Manage the watchlist")
    wsub = w.add_subparsers(dest="watch_command", required=True)
    wa = wsub.add_parser("add", help="Watch a car by its advert URL")
    wa.add_argument("url")
    wa.add_argument("--target", type=int, help="Alert when the price is at or under this (GBP)")
    wa.add_argument("--note")
    wsub.add_parser("list", help="Show watched cars")
    wr = wsub.add_parser("remove", help="Stop watching a car")
    wr.add_argument("url")

    c = sub.add_parser("capture", help="Record cars from pages you open in Chrome (needs the browser extension)")
    c.add_argument("--port", type=int, default=8765)
    c.add_argument("--save-html", metavar="DIR", help="Also save every captured page here (for fixing selectors)")
    c.add_argument("--no-alerts", action="store_true", help="Record events but don't send them")

    im = sub.add_parser("import", help="Import a captures file exported from the browser extension")
    im.add_argument("file")
    im.add_argument("--no-alerts", action="store_true", help="Record events but don't send them")

    e = sub.add_parser("email", help="Read Autotrader alert emails into the tracker (never loads Autotrader's site)")
    e.add_argument("--days", type=int, help="How far back to look (default: [email] lookback_days)")
    e.add_argument("--file", action="append", type=Path, help="Read this .eml file or folder instead of the mailbox")
    e.add_argument("--dry-run", action="store_true", help="Show what the emails contain without saving anything")
    e.add_argument("--no-alerts", action="store_true", help="Record events but don't send them")

    dt = sub.add_parser("details", help="Fill in service history, owners and write-off status for cars already tracked, "
                                        "by opening their advert pages (once each)")
    dt.add_argument("--site", help="Only this site. Default: every site whose terms are allowed and allow_details = true")
    dt.add_argument("--search", help="Only cars found by this saved search")
    dt.add_argument("--limit", type=int, default=40, help="Most advert pages to open per site (default 40)")
    dt.add_argument("--show-browser", action="store_true")

    dl = sub.add_parser("deals", help="List the cars for sale with the best deal scores")
    dl.add_argument("--car", help="Only this tracked car, e.g. \"Aston Martin DB9\"")
    dl.add_argument("--top", type=int, default=15)

    ev = sub.add_parser("evaluate", help="Measure how accurate the expected price is on cars the model wasn't fitted on")
    ev.add_argument("--model", default="current", help="Price model to score (see tracker/evaluate.py MODELS)")
    ev.add_argument("--car", help="Only this tracked car")
    ev.add_argument("--time-split", nargs="?", const="auto", metavar="DATE",
                    help="Fit on cars on sale at DATE (default: when 3/4 of cars had been seen), predict later ones")
    ev.add_argument("--include-gone", action="store_true", help="Leave-one-out over sold/removed cars too")
    ev.add_argument("--min-price", type=int, default=0, metavar="GBP",
                    help="Leave out adverts priced under this (misread prices), from fitting and scoring alike")
    ev.add_argument("--csv", metavar="PATH", help="Also save each car's price and prediction here")
    mo = sub.add_parser("mot", help="Read DVSA's MOT test results (open data) to see how many miles each tracked car "
                                    "reaches. Streams about 5 GB a year; keeps only the tracked cars' tests")
    mo.add_argument("--year", type=int, action="append", help="Year of tests to read (repeatable). Default: 2024, 2025")
    mo.add_argument("--refresh", action="store_true", help="Read every month again, even ones already read")
    mo.add_argument("--report", action="store_true", help="Just show the numbers from what's already been read")
    mo.add_argument("--no-items", action="store_true", help="Skip the failure and advisory items (about 4.4 GB a year)")
    mh = sub.add_parser("mot-history", help="One car's full MOT record by reg, from DVSA's MOT History API "
                                            "(needs a free API key: see tracker/mot_history.py)")
    mh.add_argument("reg", nargs="*", help="Registration(s)")
    mh.add_argument("--watchlist", action="store_true", help="Every watched car whose reg is known")
    mh.add_argument("--refresh", action="store_true", help="Ask the API even if checked in the last 30 days")
    sub.add_parser("status", help="Show what's tracked and the last runs")
    pr = sub.add_parser("probe", help="Load page 1 of a saved search, save the HTML to debug/ and show what was read. Stores nothing")
    pr.add_argument("search", help="Name of a saved search")
    pr.add_argument("--show-browser", action="store_true")
    d = sub.add_parser("demo", help="Build a demo database with made-up history, to try the dashboard")
    d.add_argument("--path", default="data/demo.db")

    args = p.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s [%(threadName)s] %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler("tracker.log", encoding="utf-8")],
    )

    if args.command == "demo":
        from .demo import build

        path = build(Path(args.path))
        print(f"Demo database written to {path}. Open it with: streamlit run dashboard.py -- --db {path}")
        return 0

    try:
        cfg = config_mod.load(args.config)
    except config_mod.ConfigError as e:
        sys.exit(str(e))
    if args.command == "probe":
        return cmd_probe(cfg, args)
    conn = db.connect(cfg.database)

    if args.command == "run":
        return cmd_run(conn, cfg, args)
    if args.command == "watch":
        return cmd_watch(conn, cfg, args)
    if args.command == "email":
        code = cmd_email(conn, cfg, args)
        if not args.dry_run and not args.no_alerts:
            send_alerts(conn, cfg)
        return code
    if args.command == "status":
        return cmd_status(conn)
    if args.command == "details":
        return cmd_details(conn, cfg, args)
    if args.command == "deals":
        return cmd_deals(conn, cfg, args)
    if args.command == "evaluate":
        return cmd_evaluate(conn, cfg, args)
    if args.command == "mot":
        return cmd_mot(conn, cfg, args)
    if args.command == "mot-history":
        return cmd_mot_history(conn, args)
    if args.command in ("capture", "import"):
        from . import capture

        if args.command == "capture":
            capture.serve(conn, cfg, port=args.port, save_html=Path(args.save_html) if args.save_html else None,
                          send_alerts=not args.no_alerts)
            return 0
        out = capture.import_file(conn, cfg, Path(args.file), send_alerts=not args.no_alerts)
        print(out.message)
        for e in out.errors:
            print(f"  skipped {e}")
        return 0 if out.ok else 1
    return 1


def cmd_mot(conn, cfg, args) -> int:
    from . import mot

    if not args.report:
        print(f"Reading DVSA MOT results ({mot.SOURCE_PAGE}), Open Government Licence v3.0. Only tests of these groups "
              f"are kept: {', '.join(g.name for g in cfg.mot_groups)}")
        t = mot.ingest(conn, cfg.mot_groups, args.year, refresh=args.refresh, items=not args.no_items)
        print(f"{t['files']} file(s) read, {t['skipped']} already up to date; {t['rows_kept']:,} tests and "
              f"{t['items_kept']:,} failure/advisory items kept.\n")
    print(mot.report(mot.summary(conn)))
    return 0


def cmd_mot_history(conn, args) -> int:
    from . import mot_history as mh

    regs = list(args.reg)
    if args.watchlist:
        regs += [r[0] for r in conn.execute("SELECT DISTINCT v.reg FROM watchlist w JOIN vehicles v ON v.id = w.vehicle_id "
                                            "WHERE v.reg IS NOT NULL AND v.reg != ''")]
    if not regs:
        sys.exit("Give a registration, or --watchlist.")
    try:
        client = mh.Client()
    except mh.NotConfigured as e:
        sys.exit(str(e))
    code = 0
    for reg in dict.fromkeys(mh.normalise(r) for r in regs):
        try:
            rec = mh.lookup(conn, reg, client, max_age_days=0 if args.refresh else 30)
        except Exception as e:  # noqa: BLE001 - one bad reg shouldn't stop the rest
            print(f"{reg}: lookup failed ({e})")
            code = 1
            continue
        print(mh.describe(mh.check(rec)) if rec else f"{reg}: no MOT record (too new, or not a GB reg)")
        print()
    return code


def cmd_probe(cfg, args) -> int:
    """Check one saved search against the live site: robots.txt, page 1, and what the adapter reads from it."""
    import time

    import auto_trader as at

    from .sites import get_adapter

    search = cfg.search(args.search)
    rules = cfg.sites[search["site"]]
    if not rules.terms_ok:
        print(f"Not probing {search['site']}: its terms status in tracker.toml is '{rules.terms}'.")
        return TERMS
    adapter = get_adapter(search["site"])
    url = adapter.search_url(search, 1, rules.base_url)
    browser = dict(cfg.browser)
    if args.show_browser:
        browser["headless"] = False
    fetcher = BrowserFetcher(rules, browser)
    try:
        print(f"Search URL: {url}")
        html = fetcher.get(url)
    except RobotsRefused as e:
        print(f"Stopped: {e}")
        return 1
    except at.BlockedError as e:
        print(f"Stopped: {e}")
        return 2
    finally:
        fetcher.close()
    out = Path("debug") / f"probe-{search['site']}-{time.strftime('%Y%m%d-%H%M%S')}.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"Saved the page to {out}")
    try:
        records, total = adapter.parse_results(html, url, rules.base_url)
    except at.SelectorError as e:
        print(f"Couldn't read the page: {e}")
        return 3
    keep = getattr(adapter, "keep", None)
    kept = [r for r in records if keep is None or keep(r, search)]
    print(f"Found {len(records)} cars on page 1 ({len(kept)} match the search). Pages: {total or 'unknown'}")
    for r in records:
        mark = "  " if r in kept else "x "
        bits = [r.site_listing_id, str(r.year or "?"), r.title or "?", f"£{r.price_gbp:,}" if r.price_gbp else "no price",
                f"{r.mileage:,} mi" if r.mileage else "", r.raw.get("status", ""), r.seller_location or ""]
        print(mark + " | ".join(b for b in bits if b))
    next_url = adapter.search_url(search, 2, rules.base_url)
    print(f"Page 2 would be: {next_url} (robots.txt {'allows' if fetcher.allowed(next_url) else 'DISALLOWS'} it)")
    return 0


def plan_run(conn, cfg, args, now=None) -> dict[str, list[dict]]:
    """Which searches this run reads, per site: full reads that are due (every_hours / every_days / [schedule]
    default_every_hours), and quick checks (quick_every_hours) for searches whose full read isn't due yet.
    Searches named with --search always run in full."""
    if args.search:
        chosen = [cfg.search(n) for n in args.search]
    else:
        chosen, later = [], []
        default = cfg.schedule.get("default_every_hours", 0)
        for s in cfg.searches:
            if search_due(conn, s, now, default):
                chosen.append(s)
            elif quick_due(conn, s, now):
                chosen.append(quick_variant(s))
            else:
                later.append(s["name"])
        if later:
            logging.info("Not due yet: %s", ", ".join(later))
    if args.site:
        chosen = [s for s in chosen if s["site"] == args.site]
    plan: dict[str, list[dict]] = {}
    for s in chosen:
        plan.setdefault(s["site"], []).append(s)
    if args.site:
        plan.setdefault(args.site, [])
    if not plan and cfg.watchlist and not args.search:
        plan = {site: [] for site in cfg.sites}
    return plan


def _budget(conn, rules, site: str) -> int | None:
    """Page loads this site may still use today under daily_page_loads; None when it has no daily limit."""
    if not rules.daily_page_loads:
        return None
    from datetime import datetime, timedelta, timezone

    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="microseconds")
    return max(0, int(rules.daily_page_loads) - db.page_loads_since(conn, site, since))


def run_one_site(cfg, site: str, searches: list[dict], args) -> int:
    """One site, on its own database connection and browser, so sites can run side by side."""
    from dataclasses import replace

    from . import archive
    from .runner import watchlist_due

    import threading

    threading.current_thread().name = site  # log lines say which site they're from
    conn = db.connect(cfg.database)
    try:
        rules = replace(cfg.sites[site])
        if args.max_page_loads:
            rules.max_page_loads = args.max_page_loads
        left = _budget(conn, rules, site)
        if left is not None:
            if left <= 0:
                logging.info("%s: skipped, today's %s page loads are used up (daily_page_loads).", site, rules.daily_page_loads)
                return 0
            rules.max_page_loads = min(rules.max_page_loads, left)
        browser = dict(cfg.browser)
        if args.show_browser:
            browser["headless"] = False
        fetcher = archive.wrap(BrowserFetcher(rules, browser), site, cfg.archive)
        watch = watchlist_due(conn, site, cfg.schedule.get("watch_every_hours", 0))
        try:
            site_searches = [s for s in searches if s["site"] == site]
            if not args.search and rules.searches_per_run:
                site_searches = searches_this_run(site_searches, rules.searches_per_run)
                logging.info("%s: %s search(es) per run; today: %s", site, rules.searches_per_run,
                             ", ".join(s["name"] for s in site_searches))
            result = run_site(conn, cfg, site, site_searches, fetcher, check_watched=watch)
        except TermsNotAllowed as e:
            logging.error("%s", e)
            return TERMS
        except RobotsRefused as e:
            logging.error("%s", e)
            return 1
        except Exception as e:  # e.g. the browser or its driver wouldn't start
            logging.exception("%s: stopping after an error: %s", site, e)
            return 1
        finally:
            fetcher.close()
        for m in result.messages:
            logging.info("%s: %s", site, m)
        logging.info("%s: %s cars seen, %s new, %s page loads", site, result.seen, result.new, result.page_loads)
        return result.exit_code
    finally:
        conn.close()


class RunLock:
    """Stops a run starting while the previous one is still going (an hourly schedule with a slow site)."""

    def __init__(self, path: Path):
        self.path, self.handle = path, None

    def __enter__(self) -> bool:
        try:
            import fcntl
        except ImportError:  # Windows: no lock
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("w")
        try:
            fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def __exit__(self, *exc):
        if self.handle:
            self.handle.close()


def cmd_run(conn, cfg, args) -> int:
    from concurrent.futures import ThreadPoolExecutor

    from . import archive

    with RunLock(cfg.database.with_suffix(".run.lock")) as got:
        if not got:
            logging.info("Another run is still going; skipping this one.")
            return 0
        plan = plan_run(conn, cfg, args)
        if not plan and not cfg.email["enabled"]:
            print("Nothing to run: no searches are due, and there's no [[watchlist]] car or [email] section.")
            return 0
        removed = archive.prune(cfg.archive)
        if removed:
            logging.info("Archive: removed %s day folder(s) older than %s days", removed, cfg.archive["keep_days"])
        workers = max(1, int(cfg.schedule.get("parallel_sites", 3)))
        worst = 0
        if plan:
            with ThreadPoolExecutor(max_workers=min(workers, len(plan)), thread_name_prefix="site") as pool:
                for code in pool.map(lambda item: run_one_site(cfg, item[0], item[1], args), sorted(plan.items())):
                    worst = max(worst, code)
        if cfg.email["enabled"] and not args.search and args.site in (None, "autotrader"):
            from .email_ingest.mailboxes import not_set_up

            reason = not_set_up(cfg.email, cfg.database.parent)
            if reason:
                # A daily run shouldn't fail because email reading hasn't been set up yet.
                logging.info("Email: skipped, %s. Set it up under [email] in tracker.toml, or set enabled = false.", reason)
            else:
                worst = max(worst, cmd_email(conn, cfg, argparse.Namespace(days=None, file=None, dry_run=False)))
        if not args.no_alerts:
            send_alerts(conn, cfg)
        return worst


def send_alerts(conn, cfg) -> None:
    try:
        from . import deals

        found = deals.record_deal_events(conn, cfg)
        if found:
            logging.info("%s new good deal(s) found", found)
    except Exception as e:  # a scoring problem mustn't stop the other alerts
        logging.exception("Couldn't score deals: %s", e)
    try:
        sent = alerts.send(conn, cfg.alerts, cfg.deals)
        logging.info("%s alert(s) sent via %s", sent, cfg.alerts["channel"])
    except Exception as e:  # don't lose the run over a failed notification; events stay unsent for next time
        logging.error("Couldn't send alerts: %s", e)


def cmd_email(conn, cfg, args) -> int:
    from .email_ingest import ingest
    from .email_ingest.mailboxes import MailboxError, open_mailbox

    try:
        mailbox = open_mailbox(cfg.email, cfg.database.parent, files=args.file)
        result = ingest(conn, cfg, mailbox, days=args.days, dry_run=args.dry_run)
    except MailboxError as e:
        logging.error("%s", e)
        return 1
    except Exception as e:  # e.g. a login failure or a network error
        logging.exception("Email: stopping after an error: %s", e)
        return 1
    if args.dry_run:
        for a in result.parsed:
            when = f"{a.received_at:%Y-%m-%d %H:%M}" if a.received_at else "(no date)"
            print(f"{when} {a.sender} | {a.subject} | {len(a.cars)} car(s){' | price alert' if a.price_alert else ''}")
            for c in a.cars:
                r = c.record
                was = f" (was £{c.was_price_gbp:,})" if c.was_price_gbp else ""
                price = f"£{r.price_gbp:,}" if r.price_gbp is not None else "no price"
                miles = f"{r.mileage:,} miles" if r.mileage is not None else "no mileage"
                print(f"   {r.site_listing_id} | {r.year or '?'} {r.title or '(no title)'} | {r.subtitle or ''} | "
                      f"{price}{was} | {miles} | {r.seller_location or ''}")
        print(f"{result.emails} alert email(s), {result.cars} car(s); {result.skipped} skipped (read before or not an alert). "
              "Nothing saved (dry run).")
        return 0
    logging.info("Email: %s alert email(s), %s car sighting(s), %s new; %s skipped", result.emails, result.cars,
                 result.new, result.skipped)
    for subject in result.no_cars:
        logging.warning("Email: no cars found in '%s'", subject)
    return 0


def cmd_watch(conn, cfg, args) -> int:
    sync_watchlist(conn, cfg)
    if args.watch_command == "add":
        vid = add_watch_by_url(conn, args.url, note=args.note, target_price=args.target, source="cli")
        conn.commit()
        print(f"Watching vehicle {vid}. It's checked on every run.")
    elif args.watch_command == "remove":
        from .sites import ADAPTERS

        for name, adapter in ADAPTERS.items():
            lid = adapter.listing_id_from_url(args.url)
            if lid:
                row = conn.execute("SELECT vehicle_id FROM listings WHERE site = ? AND site_listing_id = ?", (name, lid)).fetchone()
                if row:
                    db.unwatch(conn, row["vehicle_id"])
                    print("Removed.")
                    return 0
        print("That car isn't on the watchlist.")
        return 1
    else:
        rows = conn.execute(
            "SELECT l.title, l.year, l.last_price, l.first_price, l.status, l.url, w.target_price, w.note "
            "FROM watchlist w JOIN listings l ON l.vehicle_id = w.vehicle_id ORDER BY l.last_seen DESC"
        ).fetchall()
        if not rows:
            print("The watchlist is empty.")
        for r in rows:
            price = f"£{r['last_price']:,}" if r["last_price"] else "not seen yet"
            target = f", target £{r['target_price']:,}" if r["target_price"] else ""
            print(f"{r['year'] or ''} {r['title'] or ''} | {price} | {r['status']}{target} | {r['url']}")
    return 0


def cmd_details(conn, cfg, args) -> int:
    from .runner import Tracker

    only = None
    if args.search:
        cfg.search(args.search)  # a clear error for a misspelt name
        only = {r[0] for r in conn.execute(
            "SELECT ls.listing_id FROM listing_searches ls JOIN searches s ON s.id = ls.search_id WHERE s.name = ?",
            (args.search,))}
    sites = [args.site] if args.site else sorted(
        r[0] for r in conn.execute("SELECT DISTINCT site FROM listings WHERE status = 'active'"))
    worst = 0
    for site in sites:
        rules = cfg.sites.get(site)
        if rules is None or not rules.terms_ok or not rules.allow_details:
            why = "not in tracker.toml" if rules is None else (
                f"terms are '{rules.terms}'" if not rules.terms_ok else "allow_details = false")
            logging.info("%s: skipped, %s", site, why)
            continue
        browser = dict(cfg.browser)
        if args.show_browser:
            browser["headless"] = False
        fetcher = BrowserFetcher(rules, browser)
        try:
            read, filled = Tracker(conn, cfg, site, fetcher).backfill_details(args.limit, only)
            logging.info("%s: read %s advert page(s), %s gained service history, owners or write-off status", site, read, filled)
        except RobotsRefused as e:
            logging.error("%s: %s", site, e)
            worst = max(worst, 1)
        except Exception as e:
            logging.exception("%s: stopping after an error: %s", site, e)
            worst = max(worst, 1)
        finally:
            fetcher.close()
    return worst


def cmd_deals(conn, cfg, args) -> int:
    from . import charts, deals

    market = deals.load_market(conn, cfg.cars)
    if args.car:
        market = market[market["car"] == args.car]
    scored = deals.score(market, deals.load_events(conn), cfg.deals) if not market.empty else None
    if scored is None or scored.empty:
        print("No cars for sale to score.")
        return 0
    info = market.set_index("id")
    top = scored.dropna(subset=["score_gbp"]).sort_values("score_gbp", ascending=False).head(args.top)
    for _, r in top.iterrows():
        c = info.loc[r["id"]]
        miles = f"{int(c['mileage']):,} mi" if c["mileage"] == c["mileage"] else "miles ?"
        print(f"£{int(r['score_gbp']):>7,} ({r['score_pct']:+.0f}%) | {c['name']} ({c['body']}) | £{int(c['price']):,}, "
              f"fair ~£{int(r['fair']):,} | {miles} | {charts.site_name(c['site'])}"
              + (f" | {r['flags']}" if r["flags"] else "") + (f" | {'EXCLUDED' if r['excluded'] else ''}" if r["excluded"] else ""))
    unscored = scored[scored["score_gbp"].isna()]
    thin = unscored["flags"].str.contains("Too few cars", na=False).sum()
    if len(unscored):
        print(f"{len(unscored)} car(s) not scored: {thin} with too few comparable cars for their model, "
              f"{len(unscored) - thin} with no price or year.")
    return 0


def cmd_evaluate(conn, cfg, args) -> int:
    import pandas as pd

    from . import deals, evaluate

    if args.model not in evaluate.MODELS:
        sys.exit(f"Unknown model {args.model!r}. Known: {', '.join(evaluate.MODELS)}")
    market = deals.load_market(conn, cfg.cars)
    if args.car:
        market = market[market["car"] == args.car]
    low = market["price"] < max(args.min_price, 500)
    if low.any() and not args.min_price:
        print(f"Note: {int(low.sum())} advert(s) priced under £500, probably misread. They are in the fit, as they are "
              f"for the deal score; add --min-price 500 to see accuracy without them.")
    if args.min_price:
        market = market[~(market["price"] < args.min_price)]
    if market.empty:
        print("No cars to evaluate.")
        return 0
    cutoff = None
    if args.time_split:
        cutoff = (evaluate.default_cutoff(market) if args.time_split == "auto"
                  else pd.Timestamp(args.time_split, tz="UTC"))
    res, table, base, what = evaluate.run(market, args.model, cutoff, args.include_gone)
    print(what)
    if res.empty:
        print("Nothing to predict.")
        return 0
    print(evaluate.report(table, base))
    print("avg £/% off: average miss; typical %: the middle car's miss; bias: + means the model guesses high; "
          "median-price %: the naive 'every car is worth the median' guess, for comparison.")
    if args.csv:
        res.to_csv(args.csv, index=False)
        print(f"Per-car results saved to {args.csv}")
    return 0


def cmd_status(conn) -> int:
    counts = conn.execute("SELECT status, COUNT(*) AS n FROM listings GROUP BY status").fetchall()
    print("Listings: " + (", ".join(f"{r['n']} {r['status']}" for r in counts) or "none yet"))
    print(f"Watched: {conn.execute('SELECT COUNT(*) FROM watchlist').fetchone()[0]}")
    ref = conn.execute(f"SELECT COUNT(*) FROM listings l WHERE {db.reference_only('l')}").fetchone()[0]
    if ref:
        print(f"Reference cars (for the price model, hidden from the dashboard unless they're a tracked car): {ref}")
    print("Last runs:")
    for r in conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 10"):
        print(f"  {r['started_at']} {r['site']} {r['search_name']}: {r['listings_seen']} seen, {r['new_listings']} new, "
              f"{r['page_loads']} loads, exit {r['exit_code']}{' (incomplete)' if not r['complete'] else ''}"
              f"{' - ' + r['error'] if r['error'] else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
