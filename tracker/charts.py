"""Data and figures for the dashboard's Charts page. Plain pandas and plotly, no Streamlit, so it can be tested on its own.

Each chart is a `Chart` in `CHARTS`. The page draws them in order; `phase` records which roadmap phase each belongs to.
To add one (phase 2: above/below expected price, FSH/owners/no-Cat premiums; phase 3: median price over time,
market-wide price drops, Collecting Cars sold vs dealer asking), write a `build(data) -> Figure | None` and append it.
`ChartData.observations()` gives every price sighting for the filtered cars, which the over-time charts need.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

import pandas as pd
import plotly.graph_objects as go

from . import cars as carmod

SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600"]  # same fixed order as the rest of the dashboard
MUTED = "#9c9c9c"
VERSION_COLORS = SERIES + ["#8e5bd6", "#d6457a"]  # versions of one car (e.g. Alpina B3/D3 by generation)
GRID = "rgba(128,128,128,0.15)"
# One hue, light to dark, for the model year: older cars lighter. Starts at step 250 so no point fades into the page.
YEAR_SCALE = [[0, "#84b9f3"], [0.33, "#338ced"], [0.66, "#1b64be"], [1, "#0e3d7e"]]

SITE_NAMES = {
    "autotrader": "Autotrader", "pistonheads": "PistonHeads", "collectingcars": "Collecting Cars",
    "carandclassic": "Car & Classic", "parkers": "Parkers", "nicholasmee": "Nicholas Mee", "justastons": "Just Astons",
    "mcgurk": "McGurk", "chilternaston": "Chiltern Aston Centre",
}
OPEN_TOP = re.compile(r"\b(volante|convertible|roadster|cabrio(let)?|spyder|spider)\b", re.I)


def site_name(site: str) -> str:
    return SITE_NAMES.get(site, str(site).replace("_", " ").title())


def body_style(*texts) -> str:
    """'Volante' for open-top cars, otherwise 'Coupe'. Reads the title, variant and model, so it works on every site."""
    return "Volante" if any(isinstance(t, str) and OPEN_TOP.search(t) for t in texts) else "Coupe"


def seller_kind(value) -> str:
    if not isinstance(value, str) or not value.strip():
        return "Unknown"
    v = value.strip().lower()
    if v.startswith(("private", "owner")):
        return "Private"
    if v.startswith(("dealer", "trade")):
        return "Dealer"
    return value.strip().title()


def version(row, cars: list | None = None) -> str:
    """What tells this advert apart from others of the same car: 'Coupe'/'Volante' for a DB9, 'M Sport' for a 335i,
    'B3 F30' or 'D3 E90' for an Alpina. Uses the advert's `car` column where there is one."""
    texts = [row.get("title"), row.get("subtitle"), row.get("model"), row.get("make")]
    car = carmod.by_name(cars or carmod.DEFAULT_CARS, row.get("car")) if isinstance(row.get("car"), str) else None
    if car is None:
        return body_style(*texts[:3])
    year = row.get("year")
    return car.split(texts, None if year is None or pd.isna(year) else int(year))


def prepare(listings: pd.DataFrame, cars: list | None = None) -> pd.DataFrame:
    """Adds the columns the charts group and label by. `listings` is the dashboard's listings() frame."""
    df = listings.copy()
    if df.empty:
        for col in ("body", "seller", "site_label", "price", "mileage", "hover"):
            df[col] = pd.Series(dtype="object")
        return df
    df["body"] = [version(r, cars) for r in df.to_dict("records")]
    df["seller"] = df["seller_type"].map(seller_kind)
    df["site_label"] = df["site"].map(site_name)
    df["price"] = pd.to_numeric(df["last_price"], errors="coerce")
    df["mileage"] = pd.to_numeric(df["last_mileage"], errors="coerce")
    miles = df["mileage"].map(lambda m: f"{int(m):,} miles" if pd.notna(m) else "mileage unknown")
    df["hover"] = (
        "<b>" + df["name"].fillna("") + "</b><br>" + df["subtitle"].fillna("").str.slice(0, 40) + "<br>"
        + miles + " · " + df["seller"] + " · " + df["site_label"]
        + df["seller_location"].fillna("").map(lambda t: f" · {t}" if t else "")
    )
    return df


@dataclass
class Filters:
    search: str | None = None          # saved search name; None is every search
    text: str = ""                     # matches title, variant or model, e.g. "volante" or "GT"
    sites: list[str] = field(default_factory=list)  # empty is every site
    include_gone: bool = False
    years: tuple[int, int] | None = None


