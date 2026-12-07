"""How accurate is the expected price? Scores a price model on cars it wasn't fitted on.

    python -m tracker evaluate              # leave-one-out on the cars for sale now, per tracked car and overall
    python -m tracker evaluate --time-split # fit on what was for sale at a date, predict the cars listed after it

A price model is any function `predict(train, test) -> Series` that fits on the `train` adverts and returns an expected
price for each row of `test` (NaN where it can't). New models go in MODELS so they can be compared with the current one
on the same cars. The model only sees each advert's price, year, version (`body`) and mileage: Fin's own buying
factors (ULEZ, distance, running costs, shortlist, spec preferences) never go into a model or its training data.

Two checks:
- Leave-one-out: each car's price is predicted by a model fitted on every other car of its kind (with any other advert
  for the same vehicle also left out). This is how the deal score uses the model today.
- Time split: fit on the cars on sale at a cut-off date and predict cars first listed after it. Closer to how a new
  advert is judged when it appears; needs some history to mean much.
"""
from __future__ import annotations

from typing import Callable

import numpy as np
import pandas as pd

from . import cars as carmod
from . import charts

Predictor = Callable[[pd.DataFrame, pd.DataFrame], pd.Series]


def median_price(train: pd.DataFrame, test: pd.DataFrame) -> pd.Series:
    """Naive baseline: every car is worth the median asking price of its kind. A model should beat this comfortably."""
    d = charts._per_car(train)
    value = float(d["price"].median()) if len(d) >= charts.MIN_FIT else np.nan
    return pd.Series(value, index=test.index, dtype=float)


MODELS: dict[str, Predictor] = {
    "current": charts.predict_prices,   # log price on year, version and mileage, fitted per tracked car
    "median": median_price,
}

COLUMNS = ["car", "id", "vehicle_id", "price", "expected"]


def leave_one_out(cars: pd.DataFrame, predict: Predictor) -> pd.DataFrame:
    """One row per vehicle: its asking price and the price predicted without it (or its other adverts) in the fit."""
    rows = []
    for car, group in cars[cars["car"].notna() & (cars["car"] != carmod.OTHER)].groupby("car"):
        for idx, r in charts._per_car(group).iterrows():
            train = group[group["vehicle_id"] != r["vehicle_id"]] if pd.notna(r.get("vehicle_id")) else group.drop(idx)
            expected = predict(train, group.loc[[idx]]).iloc[0]
            rows.append(dict(car=car, id=r["id"], vehicle_id=r.get("vehicle_id"), price=r["price"], expected=expected))
    return pd.DataFrame(rows, columns=COLUMNS)


def default_cutoff(cars: pd.DataFrame) -> pd.Timestamp:
    """The date by which three quarters of the cars had been seen, so a quarter are left to predict."""
    return pd.to_datetime(cars["first_seen"], utc=True, format="ISO8601").quantile(0.75)


def time_split(cars: pd.DataFrame, predict: Predictor, cutoff: pd.Timestamp) -> pd.DataFrame:
    """Fit on each car's adverts that were on sale at `cutoff`; predict the vehicles first seen after it."""
    first = pd.to_datetime(cars["first_seen"], utc=True, format="ISO8601")
    last = pd.to_datetime(cars["last_seen"], utc=True, format="ISO8601")
    on_sale = (first <= cutoff) & ((last >= cutoff) | (cars["status"] == "active"))
    rows = []
    for car, group in cars[cars["car"].notna() & (cars["car"] != carmod.OTHER)].groupby("car"):
        train = group[on_sale.loc[group.index]]
        seen = set(group.loc[first.loc[group.index] <= cutoff, "vehicle_id"].dropna())
        new = group[(first.loc[group.index] > cutoff) & ~group["vehicle_id"].isin(seen)]
        test = charts._per_car(new)
        if test.empty:
            continue
        expected = predict(train, test)
        for idx, r in test.iterrows():
            rows.append(dict(car=car, id=r["id"], vehicle_id=r.get("vehicle_id"), price=r["price"],
                             expected=expected.loc[idx]))
    return pd.DataFrame(rows, columns=COLUMNS)


def metrics(results: pd.DataFrame) -> pd.DataFrame:
    """Accuracy per car and overall ('All cars'), over the cars the model could price.

    mae_gbp: average miss in pounds. mape: average miss as % of the asking price. median_ape: the typical car's miss.
    within_10: share of cars priced within 10%. bias: median of (expected - price) / price; positive means the model
    guesses high. covered: share of cars the model could price at all."""
    def one(g: pd.DataFrame) -> dict:
        ok = g.dropna(subset=["expected"])
        err = ok["expected"] - ok["price"]
        ape = (err.abs() / ok["price"]) * 100
        return dict(n=len(ok), covered=len(ok) / len(g) * 100 if len(g) else np.nan,
                    mae_gbp=err.abs().mean(), mape=ape.mean(), median_ape=ape.median(),
                    within_10=(ape <= 10).mean() * 100 if len(ok) else np.nan,
                    bias=(err / ok["price"]).median() * 100 if len(ok) else np.nan)

    if results.empty:
        return pd.DataFrame(columns=["n", "covered", "mae_gbp", "mape", "median_ape", "within_10", "bias"])
    out = {car: one(g) for car, g in results.groupby("car")}
    out["All cars"] = one(results)
    return pd.DataFrame.from_dict(out, orient="index")


def report(table: pd.DataFrame, baseline: pd.DataFrame | None = None) -> str:
    """The metrics table as text, with the baseline's average % miss alongside when given."""
    lines = [f"{'car':<20}{'n':>5}{'priced':>8}{'avg £ off':>11}{'avg % off':>11}{'typical %':>11}{'within 10%':>12}"
             f"{'bias %':>8}" + (f"{'median-price %':>16}" if baseline is not None else "")]
    for car, r in table.iterrows():
        if r["n"] == 0:
            lines.append(f"{car:<20}{0:>5}{r['covered']:>7.0f}%   too few cars to fit")
            continue
        line = (f"{car:<20}{int(r['n']):>5}{r['covered']:>7.0f}%{r['mae_gbp']:>11,.0f}{r['mape']:>10.1f}%"
                f"{r['median_ape']:>10.1f}%{r['within_10']:>11.0f}%{r['bias']:>+8.1f}")
        if baseline is not None and car in baseline.index and baseline.loc[car, "n"]:
            line += f"{baseline.loc[car, 'mape']:>15.1f}%"
        lines.append(line)
    return "\n".join(lines)


def run(market: pd.DataFrame, model: str = "current", time_split_at: pd.Timestamp | None = None,
        include_gone: bool = False) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, str]:
    """(per-vehicle results, metrics, baseline metrics, description) for the chosen check on `market`
    (deals.load_market output)."""
    predict = MODELS[model]
    if time_split_at is not None:
        res = time_split(market, predict, time_split_at)
        base = time_split(market, median_price, time_split_at)
        what = f"Time split: fitted on cars on sale at {time_split_at:%Y-%m-%d %H:%M}, predicting cars listed after"
    else:
        cars = market if include_gone else market[market["status"] == "active"]
        res = leave_one_out(cars, predict)
        base = leave_one_out(cars, median_price)
        what = "Leave-one-out on " + ("every car seen" if include_gone else "the cars for sale now")
    return res, metrics(res), metrics(base), f"{what} (model: {model})"
