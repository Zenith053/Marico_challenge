import json
from dataclasses import replace

import pytest

from sales_brain import logs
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


def test_set_item_adds_changes_and_removes(call):
    assert call.set_item("P001", 10) == {
        "status": "ok", "sku": "P001", "product": "Parachute Coconut Oil", "pack_size": "500 ml",
        "units": 10, "price_inr": 176, "value_inr": 1760, "order_total_inr": 1760,
    }
    assert call.set_item("P001", 15)["units"] == 15  # the new total, not 10 + 15
    assert call.set_item("P010", 8)["order_total_inr"] == 15 * 176 + 8 * 280
    assert call.set_item("P001", 0)["order_total_inr"] == 8 * 280
    assert call.set_item("P001", 0)["status"] == "not_in_order"
    assert call._order == {"P010": 8}


def test_set_item_accepts_more_than_the_fair_share(call):
    # We would suggest 5 Saffola Gold, but 13 are in stock, so he can have them.
    assert call.set_item("P006", 13)["status"] == "ok"


def test_set_item_never_goes_over_the_stock(call):
    call.set_item("P001", 10)
    answer = call.set_item("P001", 500)
    assert (answer["status"], answer["available_units"], answer["units"]) == ("not_enough_stock", 134, 10)
    assert call._order == {"P001": 10}


def test_set_item_out_of_stock_offers_an_alternative(data):
    call = LiveCall(with_stock(data, P001=0), "R003", "test-call")
    answer = call.set_item("P001", 10)
    assert answer["status"] == "out_of_stock"
    assert answer["alternative"]["product"] == "Parachute Coconut Oil"
    assert call._order == {}


@pytest.mark.parametrize("unit", ["box", "boxes", "carton", "peti", "case", "", "few"])
def test_set_item_never_guesses_a_box(call, unit):
    assert call.set_item("P001", 2, unit)["status"] == "ask_pieces"
    assert call._order == {}


@pytest.mark.parametrize(
    ("sku", "quantity", "unit", "units"),
    [
        ("P006", 10, "litre", 10),  # Marico's rule for Saffola Gold 1 litre
        ("P007", 10, "litres", 2),
        ("P001", 2, "Litre", 4),
        ("P010", 3, "kg", 3),
        ("P001", 1, "dozen", 12),
        ("P001", 0.5, "dozen", 6),
        ("P011", 12, "sachets", 12),
        ("P001", 5.0, "bottles", 5),
    ],
)
def test_set_item_understands_units(call, sku, quantity, unit, units):
    assert call.set_item(sku, quantity, unit)["units"] == units


def test_set_item_asks_when_the_amount_does_not_fit_the_pack(call):
    assert call.set_item("P007", 12, "litre")["status"] == "ask_pieces"  # 5-litre packs
    assert call.set_item("P001", 2, "kg")["status"] == "ask_pieces"  # sold in ml


def test_set_item_checks_an_unusual_quantity_once(call):
    # He usually takes 9, so anything over 27 is unusual.
    assert call.set_item("P001", 27)["status"] == "ok"
    answer = call.set_item("P001", 90)
    assert (answer["status"], answer["heard_units"], answer["units"]) == ("check_quantity", 90, 27)
    assert (answer["usual_units"], answer["usual_of"]) == (9, "this_product")  # so the AI can say it
    assert call.set_item("P001", 90)["units"] == 90  # he said yes


def test_set_item_checks_a_large_quantity_of_something_he_never_bought(call):
    # He usually takes about 10 of a product, so anything over 30 is unusual.
    assert call.set_item("P020", 30)["status"] == "ok"
    answer = call.set_item("P020", 65)
    assert (answer["status"], answer["usual_units"], answer["usual_of"]) == ("check_quantity", 10, "his_other_products")
    assert call.set_item("P020", 65)["units"] == 65  # he said yes


def test_set_item_checks_again_if_the_unusual_quantity_is_different(call):
    assert call.set_item("P001", 90)["status"] == "check_quantity"
    assert call.set_item("P001", 99)["status"] == "check_quantity"
    assert call.set_item("P001", 9)["status"] == "ok"
    assert call.set_item("P001", 99)["status"] == "check_quantity"


