"""One car's full MOT record by registration, from DVSA's MOT History API (python -m tracker mot-history).

The API is free but needs credentials: register at
https://documentation.history.mot.api.gov.uk/mot-history-api/register (an individual can register). DVSA emails a
client ID, a client secret, an API key and a token URL. Put them in the login Keychain once:

    security add-generic-password -s cartracker-mot-history -a client_id -w
    security add-generic-password -s cartracker-mot-history -a client_secret -w
    security add-generic-password -s cartracker-mot-history -a api_key -w
    security add-generic-password -s cartracker-mot-history -a token_url -w

(each asks for the value). Environment variables MOT_HISTORY_CLIENT_ID, MOT_HISTORY_CLIENT_SECRET,
MOT_HISTORY_API_KEY and MOT_HISTORY_TOKEN_URL work too. The client secret expires every two years, and DVSA revokes
a key that isn't used for 90 days.

Each answer is kept in the mot_history table, so the dashboard can show it without asking again.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone

API = "https://history.mot.api.gov.uk/v1/trade/vehicles/registration/"
SCOPE = "https://tapi.dvsa.gov.uk/.default"
KEYCHAIN_SERVICE = "cartracker-mot-history"
FIELDS = ("client_id", "client_secret", "api_key", "token_url")
KM_TO_MILES = 0.621371

SCHEMA = """
CREATE TABLE IF NOT EXISTS mot_history (
    reg TEXT PRIMARY KEY,
    fetched_at TEXT NOT NULL,
    status INTEGER,          -- HTTP status: 200 found, 404 no MOT record
    body TEXT
);
"""


class NotConfigured(RuntimeError):
    pass


def normalise(reg: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(reg).upper())


def credentials() -> dict | None:
    """The four values, from the environment or else the Keychain; None if any is missing."""
    out = {}
    for f in FIELDS:
        v = os.environ.get(f"MOT_HISTORY_{f.upper()}")
        if not v and sys.platform == "darwin":
            try:
                r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", f, "-w"],
                                   capture_output=True, text=True, timeout=20)
                v = r.stdout.strip() if r.returncode == 0 else None
            except (OSError, subprocess.SubprocessError):
                v = None
        if not v:
            return None
        out[f] = v
    return out


class Client:
    def __init__(self, creds: dict | None = None):
        self.creds = creds or credentials()
        if not self.creds:
            raise NotConfigured("No MOT History API credentials. Apply for them at "
                                "https://documentation.history.mot.api.gov.uk/mot-history-api/register, then store "
                                "them as tracker/mot_history.py explains.")
        self._token = None

    def token(self) -> str:
        if self._token:
            return self._token
        data = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": self.creds["client_id"],
                                       "client_secret": self.creds["client_secret"], "scope": SCOPE}).encode()
        with urllib.request.urlopen(urllib.request.Request(self.creds["token_url"], data=data), timeout=30) as r:
            self._token = json.load(r)["access_token"]
        return self._token

    def fetch(self, reg: str) -> tuple[int, dict | None]:
        req = urllib.request.Request(API + urllib.parse.quote(normalise(reg)), headers={
            "Authorization": f"Bearer {self.token()}", "X-API-Key": self.creds["api_key"], "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return 404, None
            raise


def lookup(conn: sqlite3.Connection, reg: str, client: Client | None = None, max_age_days: float = 30) -> dict | None:
    """The car's record: from the cache if fetched in the last `max_age_days`, else from the API (and cached)."""
    conn.executescript(SCHEMA)
    reg = normalise(reg)
    row = conn.execute("SELECT fetched_at, status, body FROM mot_history WHERE reg = ?", (reg,)).fetchone()
    if row:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(row[0])).total_seconds() / 86400
        if age <= max_age_days:
            return json.loads(row[2]) if row[2] else None
    status, body = (client or Client()).fetch(reg)
    with conn:
        conn.execute("INSERT OR REPLACE INTO mot_history VALUES (?,?,?,?)",
                     (reg, datetime.now(timezone.utc).isoformat(timespec="seconds"), status,
                      json.dumps(body) if body else None))
    return body


