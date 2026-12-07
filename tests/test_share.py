from collections import defaultdict
from dataclasses import replace

import pytest

from sales_brain import settings
from sales_brain.data import load
from sales_brain.share import fair_shares
from sales_brain.shelf import shelf


@pytest.fixture(scope="module")
def data():
    return load()


def with_stock(data, sku, units, shop="R003"):
    key = (data.retailers[shop].distributor_id, sku)
    return replace(data, stock={**data.stock, key: units})


def test_leaves_stock_for_the_other_shops(data):
    shares = fair_shares(data, "R003")
    assert data.stock_for("R003", "P009") == 13
    assert shares["P009"] == 8  # Saffola Oats 500 g: two other shops need about 4.7


def test_divides_by_need_when_there_is_not_enough(data):
    # Saffola Gold 1 litre: 13 in stock, he needs 5.6 of the 13.6 needed in all.
    assert data.stock_for("R003", "P006") == 13
    assert fair_shares(data, "R003")["P006"] == 5


def test_new_stock_raises_the_share(data):
    assert fair_shares(with_stock(data, "P006", 60), "R003")["P006"] == 52


def test_share_is_at_least_a_week_of_sales_if_stock_allows(data):
    # He sells 2.8 Saffola Gold a week.
    assert fair_shares(with_stock(data, "P006", 4), "R003")["P006"] == 3
    assert fair_shares(with_stock(data, "P006", 2), "R003")["P006"] == 2


def test_his_own_count_changes_his_need(data, monkeypatch):
    monkeypatch.setattr(settings, "MIN_SHARE_DAYS", 0)
    short = with_stock(data, "P006", 8)
    assert fair_shares(short, "R003")["P006"] == 3
    assert fair_shares(short, "R003", {"P006": 4})["P006"] == 1


def test_do_not_call_shops_hold_nothing_back(data):
    buyers = [s for s in data.retailers if s != "R003" and data.retailers[s].distributor_id == "D001"]
    blocked = {s: replace(data.retailers[s], do_not_call=True) for s in buyers}
    alone = replace(data, retailers={**data.retailers, **blocked})
    assert fair_shares(alone, "R003")["P006"] == 13


def test_every_share_is_in_stock_and_out_of_stock_products_have_none(data):
    for shop in data.retailers:
        shares = fair_shares(data, shop)
        assert all(1 <= units <= data.stock_for(shop, sku) for sku, units in shares.items())
        assert set(shares) == {sku for sku in data.products if data.stock_for(shop, sku) > 0}


def test_shares_add_up_to_no_more_than_the_stock_when_it_is_short(data, monkeypatch):
    monkeypatch.setattr(settings, "MIN_SHARE_DAYS", 0)
    needs, shares = defaultdict(float), defaultdict(list)
    for shop in data.retailers.values():
        if shop.do_not_call:
            continue
        his_shares = fair_shares(data, shop.id)
        for item in shelf(data, shop.id):
            need = max(0, item.daily_sales * settings.STOCK_MUST_LAST_DAYS - item.units_left)
            needs[shop.distributor_id, item.sku] += need
            if need and item.sku in his_shares:
                shares[shop.distributor_id, item.sku].append(his_shares[item.sku])
    short = [key for key in shares if needs[key] > data.stock[key]]
    assert short
    for key in short:
        # A share is never below 1 unit, so only those can push the total over the stock.
        assert sum(units for units in shares[key] if units > 1) <= data.stock[key]
