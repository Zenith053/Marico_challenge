from dataclasses import replace

import pytest

from sales_brain.data import load
from sales_brain.products import SIMILAR_PRODUCTS, Match, alternative, pack_amount, search


@pytest.fixture(scope="module")
def data():
    return load()


def find(data, words):
    result = search(data, words)
    return result.match, {p.sku for p in result.products}


def with_stock(data, **units):
    return replace(data, stock={**data.stock, **{("D001", sku): n for sku, n in units.items()}})


@pytest.mark.parametrize(
    ("words", "sku"),
    [
        ("Parachute Coconut Oil 500 ml", "P001"),
        ("parachute 500ml", "P001"),
        ("parachute 500", "P001"),
        ("parachute half litre", "P001"),
        ("Parachute aadha litre", "P001"),
        ("parachute 1000 ml", "P003"),
        ("nihar 200 ml wala", "P017"),
        ("Saffola Gold 5 litre", "P007"),
        ("saffola gold five litre 5 l", "P007"),
        ("safola oats 1 kilo", "P010"),
        ("masala oats", "P011"),
        ("set wet deo", "P015"),
        ("shahad", "P019"),
        ("Parachute Advanced Jasmine", "P004"),
        ("sufola active kitne ka hai", "P008"),
        ("2 bottle saffola honey", "P019"),
    ],
)
def test_finds_one_product(data, words, sku):
    match, skus = find(data, words)
    assert skus == {sku}
    assert match is (Match.UNSURE if "five" in words else Match.FOUND)


def test_every_product_is_found_by_its_full_name_and_size(data):
    for product in data.products.values():
        assert find(data, f"{product.name} {product.pack_size}") == (Match.FOUND, {product.sku})


def test_small_bottle_is_never_guessed(data):
    match, skus = find(data, "Parachute small bottle")
    assert match is Match.SEVERAL
    assert {"P001", "P002", "P003"} <= skus


def test_full_name_beats_a_longer_name(data):
    assert find(data, "Saffola Oats") == (Match.SEVERAL, {"P009", "P010"})


def test_200_ml_parachute_could_be_three_products(data):
    assert find(data, "parachute 200 ml") == (Match.SEVERAL, {"P002", "P004", "P005"})


def test_cooking_oil_means_edible_oil(data):
    assert find(data, "cooking oil") == (Match.SEVERAL, {"P006", "P007", "P008"})


def test_hai_is_not_hair(data):
    assert find(data, "parachute hai") == find(data, "parachute")


def test_size_we_do_not_sell(data):
    assert find(data, "Saffola Gold 2 litre") == (Match.SIZE_NOT_SOLD, {"P006", "P007"})


def test_unknown_products_are_not_matched(data):
    assert find(data, "Dove soap") == (Match.NOT_FOUND, set())
    assert find(data, "") == (Match.NOT_FOUND, set())
    assert find(data, "750 ml") == (Match.NOT_FOUND, set())


def test_unsure_when_part_of_it_does_not_fit(data):
    result = search(data, "Livon shampoo")
    assert (result.match, result.not_understood) == (Match.UNSURE, ["shampoo"])
    assert find(data, "nihar jasmine")[0] is Match.UNSURE


def test_alternative_is_the_nearest_other_size_first(data):
    parachute = data.products["P001"]
    assert alternative(data, "R003", parachute).name == parachute.name
    assert alternative(with_stock(data, P001=0, P002=5, P003=5), "R003", parachute).sku == "P003"
    assert alternative(with_stock(data, P001=0, P002=5, P003=0), "R003", parachute).sku == "P002"


def test_alternative_is_a_similar_product_if_no_size_is_left(data):
    empty = with_stock(data, P001=0, P002=0, P003=0)
    other = alternative(empty, "R003", data.products["P001"])
    assert (other.sku, other.category) == ("P018", "Coconut oil")  # Nihar 500 ml, which he buys


def test_no_alternative_when_nothing_is_similar(data):
    assert alternative(data, "R003", data.products["P015"]) is None  # deodorant
    livon = with_stock(data, P012=0, P013=0)
    assert alternative(livon, "R003", data.products["P012"]) is None


def test_alternatives_are_always_in_stock_and_relevant(data):
    for shop in data.retailers:
        for product in data.products.values():
            other = alternative(data, shop, product)
            if other:
                assert other.sku != product.sku and data.stock_for(shop, other.sku) > 0
                assert other.category == product.category


def test_similar_products_use_real_names_and_every_size_can_be_read(data):
    assert set().union(*SIMILAR_PRODUCTS) <= {p.name for p in data.products.values()}
    assert pack_amount(data.products["P007"]) == ("ml", 5000)
    assert all(pack_amount(p)[1] > 0 for p in data.products.values())
