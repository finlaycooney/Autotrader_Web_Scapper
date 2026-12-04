"""Browser capture: pages the user opened, posted by the extension, stored like tracker runs. No network."""
import json
import re
import sqlite3
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracker import capture, db  # noqa: E402
from tracker.sites import adapter_for_url, page_kind  # noqa: E402
from tracker.sites.base import jsonld_vehicle  # noqa: E402

from test_tracker import BASE, card, make_cfg, results  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "browser-extension"
SEARCH_URL = BASE + "/car-search?make=Aston%20Martin&model=DB9&postcode=W9%201HP"

LISTING_HTML = """<!doctype html><html><head><title>Aston Martin DB9 for sale</title>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"Car","name":"Aston Martin DB9",
 "brand":{"@type":"Brand","name":"Aston Martin"},"model":"DB9","vehicleModelDate":"2009",
 "mileageFromOdometer":{"@type":"QuantitativeValue","value":"41,200","unitCode":"SMI"},
 "offers":{"@type":"Offer","price":"36995","priceCurrency":"GBP","seller":{"@type":"AutoDealer","name":"Marque Motors"}}}</script>
</head><body><h1>Aston Martin DB9</h1><p>£36,995</p>
<dl><dt>Mileage</dt><dd>41,200 miles</dd><dt>Registration</dt><dd>2009 (09 reg)</dd><dt>Owners</dt><dd>3</dd></dl>
<p>Full service history</p><p>Trade seller</p><p>Reading (34 miles)</p></body></html>"""

PLAIN_LISTING_HTML = """<html><body><h1>Aston Martin DB9 Volante</h1><p>£42,500</p><p>or £599 p/m</p>
<ul><li>Mileage | 28,000 miles</li><li>2011 (61 reg)</li></ul><p>Private seller</p><p>Cat N</p>
<p>Search within 50 miles</p></body></html>"""


@pytest.fixture
def ing(tmp_path):
    cfg = make_cfg(tmp_path)
    conn = db.connect(cfg.database)
    return capture.Ingestor(conn, cfg, debug_dir=tmp_path / "debug", send_alerts=False)


def cap(url, html, at=None):
    return {"url": url, "html": html, "captured_at": at}


def test_url_routing():
    name, adapter = adapter_for_url("https://www.autotrader.co.uk/car-details/202611010000001?x=1")
    assert name == "autotrader"
    assert page_kind(adapter, "https://www.autotrader.co.uk/car-details/202611010000001") == "listing"
    assert page_kind(adapter, SEARCH_URL) == "search"
    assert page_kind(adapter, "https://www.autotrader.co.uk/sell-my-car") is None
    assert adapter_for_url("https://www.pistonheads.com/buy/listing/12345678")[0] == "pistonheads"
    assert adapter_for_url("https://www.example.com/car-details/1") is None
    assert adapter_for_url("https://notautotrader.co.uk/") is None


def test_search_page_capture(ing):
    html = results([card("1001", "Aston Martin DB9", 34995, 2008, 52000), card("1002", "Aston Martin DB9", 39950, 2010, 31000)])
    out = ing.ingest(cap(SEARCH_URL, html))
    assert out.ok and out.kind == "search" and out.cars == 2 and out.new == 2
    rows = ing.conn.execute("SELECT * FROM listings ORDER BY site_listing_id").fetchall()
    assert [r["last_price"] for r in rows] == [34995, 39950]
    assert rows[0]["make"] == "Aston Martin" and rows[0]["model"] == "DB9" and rows[0]["seller_location"] == "Reading"
    obs = ing.conn.execute("SELECT source FROM observations").fetchall()
    assert {o["source"] for o in obs} == {"browser"}
    run = ing.conn.execute("SELECT * FROM runs").fetchone()
    assert run["search_name"] == "(browser)" and run["listings_seen"] == 2 and run["page_loads"] == 0

    # Scrolling sends the same page again with more cars: no duplicate observations, one new car.
    html2 = results([card("1001", "Aston Martin DB9", 34995, 2008, 52000), card("1002", "Aston Martin DB9", 39950, 2010, 31000),
                     card("1003", "Aston Martin DB9", 31000, 2006, 70000)])
    out = ing.ingest(cap(SEARCH_URL, html2))
    assert out.cars == 3 and out.new == 1
    assert ing.conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 3
    assert ing.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1


