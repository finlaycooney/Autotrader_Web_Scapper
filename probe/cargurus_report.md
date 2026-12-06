# CarGurus UK probe — 2026-12-06

Script: `probe/capture_cargurus.py` (BrowserFetcher + RobotsGate, headless Firefox, delay 8s + jitter 4s,
`robots_in_browser=True` because plain HTTP gets a Fastly "Verification Required" page even for robots.txt).
Raw per-page link lists: `probe/cargurus_links/`. Load log: `probe/cargurus_capture_log.jsonl`.

## Headline

- **Only one real page was captured (DB9).** robots.txt was read in the browser (load 1), the DB9 page loaded
  (load 2), then **every following page (loads 3–7) returned Fastly's "Verification Required" bot challenge**
  (3,146 bytes). I stopped there and did not wait the challenge out or retry, since that would be getting
  round bot detection. 7 page loads in total.
- The tracker's `detect_block()` did **not** flag the challenge page (title "Verification Required" isn't in
  `BLOCK_MARKERS`), so the run carried on to the end of the list. An adapter must treat it as a block —
  add `"verification required"` to `BLOCK_MARKERS` in `auto_trader.py`. The capture script now stops on it.
  A sample is saved as `tests/fixtures/sites/cargurus_verification_required.html`.
- The DB9 page also carries DataDome (`window.ddjskey`, `window.ddCaptchaOptions`).
- Practical upshot: from this Mac, CarGurus lets about one results page through before challenging, so a daily
  run over several searches is unlikely to work without hitting bot checks. Not retried; a later attempt
  (different day / visible browser) might behave differently, but we shouldn't push past a challenge.

## Captures

| name | URL | bytes | title | "N vehicles found" | distinct ids |
|---|---|---|---|---|---|
| db9 | https://www.cargurus.co.uk/Cars/l-Used-Aston-Martin-DB9-d2870 | 1,702,868 | Used Aston Martin DB9 for sale nationwide - CarGurus.co.uk | "33 vehicles found" | 24 (no /details/ hrefs in the HTML; ids come from the JSON) |
| mx5_nc | …/Cars/l-Used-Mazda-MX-5-2005-2014-mg160 | 3,146 | Verification Required | — | — |
| audi_s4 | …/Cars/l-Used-Audi-S4-d2843 | 3,146 | Verification Required | — | — |
| bmw_alpina_b3 | …/Cars/l-Used-BMW-Alpina-B3-d6190 | 3,146 | Verification Required | — | — |
| alpina | …/Cars/l-Used-Alpina-m336 | 3,146 | Verification Required | — | — |
| bmw_make (to find the 3 Series dNNN link) | …/Cars/l-Used-BMW-m3 | 3,146 | Verification Required | — | — |

Not attempted because of the challenge: bmw_3series, the per-year DB9/MX-5 pages, the 3 Series generation pages,
and the newest-first sort page. No URL was refused by robots.txt in this run (none of the loaded URLs hit a rule).
Of the 107 same-site links on the DB9 page, 80 are robots-allowed and 27 refused (refused ones are
`/Cars/inventorylisting/...`, `/details/`-style and account links; see `probe/cargurus_links/db9.json`).
The robots.txt text itself wasn't kept this run (the script now writes `probe/cargurus_robots_rules.txt`).

## Listing data: embedded JSON (Remix)

The page is a Remix app. Everything is in `window.__remixContext` (a JSON object followed by JS, so parse it with
`json.JSONDecoder().raw_decode` on the text after `window.__remixContext = `).

Path: `state.loaderData["routes/($intl).Cars.$seoPath"]`

