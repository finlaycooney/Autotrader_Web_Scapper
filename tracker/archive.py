"""Raw page archive: a gzipped copy of every page and API answer a run loads, so parsers can be fixed and re-run
over past pages without loading anything from the site again.

Layout: <path>/<site>/<YYYY-MM-DD>/<HHMMSS>-<hash>.html.gz (or .json.gz), plus <path>/<site>/<YYYY-MM-DD>/index.jsonl
with one line per file: {"url", "file", "kind", "fetched_at"}. Turn it on with [archive] enabled = true.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import shutil
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("tracker")
_lock = threading.Lock()  # index.jsonl appends from parallel site threads


class ArchivingFetcher:
    """Wraps a fetcher (BrowserFetcher or FakeFetcher) and saves what it loads. Everything else passes through."""

    def __init__(self, inner, site: str, root: Path):
        self._inner, self._site, self._root = inner, site, Path(root)
        if hasattr(inner, "get_json"):  # only offer get_json where the inner fetcher has it (runner checks hasattr)
            self.get_json = self._get_json

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def get(self, url: str) -> str:
        html = self._inner.get(url)
        self._save(url, html, "html")
        return html

    def _get_json(self, url: str, headers: dict | None = None) -> dict:
        data = self._inner.get_json(url, headers)
        self._save(url, json.dumps(data), "json")
        return data

    def _save(self, url: str, text: str, kind: str) -> None:
        try:
            stamp = datetime.now(timezone.utc)
            day = self._root / self._site / stamp.strftime("%Y-%m-%d")
            day.mkdir(parents=True, exist_ok=True)
            name = f"{stamp:%H%M%S}-{hashlib.sha1(url.encode()).hexdigest()[:10]}.{kind}.gz"
            with gzip.open(day / name, "wt", encoding="utf-8") as f:
                f.write(text)
            line = json.dumps({"url": url, "file": name, "kind": kind, "fetched_at": stamp.isoformat(timespec="seconds")})
            with _lock, (day / "index.jsonl").open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError as e:  # a full disk mustn't stop the run
            log.warning("Archive: couldn't save %s: %s", url, e)


def wrap(fetcher, site: str, archive: dict):
    return ArchivingFetcher(fetcher, site, archive["path"]) if archive.get("enabled") else fetcher


def prune(archive: dict, today: date | None = None) -> int:
    """Delete day folders older than keep_days. Returns how many were removed."""
    if not archive.get("enabled") or not archive.get("keep_days"):
        return 0
    root = Path(archive["path"])
    if not root.exists():
        return 0
    cutoff = (today or date.today()) - timedelta(days=int(archive["keep_days"]))
    removed = 0
    for day in root.glob("*/*"):
        try:
            when = date.fromisoformat(day.name)
        except ValueError:
            continue
        if day.is_dir() and when < cutoff:
            shutil.rmtree(day, ignore_errors=True)
            removed += 1
    return removed


def pages(root: Path, site: str, day: str | None = None):
    """Yield (url, kind, fetched_at, text) for archived pages of a site, oldest first. For re-running parsers."""
    days = sorted((Path(root) / site).glob(day or "*"))
    for d in days:
        index = d / "index.jsonl"
        if not index.exists():
            continue
        for line in index.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            with gzip.open(d / entry["file"], "rt", encoding="utf-8") as f:
                yield entry["url"], entry["kind"], entry["fetched_at"], f.read()
