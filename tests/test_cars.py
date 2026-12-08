"""Telling the tracked cars apart: the 335i (F30), Alpina B3/D3 and DB9 rules, search filtering, and the dashboard."""
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tracker import cars, charts, config, db  # noqa: E402
from tracker.fetcher import FakeFetcher  # noqa: E402
from tracker.runner import run_site  # noqa: E402
from tracker.sites import get_adapter  # noqa: E402

CARS = cars.DEFAULT_CARS


@pytest.mark.parametrize("title, year, car, version", [
    ("BMW 3 Series 3.0 335i M Sport Saloon 4dr Petrol Auto", 2013, "BMW 335i (F30)", "M Sport Saloon"),
    ("BMW 3 Series 335i Luxury", 2012, "BMW 335i (F30)", "Saloon"),
    ("BMW 3 Series 3.0 335d M Sport Saloon xDrive", 2017, cars.OTHER, None),   # diesel
    ("BMW 3 Series 335i M Sport Coupe", 2012, cars.OTHER, None),              # E92
    ("BMW 3 Series 3.0 335i M Sport DCT Euro 5 2dr", 2012, cars.OTHER, None),  # E92, as Autotrader writes it
    ("BMW 3 Series 3.0 335i ActiveHybrid 3 Luxury Auto Euro 5 (s/s) 4dr", 2012, cars.OTHER, None),
    ("BMW 3 Series 3.0 335i M Sport Auto Euro 6 (s/s) 4dr", 2014, "BMW 335i (F30)", "M Sport Saloon"),
    ("BMW 3 Series 335i M Sport Touring", 2014, "BMW 335i (F30)", "M Sport Touring"),
    ("BMW 3 Series 335i Touring SE", 2010, "BMW 335i (E90)", "Touring"),      # E91: the older car since 2026-12-05
    ("BMW 3 Series 335i SE", 2010, "BMW 335i (E90)", "Saloon"),
    ("BMW 3 Series 335i Luxury Gran Turismo", 2014, "BMW 335i (F30)", "GT"),
    ("BMW ALPINA B3 BITURBO AUTO", 2016, "Alpina B3/D3", "B3 F30"),
    ("2014 Alpina D3 BiTurbo F30 Touring", 2014, "Alpina B3/D3", "D3 F30"),
    ("Alpina B3 S Biturbo Coupe E92", 2011, "Alpina B3/D3", "B3 E90"),
    ("Alpina D3 Bi-Turbo Touring", 2010, "Alpina B3/D3", "D3 E90"),
    ("Alpina B3 3.3 Saloon", 2001, "Alpina B3/D3", "B3 E46"),
    ("Alpina B3 3.2", 1997, "Alpina B3/D3", "B3 E36"),
    ("Alpina B3 Touring G21", 2021, cars.OTHER, None),                        # newer generation
    ("Alpina D3 S", 2021, cars.OTHER, None),
    ("Alpina B4 Biturbo", 2016, cars.OTHER, None),                            # 4 Series
    ("BMW 330d M Sport", 2014, cars.OTHER, None),
    ("Aston Martin DB9 Volante", 2008, "Aston Martin DB9", "Volante"),
    ("Aston Martin DB9", 2006, "Aston Martin DB9", "Coupe"),
])
def test_classify_and_version(title, year, car, version):
    assert cars.classify(CARS, [title], year) == car
    if version:
        assert cars.by_name(CARS, car).split([title], year) == version


def test_whole_words_only():
    c = cars.by_name(CARS, "BMW 335i (F30)")
    assert not c.matches_text("BMW 1335i")
    assert c.matches_text("BMW 335 i M Sport")


def test_config_cars_override_add_and_validate():
    cfg = config.from_dict({
        "sites": {"pistonheads": {"terms": "allowed"}},
        "cars": [{"name": "BMW 335i (F30)", "year_to": 2015}, {"name": "Porsche 911 (997)", "match": "911", "require": ["997"]}],
        "searches": [{"name": "a", "site": "pistonheads", "url": "https://www.pistonheads.com/buy/search?make-id=17",
                      "car": "bmw 335i (f30)"},
                     {"name": "b", "site": "pistonheads", "car": "BMW 335i (F30)", "enabled": False}],
    })
    assert cfg.car("BMW 335i (F30)").year_to == 2015
    assert cfg.car("BMW 335i (F30)").exclude  # the built-in fields it didn't set are kept
    assert cfg.car("Porsche 911 (997)").match == ["911"]
    assert [s["name"] for s in cfg.searches] == ["a"]  # enabled = false is left out of runs
    with pytest.raises(config.ConfigError, match="isn't a known car"):
        config.from_dict({"sites": {"pistonheads": {"terms": "allowed"}},
                          "searches": [{"name": "x", "site": "pistonheads", "car": "Ford Escort"}]})
    with pytest.raises(config.ConfigError, match="unknown field"):
        config.from_dict({"cars": [{"name": "x", "colour": "red"}]})


