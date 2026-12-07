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


def test_update_shelf_uses_his_count(call):
    # Parachute 500 ml: he sells 0.4 a day and orders every 12 days.
    assert call.update_shelf("P001", 0) == {
        "status": "low", "suggest_units": 11, "reason": "a little extra, as there is plenty in stock",
    }
    assert call.update_shelf("P001", 4) == {
        "status": "he_decides", "if_he_asks_units": 5,
        "reason": "what he usually needs, minus what he should have left",
    }
    assert call.update_shelf("P001", 20) == {"status": "enough"}


def test_update_shelf_suggests_his_fair_share(call):
    assert call.update_shelf("P006", 0)["suggest_units"] == 5


def test_update_shelf_remembers_earlier_counts(call):
    call.update_shelf("P001", 20)
    call.update_shelf("P010", 0)
    assert call._left == {"P001": 20, "P010": 0}


def test_update_shelf_when_the_distributor_has_none(data):
    answer = LiveCall(with_stock(data, P001=0), "R003", "test-call").update_shelf("P001", 0)
    assert answer["status"] == "out_of_stock"
    assert answer["alternative"]["product"] == "Parachute Coconut Oil"


def test_update_shelf_never_crashes_on_a_bad_request(call):
    assert call.update_shelf("P999", 5) == {"status": "unknown_product"}
    assert call.update_shelf("P013", 5) == {"status": "never_bought"}
    for wrong in (-1, 2.5, "5", None, True, float("nan"), float("inf")):
        assert call.update_shelf("P001", wrong) == {"status": "ask_pieces"}
    assert call.update_shelf("P001", 5.0)["status"] == "enough"  # 12.5 days
    assert call._left == {"P001": 5}
