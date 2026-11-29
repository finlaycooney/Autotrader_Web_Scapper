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


@pytest.mark.parametrize("page", ["Watchlist", "Car detail", "Market", "Changes", "Runs"])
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
