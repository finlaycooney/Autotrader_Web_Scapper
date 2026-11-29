"""Polite page fetching, shared by every site. Reuses the pacing, robots.txt and block checks in auto_trader.py."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import auto_trader as at

from .sites import SiteRules

log = logging.getLogger("tracker")


class RobotsRefused(RuntimeError):
    """robots.txt disallows the pages we need, or couldn't be checked."""


class BrowserFetcher:
    """Loads pages in a real browser with Selenium. One instance per site per run, so the page-load cap covers the run."""

    def __init__(self, rules: SiteRules, browser: dict):
        self.rules = rules
        self.browser = browser
        self.pacer = at.Pacer(rules.delay, rules.jitter, rules.max_page_loads)
        self._driver = None
        self._robots_checked = False

    @property
    def loads(self) -> int:
        return self.pacer.loads

    @property
    def current_url(self) -> str:
        return self._driver.current_url if self._driver else ""

    def check_robots(self, sample_url: str) -> None:
        if self._robots_checked:
            return
        try:
            crawl_delay = at.check_robots(self.rules.base_url, sample_url)
        except SystemExit as e:  # check_robots exits when the site is off-limits
            raise RobotsRefused(str(e)) from None
        if crawl_delay and crawl_delay > self.pacer.delay:
            self.pacer.delay = crawl_delay
        self._robots_checked = True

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

    def __init__(self, pages: dict[str, str], max_page_loads: int = 1000, redirects: dict[str, str] | None = None):
        self.pages = pages
        self.redirects = redirects or {}
        self.pacer = SimpleNamespace(loads=0, max_loads=max_page_loads)
        self.current_url = ""
        self.requested: list[str] = []

    @property
    def loads(self) -> int:
        return self.pacer.loads

    def get(self, url: str) -> str:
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
