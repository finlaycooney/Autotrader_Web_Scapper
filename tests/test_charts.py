"""Charts page: the data helpers on small hand-made frames, and the page itself against the demo database."""
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tracker import charts  # noqa: E402


def frame(rows):
    base = dict(title="Aston Martin DB9", subtitle="5.9 V12 Touchtronic", model="DB9", seller_type="Dealer",
                seller_location="Leeds", site="pistonheads", status="active", year=2010, last_mileage=50000,
                first_seen_ts=pd.Timestamp("2026-10-01", tz="UTC"), last_seen_ts=pd.Timestamp("2026-11-29", tz="UTC"),
                url="https://example.com/car")
    df = pd.DataFrame([{**base, **r} for r in rows])
    df["name"] = df["year"].astype(str) + " " + df["title"]
    return charts.prepare(df)


def test_body_style_reads_volante_from_any_field():
    assert charts.body_style("Aston Martin DB9", "5.9 V12 Volante Touchtronic", "DB9") == "Volante"
    assert charts.body_style("Aston Martin DB9 Volante", None, None) == "Volante"
    assert charts.body_style("Aston Martin DB9", "6.0 V12 Touchtronic II", "DB9") == "Coupe"


def test_seller_kind_normalises_site_wording():
    assert [charts.seller_kind(v) for v in ["Dealer", "trade seller", "Private", "private seller", None]] == \
        ["Dealer", "Dealer", "Private", "Private", "Unknown"]


def test_filters_by_site_text_status_and_year():
    df = frame([
        dict(id=1, vehicle_id=1, last_price=30000, site="pistonheads"),
        dict(id=2, vehicle_id=2, last_price=40000, site="justastons", subtitle="5.9 V12 Volante", year=2014),
        dict(id=3, vehicle_id=3, last_price=20000, status="delisted", year=2006),
    ])
    f = charts.Filters
    assert set(charts.apply_filters(df, f())["id"]) == {1, 2}
    assert set(charts.apply_filters(df, f(include_gone=True))["id"]) == {1, 2, 3}
    assert set(charts.apply_filters(df, f(sites=["justastons"]))["id"]) == {2}
    assert set(charts.apply_filters(df, f(text="volante"))["id"]) == {2}
    assert set(charts.apply_filters(df, f(include_gone=True, years=(2005, 2011)))["id"]) == {1, 3}
    assert set(charts.apply_filters(df, f(include_gone=True), search_members={1, 3})["id"]) == {1, 3}


def test_market_totals_count_a_car_on_two_sites_once():
    df = frame([
        dict(id=1, vehicle_id=7, last_price=30000, site="justastons"),
        dict(id=2, vehicle_id=7, last_price=30000, site="pistonheads"),
        dict(id=3, vehicle_id=8, last_price=40000),
        dict(id=4, vehicle_id=9, last_price=10000, status="delisted"),
    ])
    t = charts.market_totals(df)
    assert (t["cars_for_sale"], t["adverts"], t["sites"], t["on_several_sites"]) == (2, 3, 2, 1)
    assert t["median_price"] == 35000
    sites = charts.by_site(df).set_index("site")
    assert sites.loc["pistonheads", "listings"] == 3 and sites.loc["pistonheads", "for_sale"] == 2


def test_prices_on_uses_the_price_each_car_had_that_day():
    df = frame([
        dict(id=1, vehicle_id=1, last_price=28000),                      # dropped from 30k on 1 Nov
        dict(id=2, vehicle_id=2, last_price=20000, status="delisted",   # gone on 20 Oct
             last_seen_ts=pd.Timestamp("2026-10-20", tz="UTC")),
        dict(id=3, vehicle_id=3, last_price=50000, first_seen_ts=pd.Timestamp("2026-11-10", tz="UTC")),
    ])
    obs = pd.DataFrame({
        "listing_id": [1, 1, 2, 3],
        "seen_at": pd.to_datetime(["2026-10-01", "2026-11-01", "2026-10-01", "2026-11-10"], utc=True),
        "price_gbp": [30000, 28000, 20000, 50000],
    })
    oct15 = charts.prices_on(df, obs, "2026-10-15").set_index("id")["price_then"].to_dict()
    assert oct15 == {1: 30000, 2: 20000}
    nov15 = charts.prices_on(df, obs, pd.Timestamp("2026-11-15")).set_index("id")["price_then"].to_dict()
    assert nov15 == {1: 28000, 3: 50000}


