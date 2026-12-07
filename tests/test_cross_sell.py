from collections import Counter
from dataclasses import replace

import pytest

from sales_brain import settings
from sales_brain.cross_sell import HINTED_PRODUCTS, Why, pick_new_product
from sales_brain.data import load


@pytest.fixture(scope="module")
def data():
    return load()


@pytest.fixture(scope="module")
def choices(data):
    return {shop: pick_new_product(data, shop) for shop in data.retailers}


def bought(data, shop):
    return [data.products[p.sku] for p in data.purchases[shop]]


def test_friends_provisions_gets_livon(choices):
    # The 100 ml pack is out of stock at his distributor.
    assert (choices["R003"].product.sku, choices["R003"].why) == ("P013", Why.HINT)


def test_every_shop_gets_a_new_product_it_could_really_buy(data, choices):
    for shop, choice in choices.items():
        assert choice is not None
        assert choice.product.name not in {p.name for p in bought(data, shop)}
        assert choice.product.category in {p.category for p in bought(data, shop)}
        assert data.stock_for(shop, choice.product.sku) > 0


def test_follows_the_hint_then_the_preferred_brand(data, choices):
    for shop_id, choice in choices.items():
        shop = data.retailers[shop_id]
        hinted = choice.product.name in HINTED_PRODUCTS.get(shop.cross_sell_hint, set())
        assert (choice.why is Why.HINT) == hinted
        if choice.why is Why.PREFERRED_BRAND:
            assert choice.product.brand in shop.preferred_brands
    assert Counter(choice.why for choice in choices.values())[Why.HINT] > 0


def test_hints_use_real_product_names(data):
    names = {p.name for p in data.products.values()}
    assert all(products <= names for products in HINTED_PRODUCTS.values())


def test_new_launch_comes_first(data, monkeypatch):
    monkeypatch.setattr(settings, "NEW_LAUNCHES", ("P020",))
    choice = pick_new_product(data, "R003")
    assert (choice.product.sku, choice.why) == ("P020", Why.NEW_LAUNCH)


def test_new_launch_is_not_offered_where_it_does_not_fit(data, monkeypatch):
    monkeypatch.setattr(settings, "NEW_LAUNCHES", ("P008",))  # Saffola Active, an edible oil
    without_oil = [
        shop for shop in data.retailers
        if "Edible oil" not in {p.category for p in bought(data, shop)}
    ]
    assert without_oil
    assert all(pick_new_product(data, shop).product.sku != "P008" for shop in without_oil)


def test_food_only_shop_is_never_offered_personal_care(data):
    food = [p for p in data.purchases["R003"] if data.products[p.sku].category == "Foods"]
    food_only = replace(data, purchases={**data.purchases, "R003": food})
    assert pick_new_product(food_only, "R003").product.category == "Foods"


def test_nothing_suitable_gives_none(data):
    no_history = replace(data, purchases={**data.purchases, "R003": []})
    assert pick_new_product(no_history, "R003") is None


def test_mistyped_launch_is_reported(data, monkeypatch):
    monkeypatch.setattr(settings, "NEW_LAUNCHES", ("P999",))
    with pytest.raises(ValueError, match="P999"):
        pick_new_product(data, "R003")