def cached(conn: sqlite3.Connection, reg: str) -> dict | None:
    try:
        row = conn.execute("SELECT body FROM mot_history WHERE reg = ?", (normalise(reg),)).fetchone()
    except sqlite3.OperationalError:
        return None
    return json.loads(row[0]) if row and row[0] else None


@dataclass
class Check:
    reg: str
    tests: list[dict] = field(default_factory=list)  # date, result, miles, fails, advisories (oldest first)
    flags: list[str] = field(default_factory=list)
    miles_per_year: float | None = None


def _miles(t: dict) -> int | None:
    try:
        v = int(t.get("odometerValue"))
    except (TypeError, ValueError):
        return None
    return round(v * KM_TO_MILES) if str(t.get("odometerUnit", "")).upper().startswith("K") else v


def check(record: dict) -> Check:
    """Read a car's record: mileage at every test, and flags for a reading lower than an earlier one (possible
    clocking or a new speedo), a gap of over 14 months between tests (off the road, or an MOT missed), and
    advisories that came back test after test."""
    c = Check(normalise(record.get("registration", "")))
    raw = sorted(record.get("motTests") or [], key=lambda t: t.get("completedDate", ""))
    for t in raw:
        defects = t.get("defects") or []
        c.tests.append({
            "date": (t.get("completedDate") or "")[:10], "result": t.get("testResult"), "miles": _miles(t),
            "fails": [d.get("text") for d in defects if d.get("type") in ("FAIL", "MAJOR", "DANGEROUS", "PRS")],
            "advisories": [d.get("text") for d in defects if d.get("type") in ("ADVISORY", "MINOR")],
        })
    readings = [(t["date"], t["miles"]) for t in c.tests if t["miles"] is not None]
    peak = None
    for date, m in readings:
        if peak and m < peak[1] - 1000:
            c.flags.append(f"Mileage went down: {m:,} on {date} after {peak[1]:,} on {peak[0]}")
        if not peak or m > peak[1]:
            peak = (date, m)
    dates = [datetime.fromisoformat(t["date"]) for t in c.tests if t["date"] and t["result"] == "PASSED"] or []
    for a, b in zip(dates, dates[1:]):
        if (b - a).days > 14 * 30.5:
            c.flags.append(f"No pass for {(b - a).days / 30.5:.0f} months: {a:%b %Y} to {b:%b %Y}")
    seen: dict[str, int] = {}
    for t in c.tests:
        for a in set(t["advisories"]):
            seen[a] = seen.get(a, 0) + 1
    for a, n in sorted(seen.items(), key=lambda kv: -kv[1]):
        if n >= 3:
            c.flags.append(f"Advised {n} times: {a}")
    first_use = record.get("firstUsedDate") or record.get("registrationDate")
    if readings and first_use:
        try:
            years = (datetime.fromisoformat(readings[-1][0]) - datetime.fromisoformat(first_use[:10])).days / 365.25
            c.miles_per_year = readings[-1][1] / years if years > 0.5 else None
        except ValueError:
            pass
    return c


def describe(c: Check) -> str:
    lines = [f"{c.reg}: {len(c.tests)} MOT tests"
             + (f", about {c.miles_per_year:,.0f} miles a year" if c.miles_per_year else "")]
    for t in c.tests:
        miles = f"{t['miles']:,}" if t["miles"] is not None else "–"
        lines.append(f"  {t['date']}  {t['result'] or '':<7} {miles:>9} miles"
                     + (f"  fails: {'; '.join(t['fails'])}" if t["fails"] else ""))
    lines += [f"  ! {f}" for f in c.flags] or ["  No warning signs in the record."]
    return "\n".join(lines)
