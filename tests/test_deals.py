"""Deal score, good-deal alerts, versions in the expected-price model, and the details backfill. No network."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))
from tracker import alerts, charts, db, deals  # noqa: E402
from tracker.fetcher import FakeFetcher  # noqa: E402
from tracker.runner import Tracker  # noqa: E402
from test_tracker import BASE, card, make_cfg, results, run, url_for  # noqa: E402


def cars(n=20, seed=1, **over):
    """DB9-like adverts priced by year and mileage plus a little noise, with the columns deals.score reads."""
    rnd = np.random.default_rng(seed)
    rows = []
    for i in range(n):
        year = int(rnd.integers(2005, 2016))
        miles = int(max(5000, rnd.normal(5000 * (2026 - year), 6000)))
        price = 30000 * 1.08 ** (year - 2010) * 0.97 ** (miles / 10000) * float(np.exp(rnd.normal(0, 0.03)))
        rows.append(dict(id=i + 1, vehicle_id=i + 1, year=year, last_mileage=miles, last_price=int(price),
                         title="Aston Martin DB9", subtitle="5.9 V12", model="DB9", make="Aston Martin",
                         seller_type="Dealer", seller_location="Leeds", site="pistonheads", status="active",
                         days_listed=10, car="Aston Martin DB9", fuel="Petrol", write_off_category=None,
                         full_service_history=None, previous_owners=None, url=f"https://example.com/{i + 1}"))
    df = pd.DataFrame(rows)
    for (cid, col), value in over.items():
        df.loc[df["id"] == cid, col] = value
    df["name"] = df["year"].astype(str) + " " + df["title"]
    return charts.prepare(df)


def by_id(scored):
    return scored.set_index("id")


def test_cheap_car_scores_high_and_fair_cars_near_zero():
    df = cars()
    df.loc[df["id"] == 4, "price"] *= 0.75
    s = by_id(deals.score(df))
    assert s["score_gbp"].idxmax() == 4 and s.loc[4, "score_pct"] > 15
    assert s.drop(4)["score_pct"].abs().median() < 6


def test_stale_and_cut_cars_get_negotiation_room():
    df = cars()
    df.loc[df["id"] == 2, "days_listed"] = 90
    events = pd.DataFrame([dict(kind="price_drop", listing_id=3, vehicle_id=3, old_price=40000, new_price=39000),
                           dict(kind="price_drop", listing_id=3, vehicle_id=3, old_price=39000, new_price=38000),
                           dict(kind="relisted", listing_id=5, vehicle_id=5, old_price=30000, new_price=30000)])
    s = by_id(deals.score(df, events))
    for cid in (2, 3, 5):
        assert s.loc[cid, "stale"] and s.loc[cid, "room_gbp"] > 0
    assert s.loc[3, "cuts"] == 2 and s.loc[3, "cut_gbp"] == 2000 and "Cut 2x" in s.loc[3, "flags"]
    assert "Listed 90 days" in s.loc[2, "flags"] and "Relisted" in s.loc[5, "flags"]
    assert not s.loc[1, "stale"] and s.loc[1, "room_gbp"] == 0
    # a private seller goes stale sooner
    df.loc[df["id"] == 6, ["days_listed", "seller"]] = [35, "Private"]
    assert by_id(deals.score(df)).loc[6, "stale"]


def test_old_diesel_pays_for_ulez_and_write_offs_are_excluded():
    df = cars()
    df.loc[df["id"] == 7, ["fuel", "year"]] = ["Diesel", 2012]
    df.loc[df["id"] == 8, "write_off_category"] = "Cat S"
    s = by_id(deals.score(df))
    assert s.loc[7, "ulez"] == "charged" and s.loc[7, "cost_gbp"] == deals.DEFAULTS["ulez_penalty_gbp"]
    assert "ULEZ" in s.loc[7, "flags"]
    assert s.loc[8, "excluded"] and "Cat S" in s.loc[8, "flags"]
    assert not deals.is_good_deal(pd.Series({**s.loc[8].to_dict(), "score_gbp": 9999, "score_pct": 50}), {})
    assert by_id(deals.score(df, settings={"ulez": False})).loc[7, "cost_gbp"] == 0


def test_ulez_rules():
    assert deals.ulez_status({"year": 2014, "title": "Alpina D3 Biturbo"}) == "charged"
    assert deals.ulez_status({"year": 2015, "fuel": "Diesel"}) == "check"
    assert deals.ulez_status({"year": 2017, "fuel": "Diesel"}) is None
    assert deals.ulez_status({"year": 2003, "fuel": "Petrol"}) == "check"
    assert deals.ulez_status({"year": 2010, "title": "BMW 335i M Sport"}) is None


def test_too_few_cars_leaves_the_score_blank_and_says_why():
    s = deals.score(cars(n=6))
    assert s["score_gbp"].isna().all()
    assert s["flags"].str.contains("Too few cars to score").all()


def test_each_car_gets_its_own_model():
    a = cars(n=12, seed=2)
    b = cars(n=12, seed=3)
    b = b.assign(id=b["id"] + 100, vehicle_id=b["vehicle_id"] + 100, car="Mazda MX-5 (NC)", price=b["price"] / 6)
    s = deals.score(pd.concat([a, b], ignore_index=True), settings={"min_comparables": 8})
    assert s["score_pct"].abs().median() < 8   # pooled, the MX-5s would all look like huge bargains


def test_expected_price_allows_for_every_version_not_just_volante():
    rnd = np.random.default_rng(5)
    rows = []
    levels = {"NC1 Roadster": 1.0, "NC2 Roadster Coupe": 1.35, "NC3 Roadster": 1.6}
    for i in range(30):
        v = list(levels)[i % 3]
        year = {"NC1 Roadster": 2007, "NC2 Roadster Coupe": 2011, "NC3 Roadster": 2014}[v] + int(rnd.integers(-1, 2))
        price = 4000 * levels[v] * 1.03 ** (year - 2010) * float(np.exp(rnd.normal(0, 0.03)))
        rows.append(dict(id=i + 1, vehicle_id=i + 1, year=year, price=price, mileage=np.nan, body=v))
    fit = charts.expected_prices(pd.DataFrame(rows))
    assert any("NC2 Roadster Coupe" in t for t in fit.terms)
    assert fit.cars["gap_pct"].abs().median() < 5


def test_versions_need_two_cars_and_enough_data():
    d = pd.DataFrame(dict(body=["A"] * 5 + ["B"] * 2 + ["C"]))
    assert charts._versions(d) == ["B"]                      # C has one car: pooled with the baseline
    assert charts._versions(pd.DataFrame(dict(body=["A"] * 6))) == []


# ------------------------------------------------------------------ alerts and backfill (real database)


def _seed(conn, cfg, n=10, cheap_id=None):
    """Run a fake Autotrader search with n DB9s priced on one rule; car `cheap_id` is 30% under."""
    cards = []
    for i in range(1, n + 1):
        year = 2005 + i % 10
        price = int(30000 * 1.08 ** (year - 2010) * (0.7 if i == cheap_id else 1) * (1 + (i % 3 - 1) * 0.01))
        cards.append(card(i, "Aston Martin DB9", price, year, 60000 - 4000 * (i % 10)))
    run(conn, cfg, {url_for(): results(cards)})


def test_good_deal_event_once_per_price_and_sent_without_config(tmp_path):
    cfg = make_cfg(tmp_path, alerts={"channel": "none", "events": ["price_drop"]})
    conn = db.connect(cfg.database)
    _seed(conn, cfg, n=12, cheap_id=6)
    assert deals.record_deal_events(conn, cfg) == 1
    msg = conn.execute("SELECT message FROM events WHERE kind = 'good_deal'").fetchone()[0]
    assert msg.startswith("Good deal: ") and "deal score" in msg
    assert deals.record_deal_events(conn, cfg) == 0           # same car, same price: not again
    assert [e["kind"] for e in alerts.pending(conn, cfg.alerts, cfg.deals)] == ["good_deal"]
    assert alerts.pending(conn, cfg.alerts, {"alert": False}) == []


def test_backfill_reads_each_old_car_once(tmp_path):
    cfg = make_cfg(tmp_path)
    conn = db.connect(cfg.database)
    run(conn, cfg, {url_for(): results([card(1, "Aston Martin DB9", 32000, 2008, 41000),
                                        card(2, "Aston Martin DB9", 35000, 2010, 30000)])})
    pages = {BASE + "/car-details/1": "<html><body><h1>Aston Martin DB9</h1><p>£32,000</p><p>Full service history</p>"
                                      "<p>2 owners</p></body></html>",
             BASE + "/car-details/2": "<p>This advert is no longer available</p>"}
    fetcher = FakeFetcher(pages)
    read, filled = Tracker(conn, cfg, "autotrader", fetcher).backfill_details(10)
    assert read == 2 and filled == 1
    row = conn.execute("SELECT * FROM listings WHERE site_listing_id = '1'").fetchone()
    assert row["previous_owners"] == 2 and row["details_checked_at"]
    assert conn.execute("SELECT status FROM listings WHERE site_listing_id = '2'").fetchone()[0] == "delisted"
    again = FakeFetcher(pages)
    assert Tracker(conn, cfg, "autotrader", again).backfill_details(10) == (0, 0) and not again.requested


def test_backfill_obeys_robots_and_allow_details(tmp_path):
    cfg = make_cfg(tmp_path)
    conn = db.connect(cfg.database)
    run(conn, cfg, {url_for(): results([card(1, "Aston Martin DB9", 32000, 2008, 41000)])})
    blocked = FakeFetcher({}, robots_txt={BASE: "User-agent: *\nDisallow: /car-details/"})
    assert Tracker(conn, cfg, "autotrader", blocked).backfill_details(10) == (0, 0) and not blocked.requested
    cfg.sites["autotrader"].allow_details = False
    off = FakeFetcher({})
    assert Tracker(conn, cfg, "autotrader", off).backfill_details(10) == (0, 0) and not off.requested


def test_ulez_reads_the_euro_standard_in_the_title():
    assert deals.ulez_status({"year": 2014, "title": "Volvo V40 2.0 D4 R-Design Euro 6 (s/s) 5dr"}) is None
    assert deals.ulez_status({"year": 2016, "title": "Volvo V70 1.6 D2 Business Edition Euro 5 5dr"}) == "charged"
    assert deals.ulez_status({"year": 2013, "title": "Volvo XC60 D4 SE Lux"}) == "charged"


def test_skyactiv_d_is_diesel():
    assert deals.is_diesel({"title": "Mazda 6 2.2 SKYACTIV-D SE-L Nav"})