def apply_filters(df: pd.DataFrame, f: Filters, search_members: set[int] | None = None) -> pd.DataFrame:
    out = df
    if search_members is not None:
        out = out[out["id"].isin(search_members)]
    if not f.include_gone:
        out = out[out["status"] == "active"]
    if f.sites:
        out = out[out["site"].isin(f.sites)]
    if f.text.strip():
        words = f.text.strip().lower().split()
        hay = (out["title"].fillna("") + " " + out["subtitle"].fillna("") + " " + out["model"].fillna("")).str.lower()
        for w in words:
            out = out[hay.loc[out.index].str.contains(re.escape(w))]
    if f.years:
        lo, hi = f.years
        out = out[out["year"].isna() | out["year"].between(lo, hi)]
    return out


@dataclass
class ChartData:
    cars: pd.DataFrame                                   # one row per advert, after every filter
    load_observations: Callable[[list[int]], pd.DataFrame] | None = None
    history: pd.DataFrame | None = None                  # same filters but gone cars kept, for charts about past dates
    options: dict = field(default_factory=dict)          # values from a chart's own controls, e.g. the dates to compare
    _obs: pd.DataFrame | None = None

    def __post_init__(self):
        if self.history is None:
            self.history = self.cars

    def observations(self) -> pd.DataFrame:
        """Every price sighting (listing_id, seen_at, price_gbp) for the adverts in `history`. Loaded once, on first use."""
        if self._obs is None:
            ids = self.history["id"].astype(int).tolist()
            self._obs = self.load_observations(ids) if self.load_observations and ids else pd.DataFrame(
                columns=["listing_id", "seen_at", "price_gbp"])
        return self._obs


def _layout(fig: go.Figure, height=380, x_title=None, legend=True, **kw) -> go.Figure:
    fig.update_layout(
        height=height, margin=dict(l=8, r=8, t=8, b=8), plot_bgcolor="rgba(0,0,0,0)", hovermode="closest",
        showlegend=legend, legend=dict(orientation="h", y=1.1, x=0),
        yaxis=dict(tickprefix="£", tickformat=",", gridcolor=GRID, zeroline=False),
        xaxis=dict(title=x_title, gridcolor=GRID, zeroline=False), **kw,
    )
    return fig


def _marker(color, **kw):
    return dict(size=10, color=color, line=dict(width=2, color="white"), **kw)


HOVER = "%{text}<br><b>£%{y:,.0f}</b><br><i>Click to open</i><extra></extra>"


def price_vs_mileage(data: ChartData) -> go.Figure | None:
    d = data.cars.dropna(subset=["price", "mileage"])
    if d.empty:
        return None
    years = d["year"].dropna()
    fig = go.Figure(go.Scatter(
        x=d["mileage"], y=d["price"], mode="markers", text=d["hover"], customdata=d[["id"]].to_numpy(),
        marker=_marker(d["year"], colorscale=YEAR_SCALE, showscale=True,
                       cmin=years.min() if not years.empty else None, cmax=years.max() if not years.empty else None,
                       colorbar=dict(title="Year", thickness=12, tickformat="d", outlinewidth=0)),
        hovertemplate=HOVER, name="Cars",
    ))
    _layout(fig, x_title="Mileage", legend=False)
    fig.update_xaxes(tickformat=",")
    return fig


def price_vs_year(data: ChartData) -> go.Figure | None:
    d = data.cars.dropna(subset=["price", "year"])
    if d.empty:
        return None
    fig = go.Figure()
    # The DB9's Coupe/Volante keep their usual order; other cars' versions are sorted by name ('B3 E90', 'B3 F30', ...).
    order = [b for b in ["Coupe", "Volante"] if b in set(d["body"])] + sorted(set(d["body"]) - {"Coupe", "Volante"})
    n = len(order)
    for i, body in enumerate(order):
        part = d[d["body"] == body]
        color = VERSION_COLORS[i] if i < len(VERSION_COLORS) else MUTED
        # side by side within a year, so versions never hide each other
        offset = 0.0 if n == 1 else -0.3 + 0.6 * i / (n - 1)
        fig.add_trace(go.Scatter(
            x=part["year"] + offset, y=part["price"], mode="markers", name=body, legendgroup=body,
            text=part["hover"], customdata=part[["id"]].to_numpy(), marker=_marker(color), hovertemplate=HOVER,
        ))
        med = part.groupby("year")["price"].median()
        if len(med) > 1:
            fig.add_trace(go.Scatter(
                x=med.index + offset, y=med.values, mode="lines", name=f"{body} median", legendgroup=body,
                line=dict(width=2, color=color), opacity=0.6, showlegend=False,
                hovertemplate=f"{body} median, %{{x:.0f}}<br><b>£%{{y:,.0f}}</b><extra></extra>",
            ))
    _layout(fig, x_title="Model year")
    fig.update_xaxes(tickformat="d", dtick=1, showgrid=False)
    return fig


