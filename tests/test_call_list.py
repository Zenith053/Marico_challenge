from dataclasses import replace
from datetime import date, timedelta

import pytest

from sales_brain import settings
from sales_brain.call_list import Reason, call_list, check_shop, main
from sales_brain.data import load


@pytest.fixture(scope="module")
def data():
    return load()


@pytest.fixture(scope="module")
def calls(data):
    return call_list(data)


def with_shop(data, shop_id, **changes):
    shop = replace(data.retailers[shop_id], **changes)
    return replace(data, retailers={**data.retailers, shop_id: shop})


def with_order(data, shop_id, **changes):
    """Keep only his Parachute 500 ml purchase, with some values changed."""
    purchase = next(p for p in data.purchases[shop_id] if p.sku == "P001")
    return replace(data, purchases={**data.purchases, shop_id: [replace(purchase, **changes)]})


def ordered(days_ago):
    return {"order_date": settings.TODAY - timedelta(days=days_ago), "days_since": days_ago}


def test_do_not_call_shops_never_appear(data, calls):
    listed = {call.shop.id for call in calls.today + calls.waiting}
    assert not listed & {"R001", "R025", "R082"}
    for days in range(0, 120, 10):
        assert check_shop(data, "R001", settings.TODAY + timedelta(days=days)) is None


def test_respects_the_daily_limit_and_lists_no_shop_twice(calls):
    ids = [call.shop.id for call in calls.today + calls.waiting]
    assert len(calls.today) == settings.CALLS_PER_DAY
    assert len(ids) == len(set(ids))


def test_shops_with_the_most_sales_at_risk_go_first(calls):
    lowest_today = min(call.sales_at_risk_inr for call in calls.today)
    assert all(call.sales_at_risk_inr <= lowest_today for call in calls.waiting)


def test_calls_follow_the_preferred_slots(calls):
    order = [(call.shop.call_from, -call.sales_at_risk_inr) for call in calls.today]
    assert order == sorted(order)


def test_friends_provisions_is_due(data):
    call = check_shop(data, "R003")
    assert call.reasons == (Reason.RUNNING_LOW,)
    assert call.sales_at_risk_inr == 4813  # low products are worth more than a typical order
    assert "P001" in {product.sku for product in call.low}


@pytest.fixture
def only_parachute(data):
    """Friends Provisions with one product, which is likely low. His usual 9 are worth ₹1,584."""
    return with_order(data, "R003", last_quantity=4, previous_quantity=14, **ordered(14))


def test_one_low_product_is_enough_if_it_is_worth_a_quarter_of_an_order(only_parachute, monkeypatch):
    # A typical order is ₹4,813.
    call = check_shop(only_parachute, "R003")
    assert (call.reasons, call.low_value_inr) == ((Reason.RUNNING_LOW,), 1584)
    monkeypatch.setattr(settings, "WORTH_A_CALL", 0.5)
    assert check_shop(only_parachute, "R003") is None


def test_does_not_call_about_products_the_distributor_has_run_out_of(only_parachute):
    assert check_shop(only_parachute, "R003") is not None
    empty = replace(only_parachute, stock={**only_parachute.stock, ("D001", "P001"): 0})
    assert check_shop(empty, "R003") is None


def test_rests_after_an_order(data):
    # He orders every 12 days, so he rests for 3. One unit is gone by then.
    for days_ago, due in [(0, False), (2, False), (3, True)]:
        shop = with_order(data, "R003", last_quantity=1, previous_quantity=20, **ordered(days_ago))
        assert (check_shop(shop, "R003") is not None) == due


def test_calls_an_overdue_shop_even_if_nothing_is_low(data):
    # Every 10 days plus 20% is 12 days.
    shop = with_shop(data, "R003", order_every_days=10)
    for days_ago, due in [(11, False), (12, True)]:
        call = check_shop(with_order(shop, "R003", last_quantity=100, **ordered(days_ago)), "R003")
        assert (call is not None) == due
    assert (call.reasons, call.low) == ((Reason.OVERDUE,), [])


def test_a_shop_with_no_purchases_is_skipped(data):
    assert check_shop(replace(data, purchases={**data.purchases, "R003": []}), "R003") is None


def test_nobody_is_due_before_the_first_order(data):
    assert call_list(data, date(2026, 1, 1)).today == []


def test_view(capsys):
    assert main() == 0
    output = capsys.readouterr().out
    assert "Calls for 20 Nov 2026: 20 shops" in output
    assert output.index("10:00 to 12:00") < output.index("17:00 to 19:00")
    assert "R014 Kumar Stores, Vijayawada (Telugu): ₹12,026 at risk" in output
    assert "69 more shops are due" in output
