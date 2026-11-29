"""Car price tracker dashboard.

    streamlit run dashboard.py                      # uses the database named in tracker.toml
    streamlit run dashboard.py -- --db data/demo.db # any other database, e.g. the demo
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from tracker import db as tdb
from tracker.demo import DEMO_SEARCH

SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600"]  # fixed categorical order, one colour per site/advert
MUTED = "#9c9c9c"
STATUS_LABEL = {"active": "For sale", "missing": "Not in search", "delisted": "Probably sold", "pending": "Not seen yet"}

st.set_page_config(page_title="Car price tracker", page_icon="🚗", layout="wide")


# ------------------------------------------------------------------ data

def db_path() -> Path:
    p = argparse.ArgumentParser()
    p.add_argument("--db")
    p.add_argument("--config", default="tracker.toml")
    args, _ = p.parse_known_args(sys.argv[1:])
    if args.db:
        return Path(args.db)
    if Path(args.config).exists():
        from tracker import config

        return config.load(args.config).database
    return Path("data/cars.db")


DB = db_path()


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


LISTINGS_SQL = """
SELECT l.*, (w.vehicle_id IS NOT NULL) AS watched, w.target_price, w.note,
       (SELECT COUNT(*) FROM observations o WHERE o.listing_id = l.id) - 1 AS price_changes
FROM listings l LEFT JOIN watchlist w ON w.vehicle_id = l.vehicle_id
"""


def listings(where: str = "", params: tuple = ()) -> pd.DataFrame:
    df = q(LISTINGS_SQL + where, params)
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
        name = f"{g['site'].iloc[0].title()} advert {g['site_listing_id'].iloc[0][-6:]}"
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
            if st.button("Open", key=f"open{r['id']}"):
                st.session_state.update(page="Car detail", source="Watchlist", car_vehicle=int(r["vehicle_id"]))
                st.rerun()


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
    """Saved searches with cars first, and a label for each like 'pistonheads-db9-coupe (12 for sale)'."""
    df = q(SEARCHES_SQL)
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


def page_market():
    searches, labels = search_options()
    if not searches:
        st.info("No saved searches have run yet. Add one to tracker.toml and run `python -m tracker run`.")
        return
    name = st.selectbox("Search", searches, format_func=lambda n: labels.get(n, n))
    st.header(f"Market: {name}")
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

    obs = q("SELECT o.listing_id, o.seen_at, o.price_gbp FROM observations o WHERE o.listing_id IN "
            "(SELECT ls.listing_id FROM listing_searches ls JOIN searches s ON s.id = ls.search_id WHERE s.name = ?)", (name,))
    if not obs.empty:
        obs["seen_at"] = ts(obs["seen_at"])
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
    view = table[["name", "subtitle", "last_price", "change", "last_mileage", "days_listed", "seller_type",
                  "seller_location", "status", "watched", "url"]].copy()
    view["status"] = view["status"].map(STATUS_LABEL).fillna(view["status"])
    view["watched"] = view["watched"].astype(bool)
    st.dataframe(
        view.sort_values("last_price"), hide_index=True, width="stretch",
        column_config={
            "name": "Car", "subtitle": "Variant", "last_price": st.column_config.NumberColumn("Price (£)", format="localized"),
            "change": st.column_config.NumberColumn("Change since first seen (£)", format="localized"),
            "last_mileage": st.column_config.NumberColumn("Mileage", format="localized"), "days_listed": "Days listed",
            "seller_type": "Seller", "seller_location": "Town", "status": "Status", "watched": "Watched",
            "url": st.column_config.LinkColumn("Advert", display_text="Open"),
        },
    )


def page_changes():
    st.header("Changes")
    kinds = {"price_drop": "Price drops", "price_rise": "Price rises", "target_hit": "Target hit", "new_listing": "New listings",
             "missing": "Left a search", "delisted": "Probably sold", "relisted": "Relisted", "back": "Back on sale"}
    c1, c2, c3 = st.columns([3, 1, 1])
    chosen = c1.multiselect("Show", list(kinds), default=list(kinds), format_func=kinds.get)
    days = c2.selectbox("Last", [7, 30, 90, 365], index=1, format_func=lambda d: f"{d} days")
    watched_only = c3.toggle("Watched cars only")
    df = q("SELECT e.created_at, e.kind, e.message, e.vehicle_id, (w.vehicle_id IS NOT NULL) AS watched FROM events e "
           "LEFT JOIN watchlist w ON w.vehicle_id = e.vehicle_id ORDER BY e.id DESC LIMIT 2000")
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


# ------------------------------------------------------------------ layout

PAGES = {"Watchlist": page_watchlist, "Car detail": page_car, "Market": page_market, "Changes": page_changes, "Runs": page_runs}

if "page" not in st.session_state and DB.exists():
    # Open on the watchlist once something is watched; until then the Market page is where the cars are.
    watched = not q("SELECT 1 FROM watchlist LIMIT 1").empty
    st.session_state["page"] = "Watchlist" if watched else "Market"

with st.sidebar:
    st.title("Car price tracker")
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