def test_price_drop_seen_in_browser(ing):
    ing.ingest(cap(SEARCH_URL, results([card("1001", "Aston Martin DB9", 34995, 2008, 52000)])))
    out = ing.ingest(cap(SEARCH_URL, results([card("1001", "Aston Martin DB9", 32995, 2008, 52000)])))
    assert out.price_changes == 1
    ev = ing.conn.execute("SELECT * FROM events WHERE kind = 'price_drop'").fetchone()
    assert ev["old_price"] == 34995 and ev["new_price"] == 32995


def test_listing_page_capture_with_jsonld(ing):
    url = BASE + "/car-details/202611010000009?sort=relevance"
    out = ing.ingest(cap(url, LISTING_HTML))
    assert out.ok and out.kind == "listing" and out.new == 1
    r = ing.conn.execute("SELECT * FROM listings").fetchone()
    assert r["site_listing_id"] == "202611010000009" and r["url"] == BASE + "/car-details/202611010000009"
    assert (r["title"], r["make"], r["model"], r["year"]) == ("Aston Martin DB9", "Aston Martin", "DB9", 2009)
    assert (r["last_price"], r["last_mileage"]) == (36995, 41200)
    assert (r["full_service_history"], r["write_off_category"], r["previous_owners"]) == ("Y", "None declared", 3)
    assert (r["seller_type"], r["seller_name"]) == ("Dealer", "Marque Motors")


def test_listing_page_capture_from_text(ing):
    out = ing.ingest(cap(BASE + "/car-details/202611010000010", PLAIN_LISTING_HTML))
    assert out.ok
    r = ing.conn.execute("SELECT * FROM listings").fetchone()
    assert (r["last_price"], r["last_mileage"], r["year"]) == (42500, 28000, 2011)
    assert (r["write_off_category"], r["seller_type"], r["model"]) == ("Cat N", "Private", "DB9 Volante")


def test_listing_not_loaded_yet_is_skipped(ing):
    out = ing.ingest(cap(BASE + "/car-details/202611010000011", "<html><body><div>Loading</div></body></html>"))
    assert out.ok and out.cars == 0
    assert ing.conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0] == 0


def test_opened_advert_that_has_gone_is_delisted(ing):
    url = BASE + "/car-details/202611010000009"
    ing.ingest(cap(url, LISTING_HTML))
    out = ing.ingest(cap(url, "<html><body><h1>Sorry, this advert is no longer available</h1></body></html>"))
    assert "probably sold" in out.message
    assert ing.conn.execute("SELECT status FROM listings").fetchone()["status"] == "delisted"
    assert ing.conn.execute("SELECT COUNT(*) FROM events WHERE kind = 'delisted'").fetchone()[0] == 1


def test_older_capture_does_not_overwrite_newer(ing):
    ing.ingest(cap(SEARCH_URL, results([card("1001", "Aston Martin DB9", 32995, 2008, 52000)])))
    out = ing.ingest(cap(SEARCH_URL, results([card("1001", "Aston Martin DB9", 34995, 2008, 52000)]), at="2020-01-01T00:00:00Z"))
    assert out.skipped_older == 1
    assert ing.conn.execute("SELECT last_price FROM listings").fetchone()[0] == 32995


def test_layout_change_saves_page(ing, tmp_path):
    html = "<html><body><p>12 cars found</p><div>nothing parseable</div></body></html>"
    out = ing.ingest(cap(SEARCH_URL, html))
    assert not out.ok and "saved to" in out.message
    assert list((tmp_path / "debug").glob("capture-autotrader-search-*.html"))


