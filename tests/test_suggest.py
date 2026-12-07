from dataclasses import replace

import pytest

from sales_brain.data import load
from sales_brain.shelf import Label, shelf
from sales_brain.suggest import Basis, main, plan, quantity


@pytest.fixture(scope="module")
def data():
    return load()


@pytest.fixture(scope="module")
def plans(data):
    return {shop: plan(data, shop) for shop in data.retailers}


def everything(result):
    return [size for mention in result.lead + result.later for size in mention.sizes]


def all_sets(result):
    covered = {mention.name for mention in result.lead}
    sets = []
    while names := result.next_names(covered):
        sets.append(names)
        covered.update(names)
    return sets


def test_friends_provisions(data):
    result = plan(data, "R003")
    lead = [mention.sizes[0] for mention in result.lead]
    assert [(s.product.sku, s.units, s.value_inr) for s in lead] == [
        ("P001", 9, 1584),  # Parachute 500 ml: a preferred brand, so it comes first
        ("P010", 8, 2240),  # Saffola Oats 1 kg
        ("P006", 11, 1848),  # Saffola Gold 1 litre
    ]
    assert result.lead_value_inr == 5672
    assert all_sets(result) == [
        ["Nihar Naturals Coconut Oil", "Saffola Honey", "Set Wet Deodorant"],
        ["Set Wet Hair Gel", "Livon Serum"],
    ]


def test_sizes_of_a_product_share_one_name(data):
    result = plan(data, "R003")
    sizes = {m.name: [(s.product.sku, s.units) for s in m.sizes] for m in result.lead + result.later}
    assert sizes["Saffola Oats"] == [("P010", 8), ("P009", 13)]
    assert sizes["Nihar Naturals Coconut Oil"] == [("P018", 5), ("P017", 8)]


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


def test_never_more_than_three_names_at_once_and_no_name_twice(plans):
    for result in plans.values():
        sets = [[mention.name for mention in result.lead], *all_sets(result)]
        names = [name for group in sets for name in group]
        assert all(len(group) <= 3 for group in sets)
        assert len(names) == len(set(names))


def test_covers_everything_in_stock_he_needs_before_his_next_order(data, plans):
    for shop, result in plans.items():
        gap = data.retailers[shop].order_every_days
        needed = {
            item.sku for item in shelf(data, shop)
            if (item.label is not Label.FINE or item.days_left <= gap)
            and data.stock_for(shop, item.sku) > 0
        }
        assert {s.product.sku for s in everything(result)} == needed


def test_low_products_come_before_those_running_out_later(plans):
    for result in plans.values():
        first_sizes = [mention.sizes[0].shelf for mention in result.lead + result.later]
        is_later = [item.label is Label.FINE for item in first_sizes]
        assert is_later == sorted(is_later)
        days = [item.days_left for item in first_sizes if item.label is Label.FINE]
        assert days == sorted(days)
        assert all(m.sizes[0].shelf.label is not Label.FINE for m in result.lead)


def test_new_product_is_always_the_last_name(plans):
    for result in plans.values():
        assert all_sets(result)[-1][-1] == result.new_product.product.name


def test_skips_names_already_covered(data):
    covered = {"Nihar Naturals Coconut Oil", "Set Wet Deodorant"}
    assert plan(data, "R003").next_names(covered) == [
        "Saffola Honey", "Set Wet Hair Gel", "Livon Serum",
    ]


def test_starts_with_a_preferred_brand_if_one_is_low(data, plans):
    for shop, result in plans.items():
        preferred = data.retailers[shop].preferred_brands
        low = [s for s in everything(result) if s.shelf.label is not Label.FINE]
        if any(s.product.brand in preferred for s in low):
            assert result.lead[0].sizes[0].product.brand in preferred


def test_lead_stops_at_the_typical_order_value(data, plans):
    for shop, result in plans.items():
        before_last = sum(mention.sizes[0].value_inr for mention in result.lead[:-1])
        assert before_last < data.retailers[shop].typical_order_inr


def test_drops_a_product_that_will_last_until_his_next_order(data):
    result = plan(data, "R003", {"P001": 20})
    assert "P001" not in {s.product.sku for s in everything(result)}
    assert result.lead[0].sizes[0].product.brand == "Nihar"  # the other preferred brand


def test_keeps_a_product_he_has_some_of_but_not_enough(data):
    # 4 left at 0.4 a day is 10 days, and he orders every 12.
    result = plan(data, "R003", {"P001": 4})
    assert "Parachute Coconut Oil" in {mention.name for mention in result.later}


def test_lists_low_products_the_distributor_has_run_out_of(data, plans):
    missing = [(shop, p.sku) for shop, result in plans.items() for p in result.out_of_stock]
    assert missing
    assert all(data.stock_for(shop, sku) == 0 for shop, sku in missing)


def test_view(capsys):
    assert main(["r003"]) == 0
    output = capsys.readouterr().out
    assert "Parachute Coconut Oil 500 ml: 9 units, ₹1,584" in output
    assert "9 is usual quantity" in output
    assert "Livon Serum (NEW for him, 50 ml" in output
    assert main(["R999"]) == 1
    assert "no shop R999" in capsys.readouterr().err
