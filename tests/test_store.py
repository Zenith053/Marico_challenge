from dataclasses import replace
from datetime import date, time, timedelta

from pathlib import Path

import pytest

from agent.conversation import Conversation
from agent.ai import Answer
from agent.instructions import for_shop
from sales_brain import settings, store as store_module
from sales_brain.call_list import Reason, call_list, check_shop
from sales_brain.cross_sell import pick_new_product
from sales_brain.data import Callback, Memory, load
from sales_brain.live_call import LiveCall
from sales_brain.share import fair_shares
from sales_brain.shelf import estimate
from sales_brain.store import Store
from sales_brain.suggest import plan

DAY = settings.SNAPSHOT_DATE


def later(days):
    return DAY + timedelta(days=days)


@pytest.fixture(scope="module")
def workbook():
    return load()


@pytest.fixture
def store(workbook):
    store = Store(workbook)
    yield store
    store.close()


class Calls:
    """Makes calls without an AI."""

    def __init__(self, workbook, store):
        self.workbook, self.store, self.count = workbook, store, 0

    def data(self, day=DAY):
        return self.store.update(self.workbook, day)

    def start(self, shop="R003", day=DAY, answered=True):
        self.count += 1
        call_id, data = f"call-{self.count}", self.data(day)
        call = LiveCall(data, shop, call_id, day, self.store)
        self.store.start_call(call_id, shop, day, plan(data, shop, today=day).to_save())
        if answered:
            self.store.answered(call_id)
        return call

    def order(self, shop="R003", day=DAY, **units):
        call = self.start(shop, day)
        change(call, **units)
        return call


def change(call, **units):
    for sku, quantity in units.items():
        while call.set_item(sku, quantity)["status"] == "check_quantity":
            pass
    call.read_order()
    return call.confirm_order()["status"]


@pytest.fixture
def calls(workbook, store):
    return Calls(workbook, store)


def purchase(data, shop, sku):
    return next(p for p in data.purchases[shop] if p.sku == sku)


# Orders and stock

def test_a_new_database_changes_nothing(workbook, calls):
    data = calls.data()
    assert (data.stock, data.purchases, data.retailers) == (workbook.stock, workbook.purchases, workbook.retailers)
    assert data.memory == {}


def test_an_order_reduces_stock_and_updates_the_history(workbook, calls):
    calls.order(P001=10)
    data, before = calls.data(later(1)), purchase(workbook, "R003", "P001")
    assert data.stock_for("R003", "P001") == 124
    now = purchase(data, "R003", "P001")
    assert (now.last_quantity, now.previous_quantity, now.order_date, now.days_since) == (10, 6, DAY, 1)
    assert now.monthly_average == before.monthly_average
    assert workbook.stock_for("R003", "P001") == 134


def test_it_is_all_still_there_after_a_restart(workbook, calls, store):
    calls.order(P001=10)
    store.close()
    again = Store(workbook)
    assert again.update(workbook).stock_for("R003", "P001") == 124
    again.close()


def test_what_was_left_before_the_order_is_added_to_the_shelf(calls):
    call = calls.start()
    call.update_shelf("P001", 5)
    change(call, P001=10)
    assert estimate(purchase(calls.data(), "R003", "P001"), today=DAY).units_left == 15


def test_his_count_is_remembered_without_an_order(calls):
    calls.start().update_shelf("P001", 50)
    item = estimate(purchase(calls.data(later(3)), "R003", "P001"), today=later(3))
    assert item.units_left == pytest.approx(50 - 3 * item.daily_sales)


def test_changing_a_confirmed_order_corrects_the_stock(calls):
    call = calls.order(P001=10, P019=4)
    assert change(call, P001=15, P019=0) == "ok"
    data = calls.data()
    assert (data.stock_for("R003", "P001"), data.stock_for("R003", "P019")) == (119, 49)
    assert change(call, P001=0) == "cancelled"
    assert calls.data().stock_for("R003", "P001") == 134


def test_he_can_still_change_an_order_that_took_all_the_stock(calls):
    call = calls.order(P006=13)
    assert calls.data().stock_for("R003", "P006") == 0
    assert change(call, P006=12) == "ok"
    assert calls.data().stock_for("R003", "P006") == 1


