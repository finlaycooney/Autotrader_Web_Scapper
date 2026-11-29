"""Polite page fetching, shared by every site. Every URL is checked against robots.txt before it's loaded.

Pacing and block detection come from auto_trader.py; robots.txt rules are read by tracker/robots.py."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import auto_trader as at

from .robots import RobotsGate, RobotsRefused, RobotsTxt
from .sites import SiteRules

log = logging.getLogger("tracker")

__all__ = ["BrowserFetcher", "FakeFetcher", "RobotsRefused"]


class BrowserFetcher:
    """Loads pages in a real browser with Selenium. One instance per site per run, so the page-load cap covers the run."""

    def __init__(self, rules: SiteRules, browser: dict, robots: RobotsGate | None = None):
        self.rules = rules
        self.browser = browser
        self.pacer = at.Pacer(rules.delay, rules.jitter, rules.max_page_loads)
        self.robots = robots or RobotsGate()
        self._driver = None

    @property
    def loads(self) -> int:
        return self.pacer.loads

    @property
    def current_url(self) -> str:
        return self._driver.current_url if self._driver else ""

    def allowed(self, url: str) -> bool:
        """Whether robots.txt lets us load this URL (fetches robots.txt the first time a host is seen)."""
        return self.robots.allowed(url)

    def check_robots(self, url: str) -> None:
        robots = self.robots.check(url)  # raises RobotsRefused
        if robots.crawl_delay and robots.crawl_delay > self.pacer.delay:
            log.info("Using robots.txt crawl-delay of %gs.", robots.crawl_delay)
            self.pacer.delay = robots.crawl_delay

    def get(self, url: str) -> str:
        self.check_robots(url)
        if self._driver is None:
            self._driver = at.make_driver(self.browser["name"], self.browser["headless"], self.browser.get("binary") or None)
        return at.fetch_page(self._driver, self.pacer, url, self.rules.max_retries)

    def close(self) -> None:
        if self._driver is not None:
            try:
                self._driver.quit()
            except Exception:
                pass
            self._driver = None


class FakeFetcher:
    """Serves saved HTML instead of the live site. Used by the tests and for trying the tracker offline."""

    def __init__(self, pages: dict[str, str], max_page_loads: int = 1000, redirects: dict[str, str] | None = None,
                 robots_txt: dict[str, str] | None = None):
        """robots_txt maps an origin like 'https://www.example.com' to that site's robots.txt text."""
        self.pages = pages
        self.redirects = redirects or {}
        self.robots = RobotsGate(fetch=lambda origin: RobotsTxt.parse((robots_txt or {}).get(origin, "")))
        self.pacer = SimpleNamespace(loads=0, max_loads=max_page_loads)
        self.current_url = ""
        self.requested: list[str] = []

    @property
    def loads(self) -> int:
        return self.pacer.loads

    def allowed(self, url: str) -> bool:
        return self.robots.allowed(url)

    def get(self, url: str) -> str:
        self.robots.check(url)
        if self.pacer.loads >= self.pacer.max_loads:
            raise at.LoadLimitReached(f"Reached the page-load cap ({self.pacer.max_loads}).")
        self.pacer.loads += 1
        self.requested.append(url)
        self.current_url = self.redirects.get(url, url)
        html = self.pages.get(url, "<html><body><p>Page not found</p></body></html>")
        marker = at.detect_block(html)
        if marker:
            raise at.BlockedError(f"Page looks like a block or bot check ('{marker}'): {url}")
        return html

    def close(self) -> None:
        pass