def test_every_chart_draws_and_skips_cleanly_when_empty():
    df = frame([dict(id=i, vehicle_id=i, last_price=20000 + 2500 * i, year=2005 + i, last_mileage=90000 - 5000 * i,
                     seller_type="Private" if i % 3 == 0 else "Dealer", subtitle="Volante" if i % 2 else "Coupe",
                     full_service_history="Y" if i % 2 else "N", previous_owners=i % 5 + 1, write_off_category="None declared")
                for i in range(1, 9)])
    obs = pd.DataFrame({"listing_id": df["id"], "seen_at": df["first_seen_ts"], "price_gbp": df["last_price"]})
    data = charts.ChartData(df, lambda ids: obs[obs["listing_id"].isin(ids)],
                            options={"dates": [pd.Timestamp("2026-11-29"), pd.Timestamp("2026-10-15")]})
    for c in charts.CHARTS:
        assert c.build(data) is not None, c.key
    empty = charts.ChartData(df.iloc[0:0], lambda ids: obs.iloc[0:0])
    for c in charts.CHARTS:
        assert c.build(empty) is None, c.key


def market(n=24, seed=3, **effects):
    """Cars priced by a known rule (year, body, mileage, history, owners) plus noise, to check the model finds it."""
    import numpy as np

    rnd = np.random.default_rng(seed)
    rows = []
    for i in range(n):
        year = int(rnd.integers(2005, 2016))
        miles = int(max(5000, rnd.normal(5000 * (2026 - year), 8000)))
        volante = i % 3 == 0
        fsh, owners = bool(i % 2), int(rnd.integers(1, 7))
        price = 30000 * 1.08 ** (year - 2010) * 0.97 ** (miles / 10000) * (1.1 if volante else 1)
        price *= effects.get("fsh", 1.0) if fsh else 1.0
        price *= effects.get("owners", 1.0) if owners <= charts.LOW_OWNERS else 1.0
        price *= float(np.exp(rnd.normal(0, effects.get("noise", 0.04))))
        rows.append(dict(id=i + 1, vehicle_id=i + 1, year=year, last_mileage=miles, last_price=int(price),
                         subtitle="5.9 V12 Volante" if volante else "5.9 V12", full_service_history="Y" if fsh else "N",
                         previous_owners=owners, write_off_category="None declared"))
    return frame(rows)


def test_expected_price_finds_a_car_priced_well_under_the_rest():
    df = market()
    df.loc[df["id"] == 5, "last_price"] = (df.loc[df["id"] == 5, "last_price"] * 0.7).astype(int)
    df = charts.prepare(df.drop(columns=["body", "seller", "site_label", "price", "mileage", "hover"]))
    fit = charts.expected_prices(df)
    assert fit is not None and "mileage" in fit.terms and fit.with_mileage == len(df)
    gaps = fit.cars.set_index("id")["gap_pct"]
    assert gaps.idxmin() == 5 and gaps[5] < -20      # left out of its own fit, so it can't hide itself
    assert gaps.drop(5).abs().median() < 8
    assert fit.r2 > 0.8


def test_expected_price_counts_a_car_on_two_sites_once_and_needs_enough_cars():
    df = market(n=8)
    twin = df.iloc[[0]].assign(id=99, site="justastons")
    fit = charts.expected_prices(pd.concat([df, twin]))
    assert len(fit.cars) == 8
    assert charts.expected_prices(df.iloc[:5]) is None