def test_two_shops_cannot_buy_the_same_stock(workbook, calls):
    other = next(s.id for s in workbook.retailers.values()
                 if s.distributor_id == "D001" and s.id != "R003" and not s.do_not_call)
    first, second = calls.start("R003"), calls.start(other)
    for call in (first, second):
        while call.set_item("P006", 10)["status"] == "check_quantity":
            pass
        call.read_order()
    assert first.confirm_order()["status"] == "ok"
    answer = second.confirm_order()
    assert answer["status"] == "stock_changed" and answer["items"][0]["available_units"] == 3
    assert second.confirmed_order is None
    assert [order["retailer_id"] for order in calls.store.orders()] == ["R003"]


def test_the_stock_is_checked_again_while_saving(calls, store):
    """Another call takes the stock after our check but before we save."""
    call = calls.start()
    call.set_item("P006", 10)
    call.set_item("P001", 5)
    call.read_order()
    save = store.save_order

    def slow_save(order, left):
        store._db.execute("UPDATE stock SET units = 2 WHERE distributor_id = 'D001' AND sku = 'P006'")
        return save(order, left)

    call._store = type("Slow", (), {"save_order": staticmethod(slow_save), "stock": store.stock})()
    assert call.confirm_order()["status"] == "stock_changed"
    assert call.confirmed_order is None and store.orders() == []
    assert store.stock("D001", "P001") == 134  # nothing is half saved


# Call list

def test_do_not_call_is_remembered(calls):
    calls.start().note_outcome("do_not_call", "Doesn't want calls")
    data = calls.data(later(60))
    assert data.retailers["R003"].do_not_call
    assert check_shop(data, "R003", later(60)) is None
    with pytest.raises(ValueError):
        LiveCall(data, "R003", "again")


def test_a_callback_goes_first_at_the_time_he_chose(calls):
    assert "R003" not in [c.shop.id for c in call_list(calls.data()).today]  # 38th on the list
    calls.start().note_outcome("callback", "Busy", later(1).isoformat(), "11:30")
    assert check_shop(calls.data(), "R003") is None  # not before the day he chose
    data = calls.data(later(1))
    assert data.memory_of("R003").callback == Callback(later(1), time(11, 30))
    call = next(c for c in call_list(data, later(1)).today if c.shop.id == "R003")
    assert Reason.CALLBACK in call.reasons and call.start == time(11, 30)


def test_a_callback_later_the_same_day_is_allowed(calls):
    calls.start().note_outcome("callback", "Busy", DAY.isoformat(), "17:00")
    assert check_shop(calls.data(), "R003").callback_at == time(17)


def test_a_missed_callback_stays_on_the_list_until_he_answers(calls):
    calls.start().note_outcome("callback", "Busy", later(1).isoformat(), "11:30")
    calls.start(day=later(1), answered=False)
    call = check_shop(calls.data(later(2)), "R003", later(2))
    assert call.is_callback and call.callback_at is None
    calls.start(day=later(2))
    assert calls.data(later(2)).memory_of("R003").callback is None


def due(calls, days=5):
    return [check_shop(calls.data(later(n)), "R003", later(n)) is not None for n in range(days)]


def test_we_wait_three_days_after_a_no_even_if_he_is_out(calls):
    assert check_shop(calls.data(), "R003")
    calls.start().note_outcome("not_interested", "Has enough")
    assert due(calls) == [False, False, False, True, True]


def test_if_he_went_quiet_and_must_be_out_we_try_once_more_the_next_day(calls):
    calls.start()  # Parachute 500 ml and others finished days ago
    assert due(calls) == [False, True, True, True, True]
    calls.start(day=later(1))
    assert due(calls) == [False, False, False, False, True]


def test_if_he_went_quiet_but_may_have_stock_we_wait_three_days(calls):
    call = calls.start()
    for bought in calls.workbook.purchases["R003"]:
        call.update_shelf(bought.sku, 1)
    assert not any(check_shop(calls.data(later(n)), "R003", later(n)) for n in range(3))


def test_an_order_starts_the_count_again(calls):
    calls.start()
    calls.start(day=later(1))
    assert calls.data().memory_of("R003").calls_without_order == 2
    calls.order(day=later(4), P001=10)
    assert calls.data().memory_of("R003").calls_without_order == 0


def test_we_can_try_again_if_nobody_answered(calls):
    calls.start(answered=False)
    assert check_shop(calls.data(), "R003")