def dealer_vs_private(data: ChartData) -> go.Figure | None:
    d = data.cars.dropna(subset=["price"])
    d = d[d["seller"].isin(["Dealer", "Private"])]
    if d.empty:
        return None
    fig = go.Figure()
    for seller in ["Dealer", "Private"]:
        part = d[d["seller"] == seller]
        if part.empty:
            continue
        fig.add_trace(go.Box(
            x=part["price"], name=f"{seller} ({len(part)})", orientation="h", boxpoints="all", jitter=0.5, pointpos=0,
            text=part["hover"], customdata=part[["id"]].to_numpy(),
            marker=dict(size=9, color=SERIES[0], line=dict(width=1.5, color="white")),
            line=dict(width=1.5, color=MUTED), fillcolor="rgba(0,0,0,0)",
            hovertemplate="%{text}<br><b>£%{x:,.0f}</b><br><i>Click to open</i><extra></extra>", hoveron="points",
        ))
    _layout(fig, height=300, legend=False)
    fig.update_layout(xaxis=dict(tickprefix="£", tickformat=",", gridcolor=GRID), yaxis=dict(tickprefix="", gridcolor=GRID))
    return fig


def dealer_vs_private_summary(data: ChartData) -> str | None:
    d = data.cars.dropna(subset=["price"])
    med = d.groupby("seller")["price"].median()
    if "Dealer" not in med or "Private" not in med:
        return None
    gap = med["Dealer"] - med["Private"]
    word = "below" if gap > 0 else "above"
    return (f"Median private asking price £{int(med['Private']):,}, £{abs(int(gap)):,} {word} the dealer median of "
            f"£{int(med['Dealer']):,}. This doesn't yet allow for year or mileage.")


def by_site(cars: pd.DataFrame) -> pd.DataFrame:
    """Per site: adverts, how many are for sale, and the median asking price of those for sale."""
    if cars.empty:
        return pd.DataFrame(columns=["site", "site_label", "listings", "for_sale", "median_price"])
    g = cars.groupby("site")
    out = pd.DataFrame({
        "listings": g.size(),
        "for_sale": g.apply(lambda x: int((x["status"] == "active").sum()), include_groups=False),
        "median_price": g.apply(lambda x: x.loc[x["status"] == "active", "price"].median(), include_groups=False),
    }).reset_index()
    out["site_label"] = out["site"].map(site_name)
    return out.sort_values(["for_sale", "listings"], ascending=False).reset_index(drop=True)


def market_totals(cars: pd.DataFrame) -> dict:
    """Whole market, counting a car listed on two sites once (adverts matched to the same vehicle)."""
    active = cars[cars["status"] == "active"]
    per_car = active.sort_values("price").drop_duplicates("vehicle_id") if not active.empty else active
    multi = active.groupby("vehicle_id")["site"].nunique() if not active.empty else pd.Series(dtype=int)
    return {
        "cars_for_sale": int(per_car["vehicle_id"].nunique()) if not per_car.empty else 0,
        "adverts": len(active),
        "median_price": per_car["price"].median() if not per_car.empty else None,
        "sites": int(active["site"].nunique()) if not active.empty else 0,
        "on_several_sites": int((multi > 1).sum()),
    }


def _site_bars(t: pd.DataFrame, col: str, text: list[str], hover: str, money=False) -> go.Figure:
    t = t.iloc[::-1]  # largest at the top
    fig = go.Figure(go.Bar(
        x=t[col], y=t["site_label"], orientation="h", marker=dict(color=SERIES[0], cornerradius=4),
        text=text[::-1], textposition="outside", cliponaxis=False, customdata=t[["listings", "for_sale"]].to_numpy(),
        hovertemplate=hover,
    ))
    fig.update_layout(
        height=max(200, 44 * len(t) + 40), margin=dict(l=8, r=40, t=8, b=8), plot_bgcolor="rgba(0,0,0,0)",
        showlegend=False, bargap=0.35,
        xaxis=dict(visible=False, range=[0, (t[col].max() or 1) * 1.25]), yaxis=dict(showgrid=False),
    )
    return fig