def test_example_config_has_the_new_cars():
    cfg = config.load(ROOT / "tracker.example.toml")
    by_car = {}
    for s in cfg.searches:
        for car in ([s["car"]] if isinstance(s.get("car"), str) else s.get("car") or [None]):
            by_car.setdefault(car, []).append(s["name"])
    assert "pistonheads-alpina-b3" in by_car["Alpina B3/D3"]
    # PistonHeads has no 335 model, so the 335i search reads petrol F30s; Collecting Cars waits for its bot check;
    # AA Cars has a 335 model page
    assert by_car["BMW 335i (F30)"] == ["pistonheads-335i", "theaa-335i"]
    assert by_car["BMW 335i (E90)"] == ["pistonheads-335i-e90", "theaa-335i"]
    assert by_car["Audi S4 (B8)"] == ["pistonheads-audi-s4", "parkers-audi-s4", "theaa-audi-s4", "classictrader-audi-s4",
                                      "cazoo-audi-s4", "cargurus-audi-s4"]  # the Collecting Cars ones are off
    assert by_car["Mazda MX-5 (NC)"] == ["pistonheads-mx5-nc", "parkers-mx5-nc", "theaa-mx5", "classictrader-mx5-nc",
                                         "cazoo-mx5", "cargurus-mx5-nc"]
    assert by_car["Mazda RX-8"] == ["pistonheads-rx8", "parkers-rx8", "theaa-rx8", "cazoo-rx8"]
    assert by_car["Mazda MX-5 (NB)"] == ["pistonheads-mx5-nb", "parkers-mx5-nb", "theaa-mx5", "classictrader-mx5-nb",
                                         "cazoo-mx5"]
    assert cfg.search("pistonheads-335i")["url"].endswith("fuel-type=PTL&make-id=17&model-id=1706")
    ph = get_adapter("pistonheads")
    assert ph.search_url(cfg.search("pistonheads-alpina-b3"), 1, ph.default_base_url) == \
        "https://www.pistonheads.com/buy/search?make-id=2904&model-id=3287"
    assert ph.search_url(cfg.search("pistonheads-alpina-d3"), 2, ph.default_base_url) == \
        "https://www.pistonheads.com/buy/search?make-id=2904&model-id=2908&page=2"


def lot(slug, title, bid):
    return (f'<li><a href="/for-sale/{slug}"><h3>{title}</h3></a>'
            f'<p>Current bid £{bid:,}</p><p>2 days</p><p>Surrey</p><p>12 Bids</p></li>')


CC_URL = "https://collectingcars.com/buy?query=335i"
CC_PAGE = "<html><body><ul>" + "".join([
    lot("2014-bmw-335i-m-sport", "2014 BMW 335i M Sport - 41,000 Miles", 14000),
    lot("2010-bmw-335i-coupe", "2010 BMW 335i Coupe - 70,000 Miles", 9000),
    lot("2015-bmw-335d", "2015 BMW 335d xDrive M Sport - 60,000 Miles", 11000),
]) + "</ul></body></html>"


def test_search_keeps_only_its_cars_adverts(tmp_path):
    cfg = config.from_dict({
        "database": str(tmp_path / "cars.db"),
        "sites": {"collectingcars": {"terms": "allowed"}},
        "searches": [{"name": "cc-335i", "site": "collectingcars", "query": "335i", "car": "BMW 335i (F30)"}],
        "alerts": {"channel": "none"},
    })
    conn = db.connect(cfg.database)
    run_site(conn, cfg, "collectingcars", cfg.searches, FakeFetcher({CC_URL: CC_PAGE}))
    assert [r["site_listing_id"] for r in conn.execute("SELECT site_listing_id FROM listings")] == ["2014-bmw-335i-m-sport"]