def test_products_he_left_out_do_not_bring_the_call_forward(calls):
    calls.order(P001=11, P010=10)  # Saffola Oats 500 g (P009) was low too, but he left it out
    assert calls.data().memory_of("R003").not_taken["P009"] == DAY
    assert check_shop(calls.data(later(3)), "R003", later(3)) is None
    usual_gap = later(12)
    assert "P009" in [p.sku for p in check_shop(calls.data(usual_gap), "R003", usual_gap).low]
    calls.order(day=usual_gap, P009=8)
    assert "P009" not in calls.data(usual_gap).memory_of("R003").not_taken


@pytest.mark.parametrize("kind", ["wrong_number", "human_request"])
def test_the_team_must_act_before_the_ai_calls_again(calls, store, kind):
    calls.start().note_outcome(kind, "Details")
    assert check_shop(calls.data(later(9)), "R003", later(9)) is None
    assert store.mark_done(store.follow_ups()[0]["id"])
    assert check_shop(calls.data(later(9)), "R003", later(9))


# New products

def test_a_refused_new_product_is_left_out_for_three_calls(calls):
    offered = []
    for n in range(5):
        day = later(n * 10)
        offered.append(pick_new_product(calls.data(day), "R003").product.sku)
        calls.order(day=day, P001=5)
    assert offered[0] == "P013"
    assert len(set(offered[:4])) == 4  # a different one each time
    assert offered[4] == "P013"


def test_a_new_product_is_not_refused_if_nothing_was_ordered(calls):
    calls.start().note_outcome("not_interested", "Has enough")
    assert pick_new_product(calls.data(later(5)), "R003").product.sku == "P013"


def test_a_trial_is_asked_about_and_then_settled(calls):
    calls.order(P001=5, P013=3)
    data = calls.data(later(10))
    assert data.memory_of("R003").trial == "P013"
    assert pick_new_product(data, "R003") is None
    assert "## Trying now\n- Livon Serum 50 ml (P013)" in for_shop(data, "R003", later(10))

    assert calls.start(day=later(10)).note_trial("P013", "too_early")["status"] == "ok"
    assert calls.data(later(20)).memory_of("R003").trial == "P013"

    calls.start(day=later(20)).note_trial("P013", "not_selling")
    data = calls.data(later(60))
    assert data.memory_of("R003").trial is None
    result = plan(data, "R003", today=later(60))
    assert "P013" not in [sku for sku, _, _ in result.to_save()]


def test_a_product_ordered_twice_becomes_regular(calls):
    calls.order(P013=3)
    calls.order(day=later(15), P013=4)
    data = calls.data(later(15))
    now = purchase(data, "R003", "P013")
    assert now.monthly_average == 6  # 3 sold in 15 days
    assert data.memory_of("R003").trial is None
    late = later(60)
    result = plan(calls.data(late), "R003", today=late)
    assert "P013" in [s.product.sku for m in result.lead + result.later + result.waiting for s in m.sizes]


def test_note_trial_needs_a_product_he_has_bought(calls):
    call = calls.start()
    assert call.note_trial("P013", "selling")["status"] == "never_bought"
    assert call.note_trial("P999", "selling")["status"] == "unknown_product"
    assert call.note_trial("P001", "great")["status"] == "unknown_result"


# What he couldn't get, and how he reacted. Livon Serum 100 ml (P012) is out of stock at D001.

ANGRY = "kabhi saaman rehta hi nahi hai"


def test_what_he_could_not_get_is_offered_first_once_it_is_back(calls, store):
    call = calls.start()
    assert call.set_item("P012", 6)["status"] == "out_of_stock"
    call.note_reaction("frustrated", ANGRY, "P012")
    memory = calls.data().memory_of("R003")
    assert (memory.missed["P012"].wanted, memory.missed["P012"].got, memory.upset) == (6, 0, True)

    day = later(3)
    text = for_shop(calls.data(day), "R003", day)
    assert f'On 20 November they were frustrated and said: "{ANGRY}"' in text
    assert "still has none. Don't bring it up." in text and "## Back in stock" not in text
    assert Reason.BACK_IN_STOCK not in check_shop(calls.data(day), "R003", day).reasons

    assert store.set_stock("D001", "P012", 40)
    data = calls.data(day)
    assert [(b.product.sku, b.units) for b in plan(data, "R003", today=day).back] == [("P012", 6)]
    assert "(P012): on 20 November they wanted 6 and got none, suggest 6" in for_shop(data, "R003", day)
    assert Reason.BACK_IN_STOCK in check_shop(data, "R003", day).reasons

    calls.order(day=day, P012=6)
    assert not calls.data(day).memory_of("R003").missed


