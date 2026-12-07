"""How far each tracked car goes, from DVSA's anonymised MOT test results (python -m tracker mot).

DVSA publishes every MOT test in Great Britain as open data under the Open Government Licence v3.0
(https://open.data.dvsa.gov.uk/mot-anonymised/index.html): make, model, fuel, engine size, first-use date, the
odometer reading, the result, and an anonymised vehicle id that stays the same from test to test. Each year is one
ZIP of about 4.8 GB holding a CSV per month.

Nothing is saved to disk but the rows that match an MOT group: each month's CSV is streamed straight out of the ZIP
over HTTP range requests (the files are stored uncompressed inside the ZIP), filtered as it's read, and the kept rows
go into the tracker database (tables mot_tests and mot_files). A month already read with the same groups is skipped,
so a re-run only reads new or changed months.

The groups say which DVSA rows are which car. DVSA's model names are loose ("3 SERIES" for most 335is, "ALPINA" for
every Alpina), so the engine size, fuel and first-use year do most of the work. The defaults are in DEFAULT_GROUPS;
change them, or add more, with [[mot_groups]] in tracker.toml:

    [[mot_groups]]
    name = "Porsche Cayman (987)"
    car = "Porsche Cayman"            # the tracked car whose dashboard page shows it (default: the name)
    make = ["PORSCHE"]
    model = "^CAYMAN"                 # regex on DVSA's model name, case ignored
    fuel = "PE"                       # PE petrol, DI diesel, HY hybrid, EL electric (blank: any)
    cc = [[2687, 3436]]               # engine size ranges, cc (blank: any)
    first_used_from = 2005
    first_used_to = 2012

A group named like a default one replaces just the fields it gives.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import re
import sqlite3
import struct
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from typing import Callable, Iterable, Iterator

import pandas as pd

log = logging.getLogger(__name__)

BASE_URL = "https://edh-dvsa-data-gov-uk-files-prod.s3.eu-west-1.amazonaws.com"
SOURCE_PAGE = "https://open.data.dvsa.gov.uk/mot-anonymised/index.html"
DEFAULT_YEARS = [2024, 2025]          # the yearly "results extracts"; 2023 and earlier use Deflate64, which Python can't read
HEADER = ["test_id", "vehicle_id", "test_date", "test_class_id", "test_type", "test_result", "test_mileage",
          "postcode_area", "make", "model", "colour", "fuel_type", "cylinder_capacity", "first_use_date",
          "completed_date"]
ITEM_HEADER = ["test_id", "rfr_id", "rfr_type_code", "mot_test_rfr_location_type_id", "dangerous_mark",
               "completed_date"]
MAX_MILES = 500_000                   # readings above this are typos (or kilometres) and are ignored
BANDS = [0, 50_000, 100_000, 150_000, 200_000, 10**9]
BAND_LABELS = ["Under 50k", "50k–100k", "100k–150k", "150k–200k", "Over 200k"]
THRESHOLDS = [100_000, 150_000, 200_000]
USER_AGENT = "car-price-tracker (MOT open data reader)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS mot_tests (
    test_id INTEGER NOT NULL,
    grp TEXT NOT NULL,                 -- the MOT group (see tracker/mot.py)
    vehicle_id INTEGER NOT NULL,       -- DVSA's anonymised id, the same for every test of one car
    test_date TEXT, test_type TEXT, result TEXT, mileage INTEGER,
    model TEXT, fuel TEXT, cc INTEGER, first_use TEXT,
    file TEXT NOT NULL,
    PRIMARY KEY (test_id, grp)
);
CREATE INDEX IF NOT EXISTS mot_tests_grp ON mot_tests(grp, vehicle_id);
CREATE TABLE IF NOT EXISTS mot_items (
    test_id INTEGER NOT NULL,          -- the mot_tests row it belongs to
    rfr_id INTEGER,                    -- the reason (see mot_rfr)
    type TEXT,                         -- F fail, P fixed and passed on the day (PRS), A advisory, M minor
    dangerous INTEGER,
    file TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS mot_items_test ON mot_items(test_id);
CREATE TABLE IF NOT EXISTS mot_rfr (
    rfr_id INTEGER PRIMARY KEY, item TEXT, section TEXT, fail_text TEXT, advisory_text TEXT
);
CREATE TABLE IF NOT EXISTS mot_files (
    file TEXT PRIMARY KEY,             -- year/member name inside the ZIP
    groups_sig TEXT NOT NULL,          -- the groups it was filtered with; a change means it's read again
    rows_read INTEGER, rows_kept INTEGER, read_at TEXT
);
"""