def test_terms_flag_doesnt_block_manual_browsing(tmp_path):
    cfg = make_cfg(tmp_path, terms="unchecked")
    ing = capture.Ingestor(db.connect(cfg.database), cfg, send_alerts=False)
    assert ing.ingest(cap(SEARCH_URL, results([card("1001", "Aston Martin DB9", 34995, 2008, 52000)]))).cars == 1


def test_unknown_site_and_other_pages(ing):
    assert not ing.ingest(cap("https://www.example.com/cars", "<html></html>")).ok
    out = ing.ingest(cap(BASE + "/news/reviews", "<html><body>£10,000</body></html>"))
    assert out.ok and out.cars == 0


def test_import_file(tmp_path):
    cfg = make_cfg(tmp_path)
    conn = db.connect(cfg.database)
    export = {"version": 1, "captures": [
        cap(SEARCH_URL, results([card("1001", "Aston Martin DB9", 32995, 2008, 52000)]), "2026-11-28T10:00:00Z"),
        cap(SEARCH_URL, results([card("1001", "Aston Martin DB9", 34995, 2008, 52000)]), "2026-11-27T10:00:00Z"),
        cap("https://www.example.com/x", "<html></html>", "2026-11-28T11:00:00Z"),
    ]}
    path = tmp_path / "captures.json"
    path.write_text(json.dumps(export))
    out = capture.import_file(conn, cfg, path, send_alerts=False)
    assert out.cars == 2 and out.new == 1 and out.price_changes == 1 and len(out.errors) == 1
    seen = [r[0] for r in conn.execute("SELECT seen_at FROM observations ORDER BY seen_at")]
    assert seen[0].startswith("2026-11-27T10:00:00") and seen[1].startswith("2026-11-28T10:00:00")
    assert conn.execute("SELECT last_price FROM listings").fetchone()[0] == 32995


def test_jsonld_ignores_other_currencies_and_types():
    html = '<script type="application/ld+json">[{"@type":"Organization","name":"x"},' \
           '{"@type":["Product","Car"],"name":"DB9","offers":{"price":"40000","priceCurrency":"EUR"},' \
           '"mileageFromOdometer":{"value":10000,"unitCode":"KMT"}}]</script>'
    out = jsonld_vehicle(html)
    assert "price_gbp" not in out and out["mileage"] == 6214 and out["title"] == "DB9"
    assert jsonld_vehicle("<script type='application/ld+json'>not json</script>") == {}


# ---------------------------------------------------------------------- the local server


@pytest.fixture
def server(tmp_path):
    cfg = make_cfg(tmp_path)
    ready, holder = threading.Event(), {}

    def run():
        conn = db.connect(cfg.database)  # SQLite connections stay on their own thread
        ing = capture.Ingestor(conn, cfg, send_alerts=False)
        srv = capture.HTTPServer(("127.0.0.1", 0), capture.make_handler(ing))
        holder["srv"] = srv
        ready.set()
        srv.serve_forever()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    ready.wait(5)
    srv = holder["srv"]
    yield f"http://127.0.0.1:{srv.server_address[1]}", cfg
    srv.shutdown()


def call(url, body=None, origin=None, ctype="application/json"):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    if data:
        req.add_header("Content-Type", ctype)
    if origin:
        req.add_header("Origin", origin)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_server_accepts_extension_and_refuses_web_pages(server):
    base, cfg = server
    body = {"captures": [cap(SEARCH_URL, results([card("1001", "Aston Martin DB9", 34995, 2008, 52000)]))]}
    code, reply = call(base + "/capture", body, origin="chrome-extension://abcdefghijklmnop")
    assert code == 200 and reply["ok"] and reply["results"][0]["new"] == 1
    assert call(base + "/capture", body, origin="https://evil.example")[0] == 403
    assert call(base + "/capture", body, ctype="text/plain")[0] == 415
    code, st = call(base + "/status", origin="chrome-extension://abcdefghijklmnop")
    assert code == 200 and st["sites"][0]["name"] == "autotrader" and st["session"]["cars"] == 1
    conn = sqlite3.connect(cfg.database)
    assert conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0] == 1