def test_match_title_false_trusts_the_sites_model_filter(tmp_path):
    page = "<html><body><ul>" + lot("2014-alpina-1", "2014 Alpina", 21000) + lot("2021-alpina-2", "2021 Alpina", 50000) + \
        "</ul></body></html>"
    cfg = config.from_dict({
        "database": str(tmp_path / "cars.db"),
        "sites": {"collectingcars": {"terms": "allowed"}},
        "searches": [{"name": "cc-b3", "site": "collectingcars", "query": "alpina b3", "car": "Alpina B3/D3",
                      "match_title": False}],
        "alerts": {"channel": "none"},
    })
    conn = db.connect(cfg.database)
    run_site(conn, cfg, "collectingcars", cfg.searches,
             FakeFetcher({"https://collectingcars.com/buy?query=alpina+b3": page}))
    # the title doesn't say B3, but the search does; the 2021 car is still too new
    assert [r["site_listing_id"] for r in conn.execute("SELECT site_listing_id FROM listings")] == ["2014-alpina-1"]


def test_chart_versions_use_the_car_column():
    df = pd.DataFrame([
        dict(id=1, vehicle_id=1, title="Alpina B3 Biturbo", subtitle=None, model="B3", make="Alpina", year=2015,
             car="Alpina B3/D3", last_price=30000, last_mileage=50000, seller_type="Dealer", site="pistonheads",
             name="2015 Alpina B3", seller_location="Leeds", status="active"),
        dict(id=2, vehicle_id=2, title="Aston Martin DB9", subtitle="Volante", model="DB9", make="Aston Martin",
             year=2008, car=None, last_price=35000, last_mileage=40000, seller_type="Dealer", site="pistonheads",
             name="2008 Aston Martin DB9", seller_location="Bath", status="active"),
    ])
    out = charts.prepare(df, CARS)
    assert list(out["body"]) == ["B3 F30", "Volante"]
    assert charts.price_vs_year(charts.ChartData(out)) is not None


@pytest.fixture
def mixed_db(tmp_path):
    """A database with a DB9 search, a 335i search and an Autotrader-email-style search holding both."""
    pytest.importorskip("streamlit")
    from tracker.sites.base import CarRecord
    from tracker.runner import Tracker

    cfg = config.from_dict({
        "database": str(tmp_path / "cars.db"),
        "sites": {"collectingcars": {"terms": "allowed"}, "pistonheads": {"terms": "allowed"}},
        "searches": [{"name": "cc-335i", "site": "collectingcars", "query": "335i", "car": "BMW 335i (F30)"}],
        "alerts": {"channel": "none"},
    })
    conn = db.connect(cfg.database)
    run_site(conn, cfg, "collectingcars", cfg.searches, FakeFetcher({CC_URL: CC_PAGE}))
    t = Tracker(conn, cfg, "pistonheads", FakeFetcher({}), check_terms=False)
    mixed = {"name": "emails", "site": "pistonheads"}
    sid = db.sync_search(conn, mixed)
    for i, (title, year, price) in enumerate([("Aston Martin DB9 Volante", 2008, 35000), ("Alpina D3 Biturbo Touring", 2015, 22000)]):
        lid, _ = t.record(CarRecord("pistonheads", str(900 + i), title=title, year=year, price_gbp=price), None, mixed)
        conn.execute("INSERT INTO listing_searches (listing_id, search_id) VALUES (?, ?)", (lid, sid))
    conn.commit()
    conn.close()
    return cfg.database


@pytest.mark.parametrize("car, expect_search", [("BMW 335i (F30)", "cc-335i"), ("Alpina B3/D3", "emails"),
                                                ("Aston Martin DB9", "emails")])
def test_dashboard_car_picker(mixed_db, monkeypatch, car, expect_search):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(sys, "argv", ["dashboard.py", "--db", str(mixed_db)])
    for page in ["Market", "Charts", "Car detail", "Watchlist"]:
        app = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60)
        app.session_state["page"] = page
        app.session_state["car"] = car
        app.run()
        assert not app.exception, (page, [e.value for e in app.exception])
        if page == "Market":
            assert app.sidebar.selectbox[0].value == car
            assert app.main.selectbox[0].value == "__every__"  # all of this car's adverts first
            assert app.main.selectbox[0].options[1].startswith(expect_search)
            assert any(m.value == "1" for m in app.metric if m.label == "For sale now")