def test_set_item_never_crashes_on_a_bad_request(call):
    assert call.set_item("P999", 5) == {"status": "unknown_product"}
    for wrong in (-1, 2.5, "5", None, True, float("nan"), float("inf")):
        assert call.set_item("P001", wrong)["status"] == "ask_pieces"
    assert call.set_item("P001", 5, None)["status"] == "ask_pieces"
    assert call._order == {}


def test_same_as_last_time(call):
    answer = call.same_as_last_time("P001")
    assert (answer["status"], answer["units"]) == ("ok", 6)
    assert call.same_as_last_time("P013") == {"status": "never_bought"}
    assert call.same_as_last_time("P999") == {"status": "unknown_product"}


def test_same_as_last_time_still_checks_stock(data):
    answer = LiveCall(with_stock(data, P001=4), "R003", "test-call").same_as_last_time("P001")
    assert (answer["status"], answer["available_units"]) == ("not_enough_stock", 4)


def test_read_order_gives_the_latest_quantities_and_total(call):
    assert call.read_order() == {"status": "empty", "items": [], "total_inr": 0}
    call.set_item("P001", 10)
    call.set_item("P010", 8)
    call.set_item("P001", 15)
    answer = call.read_order()
    assert [(i["sku"], i["units"], i["value_inr"]) for i in answer["items"]] == [
        ("P001", 15, 2640), ("P010", 8, 2240),
    ]
    assert (answer["status"], answer["total_inr"]) == ("ok", 4880)
    json.dumps(answer)


def test_read_order_leaves_out_refused_changes(call):
    call.set_item("P001", 10)
    call.set_item("P001", 500)
    call.set_item("P010", 2, "box")
    assert [(i["sku"], i["units"]) for i in call.read_order()["items"]] == [("P001", 10)]


def test_confirm_order_creates_the_record(call):
    call.set_item("P001", 15)
    call.read_order()
    answer = call.confirm_order()
    assert answer["status"] == "ok"
    assert answer["order"] == call.confirmed_order == {
        "order_id": "ORD-test-call", "call_id": "test-call", "order_date": "2026-11-20",
        "retailer_id": "R003", "distributor_id": "D001",
        "items": [{
            "sku": "P001", "product": "Parachute Coconut Oil", "pack_size": "500 ml",
            "units": 15, "price_inr": 176, "value_inr": 2640,
        }],
        "total_inr": 2640, "confirmation_status": "confirmed",
    }
    json.dumps(answer)


def test_nothing_is_confirmed_without_a_read_back(call):
    assert call.confirm_order() == {"status": "empty"}
    call.set_item("P001", 10)
    assert call.confirm_order() == {"status": "read_back_first"}
    assert call.confirmed_order is None


def test_a_correction_needs_a_new_read_back(call):
    call.set_item("P001", 10)
    call.read_order()
    call.set_item("P001", 15)
    assert call.confirm_order() == {"status": "read_back_first"}
    call.read_order()
    assert call.confirm_order()["order"]["items"][0]["units"] == 15


def test_after_a_correction_only_the_changes_need_saying(call):
    for sku, units in (("P001", 10), ("P019", 4), ("P010", 8)):
        call.set_item(sku, units)
    assert "changed" not in call.read_order(whole=False)  # he hasn't heard any of it yet
    call.set_item("P001", 5)
    call.set_item("P019", 0)
    call.set_item("P014", 6)
    answer = call.read_order(whole=False)
    assert [(i["sku"], i["units"]) for i in answer["changed"]] == [("P001", 5), ("P019", 0), ("P014", 6)]
    assert [i["sku"] for i in answer["items"]] == ["P001", "P010", "P014"]
    assert "changed" not in call.read_order(whole=False)  # he asked to hear it again
    assert call.confirm_order()["status"] == "ok"


def test_confirming_twice_does_not_create_a_second_order(call):
    call.set_item("P001", 10)
    call.read_order()
    first = call.confirm_order()["order"]
    assert call.confirm_order() == {"status": "already_confirmed", "order": first}