def test_server_only_listens_locally(tmp_path):
    cfg = make_cfg(tmp_path)
    with pytest.raises(ValueError):
        capture.serve(db.connect(cfg.database), cfg, host="0.0.0.0")


# ---------------------------------------------------------------------- the extension follows robots.txt


def test_content_script_only_reads_the_page():
    """The page-side script must never load, navigate, click, scroll or open anything."""
    src = (EXT / "content.js").read_text()
    code = re.sub(r"//.*", "", src)  # comments may mention these words
    for banned in ("fetch(", "XMLHttpRequest", "window.open", "location.assign", "location.replace", "location.href =",
                   ".click(", "scrollTo", "scrollBy", "scrollIntoView", "chrome.tabs", "sendBeacon", "import(",
                   "dispatchEvent", "history.pushState", ".submit("):
        assert banned not in code, banned


def test_extension_only_talks_to_this_computer():
    manifest = json.loads((EXT / "manifest.json").read_text())
    assert all(re.match(r"http://(127\.0\.0\.1|localhost)/", h) for h in manifest["host_permissions"])
    assert "tabs" not in manifest["permissions"] and "scripting" not in manifest["permissions"]
    bg = (EXT / "background.js").read_text()
    assert re.findall(r"fetch\(`([^`]*)`", bg) == ["${endpoint}/capture", "${endpoint}/status"]
    assert "chrome.tabs" not in bg and "XMLHttpRequest" not in bg


def test_pistonheads_pages_need_no_capture_code(ing):
    """Any registered adapter works for capture: PistonHeads came from another branch with no capture changes."""
    fx = Path(__file__).parent / "fixtures" / "sites"
    out = ing.ingest(cap("https://www.pistonheads.com/buy/search?make=aston-martin", (fx / "pistonheads_results.html").read_text()))
    assert out.ok and out.kind == "search" and out.cars == 2 and out.skipped_other == 1  # the Vantage isn't tracked
    out = ing.ingest(cap("https://www.pistonheads.com/buy/listing/12345678", (fx / "pistonheads_listing.html").read_text()))
    assert out.ok and out.kind == "listing"


def test_extension_sites_match_the_manifest():
    manifest = json.loads((EXT / "manifest.json").read_text())
    matches = " ".join(manifest["content_scripts"][0]["matches"])
    hosts = re.findall(r'hosts: \[([^\]]*)\]', (EXT / "sites.js").read_text())
    for group in hosts:
        for host in re.findall(r'"([^"]+)"', group):
            assert host in matches, host


def bmw_card(lid, title, subtitle, price, year):
    return card(lid, title, price, year, 60000).replace("5.9 V12 Touchtronic", subtitle)


BMW_PAGE = results([
    bmw_card("2001", "BMW 3 Series", "3.0 335i M Sport Saloon 4dr Petrol Auto Euro 6 (s/s) (306 ps)", 14995, 2014),
    bmw_card("2002", "BMW 3 Series", "3.0 335i Sport Saloon 4dr Petrol Auto", 11500, 2012),
    bmw_card("2003", "BMW 3 Series", "2.0 320d M Sport Saloon 4dr Diesel Auto", 9995, 2015),
    bmw_card("2004", "BMW 3 Series", "3.0 335i M Sport Touring 5dr Petrol Auto", 13995, 2014),
    bmw_card("2005", "Alpina B3", "3.0 Bi-Turbo Saloon 4dr Petrol Switch-Tronic", 32995, 2015),
    bmw_card("2006", "Alpina D3", "2.0 Bi-Turbo Touring 5dr Diesel Switch-Tronic", 18995, 2014),
    bmw_card("2007", "Alpina B3", "3.0 Bi-Turbo Touring 5dr Petrol Switch-Tronic 4WD", 49995, 2021),  # G21
])
BMW_URL = BASE + "/car-search?make=BMW&model=3%20Series"