@dataclass
class MotGroup:
    name: str
    make: list[str]
    model: str = ""                    # regex on DVSA's model name
    fuel: str = ""
    cc: list[list[int]] = field(default_factory=list)
    first_used_from: int | None = None
    first_used_to: int | None = None
    car: str = ""                      # the tracked car it belongs to; defaults to name
    note: str = ""

    def __post_init__(self):
        self.make = [m.upper() for m in ([self.make] if isinstance(self.make, str) else self.make)]
        self.car = self.car or self.name
        self._rx = re.compile(self.model, re.I) if self.model else None

    def accepts(self, make: str, model: str, fuel: str, cc: str, first_use: str) -> bool:
        if make not in self.make or (self.fuel and fuel != self.fuel):
            return False
        if self._rx and not self._rx.search(model):
            return False
        if self.cc:
            try:
                c = int(cc)
            except ValueError:
                return False
            if not any(lo <= c <= hi for lo, hi in self.cc):
                return False
        if self.first_used_from or self.first_used_to:
            try:
                y = int(first_use[:4])
            except ValueError:
                return False
            if (self.first_used_from and y < self.first_used_from) or (self.first_used_to and y > self.first_used_to):
                return False
        return True

    def spec(self) -> dict:
        d = asdict(self)
        d.pop("note")
        return d


DEFAULT_GROUPS = [
    MotGroup("Aston Martin DB9", ["ASTON MARTIN"], r"^DB9", "PE"),
    MotGroup("BMW 335i (E90)", ["BMW"], r"^(3 SERIES|335)", "PE", [[2975, 2985]], 2007, 2011,
             note="3.0 petrol 3 Series of 2007–11 (N54/N55, 2979 cc): every E90-era 335i, saloon, Touring, coupe and "
                  "convertible. 2006 is left out because late E46 330i convertibles share the engine size."),
    MotGroup("BMW 335i (F30)", ["BMW"], r"^(3 SERIES|335)", "PE", [[2975, 2985]], 2012, 2016,
             note="3.0 petrol 3 Series of 2012–16 (N55, 2979 cc). Includes the last E92/E93 335i coupes and "
                  "convertibles; the 340i (2998 cc) and M3 are left out."),
    MotGroup("Alpina B3", ["BMW", "ALPINA"], r"ALPINA|^B3", "PE", [[2900, 3500]], None, 2019, car="Alpina B3/D3",
             note="DVSA names every Alpina 'ALPINA', so this is petrol Alpinas of 2.9–3.5 litres up to 2019: B3s, "
                  "and also the B4 coupes, which share the engine."),
    MotGroup("Alpina D3", ["BMW", "ALPINA"], r"ALPINA|^D3", "DI", [[1900, 3000]], None, 2019, car="Alpina B3/D3",
             note="Diesel Alpinas up to 2019 (the 2.0 E90 D3 and the 3.0 F30 D3; a few D4s share the 3.0 engine)."),
    MotGroup("Audi S4 (B8)", ["AUDI"], r"^S4", "PE", [[2990, 3000]], 2009, 2016),
    MotGroup("Mazda MX-5 (NC)", ["MAZDA"], r"^MX-?5", "PE", [[1795, 1800], [1999, 1999]], 2005, 2015,
             note="1.8 (1798 cc) and 2.0 (1999 cc) MX-5s of 2005–15; the ND's 2.0 is 1998 cc."),
    MotGroup("Mazda MX-5 (NB)", ["MAZDA"], r"^MX-?5", "PE", [[1590, 1600], [1835, 1845]], 1998, 2005),
    MotGroup("Mazda RX-8", ["MAZDA"], r"^RX-?8", "PE"),
    MotGroup("Volvo D4", ["VOLVO"], r"\bD4\b", "DI", [[1965, 1990]], 2011, None,
             note="Diesel Volvos whose DVSA model name says D4. Many D4s are recorded as just 'XC60' or 'V40', and "
                  "those can't be told from a D3, so this is a sample of D4s rather than all of them."),
]


