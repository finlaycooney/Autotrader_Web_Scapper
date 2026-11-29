"""Offline tests for the parser. Run: python -m pytest tests"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import auto_trader as at  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


def html(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_parses_current_style_page():
    listings, total = at.parse_results_page(html("results_testid.html"), "u")
    assert total == 3
    assert len(listings) == 3  # the ad card has no car-details link and is skipped
    first = listings[0]
    assert first.listing_id == "202611010000001"
    assert first.url == "https://www.autotrader.co.uk/car-details/202611010000001"
    assert first.title == "Toyota Yaris"
    assert first.price_gbp == 12495  # not the £199 p/m finance figure
    assert first.year == 2019
    assert first.mileage == 32100
    assert first.fuel_type == "Petrol Hybrid"
    assert listings[2].fuel_type == "Petrol Plug-in Hybrid"


def test_fallback_without_testids():
    listings, total = at.parse_results_page(html("results_no_testid.html"), "u")
    assert total == 7
    assert [l.price_gbp for l in listings] == [8995, 21000]
    assert listings[1].mileage == 5000 and listings[1].fuel_type == "Electric"


def test_missing_price_everywhere_fails_loudly():
    with pytest.raises(at.SelectorError, match="price_gbp"):
        at.parse_results_page(html("results_no_prices.html"), "u")


def test_results_count_but_no_cards_fails_loudly():
    with pytest.raises(at.SelectorError, match="no listing cards"):
        at.parse_results_page("<html><body><h1>1,234 cars found</h1><div>new layout</div></body></html>", "u")


def test_genuine_empty_search():
    assert at.parse_results_page("<html><body><p>No results. Try widening your search.</p></body></html>", "u") == ([], None)


def test_block_detection():
    assert at.detect_block("<html><body>Access Denied. Reference #18</body></html>") == "access denied"
    assert at.detect_block(html("results_testid.html")) is None


def test_search_url_encoding():
    url = at.search_url(at.BASE_URL, "w9 1hp", "Aston Martin", "Petrol Plug-in Hybrid", 2010, 2022, 2)
    assert url == (
        "https://www.autotrader.co.uk/car-search?postcode=w9+1hp&make=Aston+Martin"
        "&fuel-type=Petrol+Plug-in+Hybrid&year-from=2010&year-to=2022&page=2"
    )


def test_writer_dedupes_and_resumes(tmp_path):
    out = tmp_path / "o.csv"
    rows = at.parse_results_page(html("results_testid.html"), "u")[0]
    w = at.Writer(out)
    assert w.write(rows) == 3
    assert w.write(rows) == 0
    w.close()
    w2 = at.Writer(out)  # reopening keeps earlier IDs
    assert w2.write(rows) == 0
    w2.close()
    assert len(out.read_text().strip().splitlines()) == 4


def test_pacer_cap():
    p = at.Pacer(0, 0, max_loads=2)
    p.wait(); p.wait()
    with pytest.raises(at.LoadLimitReached):
        p.wait()
