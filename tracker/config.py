"""Loads tracker.toml: sites and their terms status, saved searches, the watchlist and alerts."""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from . import cars as carmod
from .sites import ADAPTERS, SiteRules
from .sites.base import TERMS_STATUSES

DEFAULT_PATH = Path("tracker.toml")


# Browser capture (the Chrome extension). keep_other = false skips cars that aren't one of the tracked cars,
# unless they're already in the database (a watched car, or one a search found).
CAPTURE_DEFAULTS = {"keep_other": False}


class ConfigError(ValueError):
    pass


@dataclass
class Config:
    database: Path
    sites: dict[str, SiteRules]
    searches: list[dict]
    watchlist: list[dict]
    alerts: dict
    tracking: dict
    browser: dict
    path: Path | None = None
    email: dict = field(default_factory=lambda: dict(EMAIL_DEFAULTS))
    cars: list = field(default_factory=lambda: list(carmod.DEFAULT_CARS))
    capture: dict = field(default_factory=lambda: dict(CAPTURE_DEFAULTS))
    deals: dict = field(default_factory=dict)  # [deals] in tracker.toml; defaults are tracker.deals.DEFAULTS
    schedule: dict = field(default_factory=lambda: dict(SCHEDULE_DEFAULTS))
    archive: dict = field(default_factory=lambda: dict(ARCHIVE_DEFAULTS))
    mot_groups: list = field(default_factory=list)  # [[mot_groups]]: which DVSA MOT rows are which car (tracker/mot.py)

    def car(self, name: str | None):
        return carmod.by_name(self.cars, name)

    def search_cars(self, search: dict) -> list:
        """The cars a search keeps: `car = "..."` or `car = ["...", "..."]` (e.g. both generations of the 335i)."""
        names = search.get("car")
        names = [names] if isinstance(names, str) else names or []
        return [c for c in (self.car(n) for n in names) if c is not None]

    def search(self, name: str) -> dict:
        for s in self.searches:
            if s["name"] == name:
                return s
        raise ConfigError(f"No saved search called '{name}'. Saved searches: {[s['name'] for s in self.searches]}")


SCHEDULE_DEFAULTS = {
    "parallel_sites": 3,         # sites read at the same time, one browser each (each site still at its own pace)
    "default_every_hours": 0,    # searches without every_hours/every_days run at most this often (0: every run)
}
ARCHIVE_DEFAULTS = {
    "enabled": False,            # keep a gzipped copy of every page and API answer, so parsers can be re-run offline
    "path": "data/raw",
    "keep_days": 30,
}
TRACKING_DEFAULTS = {"missing_after_runs": 2, "delisted_after_days": 7, "check_watched_missing": True}
ALERT_DEFAULTS = {
    "channel": "console",
    "events": ["price_drop", "target_hit", "delisted", "relisted", "new_listing", "good_deal"],
    "price_drop_scope": "watchlist",
    "min_drop_gbp": 1,
    "ntfy_server": "https://ntfy.sh",
    "ntfy_topic": "",
    "email_to": "",
}
EMAIL_DEFAULTS = {
    "enabled": False,               # true: `python -m tracker run` also reads alert emails
    "backend": "imap",              # imap, gmail_api or files
    "imap_host": "imap.gmail.com",
    "imap_port": 993,
    "imap_user": "",
    "imap_password_env": "TRACKER_IMAP_PASSWORD",
    "imap_folder": "[Gmail]/All Mail",
    "gmail_credentials": "credentials.json",
    "gmail_token": "",              # default: gmail-token.json next to the database
    "files": [],
    "senders": ["autotrader.co.uk"],
    "exclude_senders": ["comms@info.autotrader.co.uk"],  # marketing newsletters
    "query": "",                    # extra Gmail search terms, e.g. 'subject:DB9'
    "lookback_days": 30,
    "search_name": "autotrader-alerts",
    "alert_new": True,
}
BROWSER_DEFAULTS = {"name": "firefox", "headless": True, "binary": ""}


def load(path: Path | str = DEFAULT_PATH) -> Config:
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"{path} not found. Copy tracker.example.toml to {path} and edit it.")
    with path.open("rb") as f:
        data = tomllib.load(f)
    return from_dict(data, path)


