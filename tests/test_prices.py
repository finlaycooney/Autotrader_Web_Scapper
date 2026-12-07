"""Misread prices: PistonHeads "Price on application" pages, "£30k" menu text, opening auction bids. No network."""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from tracker import charts, db, deals  # noqa: E402
from tracker.sites import get_adapter  # noqa: E402
from tracker.sites.generic import first_price  # noqa: E402
from test_deals import cars  # noqa: E402
from test_tracker import card, make_cfg, results, run, url_for  # noqa: E402

PH = "https://www.pistonheads.com"


def ph_advert_page(price, poa=False):
    """The shape of a live PistonHeads advert page (2026-12-07): a menu with "£30k" links, the advert's data in an
    escaped JSON stream, and a finance note quoting £30,000."""
    props = (f'\\"priceProps\\":{{\\"price\\":{price},\\"isPriceOnApplication\\":{str(poa).lower()},'
             f'\\"isPriceOnAuction\\":false,\\"currencyCode\\":\\"GBP\\",\\"isVatOmitted\\":false}}')
    return f"""<html><body>
<nav><a>Car finance under&nbsp;£30k</a><a>Car finance above&nbsp;£30k</a></nav>
<h1>2009 Aston Martin DB9 V12 Coupe</h1><p>36,555 miles</p>
<p>We introduce customers to Charles &amp; Dean for a vehicle with a sales price of over £30,000.</p>
<script>self.__next_f.push([1,"{{{props},\\"advertTitle\\":\\"2009 ASTON MARTIN DB9\\"}}"])</script>
</body></html>"""


def test_pistonheads_price_on_application_page_has_no_price():
    ph = get_adapter("pistonheads")
    page = ph.parse_listing(ph_advert_page(0, poa=True), f"{PH}/buy/listing/17567060")
    assert not page.gone and page.price_gbp is None        # was £30, from the menu's "£30k"
    assert page.fields["mileage"] == 36555


def test_pistonheads_advert_page_price_comes_from_its_data():
    ph = get_adapter("pistonheads")
    assert ph.parse_listing(ph_advert_page(92950), f"{PH}/buy/listing/21422162").price_gbp == 92950


def test_first_price_skips_rounded_k_figures():
    assert first_price("Car finance under £30k | Price | £45,000") == 45000
    assert first_price("Cars under £5k") is None
    assert first_price("£12,995 | £299 p/m") == 12995


def test_prices_under_the_floor_are_not_stored(tmp_path):
    cfg = make_cfg(tmp_path)
    conn = db.connect(cfg.database)
    run(conn, cfg, {url_for(): results([card(1, "Aston Martin DB9", 30, 2008, 41000),
                                        card(2, "Aston Martin DB9", 32000, 2008, 41000)])})
    rows = {r["site_listing_id"]: r for r in conn.execute("SELECT * FROM listings")}
    assert rows["1"]["last_price"] is None and rows["2"]["last_price"] == 32000


def test_misread_prices_and_live_bids_stay_out_of_the_model_and_the_score():
    clean = cars(20)
    bad = cars(20)
    bad.loc[bad["id"] == 1, "price"] = 30                                    # a misread
    bad.loc[bad["id"] == 2, ["price", "subtitle"]] = [9000, "Current bid"]  # a live auction, days to go
    assert set(charts._per_car(bad)["id"]) == set(range(3, 21))
    s = deals.score(bad).set_index("id")
    assert s.loc[[1, 2], "score_gbp"].isna().all()
    assert "Live auction" in s.loc[2, "flags"]
    # the other cars' expected prices don't move because of them
    fit_bad = charts.expected_prices(bad).cars.set_index("id")["expected"]
    fit_clean = charts.expected_prices(clean[~clean["id"].isin([1, 2])]).cars.set_index("id")["expected"]
    assert np.allclose(fit_bad.loc[fit_clean.index], fit_clean)