def load_groups(entries: list[dict] | None) -> list[MotGroup]:
    groups = {g.name: g for g in DEFAULT_GROUPS}
    for raw in entries or []:
        raw = dict(raw)
        name = raw.get("name")
        if not name:
            raise ValueError("[[mot_groups]] needs a name")
        if "cc" in raw and raw["cc"] and isinstance(raw["cc"][0], int):
            raw["cc"] = [raw["cc"]]          # cc = [1795, 1800] means one range
        unknown = set(raw) - set(MotGroup.__dataclass_fields__)
        if unknown:
            raise ValueError(f"[[mot_groups]] '{name}': unknown field(s) {sorted(unknown)}")
        if name in groups:
            groups[name] = replace(groups[name], **raw)
        else:
            if "make" not in raw:
                raise ValueError(f"[[mot_groups]] '{name}' needs a make")
            groups[name] = MotGroup(**raw)
    return list(groups.values())


def signature(groups: list[MotGroup]) -> str:
    return hashlib.sha1(json.dumps([g.spec() for g in groups], sort_keys=True).encode()).hexdigest()[:12]


# ------------------------------------------------------------------ reading the ZIPs over HTTP

def _get(url: str, start: int | None = None, end: int | None = None, method: str = "GET"):
    headers = {"User-Agent": USER_AGENT}
    if start is not None:
        headers["Range"] = f"bytes={start}-{'' if end is None else end}"
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers, method=method), timeout=60)


class RemoteFile(io.RawIOBase):
    """A seekable read-only view of a URL, for zipfile to read the ZIP's directory without downloading it."""

    def __init__(self, url: str):
        self.url, self.pos = url, 0
        with _get(url, method="HEAD") as r:
            self.size = int(r.headers["Content-Length"])

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        self.pos = offset if whence == 0 else self.pos + offset if whence == 1 else self.size + offset
        return self.pos

    def readinto(self, b):
        if self.pos >= self.size or not len(b):
            return 0
        end = min(self.size, self.pos + max(len(b), 1 << 16)) - 1
        with _get(self.url, self.pos, end) as r:
            data = r.read()
        n = min(len(b), len(data))
        b[:n] = data[:n]
        self.pos += n
        return n


@dataclass
class Member:
    url: str
    name: str             # the CSV's name inside the ZIP
    start: int            # where its data starts in the ZIP
    size: int             # compressed size
    method: int           # 0 stored, 8 deflate


def members(url: str) -> list[Member]:
    """The CSVs inside a remote ZIP, read from its central directory (a few small range requests)."""
    out = []
    with zipfile.ZipFile(io.BufferedReader(RemoteFile(url), buffer_size=1 << 16)) as z:
        for zi in z.infolist():
            if not zi.filename.lower().endswith(".csv"):
                continue
            with _get(url, zi.header_offset, zi.header_offset + 29) as r:
                local = r.read()
            name_len, extra_len = struct.unpack("<HH", local[26:30])
            out.append(Member(url, zi.filename, zi.header_offset + 30 + name_len + extra_len, zi.compress_size,
                              zi.compress_type))
    return out


def stream_lines(m: Member, retries: int = 5, chunk: int = 1 << 20) -> Iterator[str]:
    """Each line of a CSV inside the ZIP, read once over HTTP and never written to disk. A dropped connection
    resumes from where it stopped (for stored files; a deflated one starts again from the top)."""
    if m.method not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise RuntimeError(f"{m.name}: compression method {m.method} isn't supported (only stored and deflate). "
                           "DVSA's 2023 and older files use Deflate64; use the yearly 'results extracts' instead.")
    done, tail, attempt = 0, b"", 0
    while done < m.size:
        try:
            dec = zlib.decompressobj(-15) if m.method == zipfile.ZIP_DEFLATED else None
            with _get(m.url, m.start + done, m.start + m.size - 1) as r:
                while True:
                    raw = r.read(chunk)
                    if not raw:
                        break
                    if dec is None:
                        done += len(raw)
                    data = tail + (dec.decompress(raw) if dec else raw)
                    lines = data.split(b"\n")
                    tail = lines.pop()
                    for line in lines:
                        yield line.decode("utf-8", "replace").rstrip("\r")
                    attempt = 0
            if dec is not None:
                done = m.size
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            if m.method == zipfile.ZIP_DEFLATED or attempt >= retries:
                raise
            attempt += 1
            log.warning("%s: connection dropped at %.0f%% (%s); resuming", m.name, 100 * done / m.size, e)
            time.sleep(5 * attempt)
            # A stored file resumes from `done`; `tail` still holds the partial line before it.
    if tail:
        yield tail.decode("utf-8", "replace").rstrip("\r")


