"""Strict robots.txt checks for every page the tracker loads.

Python's urllib.robotparser ignores the `*` and `$` wildcards that most sites use (for example
`Disallow: /*?page=`), so it would allow pages the site has asked crawlers to leave alone. This module
follows RFC 9309 instead:

- The group for our user agent is used if there is one, otherwise the `*` group. Groups with the same
  user agent are merged.
- `*` matches any run of characters and a trailing `$` anchors the end of the URL.
- The longest matching rule wins. If an Allow and a Disallow rule are the same length, Allow wins.
- Rules match the path plus the query string.

Where this is stricter than the RFC, it says so:
- A robots.txt that returns 401 or 403 is treated as "keep out of the whole site".
- A robots.txt that can't be fetched (network error or 5xx) is treated as "keep out of the whole site".
- So is a 429 (rate limited, or a bot checkpoint such as Vercel's, which Cazoo shows plain HTTP clients), and
  a 200 that is really an HTML page rather than a robots.txt file. Only a real 404-style "not found" means
  the site has no rules.
- Some sites (Cazoo) answer plain HTTP with a checkpoint but serve robots.txt to a browser. For those sites the
  tracker reads robots.txt in its own browser instead (SiteRules.robots_in_browser, see fetcher.py), and still
  keeps out if that doesn't give a real robots.txt either.
- Crawl-delay isn't in the RFC, but it is honoured when a site sets one.
"""
from __future__ import annotations

import logging
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urlparse

log = logging.getLogger("tracker")

# The product token we check rules for. The tracker is not a named bot, so the `*` group applies
# unless a site writes a group for this exact token.
USER_AGENT = "*"
FETCH_UA = "Mozilla/5.0 (compatible; car-price-tracker robots check)"


class RobotsRefused(RuntimeError):
    """robots.txt disallows a page we need, or couldn't be checked."""


@dataclass
class Rule:
    allow: bool
    pattern: str
    regex: re.Pattern = field(repr=False, default=None)

    def __post_init__(self):
        self.regex = _compile(self.pattern)

    def matches(self, target: str) -> bool:
        return bool(self.regex.match(target))


def _normalise(s: str) -> str:
    """Percent-encode consistently so '/caf%C3%A9' and '/café' compare equal. Keep reserved characters."""
    return quote(unquote(s), safe="/?&=*$:@!,;+-._~%#[]")


def _compile(pattern: str) -> re.Pattern:
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    body = ".*".join(re.escape(part) for part in _normalise(pattern).split("*"))
    return re.compile(body + ("$" if anchored else ""))


def looks_like_html(text: str) -> bool:
    head = text.lstrip()[:500].lower()
    return head.startswith(("<!doctype html", "<html")) or "<head" in head or "<body" in head


