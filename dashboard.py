"""Car price tracker dashboard.

    streamlit run dashboard.py                      # uses the database named in tracker.toml
    streamlit run dashboard.py -- --db data/demo.db # any other database, e.g. the demo
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from tracker import cars as carmod
from tracker import charts
from tracker import deals
from tracker import mot
from tracker import db as tdb
from tracker.demo import DEMO_SEARCH

SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600"]  # fixed categorical order, one colour per site/advert
MUTED = "#9c9c9c"
STATUS_LABEL = {"active": "For sale", "missing": "Not in search", "delisted": "Probably sold", "pending": "Not seen yet"}

st.set_page_config(page_title="Car price tracker", page_icon="🚗", layout="wide")


# ------------------------------------------------------------------ data

def settings() -> tuple[Path, list, dict, list]:
    """The database to show, the tracked cars (from tracker.toml's [[cars]], or the built-in ones), [deals] and the
    MOT groups ([[mot_groups]])."""
    p = argparse.ArgumentParser()
    p.add_argument("--db")
    p.add_argument("--config", default="tracker.toml")
    args, _ = p.parse_known_args(sys.argv[1:])
    cfg = None
    if Path(args.config).exists():
        from tracker import config

        cfg = config.load(args.config)
    db = Path(args.db) if args.db else cfg.database if cfg else Path("data/cars.db")
    return (db, (cfg.cars if cfg else list(carmod.DEFAULT_CARS)), (cfg.deals if cfg else {}),
            (cfg.mot_groups if cfg else list(mot.DEFAULT_GROUPS)))


DB, CARS, CFG_DEALS, MOT_GROUPS = settings()
ALL_CARS = "All cars"


def conn():
    return tdb.connect(DB)


def q(sql: str, params: tuple = ()) -> pd.DataFrame:
    return _q(str(DB), sql, params)


@st.cache_data(ttl=60)
def _q(db: str, sql: str, params: tuple) -> pd.DataFrame:
    # The database path is part of the cache key, so switching databases never shows another one's rows.
    with tdb.connect(Path(db)) as c:
        return pd.read_sql_query(sql, c, params=params)


def refresh():
    _q.clear()


def ts(col: pd.Series) -> pd.Series:
    return pd.to_datetime(col, utc=True, format="ISO8601")


def now() -> pd.Timestamp:
    return pd.Timestamp(datetime.now(timezone.utc))


def money(v) -> str:
    return "–" if v is None or pd.isna(v) else f"£{int(v):,}"


LISTINGS_SQL = f"""
SELECT l.*, (w.vehicle_id IS NOT NULL) AS watched, w.target_price, w.note, {tdb.reference_only('l')} AS reference_only,
       (SELECT COUNT(*) FROM observations o WHERE o.listing_id = l.id) - 1 AS price_changes
FROM listings l LEFT JOIN watchlist w ON w.vehicle_id = l.vehicle_id
"""


def search_cars() -> dict[str, str]:
    """Search name -> the car named in its config (`car = ...`), for searches that name one."""
    return deals.search_cars(q("SELECT name, config FROM searches"), CARS)


def car_of(df: pd.DataFrame) -> pd.Series:
    """Which tracked car each advert is: its search's car if the search names one, otherwise read from its title."""
    links = q("SELECT ls.listing_id, s.name FROM listing_searches ls JOIN searches s ON s.id = ls.search_id")
    return deals.assign_cars(df, q("SELECT name, config FROM searches"), links, CARS)


def chosen_car() -> str:
    return st.session_state.get("car", ALL_CARS)


def listings(where: str = "", params: tuple = (), car: str | None = None) -> pd.DataFrame:
    """Adverts with their car, kept to the car picked in the sidebar (or `car`, if given)."""
    df = q(LISTINGS_SQL + where, params)
    if df.empty:
        df["car"] = pd.Series(dtype="object")
        return df
    df["car"] = car_of(df)
    df = deals.hide_reference(df)  # cars collected only to train the price model
    if df.empty:
        return df
    car = car or chosen_car()
    if car != ALL_CARS:
        df = df[df["car"] == car].copy()
        if df.empty:
            return df
    df["first_seen_ts"] = ts(df["first_seen"])
    df["last_seen_ts"] = ts(df["last_seen"])
    end = df["last_seen_ts"].where(df["status"] != "active", now())
    df["days_listed"] = (end - df["first_seen_ts"]).dt.days
    df["change"] = df["last_price"] - df["first_price"]
    df["name"] = df["year"].fillna(0).astype(int).astype(str).replace("0", "") + " " + df["title"].fillna("Unknown car")
    df["name"] = df["name"].str.strip()
    return df


def history(vehicle_id: int) -> pd.DataFrame:
    df = q(
        "SELECT o.seen_at, o.price_gbp, o.mileage, l.id AS listing_id, l.site, l.site_listing_id, l.last_seen, l.status "
        "FROM observations o JOIN listings l ON l.id = o.listing_id WHERE l.vehicle_id = ? ORDER BY o.seen_at",
        (vehicle_id,),
    )
    if not df.empty:
        df["seen_at"] = ts(df["seen_at"])
    return df


def price_figure(hist: pd.DataFrame, height=340, compact=False, target=None) -> go.Figure:
    """Asking price as a step line: it holds until the next change, then ends where the advert was last seen."""
    fig = go.Figure()
    for i, (lid, g) in enumerate(hist.groupby("listing_id", sort=False)):
        g = g.dropna(subset=["price_gbp"])
        if g.empty:
            continue
        end = now() if g["status"].iloc[0] == "active" else ts(pd.Series([g["last_seen"].iloc[0]])).iloc[0]
        x = list(g["seen_at"]) + [max(end, g["seen_at"].iloc[-1])]
        y = list(g["price_gbp"]) + [g["price_gbp"].iloc[-1]]
        name = f"{charts.site_name(g['site'].iloc[0])} advert {g['site_listing_id'].iloc[0][-6:]}"
        color = SERIES[min(i, len(SERIES) - 1)]
        fig.add_trace(go.Scatter(
            x=x, y=y, mode="lines" if compact else "lines+markers", line=dict(shape="hv", width=2, color=color),
            marker=dict(size=8, color=color, line=dict(width=2, color="white")), name=name,
            hovertemplate="%{x|%d %b %Y}<br><b>£%{y:,.0f}</b><extra>" + name + "</extra>",
        ))
    if target and not compact:
        fig.add_hline(y=target, line=dict(color=MUTED, dash="dot", width=1),
                      annotation_text=f"Target {money(target)}", annotation_position="bottom right")
    fig.update_layout(
        height=height, margin=dict(l=8, r=8, t=8, b=8), showlegend=len(fig.data) > 1 and not compact,
        legend=dict(orientation="h", y=1.08, x=0), hovermode="x unified" if not compact else "closest",
        yaxis=dict(tickprefix="£", tickformat=",", gridcolor="rgba(128,128,128,0.15)", visible=not compact),
        xaxis=dict(showgrid=False, visible=not compact), plot_bgcolor="rgba(0,0,0,0)",
    )
    return fig


# ------------------------------------------------------------------ pages

def page_watchlist():
    st.header("Watchlist")
    df = listings("WHERE w.vehicle_id IS NOT NULL ORDER BY l.status = 'active' DESC, l.last_seen DESC")
    if df.empty:
        total = int(q("SELECT COUNT(*) AS n FROM listings WHERE status = 'active'")["n"].iloc[0])
        st.info("Nothing watched yet. "
                + (f"There are {total} cars for sale in your searches: see the **Market** page. " if total else "")
                + "Open a car on the **Car detail** or **Market** page and click **Watch**, "
                "or add `[[watchlist]]` entries to tracker.toml.")
        return
    cols = st.columns(3)
    for i, (_, r) in enumerate(df.iterrows()):
        with cols[i % 3].container(border=True):
            st.markdown(f"**{r['name']}**  \n{r['subtitle'] or ''}")
            delta = None if pd.isna(r["change"]) or r["change"] == 0 else f"{'-' if r['change'] < 0 else '+'}{money(abs(r['change']))}"
            st.metric("Asking price", money(r["last_price"]), delta, delta_color="inverse")
            hist = history(int(r["vehicle_id"]))
            if not hist.empty:
                st.plotly_chart(price_figure(hist, height=90, compact=True), width="stretch",
                                config={"displayModeBar": False}, key=f"spark{r['id']}")
            st.caption(f"{STATUS_LABEL.get(r['status'], r['status'])} · {r['days_listed']} days listed · "
                       f"{max(0, r['price_changes'])} price change(s)"
                       + (f" · target {money(r['target_price'])}" if r["target_price"] else ""))
            st.button("Open", key=f"open{r['id']}", on_click=open_car, args=(int(r["vehicle_id"]), "Watchlist"))


def open_car(vehicle_id: int, source: str):
    """Button callback: callbacks run before the page picker is drawn, so they may change the page."""
    st.session_state.update(page="Car detail", source=source, car_vehicle=vehicle_id)


def car_list(source: str) -> pd.DataFrame:
    if source == "Watchlist":
        return listings("WHERE w.vehicle_id IS NOT NULL ORDER BY l.last_seen DESC")
    if source == "All for sale":
        return listings("WHERE l.status = 'active' ORDER BY l.last_price")
    if source == "Probably sold":
        return listings("WHERE l.status = 'delisted' ORDER BY l.status_changed_at DESC")
    return listings(
        "WHERE l.id IN (SELECT ls.listing_id FROM listing_searches ls JOIN searches s ON s.id = ls.search_id WHERE s.name = ?) "
        "AND l.status = 'active' ORDER BY l.last_price", (source,))


SEARCHES_SQL = """
SELECT s.name, s.site, COUNT(l.id) AS cars, COALESCE(SUM(l.status = 'active'), 0) AS for_sale
FROM searches s
LEFT JOIN listing_searches ls ON ls.search_id = s.id
LEFT JOIN listings l ON l.id = ls.listing_id
GROUP BY s.id ORDER BY cars DESC, s.name
"""


def search_options() -> tuple[list[str], dict[str, str]]:
    """Saved searches for the car picked in the sidebar, with cars first, and a label for each like
    'pistonheads-db9-coupe (12 for sale)'. A search that mixes cars (Autotrader alert emails) is listed under each,
    counting only that car's adverts."""
    df = q(SEARCHES_SQL)
    car = chosen_car()
    if car != ALL_CARS and not df.empty:
        named = search_cars()
        links = q("SELECT ls.listing_id, s.name FROM listing_searches ls JOIN searches s ON s.id = ls.search_id")
        mine = listings(car=car)
        active = set(mine.loc[mine["status"] == "active", "id"].astype(int))
        ids = set(mine["id"].astype(int))
        counts = {n: (0, 0) for n in df["name"]}
        for lid, name in zip(links["listing_id"], links["name"]):
            if int(lid) in ids:
                c, f = counts[name]
                counts[name] = (c + 1, f + (int(lid) in active))
        df["cars"] = df["name"].map(lambda n: counts[n][0])
        df["for_sale"] = df["name"].map(lambda n: counts[n][1])
        # keep searches with this car's adverts, and empty searches that name this car (or no car)
        df = df[(df["cars"] > 0) | (df["name"].map(named.get).fillna(car) == car) & (df["cars"] == 0)
                & ~df["name"].isin([n for n in named if named[n] != car])]
        df = df.sort_values(["cars", "name"], ascending=[False, True])
    labels = {}
    for _, r in df.iterrows():
        n = int(r["for_sale"] or 0)
        labels[r["name"]] = f"{r['name']} ({n} for sale)" if r["cars"] else f"{r['name']} (no cars yet)"
    return df["name"].tolist(), labels


def page_car():
    searches, _ = search_options()
    sources = ["Watchlist", "All for sale", "Probably sold"] + searches
    top = st.columns([2, 4, 1, 1])
    source = top[0].selectbox("Cars from", sources, index=sources.index(st.session_state.get("source", "Watchlist"))
                              if st.session_state.get("source", "Watchlist") in sources else 0)
    st.session_state["source"] = source
    cars = car_list(source).drop_duplicates("vehicle_id")
    if cars.empty:
        st.info("No cars here yet.")
        return
    ids = cars["vehicle_id"].astype(int).tolist()
    current = st.session_state.get("car_vehicle")
    idx = ids.index(current) if current in ids else 0
    labels = [f"{r['name']} · {money(r['last_price'])} · {r['seller_location'] or ''}" for _, r in cars.iterrows()]
    if top[2].button("◀ Previous", width="stretch"):
        idx = (idx - 1) % len(ids)
    if top[3].button("Next ▶", width="stretch"):
        idx = (idx + 1) % len(ids)
    idx = top[1].selectbox(f"Car ({len(ids)})", range(len(ids)), index=idx, format_func=lambda i: labels[i])
    st.session_state["car_vehicle"] = ids[idx]
    r = cars.iloc[idx]

    st.subheader(r["name"])
    st.caption(" · ".join(x for x in [r["subtitle"], r["seller_type"], r["seller_location"]] if isinstance(x, str)))
    m = st.columns(5)
    m[0].metric("Asking price", money(r["last_price"]))
    m[1].metric("First seen at", money(r["first_price"]))
    m[2].metric("Change", "–" if pd.isna(r["change"]) else f"{'−' if r['change'] < 0 else '+'}{money(abs(r['change']))}")
    m[3].metric("Days listed", int(r["days_listed"]) if not pd.isna(r["days_listed"]) else "–")
    m[4].metric("Status", STATUS_LABEL.get(r["status"], r["status"]))

    hist = history(int(r["vehicle_id"]))
    if hist.empty:
        st.info("No prices recorded yet. It'll be checked on the next run.")
    else:
        st.plotly_chart(price_figure(hist, target=r["target_price"]), width="stretch")
        with st.expander("Price history table"):
            t = hist[["seen_at", "site", "price_gbp", "mileage"]].copy()
            t["seen_at"] = t["seen_at"].dt.strftime("%d %b %Y")
            st.dataframe(t.rename(columns={"seen_at": "Date", "site": "Site", "price_gbp": "Price (£)", "mileage": "Mileage"}),
                         hide_index=True, width="stretch")

    left, right = st.columns([3, 2])
    with left:
        facts = {
            "Mileage": f"{int(r['last_mileage']):,}" if not pd.isna(r["last_mileage"]) else "–",
            "Miles for its age": mot.mileage_note(
                None if pd.isna(p := mileage_percentiles(cars.iloc[[idx]][["car", "year", "fuel", "last_mileage"]]).iloc[0])
                else p) or None,
            "Fuel": r["fuel"], "Full service history": r["full_service_history"],
            "Write-off": r["write_off_category"], "Previous owners": r["previous_owners"],
            "Distance": f"{r['distance_miles']:.0f} miles" if not pd.isna(r["distance_miles"]) else None,
            "First seen": r["first_seen_ts"].strftime("%d %b %Y") if not pd.isna(r["first_seen_ts"]) else None,
            "Last seen": r["last_seen_ts"].strftime("%d %b %Y") if not pd.isna(r["last_seen_ts"]) else None,
        }
        st.dataframe(pd.DataFrame({"Detail": list(facts), "Value": [
            str(v) if v is not None and not (isinstance(v, float) and pd.isna(v)) else "–" for v in facts.values()]}),
            hide_index=True, width="stretch")
        if r["url"]:
            st.link_button("Open the advert", r["url"])
        mot_history_block(int(r["vehicle_id"]))
    with right:
        with st.container(border=True):
            vid = int(r["vehicle_id"])
            if r["watched"]:
                st.markdown("**On your watchlist**")
                target = st.number_input("Target price (£)", min_value=0, step=500,
                                         value=int(r["target_price"]) if not pd.isna(r["target_price"]) else 0, key=f"t{vid}")
                note = st.text_input("Note", value=r["note"] or "", key=f"n{vid}")
                c1, c2 = st.columns(2)
                if c1.button("Save", key=f"s{vid}"):
                    with conn() as c:
                        c.execute("UPDATE watchlist SET target_price = ?, note = ? WHERE vehicle_id = ?", (target or None, note or None, vid))
                    refresh()
                    st.rerun()
                if c2.button("Stop watching", key=f"u{vid}"):
                    with conn() as c:
                        tdb.unwatch(c, vid)
                    refresh()
                    st.rerun()
            else:
                st.markdown("Not watched. Watched cars get price-drop alerts and are re-checked even if a search stops showing them.")
                if st.button("Watch this car", type="primary", key=f"w{vid}"):
                    with conn() as c:
                        tdb.watch(c, vid)
                    refresh()
                    st.rerun()


def market_history(df: pd.DataFrame, obs: pd.DataFrame) -> pd.DataFrame:
    """Median asking price and number for sale per day, rebuilt from each advert's price history."""
    if df.empty or obs.empty:
        return pd.DataFrame()
    start, end = df["first_seen_ts"].min().normalize(), now().normalize()
    days = pd.date_range(start, end, freq="D", tz="UTC")
    rows = []
    obs = obs.sort_values("seen_at")
    for day in days:
        cutoff = day + pd.Timedelta(days=1)
        alive = df[(df["first_seen_ts"] < cutoff) & ((df["status"] == "active") | (df["last_seen_ts"] >= day))]
        if alive.empty:
            continue
        o = obs[(obs["listing_id"].isin(alive["id"])) & (obs["seen_at"] < cutoff)].groupby("listing_id")["price_gbp"].last()
        if not o.empty:
            rows.append({"day": day, "median": o.median(), "count": len(o)})
    return pd.DataFrame(rows)


EVERY_SEARCH = "__every__"


def page_market():
    searches, labels = search_options()
    everything = listings()
    car = chosen_car()
    if everything.empty and not searches:
        st.info("No saved searches have run yet. Add one to tracker.toml and run `python -m tracker run`.")
        return
    # The first choice is every advert of the picked car, whatever found it: any search, alert emails or the
    # browser extension. Then each saved search on its own.
    n_all = int((everything["status"] == "active").sum()) if not everything.empty else 0
    labels = {**labels, EVERY_SEARCH: f"All {'cars' if car == ALL_CARS else car} adverts ({n_all} for sale)"}
    name = st.selectbox("Search", [EVERY_SEARCH] + searches, format_func=lambda n: labels.get(n, n), key=f"market_search_{car}")  # one per car, so the label follows the Car picker
    st.header("Market: " + ("all " + ("cars" if car == ALL_CARS else car) if name == EVERY_SEARCH else name))
    if name == EVERY_SEARCH:
        df = everything
    else:
        df = listings("WHERE l.id IN (SELECT ls.listing_id FROM listing_searches ls JOIN searches s ON s.id = ls.search_id WHERE s.name = ?)", (name,))
    if df.empty:
        st.info("No cars recorded for this search yet.")
        return
    active = df[df["status"] == "active"]
    m = st.columns(4)
    m[0].metric("For sale now", len(active))
    m[1].metric("Median asking price", money(active["last_price"].median() if not active.empty else None))
    m[2].metric("Median days listed", int(active["days_listed"].median()) if not active.empty else "–")
    m[3].metric("Probably sold", int((df["status"] == "delisted").sum()))

    obs = observations_for(df["id"].astype(int).tolist())
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Price against mileage, cars for sale now**")
        if not active.empty:
            fig = go.Figure()
            for watched, color, label in ((0, SERIES[0], "Other cars"), (1, SERIES[1], "Watched")):
                part = active[active["watched"] == watched]
                if part.empty:
                    continue
                fig.add_trace(go.Scatter(
                    x=part["last_mileage"], y=part["last_price"], mode="markers", name=label,
                    marker=dict(size=10, color=color, line=dict(width=2, color="white")),
                    text=part["name"] + " · " + part["seller_location"].fillna(""),
                    hovertemplate="%{text}<br>%{x:,} miles<br><b>£%{y:,.0f}</b><extra></extra>",
                ))
            fig.update_layout(height=340, margin=dict(l=8, r=8, t=8, b=8), legend=dict(orientation="h", y=1.08),
                              xaxis=dict(title="Mileage", tickformat=",", gridcolor="rgba(128,128,128,0.15)"),
                              yaxis=dict(tickprefix="£", tickformat=",", gridcolor="rgba(128,128,128,0.15)"),
                              plot_bgcolor="rgba(0,0,0,0)")
            st.plotly_chart(fig, width="stretch")
    with c2:
        st.markdown("**Median asking price over time**")
        mh = market_history(df, obs)
        if not mh.empty:
            fig = go.Figure(go.Scatter(
                x=mh["day"], y=mh["median"], mode="lines", line=dict(width=2, color=SERIES[0]), customdata=mh["count"],
                hovertemplate="%{x|%d %b %Y}<br><b>£%{y:,.0f}</b> median<br>%{customdata} for sale<extra></extra>",
            ))
            fig.update_layout(height=340, margin=dict(l=8, r=8, t=8, b=8), hovermode="x",
                              yaxis=dict(tickprefix="£", tickformat=",", gridcolor="rgba(128,128,128,0.15)"),
                              xaxis=dict(showgrid=False), plot_bgcolor="rgba(0,0,0,0)")
            st.plotly_chart(fig, width="stretch")

    st.markdown("**Cars**")
    show_sold = st.toggle("Include cars that have gone", value=False)
    table = df if show_sold else active
    scored = deal_scores(everything)
    view = table[["id", "name", "site", "subtitle", "last_price", "change", "last_mileage", "days_listed", "seller_type",
                  "seller_location", "status", "watched", "url"]].merge(
        scored[["id", "score_gbp", "score_pct", "fair", "flags"]], on="id", how="left").drop(columns="id")
    view["site"] = view["site"].map(charts.site_name)
    view["status"] = view["status"].map(STATUS_LABEL).fillna(view["status"])
    view["watched"] = view["watched"].astype(bool)
    view["miles_pct"] = mileage_percentiles(table[["car", "year", "fuel", "last_mileage"]]).to_numpy()
    st.caption("**Deal score** is how many pounds under a fair price a car is: the expected price for its year, version "
               "and mileage (from the other cars for sale), adjusted for service history and owners once enough cars "
               "show them, plus a little negotiation room for cars listed a long time or cut twice, minus known costs "
               "such as London's ULEZ charge for old diesels. Blank when there are too few comparable cars.")
    st.dataframe(
        view.sort_values(["score_gbp", "last_price"], ascending=[False, True], na_position="last"), hide_index=True,
        width="stretch",
        column_order=["name", "score_gbp", "score_pct", "last_price", "fair", "flags", "site", "subtitle", "change",
                      "last_mileage", "miles_pct", "days_listed", "seller_type", "seller_location", "status", "watched", "url"],
        column_config={
            "score_gbp": st.column_config.NumberColumn("Deal score (£)", format="localized",
                                                       help="Pounds under a fair price; higher is better"),
            "score_pct": st.column_config.NumberColumn("Under fair price", format="%.0f%%"),
            "fair": st.column_config.NumberColumn("Fair price (£)", format="localized"),
            "flags": "Notes",
            "name": "Car", "subtitle": "Variant", "last_price": st.column_config.NumberColumn("Price (£)", format="localized"),
            "change": st.column_config.NumberColumn("Change since first seen (£)", format="localized"),
            "last_mileage": st.column_config.NumberColumn("Mileage", format="localized"), "days_listed": "Days listed",
            "miles_pct": st.column_config.ProgressColumn(
                "Miles for age", min_value=0, max_value=100, format="%.0f",
                help="Where the mileage sits among cars of the same age at their MOT (0 lowest, 100 highest). "
                     "Under 10 is low for its age, over 90 high. Needs `python -m tracker mot`."),
            "site": "Site", "seller_type": "Seller", "seller_location": "Town", "status": "Status", "watched": "Watched",
            "url": st.column_config.LinkColumn("Advert", display_text="Open"),
        },
    )


def deal_scores(df: pd.DataFrame) -> pd.DataFrame:
    """Deal scores for the adverts in `df` (every search's cars of the picked car, so the model sees them all)."""
    if df.empty:
        return pd.DataFrame(columns=deals.SCORE_COLUMNS)
    events = q("SELECT kind, listing_id, vehicle_id, old_price, new_price, created_at FROM events "
               "WHERE kind IN ('price_drop', 'relisted', 'back')")
    return deals.score(charts.prepare(df, CARS), events, CFG_DEALS)


def page_changes():
    st.header("Changes")
    kinds = {"good_deal": "Good deals", "price_drop": "Price drops", "price_rise": "Price rises", "target_hit": "Target hit", "new_listing": "New listings",
             "missing": "Left a search", "delisted": "Probably sold", "relisted": "Relisted", "back": "Back on sale"}
    c1, c2, c3 = st.columns([3, 1, 1])
    chosen = c1.multiselect("Show", list(kinds), default=list(kinds), format_func=kinds.get)
    days = c2.selectbox("Last", [7, 30, 90, 365], index=1, format_func=lambda d: f"{d} days")
    watched_only = c3.toggle("Watched cars only")
    # Changes to cars that only reference searches found (wider-market data for the price model) are left out.
    df = q("SELECT e.created_at, e.kind, e.message, e.vehicle_id, (w.vehicle_id IS NOT NULL) AS watched FROM events e "
           "LEFT JOIN watchlist w ON w.vehicle_id = e.vehicle_id LEFT JOIN listings l ON l.id = e.listing_id "
           f"WHERE l.id IS NULL OR e.kind = 'good_deal' OR NOT {tdb.reference_only('l')} ORDER BY e.id DESC LIMIT 2000")
    if df.empty:
        st.info("No changes recorded yet.")
        return
    df["when"] = ts(df["created_at"])
    df = df[(df["kind"].isin(chosen)) & (df["when"] >= now() - pd.Timedelta(days=days))]
    if watched_only:
        df = df[df["watched"] == 1]
    df["When"] = df["when"].dt.strftime("%d %b %Y %H:%M")
    df["What"] = df["kind"].map(kinds)
    st.dataframe(df[["When", "What", "message"]].rename(columns={"message": "Details"}), hide_index=True, width="stretch")


def page_runs():
    st.header("Runs")
    df = q("SELECT started_at, site, search_name, listings_seen, new_listings, page_loads, complete, exit_code, error "
           "FROM runs ORDER BY id DESC LIMIT 200")
    if df.empty:
        st.info("No runs yet. Run `python -m tracker run`.")
        return
    bad = df[(df["exit_code"].fillna(0) != 0)]
    if not bad.empty and bad.index[0] == df.index[0]:
        st.error(f"The last run stopped: {bad.iloc[0]['error']}")
    df["started_at"] = ts(df["started_at"]).dt.strftime("%d %b %Y %H:%M")
    df["complete"] = df["complete"].astype(bool)
    st.dataframe(df.rename(columns={
        "started_at": "Started", "site": "Site", "search_name": "Search", "listings_seen": "Cars seen", "new_listings": "New",
        "page_loads": "Page loads", "complete": "All pages read", "exit_code": "Exit code", "error": "Error"}),
        hide_index=True, width="stretch")
    st.caption("Exit codes: 0 fine, 1 errors, 2 blocked, 3 page layout changed, 4 site terms not marked allowed.")


def search_members(name: str) -> set[int]:
    df = q("SELECT ls.listing_id FROM listing_searches ls JOIN searches s ON s.id = ls.search_id WHERE s.name = ?", (name,))
    return set(df["listing_id"].astype(int))


def observations_for(ids: list[int]) -> pd.DataFrame:
    marks = ",".join("?" * len(ids))
    df = q(f"SELECT listing_id, seen_at, price_gbp FROM observations WHERE listing_id IN ({marks}) ORDER BY seen_at", tuple(ids))
    if not df.empty:
        df["seen_at"] = ts(df["seen_at"])
    return df


def chart_filters(cars: pd.DataFrame) -> charts.Filters:
    searches, labels = search_options()
    row = st.columns([2, 2, 2.6, 2, 1.5], vertical_alignment="bottom")
    search = row[0].selectbox("Search", [None] + searches,
                              format_func=lambda n: "All searches" if n is None else labels.get(n, n), key="ch_search")
    text = row[1].text_input("Model or variant", placeholder="e.g. Volante, Touring, Manual", key="ch_text")
    sites = row[2].multiselect("Sites", sorted(cars["site"].unique()), format_func=charts.site_name,
                               placeholder="All sites", key="ch_sites")
    years = cars["year"].dropna().astype(int)
    span = None
    if years.nunique() > 1:
        span = row[3].slider("Model years", int(years.min()), int(years.max()), (int(years.min()), int(years.max())),
                             key="ch_years")
    gone = row[4].selectbox("Cars", ["For sale", "With gone"], key="ch_gone",
                            help="'With gone' also charts cars that have left the sites, at their last asking price.") == "With gone"
    return charts.Filters(search=search, text=text, sites=sites, include_gone=gone, years=span)


def picked_car(event, cars: pd.DataFrame, key: str):
    """Shows the advert a click on a chart point picked, with links to the advert and to Car detail."""
    points = (event or {}).get("selection", {}).get("points", []) if event else []
    ids = [charts.point_id(p) for p in points]
    ids = [i for i in ids if i is not None]
    if not ids:
        return
    match = cars[cars["id"] == int(ids[0])]
    if match.empty:
        return
    r = match.iloc[0]
    with st.container(border=True):
        st.markdown(f"**{r['name']}** · {money(r['last_price'])}  \n{r['hover'].split('<br>', 1)[1].replace('<br>', ' · ')}")
        b, c = st.columns(2)
        if r["url"]:
            b.link_button("Open the advert", r["url"], width="stretch")
        c.button("Car detail", key=f"pick_{key}", width="stretch", on_click=open_car,
                 args=(int(r["vehicle_id"]), "All for sale" if r["status"] == "active" else "Probably sold"))


def date_controls(cars: pd.DataFrame, key: str) -> list:
    """A date (default today) and, optionally, a second date to compare it with."""
    first = cars["first_seen_ts"].min().date() if not cars.empty else now().date()
    today = now().date()
    a, b, c = st.columns([2, 1.4, 2], vertical_alignment="bottom")
    day = a.date_input("On", value=today, min_value=first, max_value=today, key=f"{key}_day", format="DD/MM/YYYY")
    compare = b.toggle("Compare", key=f"{key}_compare", help="Overlay a second date to see how prices have moved.")
    other = None
    if compare:
        default = max(first, today - pd.Timedelta(days=30))
        other = c.date_input("With", value=default, min_value=first, max_value=today, key=f"{key}_other", format="DD/MM/YYYY")
    return [pd.Timestamp(day)] + ([pd.Timestamp(other)] if other else [])


def draw_chart(chart: charts.Chart, data: charts.ChartData):
    with st.container(border=True):
        st.markdown(f"**{chart.title}**")
        if chart.controls == "dates":
            data.options["dates"] = date_controls(data.history, chart.key)
        fig = chart.build(data)
        if fig is None:
            st.caption((chart.empty(data) if chart.empty else None) or "Not enough cars with this information yet.")
            return
        event = st.plotly_chart(fig, width="stretch", key=f"chart_{chart.key}", config={"displayModeBar": False},
                                on_select="rerun" if chart.clickable else "ignore", selection_mode="points")
        note = chart.note(data) if chart.note else None
        st.caption(" ".join(x for x in [note, chart.caption] if x))
        if chart.clickable:
            picked_car(event, data.cars, chart.key)


def page_charts():
    st.header(f"Charts: {chosen_car()}")
    every = listings()
    if every.empty:
        st.info("No cars recorded yet. Run `python -m tracker run`, or try the demo database.")
        return
    every = charts.prepare(every, CARS)
    f = chart_filters(every)
    cars = charts.apply_filters(every, f, search_members(f.search) if f.search else None)
    if cars.empty:
        st.info("No cars match these filters.")
        return

    t = charts.market_totals(cars)
    m = st.columns(5)
    m[0].metric("Cars for sale", t["cars_for_sale"], help="A car advertised on two sites counts once.")
    m[1].metric("Adverts", t["adverts"])
    m[2].metric("Median asking price", money(t["median_price"]))
    m[3].metric("Sites", t["sites"])
    m[4].metric("On more than one site", t["on_several_sites"])
    st.caption("Hover a dot for the car; click it to open the advert or its Car detail page.")

    history = charts.apply_filters(every, replace(f, include_gone=True), search_members(f.search) if f.search else None)
    data = charts.ChartData(cars, observations_for, history=history)
    for row in charts.rows(charts.CHARTS):
        for col, chart in zip(st.columns(len(row)), row):
            with col:
                draw_chart(chart, data)

    with st.expander(f"The {len(cars)} adverts in these charts"):
        view = cars[["name", "subtitle", "body", "price", "mileage", "seller", "site_label", "seller_location", "status", "url"]].copy()
        view["status"] = view["status"].map(STATUS_LABEL).fillna(view["status"])
        st.dataframe(view.sort_values("price"), hide_index=True, width="stretch", column_config={
            "name": "Car", "subtitle": "Variant", "body": "Version", "price": st.column_config.NumberColumn("Price (£)", format="localized"),
            "mileage": st.column_config.NumberColumn("Mileage", format="localized"), "seller": "Seller", "site_label": "Site",
            "seller_location": "Town", "status": "Status", "url": st.column_config.LinkColumn("Advert", display_text="Open"),
        })


@st.cache_data(ttl=600)
def _mot_summary(db: str, _stamp: str) -> mot.Summary:
    with tdb.connect(Path(db)) as c:
        return mot.summary(c)


@st.cache_data(ttl=600)
def _mot_extras(db: str, _stamp: str):
    with tdb.connect(Path(db)) as c:
        t = mot.tests(c)
        return mot.mileage_by_age(t), mot.survival(t)


def mot_stamp() -> str | None:
    if q("SELECT name FROM sqlite_master WHERE name = 'mot_files'").empty:
        return None
    return q("SELECT MAX(read_at) AS t FROM mot_files")["t"].iloc[0]


def mileage_percentiles(df: pd.DataFrame) -> pd.Series:
    """Where each advert's mileage sits among MOT'd cars of its age (0-100), or NaN without MOT data."""
    stamp = mot_stamp()
    if not stamp or df.empty:
        return pd.Series(float("nan"), index=df.index)
    by_age, _ = _mot_extras(str(DB), str(stamp))
    return mot.advert_mileage_percentiles(df, mot.TypicalMileage(by_age), MOT_GROUPS)


def mot_history_block(vehicle_id: int):
    """The car's own MOT record (DVSA MOT History API), when its reg is known."""
    from tracker import mot_history as mh

    reg = q("SELECT reg FROM vehicles WHERE id = ?", (vehicle_id,))
    reg = reg["reg"].iloc[0] if not reg.empty else None
    if not reg:
        return
    with tdb.connect(DB) as c:
        rec = mh.cached(c, reg)
    with st.expander(f"MOT history ({reg})", expanded=rec is not None):
        if rec is None:
            if mh.credentials() is None:
                st.caption("Needs a free MOT History API key: see tracker/mot_history.py. Then "
                           f"`python -m tracker mot-history {reg}` or the button here.")
                return
            if not st.button("Check MOT history", key=f"moth_{vehicle_id}"):
                return
            try:
                with tdb.connect(DB) as c:
                    rec = mh.lookup(c, reg)
            except Exception as e:  # noqa: BLE001
                st.error(f"Lookup failed: {e}")
                return
            if rec is None:
                st.info("No MOT record for this reg.")
                return
        chk = mh.check(rec)
        for f in chk.flags:
            st.warning(f, icon="⚠️")
        if not chk.flags:
            st.success("No warning signs: the mileage only goes up and there are no long gaps.")
        if chk.miles_per_year:
            st.caption(f"About {chk.miles_per_year:,.0f} miles a year.")
        st.dataframe(pd.DataFrame([{"Date": t["date"], "Result": t["result"], "Miles": t["miles"],
                                    "Fails": "; ".join(t["fails"]), "Advisories": "; ".join(t["advisories"])}
                                   for t in reversed(chk.tests)]),
                     hide_index=True, width="stretch",
                     column_config={"Miles": st.column_config.NumberColumn(format="localized")})


def page_mot():
    car = chosen_car()
    st.header(f"MOT mileage: {car}")
    files = q("SELECT file, rows_read, rows_kept, read_at FROM mot_files ORDER BY file") if not q(
        "SELECT name FROM sqlite_master WHERE name = 'mot_files'").empty else pd.DataFrame()
    if files.empty:
        st.info("No MOT data yet. Run `python -m tracker mot` (it streams about 5 GB a year from DVSA and keeps only "
                "the tracked cars' tests, a few MB).")
        return
    s = _mot_summary(str(DB), str(files["read_at"].max()))
    groups = [g for g in MOT_GROUPS if car in (ALL_CARS, g.car, g.name)]
    if not groups:
        st.info(f"No MOT group for {car}. Add one with [[mot_groups]] in tracker.toml (see tracker/mot.py).")
        groups = MOT_GROUPS
    names = [g.name for g in groups]
    ov = s.overview[s.overview["group"].isin(names)].copy()
    if ov.empty:
        st.info("No MOT tests for this car yet. Run `python -m tracker mot` again after changing [[mot_groups]].")
        return

    months = files["file"].str.extract(r"(\d{6})")[0].dropna().sort_values()
    span = f"{months.iloc[0][:4]}-{months.iloc[0][4:]} to {months.iloc[-1][:4]}-{months.iloc[-1][4:]}" if len(months) else ""
    st.caption(f"Every MOT test in Great Britain {span}, from DVSA's anonymised MOT data "
               f"([source]({mot.SOURCE_PAGE}), Open Government Licence v3.0). These are the cars still on the road "
               "and being tested: cars scrapped earlier aren't in it, and young cars haven't had time to rack up miles.")

    if len(ov) == 1:
        r = ov.iloc[0]
        m = st.columns(5)
        m[0].metric("Cars tested", f"{int(r['cars']):,}", help=f"Median age {r['median_age']:.1f} years")
        m[1].metric("Median highest reading", f"{r['median']:,.0f}")
        m[2].metric("Passed an MOT over 100k", f"{r['passed_100k']:.0%}", help=f"{int(r['n_100k']):,} cars")
        m[3].metric("Over 150k", f"{r['passed_150k']:.1%}", help=f"{int(r['n_150k']):,} cars")
        m[4].metric("Over 200k", f"{r['passed_200k']:.1%}", help=f"{int(r['n_200k']):,} cars")

    view = ov[["group", "cars", "median_age", "median", "p90", "highest", "passed_100k", "passed_150k", "passed_200k",
               "fail_rate"]].sort_values("passed_150k", ascending=False)
    pct = lambda label, help_=None: st.column_config.NumberColumn(label, format="percent", help=help_)  # noqa: E731
    st.dataframe(view, hide_index=True, width="stretch", column_config={
        "group": "Car", "cars": st.column_config.NumberColumn("Cars tested", format="localized"),
        "median_age": st.column_config.NumberColumn("Median age (yrs)", format="%.1f"),
        "median": st.column_config.NumberColumn("Median miles", format="localized",
                                                help="Each car's highest odometer reading; the median of those"),
        "p90": st.column_config.NumberColumn("Top 10% reach", format="localized"),
        "highest": st.column_config.NumberColumn("Highest", format="localized"),
        "passed_100k": pct("Passed >100k", "Share of cars that passed an MOT with over 100,000 miles"),
        "passed_150k": pct("Passed >150k"), "passed_200k": pct("Passed >200k"),
        "fail_rate": pct("First-test fail rate", "Share of first tests (not retests) failed, including those fixed "
                                                 "and passed on the day (PRS)"),
    })

    left, right = st.columns(2)
    with left:
        st.subheader("How far they've gone")
        fig = go.Figure()
        hi = s.highest[s.highest["grp"].isin(ov["group"])]
        for i, name in enumerate(ov["group"]):
            h = hi[hi["grp"] == name]["highest"]
            fig.add_trace(go.Histogram(x=h, name=name, xbins=dict(start=0, end=mot.MAX_MILES, size=10_000),
                                       histnorm="percent", marker_color=SERIES[i % len(SERIES)],
                                       opacity=0.75 if len(ov) > 1 else 1,
                                       hovertemplate="%{x} miles: %{y:.1f}% of cars<extra>" + name + "</extra>"))
        top = float(hi["highest"].quantile(0.995)) if not hi.empty else 200_000
        fig.update_layout(barmode="overlay", height=360, margin=dict(l=10, r=10, t=10, b=10),
                          xaxis=dict(title="Highest odometer reading (miles)", range=[0, max(top, 200_000)]),
                          yaxis=dict(title="% of cars"), legend=dict(orientation="h", y=-0.2))
        for t in mot.THRESHOLDS:
            fig.add_vline(x=t, line=dict(color=MUTED, dash="dot", width=1))
        st.plotly_chart(fig, width="stretch")
    with right:
        st.subheader("First-test fail rate by mileage")
        b = s.bands[s.bands["grp"].isin(ov["group"])]
        fig = go.Figure()
        for i, name in enumerate(ov["group"]):
            g = b[(b["grp"] == name) & (b["tests"] >= 20)]
            fig.add_trace(go.Bar(x=g["band"].astype(str), y=g["fail_rate"], name=name, customdata=g["tests"],
                                 marker_color=SERIES[i % len(SERIES)],
                                 hovertemplate="%{x}: %{y:.0%} failed (%{customdata:,} tests)<extra>" + name + "</extra>"))
        fig.update_layout(barmode="group", height=360, margin=dict(l=10, r=10, t=10, b=10),
                          yaxis=dict(title="Failed first test", tickformat=".0%"),
                          xaxis=dict(categoryorder="array", categoryarray=mot.BAND_LABELS),
                          legend=dict(orientation="h", y=-0.2))
        st.plotly_chart(fig, width="stretch")
        st.caption("Bands with fewer than 20 tests are left out.")

    by_age, surv = _mot_extras(str(DB), str(files["read_at"].max()))
    pick = st.selectbox("Car for the details below", list(ov["group"]), key="mot_group") if len(ov) > 1 \
        else ov["group"].iloc[0]

    st.subheader(f"What fails: {pick}")
    with tdb.connect(DB) as c:
        fails = mot.failure_reasons(c, pick, "fail")
        advis = mot.failure_reasons(c, pick, "advisory", top=8)
    if fails.empty:
        st.info("No failure items yet. Run `python -m tracker mot` (it reads the failure items after the results).")
    else:
        cfg = {"reason": "Reason", "section": "Part of the test",
               "share": st.column_config.NumberColumn("Of all MOTs", format="percent",
                                                      help="Share of first tests (not retests) with this item"),
               "median_miles": st.column_config.NumberColumn("Typical miles", format="localized",
                                                             help="Median odometer reading when it was found"),
               "share_under_100k": st.column_config.NumberColumn("Under 100k", format="percent"),
               "share_over_100k": st.column_config.NumberColumn("Over 100k", format="percent"),
               "tests": st.column_config.NumberColumn("Tests", format="localized")}
        st.dataframe(fails, hide_index=True, width="stretch", column_config=cfg)
        st.markdown("**Commonest advisories** (things to look at when viewing a car)")
        st.dataframe(advis, hide_index=True, width="stretch", column_config=cfg)

    left, right = st.columns(2)
    with left:
        st.subheader("Miles for age")
        a = by_age[by_age["grp"] == pick]
        if a.empty:
            st.info("Too few cars to show.")
        else:
            fig = go.Figure()
            fig.add_trace(go.Scatter(x=a["age"], y=a["q90"], mode="lines", line=dict(width=0), showlegend=False,
                                     hoverinfo="skip"))
            fig.add_trace(go.Scatter(x=a["age"], y=a["q10"], mode="lines", line=dict(width=0), fill="tonexty",
                                     fillcolor="rgba(37,125,224,0.18)", name="Middle 80% of cars",
                                     hovertemplate="%{x} years: 10%% under %{y:,} miles<extra></extra>"))
            fig.add_trace(go.Scatter(x=a["age"], y=a["q50"], mode="lines+markers", line=dict(color=SERIES[0]),
                                     name="Median", customdata=a[["miles_per_year", "cars", "q90"]],
                                     hovertemplate="%{x} years: median %{y:,} miles, 10% over %{customdata[2]:,}"
                                                   "<br>about %{customdata[0]:,} a year (%{customdata[1]:,} cars)"
                                                   "<extra></extra>"))
            fig.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=10), xaxis=dict(title="Age (years)"),
                              yaxis=dict(title="Miles at latest MOT", tickformat=","),
                              legend=dict(orientation="h", y=-0.25))
            st.plotly_chart(fig, width="stretch")
            mid = a.iloc[(a["age"] - a["age"].median()).abs().argmin()]
            st.caption(f"Typically about {int(mid['miles_per_year']):,} miles a year. Adverts outside the shaded band "
                       "are flagged on the Market page.")
    with right:
        st.subheader("Still on the road")
        sv = surv[surv["grp"] == pick]
        if sv.empty:
            st.info("Needs two whole years of MOT data.")
        else:
            o = mot.survival_overall(sv).iloc[0]
            y = int(sv["year"].iloc[0])
            sv = sv[sv["tested"] >= 10]
            fig = go.Figure(go.Bar(x=sv["first_year"], y=sv["share_back"], marker_color=SERIES[1],
                                   customdata=sv[["tested", "back"]],
                                   hovertemplate="First used %{x}: %{y:.0%} back (%{customdata[1]:,} of "
                                                 "%{customdata[0]:,})<extra></extra>"))
            fig.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=10),
                              yaxis=dict(title=f"MOT'd in {y}, back in {y + 1}", tickformat=".0%", range=[0, 1]),
                              xaxis=dict(title="First used"))
            st.plotly_chart(fig, width="stretch")
            st.caption(f"Of {int(o['tested']):,} cars MOT'd in Jan–Oct {y}, {o['share_back']:.0%} came back for an MOT "
                       f"in {y + 1}. The rest were most likely scrapped, written off or laid up. Years with fewer than "
                       "10 cars are left out.")

    notes = [f"**{g.name}**: {g.note}" for g in groups if g.note and g.name in set(ov["group"])]
    with st.expander("Which DVSA records count as which car"):
        st.markdown("DVSA's model names are loose (most 335is are just '3 SERIES'), so cars are picked by make, model "
                    "name, fuel, engine size and first-use year. Change these with [[mot_groups]] in tracker.toml.")
        for n in notes:
            st.markdown(f"- {n}")
        st.dataframe(files, hide_index=True, column_config={
            "file": "Month read", "rows_read": st.column_config.NumberColumn("Tests read", format="localized"),
            "rows_kept": st.column_config.NumberColumn("Kept", format="localized"), "read_at": "Read at"})