- `.search.totalListings` = 33, `.search.pageNumber` = 1, `.search.pageCount` = 2
- `.search.tiles` = 24 tiles, all `type: "LISTING_USED_STANDARD"` (other types may appear, e.g. sponsored/ads — filter on type)
- `.search.filters` = facets with counts (YEAR, BODY_TYPE_GROUP, COLOR, MODEL_TRIM, PRICE range, MILEAGE range …)
- `.search.appliedFilterCriteria` = `{"sortType":"BEST_MATCH","sortDirection":"ASC","distance":50,"entityId":"d2870","makeModelTrimPaths":["m255","m255/d2870"],…}`
- `.sortOptions`, `.seoLinkGroups` (the narrower-page links below), `.srpJsonLd` (schema.org)

Years in the 24 DB9 tiles: 2005–2015. The YEAR facet says stock spans 2005–2017.

One listing tile, trimmed (options, debug, fuel, phone numbers, map URL removed):

```json
{
 "type": "LISTING_USED_STANDARD",
 "data": {
  "id": 158484757,
  "offset": 0,
  "listingSource": "Spidersnet-1",
  "listingTitle": "2007 Aston Martin DB9",
  "yearMakeModelTrim": "2007 Aston Martin DB9 V12 2dr Volante Touchtronic Auto",
  "vin": "SCFAC0ZA67GB08873",
  "stockNumber": "10636",
  "daysOnMarket": 3,
  "distance": 1,
  "inclusionType": "DEFAULT",
  "howToShop": "PICK_UP_ONLY",
  "ontologyDto": {
   "entityId": "t1942836",
   "makeId": "m255",
   "makeName": "Aston Martin",
   "modelId": "d2870",
   "modelName": "DB9",
   "carYear": "2007",
   "trimName": "V12 2dr Volante Touchtronic Auto",
   "bodyTypeGroupId": "bg1",
   "bodyTypeName": "Convertible"
  },
  "exteriorColor": {
   "name": "Blue",
   "localized": "Blue",
   "normalized": "BLUE"
  },
  "priceDto": {
   "current": 35990,
   "priceString": "£35,990",
   "expected": 39908,
   "differential": 3918,
   "localizedDifferential": "£3,918",
   "totalPrice": 35990,
   "localizedTotalPrice": "£35,990",
   "basePrice": 35990,
   "pricePlusFees": 35990,
   "feeDisclosure": "UNKNOWN",
   "priceStructureType": "BASE_PRICE"
  },
  "mileage": {
   "value": 29000,
   "unit": "MILES"
  },
  "localizedMileage": "29,000",
  "transmission": "6-speed Automatic overdrive",
  "localizedDoors": "2 doors",
  "localizedDrivetrain": "Rear-wheel drive",
  "engineName": "V12 Petrol",
  "safetyRating": "Not Rated",
  "pictureData": {
   "url": "https://static-eu.cargurus.com/images/forsale/2026/12/03/12/21/2007_aston_martin_db9-pic-6375793045553510882-1024x768.jpeg"
  },
  "pictureCount": 4,
  "dealScore": 2.0797687,
  "dealRating": "FAIR_PRICE",
  "finalSortScore": 657,
  "imvPrice": 39908,
  "greatestDealEligible": false,
  "sellerDto": {
   "sellerId": 651025,
   "serviceProviderName": "Dorset Sports Cars",
   "sellerType": "DEALER",
   "city": "Wimborne",
   "region": "South West England",
   "postalCode": "BH21 6RD",
   "isFranchiseDealer": true
  },
  "ulezCompliant": true
 }
}
```

