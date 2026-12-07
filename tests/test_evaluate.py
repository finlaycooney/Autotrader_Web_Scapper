"""The expected-price evaluation harness (tracker/evaluate.py). No network."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from tracker import charts, evaluate  # noqa: E402
from tracker.__main__ import main  # noqa: E402
from test_deals import cars  # noqa: E402


def dated(df, days):
    df = df.copy()
    start = pd.Timestamp("2026-12-01", tz="UTC")
    df["first_seen"] = [(start + pd.Timedelta(days=d)).isoformat() for d in days]
    df["last_seen"] = pd.Timestamp("2026-12-07", tz="UTC").isoformat()
    return df


def test_leave_one_out_matches_the_models_own_left_out_prices():
    df = cars(30)
    res = evaluate.leave_one_out(df, charts.predict_prices).set_index("id")
    own = charts.expected_prices(df).cars.set_index("id")
    assert len(res) == 30
    assert np.allclose(res["expected"], own.loc[res.index, "expected"], rtol=1e-6)


def test_leave_one_out_also_leaves_out_the_same_car_on_another_site():
    df = cars(20)
    dupe = df[df["id"] == 3].assign(id=99, site="cazoo", price=float(df.loc[df["id"] == 3, "price"].iloc[0]) + 500)
    with_dupe = evaluate.leave_one_out(pd.concat([df, dupe], ignore_index=True), charts.predict_prices).set_index("id")
    alone = evaluate.leave_one_out(df, charts.predict_prices).set_index("id")
    assert 99 not in with_dupe.index                       # one row per vehicle, at its lower price
    assert np.isclose(with_dupe.loc[3, "expected"], alone.loc[3, "expected"])


def test_model_beats_the_median_baseline_on_cars_priced_by_year_and_mileage():
    df = cars(40)
    model = evaluate.metrics(evaluate.leave_one_out(df, charts.predict_prices)).loc["All cars"]
    naive = evaluate.metrics(evaluate.leave_one_out(df, evaluate.median_price)).loc["All cars"]
    assert model["mape"] < 5 < naive["mape"]
    assert model["within_10"] == 100


def test_too_few_cars_are_counted_but_not_priced():
    res = evaluate.leave_one_out(cars(5), charts.predict_prices)
    m = evaluate.metrics(res).loc["Aston Martin DB9"]
    assert m["n"] == 0 and m["covered"] == 0


def test_metrics_by_hand():
    res = pd.DataFrame(dict(car=["A", "A", "B"], id=[1, 2, 3], vehicle_id=[1, 2, 3],
                            price=[10000, 20000, 10000], expected=[11000, 18000, np.nan]))
    m = evaluate.metrics(res)
    assert m.loc["A", "mae_gbp"] == 1500 and m.loc["A", "mape"] == 10 and m.loc["A", "within_10"] == 100
    assert m.loc["A", "bias"] == 0           # +10% and -10%
    assert m.loc["B", "n"] == 0 and m.loc["All cars", "covered"] == 2 / 3 * 100


def test_time_split_fits_on_earlier_cars_and_predicts_later_ones():
    df = dated(cars(30), [0] * 20 + [5] * 10)
    cutoff = pd.Timestamp("2026-12-03", tz="UTC")
    res = evaluate.time_split(df, charts.predict_prices, cutoff)
    assert sorted(res["id"]) == list(range(21, 31))
    expected = charts.predict_prices(df[df["id"] <= 20], df[df["id"] > 20])
    assert np.allclose(res.set_index("id")["expected"].sort_index(), expected.to_numpy())
    # a car already on sale before the cut-off is not "new" when it shows up on another site later
    relisted = df[df["id"] == 1].assign(id=50, first_seen=df["first_seen"].iloc[-1])
    assert 50 not in set(evaluate.time_split(pd.concat([df, relisted], ignore_index=True), charts.predict_prices, cutoff)["id"])


def test_cli_runs_on_a_demo_database(tmp_path, capsys):
    from tracker.demo import build

    db_path = build(tmp_path / "demo.db")
    cfg = tmp_path / "tracker.toml"
    cfg.write_text(f'database = "{db_path}"\n')
    assert main(["--config", str(cfg), "evaluate"]) == 0
    out = capsys.readouterr().out
    assert "Leave-one-out" in out and "All cars" in out
