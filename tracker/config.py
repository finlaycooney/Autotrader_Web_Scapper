"""Loads tracker.toml: sites and their terms status, saved searches, the watchlist and alerts."""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from .sites import ADAPTERS, SiteRules
from .sites.base import TERMS_STATUSES

DEFAULT_PATH = Path("tracker.toml")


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

    def search(self, name: str) -> dict:
        for s in self.searches:
            if s["name"] == name:
                return s
        raise ConfigError(f"No saved search called '{name}'. Saved searches: {[s['name'] for s in self.searches]}")


TRACKING_DEFAULTS = {"missing_after_runs": 2, "delisted_after_days": 7, "check_watched_missing": True}
ALERT_DEFAULTS = {
    "channel": "console",
    "events": ["price_drop", "target_hit", "delisted", "relisted", "new_listing"],
    "price_drop_scope": "watchlist",
    "min_drop_gbp": 1,
    "ntfy_server": "https://ntfy.sh",
    "ntfy_topic": "",
    "email_to": "",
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
        known = SiteRules.__dataclass_fields__
        sites[name] = SiteRules(**{k: v for k, v in raw.items() if k in known})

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
        searches.append(s)

    watchlist = []
    for w in data.get("watchlist") or []:
        if not w.get("url"):
            raise ConfigError("Each [[watchlist]] entry needs a url.")
        watchlist.append(dict(w))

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
    )