def parse(line: str) -> list[str] | None:
    row = line.split(",")
    if len(row) != len(HEADER):
        if '"' not in line:
            return None
        row = next(csv.reader([line]), [])
        if len(row) != len(HEADER):
            return None
    return row


def filter_rows(lines: Iterable[str], groups: list[MotGroup]) -> Iterator[tuple[str, list[str]]]:
    """(group name, row) for every car (class 4) test that belongs to a group."""
    makes = {mk for g in groups for mk in g.make}
    it = iter(lines)
    first = next(it, "")
    if first.split(",")[:3] != HEADER[:3]:
        raise RuntimeError(f"Unexpected CSV header: {first[:200]!r}. DVSA may have changed the format.")
    for line in it:
        row = parse(line)
        if row is None or row[3] != "4" or row[8] not in makes:
            continue
        model = row[9].upper()
        for g in groups:
            if g.accepts(row[8], model, row[11], row[12], row[13]):
                yield g.name, row


def _months(base_url: str, kind: str, year: int, progress) -> list[Member]:
    url = f"{base_url}/dft_test_{kind}_extracts_{year}.zip"
    try:
        return members(url)
    except urllib.error.HTTPError as e:
        progress(f"{year}: no file at {url} ({e.code}); skipped")
        return []


def _counted(lines: Iterable[str], counter: list[int]) -> Iterator[str]:
    for line in lines:
        counter[0] += 1
        yield line


def ingest(conn: sqlite3.Connection, groups: list[MotGroup], years: list[int] | None = None, refresh: bool = False,
           progress: Callable[[str], None] = print, base_url: str = BASE_URL, items: bool = True) -> dict:
    """Read every month of the given years that isn't already in the database with these groups: first the test
    results, then (with `items`) the failure and advisory items of the tests kept."""
    conn.executescript(SCHEMA)
    sig = signature(groups)
    totals = {"files": 0, "skipped": 0, "rows_read": 0, "rows_kept": 0, "items_kept": 0}
    years = years or DEFAULT_YEARS

    def fresh(key: str) -> bool:
        done = conn.execute("SELECT groups_sig FROM mot_files WHERE file = ?", (key,)).fetchone()
        return bool(done and done[0] == sig and not refresh)

    def record(key: str, read: int, kept: int, t0: float, what: str):
        conn.execute("INSERT OR REPLACE INTO mot_files VALUES (?,?,?,?,?)",
                     (key, sig, read, kept, datetime.now(timezone.utc).isoformat(timespec="seconds")))
        totals["files"] += 1
        totals["rows_read"] += read
        progress(f"{key}: {read:,} {what} read, {kept:,} kept ({time.time() - t0:.0f} s)")

    for year in years:
        for m in _months(base_url, "result", year, progress):
            key = f"{year}/{m.name.rsplit('/', 1)[-1]}"
            if fresh(key):
                totals["skipped"] += 1
                continue
            t0, read, kept = time.time(), [0], []
            for grp, row in filter_rows(_counted(stream_lines(m), read), groups):
                mileage = int(row[6]) if row[6].isdigit() else None
                kept.append((int(row[0]), grp, int(row[1]), row[2], row[4], row[5], mileage, row[9], row[11],
                             int(row[12]) if row[12].isdigit() else None, row[13], key))
            with conn:
                conn.execute("DELETE FROM mot_tests WHERE file = ?", (key,))
                conn.executemany("INSERT OR REPLACE INTO mot_tests VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", kept)
                record(key, read[0], len(kept), t0, "tests")
            totals["rows_kept"] += len(kept)
    # Rows of groups that no longer exist would otherwise linger.
    names = [g.name for g in groups]
    with conn:
        conn.execute(f"DELETE FROM mot_tests WHERE grp NOT IN ({','.join('?' * len(names))})", names)

    if items:
        load_lookups(conn, base_url, refresh=refresh)
        wanted = {r[0] for r in conn.execute("SELECT test_id FROM mot_tests")}
        for year in years:
            for m in _months(base_url, "item", year, progress):
                key = f"items/{year}/{m.name.rsplit('/', 1)[-1]}"
                if fresh(key):
                    totals["skipped"] += 1
                    continue
                t0, read, kept = time.time(), [0], []
                lines = _counted(stream_lines(m), read)
                first = next(lines, "")
                if first.split(",")[:3] != ITEM_HEADER[:3]:
                    raise RuntimeError(f"Unexpected item CSV header: {first[:200]!r}. DVSA may have changed the format.")
                for line in lines:
                    row = line.split(",", 5)
                    if len(row) < 5 or not row[0].isdigit() or int(row[0]) not in wanted:
                        continue
                    kept.append((int(row[0]), int(row[1]) if row[1].isdigit() else None, row[2], row[4] == "D", key))
                with conn:
                    conn.execute("DELETE FROM mot_items WHERE file = ?", (key,))
                    conn.executemany("INSERT INTO mot_items VALUES (?,?,?,?,?)", kept)
                    record(key, read[0], len(kept), t0, "items")
                totals["items_kept"] += len(kept)
        with conn:
            conn.execute("DELETE FROM mot_items WHERE test_id NOT IN (SELECT test_id FROM mot_tests)")
    return totals