Useful fields: `data.id` (listing id; advert URL would be /Cars/…/details/<id>, which robots disallows — not needed,
the card has everything), `priceDto.current`, `priceDto.expected` / `imvPrice` (CarGurus's valuation),
`dealRating`, `dealScore`, `mileage.value`, `ontologyDto.carYear/trimName/bodyTypeName`, `exteriorColor`,
`transmission`, `engineName`, `daysOnMarket`, `vin` (present on this card), `sellerDto` (dealer name, town, postcode).

## Narrower list pages (step 3) — DB9 page

From `seoLinkGroups` (all robots-allowed per the gate):

**Shop by Year** — only two links, oddly for years outside most stock:
- https://www.cargurus.co.uk/Cars/l-Used-2018-Aston-Martin-DB9-c49181 — 2018 Aston Martin DB9
- https://www.cargurus.co.uk/Cars/l-Used-2017-Aston-Martin-DB9-c42087 — 2017 Aston Martin DB9

So per-year pages (`-cNNNNN`) exist but the ids aren't guessable and the model page doesn't link 2005–2016.

**Popular Trims** (`/Cars/t-…-tNNN` and `-evNNN`):
- …/Cars/t-Used-Aston-Martin-DB9-V12-2dr-Touchtronic-Auto-t2093279 — V12 2dr Touchtronic Auto
- …/Cars/t-Used-Aston-Martin-DB9-Volante-ev33935 — Volante
- …/Cars/t-Used-Aston-Martin-DB9-GT-Volante-ev723783 — GT Volante
- …/Cars/t-Used-Aston-Martin-DB9-V12-2dr-Touchtronic-Auto-%5B470%5D-t2143250 — V12 2dr Touchtronic Auto [470]
- …/Cars/t-Used-Aston-Martin-DB9-GT-ev129047 — GT
- …/Cars/t-Used-Aston-Martin-DB9-V12-2dr-t2092484 — V12 2dr

**Shop by colour** (`/Cars/s-…-spt…`): White spt191, Black spt192, Grey spt193, Blue spt194
(e.g. https://www.cargurus.co.uk/Cars/s-Used-White-Aston-Martin-DB9-d2870_spt191)

**Shop by doors**: https://www.cargurus.co.uk/Cars/s-Used-2-Door-Aston-Martin-DB9-d2870_spt198

**Shop by city** (`-d2870_L…`): Birmingham, Bristol, Edinburgh, Glasgow, Leeds, Liverpool, London, Manchester, Sheffield
— these are radius searches, so they overlap heavily.

No generation (`-mgNNN`) links on the DB9 page. MX-5 and 3 Series pages weren't captured (challenge), so their links are unknown.

For DB9 (33 cars, 24 per page) the facets say Coupe 22 / Convertible 11 and Volante 8 / GT Volante 2 / GT 1,
so page 1 + the Volante trim page + a colour page or two would probably cover nearly all of it, if the site let us load them.

## Sort (step 4)

`.sortOptions` (also on the page as the "Sort by" control):

| label | sortType | sortDirection |
|---|---|---|
| Best match (default for used) | BEST_MATCH | ASC |
| Best deals first | DEAL_SCORE | ASC |
| Lowest price first | PRICE | ASC |
| Highest price first | PRICE | DESC |
| Lowest mileage first | MILEAGE | ASC |
| Highest mileage first | MILEAGE | DESC |
| Closest first | PROXIMITY | ASC |
| Newest first (by car year) | NEWEST_CAR_YEAR | ASC |
| Oldest first (by car year) | NEWEST_CAR_YEAR | DESC |
| **Newest listings first** | **AGE_IN_DAYS** | **ASC** |
| Oldest listings first | AGE_IN_DAYS | DESC |

The sort control is a client-side dropdown: there are no sort links or form values in the HTML, so the exact query
string the site builds wasn't visible (it's in the JS bundle). The criteria keys in `appliedFilterCriteria` are
`sortType` and `sortDirection`, so the likely URL is
`/Cars/l-Used-Aston-Martin-DB9-d2870?sortType=AGE_IN_DAYS&sortDirection=ASC` — **unverified, not loaded, and not
robots-checked** (robots rules weren't saved; check it with RobotsGate before ever using it).
cargurus_db9_newest.html was not captured.

## Problems

1. Fastly "Verification Required" challenge after one results page; stopped, not retried.
2. `detect_block()` misses that challenge — needs `"verification required"` in `BLOCK_MARKERS`.
3. Steps 3 (year/generation captures) and 4 (newest-first capture) couldn't be done.