def test_expected_price_leaves_mileage_out_when_too_few_cars_have_it():
    df = market(n=12)
    df.loc[df.index[3:], "mileage"] = None
    fit = charts.expected_prices(df)
    assert "mileage" not in fit.terms and fit.with_mileage == 0
    assert "Too few cars have a mileage" in charts.price_vs_expected_note(charts.ChartData(df))


def test_premiums_recover_a_known_service_history_premium():
    t = charts.premiums(market(n=40, fsh=1.12)).set_index("factor")
    fsh = t.loc["Full service history"]
    assert 6 < fsh["premium_pct"] < 18 and fsh["lo_pct"] > 0       # clear of zero
    owners = t.loc[f"{charts.LOW_OWNERS} or fewer owners"]
    assert owners["lo_pct"] < 0 < owners["hi_pct"]                   # no effect built in, so the range spans zero
    assert pd.isna(t.loc["No Cat (write-off) history", "premium_pct"])  # every car is "None declared": no other side


def test_premiums_say_why_when_nothing_is_recorded():
    df = market(n=10).assign(full_service_history=None, previous_owners=None, write_off_category=None)
    data = charts.ChartData(df)
    assert charts.premium_chart(data) is None
    assert "details = true" in charts.premium_empty(data)


def test_point_id_accepts_each_shape_streamlit_sends():
    assert charts.point_id({"customdata": {"0": 41}}) == 41
    assert charts.point_id({"customdata": [41]}) == 41
    assert charts.point_id({"customdata": 41}) == 41
    assert charts.point_id({}) is None


def test_rows_pairs_half_width_charts():
    C = charts.Chart
    layout = charts.rows([C("a", "", None, width="half"), C("b", "", None, width="half"), C("c", "", None),
                          C("d", "", None, width="half"), C("e", "", None)])
    assert [[c.key for c in r] for r in layout] == [["a", "b"], ["c"], ["d"], ["e"]]


# ---------------------------------------------------------------- the page

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402
from tracker.demo import build  # noqa: E402


@pytest.fixture(scope="module")
def demo_db(tmp_path_factory):
    return build(tmp_path_factory.mktemp("demo") / "demo.db")


def charts_app(demo_db, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["dashboard.py", "--db", str(demo_db)])
    app = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60)
    app.session_state["page"] = "Charts"
    return app


def test_charts_page_renders_every_chart(demo_db, monkeypatch):
    app = charts_app(demo_db, monkeypatch)
    app.run()
    assert not app.exception, [e.value for e in app.exception]
    titles = [m.value for m in app.markdown]
    for c in charts.CHARTS:
        assert f"**{c.title}**" in titles
    assert any(m.label == "On more than one site" and m.value == "3" for m in app.metric)


def test_charts_filters_and_compare_dates(demo_db, monkeypatch):
    app = charts_app(demo_db, monkeypatch)
    app.run()
    app.text_input(key="ch_text").input("volante").run()
    app.selectbox(key="ch_gone").select("With gone").run()
    app.toggle(key="price_distribution_compare").set_value(True).run()
    assert not app.exception, [e.value for e in app.exception]
    adverts = next(m.value for m in app.metric if m.label == "Adverts")
    assert 0 < int(adverts) < 33


def test_filters_that_match_nothing_say_so(demo_db, monkeypatch):
    app = charts_app(demo_db, monkeypatch)
    app.run()
    app.text_input(key="ch_text").input("no such car").run()
    assert not app.exception
    assert any("No cars match" in i.value for i in app.info)


def test_watchlist_open_button_goes_to_car_detail(demo_db, monkeypatch):
    """It used to crash: the page was changed after the page picker had been drawn."""
    monkeypatch.setattr(sys, "argv", ["dashboard.py", "--db", str(demo_db)])
    app = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60)
    app.session_state["page"] = "Watchlist"
    app.run()
    next(b for b in app.button if b.label == "Open").click().run()
    assert not app.exception, [e.value for e in app.exception]
    assert app.session_state["page"] == "Car detail"
