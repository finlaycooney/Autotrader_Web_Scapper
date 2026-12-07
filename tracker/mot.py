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


def ingest(conn: sqlite3.Connection, groups: list[MotGroup], years: list[int] | None = None, refresh: bool = False,
           progress: Callable[[str], None] = print, base_url: str = BASE_URL) -> dict:
    """Read every month of the given years that isn't already in the database with these groups."""
    conn.executescript(SCHEMA)
    sig = signature(groups)
    totals = {"files": 0, "skipped": 0, "rows_read": 0, "rows_kept": 0}
    for year in years or DEFAULT_YEARS:
        url = f"{base_url}/dft_test_result_extracts_{year}.zip"
        try:
            ms = members(url)
        except urllib.error.HTTPError as e:
            progress(f"{year}: no file at {url} ({e.code}); skipped")
            continue
        for m in ms:
            key = f"{year}/{m.name.rsplit('/', 1)[-1]}"
            done = conn.execute("SELECT groups_sig FROM mot_files WHERE file = ?", (key,)).fetchone()
            if done and done[0] == sig and not refresh:
                totals["skipped"] += 1
                continue
            t0, read, kept = time.time(), 0, []

            def counted(lines):
                nonlocal read
                for line in lines:
                    read += 1
                    yield line

            for grp, row in filter_rows(counted(stream_lines(m)), groups):
                mileage = int(row[6]) if row[6].isdigit() else None
                kept.append((int(row[0]), grp, int(row[1]), row[2], row[4], row[5], mileage, row[9], row[11],
                             int(row[12]) if row[12].isdigit() else None, row[13], key))
            with conn:
                conn.execute("DELETE FROM mot_tests WHERE file = ?", (key,))
                conn.executemany("INSERT OR REPLACE INTO mot_tests VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", kept)
                conn.execute("INSERT OR REPLACE INTO mot_files VALUES (?,?,?,?,?)",
                             (key, sig, read, len(kept), datetime.now(timezone.utc).isoformat(timespec="seconds")))
            totals["files"] += 1
            totals["rows_read"] += read
            totals["rows_kept"] += len(kept)
            progress(f"{key}: {read:,} tests read, {len(kept):,} kept ({time.time() - t0:.0f} s)")
    # Rows of groups that no longer exist would otherwise linger.
    names = [g.name for g in groups]
    with conn:
        conn.execute(f"DELETE FROM mot_tests WHERE grp NOT IN ({','.join('?' * len(names))})", names)
    return totals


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
