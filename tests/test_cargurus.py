"""Offline tests for the CarGurus UK adapter (added 2026-12-06).

cargurus_db9.html is a trimmed copy of /Cars/l-Used-Aston-Martin-DB9-d2870 captured in the tracker's browser on Fin's
Mac on 2026-12-06 (only the embedded search data is kept). cargurus_verification_required.html is the Fastly bot
check CarGurus showed for every page after that one."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import auto_trader as at  # noqa: E402
from tracker import cars as carmod, config, db  # noqa: E402
from tracker.fetcher import FakeFetcher  # noqa: E402
from tracker.runner import car_accepts, run_site, searches_this_run  # noqa: E402
from tracker.sites import adapter_for_url, get_adapter, page_kind  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "sites"
CARS = {c.name: c for c in carmod.DEFAULT_CARS}
BASE = "https://www.cargurus.co.uk"
DB9_URL = BASE + "/Cars/l-Used-Aston-Martin-DB9-d2870"

# robots.txt `User-agent: *` rules that matter here, as read on 2026-12-06 (shortened)
ROBOTS = """User-agent: trovitBot
Disallow: /

User-agent: *
Disallow: /Cars/detailListingJson.action
Disallow: /Cars/search
Disallow: /Cars/api/
Disallow: /Cars/inventorylisting/
Disallow: /Cars/l-*?*page=
Disallow: /Cars/t-*?*page=
Disallow: /Cars/m-*?*page=
Disallow: /details
Disallow: /search?
Allow: /search/resource/
"""

DB9_SEARCH = {"name": "cargurus-db9", "site": "cargurus", "path": "/Cars/l-Used-Aston-Martin-DB9-d2870",
              "model_id": "d2870", "car": "Aston Martin DB9", "max_pages": 1, "alert_new": True}


def fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def parse_db9():
    a = get_adapter("cargurus")
    return a, *a.parse_results(fixture("cargurus_db9.html"), DB9_URL, BASE)


def test_search_url_is_page_one_without_query():
    a = get_adapter("cargurus")
    assert a.search_url(DB9_SEARCH, 1, BASE) == DB9_URL
    assert a.search_url({"url": DB9_URL + "?page=2&sortType=PRICE"}, 2, BASE) == DB9_URL
    with pytest.raises(ValueError):
        a.search_url({"name": "x"}, 1, BASE)


def test_parses_every_car_from_the_embedded_data():
    a, records, pages = parse_db9()
    assert pages == 1
    assert len(records) == 24
    assert len({r.site_listing_id for r in records}) == 24
    r = next(r for r in records if r.site_listing_id == "158484757")
    assert r.title == "2007 Aston Martin DB9 V12 2dr Volante Touchtronic Auto"
    assert (r.make, r.model, r.year) == ("Aston Martin", "DB9", 2007)
    assert r.price_gbp == 35990
    assert r.mileage == 29000
    assert r.url == BASE + "/details/158484757"
    assert r.vin == "SCFAC0ZA67GB08873"
    assert r.seller_type == "Dealer"
    assert r.seller_name == "Dorset Sports Cars"
    assert r.seller_location == "Wimborne"
    assert r.fuel == "Petrol"
    assert r.colour == "Blue"
    assert r.raw["body"] == "Convertible"
    assert r.raw["deal_rating"] == "FAIR_PRICE"
    assert r.raw["cargurus_valuation"] == 39908
    assert r.raw["days_on_market"] == 3
    assert all(r.price_gbp for r in records)


def test_db9_cars_pass_the_db9_rules_and_model_filter():
    a, records, _ = parse_db9()
    assert all(a.keep(r, DB9_SEARCH) for r in records)
    assert all(car_accepts(CARS["Aston Martin DB9"], r, DB9_SEARCH) for r in records)
    assert not any(a.keep(r, {**DB9_SEARCH, "model_id": "d9999"}) for r in records)


def test_page_shows_only_some_cars_so_run_is_never_complete():
    a = get_adapter("cargurus")
    html = fixture("cargurus_db9.html")
    assert a.total_on_site(html) == 33
    assert a.partial_results(html, []) is True


def test_layout_change_is_reported():
    a = get_adapter("cargurus")
    with pytest.raises(at.SelectorError):
        a.parse_results("<html><body><p>33 vehicles found</p></body></html>", DB9_URL, BASE)


def test_bot_check_page_is_a_block():
    assert at.detect_block(fixture("cargurus_verification_required.html")) == "verification required"
    assert at.detect_block(fixture("cargurus_db9.html")) is None


def test_listing_ids_and_page_kinds():
    a = get_adapter("cargurus")
    assert a.listing_id_from_url(BASE + "/details/158484757?searchUuid=x") == "158484757"
    assert a.listing_id_from_url(BASE + "/Cars/inventorylisting/details/158484757") == "158484757"
    assert adapter_for_url(DB9_URL)[0] == "cargurus"
    assert page_kind(a, DB9_URL) == "search"
    assert page_kind(a, BASE + "/details/1") == "listing"


def test_robots_rules_allow_page_one_only():
    f = FakeFetcher({}, robots_txt={BASE: ROBOTS})
    assert f.allowed(DB9_URL)
    assert not f.allowed(DB9_URL + "?page=2")
    assert not f.allowed(BASE + "/details/158484757")
    assert not f.allowed(BASE + "/Cars/inventorylisting/viewDetailsFilterViewInventoryListing.action?zip=x")


def test_searches_take_turns_one_per_day():
    s = [{"name": n} for n in ("a", "b", "c")]
    picked = [searches_this_run(s, 1, day)[0]["name"] for day in range(6)]
    assert picked == ["a", "b", "c", "a", "b", "c"]
    assert searches_this_run(s, 0, 5) == s
    assert [x["name"] for x in searches_this_run(s, 2, 1)] == ["c", "a"]


def make_cfg(tmp_path, searches_per_run=1):
    return config.from_dict({
        "database": str(tmp_path / "t.db"),
        "sites": {"cargurus": {"terms": "allowed", "allow_details": False, "searches_per_run": searches_per_run}},
        "searches": [DB9_SEARCH],
    })


def test_run_records_cars_and_loads_one_page(tmp_path):
    cfg = make_cfg(tmp_path)
    assert cfg.sites["cargurus"].searches_per_run == 1
    assert cfg.sites["cargurus"].robots_in_browser is True
    conn = db.connect(cfg.database)
    f = FakeFetcher({DB9_URL: fixture("cargurus_db9.html")}, robots_txt={BASE: ROBOTS})
    result = run_site(conn, cfg, "cargurus", cfg.searches, f)
    assert result.exit_code == 0, result.messages
    assert result.seen == 24 and result.new == 24
    assert f.requested == [DB9_URL]
    run = conn.execute("SELECT complete FROM runs WHERE search_name = 'cargurus-db9'").fetchone()
    assert run["complete"] == 0  # 24 of 33 shown, so unseen cars aren't marked missing


def test_run_stops_on_bot_check(tmp_path):
    cfg = make_cfg(tmp_path)
    conn = db.connect(cfg.database)
    f = FakeFetcher({DB9_URL: fixture("cargurus_verification_required.html")}, robots_txt={BASE: ROBOTS})
    result = run_site(conn, cfg, "cargurus", cfg.searches, f)
    assert result.exit_code == 2  # BLOCKED
    assert result.seen == 0
