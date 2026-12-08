"""Decides which shops to call today, when and in what order (decisions 1 and 8).

Run `python -m sales_brain.call_list` to see today's calls.
"""

import sys
from dataclasses import dataclass
from datetime import date, time
from enum import Enum
from itertools import groupby

from sales_brain import logs, settings
from sales_brain.data import Data, DataError, Product, Retailer
from sales_brain.share import extra_weight
from sales_brain.shelf import Label, shelf
from sales_brain.store import open_store

log = logs.build.getChild("call_list")


class Reason(Enum):
    CALLBACK = "asked us to call back"
    RUNNING_LOW = "running low"
    OVERDUE = "overdue for an order"
    BACK_IN_STOCK = "what he couldn't get is back"


@dataclass(frozen=True)
class Call:
    shop: Retailer
    reasons: tuple[Reason, ...]
    low: list[Product]  # likely low and in stock at the distributor, highest value first
    low_value_inr: float  # his usual quantity of each low product, at the billing price
    days_since_order: int
    callback_at: time | None = None  # the time he chose, if he asked for a callback
    weight: float = 1  # over 1 if we now have something he couldn't get

    @property
    def is_callback(self) -> bool:
        return Reason.CALLBACK in self.reasons

    @property
    def start(self) -> time:
        return self.callback_at or self.shop.call_from

    @property
    def sales_at_risk_inr(self) -> float:
        """What he could order now. A typical order is the most we expect from one call."""
        return min(self.low_value_inr, self.shop.typical_order_inr)

    @property
    def priority(self) -> float:
        return self.sales_at_risk_inr * self.weight


@dataclass(frozen=True)
class CallList:
    today: list[Call]  # in calling order: by start time, then callbacks, then most sales at risk
    waiting: list[Call]  # also due, but over today's limit


def check_shop(data: Data, retailer_id: str, today: date = settings.TODAY) -> Call | None:
    """Why to call this shop today, or None if we shouldn't."""
    shop = data.retailers[retailer_id]
    purchases = {p.sku: p for p in data.purchases[retailer_id]}
    memory = data.memory_of(retailer_id)
    if shop.do_not_call or memory.on_hold or not purchases:
        return None
    if memory.callback and memory.callback.day > today:
        return None
    days_since_order = min((today - p.order_date).days for p in purchases.values())
    rest = shop.order_every_days * (settings.REST_AFTER_ORDER + settings.WAIT_PER_STEP * memory.fewer_calls)
    if memory.callback is None and (
        days_since_order < rest
        or (memory.fewer_calls and memory.last_call and (today - memory.last_call).days < rest)
        or memory.last_call == today
    ):
        return None
    # He answered lately and didn't order, so call only if he must be out of stock. If he told us
    # clearly that he doesn't want to order or be called so often, or if we have already tried
    # once more, we wait.
    only_if_out = False
    if memory.callback is None and memory.no_order and (today - memory.no_order).days < settings.DAYS_AFTER_NO_ORDER:
        if memory.said_no or memory.fewer_calls or memory.calls_without_order > 1:
            return None
        only_if_out = True

    # If he left a product out of his order, don't call about it again before his next usual order.
    left_out = {
        sku for sku, day in memory.not_taken.items() if (today - day).days < shop.order_every_days
    }
    values, out_value = {}, 0
    for item in shelf(data, retailer_id, today=today):
        if item.sku in left_out:
            continue
        if item.label is Label.LIKELY_LOW and data.stock_for(retailer_id, item.sku) > 0:
            bought = purchases[item.sku]
            usual = (bought.last_quantity + bought.previous_quantity) / 2
            values[item.sku] = usual * data.products[item.sku].price_inr
            out_value += values[item.sku] if item.surely_out else 0
    if only_if_out and (not out_value or out_value < shop.typical_order_inr * settings.WORTH_A_CALL):
        return None
    back = [
        sku for sku in memory.missed
        if data.stock_for(retailer_id, sku) >= data.products[sku].min_order_units
    ]
    for sku in back:
        missed = memory.missed[sku]
        units = min(max((missed.wanted or 0) - missed.got, 1), data.stock_for(retailer_id, sku))
        values.setdefault(sku, units * data.products[sku].price_inr)  # if low, it already counts
    low_value = sum(values.values())

    reasons = [Reason.CALLBACK] if memory.callback else []
    if low_value and low_value >= shop.typical_order_inr * settings.WORTH_A_CALL:
        reasons.append(Reason.RUNNING_LOW)
    # Rounded so that exactly 20% over the usual gap counts as overdue.
    if days_since_order >= round(shop.order_every_days * (1 + settings.OVERDUE_BUFFER), 6):
        reasons.append(Reason.OVERDUE)
    if not reasons:
        return None
    if back:
        reasons.append(Reason.BACK_IN_STOCK)
    low = [data.products[sku] for sku in sorted(values, key=lambda sku: (-values[sku], sku))]
    # If the day he chose has passed, his time has too, so use his usual slot.
    at = memory.callback.at if memory.callback and memory.callback.day == today else None
    return Call(shop, tuple(reasons), low, low_value, days_since_order, at, extra_weight(memory) if back else 1)


def call_list(data: Data, today: date = settings.TODAY, limit: int = settings.CALLS_PER_DAY) -> CallList:
    """Pick callbacks and the shops with the most sales at risk, then put them in their slots."""
    due = [call for shop_id in data.retailers if (call := check_shop(data, shop_id, today))]
    due.sort(key=lambda call: (not call.is_callback, -call.priority, -call.days_since_order, call.shop.id))
    chosen, waiting = due[:limit], due[limit:]
    chosen.sort(key=_slot)  # keeps the order within each slot
    log.info("%s: %d shops due, calling %d", today, len(due), len(chosen))
    log.debug("Calling %s", [call.shop.id for call in chosen])
    return CallList(chosen, waiting)


def _slot(call: Call) -> tuple:
    """Start and end. A time he chose has no end, and comes before a slot that starts with it."""
    return call.start, time.min if call.callback_at else call.shop.call_until


def main() -> int:
    logs.start()
    try:
        data, _ = open_store()
        result = call_list(data)
    except (DataError, OSError, ValueError) as problem:
        log.error("%s", problem)
        print(problem, file=sys.stderr)
        return 1

    print(f"Calls for {settings.TODAY:%d %b %Y}: {len(result.today)} shops")
    for (start, end), calls in groupby(result.today, key=_slot):
        print(f"\n{start:%H:%M} onwards" if end == time.min else f"\n{start:%H:%M} to {end:%H:%M}")
        for call in calls:
            shop = call.shop
            print(
                f"  {shop.id} {shop.name}, {shop.city} ({shop.language}): "
                f"₹{call.sales_at_risk_inr:,.0f} at risk, {' and '.join(r.value for r in call.reasons)}"
            )
            names = [f"{p.name} {p.pack_size}" for p in call.low]
            more = f" and {len(names) - 3} more" if len(names) > 3 else ""
            print(f"    low: {', '.join(names[:3]) or 'nothing for sure'}{more}")
            print(f"    last order {call.days_since_order} days ago, usually every {shop.order_every_days}")
    print(f"\n{len(result.waiting)} more shops are due and will wait for another day.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
