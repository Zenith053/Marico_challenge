import json
from dataclasses import replace

import pytest

from sales_brain.data import load
from sales_brain.live_call import LiveCall


@pytest.fixture(scope="module")
def data():
    return load()


@pytest.fixture
def call(data):
    return LiveCall(data, "R003", "test-call")


def with_stock(data, **units):
    return replace(data, stock={**data.stock, **{("D001", sku): n for sku, n in units.items()}})


def test_cannot_open_a_call_to_a_do_not_call_shop(data):
    with pytest.raises(ValueError, match="asked not to be called"):
        LiveCall(data, "R001", "test-call")


def test_find_product_gives_price_and_stock(call):
    answer = call.find_product("Parachute 500 ml")
    assert answer == {
        "status": "found",
        "products": [{
            "sku": "P001", "product": "Parachute Coconut Oil", "pack_size": "500 ml",
            "price_inr": 176, "mrp_inr": 220, "available_units": 134, "last_quantity": 6,
        }],
    }
    json.dumps(answer)


def test_find_product_lists_what_he_buys_first(call):
    answer = call.find_product("Parachute small bottle")
    assert answer["status"] == "several"
    bought = [p["last_quantity"] is not None for p in answer["products"]]
    assert bought == sorted(bought, reverse=True) and any(bought) and not all(bought)


def test_find_product_offers_an_alternative_when_out_of_stock(data):
    answer = LiveCall(with_stock(data, P001=0), "R003", "test-call").find_product("Parachute 500 ml")
    assert answer["products"][0]["available_units"] == 0
    assert answer["alternative"]["product"] == "Parachute Coconut Oil"
    assert answer["alternative"]["available_units"] > 0


def test_find_product_says_so_when_there_is_no_alternative(data):
    answer = LiveCall(with_stock(data, P015=0), "R003", "test-call").find_product("set wet deo")
    assert answer["alternative"] is None


def test_find_product_not_found(call):
    assert call.find_product("Dove soap") == {
        "status": "not_found", "products": [], "not_understood": ["dove", "soap"],
    }
