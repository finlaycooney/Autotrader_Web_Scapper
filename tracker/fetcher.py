"""Polite page fetching, shared by every site. Every URL is checked against robots.txt before it's loaded.

Pacing and block detection come from auto_trader.py; robots.txt rules are read by tracker/robots.py."""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from types import SimpleNamespace

import auto_trader as at

from .robots import RobotsGate, RobotsRefused, RobotsTxt
from .sites import SiteRules

log = logging.getLogger("tracker")

__all__ = ["BrowserFetcher", "FakeFetcher", "RobotsRefused"]

# A normal browser User-Agent for the few JSON requests a site's own pages make (PistonHeads' "View more").
JSON_USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/131.0.0.0 Safari/537.36")


def http_get_json(url: str, headers: dict, timeout: float = 30) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": JSON_USER_AGENT, "Accept": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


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

    def get_json(self, url: str, headers: dict | None = None) -> dict:
        """A JSON request a site's own pages make (e.g. PistonHeads' "View more"). Checked against robots.txt and
        paced and counted like a page load. No cookies are sent. A 401/403/429 counts as a block."""
        self.check_robots(url)
        failures = 0
        while True:
            self.pacer.wait(failures)
            log.info("GET %s", url)
            try:
                return http_get_json(url, headers or {})
            except urllib.error.HTTPError as e:
                if e.code in (401, 403, 429):
                    raise at.BlockedError(f"HTTP {e.code} from {url}") from None
                failures += 1
                err = f"HTTP {e.code}"
            except (OSError, ValueError) as e:
                failures += 1
                err = str(e).splitlines()[0] if str(e) else type(e).__name__
            log.warning("Request failed (%s/%s) for %s: %s", failures, self.rules.max_retries, url, err)
            if failures >= self.rules.max_retries:
                raise at.SelectorError(f"{url} kept failing ({err}).")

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

    def get_json(self, url: str, headers: dict | None = None) -> dict:
        """Serves saved JSON (a dict, or text) from `pages`."""
        self.robots.check(url)
        if self.pacer.loads >= self.pacer.max_loads:
            raise at.LoadLimitReached(f"Reached the page-load cap ({self.pacer.max_loads}).")
        self.pacer.loads += 1
        self.requested.append(url)
        body = self.pages.get(url)
        if body is None:
            raise at.SelectorError(f"No saved response for {url}")
        return body if isinstance(body, dict) else json.loads(body)

    def close(self) -> None:
        pass