def load_lookups(conn: sqlite3.Connection, base_url: str = BASE_URL, refresh: bool = False):
    """DVSA's names for each reason for rejection (rfr_id), for cars (class 4): the part ("Brake disc"), what's
    wrong with it, and the section of the test it's in ("Brakes")."""
    conn.executescript(SCHEMA)
    if not refresh and conn.execute("SELECT 1 FROM mot_rfr LIMIT 1").fetchone():
        return
    def table(name):
        with _get(f"{base_url}/{name}") as r:
            return list(csv.DictReader(io.TextIOWrapper(r, encoding="utf-8", errors="replace", newline="")))
    items = {r["test_item_id"]: r["item_name"] for r in table("dft_item_group_extract.csv") if r["test_class_id"] == "4"}
    rows = []
    for r in table("dft_item_detail_extract.csv"):
        if r["test_class_id"] != "4" or not r["rfr_id"].isdigit():
            continue
        rows.append((int(r["rfr_id"]), items.get(r["test_item_id"], ""), items.get(r["test_item_set_section_id"], ""),
                     r["rfr_desc"], r["rfr_advisory_text"] or r["rfr_desc"]))
    with conn:
        conn.execute("DELETE FROM mot_rfr")
        conn.executemany("INSERT OR REPLACE INTO mot_rfr VALUES (?,?,?,?,?)", rows)


# ------------------------------------------------------------------ the numbers

def tests(conn: sqlite3.Connection) -> pd.DataFrame:
    try:
        return pd.read_sql_query("SELECT grp, vehicle_id, test_date, test_type, result, mileage, first_use "
                                 "FROM mot_tests", conn)
    except Exception:  # noqa: BLE001 - no table yet
        return pd.DataFrame(columns=["grp", "vehicle_id", "test_date", "test_type", "result", "mileage", "first_use"])


def clean(df: pd.DataFrame) -> pd.DataFrame:
    """Tests with a believable odometer reading. A reading that a later test of the same car undercuts by more than
    a fifth is a typo (odometers don't go backwards that far), so it's dropped."""
    df = df[(df["mileage"] > 0) & (df["mileage"] <= MAX_MILES)].copy()
    df = df.sort_values(["grp", "vehicle_id", "test_date"])
    later_min = (df.iloc[::-1].groupby(["grp", "vehicle_id"])["mileage"].cummin().iloc[::-1])
    nxt = later_min.groupby([df["grp"], df["vehicle_id"]]).shift(-1)
    return df[~(nxt < 0.8 * df["mileage"])]


@dataclass
class Summary:
    overview: pd.DataFrame     # one row per group
    bands: pd.DataFrame        # first-test fail rate by mileage band
    highest: pd.DataFrame      # each car's highest reading, for histograms