def site_counts(data: ChartData) -> go.Figure | None:
    t = by_site(data.cars)
    if t.empty:
        return None
    return _site_bars(t, "for_sale", [str(int(v)) for v in t["for_sale"]],
                      "%{y}<br><b>%{x} for sale</b><br>%{customdata[0]} adverts recorded<extra></extra>")


def site_medians(data: ChartData) -> go.Figure | None:
    t = by_site(data.cars).dropna(subset=["median_price"])
    if t.empty:
        return None
    return _site_bars(t, "median_price", [f"£{int(v):,}" for v in t["median_price"]],
                      "%{y}<br><b>£%{x:,.0f}</b> median<br>%{customdata[1]} for sale<extra></extra>")


def prices_on(cars: pd.DataFrame, obs: pd.DataFrame, day) -> pd.DataFrame:
    """The adverts live on `day` and the asking price each had that day.

    Live means first seen by the end of the day and, unless still for sale, last seen on or after it.
    Needs `first_seen_ts`, `last_seen_ts` and `status` on `cars` and UTC `seen_at` on `obs`.
    """
    day = pd.Timestamp(day)
    day = (day.tz_localize("UTC") if day.tzinfo is None else day.tz_convert("UTC")).normalize()
    cutoff = day + pd.Timedelta(days=1)
    alive = cars[(cars["first_seen_ts"] < cutoff) & ((cars["status"] == "active") | (cars["last_seen_ts"] >= day))]
    if alive.empty or obs.empty:
        return alive.iloc[0:0].assign(price_then=pd.Series(dtype=float))
    seen = obs[obs["listing_id"].isin(alive["id"]) & (obs["seen_at"] < cutoff)].dropna(subset=["price_gbp"])
    last = seen.sort_values("seen_at").groupby("listing_id")["price_gbp"].last()
    out = alive[alive["id"].isin(last.index)].copy()
    out["price_then"] = out["id"].map(last).astype(float)
    return out


def cars_on(cars: pd.DataFrame, obs: pd.DataFrame, day) -> pd.DataFrame:
    """Like prices_on, but a car advertised on two sites counts once, at its lower price."""
    out = prices_on(cars, obs, day)
    return out.sort_values("price_then").drop_duplicates("vehicle_id") if not out.empty else out


def density(values, grid):
    """Gaussian kernel density, scaled so the curve reads as cars per £1,000 of asking price."""
    import numpy as np

    v = np.asarray(values, dtype=float)
    n = len(v)
    spread = min(v.std(ddof=1), (np.percentile(v, 75) - np.percentile(v, 25)) / 1.34) if n > 1 else 0
    bw = 0.9 * (spread or v.std(ddof=1) or 1000.0) * n ** -0.2  # Silverman's rule
    bw = max(bw, 750.0)  # never narrower than a typical price step, or each car becomes its own spike
    z = (grid[:, None] - v[None, :]) / bw
    return np.exp(-0.5 * z ** 2).sum(axis=1) / (bw * np.sqrt(2 * np.pi)) * 1000.0


def price_distribution(data: ChartData) -> go.Figure | None:
    import numpy as np

    days = [d for d in data.options.get("dates", [pd.Timestamp.now(tz="UTC")]) if d is not None]
    obs = data.observations()
    snaps = [(d, cars_on(data.history, obs, d)) for d in days]
    snaps = [(d, s) for d, s in snaps if not s.empty]
    if not snaps:
        return None
    allp = pd.concat([s["price_then"] for _, s in snaps])
    lo, hi = allp.min(), allp.max()
    pad = max((hi - lo) * 0.3, 4000)
    grid = np.linspace(max(0, lo - pad), hi + pad, 300)
    fig = go.Figure()
    peak = 0.0
    curves = []
    for i, (d, snap) in enumerate(snaps):
        color, label = SERIES[i], pd.Timestamp(d).strftime("%-d %b %Y")
        if len(snap) >= 3:
            y = density(snap["price_then"], grid)
            peak = max(peak, y.max())
            curves.append((y, color, label, snap))
        else:
            curves.append((None, color, label, snap))
    rug_step = (peak or 1) * 0.07
    for i, (y, color, label, snap) in enumerate(curves):
        n = len(snap)
        if y is not None:
            fig.add_trace(go.Scatter(
                x=grid, y=y, mode="lines", name=f"{label}: {n} cars, median £{int(snap['price_then'].median()):,}", legendgroup=label, line=dict(width=2, color=color),
                fill="tozeroy", fillcolor=_alpha(color, 0.12),
                hovertemplate=f"{label}<br>around £%{{x:,.0f}}: %{{y:.2f}} cars per £1k<extra></extra>",
            ))
        fig.add_trace(go.Scatter(  # one tick per car under the curve; hover or click it like any other dot
            x=snap["price_then"], y=[-(i + 1) * rug_step] * n, mode="markers", name=f"{label}: {n} cars", legendgroup=label,
            showlegend=y is None, text=snap["hover"], customdata=snap[["id"]].to_numpy(),
            marker=dict(symbol="line-ns-open", size=14, color=color, line=dict(width=2, color=color)),
            hovertemplate=f"%{{text}}<br><b>£%{{x:,.0f}}</b> on {label}<br><i>Click to open</i><extra></extra>",
        ))
        med = snap["price_then"].median()
        fig.add_vline(x=med, line=dict(color=color, width=1, dash="dot"))  # the legend gives the figure
    _layout(fig, height=360)
    fig.update_layout(
        xaxis=dict(tickprefix="£", tickformat=",", gridcolor=GRID, zeroline=False),
        yaxis=dict(title="Cars per £1,000", tickprefix="", gridcolor=GRID, zeroline=False,
                   range=[-(len(curves) + 0.8) * rug_step, (peak or 1) * 1.15]),
    )
    return fig