@dataclass
class RobotsTxt:
    rules: list[Rule]
    crawl_delay: float | None = None
    disallow_all: bool = False  # couldn't read the file, or the site refused access to it
    reason: str = ""
    status: int | None = None  # HTTP status of the robots.txt request, when it failed

    @classmethod
    def parse(cls, text: str, user_agent: str = USER_AGENT) -> "RobotsTxt":
        groups: list[tuple[list[str], list[Rule], float | None]] = []
        agents: list[str] = []
        rules: list[Rule] = []
        delay: float | None = None
        in_rules = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, _, value = line.partition(":")
            key, value = key.strip().lower(), value.strip()
            if key == "user-agent":
                if in_rules:  # a new group starts
                    groups.append((agents, rules, delay))
                    agents, rules, delay, in_rules = [], [], None, False
                agents.append(value.lower())
            elif key in ("allow", "disallow"):
                in_rules = True
                if not agents:
                    continue  # rules before any user-agent line belong to no group
                if value == "":
                    continue  # "Disallow:" with nothing means allow everything
                rules.append(Rule(allow=key == "allow", pattern=value if value.startswith(("/", "*")) else "/" + value))
            elif key == "crawl-delay":
                in_rules = True
                try:
                    delay = float(value)
                except ValueError:
                    pass
        if agents:
            groups.append((agents, rules, delay))

        token = user_agent.lower()
        chosen = [g for g in groups if token != "*" and any(a != "*" and a in token for a in g[0])]
        if not chosen:
            chosen = [g for g in groups if "*" in g[0]]
        merged_rules = [r for g in chosen for r in g[1]]
        delays = [g[2] for g in chosen if g[2] is not None]
        return cls(rules=merged_rules, crawl_delay=max(delays) if delays else None)

    def allowed(self, url: str) -> bool:
        if self.disallow_all:
            return False
        parts = urlparse(url)
        target = _normalise((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
        if target == "/robots.txt":
            return True
        best: Rule | None = None
        for rule in self.rules:
            if not rule.matches(target):
                continue
            length = len(_normalise(rule.pattern.rstrip("$")))
            if best is None:
                best = rule
                continue
            best_len = len(_normalise(best.pattern.rstrip("$")))
            if length > best_len or (length == best_len and rule.allow and not best.allow):
                best = rule
        return best is None or best.allow

    def blocking_rule(self, url: str) -> str | None:
        """The rule that blocks this URL, for error messages."""
        if self.disallow_all:
            return self.reason or "the whole site"
        parts = urlparse(url)
        target = _normalise((parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
        hits = [r for r in self.rules if not r.allow and r.matches(target)]
        return f"Disallow: {max(hits, key=lambda r: len(r.pattern)).pattern}" if hits else None


def fetch_robots(origin: str, timeout: float = 20) -> RobotsTxt:
    """Download and parse <origin>/robots.txt, failing closed."""
    url = origin.rstrip("/") + "/robots.txt"
    req = urllib.request.Request(url, headers={"User-Agent": FETCH_UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429):
            return RobotsTxt([], disallow_all=True, status=e.code,
                             reason=f"{url} returned {e.code}, so the site is treated as off-limits")
        if 400 <= e.code < 500:
            log.info("%s returned %s: the site has no robots.txt rules.", url, e.code)
            return RobotsTxt([])
        return RobotsTxt([], disallow_all=True, status=e.code, reason=f"{url} returned {e.code}, so it couldn't be checked")
    except OSError as e:
        return RobotsTxt([], disallow_all=True, reason=f"couldn't fetch {url} ({e}), so it couldn't be checked")
    return parse_body(text, url)


def parse_body(text: str, url: str) -> RobotsTxt:
    """A fetched robots.txt body. An HTML page (a bot check or error page served with 200) counts as unreadable."""
    if looks_like_html(text):
        return RobotsTxt([], disallow_all=True, reason=f"{url} returned a web page, not a robots.txt file, so it couldn't be checked")
    return RobotsTxt.parse(text)


class RobotsGate:
    """Checks every URL against its host's robots.txt. Each robots.txt is fetched once per run."""

    def __init__(self, fetch=fetch_robots):
        self._fetch = fetch
        self._cache: dict[str, RobotsTxt] = {}

    def robots_for(self, url: str) -> RobotsTxt:
        parts = urlparse(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._cache:
            self._cache[origin] = self._fetch(origin)
            r = self._cache[origin]
            if r.disallow_all:
                log.warning("robots.txt: %s", r.reason)
            else:
                log.info("robots.txt for %s: %s rules%s", origin, len(r.rules),
                         f", crawl-delay {r.crawl_delay:g}s" if r.crawl_delay else "")
        return self._cache[origin]

    def allowed(self, url: str) -> bool:
        return self.robots_for(url).allowed(url)

    def check(self, url: str) -> RobotsTxt:
        """Raise RobotsRefused if robots.txt disallows this URL."""
        robots = self.robots_for(url)
        if not robots.allowed(url):
            parts = urlparse(url)
            path = parts.path + (f"?{parts.query}" if parts.query else "")
            raise RobotsRefused(f"robots.txt on {parts.netloc} disallows {path} ({robots.blocking_rule(url)}). Not loading it.")
        return robots
