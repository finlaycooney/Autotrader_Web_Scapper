"""Collection plumbing: scheduling (every_hours, quick checks), daily page budgets, run lock, parallel-safe writes,
and the raw page archive. No network: pages come from FakeFetcher."""
import argparse
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import tracker.__main__ as cli  # noqa: E402
from tracker import archive, config, db  # noqa: E402
from tracker.fetcher import FakeFetcher  # noqa: E402
from tracker.runner import Tracker, quick_due, quick_variant, run_site, search_due  # noqa: E402
from tracker.sites.autotrader import Autotrader  # noqa: E402
from test_tracker import SEARCH, card, results  # noqa: E402

BASE = "https://www.autotrader.co.uk"


def setup(tmp_path, searches=None, **extra):
    cfg = config.from_dict({"database": str(tmp_path / "cars.db"), "sites": {"autotrader": {"terms": "allowed"}},
                            "searches": searches or [SEARCH], "alerts": {"channel": "none"}, **extra})
    return cfg, db.connect(cfg.database)


def url(search, page=1):
    return Autotrader().search_url(search, page, BASE)


def args(**kw):
    return argparse.Namespace(**{"search": None, "site": None, "max_page_loads": None, "show_browser": False,
                                 "no_alerts": True, **kw})


def page_of(start, n=3):
    return [card(i, "Aston Martin DB9", 30000 + i * 100, 2008, 40000) for i in range(start, start + n)]


def test_every_hours_and_default_interval(tmp_path):
    cfg, conn = setup(tmp_path)
    hourly = {**SEARCH, "every_hours": 1}
    run_site(conn, cfg, "autotrader", [hourly], FakeFetcher({url(SEARCH): results(page_of(1))}))
    now = datetime.now(timezone.utc)
    assert not search_due(conn, hourly, now + timedelta(minutes=30))
    assert search_due(conn, hourly, now + timedelta(minutes=55))     # 10% slack: an hourly schedule still runs it
    assert not search_due(conn, SEARCH, now + timedelta(hours=5), default_hours=20)
    assert search_due(conn, SEARCH, now + timedelta(hours=5))        # no interval anywhere: every run


def test_quick_check_stops_at_a_page_with_no_new_cars_and_never_marks_missing(tmp_path):
    s = {**SEARCH, "quick_every_hours": 1, "every_hours": 24}
    cfg, conn = setup(tmp_path, [s])
    full = {url(s, 1): results(page_of(1), 1, 3), url(s, 2): results(page_of(4), 2, 3), url(s, 3): results(page_of(7), 3, 3)}
    run_site(conn, cfg, "autotrader", [s], FakeFetcher(full))
    later = datetime.now(timezone.utc) + timedelta(hours=2)
    assert not search_due(conn, s, later) and quick_due(conn, s, later)
    # A new car on page 1; page 2 is all known, so page 3 isn't read. Cars on page 3 aren't marked missing.
    fresh = dict(full)
    fresh[url(s, 1)] = results([card(99, "Aston Martin DB9", 31000, 2009, 30000)] + page_of(1, 2), 1, 3)
    fetcher = FakeFetcher(fresh)
    run_site(conn, cfg, "autotrader", [quick_variant(s)], fetcher)
    assert url(s, 3) not in fetcher.requested and len(fetcher.requested) == 2
    assert conn.execute("SELECT COUNT(*) FROM listings WHERE status = 'missing'").fetchone()[0] == 0
    assert conn.execute("SELECT search_name FROM runs ORDER BY id DESC LIMIT 1").fetchone()[0] == s["name"] + " (quick)"
    assert not quick_due(conn, s, datetime.now(timezone.utc) + timedelta(minutes=30))


def test_plan_picks_full_or_quick(tmp_path):
    s = {**SEARCH, "quick_every_hours": 1, "every_hours": 24}
    other = {**SEARCH, "name": "weekly", "every_days": 7}
    cfg, conn = setup(tmp_path, [s, other])
    plan = cli.plan_run(conn, cfg, args())
    assert [x["name"] for x in plan["autotrader"]] == [s["name"], "weekly"] and not plan["autotrader"][0].get("quick")
    run_site(conn, cfg, "autotrader", cfg.searches, FakeFetcher({url(s): results(page_of(1)), url(other): results(page_of(1))}))
    plan = cli.plan_run(conn, cfg, args(), now=datetime.now(timezone.utc) + timedelta(hours=2))
    assert [(x["name"], bool(x.get("quick"))) for x in plan["autotrader"]] == [(s["name"], True)]
    assert cli.plan_run(conn, cfg, args(search=["weekly"]))["autotrader"][0]["name"] == "weekly"   # named: always