def summarise(df: pd.DataFrame) -> Summary:
    df = clean(df)
    passed = df["result"].isin(["P", "PRS"])
    per_car = df.groupby(["grp", "vehicle_id"]).agg(highest=("mileage", "max"), first_use=("first_use", "first"))
    per_car["highest_pass"] = df[passed].groupby(["grp", "vehicle_id"])["mileage"].max()
    per_car = per_car.reset_index()
    per_car["age"] = (pd.to_datetime(df["test_date"]).max() - pd.to_datetime(per_car["first_use"], errors="coerce")
                      ).dt.days / 365.25

    rows = []
    for grp, g in per_car.groupby("grp"):
        row = {"group": grp, "cars": len(g), "median_age": g["age"].median(),
               "median": round(g["highest"].median()), "p90": round(g["highest"].quantile(0.9)),
               "p99": round(g["highest"].quantile(0.99)), "highest": g["highest"].max()}
        for t in THRESHOLDS:
            row[f"passed_{t // 1000}k"] = (g["highest_pass"] >= t).mean()
            row[f"n_{t // 1000}k"] = int((g["highest_pass"] >= t).sum())
        rows.append(row)
    overview = pd.DataFrame(rows)

    first = df[(df["test_type"] == "NT") & df["result"].isin(["P", "PRS", "F"])].copy()
    first["band"] = pd.cut(first["mileage"], BANDS, labels=BAND_LABELS, right=False)
    first["failed"] = first["result"].isin(["F", "PRS"])
    bands = (first.groupby(["grp", "band"], observed=False)
             .agg(tests=("failed", "size"), fail_rate=("failed", "mean")).reset_index())
    if not overview.empty:
        fail = first.groupby("grp")["failed"].mean()
        overview["fail_rate"] = overview["group"].map(fail)
    return Summary(overview, bands, per_car[["grp", "vehicle_id", "highest", "highest_pass", "age"]])


def summary(conn: sqlite3.Connection) -> Summary:
    return summarise(tests(conn))


def files_read(conn: sqlite3.Connection) -> pd.DataFrame:
    try:
        return pd.read_sql_query("SELECT file, rows_read, rows_kept, read_at FROM mot_files ORDER BY file", conn)
    except Exception:  # noqa: BLE001
        return pd.DataFrame(columns=["file", "rows_read", "rows_kept", "read_at"])


def report(s: Summary) -> str:
    if s.overview.empty:
        return "No MOT data yet. Run: python -m tracker mot"
    lines = [f"{'Group':<20} {'Cars':>7} {'Age':>5} {'Median':>8} {'90%':>8} {'Highest':>8}"
             f" {'>100k':>6} {'>150k':>6} {'>200k':>6} {'Fail':>5}"]
    for r in s.overview.sort_values("group").itertuples():
        lines.append(f"{r.group:<20} {r.cars:>7,} {r.median_age:>5.1f} {r.median:>8,.0f} {r.p90:>8,.0f} "
                     f"{r.highest:>8,.0f} {r.passed_100k:>6.1%} {r.passed_150k:>6.1%} {r.passed_200k:>6.1%}"
                     f" {r.fail_rate:>5.0%}")
    lines.append("")
    lines.append("Median/90%/Highest: each car's highest odometer reading. >100k etc: share of cars that passed an MOT "
                 "above that mileage. Fail: first tests failed. Age: median years since first use.")
    return "\n".join(lines)


# ------------------------------------------------------------------ what fails