# ------------------------------------------------------------------ layout

PAGES = {"Watchlist": page_watchlist, "Car detail": page_car, "Market": page_market, "Charts": page_charts,
         "MOT mileage": page_mot, "Changes": page_changes, "Runs": page_runs}

if "page" not in st.session_state and DB.exists():
    # Open on the watchlist once something is watched; until then the Market page is where the cars are.
    watched = not q("SELECT 1 FROM watchlist LIMIT 1").empty
    st.session_state["page"] = "Watchlist" if watched else "Market"

def car_options() -> list[str]:
    """The tracked cars with adverts, most adverts first, then any with none yet, then 'Other' and 'All cars'."""
    every = listings(car=ALL_CARS) if DB.exists() else pd.DataFrame(columns=["car"])
    counts = every["car"].value_counts()
    names = [c for c in counts.index if c != carmod.OTHER]
    names += [c.name for c in CARS if c.name not in names]
    if carmod.OTHER in counts.index:
        names.append(carmod.OTHER)
    return names + [ALL_CARS]


with st.sidebar:
    st.title("Car price tracker")
    options = car_options()
    if st.session_state.get("car") not in options:
        st.session_state["car"] = options[0]
    st.selectbox("Car", options, key="car",
                 help="Every page shows only this car. 'Other' is adverts that match none of the tracked cars.")
    page = st.radio("Page", list(PAGES), key="page", label_visibility="collapsed")
    st.divider()
    if st.button("Refresh data"):
        refresh()
        st.rerun()
    st.caption(f"Database: `{DB}`")

if not DB.exists():
    st.warning(f"No database at `{DB}` yet. Run `python -m tracker run`, or try the demo: "
               "`python -m tracker demo` then `streamlit run dashboard.py -- --db data/demo.db`.")
    st.stop()
if not q("SELECT 1 FROM searches WHERE name = ?", (DEMO_SEARCH,)).empty:
    st.info("Demo data: every car and price here is made up.", icon="ℹ️")

PAGES[page]()