def test_collecting_cars_make_and_live_search_drops_sold_lots():
    cc = get_adapter("collectingcars")
    page = "<html><body><ul>" + lot("2014-bmw-335i", "2014 BMW 335i M Sport - 41,000 Miles", 14000) + \
        '<li><a href="/for-sale/2004-alpina-b3s"><h3>2004 ALPINA (E46) B3 S COUPE</h3></a><p>Sold</p>' \
        "<p>Sign in to view sold price</p><p>02/11/2021</p></li></ul></body></html>"
    records, _ = cc.parse_results(page, CC_URL, cc.default_base_url)
    assert [(r.make, r.model) for r in records] == [("BMW", "335i M Sport"), ("ALPINA", "(E46) B3 S COUPE")]
    live = [r.site_listing_id for r in records if cc.keep(r, {"name": "x", "query": "alpina b3"})]
    sold = [r.site_listing_id for r in records if cc.keep(r, {"name": "y", "query": "alpina b3", "stage": "sold"})]
    assert live == ["2014-bmw-335i"] and sold == ["2014-bmw-335i", "2004-alpina-b3s"]


def ph_card(lid, title, sponsored=False):
    return (f'<li><a href="/buy/listing/{lid}"><h3>{title}</h3></a>' + ("<p>Sponsored</p>" if sponsored else "")
            + "<p>£11,995</p><p>2016</p><p>Saloon</p><p>94,370 miles</p><p>Trade seller</p><p>Leeds</p></li>")


def test_stops_when_site_ignores_page_param_even_if_sponsored_cards_change(tmp_path):
    """PistonHeads served page 1 again for ?page=2..15 on the petrol-F30 search; only the sponsored card changed."""
    base = "https://www.pistonheads.com/buy/search?fuel-type=PTL&make-id=17&model-id=1706"
    head = "<html><body><p>You've viewed 16 of 230 results</p><ul>"
    same = ph_card("21307752", "BMW 3 Series 3.0 335i M Sport Auto 4dr") + ph_card("100", "BMW 3 Series 320i Sport")
    pages = {base: head + same + ph_card("900", "Porsche 911", True) + "</ul></body></html>"}
    for n in range(2, 16):
        pages[f"{base}&page={n}"] = head + same + ph_card(str(900 + n), "Audi RS4", True) + "</ul></body></html>"
    cfg = config.from_dict({
        "database": str(tmp_path / "cars.db"),
        "sites": {"pistonheads": {"terms": "allowed"}},
        "searches": [{"name": "ph-335i", "site": "pistonheads", "url": base, "car": "BMW 335i (F30)", "max_pages": 16}],
        "alerts": {"channel": "none"},
    })
    conn = db.connect(cfg.database)
    fetcher = FakeFetcher(pages)
    run_site(conn, cfg, "pistonheads", cfg.searches, fetcher)
    assert fetcher.loads == 2
    assert [r[0] for r in conn.execute("SELECT site_listing_id FROM listings")] == ["21307752"]


def api_advert(lid, headline, year, cc, body="Saloon", price=11995):
    """Shaped like an advert from PistonHeads' "View more" answer (captured 2026-12-04)."""
    return {"id": lid, "headline": headline, "price": price, "isPriceOnApplication": False, "isPriceOnAuction": False,
            "isFeatured": False, "year": year, "makeAnalyticsName": "BMW", "modelAnalyticsName": "F30 3 Series [Post-12]",
            "seller": {"id": "1", "location": "Ilford, United Kingdom", "name": "MHAS", "sellerType": "Trade"},
            "specificationData": {"bodyType": body, "colour": "Black", "engineSize": cc, "fuelType": "Petrol",
                                  "mileage": 71800, "transmissionType": "Auto"}}


def test_pistonheads_pages_after_the_first_come_from_view_more_api(tmp_path):
    base = "https://www.pistonheads.com/buy/search?fuel-type=PTL&make-id=17&model-id=1706"
    search = {"name": "ph-335i", "site": "pistonheads", "url": base, "car": "BMW 335i (F30)", "max_pages": 16}
    ph = get_adapter("pistonheads")
    head = "<html><body><p>You've viewed 16 of 40 results</p><ul>"
    page1 = head + ph_card("21307752", "BMW 3 Series 3.0 335i M Sport Auto 4dr") + ph_card("100", "BMW 3 Series 320i Sport") + \
        "</ul></body></html>"
    api = lambda n, ads: {"data": {"searchPage": {"adverts": ads, "total": 40, "offset": (n - 1) * 16}}}  # noqa: E731
    pages = {
        base: page1,
        ph.api_page_url(search, 2, ph.default_base_url): api(2, [
            api_advert("201", "BMW 3 Series ", 2014, 2979),                     # no model in the headline: 2979 cc
            api_advert("202", "BMW 3 Series 320i M Sport", 2015, 1998),
            api_advert("203", "BMW 3 Series 335i M Sport Touring", 2014, 2979, body="Estate"),
            api_advert("204", "BMW 3 Series 340i M Sport", 2016, 2998),
        ]),
        ph.api_page_url(search, 3, ph.default_base_url): api(3, [api_advert("301", "BMW 335i Sport", 2013, 2979)]),
    }
    cfg = config.from_dict({"database": str(tmp_path / "cars.db"), "sites": {"pistonheads": {"terms": "allowed"}},
                            "searches": [search], "alerts": {"channel": "none"}})
    conn = db.connect(cfg.database)
    fetcher = FakeFetcher(pages, robots_txt={"https://www.pistonheads.com": "User-agent: *\nDisallow: /api/\nAllow: /api/graphql\n"})
    result = run_site(conn, cfg, "pistonheads", cfg.searches, fetcher)
    assert result.exit_code == 0 and fetcher.loads == 3
    assert "variables=" in fetcher.requested[1] and "offset%22%3A16" in fetcher.requested[1]
    rows = conn.execute("SELECT site_listing_id, title, subtitle, seller_location FROM listings ORDER BY site_listing_id").fetchall()
    assert [r[0] for r in rows] == ["201", "203", "21307752", "301"]  # 203 is a Touring
    assert tuple(rows[0])[2:] == ("3.0 Petrol Saloon Auto", "Ilford")


