# Autotrader UK scraper (upgraded)

An upgraded version of [Muneeb1030/Autotrader_Web_Scapper](https://github.com/Muneeb1030/Autotrader_Web_Scapper).
It drives Firefox (or Chrome) with Selenium through Autotrader UK search results and appends each listing to a CSV.

Check Autotrader's current terms of use before running it.

## What changed from the original

- **Save bug fixed.** The original's error handler overwrote the output filename, so every save after the first error failed.
- **Sturdier parsing.** Listings, titles, prices, year, mileage and fuel are found with layered selectors and text patterns instead of one generated CSS class. Ads are skipped, and finance figures like "£199 p/m" are not mistaken for prices.
- **Fails loudly.** If listings are found but no price, title or link can be read from any of them, or the page reports results but no cards are found, the run stops with exit code 3 and saves the page HTML to `debug/`. The original silently wrote an empty file.
- **More data.** Saves the listing URL and ID, the subtitle, the search it came from, the page number and a timestamp. Price, year and mileage are numbers.
- **Polite by default.**
  - It checks `robots.txt` first and refuses to run if the search path is disallowed.
  - It honours `Crawl-delay` when one is set.
  - It waits 6 to 10 seconds between pages by default.
  - It backs off exponentially on errors, up to 5 minutes.
  - It stops immediately with exit code 2 if it sees a block or bot-check page.
  - It stops after 300 page loads per run unless you raise `--max-page-loads`.
- **Safer output.** Rows are appended to a CSV after every page and de-duplicated by listing ID, so an interrupted run keeps its data, and re-running with the same `--output` skips listings it already has. Add `--xlsx` for an Excel copy at the end.
- **No double fetch.** Page 1 is no longer loaded twice per search.
- **Clearer setup.** There is a `requirements.txt`, command-line options, a log file (`scraper.log`) and offline tests.

## Setup

You need Python 3.9 or newer and Firefox. Selenium downloads the matching driver (geckodriver) on first run.

```bash
cd autotrader-scraper
python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

## Run

Start small to check the selectors still match the live site:

```bash
python auto_trader.py --makes Toyota --fuels Petrol --max-pages 2
```

Then widen it. For example, use every make in `make.json`, two fuel types, and an Excel copy:

```bash
python auto_trader.py --fuels "Petrol,Diesel" --xlsx
```

Searches come from `autotrader_config.csv` (`PostalCode,PageNumber,year-from,year-to`, one row per search area). The makes come from `make.json`, or from `--makes`.

| Option | Default | What it does |
| --- | --- | --- |
| `--makes` | all in `make.json` | Comma-separated makes, e.g. `"Toyota,Aston Martin"` |
| `--fuels` | all 9 | Comma-separated fuel types, e.g. `"Petrol,Petrol Hybrid"` |
| `--max-pages` | 100 | Result pages per search |
| `--max-page-loads` | 300 | Total page loads before the run stops |
| `--delay` / `--jitter` | 6 / 4 | Wait at least `delay` plus a random 0 to `jitter` seconds between pages |
| `--output` | `output/autotrader_<time>.csv` | CSV to append to; reuse it to resume |
| `--xlsx` | off | Also write an Excel copy |
| `--browser` | `firefox` | Or `chrome` |
| `--headless` | off | No browser window |
| `--save-empty` | off | Save the HTML of searches that return nothing, for debugging |

Exit codes: 0 means it finished or hit the page-load cap, 1 means repeated load errors, 2 means it was blocked, 3 means the page layout changed, and 130 means you interrupted it.

## When the layout changes

If it stops with "Autotrader has probably changed its page layout", open the HTML file it saved in `debug/` in a browser, or inspect a live listing. Then update the selector lists near the top of `auto_trader.py`: `CARD_SELECTORS`, `TITLE_SELECTORS`, `PRICE_SELECTORS` and `SPECS_SELECTORS`.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests
```

The tests cover parsing on sample pages, fail-loudly behaviour, block detection, URL building, de-duplication and the page-load cap. They don't contact Autotrader.