def from_dict(data: dict, path: Path | None = None) -> Config:
    base = path.parent if path else Path(".")
    sites: dict[str, SiteRules] = {}
    for name, raw in (data.get("sites") or {}).items():
        if name not in ADAPTERS:
            raise ConfigError(f"[sites.{name}]: no adapter for this site. Known sites: {', '.join(ADAPTERS)}")
        raw = dict(raw)
        terms = raw.get("terms", "unchecked")
        if terms not in TERMS_STATUSES:
            raise ConfigError(f"[sites.{name}] terms must be one of {TERMS_STATUSES}, not '{terms}'.")
        raw.setdefault("base_url", ADAPTERS[name].default_base_url)
        raw.setdefault("robots_in_browser", getattr(ADAPTERS[name], "robots_in_browser", False))
        known = SiteRules.__dataclass_fields__
        sites[name] = SiteRules(**{k: v for k, v in raw.items() if k in known})

    try:
        cars = carmod.load(data.get("cars"))
    except (TypeError, ValueError) as e:
        raise ConfigError(str(e)) from None
    from . import mot

    try:
        mot_groups = mot.load_groups(data.get("mot_groups"))
    except (TypeError, ValueError) as e:
        raise ConfigError(str(e)) from None

    searches = []
    names = set()
    for i, s in enumerate(data.get("searches") or []):
        s = dict(s)
        if not s.get("name"):
            raise ConfigError(f"Search #{i + 1} needs a name.")
        if s["name"] in names:
            raise ConfigError(f"Two searches are called '{s['name']}'.")
        names.add(s["name"])
        s.setdefault("site", "autotrader")
        if s["site"] not in sites:
            raise ConfigError(f"Search '{s['name']}' uses site '{s['site']}', which has no [sites.{s['site']}] section.")
        s.setdefault("max_pages", 5)
        s.setdefault("details", False)
        s.setdefault("alert_new", False)
        named = [x for key in ("car", "alert_car") for x in ([s[key]] if isinstance(s.get(key), str) else s.get(key) or [])]
        for name in named:
            if not carmod.by_name(cars, name):
                raise ConfigError(f"Search '{s['name']}' names car '{name}', which isn't a known car. "
                                  f"Known: {', '.join(c.name for c in cars)} (add others with [[cars]]).")
        if s.get("enabled", True) is False:
            continue  # kept in tracker.toml but not run, e.g. until its URL is filled in
        searches.append(s)

    watchlist = []
    for w in data.get("watchlist") or []:
        if not w.get("url"):
            raise ConfigError("Each [[watchlist]] entry needs a url.")
        watchlist.append(dict(w))

    email = {**EMAIL_DEFAULTS, **(data.get("email") or {})}
    for key in ("senders", "exclude_senders", "files"):
        if isinstance(email[key], str):
            email[key] = [email[key]]
    if email["backend"] not in ("imap", "gmail_api", "files"):
        raise ConfigError(f"[email] backend must be imap, gmail_api or files, not '{email['backend']}'.")
    if email["search_name"] in names:
        raise ConfigError(f"[email] search_name '{email['search_name']}' is also a [[searches]] name. Pick another.")

    db = Path(data.get("database", "data/cars.db"))
    return Config(
        database=db if db.is_absolute() else base / db,
        sites=sites,
        searches=searches,
        watchlist=watchlist,
        alerts={**ALERT_DEFAULTS, **(data.get("alerts") or {})},
        tracking={**TRACKING_DEFAULTS, **(data.get("tracking") or {})},
        browser={**BROWSER_DEFAULTS, **(data.get("browser") or {})},
        path=path,
        email=email,
        cars=cars,
        capture={**CAPTURE_DEFAULTS, **(data.get("capture") or {})},
        deals=dict(data.get("deals") or {}),
        schedule={**SCHEDULE_DEFAULTS, **(data.get("schedule") or {})},
        archive=_archive(data.get("archive") or {}, base),
        mot_groups=mot_groups,
    )


def _archive(raw: dict, base: Path) -> dict:
    out = {**ARCHIVE_DEFAULTS, **raw}
    p = Path(out["path"])
    out["path"] = p if p.is_absolute() else base / p
    return out