def failure_reasons(conn: sqlite3.Connection, group: str, kind: str = "fail", top: int = 12) -> pd.DataFrame:
    """The commonest reasons a group's cars fail (kind "fail": F and PRS items) or get advisories ("advisory") at
    their first test of the year (not retests): how often, the typical mileage, and how often under and over 100k.
    Reasons are grouped by part and fault, so one fault on several wheels counts once per test."""
    codes = ("F", "P") if kind == "fail" else ("A",)
    text = "r.fail_text" if kind == "fail" else "r.advisory_text"
    try:
        df = pd.read_sql_query(
            f"SELECT DISTINCT t.test_id, t.mileage, r.section, r.item || ': ' || {text} AS reason "
            f"FROM mot_items i JOIN mot_tests t ON t.test_id = i.test_id JOIN mot_rfr r ON r.rfr_id = i.rfr_id "
            f"WHERE t.grp = ? AND t.test_type = 'NT' AND i.type IN ({','.join('?' * len(codes))})",
            conn, params=(group, *codes))
        base = pd.read_sql_query("SELECT test_id, mileage FROM mot_tests WHERE grp = ? AND test_type = 'NT' "
                                 "AND result IN ('P', 'PRS', 'F')", conn, params=(group,))
    except Exception:  # noqa: BLE001 - no item tables yet
        return pd.DataFrame(columns=["reason", "section", "share", "median_miles", "share_under_100k",
                                     "share_over_100k", "tests"])
    if df.empty or base.empty:
        return pd.DataFrame(columns=["reason", "section", "share", "median_miles", "share_under_100k",
                                     "share_over_100k", "tests"])
    under = max(int((base["mileage"] < 100_000).sum()), 1)
    over = max(int((base["mileage"] >= 100_000).sum()), 1)
    out = df.groupby(["reason", "section"]).agg(tests=("test_id", "nunique"), median_miles=("mileage", "median"),
                                                n_under=("mileage", lambda m: (m < 100_000).sum()),
                                                n_over=("mileage", lambda m: (m >= 100_000).sum())).reset_index()
    out["share"] = out["tests"] / len(base)
    out["share_under_100k"] = out["n_under"] / under
    out["share_over_100k"] = out["n_over"] / over
    out["median_miles"] = out["median_miles"].round()
    return (out.sort_values("tests", ascending=False).head(top)
            [["reason", "section", "share", "median_miles", "share_under_100k", "share_over_100k", "tests"]])


# ------------------------------------------------------------------ miles for age

QUANTILES = [i / 20 for i in range(1, 20)]   # 5% steps


def _ages(df: pd.DataFrame) -> pd.DataFrame:
    """Each car's latest believable reading and its age then, in years."""
    df = clean(df)
    df = df.sort_values("test_date").groupby(["grp", "vehicle_id"]).tail(1).copy()
    df["age"] = (pd.to_datetime(df["test_date"], errors="coerce")
                 - pd.to_datetime(df["first_use"], errors="coerce")).dt.days / 365.25
    return df[df["age"] > 0]


def mileage_by_age(df: pd.DataFrame, min_cars: int = 30) -> pd.DataFrame:
    """For each group and whole year of age (at its latest MOT), the spread of odometer readings: q05 ... q95 and
    the median miles a year. An age with fewer than `min_cars` cars borrows the years either side."""
    a = _ages(df)
    if a.empty:
        return pd.DataFrame(columns=["grp", "age", "cars", "miles_per_year"] + [f"q{int(q * 100):02d}" for q in QUANTILES])
    a["year"] = a["age"].round().astype(int)
    rows = []
    for grp, g in a.groupby("grp"):
        for age in range(max(1, g["year"].min()), g["year"].max() + 1):
            pool = g[g["year"] == age]
            width = 0
            while len(pool) < min_cars and width < 3:
                width += 1
                pool = g[(g["year"] - age).abs() <= width]
            if len(pool) < 10:
                continue
            row = {"grp": grp, "age": age, "cars": len(pool),
                   "miles_per_year": round(float((pool["mileage"] / pool["age"].clip(lower=1)).median()))}
            row.update({f"q{int(q * 100):02d}": round(float(pool["mileage"].quantile(q))) for q in QUANTILES})
            rows.append(row)
    return pd.DataFrame(rows)


class TypicalMileage:
    """What mileage is normal for a car of a given age, from the MOT records. For the price model (not used by it
    yet): `typical(group, age)` is the median miles for that age, e.g. to fill in an advert with no mileage."""

    def __init__(self, table: pd.DataFrame):
        self.table = table

    @classmethod
    def from_db(cls, conn: sqlite3.Connection) -> "TypicalMileage":
        return cls(mileage_by_age(tests(conn)))

    def _row(self, group: str, age: float) -> pd.Series | None:
        t = self.table[self.table["grp"] == group]
        if t.empty or age is None or age != age:
            return None
        return t.iloc[(t["age"] - age).abs().argmin()]

    def typical(self, group: str, age: float) -> float | None:
        r = self._row(group, age)
        return None if r is None else float(r["q50"])

    def percentile(self, group: str, age: float, miles: float) -> float | None:
        """Roughly what share of MOT'd cars of this age had fewer miles (0–100)."""
        r = self._row(group, age)
        if r is None or miles is None or miles != miles:
            return None
        qs = [float(r[f"q{int(q * 100):02d}"]) for q in QUANTILES]
        pct = [q * 100 for q in QUANTILES]
        if miles <= qs[0]:
            return 2.5
        if miles >= qs[-1]:
            return 97.5
        for (q0, p0), (q1, p1) in zip(zip(qs, pct), zip(qs[1:], pct[1:])):
            if q0 <= miles <= q1:
                return p0 if q1 == q0 else p0 + (p1 - p0) * (miles - q0) / (q1 - q0)
        return None


