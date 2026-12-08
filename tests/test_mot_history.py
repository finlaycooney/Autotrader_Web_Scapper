"""MOT History API checks (tracker/mot_history.py). No network: the API client is faked."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracker import db, mot_history as mh  # noqa: E402

RECORD = {
    "registration": "AB12 CDE", "firstUsedDate": "2012-03-01",
    "motTests": [
        {"completedDate": "2015-03-01T10:00:00Z", "testResult": "PASSED", "odometerValue": "30000", "odometerUnit": "MI",
         "defects": [{"text": "Rear tyres worn", "type": "ADVISORY"}]},
        {"completedDate": "2016-03-01T10:00:00Z", "testResult": "FAILED", "odometerValue": "41000", "odometerUnit": "MI",
         "defects": [{"text": "Brake disc worn", "type": "MAJOR"}, {"text": "Rear tyres worn", "type": "ADVISORY"}]},
        {"completedDate": "2016-03-02T10:00:00Z", "testResult": "PASSED", "odometerValue": "41005", "odometerUnit": "MI",
         "defects": [{"text": "Rear tyres worn", "type": "ADVISORY"}]},
        {"completedDate": "2018-06-01T10:00:00Z", "testResult": "PASSED", "odometerValue": "48280", "odometerUnit": "KM",
         "defects": []},
    ],
}


def test_check_flags_lower_readings_gaps_and_repeat_advisories():
    c = mh.check(RECORD)
    assert c.reg == "AB12CDE"
    assert [t["miles"] for t in c.tests] == [30000, 41000, 41005, 30000]   # 48,280 km is 30,000 miles
    assert c.tests[1]["fails"] == ["Brake disc worn"]
    assert any("went down" in f for f in c.flags)
    assert any("No pass for 27 months" in f for f in c.flags)
    assert any("Advised 3 times: Rear tyres worn" in f for f in c.flags)
    assert "AB12CDE" in mh.describe(c)


def test_lookup_caches_answers(tmp_path):
    calls = []

    class Fake:
        def fetch(self, reg):
            calls.append(reg)
            return (200, RECORD) if reg == "AB12CDE" else (404, None)

    conn = db.connect(tmp_path / "t.db")
    assert mh.lookup(conn, "ab12 cde", Fake())["registration"] == "AB12 CDE"
    assert mh.lookup(conn, "AB12CDE", Fake()) and calls == ["AB12CDE"]          # second time from the cache
    assert mh.lookup(conn, "AB12CDE", Fake(), max_age_days=0) and len(calls) == 2
    assert mh.lookup(conn, "ZZ99ZZZ", Fake()) is None
    assert mh.cached(conn, "AB12 CDE")["registration"] == "AB12 CDE"


def test_client_without_credentials_says_how_to_get_them(monkeypatch):
    monkeypatch.setattr(mh, "credentials", lambda: None)
    with pytest.raises(mh.NotConfigured, match="register"):
        mh.Client()