def test_he_is_put_only_a_little_ahead(calls, store):
    before = check_shop(calls.data(later(3)), "R003", later(3))
    assert before.weight == 1
    call = calls.start()
    call.set_item("P012", 1)
    store.set_stock("D001", "P012", 40)
    assert check_shop(calls.data(later(3)), "R003", later(3)).weight == pytest.approx(1.1)
    call.note_reaction("frustrated", ANGRY)
    upset = check_shop(calls.data(later(3)), "R003", later(3))
    assert upset.weight == pytest.approx(1.2)
    assert upset.priority == pytest.approx(upset.sales_at_risk_inr * 1.2)
    calls.start(day=later(3)).note_reaction("pleased", "bahut badhiya")
    assert not calls.data(later(3)).memory_of("R003").upset


def test_being_upset_alone_does_not_change_the_order_of_calls(calls):
    calls.start().note_reaction("frustrated", "bahut mehenga hai")
    assert check_shop(calls.data(later(3)), "R003", later(3)).weight == 1


def test_his_share_of_a_short_product_is_a_little_bigger(calls, store):
    call = calls.start()
    assert call.set_item("P006", 20)["status"] == "not_enough_stock"  # Saffola Gold, short for everyone
    call.note_reaction("frustrated", ANGRY)
    for stock, usual, now in [(13, 5, 5), (11, 4, 5), (9, 3, 4)]:  # asking for 20 doesn't get him 20
        store.set_stock("D001", "P006", stock)
        data = calls.data()
        assert fair_shares(replace(data, memory={}), "R003")["P006"] == usual
        assert fair_shares(data, "R003")["P006"] == now


# When he says we call too often

TOO_OFTEN = "roz roz phone kyun karte ho"