def test_daily_budget(tmp_path):
    cfg, conn = setup(tmp_path, sites={"autotrader": {"terms": "allowed", "daily_page_loads": 5}})
    rules = cfg.sites["autotrader"]
    assert cli._budget(conn, rules, "autotrader") == 5
    run_site(conn, cfg, "autotrader", [SEARCH], FakeFetcher({url(SEARCH): results(page_of(1))}))
    assert cli._budget(conn, rules, "autotrader") == 4
    rules.daily_page_loads = 0
    assert cli._budget(conn, rules, "autotrader") is None


def test_cmd_run_uses_the_budget_and_the_lock(tmp_path, monkeypatch):
    cfg, conn = setup(tmp_path, sites={"autotrader": {"terms": "allowed", "daily_page_loads": 1}})
    made = []

    def fake(rules, browser):
        f = FakeFetcher({url(SEARCH): results(page_of(1))}, max_page_loads=rules.max_page_loads)
        made.append(rules.max_page_loads)
        return f

    monkeypatch.setattr(cli, "BrowserFetcher", fake)
    assert cli.cmd_run(conn, cfg, args()) == 0
    assert made == [1] and conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0] == 3
    assert cli.cmd_run(conn, cfg, args()) == 0 and made == [1]          # budget used up: the site is skipped
    with cli.RunLock(cfg.database.with_suffix(".run.lock")) as got:     # a run already going
        assert got
        made.clear()
        cfg.sites["autotrader"].daily_page_loads = 0
        assert cli.cmd_run(conn, cfg, args()) == 0 and made == []


def test_parallel_writers_wait_instead_of_failing(tmp_path):
    path = tmp_path / "cars.db"
    db.connect(path).close()
    errors = []

    def write(n):
        try:
            c = db.connect(path)
            for i in range(200):
                c.execute("INSERT INTO runs (site, search_name, started_at) VALUES (?, ?, ?)", (f"s{n}", "x", db.now()))
                c.commit()
            c.close()
        except Exception as e:  # pragma: no cover - the failure being guarded against
            errors.append(e)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and db.connect(path).execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 800


def test_archive_saves_pages_and_prunes(tmp_path):
    cfg, conn = setup(tmp_path, archive={"enabled": True, "path": str(tmp_path / "raw"), "keep_days": 10})
    fetcher = archive.wrap(FakeFetcher({url(SEARCH): results(page_of(1))}), "autotrader", cfg.archive)
    run_site(conn, cfg, "autotrader", [SEARCH], fetcher)
    saved = list(archive.pages(tmp_path / "raw", "autotrader"))
    assert [(u, k) for u, k, _, _ in saved] == [(url(SEARCH), "html")] and "Aston Martin DB9" in saved[0][3]
    old = tmp_path / "raw" / "autotrader" / "2020-01-01"
    old.mkdir()
    assert archive.prune(cfg.archive, today=date.today()) == 1 and not old.exists()
    assert archive.wrap(FakeFetcher({}), "x", {"enabled": False}).__class__.__name__ == "FakeFetcher"


def test_backfill_still_works_through_the_archive(tmp_path):
    cfg, conn = setup(tmp_path, archive={"enabled": True, "path": str(tmp_path / "raw")})
    run_site(conn, cfg, "autotrader", [SEARCH], FakeFetcher({url(SEARCH): results(page_of(1, 1))}))
    page = "<html><body><h1>Aston Martin DB9</h1><p>£30,100</p><p>2 owners</p></body></html>"
    f = archive.wrap(FakeFetcher({BASE + "/car-details/1": page}), "autotrader", cfg.archive)
    assert Tracker(conn, cfg, "autotrader", f).backfill_details(5) == (1, 1)