def test_pistonheads_view_more_refuses_unknown_url_params_and_reports_a_stale_query():
    ph = get_adapter("pistonheads")
    s = {"name": "x", "url": "https://www.pistonheads.com/buy/search?make-id=17&body-type=SAL"}
    assert ph.api_page_url(s, 2, ph.default_base_url) is None  # unknown parameter: read page 1 only, don't guess
    from auto_trader import SelectorError
    with pytest.raises(SelectorError, match="api_hash"):
        ph.parse_api({"errors": [{"message": "PersistedQueryNotFound"}]}, "u", ph.default_base_url)


def test_335i_engine_size_rule_doesnt_let_in_other_models():
    """A live run kept a 340i whose seller gave 2990 cc. Other model names rule an advert out whatever its engine."""
    c = cars.by_name(CARS, "BMW 335i (F30)")
    assert not c.accepts(["BMW 3 Series 3.0 340i M Sport Saloon 4dr Petrol Auto"], 2016, engine_cc=2990)
    assert not c.accepts(["BMW 3 Series"], 2016, engine_cc=2998)       # 340i engine, no model in the headline
    assert not c.accepts(["BMW 3 Series 330i M Sport"], 2014, engine_cc=2979)
    assert c.accepts(["BMW 3 Series"], 2014, engine_cc=2979)
    assert c.accepts(["BMW 3 SERIES 335i Luxury 4dr Step Auto [Professional Media]"], 2014)


@pytest.mark.parametrize("title, year, car, version", [
    ("BMW 3 Series 335i M Sport 4dr", 2009, "BMW 335i (E90)", "M Sport Saloon"),
    ("BMW 3 Series 3.0 335i SE Touring 5dr", 2008, "BMW 335i (E90)", "Touring"),
    ("BMW 3 Series 335i E90 M Sport", 2012, "BMW 335i (E90)", "M Sport Saloon"),
    ("BMW 3 Series 335i M Sport", 2012, "BMW 335i (F30)", "M Sport Saloon"),   # 2012 with no chassis code: F30
    ("BMW 3 Series 335i M Sport Coupe", 2009, cars.OTHER, None),               # E92
    ("BMW 3 Series 335i M Sport DCT 2dr", 2010, cars.OTHER, None),
    ("BMW 3 Series 335i Convertible", 2008, cars.OTHER, None),                 # E93
    ("BMW 3 Series 335d M Sport", 2009, cars.OTHER, None),
])
def test_e90_335i(title, year, car, version):
    assert cars.classify(CARS, [title], year) == car
    if version:
        assert cars.by_name(CARS, car).split([title], year) == version


def test_search_can_keep_several_cars(tmp_path):
    page = "<html><body><ul>" + lot("2009-bmw-335i", "2009 BMW 335i M Sport - 69,000 Miles", 10995) + \
        lot("2014-bmw-335i", "2014 BMW 335i M Sport - 41,000 Miles", 14000) + \
        lot("2009-bmw-335i-coupe", "2009 BMW 335i Coupe - 80,000 Miles", 8000) + "</ul></body></html>"
    cfg = config.from_dict({
        "database": str(tmp_path / "cars.db"),
        "sites": {"collectingcars": {"terms": "allowed"}},
        "searches": [{"name": "cc-335i", "site": "collectingcars", "query": "335i",
                      "car": ["BMW 335i (F30)", "BMW 335i (E90)"]}],
        "alerts": {"channel": "none"},
    })
    conn = db.connect(cfg.database)
    run_site(conn, cfg, "collectingcars", cfg.searches, FakeFetcher({CC_URL: page}))
    assert sorted(r[0] for r in conn.execute("SELECT site_listing_id FROM listings")) == ["2009-bmw-335i", "2014-bmw-335i"]
    with pytest.raises(config.ConfigError, match="isn't a known car"):
        config.from_dict({"sites": {"collectingcars": {"terms": "allowed"}},
                          "searches": [{"name": "x", "site": "collectingcars", "car": ["BMW 335i (F30)", "Ford Escort"]}]})


