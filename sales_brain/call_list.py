"""Decides which shops to call today, when and in what order (decisions 1 and 8).

Run `python -m sales_brain.call_list` to see today's calls.
"""

import sys
from dataclasses import dataclass
from datetime import date
from enum import Enum
from itertools import groupby

from sales_brain import logs, settings
from sales_brain.data import Data, DataError, Product, Retailer, load
from sales_brain.shelf import Label, shelf

log = logs.build.getChild("call_list")


class Reason(Enum):
    RUNNING_LOW = "running low"
    OVERDUE = "overdue for an order"


@dataclass(frozen=True)
class Call:
    shop: Retailer
    reasons: tuple[Reason, ...]
    low: list[Product]  # likely low and in stock at the distributor, highest value first
    low_value_inr: float  # his usual quantity of each low product, at the billing price
    days_since_order: int

    @property
    def sales_at_risk_inr(self) -> float:
        """What he could order now. A typical order is the most we expect from one call."""
        return min(self.low_value_inr, self.shop.typical_order_inr)


@dataclass(frozen=True)
class CallList:
    today: list[Call]  # in calling order: by time slot, then most sales at risk first
    waiting: list[Call]  # also due, but over today's limit


def check_shop(data: Data, retailer_id: str, today: date = settings.TODAY) -> Call | None:
    """Why to call this shop today, or None if we shouldn't."""
    shop = data.retailers[retailer_id]
    purchases = {p.sku: p for p in data.purchases[retailer_id]}
    if shop.do_not_call or not purchases:
        return None
    days_since_order = min((today - p.order_date).days for p in purchases.values())
    if days_since_order < shop.order_every_days * settings.REST_AFTER_ORDER:
        return None

    values = {}
    for item in shelf(data, retailer_id, today=today):
        if item.label is Label.LIKELY_LOW and data.stock_for(retailer_id, item.sku) > 0:
            bought = purchases[item.sku]
            usual = (bought.last_quantity + bought.previous_quantity) / 2
            values[item.sku] = usual * data.products[item.sku].price_inr
    low_value = sum(values.values())

    reasons = []
    if low_value and low_value >= shop.typical_order_inr * settings.WORTH_A_CALL:
        reasons.append(Reason.RUNNING_LOW)
    # Rounded so that exactly 20% over the usual gap counts as overdue.
    if days_since_order >= round(shop.order_every_days * (1 + settings.OVERDUE_BUFFER), 6):
        reasons.append(Reason.OVERDUE)
    if not reasons:
        return None
    low = [data.products[sku] for sku in sorted(values, key=lambda sku: (-values[sku], sku))]
    return Call(shop, tuple(reasons), low, low_value, days_since_order)


def call_list(data: Data, today: date = settings.TODAY) -> CallList:
    """Pick the shops with the most sales at risk, then put them in their preferred slots."""
    due = [call for shop_id in data.retailers if (call := check_shop(data, shop_id, today))]
    due.sort(key=lambda call: (-call.sales_at_risk_inr, -call.days_since_order, call.shop.id))
    chosen, waiting = due[: settings.CALLS_PER_DAY], due[settings.CALLS_PER_DAY :]
    chosen.sort(key=_slot)  # keeps the order within each slot
    log.info("%s: %d shops due, calling %d", today, len(due), len(chosen))
    log.debug("Calling %s", [call.shop.id for call in chosen])
    return CallList(chosen, waiting)


def _slot(call: Call) -> tuple:
    return call.shop.call_from, call.shop.call_until


def main() -> int:
    logs.start()
    try:
        data = load()
        result = call_list(data)
    except (DataError, OSError, ValueError) as problem:
        log.error("%s", problem)
        print(problem, file=sys.stderr)
        return 1

    print(f"Calls for {settings.TODAY:%d %b %Y}: {len(result.today)} shops")
    for (start, end), calls in groupby(result.today, key=_slot):
        print(f"\n{start:%H:%M} to {end:%H:%M}")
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
