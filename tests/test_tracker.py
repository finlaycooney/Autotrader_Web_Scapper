"""Offline tests for the price tracker. No network: pages come from FakeFetcher."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import auto_trader as at  # noqa: E402
from tracker import alerts, config, db  # noqa: E402
from tracker.fetcher import FakeFetcher  # noqa: E402
from tracker.runner import Tracker, TermsNotAllowed, add_watch_by_url, run_site  # noqa: E402
from tracker.sites.autotrader import Autotrader, split_title  # noqa: E402

BASE = "https://www.autotrader.co.uk"
FIXTURES = Path(__file__).parent / "fixtures"


def card(lid, title, price, year, miles, town="Reading", fuel="Petrol"):
    return f"""
  <li>
    <a data-testid="search-listing-title" href="/car-details/{lid}"><h3>{title}</h3><p data-testid="search-listing-subtitle">5.9 V12 Touchtronic</p></a>
    <div data-testid="search-listing-price">£{price:,}</div>
    <ul data-testid="search-listing-specs"><li>{year} (58 reg)</li><li>{miles:,} miles</li><li>Automatic</li><li>{fuel}</li></ul>
    <p>Dealer rating 4.7 stars</p><p>{town} (20 miles)</p>
  </li>"""


def results(cards, page=1, pages=1):
    return f"""<html><head><title>Used Aston Martin DB9</title></head><body>