@pytest.mark.parametrize("title, year, car, version", [
    ("Audi S4 3.0 TFSI V6 Saloon 4dr", 2011, "Audi S4 (B8)", "B8 Saloon"),
    ("Audi B8.5 S4 Quattro", 2012, "Audi S4 (B8)", "B8.5 Saloon"),
    ("Audi S4 3.0 TFSI V6 Estate 5dr S Tronic", 2015, "Audi S4 (B8)", "B8.5 Avant"),
    ("Audi A4 S4 (2009/59) S4 TFSI Quattro Avant 5d S tronic", 2009, "Audi S4 (B8)", "B8 Avant"),
    ("Audi A4 S4 (2011/61) S4 TFSI Quattro Saloon 4d S Tronic", 2011, "Audi S4 (B8)", "B8 Saloon"),
    ("Audi A4 S4 Quattro Avant Black Edition 5d S Tronic", 2013, "Audi S4 (B8)", "B8.5 Avant"),
    ("Audi S4 3.0 TFSI V6 Tiptronic quattro 5dr", 2016, cars.OTHER, None),    # a B9: 8-speed Tiptronic
    ("Audi S4 3.0 TFSI V6 Saloon 4dr", 2017, cars.OTHER, None),               # B9, too late
    ("Audi S4 2.7 S4 Avant Quattro 5d", 2001, cars.OTHER, None),              # B5
    ("Audi S4 4.2 Cabriolet", 2006, cars.OTHER, None),                        # B7
    ("Audi RS4 Avant 4.2 FSI quattro", 2013, cars.OTHER, None),
    ("Audi S4 3.0 TDI V6 Saloon 4dr Diesel Tiptronic quattro", 2020, cars.OTHER, None),
])
def test_audi_s4_b8(title, year, car, version):
    assert cars.classify(CARS, [title], year) == car
    if version:
        assert cars.by_name(CARS, car).split([title], year) == version


def test_audi_s4_search_urls():
    cfg = config.load(ROOT / "tracker.example.toml")
    assert get_adapter("theaa").search_url(cfg.search("theaa-audi-s4"), 1, "https://www.theaa.com") == \
        "https://www.theaa.com/used-cars/audi/s4"
    assert get_adapter("cazoo").search_url(cfg.search("cazoo-audi-s4"), 1, "https://www.cazoo.co.uk") == \
        "https://www.cazoo.co.uk/cars/audi/s4/"
    assert get_adapter("classictrader").search_url(cfg.search("classictrader-audi-s4"), 1,
                                                  "https://www.classic-trader.com").startswith(
        "https://www.classic-trader.com/uk/cars/search/audi/s4")
    ph = get_adapter("pistonheads")
    assert ph.search_url({"make": "Audi", "model_id": "Audi S4"}, 1, ph.default_base_url) == \
        "https://www.pistonheads.com/buy/search?make-id=15&model-id=230"


