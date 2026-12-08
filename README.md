# Autotrader UK scraper (upgraded)

An upgraded version of [Muneeb1030/Autotrader_Web_Scapper](https://github.com/Muneeb1030/Autotrader_Web_Scapper).
It drives Firefox (or Chrome) with Selenium through Autotrader UK search results and appends each listing to a CSV.

Check Autotrader's current terms of use before running it.

It also includes a **price tracker** that records saved searches and watched cars over time, with a dashboard. See [Price tracker and dashboard](#price-tracker-and-dashboard).

## What changed from the original

- **Save bug fixed.** The original's error handler overwrote the output filename, so every save after the first error failed.
- **Sturdier parsing.** Listings, titles, prices, year, mileage and fuel are found with layered selectors and text patterns instead of one generated CSS class. Ads are skipped, and finance figures like "£199 p/m" are not mistaken for prices.
- **Fails loudly.** If listings are found but no price, title or link can be read from any of them, or the page reports results but no cards are found, the run stops with exit code 3 and saves the page HTML to `debug/`. The original silently wrote an empty file.
- **More data.** Saves the listing URL and ID, the subtitle, the search it came from, the page number and a timestamp. Price, year and mileage are numbers. It also saves full service history (Y/N), write-off category, previous owners, seller type, and seller location and distance (see [Fields](#fields)).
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
| `--details` | off | Visit listing pages to fill service history, write-off, owners and seller type |
| `--save-empty` | off | Save the HTML of searches that return nothing, for debugging |

Exit codes: 0 means it finished or hit the page-load cap, 1 means repeated load errors, 2 means it was blocked, 3 means the page layout changed, and 130 means you interrupted it.

## Fields

| Column | Values | Notes |
| --- | --- | --- |
| `listing_id`, `url` | e.g. `202611010000001` | Link to the listing page |
| `title`, `subtitle` | text | |
| `price_gbp`, `year`, `mileage` | numbers | Finance figures such as "£199 p/m" are ignored |
| `fuel_type` | e.g. `Petrol Hybrid` | |
| `full_service_history` | `Y`, `N` or blank | `Y` when the listing says "full service history" or FSH. `N` when it says part or no history, or when `--details` checked the page and found no mention |
| `write_off_category` | `Cat A/B/C/D/N/S`, `None declared` or blank | `None declared` means the listing page was checked and showed no category. It is not a history check |
| `previous_owners` | number or blank | |
| `seller_type` | `Dealer`, `Private` or blank | |
| `seller_location`, `distance_miles` | e.g. `Watford`, `12` | Distance from the search postcode |
| `details_checked` | `Y` / `N` | Whether the listing page was visited |

Blank means "not shown on the search card". Search cards often leave out service history, owners and write-off status. Add `--details` to visit each new listing's page and fill in the gaps.

### Cost of `--details`

Each listing page counts as one page load and uses the same delay and cap as results pages, so a results page costs 1 load plus 1 per listing that is missing something.

- **Without `--details`:** the default 300-load run covers about 300 results pages.
- **With `--details`:** it covers about 300 listings in total.

Either way, a 300-load run takes about 40 to 50 minutes at the default 6 to 10 second delay. Use `--max-page-loads` to choose the budget, and narrow the search (one make, a postcode, year range) when using `--details`.

## When the layout changes

If it stops with "Autotrader has probably changed its page layout", open the HTML file it saved in `debug/` in a browser, or inspect a live listing. Then update the selector lists near the top of `auto_trader.py`: `CARD_SELECTORS`, `TITLE_SELECTORS`, `PRICE_SELECTORS` and `SPECS_SELECTORS`. For the extra fields, update the text patterns (`FSH_RE`, `WRITE_OFF_RE`, `OWNERS_RE` and the others below them). The `--details` mode stops with exit code 3 if 10 listing pages in a row show none of these fields.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests
```

The tests cover parsing on sample search and listing pages, the extra fields, fail-loudly behaviour, block detection, URL building, de-duplication and the page-load cap. They don't contact Autotrader.

## Price tracker and dashboard

`auto_trader.py` makes one-off CSV exports. The `tracker` package re-runs saved searches on a schedule, keeps every price it sees in a SQLite database (`data/cars.db`), and shows the history in a Streamlit dashboard.

### Set up

```bash
pip install -r requirements.txt
cp tracker.example.toml tracker.toml
```

Edit `tracker.toml`:

- **`[sites.autotrader] terms`** starts as `"unchecked"`, and the tracker refuses to run a site until it says `"allowed"`. Read the site's terms of use first.
- **`[[searches]]`** are the searches to re-run. The example tracks the Aston Martin DB9. You can set filters (`make`, `model`, `postcode`, `year_from`, `price_to`, `max_mileage` and so on) or paste a search URL from your browser as `url`, which is the most reliable option. Only `postcode`, `make`, `fuel` and the year filters have been used against the live site so far.
- **Tracked cars.** Ten are built in (`tracker/cars.py`): the **Aston Martin DB9**, the **BMW 335i (E90)** (2006-2012 E90 saloon and E91 Touring, N54/N55), the **BMW 335i (F30)** (2012-2016 saloon, Touring and Gran Turismo; 335d, Coupe and Convertible left out, so older E90/E92 335is don't get in), the **Alpina B3/D3** (every generation up to the F30/F31: E36, E46, E90 and F30, but not the 2019-on G20/G21), the **Audi S4 (B8)** (2009-2016 B8 and B8.5, 3.0 supercharged V6, saloon and Avant; older S4s, the RS4 and the later B9 left out), the **Mazda MX-5 (NC)** (2005-2015 third generation, 1.8 and 2.0, soft top and Roadster Coupe; the NA, NB and ND left out), the **Mazda MX-5 (NB)** (1998-2005 second generation, 1.6 and 1.8), the **Mazda RX-8** (2003-2012), the **Volvo D4** (the 2.0 diesel in every model, 2010-2021, split by model) and the **Mazda 6** (every generation from 2002, petrol and diesel, saloon, hatchback and estate). Set `car = "BMW 335i (F30)"` on a search and only adverts that pass that car's rules are recorded; `car = ["BMW 335i (F30)", "BMW 335i (E90)"]` keeps either. Add `match_title = false` where the site's own model filter is enough and its card titles leave the model out. Change a car's rules, or add a car, with `[[cars]]` (see `tracker.example.toml`). A search with `enabled = false` stays in the file but isn't run.
- **`[[watchlist]]`** lists specific cars by advert URL, with an optional `target_price`.
- **`[alerts]`** chooses where alerts go: `console`, `ntfy` (free phone push), `email` or `none`.

Run every command from this folder.

### Commands

| Command | What it does |
| --- | --- |
| `python -m tracker run` | Runs every saved search, then checks watched cars that the searches didn't show, then sends alerts |
| `python -m tracker run --search aston-martin-db9 --show-browser` | One search, with the browser visible |
| `python -m tracker watch add <advert URL> --target 30000` | Watch a car. It's checked on every run, even if no search shows it |
| `python -m tracker watch list` / `watch remove <URL>` | Show or remove watched cars |
| `python -m tracker capture` | Records cars from the pages you open in Chrome, via the browser extension (see below) |
| `python -m tracker import <file>` | Imports captures exported from the extension |
| `python -m tracker deals` | The cars for sale with the best deal scores (`--car "Mazda MX-5 (NC)"` for one car) |
| `python -m tracker evaluate` | How accurate the expected price is: each car priced by a model fitted without it, per car and overall, against a naive median guess. `--time-split` predicts newer adverts from older ones; `--min-price 500` leaves out misread prices; `--csv` saves every prediction |
| `python -m tracker mot` | How many miles each tracked car reaches, from DVSA's anonymised MOT results (open data, OGL v3.0). Streams 2024 and 2025 (about 4.8 GB of results and 4.4 GB of failure items a year, roughly 25 minutes the first time) and keeps only the tracked cars' tests and their failure/advisory items (about 70 MB). The page shows what fails on each car, typical miles for age (and a **Miles for age** column on the Market table), and how many cars come back for their next MOT. Months already read are skipped, so re-run it when DVSA adds a year (`--year 2026`). `--report` just prints the numbers. Groups: `[[mot_groups]]`, see `tracker/mot.py`. Shown on the dashboard's **MOT mileage** page |
| `python -m tracker mot-history REG` | One car's full MOT record from DVSA's MOT History API: mileage at every test, fails and advisories, with warnings for a reading lower than an earlier one, gaps of over 14 months, and advisories repeated 3+ times. `--watchlist` checks every watched car whose reg is known. Needs a free API key (see `tracker/mot_history.py`); answers are kept for 30 days and shown on Car detail |
| `python -m tracker details` | Opens the advert page of cars already tracked that have no service history, owners or write-off status yet, once each (`--limit 40` pages per site by default, `--site`, `--search`). Only on sites with `allow_details = true` and pages robots.txt allows |
| `python -m tracker status` | What's tracked and how the last runs went |
| `python -m tracker probe pistonheads-db9-coupe` | Loads page 1 of one saved search, saves the HTML to `debug/`, and lists what it read. Stores nothing. Use it to check a new site or after a layout change |
| `python -m tracker demo` | Builds `data/demo.db` with made-up DB9 history across several sites, to try the dashboard |

Exit codes match `auto_trader.py` (0 fine, 1 errors, 2 blocked, 3 layout changed), plus 4 when a site's terms aren't marked allowed.

### Dashboard

```bash
streamlit run dashboard.py                        # the database in tracker.toml
streamlit run dashboard.py -- --db data/demo.db   # or any other database
```

It opens at http://localhost:8501 and has six pages. The **Car** picker at the top of the sidebar chooses which car every page shows (DB9, 335i, Alpina B3/D3, "Other" for adverts that match none of them, or all cars). Cars from a search that names a `car` are filed under it; cars from Autotrader alert emails and the browser extension are sorted by their title.

- **Watchlist:** a card per watched car with its price, change, days listed and a small price chart.
- **Car detail:** the price-over-time chart, with Previous and Next buttons to cycle through the watchlist, a search, every car for sale or the cars that have gone. You can watch a car and set a target price here.
- **Market:** for one search, price against mileage, the median asking price over time, and a sortable table of cars.
- **Charts:** the whole market across every site and search, with filters for search, model or variant text, sites, model years, and whether to include cars that have gone. Totals at the top count a car advertised on two sites once. Hover any dot for the car; click it to open the advert or its Car detail page. Charts:
  - price against mileage, shaded by model year
  - price by model year and version, with a median line each: Coupe and Volante for the DB9, M Sport or not and Saloon, Touring or GT for the 335i, and model and generation for the Alpinas (B3 E90, B3 F30, D3 F30, ...)
  - dealer and private asking prices
  - the spread of asking prices on a chosen date (default today), with an optional second date to compare
  - how far each car's asking price sits above or below what similar cars ask, allowing for year, Coupe or Volante, and mileage where enough cars have one. Each car is left out of its own estimate, and whiskers show how sure it is
  - the premium for full service history, 3 or fewer owners and no Cat (write-off) history, after allowing for year, body and mileage, with a 95% range and the number of cars on each side. These fields come from advert pages, so they fill in only for searches with `details = true`
  - cars for sale and median asking price on each site

  Each chart is one entry in `CHARTS` in `tracker/charts.py`, so new ones slot in without touching the page.
- **Changes:** new listings, price drops and rises, cars that left a search, probably sold, and relisted.
- **Runs:** each run's page loads, cars seen and errors, so you can see if the scraper broke or was blocked.

### Deal score

Every car for sale gets a deal score: roughly how many pounds under a fair price it is.

    deal score = fair price - asking price + negotiation room - known costs

- **Fair price** starts from the expected price: a model fitted on the other cars of the same tracked car that are for sale, allowing for year, version (Coupe/Volante, NC1/NC2/NC3 and body, B3/D3 and generation, and so on) and mileage. Each car is left out of its own fit. It's then moved up for full service history or few owners, and down without them, but only once enough cars show a premium clearly above zero.
- **Negotiation room** (`room_pct`, 4% by default) is added for cars that look ready to move: listed 60+ days at a dealer or 30+ days privately, cut twice or more, or relisted.
- **Known costs**: with `ulez = true`, a diesel built before 2015 (before Euro 6) loses `ulez_penalty_gbp` (£1,500), since driving it in London's ULEZ costs £12.50 a day. Petrol cars before 2006 and 2015 diesels are flagged "Check ULEZ".
- Cars with a write-off category (Cat S/N) are scored but marked and never alerted.
- With fewer than `min_comparables` (8) cars to compare with, the score is left blank.

The Market page shows the score, fair price and notes for each car, best first. After each run, a car that scores at least `alert_min_gbp` (£1,000) and `alert_min_pct` (8%) sends a **Good deal** alert, once per asking price. Good-deal alerts are sent even if `[alerts] events` doesn't list `good_deal`; set `alert = false` under `[deals]` to stop them. All of these settings go under `[deals]` in tracker.toml (see tracker.example.toml).

Service history, owners and write-off status come from advert pages, which are only read for new cars on searches with `details = true`. Run `python -m tracker details` once to fill them in for cars already tracked.

### Reference searches (data for the price model)

A search with `reference = true` collects similar cars, such as every F30 3 Series or every V8 Vantage, so the price model can later learn from thousands of cars rather than a few dozen. These cars and their price history are stored like any other, but they stay off the dashboard, deal scores, the Changes page and alerts. The exception is a reference car that turns out to be one of your tracked cars, such as a 335i found by the all-3-Series search: that is shown like any other find. `alert_car = "Volvo D4"` on a reference search also sends new-car alerts for that car (with `alert_new = true`). Reference searches run after the tracked ones on each site, so if the site's `max_page_loads` runs out, it is their pages that are left for the next run. `every_days = N` runs a search at most every N days. `python -m tracker status` shows how many reference cars there are. Examples are in tracker.example.toml.

Throughput is limited by politeness rather than by code. Every page is checked against robots.txt, and each site's `delay`, `jitter` and `max_page_loads` apply. At 8 to 12 seconds a page, 150 PistonHeads pages take about 25 minutes, or about 2,400 adverts.

### Collecting more often

The tracker can run every hour instead of once a day, reading more in total without loading any one site harder:

- **Sites run side by side.** Each site gets its own browser and database connection, and up to `[schedule] parallel_sites` (3) run at once. Each still keeps its own delay, robots.txt rules and caps.
- **Only what's due.** On a search, `every_hours = N` (or `every_days = N`) sets how often it's read in full. `quick_every_hours = N` adds quick checks in between: page 1 onwards until a page has no new cars, at most `quick_max_pages` (3) pages, never marking cars missing. If the site can sort newest first, paste that search URL as `quick_url`. `[schedule] default_every_hours` covers searches with neither setting.
- **Daily page budgets.** `daily_page_loads` on a site caps the pages it sees in any 24 hours. Each run uses what's left.
- **No overlaps.** A run that starts while the last one is still going skips itself.
- **Raw page archive.** With `[archive] enabled = true`, every page and API answer is kept gzipped under `data/raw/<site>/<date>/` for `keep_days`, so parsers can be fixed and re-run over past pages (`tracker.archive.pages()`) without loading anything again.

On a Mac, `scripts/macos/collect-agent.sh install` runs `python -m tracker run` every hour. Remove the old daily agent once the hourly one works. The Mac has to be awake for runs to happen.

### How tracking works

- Each car seen adds an observation when its price or mileage changes. `last_seen` is updated on every run.
- If a car isn't in a search's results for 2 complete runs in a row, it's marked **missing**. After 7 days missing it's **probably sold** (`delisted`). A run that stops early, for example at the page-load cap, doesn't count against any car.
- Watched cars that a search didn't show get a direct visit to their advert, so a car that's still for sale but outside your filters isn't reported as sold.
- If a new advert matches a car that went missing (same make, model, year, fuel and seller town, mileage within 500), it's linked to the same car and reported as **relisted**. If a site shows the registration or VIN, that is used instead. Two live adverts on one site are never merged.
- Both thresholds are set under `[tracking]` in `tracker.toml`.

### Autotrader alert emails

Autotrader's robots.txt blocks its search and listing pages, so the tracker doesn't load them. Instead it reads the alert emails Autotrader sends for a saved search (new cars, price drops) and records those cars in the same database, so they appear in the dashboard and alerts like any other source. It never requests anything from autotrader.co.uk and never follows the links in the emails. The mailbox is opened read-only: nothing is marked read, moved or deleted.

1. On autotrader.co.uk, save a search (for example Aston Martin DB9) and turn on email alerts for it. Save one per car you track (for the BMWs: BMW 3 Series 335i, 2012-2016; Alpina B3 and D3, up to 2019; Audi S4, 2009-2016; and Mazda MX-5, 1998-2015; and Mazda RX-8). The tracker sorts the cars in the emails by their titles, so one `[email]` section covers every saved search.
2. Add an `[email]` section to `tracker.toml` (see `tracker.example.toml`) and pick a way to read your mail:
   - **IMAP** (default, nothing extra to install). For Gmail, turn on 2-Step Verification, create an app password at https://myaccount.google.com/apppasswords, and store it. On a Mac, put it in your Keychain so the daily scheduled run can read it: `security add-generic-password -s cartracker-imap -a you@example.com -w` (it asks for the password; use your `imap_user` as `-a`). Elsewhere, set it in the environment: `export TRACKER_IMAP_PASSWORD='abcd efgh ijkl mnop'`. On a Google Workspace account, the admin has to allow IMAP and app passwords.
   - **Gmail API** (`backend = "gmail_api"`), if app passwords aren't available. Run `pip install -r requirements-gmail.txt`, create a Desktop OAuth client in Google Cloud Console with the Gmail API enabled, and save its JSON as `credentials.json` in the repository folder. The first run opens a browser to sign in; the read-only token is saved as `data/gmail-token.json`.
3. Check what the emails contain without saving anything: `python -m tracker email --dry-run`
4. Record them: `python -m tracker email`. With `enabled = true` under `[email]`, `python -m tracker run` does this too, so the daily schedule covers it.

You can also test on saved emails: `python -m tracker email --file path/to/alert.eml --dry-run`.

What emails can't give you: a car only gets a new price point when Autotrader emails about it, so the history is as detailed as the alerts. Emails don't say when a car is sold, so email-only cars stay "for sale" in the dashboard; check the "last seen" date. Fields an alert doesn't show (often service history, owners, write-off category, registration) stay blank.

Autotrader's current "Brand-new adverts that match your saved search" emails send every link through a click tracker, so they carry no listing ID, and their cards show only the title, price, mileage, gearbox and fuel (no year, location or seller). The tracker keys each of those cars by its photo (the same car keeps the same photo in later emails, so its price history still builds up), or by title and mileage when there's no photo. Its link in the dashboard is the email's tracker link, which may stop working after a while. These cars aren't matched up with the same car captured by the browser extension, so a car can appear once from each.

### Run it every day

The computer needs to be on at the scheduled time.

**Mac or Linux (cron):** run `crontab -e` and add a line like this, which runs at 7:30 every morning:

```
30 7 * * * cd /path/to/Autotrader_Web_Scapper && /path/to/venv/bin/python -m tracker run >> tracker-cron.log 2>&1
```

**Windows (Task Scheduler):** create a basic task that runs daily. Set the program to `C:\path\to\venv\Scripts\python.exe`, the arguments to `-m tracker run`, and "Start in" to the repository folder.

### Sites

| Site | Name in `tracker.toml` | What it reads |
| --- | --- | --- |
| Autotrader | `autotrader` | Search results and adverts. Its robots.txt currently disallows both, so the tracker won't load them |
| PistonHeads | `pistonheads` | Search results (`/buy/search`) and adverts (`/buy/listing/...`) |
| Collecting Cars | `collectingcars` | Live auctions (`/buy?query=db9`, price is the current bid) and results (`stage = "sold"`, `/sold?query=db9`). Many sold prices need a sign-in and are stored without a price |
| Car & Classic | `carandclassic` | Classifieds and auctions. Blocked: its robots.txt answers 403 behind a bot check, so the tracker loads nothing there and the search is skipped each run |
| Parkers | `parkers` | Dealer cars for sale (`/<make>/<model>/for-sale/`). robots.txt blocks the adverts and the full results list, so only the cars on the model page are read (12 of 18 DB9s today), and cars that drop off it aren't marked missing. Its valuations aren't adverts, so they aren't tracked |
| Nicholas Mee | `nicholasmee` | The stock page. robots.txt disallows its search, so that isn't used. The page loads more cars with a button the tracker doesn't press, so it may only see the first few |
| McGurk | `mcgurk` | The stock page, and `stock = "sold"` for the recently-sold pages, which show sold prices |
| Chiltern Aston Centre | `chilternaston` | The stock page. "Deposit Taken" cars are kept, with no price |
| Just Astons | `justastons` | The stock page. Sold cars are left out |
| AA Cars | `theaa` | Model pages (`/used-cars/bmw/alpina`, `/used-cars/bmw/3-series/335`, `/used-cars/aston-martin/db9`). robots.txt blocks the adverts and the full search, so only the latest few cars a model page shows are read, prices come from the cards, and cars that drop off aren't marked missing |
| Classic Trader | `classictrader` | Search pages (`/uk/cars/search/alpina/b3`, `?page=N`). No robots.txt rules. Prices are shown in pounds converted from the seller's currency, mileage is often in km. Uses its own model names (the DB9 is `db-9`) |
| Cazoo | `cazoo` | Model pages (`/cars/bmw/alpina/d3/`). robots.txt blocks every URL with a `?` (so no page 2 or filters) and every advert, so a search reads the first 24 cars of one model page |
| CarGurus UK | `cargurus` | List pages (`/Cars/l-Used-Aston-Martin-DB9-d2870`). robots.txt blocks advert pages and page 2 onwards, so a search reads page 1 (24 cars). CarGurus bot-checks after about one page, so `searches_per_run = 1`: each run reads one CarGurus search, in turn day by day, and stops if the "Verification Required" check appears |

Dealer sites list every model on one page, so their searches keep only cars whose title contains the search's `model`. You can also set `title_contains = ["DB9", "DB 9"]` on any search.

PistonHeads ignores `?page=` in search URLs, so pages after the first are read the way its "View more" button reads them: a GET to `/api/graphql` (robots.txt disallows `/api/` but allows `/api/graphql`), paced and counted like a page load, with no cookies. It works for searches whose URL uses only `make-id`, `model-id` and `fuel-type`; any other parameter means only page 1 is read. If PistonHeads changes the request, the run stops with exit code 3 and says to update `api_hash` in `tracker/sites/pistonheads.py`.

### robots.txt

Every page the tracker loads is checked against that site's robots.txt first, not only the first page of a run:

- Rules for `User-agent: *` apply, including the `*` and `$` wildcards (RFC 9309). Python's built-in parser ignores wildcards, so it isn't used.
- A disallowed search page skips that search and the run reports it. A disallowed advert page is skipped and logged, and the rest of the run carries on.
- If robots.txt can't be fetched, returns 401, 403 or 429, or comes back as a web page (a bot check) instead of a robots.txt file, nothing on that site is loaded.
- Cazoo answers plain requests for its robots.txt with a 429 bot checkpoint, so for Cazoo only the tracker reads robots.txt in its browser, the same way it loads Cazoo's pages. If that doesn't give a real robots.txt either, nothing on Cazoo is loaded.
- A `Crawl-delay` raises the delay between pages if it is longer than the site's `delay`.

### Adding another site

Most sites are a list of cards that each link to one car. For those, subclass `CardSite` in `tracker/sites/generic.py`: set the listing-URL pattern, the search path and the page parameter, and override `refine` for anything site-specific. `pistonheads.py` is a short example. Register it in `tracker/sites/__init__.py` and add a `[sites.<name>]` section with `terms = "unchecked"` until you've checked that site's terms. Then run `python -m tracker probe <search>` to see what it reads from the live site. Everything else (storage, matching, alerts, dashboard) works unchanged.

## Capture cars while you browse (Chrome extension)

Autotrader's robots.txt blocks automated access to its search and listing pages, so the scheduled `run` can't be used there. The extension in `browser-extension/` covers it instead: as you browse Autotrader (or PistonHeads, or Collecting Cars) yourself, it reads the results pages you scroll and the adverts you open, and sends them to the tracker on your computer. Those cars get the same price history, alerts and dashboard as any other.

It never opens, reloads, scrolls, paginates or fetches an Autotrader page. It only reads pages you've loaded, and it only sends data to `127.0.0.1`. A test (`tests/test_capture.py`) checks the extension's code for this.

### Install (once)

1. In Chrome, go to `chrome://extensions`.
2. Turn on **Developer mode** (top right).
3. Click **Load unpacked** and pick the `browser-extension` folder in this repository (for example `~/autotrader-scrapper/browser-extension`).
4. Optional: click the puzzle-piece icon in the toolbar and pin **Car Price Tracker capture**.

After a `git pull` that changes the extension, press the reload arrow on its card in `chrome://extensions`.

### Use it

The extension sends cars to a small server on your computer. On a Mac, have it start at login and keep running:

```bash
cd ~/autotrader-scrapper
scripts/macos/capture-agent.sh install     # once; "status" checks it, "uninstall" removes it
```

Or run it by hand while you browse: `python -m tracker capture`.

Then browse Autotrader as usual. On a results page, cars are recorded as they appear while you scroll. On an advert, its price, mileage, year, service history, write-off category, owners and seller are recorded. The extension's badge shows how many cars the last page gave. Click the icon to see whether it's connected and what it's captured, or to pause it.

What's stored:

- Only your tracked cars (the DB9, the 335i and the Alpina B3/D3, or whatever `[[cars]]` sets). Each car on a page is sorted by its title, with the same rules the dashboard uses, and the popup says what it found, e.g. "4 car(s) recorded (2 BMW 335i (F30), 2 Alpina B3/D3), 4 new. 3 other car(s) skipped". So browsing a general "BMW 3 Series" search is fine: the 320ds aren't kept. A car that's already in the database (a watched car, or one a search found) is always updated. To keep every car, add `[capture]` with `keep_other = true` to `tracker.toml`.
- Each car is a listing like any other (`source = 'browser'` on its observations). An observation is only added when the price or mileage changes, so revisiting a page doesn't add noise.
- If you open an advert that says it's no longer available, the car is marked **probably sold**.
- Browser captures never mark a car as missing, because you won't have looked at every page.
- They're grouped on the dashboard's Runs page as one `(browser)` run per capture session.
- Alerts (price drops on watched cars, target prices) go out as they happen, using `[alerts]` in `tracker.toml`.
- The `terms` flag in `tracker.toml` only gates automated runs, so it doesn't block capture.

### If the tracker isn't running

Pages you open are kept in a queue in the extension and sent automatically, within a minute of `python -m tracker capture` starting. To move them by file instead, click **Export file** in the extension's popup, then run:

```bash
python -m tracker import ~/Downloads/car-captures-2026-11-29.json
```

Imports keep each page's original time, and an older capture never overwrites a newer price.

### When a page isn't read

If the capture server prints a warning such as "changed its page layout", it saves the page into `debug/`. Run `python -m tracker capture --save-html captures/` to keep a copy of every page, which is useful for fixing selectors or making test fixtures. Autotrader results are parsed by `auto_trader.py` and adverts by `tracker/sites/autotrader.py`, the same code the scheduled tracker uses.

### Adding another site to the extension

1. The tracker needs an adapter for the site in `tracker/sites/` (see "Adding another site" above). Capture finds it by the page's host name, from the adapter's `hosts` or else its `default_base_url`. Add a `page_kind(url)` method if the default (a URL with a listing ID is an advert, everything else may be a results page) is too loose.
2. In `browser-extension/sites.js`, add an entry with the site's hosts, `pageKind` and the selector for links to single adverts.
3. In `browser-extension/manifest.json`, add the site to `content_scripts` > `matches`, then reload the extension.