<p data-testid="pagination-show">Page {page} of {pages}</p>
<ul data-testid="desktop-search">{''.join(cards)}</ul></body></html>"""


SEARCH = {"name": "aston-martin-db9", "site": "autotrader", "make": "Aston Martin", "model": "DB9", "postcode": "W9 1HP",
          "max_pages": 5, "alert_new": True}


def make_cfg(tmp_path, terms="allowed", **extra):
    data = {
        "database": str(tmp_path / "cars.db"),
        "sites": {"autotrader": {"terms": terms}},
        "searches": [SEARCH],
        "alerts": {"channel": "none", "min_drop_gbp": 0},
        **extra,
    }
    return config.from_dict(data)


def url_for(page=1):
    return Autotrader().search_url(SEARCH, page, BASE)


@pytest.fixture
def setup(tmp_path):
    cfg = make_cfg(tmp_path)
    conn = db.connect(cfg.database)
    return cfg, conn


def run(conn, cfg, pages, **kw):
    fetcher = FakeFetcher(pages, **kw)
    return run_site(conn, cfg, "autotrader", cfg.searches, fetcher), fetcher


def events(conn, kind=None):
    q = "SELECT * FROM events" + (" WHERE kind = ?" if kind else "") + " ORDER BY id"
    return conn.execute(q, (kind,) if kind else ()).fetchall()


# ------------------------------------------------------------------ adapter

def test_search_url_from_filters_and_from_pasted_url():
    a = Autotrader()
    u = a.search_url(SEARCH, 2, BASE)
    assert u.startswith(BASE + "/car-search?")
    assert "make=Aston+Martin" in u and "model=DB9" in u and "postcode=W9+1HP" in u and "page=2" in u
    pasted = {"url": "https://www.autotrader.co.uk/car-search?make=Aston%20Martin&model=DB9&page=4&sort=price-asc"}
    u2 = a.search_url(pasted, 1, BASE)
    assert "page=" not in u2 and "sort=price-asc" in u2 and "model=DB9" in u2
    assert "page=3" in a.search_url(pasted, 3, BASE)


def test_split_title_handles_multi_word_makes():
    assert split_title("Aston Martin DB9") == ("Aston Martin", "DB9")
    assert split_title("Volkswagen Golf GTI") == ("Volkswagen", "Golf GTI")
    assert split_title("Land Rover Defender 110") == ("Land Rover", "Defender 110")
    assert split_title(None) == (None, None)


def test_parse_listing_page():
    a = Autotrader()
    page = a.parse_listing((FIXTURES / "details_page.html").read_text(), BASE + "/car-details/1")
    assert not page.gone
    assert page.fields["previous_owners"] == 1
    assert a.parse_listing("<p>Sorry, this advert is no longer available</p>", BASE + "/car-details/1").gone
    assert a.parse_listing("<p>Search results</p>", BASE + "/car-search?make=x").gone  # redirected away


# ------------------------------------------------------------------ config

def test_config_validation(tmp_path):
    with pytest.raises(config.ConfigError, match="terms"):
        config.from_dict({"sites": {"autotrader": {"terms": "yes"}}})
    with pytest.raises(config.ConfigError, match="no adapter"):
        config.from_dict({"sites": {"nosuchsite": {}}})
    with pytest.raises(config.ConfigError, match="no \\[sites.autotrader\\]"):
        config.from_dict({"searches": [{"name": "x"}]})


def test_example_config_loads():
    cfg = config.load(Path(__file__).resolve().parents[1] / "tracker.example.toml")
    assert cfg.sites["autotrader"].terms == "unchecked"
    assert cfg.searches[0]["model"] == "DB9"


def test_refuses_site_whose_terms_are_not_allowed(tmp_path):
    cfg = make_cfg(tmp_path, terms="unchecked")
    conn = db.connect(cfg.database)
    with pytest.raises(TermsNotAllowed, match="terms"):
        Tracker(conn, cfg, "autotrader", FakeFetcher({}))


# ------------------------------------------------------------------ tracking

def test_first_run_records_cars_and_new_listing_events(setup):
    cfg, conn = setup
    result, _ = run(conn, cfg, {url_for(): results([card(1, "Aston Martin DB9", 32000, 2008, 41000),
                                                   card(2, "Aston Martin DB9", 27500, 2006, 60000, town="Leeds")])})
    assert result.exit_code == 0 and result.seen == 2 and result.new == 2
    rows = conn.execute("SELECT * FROM listings ORDER BY site_listing_id").fetchall()
    assert [r["make"] for r in rows] == ["Aston Martin", "Aston Martin"]
    assert rows[0]["model"] == "DB9" and rows[0]["first_price"] == 32000
    assert conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 2
    assert len(events(conn, "new_listing")) == 2
    run_row = conn.execute("SELECT * FROM runs").fetchone()
    assert run_row["complete"] == 1 and run_row["page_loads"] == 1


def test_price_change_adds_observation_and_event_but_unchanged_does_not(setup):
    cfg, conn = setup
    run(conn, cfg, {url_for(): results([card(1, "Aston Martin DB9", 32000, 2008, 41000)])})
    run(conn, cfg, {url_for(): results([card(1, "Aston Martin DB9", 32000, 2008, 41000)])})
    assert conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 1
    run(conn, cfg, {url_for(): results([card(1, "Aston Martin DB9", 30500, 2008, 41000)])})
    obs = conn.execute("SELECT price_gbp FROM observations ORDER BY id").fetchall()
    assert [o["price_gbp"] for o in obs] == [32000, 30500]
    drop = events(conn, "price_drop")
    assert len(drop) == 1 and drop[0]["old_price"] == 32000 and drop[0]["new_price"] == 30500
    assert conn.execute("SELECT last_price FROM listings").fetchone()[0] == 30500


def test_missing_then_delisted(setup):
    cfg, conn = setup
    two = results([card(1, "Aston Martin DB9", 32000, 2008, 41000), card(2, "Aston Martin DB9", 27500, 2006, 60000)])
    one = results([card(1, "Aston Martin DB9", 32000, 2008, 41000)])
    run(conn, cfg, {url_for(): two})
    run(conn, cfg, {url_for(): one})
    status = lambda lid: conn.execute("SELECT status FROM listings WHERE site_listing_id = ?", (str(lid),)).fetchone()[0]
    assert status(2) == "active"  # one miss isn't enough
    run(conn, cfg, {url_for(): one})
    assert status(2) == "missing"
    assert len(events(conn, "missing")) == 1
    run(conn, cfg, {url_for(): one})
    assert len(events(conn, "missing")) == 1  # not repeated on later runs
    # Pretend it went missing 8 days ago
    old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    conn.execute("UPDATE listings SET status_changed_at = ? WHERE site_listing_id = '2'", (old,))
    run(conn, cfg, {url_for(): one})
    assert status(2) == "delisted"
    assert "Probably sold" in events(conn, "delisted")[0]["message"]


def test_incomplete_search_does_not_mark_missing(setup):
    cfg, conn = setup
    p1 = results([card(1, "Aston Martin DB9", 32000, 2008, 41000)], 1, 2)
    p2 = results([card(2, "Aston Martin DB9", 27500, 2006, 60000)], 2, 2)
    run(conn, cfg, {url_for(1): p1, url_for(2): p2})
    for _ in range(3):  # page-load cap of 1 stops before page 2
        result, _ = run(conn, cfg, {url_for(1): p1, url_for(2): p2}, max_page_loads=1)
        assert "Stopped" in " ".join(result.messages)
    assert conn.execute("SELECT status FROM listings WHERE site_listing_id = '2'").fetchone()[0] == "active"


def test_relisted_car_is_linked_to_the_same_vehicle(setup):
    cfg, conn = setup
    run(conn, cfg, {url_for(): results([card(1, "Aston Martin DB9", 32000, 2008, 41000)])})
    conn.execute("UPDATE listings SET status = 'delisted'")
    run(conn, cfg, {url_for(): results([card(9, "Aston Martin DB9", 30000, 2008, 41100)])})
    v = conn.execute("SELECT site_listing_id, vehicle_id, match_kind FROM listings ORDER BY id").fetchall()
    assert v[0]["vehicle_id"] == v[1]["vehicle_id"] and v[1]["match_kind"] == "likely"
    rel = events(conn, "relisted")
    assert len(rel) == 1 and "£32,000 → £30,000" in rel[0]["message"]


def test_two_live_lookalikes_are_different_cars(setup):
    cfg, conn = setup
    run(conn, cfg, {url_for(): results([card(1, "Aston Martin DB9", 32000, 2008, 41000),
                                       card(2, "Aston Martin DB9", 31000, 2008, 41200)])})
    ids = {r[0] for r in conn.execute("SELECT vehicle_id FROM listings")}
    assert len(ids) == 2


def test_watchlist_by_url_target_alert_and_listing_page_check(setup):
    cfg, conn = setup
    url = BASE + "/car-details/5?journey=x"
    vid = add_watch_by_url(conn, url, target_price=29000)
    conn.commit()
    assert conn.execute("SELECT status FROM listings").fetchone()[0] == "pending"
    page = "<html><body><h1>Aston Martin DB9</h1><p>£28,750</p><p>£450 p/m</p><p>2 owners</p></body></html>"
    # Not in the search results, so the run visits its listing page
    result, fetcher = run(conn, cfg, {url_for(): results([card(1, "Aston Martin DB9", 32000, 2008, 41000)]),
                                      BASE + "/car-details/5": page})
    assert BASE + "/car-details/5" in fetcher.requested
    row = conn.execute("SELECT * FROM listings WHERE site_listing_id = '5'").fetchone()
    assert row["status"] == "active" and row["last_price"] == 28750 and row["previous_owners"] == 2
    assert row["vehicle_id"] == vid
    assert len(events(conn, "target_hit")) == 1
    # Next run: the advert has gone
    run(conn, cfg, {url_for(): results([card(1, "Aston Martin DB9", 32000, 2008, 41000)]),
                    BASE + "/car-details/5": "<p>This advert is no longer available</p>"})
    assert conn.execute("SELECT status FROM listings WHERE site_listing_id = '5'").fetchone()[0] == "delisted"


def test_block_page_stops_with_exit_code_2(setup):
    cfg, conn = setup
    result, _ = run(conn, cfg, {url_for(): "<html><title>Just a moment</title><body>Checking your browser</body></html>"})
    assert result.exit_code == 2
    assert conn.execute("SELECT exit_code FROM runs").fetchone()[0] == 2


def test_layout_change_stops_with_exit_code_3(setup):
    cfg, conn = setup
    result, _ = run(conn, cfg, {url_for(): "<html><body><p>12 cars found</p></body></html>"})
    assert result.exit_code == 3


# ------------------------------------------------------------------ alerts

def test_alert_filters(setup, capsys):
    cfg, conn = setup
    run(conn, cfg, {url_for(): results([card(1, "Aston Martin DB9", 32000, 2008, 41000)])})
    run(conn, cfg, {url_for(): results([card(1, "Aston Martin DB9", 31950, 2008, 41000)])})
    a = {**cfg.alerts, "channel": "console", "min_drop_gbp": 100}
    # new_listing passes; the £50 drop is too small and the car isn't watched
    assert [e["kind"] for e in alerts.pending(conn, a)] == ["new_listing"]
    assert [e["kind"] for e in alerts.pending(conn, {**a, "min_drop_gbp": 0, "price_drop_scope": "all"})] == ["new_listing", "price_drop"]
    assert alerts.send(conn, a) == 1
    assert "ALERT New:" in capsys.readouterr().out
    assert alerts.pending(conn, a) == []  # everything marked handled


# ------------------------------------------------------------------ browser wiring

def test_browser_fetcher_wiring_with_a_stub_browser(setup, monkeypatch):
    """BrowserFetcher -> auto_trader.fetch_page -> load, without starting a real browser."""
    from tracker.fetcher import BrowserFetcher

    cfg, conn = setup
    pages = {url_for(): results([card(1, "Aston Martin DB9", 32000, 2008, 41000)])}

    class StubDriver:
        title = "Used cars"
        current_url = ""

        def quit(self):
            self.quit_called = True

    driver = StubDriver()
    from tracker.robots import RobotsGate, RobotsTxt

    robots = RobotsGate(fetch=lambda origin: RobotsTxt.parse("User-agent: *\nCrawl-delay: 9\nDisallow: /account\n"))
    monkeypatch.setattr(at, "make_driver", lambda *a: driver)
    monkeypatch.setattr(at, "load", lambda d, url: pages[url])
    monkeypatch.setattr(at.time, "sleep", lambda s: None)
    rules = cfg.sites["autotrader"]
    fetcher = BrowserFetcher(rules, {"name": "chrome", "headless": True}, robots=robots)
    result = run_site(conn, cfg, "autotrader", cfg.searches, fetcher)
    fetcher.close()
    assert result.exit_code == 0 and result.seen == 1
    assert fetcher.pacer.delay == 9.0  # robots.txt crawl-delay raised the delay
    assert getattr(driver, "quit_called", False)