@pytest.mark.parametrize("title, year, car, version", [
    ("Mazda MX-5 NC 1.8i Convertible", 2006, "Mazda MX-5 (NC)", "NC1 Roadster"),
    ("Mazda MX-5 Convertible (2008/08) 2.0i 2d Roadster Coupe", 2008, "Mazda MX-5 (NC)", "NC1 Roadster Coupe"),
    ("Mazda MX-5 Convertible (2012/62) 1.8i SE Roadster Coupe 2d", 2012, "Mazda MX-5 (NC)", "NC2 Roadster Coupe"),
    ("Mazda MX-5 Convertible (2011/61) 1.8i Kendo Convertible 2d", 2011, "Mazda MX-5 (NC)", "NC2 Roadster"),
    ("Mazda MX-5 2.0i Sport Tech Roadster Coupe", 2011, "Mazda MX-5 (NC)", "NC2 Roadster Coupe"),
    ("Mazda MX-5 2.0i Sport Tech Nav Roadster Coupe 2d", 2014, "Mazda MX-5 (NC)", "NC3 Roadster Coupe"),
    ("Mazda MX5 Mk3.5 2.0i Sport", 2008, "Mazda MX-5 (NC)", "NC2 Roadster"),   # facelift code beats the year
    ("Mazda MX-5 1.8", 2007, "Mazda MX-5 (NC)", "NC1 Roadster"),               # Classic Trader's short titles
    ("Mazda MX-5 1.6", 2001, "Mazda MX-5 (NB)", None),                         # NB, not NC
    ("Mazda MX-5 1.8i Sport", 2004, "Mazda MX-5 (NB)", None),                  # NB, too early for the NC
    ("Mazda MX-5 1.5 [131] SE-L 2dr", 2016, cars.OTHER, None),                 # ND
    ("Mazda MX-5 2.0 Sport Nav 2dr", 2015, cars.OTHER, None),                  # ND launch trim
    ("Mazda MX-5 RF 2.0 Sport Nav+ 2dr", 2017, cars.OTHER, None),
    ("Mazda MX-5 (ND) 2.0 SE-L", 2020, cars.OTHER, None),
    ("Mazda Eunos Roadster 1.8", 1996, cars.OTHER, None),
])
def test_mazda_mx5_nc(title, year, car, version):
    assert cars.classify(CARS, [title], year) == car
    if version:
        assert cars.by_name(CARS, car).split([title], year) == version


def test_mazda_mx5_search_urls():
    cfg = config.load(ROOT / "tracker.example.toml")
    assert get_adapter("theaa").search_url(cfg.search("theaa-mx5"), 1, "https://www.theaa.com") == \
        "https://www.theaa.com/used-cars/mazda/mx5"
    assert get_adapter("cazoo").search_url(cfg.search("cazoo-mx5"), 1, "https://www.cazoo.co.uk") == \
        "https://www.cazoo.co.uk/cars/mazda/mx-5/"
    assert get_adapter("classictrader").search_url(cfg.search("classictrader-mx5-nc"), 1,
                                                  "https://www.classic-trader.com").startswith(
        "https://www.classic-trader.com/uk/cars/search/mazda/mx-5/nc")
    ph = get_adapter("pistonheads")
    assert ph.search_url({"make": "Mazda", "model_id": "Mazda MX-5 Mk3"}, 1, ph.default_base_url) == \
        "https://www.pistonheads.com/buy/search?make-id=34&model-id=415"


@pytest.mark.parametrize("title, year, car, version", [
    ("Mazda MX-5 1.8 VS", 1998, "Mazda MX-5 (NB)", "NB1 Roadster"),
    ("Mazda MX-5 1.8 Icon Limited Edition", 2000, "Mazda MX-5 (NB)", "NB1 Roadster"),
    ("Mazda MX-5 Convertible (2002/52) 1.8i 2d (01)", 2002, "Mazda MX-5 (NB)", "NB2 Roadster"),
    ("Mazda MX-5 Convertible (2004/04) 1.8i Euphonic 2d", 2004, "Mazda MX-5 (NB)", "NB2 Roadster"),
    ("Mazda MX-5 Mk2.5 1.6 Arizona", 2001, "Mazda MX-5 (NB)", "NB2 Roadster"),
    ("Mazda MX-5 Coupe Type S", 2004, "Mazda MX-5 (NB)", "NB2 Coupe"),
    ("Mazda MX-5 1.6 Pop-up lights", 1993, cars.OTHER, None),                  # NA
    ("Mazda MX-5 1.8", 1997, cars.OTHER, None),                                # NA, too early
    ("Mazda MX-5 2.0i Sport", 2005, "Mazda MX-5 (NC)", None),                  # NC, the 2.0 rules out the NB
])
def test_mazda_mx5_nb(title, year, car, version):
    assert cars.classify(CARS, [title], year) == car
    if version:
        assert cars.by_name(CARS, car).split([title], year) == version


def test_mazda_mx5_nb_urls():
    cfg = config.load(ROOT / "tracker.example.toml")
    assert get_adapter("classictrader").search_url(cfg.search("classictrader-mx5-nb"), 1,
                                                  "https://www.classic-trader.com").startswith(
        "https://www.classic-trader.com/uk/cars/search/mazda/mx-5/nb")
    ph = get_adapter("pistonheads")
    assert ph.search_url({"make": "Mazda", "model_id": "Mazda MX-5 Mk2"}, 1, ph.default_base_url) == \
        "https://www.pistonheads.com/buy/search?make-id=34&model-id=1273"


