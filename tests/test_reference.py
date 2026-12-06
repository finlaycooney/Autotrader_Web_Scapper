"""Reference searches: wider-market cars collected for the price model, kept off the dashboard and alerts."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from tracker import config, db, deals  # noqa: E402
from tracker.fetcher import FakeFetcher  # noqa: E402
from tracker.runner import run_site, search_due  # noqa: E402
from tracker.sites.autotrader import Autotrader  # noqa: E402
from test_tracker import SEARCH, card, results  # noqa: E402

REF = {**SEARCH, "name": "ref-wide", "make": "BMW", "model": "3 Series", "reference": True, "alert_new": True}


def setup(tmp_path, searches):
    cfg = config.from_dict({"database": str(tmp_path / "cars.db"), "sites": {"autotrader": {"terms": "allowed"}},
                            "searches": searches, "alerts": {"channel": "none"}})
    return cfg, db.connect(cfg.database)


def url(search, page=1):
    return Autotrader().search_url(search, page, "https://www.autotrader.co.uk")


def ref_only(conn):
    return {r["site_listing_id"]: r["ref"] for r in conn.execute(
        f"SELECT site_listing_id, {db.reference_only('l')} AS ref FROM listings l")}


def test_reference_cars_are_stored_without_alerts_and_hidden_unless_tracked(tmp_path):
    cfg, conn = setup(tmp_path, [REF])
    pages = {url(REF): results([card(1, "BMW 320d M Sport", 9000, 2015, 60000, fuel="Diesel"),
                                card(2, "Aston Martin DB9", 32000, 2008, 41000)])}
    run_site(conn, cfg, "autotrader", cfg.searches, FakeFetcher(pages))
    assert ref_only(conn) == {"1": 1, "2": 1}
    assert conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 2     # price history is kept
    assert conn.execute("SELECT COUNT(*) FROM events WHERE kind = 'new_listing'").fetchone()[0] == 0
    market = deals.load_market(conn, cfg.cars)
    assert list(market["site_listing_id"]) == ["2"]          # the DB9 is a real find; the 320d is model data only
    assert market.iloc[0]["car"] == "Aston Martin DB9"


def test_a_car_also_found_by_a_tracked_search_is_not_reference(tmp_path):
    cfg, conn = setup(tmp_path, [SEARCH, REF])
    same = results([card(1, "Aston Martin DB9", 32000, 2008, 41000)])
    run_site(conn, cfg, "autotrader", cfg.searches, FakeFetcher({url(SEARCH): same, url(REF): same}))
    assert ref_only(conn) == {"1": 0}


def test_reference_searches_run_last(tmp_path):
    cfg, conn = setup(tmp_path, [REF, SEARCH])
    fetcher = FakeFetcher({url(SEARCH): results([card(1, "Aston Martin DB9", 32000, 2008, 41000)]),
                           url(REF): results([card(2, "BMW 320d", 9000, 2015, 60000)])})
    run_site(conn, cfg, "autotrader", cfg.searches, fetcher)
    assert fetcher.requested[0] == url(SEARCH) and fetcher.requested[-1] == url(REF)


def test_every_days(tmp_path):
    cfg, conn = setup(tmp_path, [REF])
    weekly = {**REF, "every_days": 7}
    assert search_due(conn, weekly) and search_due(conn, REF)
    run_site(conn, cfg, "autotrader", [weekly], FakeFetcher({url(REF): results([card(2, "BMW 320d", 9000, 2015, 60000)])}))
    now = datetime.now(timezone.utc)
    assert not search_due(conn, weekly, now + timedelta(days=3))
    assert search_due(conn, weekly, now + timedelta(days=7) - timedelta(hours=2))   # a run that starts a bit early
    assert search_due(conn, REF)                                                    # no every_days: always due
