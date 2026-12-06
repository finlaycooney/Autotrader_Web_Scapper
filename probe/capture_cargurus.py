"""Save raw HTML of CarGurus UK results pages for building an adapter.
Every URL is checked against robots.txt first (tracker/robots.py); disallowed URLs are skipped.
CarGurus answers plain HTTP with a bot checkpoint, so robots.txt is read in the browser (robots_in_browser).
Never loads advert (/details/) pages or page 2+.

Run from the repo root:
  .venv/bin/python probe/capture_cargurus.py                 # the default model pages
  .venv/bin/python probe/capture_cargurus.py name=URL ...    # extra pages, saved as cargurus_<name>.html
"""
import json
import sys
import time
from pathlib import Path
from urllib.parse import urljoin

sys.path.insert(0, ".")
from bs4 import BeautifulSoup

import auto_trader as at
from tracker import config
from tracker.fetcher import BrowserFetcher
from tracker.robots import RobotsRefused
from tracker.sites.base import SiteRules

BASE = "https://www.cargurus.co.uk"
DEFAULT = {
    "db9": BASE + "/Cars/l-Used-Aston-Martin-DB9-d2870",
    "mx5_nc": BASE + "/Cars/l-Used-Mazda-MX-5-2005-2014-mg160",
    "audi_s4": BASE + "/Cars/l-Used-Audi-S4-d2843",
    "bmw_alpina_b3": BASE + "/Cars/l-Used-BMW-Alpina-B3-d6190",
    "alpina": BASE + "/Cars/l-Used-Alpina-m336",
    "bmw_make": BASE + "/Cars/l-Used-BMW-m3",
}
# Never load these, whatever robots.txt says (our own extra caution).
NEVER = ("/details/", "page=", "/search?", "/Cars/inventorylisting/", "/Cars/api/")
MAX_LOADS = 25

fixtures = Path("tests/fixtures/sites")
links_dir = Path("probe/cargurus_links")
links_dir.mkdir(parents=True, exist_ok=True)

pages = dict(a.split("=", 1) for a in sys.argv[1:]) if len(sys.argv) > 1 else DEFAULT
cfg = config.load(Path.home() / "autotrader-scrapper" / "tracker.toml")  # read only, for [browser]
rules = SiteRules(base_url=BASE, terms="allowed", delay=8, jitter=4, max_page_loads=MAX_LOADS, robots_in_browser=True)
f = BrowserFetcher(rules, dict(cfg.browser))
log_path = Path("probe/cargurus_capture_log.jsonl")
try:
    for name, url in pages.items():
        if any(n in url for n in NEVER):
            print(name, "SKIPPED (on our never-load list)", url)
            continue
        entry = {"name": name, "url": url, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        try:
            html = f.get(url)
        except RobotsRefused as e:
            entry["robots"] = f"refused: {e}"
            print(name, "ROBOTS REFUSED", e)
        except at.BlockedError as e:
            entry["blocked"] = str(e)
            print(name, "BLOCKED - stopping", e)
            with log_path.open("a") as fh:
                fh.write(json.dumps(entry) + "\n")
            break
        else:
            if "<title>Verification Required</title>" in html[:3000]:
                # Fastly bot challenge (detect_block doesn't know it yet). Don't wait it out or retry: stop.
                entry["blocked"] = "Fastly 'Verification Required' challenge"
                print(name, "BOT CHALLENGE - stopping")
                with log_path.open("a") as fh:
                    fh.write(json.dumps(entry) + "\n")
                break
            (fixtures / f"cargurus_{name}.html").write_text(html, encoding="utf-8")
            soup = BeautifulSoup(html, "html.parser")
            links = []
            for a in soup.find_all("a", href=True):
                href = urljoin(url, a["href"])
                if href.startswith(BASE):
                    links.append({"href": href, "text": a.get_text(" ", strip=True)[:120],
                                  "robots_ok": f.allowed(href)})
            (links_dir / f"{name}.json").write_text(json.dumps(links, indent=1))
            entry.update(final_url=f.current_url, bytes=len(html),
                         title=soup.title.get_text(strip=True) if soup.title else None)
            print(name, len(html), "bytes", entry["title"])
        with log_path.open("a") as fh:
            fh.write(json.dumps(entry) + "\n")
finally:
    f.close()
    # Keep the robots.txt rules we were checked against, for the report.
    for origin, r in f.robots._cache.items():
        Path("probe/cargurus_robots_rules.txt").write_text(
            f"{origin} disallow_all={r.disallow_all} {r.reason}\n" +
            "\n".join(("Allow: " if x.allow else "Disallow: ") + x.pattern for x in r.rules) + "\n")
print("page loads:", f.loads)
