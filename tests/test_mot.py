"""DVSA MOT data (tracker/mot.py): group matching, filtering, ingest from a local ZIP, and the summary. No network."""
import io
import sys
import threading
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracker import config, db, mot  # noqa: E402

HEAD = ",".join(mot.HEADER)


def row(test_id, vehicle, date, make, model, fuel, cc, first_use, mileage, result="P", test_type="NT", cls="4"):
    return (f"{test_id},{vehicle},{date},{cls},{test_type},{result},{mileage},SW,{make},{model},BLACK,{fuel},{cc},"
            f"{first_use},{date}T10:00:00.000Z")


def group(name):
    return next(g for g in mot.DEFAULT_GROUPS if g.name == name)


@pytest.mark.parametrize("name,args,ok", [
    ("BMW 335i (F30)", ("BMW", "3 SERIES", "PE", "2979", "2014-03-01"), True),
    ("BMW 335i (F30)", ("BMW", "3 SERIES", "PE", "2998", "2016-03-01"), False),   # 340i
    ("BMW 335i (F30)", ("BMW", "M3", "PE", "2979", "2015-03-01"), False),
    ("BMW 335i (E90)", ("BMW", "3 SERIES", "PE", "2979", "2004-03-01"), False),   # E46 330i
    ("BMW 335i (E90)", ("BMW", "335I M SPORT", "PE", "2979", "2009-03-01"), True),
    ("Mazda MX-5 (NC)", ("MAZDA", "MX-5", "PE", "1999", "2010-01-01"), True),
    ("Mazda MX-5 (NC)", ("MAZDA", "MX-5", "PE", "1998", "2016-01-01"), False),    # ND
    ("Mazda MX-5 (NB)", ("MAZDA", "MX-5", "PE", "1840", "2001-01-01"), True),
    ("Alpina D3", ("BMW", "ALPINA", "DI", "1995", "2010-01-01"), True),
    ("Alpina B3", ("BMW", "ALPINA", "DI", "1995", "2010-01-01"), False),
    ("Volvo D4", ("VOLVO", "V40 D4 R-DESIGN", "DI", "1969", "2016-01-01"), True),
    ("Volvo D4", ("VOLVO", "V40", "DI", "1969", "2016-01-01"), False),
    ("Aston Martin DB9", ("ASTON MARTIN", "DB9", "PE", "5935", "2006-01-01"), True),
])
def test_groups_accept_the_right_dvsa_rows(name, args, ok):
    assert group(name).accepts(*args) is ok


def test_config_overrides_and_adds_groups():
    cfg = config.from_dict({"mot_groups": [
        {"name": "Mazda RX-8", "first_used_to": 2008},
        {"name": "Porsche Cayman", "make": "porsche", "model": "^CAYMAN", "cc": [2687, 3436]},
    ]})
    rx8 = next(g for g in cfg.mot_groups if g.name == "Mazda RX-8")
    assert rx8.first_used_to == 2008 and rx8.make == ["MAZDA"]
    cay = next(g for g in cfg.mot_groups if g.name == "Porsche Cayman")
    assert cay.make == ["PORSCHE"] and cay.cc == [[2687, 3436]] and cay.car == "Porsche Cayman"
    with pytest.raises(config.ConfigError):
        config.from_dict({"mot_groups": [{"name": "X", "model": "Y"}]})


def test_filter_skips_bad_rows_other_classes_and_makes():
    lines = [HEAD,
             row(1, 10, "2025-01-02", "MAZDA", "RX-8", "PE", "1308", "2005-01-01", 90000),
             row(2, 11, "2025-01-02", "MAZDA", "RX-8", "PE", "1308", "2005-01-01", 90000, cls="7"),
             row(3, 12, "2025-01-02", "FORD", "FOCUS", "PE", "1596", "2005-01-01", 90000),
             "garbage,line",
             '4,13,2025-01-02,4,NT,P,1000,SW,MAZDA,"RX-8, R3",BLACK,PE,1308,2009-01-01,x']
    kept = list(mot.filter_rows(lines, mot.DEFAULT_GROUPS))
    assert [(g, r[0]) for g, r in kept] == [("Mazda RX-8", "1"), ("Mazda RX-8", "4")]
    with pytest.raises(RuntimeError):
        list(mot.filter_rows(["not,a,header"], mot.DEFAULT_GROUPS))


