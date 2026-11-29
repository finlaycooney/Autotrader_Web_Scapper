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
    pages = {f"{PH}/buy/search?make-id=14": page1,
             f"{PH}/buy/search?make-id=14&page=2": page1}  # the site repeating itself: treated as the end
    fetcher = FakeFetcher(pages, robots_txt={PH: PISTONHEADS_ROBOTS})
    result = run_site(conn, cfg, "pistonheads", cfg.searches, fetcher)
    assert result.exit_code == 0 and result.seen == 2 and result.new == 2
    assert fetcher.requested == [f"{PH}/buy/search?make-id=14", f"{PH}/buy/search?make-id=14&page=2"]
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
    pages = {f"{PH}/buy/search?make-id=14": fixture("pistonheads_results.html")}
    fetcher = FakeFetcher(pages, robots_txt={PH: "User-agent: *\nDisallow: /buy/listing/\n"})
    result = run_site(conn, cfg, "pistonheads", cfg.searches, fetcher)
    assert result.seen == 2
    assert all("/buy/listing/" not in u for u in fetcher.requested)


def test_every_adapter_is_configurable():
    cfg = config.from_dict({"sites": {name: {"terms": "allowed"} for name in ADAPTERS}})
    for name, rules in cfg.sites.items():
        assert rules.base_url.startswith("https://"), name
