import math
from collections import Counter
from datetime import date, timedelta

import pytest

from sales_brain import settings
from sales_brain.data import Purchase, load
from sales_brain.shelf import Label, estimate, main, shelf


@pytest.fixture(scope="module")
def data():
    return load()


def purchase(last_quantity, monthly_average, days_since):
    return Purchase(
        retailer_id="R999",
        sku="P001",
        order_date=settings.TODAY - timedelta(days=days_since),
        last_quantity=last_quantity,
        previous_quantity=1,
        monthly_average=monthly_average,
        days_since=days_since,
    )


@pytest.mark.parametrize(
    "sku, units_left, run_out_date, label",
    [
        ("P001", 0, date(2026, 11, 13), Label.LIKELY_LOW),  # Parachute 500 ml
        ("P017", 1, date(2026, 11, 22), Label.NOT_SURE),  # Nihar 200 ml
        ("P015", 4, date(2026, 11, 30), Label.FINE),  # Set Wet Deodorant
    ],
)
def test_friends_provisions(data, sku, units_left, run_out_date, label):
    item = next(i for i in shelf(data, "R003") if i.sku == sku)
    assert item.units_left == pytest.approx(units_left)
    assert item.run_out_date == run_out_date
    assert item.label is label
    assert not item.told_by_shopkeeper


def test_every_product_in_every_shop_gets_a_sensible_estimate(data):
    items = [item for shop in data.retailers for item in shelf(data, shop)]
    assert len(items) == 1000
    assert all(item.units_left >= 0 and item.days_left >= 0 for item in items)
    assert Counter(item.label for item in items) == {
        Label.LIKELY_LOW: 399,
        Label.NOT_SURE: 276,
        Label.FINE: 325,
    }


def test_earliest_run_out_comes_first(data):
    dates = [item.run_out_date for item in shelf(data, "R003")]
    assert dates == sorted(dates)


def test_exactly_the_delivery_time_counts_as_low():
    # 30 a month is 1 a day. At 20% slower sales, 8 units last exactly 10 days.
    assert estimate(purchase(8, 30, days_since=8)).label is Label.LIKELY_LOW
    assert estimate(purchase(8, 30, days_since=7)).label is Label.NOT_SURE


def test_shopkeepers_count_replaces_the_estimate(data):
    before = next(i for i in shelf(data, "R003") if i.sku == "P001")
    after = next(i for i in shelf(data, "R003", {"P001": 10}) if i.sku == "P001")
    assert before.label is Label.LIKELY_LOW
    assert after.told_by_shopkeeper
    assert after.units_left == 10
    assert after.run_out_date == settings.TODAY + timedelta(days=25)  # 10 units at 0.4 a day
    assert after.label is Label.FINE


def test_shopkeeper_saying_none_left_means_low():
    item = estimate(purchase(50, 10, days_since=1), reported_left=0)
    assert (item.units_left, item.days_left, item.label) == (0, 0, Label.LIKELY_LOW)
    assert item.run_out_date == settings.TODAY


@pytest.mark.parametrize("reported", range(0, 30))
def test_never_unsure_once_the_shopkeeper_has_told_us(reported):
    assert estimate(purchase(7, 12, 15), reported).label is not Label.NOT_SURE


def test_other_products_keep_their_estimate(data):
    before = {i.sku: i for i in shelf(data, "R003")}
    after = {i.sku: i for i in shelf(data, "R003", {"P001": 10})}
    assert all(after[sku] == before[sku] for sku in before if sku != "P001")


def test_product_that_does_not_sell_never_runs_out():
    item = estimate(purchase(5, 0, days_since=20))
    assert (item.units_left, item.days_left, item.run_out_date) == (5, math.inf, None)
    assert item.label is Label.FINE


def test_rejects_impossible_reports(data):
    with pytest.raises(ValueError, match="negative"):
        shelf(data, "R003", {"P001": -1})
    with pytest.raises(ValueError, match="no purchase history for P012"):
        shelf(data, "R003", {"P012": 5})


def test_view_shows_a_shop(capsys):
    assert main(["r003", "p017=5"]) == 0
    output = capsys.readouterr().out
    assert "Friends Provisions, Delhi (R003)" in output
    assert "shopkeeper told us" in output


def test_view_warns_about_do_not_call_and_unknown_shops(capsys):
    assert main(["R001"]) == 0
    assert "DO NOT CALL" in capsys.readouterr().out
    assert main(["R999"]) == 1
    assert "no shop R999" in capsys.readouterr().err