def test_clean_drops_a_reading_a_later_test_undercuts():
    df = pd.DataFrame({"grp": "G", "vehicle_id": [1, 1, 1, 2], "test_date": ["2024-01", "2024-06", "2025-01", "2025-01"],
                       "test_type": "NT", "result": "P", "mileage": [80_000, 980_000 // 2, 90_000, 600_000],
                       "first_use": "2005-01-01"})
    out = mot.clean(df)
    assert sorted(out["mileage"]) == [80_000, 90_000]   # 490k typo and 600k over the limit are gone


def test_summary_shares_and_fail_rates():
    rows = []
    # 4 cars: highest passing readings 60k, 120k, 160k, 210k; car 4 failed at 205k first.
    for vid, miles in enumerate([60_000, 120_000, 160_000, 210_000], 1):
        rows.append(dict(grp="G", vehicle_id=vid, test_date="2025-03-01", test_type="NT", result="P", mileage=miles,
                         first_use="2010-01-01"))
    rows.append(dict(grp="G", vehicle_id=4, test_date="2025-02-01", test_type="NT", result="F", mileage=205_000,
                     first_use="2010-01-01"))
    rows.append(dict(grp="G", vehicle_id=4, test_date="2025-02-10", test_type="RT", result="F", mileage=205_010,
                     first_use="2010-01-01"))
    s = mot.summarise(pd.DataFrame(rows))
    r = s.overview.iloc[0]
    assert r["cars"] == 4 and r["highest"] == 210_000
    assert (r["passed_100k"], r["passed_150k"], r["passed_200k"]) == (0.75, 0.5, 0.25)
    assert r["fail_rate"] == pytest.approx(1 / 5)          # retests don't count
    over200 = s.bands[(s.bands["band"] == "Over 200k")].iloc[0]
    assert over200["tests"] == 2 and over200["fail_rate"] == 0.5
    assert "G" in mot.report(s)


@pytest.fixture
def dvsa(tmp_path):
    """A local copy of DVSA's layout: one yearly ZIP with a stored CSV per month, served over HTTP (with ranges)."""
    jan = [HEAD, row(1, 10, "2025-01-05", "MAZDA", "RX-8", "PE", "1308", "2005-01-01", 150_000),
           row(2, 11, "2025-01-05", "BMW", "3 SERIES", "PE", "2979", "2014-01-01", 99_000, result="F")]
    feb = [HEAD, row(3, 11, "2025-02-05", "BMW", "3 SERIES", "PE", "2979", "2014-01-01", 99_010)]
    with zipfile.ZipFile(tmp_path / "dft_test_result_extracts_2025.zip", "w", zipfile.ZIP_STORED) as z:
        z.writestr("dft_test_result_extracts_2025/dft_test_result_extract_202501.csv", "\n".join(jan) + "\n")
        z.writestr("dft_test_result_extracts_2025/dft_test_result_extract_202502.csv", "\n".join(feb))

    class Ranged(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send_head(self):
            rng = self.headers.get("Range")
            path = Path(self.translate_path(self.path))
            if not path.is_file():
                self.send_error(404)
                return None
            data = path.read_bytes()
            if rng:
                a, b = rng.split("=")[1].split("-")
                a, b = int(a), int(b) if b else len(data) - 1
                body = data[a:b + 1]
                self.send_response(206)
            else:
                body = data
                self.send_response(200)
            self.send_header("Content-Length", str(len(data) if self.command == "HEAD" else len(body)))
            self.end_headers()
            return io.BytesIO(b"" if self.command == "HEAD" else body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(Ranged, directory=str(tmp_path)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_ingest_streams_filters_and_skips_months_already_read(dvsa, tmp_path):
    conn = db.connect(tmp_path / "t.db")
    out = []
    t = mot.ingest(conn, mot.DEFAULT_GROUPS, [2025, 2024], progress=out.append, base_url=dvsa)
    assert t["files"] == 2 and t["rows_kept"] == 3 and t["rows_read"] == 5
    assert any("2024: no file" in o for o in out)
    got = conn.execute("SELECT grp, test_id, mileage FROM mot_tests ORDER BY test_id").fetchall()
    assert [tuple(r) for r in got] == [("Mazda RX-8", 1, 150_000), ("BMW 335i (F30)", 2, 99_000),
                                       ("BMW 335i (F30)", 3, 99_010)]
    assert mot.ingest(conn, mot.DEFAULT_GROUPS, [2025], progress=out.append, base_url=dvsa)["skipped"] == 2
    # Changing the groups reads the months again, and drops rows of groups that are gone.
    only_rx8 = [g for g in mot.DEFAULT_GROUPS if g.name == "Mazda RX-8"]
    assert mot.ingest(conn, only_rx8, [2025], progress=out.append, base_url=dvsa)["files"] == 2
    assert conn.execute("SELECT COUNT(*) FROM mot_tests").fetchone()[0] == 1
    s = mot.summary(conn)
    assert s.overview.iloc[0]["passed_150k"] == 1.0
