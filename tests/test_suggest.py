from dataclasses import replace

import pytest

from sales_brain.data import load
from sales_brain.shelf import Label
from sales_brain.suggest import Basis, main, plan, quantity


@pytest.fixture(scope="module")
def data():
    return load()


@pytest.fixture(scope="module")
def plans(data):
    return {shop: plan(data, shop) for shop in data.retailers}


def everything(result):
    return result.lead + result.reminders


def test_friends_provisions(data):
    result = plan(data, "R003")
    assert [(s.product.sku, s.units, s.value_inr) for s in result.lead] == [
        ("P001", 9, 1584),  # Parachute 500 ml: a preferred brand, so it comes first
        ("P010", 8, 2240),  # Saffola Oats 1 kg
        ("P006", 11, 1848),  # Saffola Gold 1 litre
    ]
    assert result.lead_value_inr == 5672
    assert [s.product.name for s in result.reminders] == ["Nihar Naturals Coconut Oil"]


def test_suggests_more_than_usual_when_usual_would_run_out(data):
    # Modern Kirana Store takes 5 but sells about 8 between orders.
    shop = data.retailers["R002"]
    purchase = next(p for p in data.purchases["R002"] if p.sku == "P018")
    assert quantity(shop, purchase, data.products["P018"], 77) == (8, Basis.UNTIL_NEXT_ORDER)


def test_offers_what_is_in_stock_when_there_is_not_enough(data):
    shop, product = data.retailers["R003"], data.products["P001"]
    purchase = next(p for p in data.purchases["R003"] if p.sku == "P001")
    assert quantity(shop, purchase, product, 134) == (9, Basis.USUAL)
    assert quantity(shop, purchase, product, 9) == (9, Basis.USUAL)
    assert quantity(shop, purchase, product, 4) == (4, Basis.ALL_IN_STOCK)


def test_respects_the_minimum_order(data):
    shop, product = data.retailers["R003"], replace(data.products["P001"], min_order_units=12)
    purchase = next(p for p in data.purchases["R003"] if p.sku == "P001")
    assert quantity(shop, purchase, product, 134)[0] == 12
    assert quantity(shop, purchase, product, 11)[0] == 0


def test_never_more_than_stock_and_never_less_than_usual_without_a_stock_limit(data, plans):
    for shop, result in plans.items():
        purchases = {p.sku: p for p in data.purchases[shop]}
        for s in everything(result):
            stock = data.stock_for(shop, s.product.sku)
            bought = purchases[s.product.sku]
            usual = (bought.last_quantity + bought.previous_quantity) / 2
            assert 1 <= s.units <= stock
            assert s.units >= usual or (s.units == stock and s.basis is Basis.ALL_IN_STOCK)


def test_value_uses_the_billing_price(data, plans):
    for result in plans.values():
        for s in everything(result):
            assert s.value_inr == s.units * data.products[s.product.sku].price_inr


def test_at_most_three_of_each_and_no_product_twice(plans):
    for result in plans.values():
        names = [s.product.name for s in everything(result)]
        assert len(result.lead) <= 3
        assert len(result.reminders) + bool(result.new_product) <= 3
        assert len(names) == len(set(names))


def test_only_suggests_products_that_may_be_low(plans):
    assert all(s.shelf.label is not Label.FINE for r in plans.values() for s in everything(r))


def test_starts_with_a_preferred_brand_if_one_is_low(data, plans):
    for shop, result in plans.items():
        preferred = data.retailers[shop].preferred_brands
        if any(s.product.brand in preferred for s in everything(result)):
            assert result.lead[0].product.brand in preferred


def test_stops_at_the_typical_order_value(data, plans):
    for shop, result in plans.items():
        before_last = sum(s.value_inr for s in result.lead[:-1])
        assert before_last < data.retailers[shop].typical_order_inr


def test_drops_a_product_the_shopkeeper_has_plenty_of(data):
    result = plan(data, "R003", {"P001": 20})
    assert "P001" not in {s.product.sku for s in everything(result)}
    assert result.lead[0].product.brand == "Nihar"  # the other preferred brand


def test_lists_low_products_the_distributor_has_run_out_of(data, plans):
    missing = [(shop, p.sku) for shop, result in plans.items() for p in result.out_of_stock]
    assert missing
    assert all(data.stock_for(shop, sku) == 0 for shop, sku in missing)


def test_view(capsys):
    assert main(["r003"]) == 0
    output = capsys.readouterr().out
    assert "Parachute Coconut Oil 500 ml: 9 units, ₹1,584" in output
    assert "9 is usual quantity" in output
    assert "Livon Serum 50 ml (NEW for him" in output
    assert main(["R999"]) == 1
    assert "no shop R999" in capsys.readouterr().err