@pytest.mark.parametrize("title, year, car, version", [
    ("Mazda RX-8 1.3 Coupe 4dr", 2004, "Mazda RX-8", "Series 1"),
    ("Mazda RX-8 1.3 4dr", 2009, "Mazda RX-8", "Series 2"),
    ("Mazda RX-8 2.6 R3 Coupe 4dr", 2009, "Mazda RX-8", "R3 Series 2"),
    ("Mazda RX-8 231ps 4d", 2008, "Mazda RX-8", "Series 1"),
    ("Mazda RX-8", 2016, cars.OTHER, None),                                    # PistonHeads mislabelled year
    ("Mazda RX-7 1.3 Twin Turbo", 1995, cars.OTHER, None),
])
def test_mazda_rx8(title, year, car, version):
    assert cars.classify(CARS, [title], year) == car
    if version:
        assert cars.by_name(CARS, car).split([title], year) == version


def test_mazda_rx8_urls():
    cfg = config.load(ROOT / "tracker.example.toml")
    assert get_adapter("theaa").search_url(cfg.search("theaa-rx8"), 1, "https://www.theaa.com") == \
        "https://www.theaa.com/used-cars/mazda/rx8"
    assert get_adapter("cazoo").search_url(cfg.search("cazoo-rx8"), 1, "https://www.cazoo.co.uk") == \
        "https://www.cazoo.co.uk/cars/mazda/rx-8/"
    ph = get_adapter("pistonheads")
    assert ph.search_url({"make": "Mazda", "model_id": "Mazda RX-8"}, 1, ph.default_base_url) == \
        "https://www.pistonheads.com/buy/search?make-id=34&model-id=419"


def test_volvo_d4():
    d4 = cars.by_name(cars.DEFAULT_CARS, "Volvo D4")
    assert d4.accepts(["Volvo V90 2.0 D4 Inscription Auto Euro 6 (s/s) 5dr"], 2017)
    assert d4.split(["Volvo V60 Cross Country D4 AWD"], 2016) == "V60 Cross Country"
    assert d4.split(["Volvo XC60 D4 SE Lux"], 2012) == "XC60"
    assert not d4.accepts(["Volvo XC90 2.0 D5 PowerPulse Momentum"], 2016)
    assert not d4.accepts(["BMW Alpina D4 Biturbo Coupe"], 2016)
    assert cars.classify(cars.DEFAULT_CARS, ["Volvo XC60 2.0 D4 R-Design"], 2016) == "Volvo D4"


def test_mazda6():
    m6 = cars.by_name(cars.DEFAULT_CARS, "Mazda 6")
    assert m6.accepts(["Mazda 6 2.2 SKYACTIV-D Sport Nav Tourer Auto Euro 6 (s/s) 5dr"], 2015)
    assert m6.accepts(["Mazda Mazda6 GT Sport TOP OF THE RANGE"], 2023)
    assert m6.split(["Mazda 6 2.2 SKYACTIV-D Sport Nav Tourer Auto Euro 6 (s/s) 5dr"], 2015) == "GJ Estate"
    assert m6.split(["Mazda 6 2.0 SKYACTIV-G SE-L Nav Euro 6 (s/s) 4dr"], 2019) == "GL Saloon"
    assert m6.split(["Mazda 6 2.3 MPS 4dr"], 2006) == "MPS GG Saloon"
    assert m6.split(["Mazda 6 2.0 TS2 5dr Hatchback"], 2010) == "GH Hatchback"
    assert not m6.accepts(["Mazda 6e Takumi Plus"], 2025)
    assert not m6.accepts(["Mazda 626 2.0 GLX"], 1999)
    assert not m6.accepts(["Mazda CX-60 2.5 PHEV Homura"], 2023)
    assert cars.classify(cars.DEFAULT_CARS, ["Mazda 6 2.0 SE-L Nav"], 2016) == "Mazda 6"


def test_mazda6_urls():
    ph = get_adapter("pistonheads")
    assert ph.search_url({"make": "Mazda", "model_id": "Mazda6"}, 1, ph.default_base_url) == \
        "https://www.pistonheads.com/buy/search?make-id=34&model-id=1216"
    aa = get_adapter("theaa")
    assert aa.search_url({"make": "Mazda", "model": "6"}, 1, aa.default_base_url) == "https://www.theaa.com/used-cars/mazda/6"
    cz = get_adapter("cazoo")
    assert cz.search_url({"make": "Mazda", "model": "Mazda6"}, 1, cz.default_base_url).rstrip("/").endswith("/cars/mazda/mazda6")
