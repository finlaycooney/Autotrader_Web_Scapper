"""Offline tests for strict robots.txt handling and the non-Autotrader site adapters."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import auto_trader as at  # noqa: E402
from tracker import config, db  # noqa: E402
from tracker.fetcher import FakeFetcher  # noqa: E402
from tracker.robots import RobotsGate, RobotsRefused, RobotsTxt  # noqa: E402
from tracker.runner import run_site  # noqa: E402
from tracker.sites import ADAPTERS, get_adapter  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "sites"


def fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- robots.txt

PISTONHEADS_ROBOTS = """
User-agent: Mediapartners-Google
Disallow:

User-agent: Baiduspider
Disallow: /

User-agent: *
Disallow: /search
Disallow: /search.asp
Disallow: /classifieds/search
Disallow: /classifieds/used-cars/uk*
Disallow: /api/
Allow: /api/graphql
Disallow: *?Category=*
Disallow: *&seed=*
Disallow: *?seed=*
Disallow: *?token=*
"""

NICHOLAS_MEE_ROBOTS = """# robots.txt generated at https://keyloop.com
User-agent: *
Allow: /
Disallow: */vehicle-search/*
Disallow: *order=*
Disallow: */enquiry/*
Disallow: */api/*
Disallow: */ajax/*
Disallow: */search/*

User-agent: semaltspider
Disallow: */online-payments/*
Disallow: /
"""


@pytest.mark.parametrize("url,ok", [
    ("https://www.pistonheads.com/buy/search?make-id=14", True),
    ("https://www.pistonheads.com/buy/search?make-id=14&page=2", True),
    ("https://www.pistonheads.com/buy/listing/18930262", True),
    ("https://www.pistonheads.com/search?q=db9", False),
    ("https://www.pistonheads.com/search.asp", False),
    ("https://www.pistonheads.com/classifieds/used-cars/uk-aston", False),
    ("https://www.pistonheads.com/api/graphql", True),  # Allow is longer than Disallow: /api/
    ("https://www.pistonheads.com/api/listings", False),
    ("https://www.pistonheads.com/buy/listing/1?seed=3", False),  # wildcard rule, which urllib.robotparser misses
    ("https://www.pistonheads.com/buy/search?make-id=14&seed=9", False),
    ("https://www.pistonheads.com/robots.txt", True),
])
def test_pistonheads_robots(url, ok):
    assert RobotsTxt.parse(PISTONHEADS_ROBOTS).allowed(url) is ok


@pytest.mark.parametrize("url,ok", [
    ("https://www.nicholasmee.co.uk/aston-martin-car-sales/", True),
    ("https://www.nicholasmee.co.uk/aston-martin-car-sales/20901089-aston-martin-db6-mk2-vantage/", True),
    ("https://www.nicholasmee.co.uk/aston-martin-car-sales/search/", False),
    ("https://www.nicholasmee.co.uk/aston-martin-car-sales/enquiry/20901089-aston-martin-db6/", False),
    ("https://www.nicholasmee.co.uk/aston-martin-car-sales/?order=price", False),
])
def test_wildcard_and_allow_all_rules(url, ok):
    # "Allow: /" is shorter than every Disallow here, so the Disallow rules still win where they match
    assert RobotsTxt.parse(NICHOLAS_MEE_ROBOTS).allowed(url) is ok


def test_named_group_doesnt_apply_to_us():
    r = RobotsTxt.parse("User-agent: GPTBot\nDisallow: /\n\nUser-agent: *\nAllow: /\nCrawl-delay: 1\n")
    assert r.allowed("https://collectingcars.com/for-sale/2007-aston-martin-db9-17")
    assert r.crawl_delay == 1


def test_end_anchor_and_tie_goes_to_allow():
    r = RobotsTxt.parse("User-agent: *\nDisallow: /*.php$\nDisallow: /page\nAllow: /page\n")
    assert not r.allowed("https://x.test/a.php")
    assert r.allowed("https://x.test/a.php?x=1")
    assert r.allowed("https://x.test/page")


def test_no_robots_rules_means_allowed_and_unreadable_means_refused():
    assert RobotsTxt.parse("").allowed("https://x.test/anything")
    gate = RobotsGate(fetch=lambda origin: RobotsTxt([], disallow_all=True, reason="couldn't fetch it"))
    assert not gate.allowed("https://x.test/")
    with pytest.raises(RobotsRefused):
        gate.check("https://x.test/")


def test_robots_fetched_once_per_host():
    calls = []
    gate = RobotsGate(fetch=lambda origin: calls.append(origin) or RobotsTxt.parse(""))
    for u in ("https://a.test/1", "https://a.test/2", "https://b.test/1"):
        gate.check(u)
    assert calls == ["https://a.test", "https://b.test"]


def test_detect_block_ignores_recaptcha_notice_on_a_full_page():
    page = "<html><title>Used Aston Martins</title><body>" + ("<p>Aston Martin DB9 £30,000</p>" * 200) + \
        "<p>This site is protected by reCAPTCHA</p><script>grecaptcha.render()</script></body></html>"
    assert at.detect_block(page) is None
    assert at.detect_block("<html><title>Just a moment...</title><body>Checking your browser</body></html>")


# --------------------------------------------------------------------------- PistonHeads

PH = "https://www.pistonheads.com"
PH_SEARCH = {"name": "ph-db9", "site": "pistonheads", "make": "Aston Martin", "model": "DB9", "max_pages": 5, "alert_new": True}


def test_pistonheads_search_urls():
    ph = get_adapter("pistonheads")
    assert ph.search_url(PH_SEARCH, 1, PH) == f"{PH}/buy/search?make-id=14"
    assert ph.search_url(PH_SEARCH, 2, PH) == f"{PH}/buy/search?make-id=14&page=2"
    pasted = {**PH_SEARCH, "url": f"{PH}/buy/search?make-id=14&model-id=999&page=3"}
    assert ph.search_url(pasted, 1, PH) == f"{PH}/buy/search?make-id=14&model-id=999"
    with pytest.raises(ValueError):
        ph.search_url({**PH_SEARCH, "make": "Lotus"}, 1, PH)


def test_pistonheads_results_page():
    ph = get_adapter("pistonheads")
    records, pages = ph.parse_results(fixture("pistonheads_results.html"), f"{PH}/buy/search?make-id=14", PH)
    assert [r.site_listing_id for r in records] == ["21396590", "18930262", "20705693"]
    assert pages == 45  # 711 results, 16 a page
    vantage, coupe, volante = records
    assert vantage.raw.get("sponsored") and vantage.price_gbp == 169900
    assert coupe.title == "Aston Martin DB9 V12 2dr Touchtronic"
    assert (coupe.make, coupe.model, coupe.year, coupe.price_gbp, coupe.mileage) == ("Aston Martin", "DB9 V12 2dr Touchtronic", 2004, 32950, 34820)
    assert (coupe.seller_type, coupe.seller_location) == ("Private", "Norton Juxta Twycross")
    assert volante.price_gbp == 41995  # not the £399 p/m finance figure
    assert (volante.seller_type, volante.seller_location) == ("Dealer", "Hatfield")
    assert coupe.url == f"{PH}/buy/listing/18930262"
    # the Aston Martin page lists every model; the search keeps only DB9s
    assert [r.site_listing_id for r in records if ph.keep(r, PH_SEARCH)] == ["18930262", "20705693"]


def test_pistonheads_listing_page():
    ph = get_adapter("pistonheads")
    page = ph.parse_listing(fixture("pistonheads_listing.html"), f"{PH}/buy/listing/18930262")
    assert not page.gone
    assert page.price_gbp == 32950
    assert page.fields["mileage"] == 34820 and page.fields["year"] == 2004
    assert page.fields["previous_owners"] == 3 and page.fields["full_service_history"] == "Y"
    assert ph.parse_listing("<html><body><h1>Sorry, this advert has been removed</h1></body></html>", f"{PH}/buy/listing/1").gone
    assert ph.parse_listing("<html><body>Home</body></html>", f"{PH}/buy").gone  # redirected away from the listing
    assert ph.listing_id_from_url(f"{PH}/buy/listing/18930262?utm=x") == "18930262"


def ph_cfg(tmp_path):
    return config.from_dict({
        "database": str(tmp_path / "cars.db"),
        "sites": {"pistonheads": {"terms": "allowed"}},
        "searches": [PH_SEARCH],
        "alerts": {"channel": "none"},
    })


def test_pistonheads_run_end_to_end(tmp_path):
    cfg = ph_cfg(tmp_path)
    conn = db.connect(cfg.database)
    page1 = fixture("pistonheads_results.html")
    api2 = get_adapter("pistonheads").api_page_url(cfg.searches[0], 2, PH)
    repeat = {"data": {"searchPage": {"adverts": [{"id": "18930262", "price": 32950}, {"id": "20705693", "price": 41995}],
                                      "total": 732, "offset": 16}}}
    pages = {f"{PH}/buy/search?make-id=14": page1, api2: repeat}  # the site repeating itself: treated as the end
    fetcher = FakeFetcher(pages, robots_txt={PH: PISTONHEADS_ROBOTS})
    result = run_site(conn, cfg, "pistonheads", cfg.searches, fetcher)
    assert result.exit_code == 0 and result.seen == 2 and result.new == 2
    assert fetcher.requested == [f"{PH}/buy/search?make-id=14", api2]
    rows = conn.execute("SELECT site_listing_id, last_price FROM listings ORDER BY site_listing_id").fetchall()
    assert [tuple(r) for r in rows] == [("18930262", 32950), ("20705693", 41995)]
    run = conn.execute("SELECT complete FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    assert run["complete"] == 1


def test_disallowed_search_is_skipped_not_loaded(tmp_path):
    cfg = ph_cfg(tmp_path)
    conn = db.connect(cfg.database)
    fetcher = FakeFetcher({}, robots_txt={PH: "User-agent: *\nDisallow: /buy/\n"})
    result = run_site(conn, cfg, "pistonheads", cfg.searches, fetcher)
    assert fetcher.requested == []
    assert result.exit_code == 1 and "robots.txt" in result.messages[0]


def test_disallowed_listing_pages_are_skipped(tmp_path):
    cfg = ph_cfg(tmp_path)
    cfg.searches[0]["details"] = True
    conn = db.connect(cfg.database)
    api2 = get_adapter("pistonheads").api_page_url(cfg.searches[0], 2, PH)
    pages = {f"{PH}/buy/search?make-id=14": fixture("pistonheads_results.html"),
             api2: {"data": {"searchPage": {"adverts": [], "total": 2, "offset": 16}}}}
    fetcher = FakeFetcher(pages, robots_txt={PH: "User-agent: *\nDisallow: /buy/listing/\n"})
    result = run_site(conn, cfg, "pistonheads", cfg.searches, fetcher)
    assert result.seen == 2
    assert all("/buy/listing/" not in u for u in fetcher.requested)


def test_every_adapter_is_configurable():
    cfg = config.from_dict({"sites": {name: {"terms": "allowed"} for name in ADAPTERS}})
    for name, rules in cfg.sites.items():
        assert rules.base_url.startswith("https://"), name


# --------------------------------------------------------------------------- other sites

DB9 = {"name": "db9", "make": "Aston Martin", "model": "DB9", "max_pages": 5}


def parse(site, fixture_name, url=None, search=DB9):
    a = get_adapter(site)
    base = a.default_base_url
    url = url or a.search_url(search, 1, base)
    records, pages = a.parse_results(fixture(fixture_name), url, base)
    return a, records, pages, [r for r in records if a.keep(r, search)]


def summary(r):
    return (r.site_listing_id, r.year, r.price_gbp, r.mileage, r.raw.get("status"))


def test_search_urls_for_each_site():
    urls = {name: get_adapter(name).search_url({**DB9, "site": name}, 1, get_adapter(name).default_base_url)
            for name in ADAPTERS if name not in ("autotrader", "cargurus")}  # CarGurus needs a path (test_cargurus.py)
    assert urls == {
        "pistonheads": "https://www.pistonheads.com/buy/search?make-id=14",
        "collectingcars": "https://collectingcars.com/buy?query=db9",
        "carandclassic": "https://www.carandclassic.com/aston-martin/db9",
        "parkers": "https://www.parkers.co.uk/aston-martin/db9/for-sale/",
        "nicholasmee": "https://www.nicholasmee.co.uk/aston-martin-car-sales/",
        "mcgurk": "https://mcgurk.com/used-aston-martins-for-sale/",
        "chilternaston": "https://www.chilternaston.co.uk/aston-martin-sales/for-sale/",
        "justastons": "https://justastons.co.uk/used-car-sales/",
        "theaa": "https://www.theaa.com/used-cars/aston-martin/db9",
        "classictrader": "https://www.classic-trader.com/uk/cars/search/aston-martin/db-9",
        "cazoo": "https://www.cazoo.co.uk/cars/aston-martin/db9/",
    }
    cc = get_adapter("collectingcars")
    assert cc.search_url({**DB9, "stage": "sold"}, 2, cc.default_base_url) == "https://collectingcars.com/sold?query=db9&page=2"
    mg = get_adapter("mcgurk")
    assert mg.search_url({**DB9, "stock": "sold"}, 3, mg.default_base_url) == \
        "https://mcgurk.com/used-aston-martins-for-sale/recently-sold/page/3/"
    # dealer stock is one page, so there is no page 2 URL to read
    assert get_adapter("chilternaston").search_url(DB9, 2, "https://www.chilternaston.co.uk") == \
        "https://www.chilternaston.co.uk/aston-martin-sales/for-sale/"


def test_mcgurk_stock_and_sold():
    a, records, pages, kept = parse("mcgurk", "mcgurk_stock.html")
    assert [summary(r) for r in records] == [
        ("1964-aston-martin-db5", 1964, 599850, None, None),
        ("aston-martin-db9-volante-2008", 2008, 42850, None, "reserved"),
        ("aston-martin-db9-volante-2005", 2005, 35850, None, "reserved"),
    ]
    assert [r.title for r in kept] == ["Aston Martin DB9 Volante 2008", "Aston Martin DB9 Volante 2005"]
    assert kept[0].seller_name == "McGurk Performance Cars" and kept[0].seller_type == "Dealer"
    url = a.search_url({**DB9, "stock": "sold"}, 1, a.default_base_url)
    _, sold, pages, kept = parse("mcgurk", "mcgurk_sold.html", url=url)
    assert pages == 31
    # WooCommerce puts the £ in its own element: "£ | 299,850.00"
    assert [summary(r) for r in sold] == [("1963-aston-martin-db5-lhd-for-sale", 1963, None, None, "sold"),
                                          ("1970-aston-martin-db6-mk2-vantage", 1970, 299850, None, "sold")]
    assert kept == []
    page = a.parse_listing(fixture("mcgurk_listing.html"), "https://mcgurk.com/aston-martin-for-sale/aston-martin-db9-volante-2008/")
    assert (page.gone, page.price_gbp, page.fields["mileage"], page.fields["previous_owners"], page.fields["year"]) == \
        (False, 42850, 11733, 2, 2008)


def test_chiltern_stock():
    _, records, _, kept = parse("chilternaston", "chiltern_stock.html")
    assert [summary(r) for r in records] == [
        ("2019-aston-martin-rapide-amr", 2019, 139850, 5400, None),
        ("2007-aston-martin-db9-coupe", 2007, 34850, 37850, None),
        ("2006-aston-martin-db9-volante", 2006, None, 52000, "deposit taken"),
    ]
    assert records[1].title == "2007 Aston Martin DB9 Coupe"
    assert len(kept) == 2


def test_nicholas_mee_stock_cards_not_the_carousel():
    _, records, _, kept = parse("nicholasmee", "nicholasmee_stock.html")
    # the carousel slide for 20901089 comes first on the page; its stock card is the one read
    assert [summary(r) for r in records] == [
        ("21853036", 1965, None, 1431, None),  # "POA": the price in the page data isn't shown, so isn't used
        ("20901089", 1970, 399999, 41000, None),
        ("21691857", 2011, 59950, 17864, "reserved"),
    ]
    db9 = records[2]
    assert (db9.title, db9.model, db9.reg, db9.previous_owners) == \
        ("2011 Aston Martin DB9 Volante Le Sport", "DB9 Volante Le Sport", "GL61XDZ", 4)
    assert [r.site_listing_id for r in kept] == ["21691857"]


def test_just_astons_stock_grid_and_sold_cards_dropped():
    _, records, _, kept = parse("justastons", "justastons_stock.html")
    # the sold V8 Vantage 4.3 is left out; the "special offer" tile doesn't add a duplicate
    assert [summary(r) for r in records] == [
        ("aston-martin-v8-vantage-4-7-manual", 2007, 27000, 65000, None),
        ("aston-martin-db7-vantage-volante", 2004, 39000, 9000, None),
        ("volkswagen-e-golf", 2011, 38500, 2100, None),
    ]
    # the card heading is a placeholder ("Aston Martin 2004 Vantage 330"); the photo's alt text is the real title
    assert records[1].title == "Aston Martin DB7 Vantage Volante"
    assert kept == []


def test_collecting_cars_live_and_sold():
    _, live, _, kept = parse("collectingcars", "collectingcars_live.html")
    (lot,) = kept
    # the lot sits in a grid next to promo tiles, so its card stops at its own <li>
    assert summary(lot) == ("2007-aston-martin-db9-17", 2007, 15500, 21390, "live")
    assert lot.title == "2007 Aston Martin DB9 - 21,390 Miles"
    assert lot.raw["bids"] == 40 and lot.seller_location == "Norfolk" and lot.subtitle == "Current bid"
    a = get_adapter("collectingcars")
    url = a.search_url({**DB9, "stage": "sold"}, 1, a.default_base_url)
    _, sold, pages, _ = parse("collectingcars", "collectingcars_sold.html", url=url)
    assert pages == 3
    assert [summary(r) for r in sold] == [
        ("2007-aston-martin-db9-16", 2007, 21001, 66000, "sold"),  # mileage only in the page data
        # the page data has a price, but the card asks you to sign in to see it, so it isn't used
        ("2013-aston-martin-db9-4", 2013, None, 41200, "sold"),
        ("2016-aston-martin-db9-gt-007-bond-edition", 2016, 85000, 13290, "sold"),
    ]
    assert sold[0].raw["ended"] == "2026-11-02" and sold[1].raw.get("price_hidden")
    assert sold[0].raw["bids"] == 39 and sold[1].seller_location == "Meaux"


def test_collecting_cars_never_uses_hidden_sold_prices():
    from tracker.sites.collectingcars import embedded_lots

    a = get_adapter("collectingcars")
    url = a.search_url({**DB9, "stage": "sold"}, 1, a.default_base_url)
    html = fixture("collectingcars_sold.html")
    # a card with no price text: the data's price is used only when the site says it's public
    html = html.replace("<p>Sold £21,001</p>", "")
    records, _ = a.parse_results(html, url, a.default_base_url)
    assert records[0].price_gbp == 21001
    hidden = html.replace('"isSoldPriceHidden":false,"listingStage":"sold","location":"Norfolk"',
                          '"isSoldPriceHidden":true,"listingStage":"sold","location":"Norfolk"')
    records, _ = a.parse_results(hidden, url, a.default_base_url)
    assert records[0].price_gbp is None and records[0].raw.get("price_hidden")
    # JSON embedded inside a JS string is read too
    escaped = '<script>self.push([1,"{\\"objectID\\":\\"1\\",\\"slug\\":\\"x-db9\\"}"])</script>'
    assert list(embedded_lots(escaped)) == ["x-db9"]


def test_parkers_results():
    a, records, pages, kept = parse("parkers", "parkers_results.html")
    assert [summary(r) for r in records] == [
        ("917674580596127", 2007, 23495, 64316, None),
        ("723714580561737", 2007, 24000, 59958, None),
        ("805344579815972", 2008, 31490, 58618, None),
    ]
    r = records[2]
    assert (r.title, r.subtitle, r.seller_name, r.seller_location) == \
        ("Aston Martin DB9 Coupe (2008/08)", "V12 Volante Touchtronic (470bhp) 2d Auto", "Auto Clicker Ltd", "Congleton")
    assert pages is None and len(kept) == 3
    # the page says 18 for sale but shows fewer, so a run can't mark unseen cars missing
    assert a.partial_results(fixture("parkers_results.html"), records)
    # adverts and the full results list are disallowed by robots.txt, and are never loaded
    robots = RobotsTxt.parse(PARKERS_ROBOTS)
    assert robots.allowed(a.search_url(DB9, 1, a.default_base_url))
    assert not robots.allowed(records[0].url)
    assert not robots.allowed("https://www.parkers.co.uk/cars-for-sale/search-results/?_qs=abc")
    with pytest.raises(at.SelectorError):
        get_adapter("parkers").parse_results("<html><body>Parkers has 32 for sale</body></html>",
                                             "https://www.parkers.co.uk/aston-martin/db9/for-sale/", "https://www.parkers.co.uk")


PARKERS_ROBOTS = """User-agent: *
Disallow: /*usedcfs
Disallow: /*?*_qs=*
Disallow: */company-car-tax/?*yearplate*
Disallow: /purchase/*
Disallow: /*itm_source=bibblio
Disallow: /*itm_source=Bibblio

User-agent: Alexibot
User-agent: CheeseBot
Disallow: /
"""


def test_parkers_run_is_incomplete_so_hidden_cars_stay_put(tmp_path):
    cfg = config.from_dict({
        "database": str(tmp_path / "cars.db"),
        "sites": {"parkers": {"terms": "allowed"}},
        "searches": [{**DB9, "name": "parkers-db9", "site": "parkers", "max_pages": 4}],
        "alerts": {"channel": "none"},
    })
    conn = db.connect(cfg.database)
    url = "https://www.parkers.co.uk/aston-martin/db9/for-sale/"
    fetcher = FakeFetcher({url: fixture("parkers_results.html")}, robots_txt={"https://www.parkers.co.uk": PARKERS_ROBOTS})
    result = run_site(conn, cfg, "parkers", cfg.searches, fetcher)
    assert result.exit_code == 0 and result.seen == 3 and fetcher.requested == [url]
    assert "(incomplete)" in result.messages[0]


def test_car_and_classic_results():
    _, records, _, kept = parse("carandclassic", "carandclassic_results.html")
    assert [summary(r) for r in records] == [
        ("C2124006", 2008, 34995, 52000, None),
        ("C1834846", 2005, 27500, 61400, None),
        ("auction-2008-aston-martin-db9-8qEXP8", 2008, 30250, None, "sold"),
    ]
    assert len(kept) == 3


def test_dealer_run_end_to_end_with_robots(tmp_path):
    robots = ("User-agent: *\nDisallow: /wp-content/uploads/wc-logs/\nDisallow: /*?add-to-cart=\n"
              "Disallow: /wp-admin/\nAllow: /wp-admin/admin-ajax.php\n\nUser-agent: *\nDisallow:\n")
    cfg = config.from_dict({
        "database": str(tmp_path / "cars.db"),
        "sites": {"mcgurk": {"terms": "allowed"}},
        "searches": [{**DB9, "name": "mcgurk-db9", "site": "mcgurk", "alert_new": True}],
        "alerts": {"channel": "none"},
    })
    conn = db.connect(cfg.database)
    fetcher = FakeFetcher({"https://mcgurk.com/used-aston-martins-for-sale/": fixture("mcgurk_stock.html")},
                          robots_txt={"https://mcgurk.com": robots})
    result = run_site(conn, cfg, "mcgurk", cfg.searches, fetcher)
    assert result.exit_code == 0 and result.seen == 2 and fetcher.loads == 1
    events = [r["kind"] for r in conn.execute("SELECT kind FROM events").fetchall()]
    assert events == ["new_listing", "new_listing"]


def test_pistonheads_db9_model_ids_and_robots():
    ph = get_adapter("pistonheads")
    coupe = {**PH_SEARCH, "model_id": "DB9 Coupe"}
    volante = {**PH_SEARCH, "model_id": "db9 volante"}
    assert ph.search_url(coupe, 1, PH) == f"{PH}/buy/search?make-id=14&model-id=218"
    assert ph.search_url(volante, 2, PH) == f"{PH}/buy/search?make-id=14&model-id=1162&page=2"
    assert ph.search_url({**PH_SEARCH, "model_id": 218}, 1, PH).endswith("model-id=218")
    with pytest.raises(ValueError):
        ph.search_url({**PH_SEARCH, "model_id": "DB10"}, 1, PH)
    robots = RobotsTxt.parse(PISTONHEADS_ROBOTS)
    for s in (coupe, volante):
        for page in (1, 2):
            assert robots.allowed(ph.search_url(s, page, PH))


def test_pistonheads_reads_page_data_and_keeps_featured_cars():
    """From the 2026-11-30 live probe: featured DB9s were wrongly dropped and one car was missed."""
    ph = get_adapter("pistonheads")
    search = {**PH_SEARCH, "model_id": "DB9 Coupe"}
    url = ph.search_url(search, 1, PH)
    records, pages = ph.parse_results(fixture("pistonheads_db9_coupe.html"), url, PH)
    # page order, each car once (the featured car repeats), only ids the page lists, and the car with no card
    assert [r.site_listing_id for r in records] == ["20527117", "20943954", "21244349", "21377115"]
    assert pages == 2  # "27 ... cars found", 16 a page
    assert all(ph.keep(r, search) for r in records)  # including the featured car and the headline without "DB9"
    a2, featured, poa, only_in_data = records
    assert (a2.title, a2.make, a2.model, a2.year, a2.price_gbp, a2.mileage) == (
        "Aston Martin DB9 6.0 V12", "Aston Martin", "DB9 Coupe", 2013, 55995, 33197)
    assert (a2.seller_type, a2.seller_name, a2.seller_location) == ("Dealer", "A2 Car Sales", "Whitstable")
    assert a2.url == f"{PH}/buy/listing/20527117" and a2.colour == "White"
    assert featured.raw.get("featured") and featured.price_gbp == 44950
    assert poa.price_gbp is None and poa.raw.get("price_on_application") and poa.seller_type == "Private"
    assert poa.seller_name is None and poa.seller_location == "Leeds"
    assert (only_in_data.price_gbp, only_in_data.mileage, only_in_data.year) == (38500, 58210, 2008)
    # later pages work out the same count from the heading
    _, later = ph.parse_results(fixture("pistonheads_db9_coupe.html"), ph.search_url(search, 2, PH), PH)
    assert later == 2


def test_pistonheads_falls_back_to_card_text_without_page_data():
    ph = get_adapter("pistonheads")
    html = fixture("pistonheads_db9_coupe.html")
    broken = html.replace('id="__NEXT_DATA__"', 'id="other"')
    records, pages = ph.parse_results(broken, f"{PH}/buy/search?make-id=14&model-id=218", PH)
    assert [r.site_listing_id for r in records] == ["20943954", "20527117", "21244349"]
    assert pages == 2
    assert records[0].price_gbp == 44950 and records[0].seller_location == "Hatfield"


def test_example_config_loads():
    import tomllib

    with open(Path(__file__).resolve().parents[1] / "tracker.example.toml", "rb") as f:
        cfg = config.from_dict(tomllib.load(f))
    names = [s["name"] for s in cfg.searches]
    assert "pistonheads-db9-coupe" in names and "pistonheads-db9-volante" in names


def test_pistonheads_page_count_only_from_page_one():
    ph = get_adapter("pistonheads")
    html = fixture("pistonheads_results.html")
    _, first = ph.parse_results(html, f"{PH}/buy/search?make-id=14", PH)
    _, later = ph.parse_results(html, f"{PH}/buy/search?make-id=14&page=5", PH)
    # page 5 still says "viewed 16 of 711"; it mustn't become 100 pages. The heading's "711 ... cars found" is
    # the same on every page, so later pages give the same answer.
    assert first == 45 and later == 45
    no_heading = html.replace("711 Aston Martin cars found", "Aston Martin")
    _, later = ph.parse_results(no_heading, f"{PH}/buy/search?make-id=14&page=5", PH)
    assert later is None


def test_email_not_set_up_reasons(tmp_path, monkeypatch):
    from tracker.email_ingest.mailboxes import not_set_up

    monkeypatch.delenv("TRACKER_IMAP_PASSWORD", raising=False)
    base = {"backend": "imap", "imap_user": "you@example.com", "imap_password_env": "TRACKER_IMAP_PASSWORD"}
    assert "imap_user" in not_set_up(base, tmp_path)
    assert "TRACKER_IMAP_PASSWORD" in not_set_up({**base, "imap_user": "fin@example.org"}, tmp_path)
    monkeypatch.setenv("TRACKER_IMAP_PASSWORD", "x")
    assert not_set_up({**base, "imap_user": "fin@example.org"}, tmp_path) is None
    assert "credentials" in not_set_up({"backend": "gmail_api", "gmail_credentials": str(tmp_path / "c.json")}, tmp_path)