def _alpha(hex_color: str, a: float) -> str:
    h = hex_color.lstrip("#")
    return f"rgba({int(h[0:2], 16)},{int(h[2:4], 16)},{int(h[4:6], 16)},{a})"


def price_distribution_summary(data: ChartData) -> str | None:
    days = sorted(pd.Timestamp(d) for d in data.options.get("dates", []) if d is not None)
    if len(days) < 2:
        return None
    obs = data.observations()
    early, late = (cars_on(data.history, obs, d)["price_then"] for d in (days[0], days[-1]))
    if early.empty or late.empty:
        return None
    gap = late.median() - early.median()
    fmt = lambda d: d.strftime("%-d %b")
    move = "didn't move" if gap == 0 else f"went {'up' if gap > 0 else 'down'} £{abs(int(gap)):,}"
    return (f"From {fmt(days[0])} to {fmt(days[-1])} the median {move}, with {len(early)} cars for sale "
            f"on the first date and {len(late)} on the second.")


@dataclass
class Chart:
    key: str
    title: str
    build: Callable[[ChartData], go.Figure | None]
    caption: str = ""
    phase: int = 1
    clickable: bool = True   # points carry the advert id, so a click opens the car
    width: str = "full"      # "full" or "half"; two halves in a row share it
    note: Callable[[ChartData], str | None] | None = None  # a line of text worked out from the filtered cars
    controls: str | None = None  # "dates": the page draws date pickers and passes them in ChartData.options["dates"]


CHARTS: list[Chart] = [
    Chart("price_mileage", "Price against mileage", price_vs_mileage,
          "Each dot is an advert, darker for newer cars.", width="half"),
    Chart("price_year", "Price by model year and version", price_vs_year,
          "Lines join the median for each year.", width="half"),
    Chart("dealer_private", "Dealer and private asking prices", dealer_vs_private,
          "Boxes show the middle half of prices and the median.", note=dealer_vs_private_summary),
    Chart("price_distribution", "Spread of asking prices on a date", price_distribution,
          "The curve is a smoothed count of cars at each price; ticks underneath are the cars themselves.",
          note=price_distribution_summary, controls="dates"),
    Chart("site_counts", "For sale on each site", site_counts, clickable=False, width="half"),
    Chart("site_medians", "Median asking price on each site", site_medians, clickable=False, width="half"),
]


def rows(items: list[Chart]) -> list[list[Chart]]:
    """Lays charts out in rows: two consecutive half-width charts share a row, everything else gets its own."""
    out: list[list[Chart]] = []
    for c in items:
        if c.width == "half" and out and len(out[-1]) == 1 and out[-1][0].width == "half":
            out[-1].append(c)
        else:
            out.append([c])
    return out


def point_id(point: dict) -> int | None:
    """The advert id a clicked point carries. Streamlit hands customdata back as a dict, a list or a bare value."""
    cd = point.get("customdata")
    if isinstance(cd, dict):  # a 2-D customdata row comes back keyed by column, {'0': 41}
        cd = cd.get("0", cd.get(0))
    if isinstance(cd, (list, tuple)):
        cd = cd[0] if cd else None
    try:
        return int(cd)
    except (TypeError, ValueError):
        return None