def group_for(car: str, fuel: str | None, groups: list[MotGroup]) -> str | None:
    """The MOT group of a tracked car; where it has more than one (Alpina B3/D3), the one for its fuel."""
    cands = [g for g in groups if car in (g.car, g.name)]
    if len(cands) <= 1:
        return cands[0].name if cands else None
    code = {"diesel": "DI", "petrol": "PE"}.get(str(fuel or "").strip().lower())
    match = [g for g in cands if g.fuel == code]
    return match[0].name if len(match) == 1 else None


def mileage_note(pct: float | None) -> str:
    if pct is None:
        return ""
    if pct >= 90:
        return f"High miles for its age (more than {pct:.0f}% of MOT'd cars)"
    if pct <= 10:
        return f"Low miles for its age (fewer than {100 - pct:.0f}% of MOT'd cars)"
    return f"Typical miles for its age ({pct:.0f}th percentile)"


def advert_mileage_percentiles(adverts: pd.DataFrame, typical: TypicalMileage, groups: list[MotGroup],
                               today: pd.Timestamp | None = None) -> pd.Series:
    """For adverts with car, year, fuel and last_mileage: where the mileage sits among MOT'd cars of that age
    (0–100), or NaN. A model year is taken as the middle of that year."""
    today = today or pd.Timestamp.now()
    now = today.year + (today.day_of_year - 1) / 365.25

    def one(r):
        grp = group_for(r.get("car"), r.get("fuel"), groups)
        if grp is None or pd.isna(r.get("year")) or pd.isna(r.get("last_mileage")):
            return float("nan")
        p = typical.percentile(grp, now - (float(r["year"]) + 0.5), float(r["last_mileage"]))
        return float("nan") if p is None else p

    return adverts.apply(one, axis=1) if not adverts.empty else pd.Series(dtype=float)


# ------------------------------------------------------------------ survival

def survival(df: pd.DataFrame) -> pd.DataFrame:
    """How many of each group are still on the road: cars MOT'd in the first ten months of one year, and the share of
    them back for an MOT the next year (a car that misses it has most likely been scrapped or laid up). By group
    and first-use year, for the two latest whole years in the data."""
    if df.empty:
        return pd.DataFrame(columns=["grp", "first_year", "tested", "back", "share_back", "year"])
    d = df.copy()
    d["date"] = pd.to_datetime(d["test_date"], errors="coerce")
    d["yr"] = d["date"].dt.year
    years = sorted(y for y, n in d.groupby("yr")["date"].agg(lambda s: s.dt.month.nunique()).items() if n == 12)
    if len(years) < 2:
        return pd.DataFrame(columns=["grp", "first_year", "tested", "back", "share_back", "year"])
    y1, y2 = years[-2], years[-1]
    first = d[(d["yr"] == y1) & (d["date"].dt.month <= 10)].groupby(["grp", "vehicle_id"])["first_use"].first()
    later = set(map(tuple, d[d["yr"] == y2][["grp", "vehicle_id"]].drop_duplicates().itertuples(index=False)))
    f = first.reset_index()
    f["first_year"] = pd.to_numeric(f["first_use"].str[:4], errors="coerce")
    f["back"] = [(g, v) in later for g, v in zip(f["grp"], f["vehicle_id"])]
    out = f.groupby(["grp", "first_year"]).agg(tested=("back", "size"), back=("back", "sum")).reset_index()
    out["share_back"] = out["back"] / out["tested"]
    out["year"] = y1
    return out


def survival_overall(s: pd.DataFrame) -> pd.DataFrame:
    if s.empty:
        return pd.DataFrame(columns=["grp", "tested", "back", "share_back"])
    o = s.groupby("grp")[["tested", "back"]].sum().reset_index()
    o["share_back"] = o["back"] / o["tested"]
    return o