def test_captures_are_sorted_to_tracked_cars_and_others_skipped(ing):
    out = ing.ingest(cap(BMW_URL, BMW_PAGE))
    assert out.ok and out.cars == 5 and out.skipped_other == 2
    assert out.by_car == {"BMW 335i (F30)": 3, "Alpina B3/D3": 2}  # the 335i Touring counts since 2026-12-04
    assert out.message == ("5 car(s) recorded (3 BMW 335i (F30), 2 Alpina B3/D3), 5 new. "
                           "2 other car(s) skipped (not tracked).")
    ids = [r[0] for r in ing.conn.execute("SELECT site_listing_id FROM listings ORDER BY 1")]
    assert ids == ["2001", "2002", "2004", "2005", "2006"]
    assert ing.total.by_car == out.by_car and ing.total.skipped_other == 2


def test_keep_other_stores_every_car(tmp_path):
    cfg = make_cfg(tmp_path, capture={"keep_other": True})
    ing = capture.Ingestor(db.connect(cfg.database), cfg, debug_dir=tmp_path / "debug", send_alerts=False)
    out = ing.ingest(cap(BMW_URL, BMW_PAGE))
    assert out.cars == 7 and out.skipped_other == 0 and out.by_car["Other"] == 2


def test_untracked_car_already_stored_is_still_updated(ing):
    """A car that's already in the database (a watched car, or one a search with its own model filter found) is kept
    up to date even when its title doesn't say which tracked car it is."""
    page = results([bmw_card("3001", "BMW 3 Series", "3.0 M Sport Saloon 4dr Petrol Auto", 15995, 2014)])
    assert ing.ingest(cap(BMW_URL, page)).skipped_other == 1
    ing.conn.execute("INSERT INTO listings (site, site_listing_id, url, first_seen, last_seen, last_price, status) "
                     "VALUES ('autotrader', '3001', 'u', '2026-12-01', '2026-12-01', 15995, 'active')")
    out = ing.ingest(cap(BMW_URL, page.replace("15,995", "14,995")))
    assert out.cars == 1 and out.price_changes == 1 and out.by_car == {"Other": 1}


def test_listing_message_names_the_car(ing):
    out = ing.ingest(cap(BASE + "/car-details/202611010000009", LISTING_HTML))
    assert out.message == "New Aston Martin DB9 recorded."
    other = LISTING_HTML.replace("Aston Martin DB9", "Aston Martin Vantage").replace('"DB9"', '"Vantage"')
    out = ing.ingest(cap(BASE + "/car-details/202611010000077", other))
    assert out.cars == 0 and out.message == "Not one of your tracked cars, so not recorded."


def test_collecting_cars_capture(ing):
    fx = Path(__file__).parent / "fixtures" / "sites"
    out = ing.ingest(cap("https://collectingcars.com/buy?query=db9", (fx / "collectingcars_live.html").read_text()))
    assert out.ok and out.kind == "search" and out.cars >= 1 and set(out.by_car) == {"Aston Martin DB9"}
    name, adapter = adapter_for_url("https://collectingcars.com/for-sale/2007-aston-martin-db9-17")
    assert name == "collectingcars" and page_kind(adapter, "https://collectingcars.com/for-sale/2007-aston-martin-db9-17") == "listing"


def test_extension_keeps_only_marked_scripts():
    content = (EXT / "content.js").read_text()
    assert "site.keepScriptsWith && el.textContent.includes(site.keepScriptsWith)" in content
    assert "keepScriptsWith: '\"objectID\"'" in (EXT / "sites.js").read_text()


def test_extension_waits_for_new_results_after_in_page_navigation():
    """Autotrader changes the address before swapping in the new results; the old cards mustn't be sent as the new page."""
    content = (EXT / "content.js").read_text()
    assert "if (staleLinks !== null && links === staleLinks) return null;" in content
    assert "staleLinks = sentLinks;" in content and "sentLinks = links;" in content
