from dataclasses import replace

import pytest

from sales_brain import settings
from sales_brain.data import load
from sales_brain.share import fair_shares
from sales_brain.shelf import Label, estimate, shelf
from sales_brain.suggest import Basis, main, plan, quantity


@pytest.fixture(scope="module")
def data():
    return load()


@pytest.fixture(scope="module")
def plans(data):
    return {shop: plan(data, shop) for shop in data.retailers}


def everything(result):
    """This call's products and those kept for the next one."""
    return [size for mention in result.lead + result.later + result.waiting for size in mention.sizes]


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
        ("P001", 11, 1936),  # Parachute 500 ml: a preferred brand, so it comes first
        ("P010", 10, 2800),  # Saffola Oats 1 kg
    ]
    assert result.lead_value_inr == 4736
    assert all_sets(result) == [
        ["Nihar Naturals Coconut Oil", "Saffola Gold", "Saffola Honey"],
        ["Livon Serum"],  # the new product
    ]
    assert [mention.name for mention in result.waiting] == ["Set Wet Deodorant", "Set Wet Hair Gel"]
    saved = [sku for sku, _, _ in result.to_save()]
    assert "P015" not in saved and "P014" not in saved  # so the next call still brings them up


def test_sizes_of_a_product_share_one_name(data):
    result = plan(data, "R003")
    sizes = {m.name: [(s.product.sku, s.units) for s in m.sizes] for m in result.lead + result.later}
    assert sizes["Saffola Oats"] == [("P010", 10), ("P009", 8)]
    assert sizes["Nihar Naturals Coconut Oil"] == [("P018", 6), ("P017", 10)]


def how_many(data, sku, stock=1000, share=1000, left=None, shop="R003", min_order=1):
    purchase = next(p for p in data.purchases[shop] if p.sku == sku)
    product = replace(data.products[sku], min_order_units=min_order)
    return quantity(data.retailers[shop], purchase, product, estimate(purchase, left), stock, share)


def test_low_product_gets_a_little_extra(data):
    assert how_many(data, "P001") == (11, Basis.WITH_EXTRA)  # usually 9


def test_extra_stops_at_the_maximum_days_of_stock(data, monkeypatch):
    # He sells 0.4 a day, so 25 days is 10 units and 20 days is 8, which is below his usual 9.
    monkeypatch.setattr(settings, "MAX_DAYS_OF_STOCK", 25)
    assert how_many(data, "P001") == (10, Basis.WITH_EXTRA)
    monkeypatch.setattr(settings, "MAX_DAYS_OF_STOCK", 20)
    assert how_many(data, "P001") == (9, Basis.USUAL)


def test_starts_from_expected_sales_when_usual_would_run_out(data, monkeypatch):
    # Modern Kirana Store takes 5 but sells about 8 between orders.
    monkeypatch.setattr(settings, "EXTRA_WHEN_LOW", 0)
    assert how_many(data, "P018", shop="R002") == (8, Basis.UNTIL_NEXT_ORDER)


def test_product_he_still_has_gets_only_a_top_up(data):
    # Set Wet Hair Gel: he usually takes 20 and has about 6 left.
    assert how_many(data, "P014") == (14, Basis.TOP_UP)


def test_suggests_no_more_than_the_fair_share_or_the_stock(data):
    assert how_many(data, "P006", stock=13, share=5) == (5, Basis.FAIR_SHARE)
    assert how_many(data, "P006", stock=4, share=4) == (4, Basis.ALL_IN_STOCK)


def test_respects_the_minimum_order(data):
    assert how_many(data, "P001", min_order=12)[0] == 12
    assert how_many(data, "P001", min_order=12, share=3)[0] == 12
    assert how_many(data, "P001", min_order=12, stock=11, share=11)[0] == 0


def test_never_more_than_stock_and_less_than_usual_only_for_a_good_reason(data, plans):
    for shop, result in plans.items():
        purchases = {p.sku: p for p in data.purchases[shop]}
        for s in everything(result):
            bought = purchases[s.product.sku]
            usual = (bought.last_quantity + bought.previous_quantity) / 2
            assert 1 <= s.units <= data.stock_for(shop, s.product.sku)
            if s.basis not in (Basis.TOP_UP, Basis.FAIR_SHARE, Basis.ALL_IN_STOCK):
                assert s.units >= usual


def test_no_suggestion_overstocks_a_shop(plans):
    for result in plans.values():
        for s in everything(result):
            lasts = (s.units + s.shelf.units_left) / s.shelf.daily_sales
            assert s.units == 1 or lasts <= settings.MAX_DAYS_OF_STOCK + 1e-6


def test_he_decides_unless_the_product_may_be_low(plans):
    for result in plans.values():
        assert not any(mention.sizes[0].he_decides for mention in result.lead)
        for s in everything(result):
            assert s.he_decides == (s.shelf.label is Label.FINE)


def test_a_first_order_fits_the_shop(data, plans):
    first = plans["R003"].first_orders
    assert first["P020"] == 5  # what shops of his size sell in 12 days, though his fair share is 51
    assert first["P003"] == 6
    assert first["P007"] == 2  # shops of his size sell 5, but that is Rs 4,100 and his typical order is Rs 4,813
    assert first["P008"] == 1  # his fair share
    assert "P012" not in first and "P001" not in first  # out of stock, and not new to him
    assert plans["R003"].trial_units == first["P013"] == 5
    for shop, result in plans.items():
        shares = fair_shares(data, shop)
        for sku, units in result.first_orders.items():
            value = units * data.products[sku].price_inr
            assert 1 <= units <= shares[sku]
            assert units == 1 or value <= data.retailers[shop].typical_order_inr * settings.FIRST_ORDER_VALUE


def test_a_first_order_of_something_nobody_sells_yet_is_small(data):
    purchases = {shop: [p for p in bought if p.sku != "P020"] for shop, bought in data.purchases.items()}
    assert plan(replace(data, purchases=purchases), "R003").first_orders["P020"] == settings.TRIAL_UNITS


def test_value_uses_the_billing_price(data, plans):
    for result in plans.values():
        for s in everything(result):
            assert s.value_inr == s.units * data.products[s.product.sku].price_inr


def test_a_call_brings_up_at_most_six_products(plans):
    for result in plans.values():  # 2 one at a time, 3 in one question and the new product
        assert len(result.lead) <= 2 and len(result.later) <= 3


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
    covered = {"Saffola Gold", "Set Wet Deodorant"}
    assert plan(data, "R003").next_names(covered) == [
        "Nihar Naturals Coconut Oil", "Saffola Honey", "Livon Serum",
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
    assert "Parachute Coconut Oil 500 ml: 11 units, ₹1,936" in output
    assert "11 is a little extra, as there is plenty in stock" in output
    assert "he decides (14 if he asks)" in output
    assert "Livon Serum (NEW for him, 50 ml" in output
    assert main(["R999"]) == 1
    assert "no shop R999" in capsys.readouterr().err