def test_one_more_thing_after_confirming(call):
    call.set_item("P001", 10)
    call.read_order()
    call.confirm_order()
    call.set_item("P010", 8)
    assert [i["sku"] for i in call.confirmed_order["items"]] == ["P001"]  # still stands
    assert call.confirm_order() == {"status": "read_back_first"}
    call.read_order()
    order = call.confirm_order()["order"]
    assert ([i["sku"] for i in order["items"]], order["order_id"]) == (["P001", "P010"], "ORD-test-call")


def test_cancelling_after_confirming(call):
    call.set_item("P001", 10)
    call.read_order()
    call.confirm_order()
    call.set_item("P001", 0)
    assert call.confirm_order() == {"status": "read_back_first"}
    call.read_order()
    answer = call.confirm_order()
    assert (answer["status"], answer["order"]["confirmation_status"]) == ("cancelled", "cancelled")
    assert (answer["order"]["items"], answer["order"]["total_inr"]) == ([], 0)


def test_stock_is_checked_again_when_he_confirms(data):
    live = with_stock(data, P001=20)
    call = LiveCall(live, "R003", "test-call")
    call.set_item("P001", 15)
    call.read_order()
    live.stock["D001", "P001"] = 8  # another shop has ordered
    answer = call.confirm_order()
    assert answer["status"] == "stock_changed"
    assert (answer["items"][0]["units"], answer["items"][0]["available_units"]) == (15, 8)
    assert call.confirmed_order is None
    call.set_item("P001", 8)
    call.read_order()
    assert call.confirm_order()["status"] == "ok"


def test_tools_write_to_the_live_log(call, monkeypatch):
    events = []
    monkeypatch.setattr("sales_brain.logs.call_event", lambda *what, **details: events.append((what, details)))
    call.set_item("P001", 2, "box")
    assert events == [(
        ("test-call", "set_item"),
        {"shop": "R003", "sku": "P001", "quantity": 2, "unit": "box", "status": "ask_pieces"},
    )]


def test_note_outcome_records_a_complaint_once(call):
    for _ in range(2):
        assert call.note_outcome("complaint", "Last order came 5 short")["status"] == "ok"
    assert call.notes == [{
        "call_id": "test-call", "retailer_id": "R003", "kind": "complaint",
        "details": "Last order came 5 short", "callback_day": None, "callback_time": None,
    }]
    assert call.confirmed_order is None


def test_a_callback_needs_a_day(call):
    assert call.note_outcome("callback", "Busy now")["status"] == "ask_time"
    assert call.notes == []
    assert call.note_outcome("callback", "Busy now", "2026-11-20", "17:00")["status"] == "ok"
    assert (call.notes[0]["callback_day"], call.notes[0]["callback_time"]) == ("2026-11-20", "17:00")


@pytest.mark.parametrize("day, at", [("2026-11-19", "17:00"), ("tomorrow", ""), ("2026-11-21", "5 PM")])
def test_a_callback_time_must_be_usable(call, day, at):
    assert call.note_outcome("callback", "Busy now", day, at)["status"] == "check_time"
    assert call.notes == []


def test_a_new_callback_time_replaces_the_old_one(call):
    call.note_outcome("human_request", "Wants a person")
    call.note_outcome("human_request", "Wants a person", "2026-11-21", "10:00")
    assert [n["callback_day"] for n in call.notes] == ["2026-11-21"]


def test_note_outcome_refuses_an_unknown_kind(call):
    answer = call.note_outcome("refund", "Wants money back")
    assert answer["status"] == "unknown_kind" and "complaint" in answer["kinds"]
    assert call.notes == []


def test_the_log_does_not_keep_the_shopkeepers_words(call, temporary_logs):
    logs.start(live_mode=True)
    call.note_outcome("complaint", "Ramesh delivered it broken")
    logs.stop()
    log = (temporary_logs / "live.log").read_text()
    assert "complaint" in log and "Ramesh" not in log
