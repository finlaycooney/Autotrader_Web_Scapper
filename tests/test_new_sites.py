"""Offline tests for AA Cars, Classic Trader and Cazoo (added 2026-12-04), and the robots.txt changes made for them.

The fixtures are trimmed copies of pages captured in the tracker's browser on Fin's Mac on 2026-12-04."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracker import cars as carmod, config, db, robots  # noqa: E402
from tracker.fetcher import BrowserFetcher, FakeFetcher, browser_text  # noqa: E402
from tracker.robots import RobotsTxt  # noqa: E402
from tracker.runner import car_accepts, run_site  # noqa: E402
from tracker.sites import get_adapter  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "sites"
CARS = {c.name: c for c in carmod.DEFAULT_CARS}


def fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def parse(site, name, search):
    a = get_adapter(site)
    url = a.search_url(search, 1, a.default_base_url)
    records, pages = a.parse_results(fixture(name), url, a.default_base_url)
    return a, records, pages


def kept(records, car, search=None):
    return [r for r in records if car_accepts(CARS[car], r, search or {})]


# robots.txt files as read on 2026-12-04
AA_ROBOTS = """User-agent: *
Disallow: /breakdown-cover/patrols*
Disallow: /search*
Disallow: /used-cars/directionstodealer*
Disallow: /used-cars/displaycars*
Disallow: /used-cars/ajax_filter_values_dealer/
Disallow: *?*mymodelid=
Disallow: /used-cars/cardetails*
"""

CAZOO_ROBOTS = """User-Agent: *
Allow: /dealers?page=
Allow: /dealers/?page=
Allow: /motorbikes/$
Allow: /motorbikes/*/$
Disallow: /*?*
Disallow: /cars/*/*/*/*/
Disallow: /vans/*/*/*/*/
Disallow: /cars-for-sale$
Disallow: /cars-for-sale/
Disallow: /account$
Disallow: /account/
Disallow: /api*

User-Agent: ClaudeBot
Disallow: /
"""

CLASSIC_TRADER_ROBOTS = """# www.robotstxt.org/
#User-agent: *
#Disallow: /*.js$

Sitemap: https://cdn.classic-trader.com/I/sitemap/sitemap.xml
"""


# --------------------------------------------------------------------------- robots.txt handling


@pytest.mark.parametrize("url,ok", [
    ("https://www.cazoo.co.uk/cars/bmw/alpina/d3/", True),
    ("https://www.cazoo.co.uk/cars/aston-martin/db9/", True),
    ("https://www.cazoo.co.uk/cars/bmw/alpina/d3/?page=2", False),
    ("https://www.cazoo.co.uk/cars/bmw/3-series/petrol/saloon/", False),
    ("https://www.cazoo.co.uk/cars-for-sale/52445677/", False),
    ("https://www.theaa.com/used-cars/bmw/alpina", True),
    ("https://www.theaa.com/used-cars/bmw/3-series/335", True),
    ("https://www.theaa.com/used-cars/cardetails/38-379897", False),
    ("https://www.theaa.com/search?make=bmw", False),
])
def test_new_site_robots(url, ok):
    text = CAZOO_ROBOTS if "cazoo" in url else AA_ROBOTS
    assert RobotsTxt.parse(text).allowed(url) is ok


def test_classic_trader_has_no_rules():
    r = RobotsTxt.parse(CLASSIC_TRADER_ROBOTS)
    assert r.allowed("https://www.classic-trader.com/uk/cars/search/alpina/b3?page=2")
    assert r.allowed("https://www.classic-trader.com/uk/cars/listing/alpina/b3/b3-s/2003/461808")


class FakeResponse:
    def __init__(self, body: str):
        self.body = body.encode()

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_rate_limited_or_html_robots_txt_keeps_the_tracker_out(monkeypatch):
    """A 429 (Cazoo's Vercel checkpoint) or a web page served as robots.txt used to count as 'no rules'."""
    import io
    import urllib.error

    def raise_429(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(b"<html>Vercel Security Checkpoint</html>"))

    monkeypatch.setattr(robots.urllib.request, "urlopen", raise_429)
    r = robots.fetch_robots("https://www.cazoo.co.uk")
    assert r.disallow_all and r.status == 429 and not r.allowed("https://www.cazoo.co.uk/cars/bmw/alpina/d3/")

    monkeypatch.setattr(robots.urllib.request, "urlopen",
                        lambda req, timeout=None: FakeResponse("<!DOCTYPE html><html><head><title>Just a moment</title></head></html>"))
    assert robots.fetch_robots("https://x.test").disallow_all

    monkeypatch.setattr(robots.urllib.request, "urlopen", lambda req, timeout=None: FakeResponse(AA_ROBOTS))
    r = robots.fetch_robots("https://www.theaa.com")
    assert not r.disallow_all and len(r.rules) == 7


def test_browser_text_reads_a_plain_text_file_but_not_a_bot_check():
    firefox = "<html><head><link rel='stylesheet' href='resource://content-accessible/plaintext.css'></head><body><pre>User-Agent: *\nDisallow: /*?*\n</pre></body></html>"
    assert "Disallow: /*?*" in browser_text(firefox)
    assert RobotsTxt.parse(browser_text(firefox)).allowed("https://www.cazoo.co.uk/cars/") is True
    checkpoint = "<!DOCTYPE html><html><head><script src='/challenge.js'></script></head><body>Vercel Security Checkpoint</body></html>"
    assert robots.parse_body(browser_text(checkpoint), "https://www.cazoo.co.uk/robots.txt").disallow_all
    assert browser_text(CAZOO_ROBOTS) == CAZOO_ROBOTS


def test_cazoo_reads_robots_txt_in_the_browser_when_plain_http_is_refused(monkeypatch):
    import auto_trader as at

    cfg = config.from_dict({"sites": {"cazoo": {"terms": "allowed"}, "theaa": {"terms": "allowed"}}})
    assert cfg.sites["cazoo"].robots_in_browser and not cfg.sites["theaa"].robots_in_browser

    monkeypatch.setattr("tracker.fetcher.fetch_robots",
                        lambda origin: RobotsTxt([], disallow_all=True, status=429, reason="429"))
    loaded = []
    monkeypatch.setattr(at, "make_driver", lambda *a: object())
    monkeypatch.setattr(at, "fetch_page", lambda driver, pacer, url, retries: loaded.append(url) or
                        f"<html><body><pre>{CAZOO_ROBOTS}</pre></body></html>")
    f = BrowserFetcher(cfg.sites["cazoo"], cfg.browser)
    assert f.allowed("https://www.cazoo.co.uk/cars/bmw/alpina/d3/")
    assert not f.allowed("https://www.cazoo.co.uk/cars/bmw/alpina/d3/?page=2")
    assert not f.allowed("https://www.cazoo.co.uk/cars-for-sale/52445677/")
    assert loaded == ["https://www.cazoo.co.uk/robots.txt"]  # read once, in the browser

    # if the browser gets the checkpoint too, nothing on the site is loaded
    monkeypatch.setattr(at, "fetch_page", lambda *a: "<html><head><script></script></head><body>Checkpoint</body></html>")
    f = BrowserFetcher(cfg.sites["cazoo"], cfg.browser)
    assert not f.allowed("https://www.cazoo.co.uk/cars/bmw/alpina/d3/")

    # other sites never fall back to the browser: AA's 429 just keeps the tracker out
    f = BrowserFetcher(cfg.sites["theaa"], cfg.browser)
    assert not f.allowed("https://www.theaa.com/used-cars/bmw/alpina")


# --------------------------------------------------------------------------- Cazoo

ALPINA_D3 = {"name": "cazoo-alpina-d3", "make": "BMW", "model": "Alpina D3", "car": "Alpina B3/D3"}
DB9 = {"name": "db9", "make": "Aston Martin", "model": "DB9", "car": "Aston Martin DB9", "max_pages": 5}


def test_cazoo_urls_never_have_a_query_string():
    a = get_adapter("cazoo")
    assert a.search_url(ALPINA_D3, 1, a.default_base_url) == "https://www.cazoo.co.uk/cars/bmw/alpina/d3/"
    assert a.search_url(ALPINA_D3, 2, a.default_base_url) == "https://www.cazoo.co.uk/cars/bmw/alpina/d3/"
    pasted = {"url": "https://www.cazoo.co.uk/cars/bmw/alpina/?fuel=diesel&page=3"}
    assert a.search_url(pasted, 1, a.default_base_url) == "https://www.cazoo.co.uk/cars/bmw/alpina/"


def test_cazoo_alpina_d3():
    a, records, pages = parse("cazoo", "cazoo_alpina_d3.html", ALPINA_D3)
    assert pages == 1 and len(records) == 6
    r = records[0]
    assert (r.site_listing_id, r.price_gbp, r.year, r.mileage, r.fuel) == ("52445677", 6995, 2007, 151000, "Diesel")
    assert r.url == "https://www.cazoo.co.uk/cars-for-sale/52445677/"
    assert r.title == "BMW Alpina 2007 D3 Alpina 4dr" and r.subtitle == "Immaculate Throughout with FSHistory"
    assert (r.seller_name, r.seller_location, r.seller_type) == ("S G Motors", "Hull", "Dealer")
    private = next(r for r in records if r.site_listing_id == "80810301")
    assert (private.seller_name, private.seller_location, private.seller_type) == ("Ub cars", "West Drayton", None)
    assert len(kept(records, "Alpina B3/D3")) == 6
    assert not a.partial_results(fixture("cazoo_alpina_d3.html"), records)


def test_cazoo_db9_full_titles_and_ratings():
    a, records, _ = parse("cazoo", "cazoo_db9.html", DB9)
    assert len(records) == 22 and len(kept(records, "Aston Martin DB9")) == 22
    volante = records[0]
    assert volante.title == "Aston Martin DB9 2008 6.0 V12 Volante 2dr Petrol TTronicII Euro 4 (470 bhp)"
    assert CARS["Aston Martin DB9"].split([volante.title]) == "Volante"
    rated = next(r for r in records if r.site_listing_id == "76979423")  # "| tranent | 4.9 | Call"
    assert (rated.seller_name, rated.seller_location) == ("East Coast Sports Cars Ltd", "Tranent")


def test_cazoo_big_model_page_is_partial():
    a, records, _ = parse("cazoo", "cazoo_3series.html", {"make": "BMW", "model": "3 Series"})
    assert len(records) == 24
    assert a.partial_results(fixture("cazoo_3series.html"), records)  # "4,276 Used BMW 3 Series cars for sale"


def test_cazoo_run_never_loads_page_two_or_adverts(tmp_path):
    cfg = config.from_dict({
        "database": str(tmp_path / "cars.db"),
        "sites": {"cazoo": {"terms": "allowed"}},
        "searches": [{**DB9, "name": "cazoo-db9", "site": "cazoo", "details": True, "alert_new": True}],
        "alerts": {"channel": "none"},
    })
    conn = db.connect(cfg.database)
    url = "https://www.cazoo.co.uk/cars/aston-martin/db9/"
    fetcher = FakeFetcher({url: fixture("cazoo_db9.html")}, robots_txt={"https://www.cazoo.co.uk": CAZOO_ROBOTS})
    result = run_site(conn, cfg, "cazoo", cfg.searches, fetcher)
    assert result.exit_code == 0 and result.seen == 22
    assert fetcher.requested == [url]  # details = true, but advert pages are disallowed, so none were opened


# --------------------------------------------------------------------------- AA Cars


def test_theaa_urls():
    a = get_adapter("theaa")
    assert a.search_url({"make": "BMW", "model": "Alpina"}, 1, a.default_base_url) == "https://www.theaa.com/used-cars/bmw/alpina"
    assert a.search_url({"make": "BMW", "model": "3 Series 335"}, 1, a.default_base_url) == \
        "https://www.theaa.com/used-cars/bmw/3-series/335"
    assert a.search_url({"make": "BMW", "model": "Alpina"}, 2, a.default_base_url) == "https://www.theaa.com/used-cars/bmw/alpina"
    # letter-number models lose the hyphen (/used-cars/mazda/mx-5 is a 404)
    assert a.search_url({"make": "Mazda", "model": "MX-5"}, 1, a.default_base_url) == "https://www.theaa.com/used-cars/mazda/mx5"
    assert a.search_url({"make": "Mazda", "model": "RX-8"}, 1, a.default_base_url) == "https://www.theaa.com/used-cars/mazda/rx8"
    assert a.search_url({"make": "Mazda", "model": "MX-5 RF"}, 1, a.default_base_url) == "https://www.theaa.com/used-cars/mazda/mx5-rf"
    assert a.search_url({"make": "Audi", "model": "S4"}, 1, a.default_base_url) == "https://www.theaa.com/used-cars/audi/s4"


def test_theaa_db9_cards():
    a, records, pages = parse("theaa", "theaa_db9.html", DB9)
    assert pages == 1 and len(records) == 3
    r = records[1]
    assert (r.site_listing_id, r.price_gbp, r.year, r.mileage) == ("10-1383993", 39948, 2011, 25000)
    assert r.url == "https://www.theaa.com/used-cars/cardetails/10-1383993"
    assert r.title == "Aston Martin DB9 6.0 V12 Volante T-TronicII Euro 5 2dr"
    assert (r.seller_name, r.seller_location, r.seller_type) == ("Imperial Prestige Hornchurch", "Hornchurch", "Dealer")
    assert len(kept(records, "Aston Martin DB9")) == 3
    assert a.partial_results(fixture("theaa_db9.html"), records)  # a model page only shows the latest cars


def test_theaa_finance_cards_use_the_cash_price_not_the_monthly_one():
    _, records, _ = parse("theaa", "theaa_audi_s4.html", {"make": "Audi", "model": "S4"})
    assert len(records) == 7
    prices = {r.site_listing_id: r.price_gbp for r in records}
    assert all(p > 5000 for p in prices.values()), prices  # "From £400 p/m £18,295" is £18,295
    assert 18295 in prices.values()


def test_theaa_alpina_page_has_no_b3_or_d3_today():
    _, records, _ = parse("theaa", "theaa_alpina.html", {"make": "BMW", "model": "Alpina"})
    assert len(records) == 6 and all(r.price_gbp for r in records)
    assert kept(records, "Alpina B3/D3") == []  # D5s and XD3s


def test_theaa_run_reads_one_page_and_never_marks_cars_missing(tmp_path):
    cfg = config.from_dict({
        "database": str(tmp_path / "cars.db"),
        "sites": {"theaa": {"terms": "allowed"}},
        "searches": [{**DB9, "name": "theaa-db9", "site": "theaa", "details": True}],
        "alerts": {"channel": "none"},
    })
    conn = db.connect(cfg.database)
    url = "https://www.theaa.com/used-cars/aston-martin/db9"
    fetcher = FakeFetcher({url: fixture("theaa_db9.html")}, robots_txt={"https://www.theaa.com": AA_ROBOTS})
    result = run_site(conn, cfg, "theaa", cfg.searches, fetcher)
    assert result.exit_code == 0 and result.seen == 3 and fetcher.requested == [url]
    assert "(incomplete)" in result.messages[0]


# --------------------------------------------------------------------------- Classic Trader


def test_classic_trader_urls():
    a = get_adapter("classictrader")
    b3 = {"make": "Alpina", "model": "B3"}
    assert a.search_url(b3, 1, a.default_base_url) == "https://www.classic-trader.com/uk/cars/search/alpina/b3"
    assert a.search_url(b3, 2, a.default_base_url) == "https://www.classic-trader.com/uk/cars/search/alpina/b3?page=2"
    assert a.search_url({**b3, "generation": "E92"}, 1, a.default_base_url) == \
        "https://www.classic-trader.com/uk/cars/search/alpina/b3/e92"
    assert a.search_url(DB9, 1, a.default_base_url) == "https://www.classic-trader.com/uk/cars/search/aston-martin/db-9"


def test_classic_trader_alpina_b3():
    a, records, pages = parse("classictrader", "classictrader_alpina_b3.html", {"make": "Alpina", "model": "B3"})
    assert pages is None and len(records) == 9
    r = records[0]
    assert (r.site_listing_id, r.year, r.price_gbp, r.mileage) == ("461808", 2003, 27939, 121789)  # 196,000 km
    assert r.title == "ALPINA B3 S E46" and r.subtitle == "Manual B3 S in top condition"
    assert r.raw["body"] == "Coupe" and r.seller_type == "Dealer"
    gt3 = next(r for r in records if r.site_listing_id == "459273")
    assert gt3.mileage == 70  # "70 mi"
    g20 = next(r for r in records if r.site_listing_id == "470173")
    assert g20.mileage is None  # "Not provided", not the huge number in the page data
    alpinas = kept(records, "Alpina B3/D3")
    assert len(alpinas) == 8 and g20 not in alpinas  # the G20 B3 GT is left out
    assert CARS["Alpina B3/D3"].split([gt3.title], gt3.year) == "B3 E90"


def test_classic_trader_unknown_slug_pages_and_car_rules_filter():
    a, records, pages = parse("classictrader", "classictrader_db9_unfiltered.html", DB9)
    assert len(records) == 15 and pages == 17  # /aston-martin/db9 shows every Aston
    assert kept(records, "Aston Martin DB9") == []


def test_example_config_has_the_new_sites():
    import tomllib

    with open(Path(__file__).resolve().parents[1] / "tracker.example.toml", "rb") as f:
        cfg = config.from_dict(tomllib.load(f))
    sites = {s["site"] for s in cfg.searches}
    assert {"theaa", "classictrader", "cazoo"} <= sites
    for name in ("theaa", "classictrader", "cazoo"):
        assert cfg.sites[name].terms == "allowed"
    assert cfg.sites["theaa"].allow_details is False and cfg.sites["cazoo"].allow_details is False
