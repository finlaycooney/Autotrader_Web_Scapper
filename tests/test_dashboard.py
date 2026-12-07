"""Smoke test: every dashboard page renders against the demo database without errors."""
import sys
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tracker.demo import build  # noqa: E402


@pytest.fixture(scope="module")
def demo_db(tmp_path_factory):
    return build(tmp_path_factory.mktemp("demo") / "demo.db")


@pytest.mark.parametrize("page", ["Watchlist", "Car detail", "Market", "Charts", "MOT mileage", "Changes", "Runs"])
def test_page_renders(page, demo_db, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["dashboard.py", "--db", str(demo_db)])
    app = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60)
    app.session_state["page"] = page
    app.run()
    assert not app.exception, [e.value for e in app.exception]


def test_next_button_moves_to_another_car(demo_db, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["dashboard.py", "--db", str(demo_db)])
    app = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60)
    app.session_state["page"] = "Car detail"
    app.run()
    first = app.session_state["car_vehicle"]
    next(b for b in app.button if b.label == "Next ▶").click().run()
    assert not app.exception
    assert app.session_state["car_vehicle"] != first


def test_watch_button_adds_car(demo_db, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["dashboard.py", "--db", str(demo_db)])
    app = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60)
    app.session_state["page"] = "Car detail"
    app.session_state["source"] = "All for sale"
    app.run()
    watch = [b for b in app.button if b.label == "Watch this car"]
    if not watch:  # first car happens to be watched already; move on until one isn't
        for _ in range(20):
            next(b for b in app.button if b.label == "Next ▶").click().run()
            watch = [b for b in app.button if b.label == "Watch this car"]
            if watch:
                break
    vid = app.session_state["car_vehicle"]
    watch[0].click().run()
    assert not app.exception
    import sqlite3

    assert sqlite3.connect(demo_db).execute("SELECT 1 FROM watchlist WHERE vehicle_id = ?", (vid,)).fetchone()


def test_fresh_database_opens_on_market_with_the_search_that_has_cars(tmp_path, monkeypatch):
    """Fin's first real run: no watched cars, an empty Autotrader search sorted first, PistonHeads cars saved."""
    from tracker import config, db
    from tracker.fetcher import FakeFetcher
    from tracker.runner import Tracker, run_site

    fixture = (ROOT / "tests" / "fixtures" / "sites" / "pistonheads_results.html").read_text()
    cfg = config.from_dict({
        "database": str(tmp_path / "cars.db"),
        "sites": {"autotrader": {"terms": "allowed"}, "pistonheads": {"terms": "allowed"}},
        "searches": [{"name": "aston-martin-db9", "site": "autotrader", "make": "Aston Martin", "model": "DB9"},
                     {"name": "pistonheads-db9", "site": "pistonheads", "make": "Aston Martin", "model": "DB9"}],
        "alerts": {"channel": "none"},
    })
    conn = db.connect(cfg.database)
    db.sync_search(conn, cfg.searches[0])  # the Autotrader search exists but never found anything
    run_site(conn, cfg, "pistonheads", cfg.searches[1:],
             FakeFetcher({"https://www.pistonheads.com/buy/search?make-id=14": fixture}))
    conn.close()

    monkeypatch.setattr(sys, "argv", ["dashboard.py", "--db", str(cfg.database)])
    app = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60)
    app.run()
    assert not app.exception, [e.value for e in app.exception]
    assert app.session_state["page"] == "Market"
    assert app.main.selectbox[0].value == "__every__"
    assert app.main.selectbox[0].options[1].startswith("pistonheads-db9")
    assert any(m.value == "2" for m in app.metric if m.label == "For sale now")


def test_mot_page_with_data(tmp_path, monkeypatch):

    from tracker import db as tdb, mot

    path = build(tmp_path / "demo.db")
    with tdb.connect(path) as c:
        c.executescript(mot.SCHEMA)
        rows = [(i, "BMW 335i (F30)" if i % 2 else "Mazda RX-8", i, "2025-01-05", "NT", "P" if i % 3 else "F",
                 20_000 + 4_000 * i, "X", "PE", 2979, "2013-01-01", "2025/dft_test_result_extract_202501.csv")
                for i in range(1, 60)]
        c.executemany("INSERT INTO mot_tests VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        c.execute("INSERT INTO mot_files VALUES ('2025/dft_test_result_extract_202501.csv', 'x', 100, 59, '2026-12-07')")
    monkeypatch.setattr(sys, "argv", ["dashboard.py", "--db", str(path)])
    for car in ("BMW 335i (F30)", "All cars"):
        app = AppTest.from_file(str(ROOT / "dashboard.py"), default_timeout=60)
        app.session_state["page"] = "MOT mileage"
        app.session_state["car"] = car
        app.run()
        assert not app.exception, [e.value for e in app.exception]
        assert any("MOT mileage" in h.value for h in app.header)
