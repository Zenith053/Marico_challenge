"""Estimates what a shop has left of each product and when it will run out.

We can't see the shelf, so we start from the last order, or from what the shopkeeper told us on
an earlier call, and take away usual sales since then. If he tells us what is left now, that
replaces the estimate.

Run `python -m sales_brain.shelf R003` to see one shop's shelf, or
`python -m sales_brain.shelf R003 P017=5` to see it after the shopkeeper says 5 are left.
"""

import argparse
import math
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum

from sales_brain import logs, settings
from sales_brain.data import Data, DataError, Purchase
from sales_brain.store import open_store

log = logs.build.getChild("shelf")

DAYS_IN_MONTH = 30


class Label(Enum):
    """"Low" means it will be gone before a delivery ordered today could arrive."""

    LIKELY_LOW = "likely low"  # low even if sales were slower than usual: lead with it
    NOT_SURE = "not sure"  # low only at usual or faster sales: ask how much is left
    FINE = "fine"  # not low even if sales were faster than usual


@dataclass(frozen=True)
class ShelfItem:
    sku: str
    daily_sales: float
    units_left: float
    days_left: float  # 0 if finished, infinity if it doesn't sell
    run_out_date: date | None  # in the past if finished, None if it doesn't sell
    label: Label
    surely_out: bool  # finished even if sales were slower than usual
    told_by_shopkeeper: bool


def estimate(
    purchase: Purchase, reported_left: int | None = None, today: date = settings.TODAY
) -> ShelfItem:
    """Work out what is left of one product. `reported_left` is the shopkeeper's own count."""
    if reported_left is not None and reported_left < 0:
        raise ValueError(f"Units left can't be negative, got {reported_left}")

    told = reported_left is not None
    if told:
        start_units, start_date = reported_left, today
    elif purchase.shelf_date is not None:
        start_units, start_date = purchase.shelf_units, purchase.shelf_date
    else:
        start_units, start_date = purchase.last_quantity, purchase.order_date
    days_passed = (today - start_date).days

    def days_left(speed: float) -> float:
        """Days until it runs out if sales are `speed` times the usual. Negative if finished."""
        if start_units == 0:
            return -days_passed
        if purchase.monthly_average == 0:
            return math.inf
        lasts = start_units * DAYS_IN_MONTH / (purchase.monthly_average * speed)
        return round(lasts - days_passed, 6)  # rounded so that exactly 2 days counts as 2

    def is_low(speed: float) -> bool:
        return days_left(speed) <= settings.DELIVERY_DAYS

    if told:
        # We know the count, so there is no "not sure": the agent shouldn't ask again.
        label = Label.LIKELY_LOW if is_low(1) else Label.FINE
    elif is_low(1 - settings.SALES_MARGIN):
        label = Label.LIKELY_LOW
    elif is_low(1 + settings.SALES_MARGIN):
        label = Label.NOT_SURE
    else:
        label = Label.FINE

    daily_sales = purchase.monthly_average / DAYS_IN_MONTH
    usual = days_left(1)
    return ShelfItem(
        sku=purchase.sku,
        daily_sales=daily_sales,
        units_left=max(0.0, start_units - daily_sales * days_passed),
        days_left=max(0, usual),
        run_out_date=None if usual == math.inf else today + timedelta(days=math.floor(usual)),
        label=label,
        surely_out=days_left(1 if told else 1 - settings.SALES_MARGIN) <= 0,
        told_by_shopkeeper=told,
    )


def shelf(
    data: Data,
    retailer_id: str,
    reported_left: dict[str, int] | None = None,
    today: date = settings.TODAY,
) -> list[ShelfItem]:
    """Every product this shop buys, earliest run-out first."""
    reported_left = reported_left or {}
    purchases = data.purchases[retailer_id]
    unknown = set(reported_left) - {p.sku for p in purchases}
    if unknown:
        raise ValueError(f"{retailer_id} has no purchase history for {', '.join(sorted(unknown))}")

    items = [estimate(p, reported_left.get(p.sku), today) for p in purchases]
    for item in items:
        log.debug(
            "%s %s: %.1f left, runs out %s, %s%s",
            retailer_id, item.sku, item.units_left, item.run_out_date, item.label.value,
            " (shopkeeper told us)" if item.told_by_shopkeeper else "",
        )
    return sorted(items, key=lambda item: (item.run_out_date or date.max, item.sku))


def _reported(text: str) -> tuple[str, int]:
    sku, _, units = text.partition("=")
    if not units.isdecimal():
        raise argparse.ArgumentTypeError(f"should look like P017=5, got {text!r}")
    return sku.upper(), int(units)


def read_arguments(
    command: str, description: str, arguments: list[str] | None
) -> tuple[str, dict[str, int]]:
    """Read a shop ID, and what the shopkeeper says is left, from the command line."""
    parser = argparse.ArgumentParser(
        prog=f"python -m sales_brain.{command}", description=description
    )
    parser.add_argument("shop", type=str.upper, help="shop ID, such as R003")
    parser.add_argument(
        "told", nargs="*", type=_reported, metavar="SKU=UNITS",
        help="what the shopkeeper says is left, such as P017=5",
    )
    options = parser.parse_args(arguments)
    return options.shop, dict(options.told)


def main(arguments: list[str] | None = None) -> int:
    shop_id, told = read_arguments("shelf", "Show what a shop probably has left.", arguments)
    logs.start()
    log.info("Showing shelf for %s, shopkeeper told us %s", shop_id, told)

    try:
        data, _ = open_store()
        if shop_id not in data.retailers:
            raise ValueError(f"There is no shop {shop_id}")
        items = shelf(data, shop_id, told)
    except (DataError, OSError, ValueError) as problem:
        log.error("%s", problem)
        print(problem, file=sys.stderr)
        return 1

    shop = data.retailers[shop_id]
    purchases = {p.sku: p for p in data.purchases[shop.id]}
    print(f"{shop.name}, {shop.city} ({shop.id}) on {settings.TODAY:%d %b %Y}")
    if shop.do_not_call:
        print("DO NOT CALL this shop.")
    print(f"\n{'SKU':<5} {'Product':<37} {'Bought':>6} {'Days ago':>8} {'Left':>5}  {'Runs out':<15} Label")
    for item in items:
        product, purchase = data.products[item.sku], purchases[item.sku]
        if item.run_out_date is None:
            runs_out = "not selling"
        elif item.days_left == 0:
            runs_out = "finished" if item.told_by_shopkeeper else f"gone ~{item.run_out_date:%d %b}"
        else:
            runs_out = f"~{item.run_out_date:%d %b}"
        note = " (shopkeeper told us)" if item.told_by_shopkeeper else ""
        print(
            f"{item.sku:<5} {product.name + ' ' + product.pack_size:<37} "
            f"{purchase.last_quantity:>6} {(settings.TODAY - purchase.order_date).days:>8} {item.units_left:>5.1f}  "
            f"{runs_out:<15} {item.label.value}{note}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