def test_we_call_less_often_and_suggest_a_little_more(calls):
    gap = calls.workbook.retailers["R003"].order_every_days
    usual = {s.product.sku: s.units for m in plan(calls.data(later(9)), "R003", today=later(9)).lead for s in m.sizes}

    calls.start().note_reaction("too_many_calls", TOO_OFTEN)
    memory = calls.data().memory_of("R003")
    assert memory.fewer_calls == 1 and not memory.upset  # so it never moves him up the call list
    due = next(day for day in range(1, 30) if check_shop(calls.data(later(day)), "R003", later(day)))
    assert due == -(-gap // 2)  # half his usual gap, instead of the next day
    now = {s.product.sku: s.units for m in plan(calls.data(later(9)), "R003", today=later(9)).lead for s in m.sizes}
    assert now["P001"] > usual["P001"] and all(now[sku] <= units * 1.2 for sku, units in usual.items() if sku in now)
    assert "we now call less often and suggest a little more" in for_shop(calls.data(later(9)), "R003", later(9))


def test_each_complaint_is_a_step_and_orders_bring_us_back(calls):
    for day in range(5):
        calls.start(day=later(day)).note_reaction("too_many_calls", TOO_OFTEN)
    steps = [calls.data(later(5)).memory_of("R003").fewer_calls]
    for day in range(5, 12):
        calls.order(day=later(day), P001=5)
        steps.append(calls.data(later(day)).memory_of("R003").fewer_calls)
    assert steps == [3, 3, 2, 2, 1, 1, 0, 0]


def test_a_callback_he_asked_for_is_still_made(calls):
    call = calls.start()
    call.note_reaction("too_many_calls", TOO_OFTEN)
    call.note_outcome("callback", "Tomorrow", later(1).isoformat())
    assert check_shop(calls.data(later(1)), "R003", later(1)).is_callback


def test_a_smaller_number_that_fits_is_not_a_miss(calls):
    call = calls.start()
    call.set_item("P001", 500)  # 134 in stock, so perhaps we heard it wrong
    assert change(call, P001=10) == "ok"
    assert not calls.data().memory_of("R003").missed
    call = calls.start("R004")
    call.set_item("P006", 20)
    assert change(call, P006=13) == "ok"  # he took all there was
    missed = calls.data().memory_of("R004").missed["P006"]
    assert (missed.wanted, missed.got) == (20, 13)


def test_it_is_forgotten_when_he_turns_it_down_or_after_a_while(calls, store):
    calls.start().set_item("P012", 6)
    assert calls.data(later(60)).memory_of("R003").missed
    assert not calls.data(later(61)).memory_of("R003").missed
    store.set_stock("D001", "P012", 40)
    calls.start(day=later(1))  # he answered, but the call went nowhere
    assert calls.data(later(1)).memory_of("R003").missed
    calls.order(day=later(2), P001=10)  # we offered it and he left it out
    assert not calls.data(later(2)).memory_of("R003").missed


# What the AI is told

def test_the_ai_is_told_about_an_open_complaint(calls, store):
    assert "From earlier calls" not in for_shop(calls.data(), "R003")
    calls.start().note_outcome("complaint", "Ordered 12 Parachute, received 6")
    text = for_shop(calls.data(later(4)), "R003", later(4))
    assert "Complaint on 20 November, still with the team: Ordered 12 Parachute, received 6." in text
    store.mark_done(store.follow_ups()[0]["id"])
    assert "Complaint on" not in for_shop(calls.data(later(4)), "R003", later(4))


def test_the_ai_is_told_he_asked_for_the_call(calls):
    calls.start().note_outcome("callback", "Busy", later(1).isoformat())
    assert "They asked for this call" in for_shop(calls.data(later(1)), "R003", later(1))


def test_a_conversation_is_saved(workbook, store):
    class AI:
        def answer(self, history):
            return Answer("Namaste", [], [])

    talk = Conversation(store.update(workbook), "R003", "talk", ai=AI(), store=store)
    talk.start()
    assert store.update(workbook).memory_of("R003").last_call is None  # nobody has spoken yet
    talk.say("haan bolo")
    assert store.update(workbook).memory_of("R003").last_call == DAY


# Command line

def test_command_line(calls, capsys):
    calls.order(P001=10).note_outcome("complaint", "Came short")
    calls.start("R004").note_outcome("not_interested", "No")
    assert store_module.main([]) == 0
    shown = capsys.readouterr().out
    assert "R003 Friends Provisions: ₹1,760 confirmed, P001 x 10" in shown
    assert "Open follow-ups: 1\n  1. 2026-11-20 R003 Friends Provisions: complaint, Came short" in shown
    assert store_module.main(["done", "1"]) == 0
    assert store_module.main(["done", "1"]) == 1
    assert store_module.main(["what"]) == 2
    call = calls.start("R004")
    call.set_item("P012", 6)
    call.note_reaction("frustrated", ANGRY)
    assert store_module.main(["stock", "D001", "P012", "40"]) == 0
    assert store_module.main(["stock", "D001", "P999", "40"]) == 1
    capsys.readouterr()
    store_module.main([])
    shown = capsys.readouterr().out
    assert "wanted 6 Livon Serum 100 ml (P012), got 0, 40 in stock now" in shown and f'frustrated, "{ANGRY}"' in shown
    calls.store.close()
    assert store_module.main(["reset"]) == 0
    if isinstance(settings.DATABASE, Path):
        assert not settings.DATABASE.exists()
    else:  # MySQL: no tables left
        assert Store(load()).orders() == []


def test_a_call_reads_only_its_distributors_shops(calls, workbook):
    calls.order(P001=10).note_outcome("callback", "Call at 5", callback_day="2026-11-21", callback_time="17:00")
    calls.order("R011", P002=3)  # another distributor
    calls.store.close()
    store = Store(workbook)
    full = store.update(workbook)
    some = store.update(workbook, shops=["R003", "R004"])
    assert some.memory_of("R003") == full.memory_of("R003") and some.purchases["R003"] == full.purchases["R003"]
    assert some.memory_of("R011") == Memory() and some.purchases["R011"] == workbook.purchases["R011"]  # not read
    assert some.retailers is workbook.retailers  # nothing changed, so worked-out lists can be kept
    assert store.update(workbook, shops=[]).memory == {}


def test_saved_calls_move_to_another_database(calls, workbook, tmp_path):
    calls.order(P001=10)
    calls.store.close()
    old = tmp_path / "old.db"
    settings.DATABASE.rename(old) if isinstance(settings.DATABASE, Path) else None
    if not old.exists():
        pytest.skip("only from a SQLite file")
    store = Store(workbook)
    assert "1 calls" in store.copy_from(old) and len(store.orders()) == 1
    assert store.stock("D001", "P001") == 124  # the stock it had, not the workbook's
    assert [call["call_id"] for call in store.history()] == ["call-1"]  # shown as over
