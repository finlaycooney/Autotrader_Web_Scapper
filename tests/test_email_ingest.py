"""Offline tests for reading Autotrader alert emails into the tracker. No network and no mailbox."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracker import config, db  # noqa: E402
from tracker.email_ingest import ingest, parse_alert  # noqa: E402
from tracker.email_ingest.ingest import NoFetch, sender_ok  # noqa: E402
from tracker.email_ingest.mailboxes import FilesMailbox, gmail_query  # noqa: E402
from tracker.email_ingest.parse import listing_id_from_link  # noqa: E402

EMAILS = Path(__file__).parent / "fixtures" / "emails"


def read(name):
    return (EMAILS / name).read_bytes()


@pytest.fixture
def setup(tmp_path):
    cfg = config.from_dict({"database": str(tmp_path / "cars.db"), "alerts": {"channel": "none"},
                            "email": {"backend": "files", "search_name": "db9-alerts"}})
    return cfg, db.connect(cfg.database)


def test_listing_id_inside_click_tracker():
    tracked = "https://click.e.autotrader.co.uk/?qs=abc&u=https%3A%2F%2Fwww.autotrader.co.uk%2Fcar-details%2F202611150000001%3Futm%3Dx"
    assert listing_id_from_link(tracked) == "202611150000001"
    assert listing_id_from_link("https://www.autotrader.co.uk/car-details/123?x=1") == "123"
    assert listing_id_from_link("https://click.e.autotrader.co.uk/?qs=opaque") is None


def test_parse_new_cars_alert():
    a = parse_alert(read("new_cars.eml"))
    assert a.sender == "noreply@email.autotrader.co.uk"
    assert [c.record.site_listing_id for c in a.cars] == ["202611150000001", "202611150000002"]
    first = a.cars[0].record
    assert (first.title, first.make, first.model) == ("Aston Martin DB9", "Aston Martin", "DB9")
    assert first.subtitle == "5.9 V12 Touchtronic 2dr"
    assert (first.price_gbp, first.year, first.mileage, first.fuel) == (34995, 2008, 45210, "Petrol")
    assert first.url == "https://www.autotrader.co.uk/car-details/202611150000001"  # canonical, not the tracker link
    assert first.seller_location == "Reading" and first.seller_type == "Dealer"
    assert a.cars[1].record.title == "Aston Martin DB9 Volante"
    assert not a.price_alert


def test_parse_price_drops():
    a = parse_alert(read("price_drop.eml"))
    assert a.price_alert
    by_id = {c.record.site_listing_id: c for c in a.cars}
    assert by_id["202611150000001"].record.price_gbp == 33495
    assert by_id["202611150000001"].was_price_gbp == 34995
    assert by_id["202611150000003"].record.price_gbp == 52000
    assert by_id["202611150000003"].was_price_gbp == 54000  # "Reduced by £2,000"


def test_plain_text_fallback():
    a = parse_alert(read("plain_text.eml"))
    (car,) = a.cars
    r = car.record
    assert (r.site_listing_id, r.title, r.price_gbp, r.year, r.mileage) == ("202611150000004", "Aston Martin DB9", 29950, 2006, 61000)
    assert r.seller_type == "Private"


def test_marketing_sender_is_skipped(setup):
    cfg, _ = setup
    assert not sender_ok("comms@info.autotrader.co.uk", cfg.email)
    assert sender_ok("noreply@email.autotrader.co.uk", cfg.email)
    assert sender_ok("alerts@autotrader.co.uk", cfg.email)
    assert not sender_ok("someone@notautotrader.co.uk", cfg.email)


def test_ingest_builds_history_and_events(setup):
    cfg, conn = setup
    res = ingest(conn, cfg, FilesMailbox([EMAILS]))
    assert res.emails == 3 and res.skipped == 1  # marketing email skipped
    listing = conn.execute("SELECT * FROM listings WHERE site_listing_id = '202611150000001'").fetchone()
    assert (listing["first_price"], listing["last_price"], listing["status"]) == (34995, 33495, "active")
    assert listing["first_seen"].startswith("2026-11-29T09:00") and listing["last_seen"].startswith("2026-11-30T09:00")
    obs = conn.execute("SELECT price_gbp, source FROM observations WHERE listing_id = ? ORDER BY seen_at", (listing["id"],)).fetchall()
    assert [(o["price_gbp"], o["source"]) for o in obs] == [(34995, "email"), (33495, "email")]
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events ORDER BY id")]
    assert kinds.count("new_listing") == 4 and kinds.count("price_drop") == 2
    # The car first seen in a price-drop email gets its earlier price from the email's "reduced by".
    drop = conn.execute("SELECT * FROM events WHERE kind = 'price_drop' AND old_price = 54000").fetchone()
    assert drop["new_price"] == 52000
    # Linked to the email search, so the dashboard can list it.
    n = conn.execute("SELECT COUNT(*) FROM listing_searches ls JOIN searches s ON s.id = ls.search_id "
                     "WHERE s.name = 'db9-alerts'").fetchone()[0]
    assert n == 4
    run = conn.execute("SELECT * FROM runs ORDER BY id DESC").fetchone()
    assert (run["site"], run["page_loads"], run["exit_code"]) == ("autotrader", 0, 0)


def test_ingest_is_idempotent(setup):
    cfg, conn = setup
    ingest(conn, cfg, FilesMailbox([EMAILS]))
    again = ingest(conn, cfg, FilesMailbox([EMAILS]))
    assert again.emails == 0 and again.skipped == 4
    assert conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 5


def test_older_email_does_not_overwrite_newer_price(setup):
    cfg, conn = setup
    ingest(conn, cfg, FilesMailbox([EMAILS / "price_drop.eml"]))
    ingest(conn, cfg, FilesMailbox([EMAILS / "new_cars.eml"]))  # older email, read later
    row = conn.execute("SELECT last_price FROM listings WHERE site_listing_id = '202611150000001'").fetchone()
    assert row["last_price"] == 33495


def test_dry_run_saves_nothing(setup):
    cfg, conn = setup
    res = ingest(conn, cfg, FilesMailbox([EMAILS]), dry_run=True)
    assert res.emails == 3 and res.cars == 5
    assert conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0] == 0


def test_ingest_never_fetches_and_ignores_terms(setup):
    cfg, conn = setup
    assert "autotrader" not in cfg.sites  # no [sites.autotrader] needed: the site is never loaded
    with pytest.raises(RuntimeError):
        NoFetch().get("https://www.autotrader.co.uk/car-details/1")
    ingest(conn, cfg, FilesMailbox([EMAILS]))


def test_gmail_query_and_config_checks():
    cfg = config.from_dict({"email": {"query": "subject:DB9"}})
    assert gmail_query(cfg.email, 30) == "(from:autotrader.co.uk) -from:comms@info.autotrader.co.uk newer_than:30d subject:DB9"
    with pytest.raises(config.ConfigError):
        config.from_dict({"email": {"backend": "pop3"}})


def test_gmail_api_mailbox_reads_raw_messages(tmp_path, monkeypatch):
    import base64

    from tracker.email_ingest.mailboxes import GmailApiMailbox

    raw = read("new_cars.eml")

    class Call:
        def __init__(self, value):
            self.value = value

        def execute(self):
            return self.value

    class Messages:
        def list(self, **kw):
            assert "newer_than:7d" in kw["q"]
            return Call({"messages": [{"id": "m1"}]})

        def get(self, **kw):
            assert kw["format"] == "raw"
            return Call({"raw": base64.urlsafe_b64encode(raw).decode()})

    class Service:
        def users(self):
            return self

        def messages(self):
            return Messages()

    cfg = config.from_dict({"email": {"backend": "gmail_api"}})
    box = GmailApiMailbox(cfg.email, tmp_path)
    monkeypatch.setattr(box, "_service", lambda: Service())
    assert list(box.messages(7)) == [raw]


def test_parse_alert_without_listing_ids():
    """Autotrader's newer emails send every link through an opaque click tracker; cars are keyed by photo."""
    a = parse_alert(read("no_ids/new_ads.eml"))
    assert a.sender == "comms@service.autotrader.co.uk" and not a.price_alert
    assert len(a.cars) == 2  # not the saved-search links, not the £199-a-month promo
    coupe, volante = (c.record for c in a.cars)
    assert coupe.site_listing_id == "email-3413590d2eae4c1f9a7b"
    assert (coupe.title, coupe.make, coupe.model) == ("Aston Martin DB9", "Aston Martin", "DB9")
    assert coupe.subtitle == "5.9 Coupe 2dr Petrol Manual (421 g/km, 450 bhp)"
    assert (coupe.price_gbp, coupe.mileage, coupe.fuel, coupe.year) == (36975, 19552, "Petrol", None)
    assert coupe.url.startswith("https://clicks.autotrader.co.uk/f/a/ttl1")
    assert coupe.raw["listing_id_from"] == "photo"
    assert volante.site_listing_id == "email-9be1d0c4a3f24e5b8c7d"
    assert (volante.subtitle, volante.price_gbp, volante.mileage) == ("5.9 Volante Seq 2dr (EU4)", 42850, 16922)


def test_alert_without_photo_is_keyed_by_title_and_mileage():
    raw = read("no_ids/new_ads.eml").replace(b"m.atcdn.co.uk/a/media", b"example.com/x")
    first = [c.record.site_listing_id for c in parse_alert(raw).cars]
    assert len(first) == 2 and all(i.startswith("email-") for i in first) and first[0] != first[1]
    cheaper = raw.replace(b"36,975", b"35,000")
    assert [c.record.site_listing_id for c in parse_alert(cheaper).cars] == first  # price isn't part of the key


def test_ingest_alert_without_listing_ids(setup):
    cfg, conn = setup
    res = ingest(conn, cfg, FilesMailbox([EMAILS / "no_ids" / "new_ads.eml"]))
    assert (res.emails, res.cars, res.new, res.no_cars) == (1, 2, 2, [])
    rows = conn.execute("SELECT site_listing_id, title, last_price FROM listings ORDER BY last_price").fetchall()
    assert [(r["title"], r["last_price"]) for r in rows] == [("Aston Martin DB9", 36975), ("Aston Martin DB9", 42850)]
