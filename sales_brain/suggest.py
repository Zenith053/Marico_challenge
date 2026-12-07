"""Decides what to suggest to a shop and how much (decisions 4 and 6 in Design Decisions.md).

Run `python -m sales_brain.suggest R003` to see one shop's suggestions, or
`python -m sales_brain.suggest R003 P001=20` to see them after the shopkeeper says 20 are left.
"""

import sys
from dataclasses import dataclass
from datetime import date
from enum import Enum

from sales_brain import logs, settings
from sales_brain.cross_sell import NewProduct, pick_new_product
from sales_brain.data import Data, DataError, Product, Purchase, Retailer, load
from sales_brain.shelf import DAYS_IN_MONTH, Label, ShelfItem, read_arguments, shelf

log = logs.build.getChild("suggest")


class Basis(Enum):
    """Where a quantity comes from, so the agent can give a true reason for it."""

    USUAL = "usual quantity"
    UNTIL_NEXT_ORDER = "enough until the next usual order"
    ALL_IN_STOCK = "all the distributor has"


@dataclass(frozen=True)
class Suggestion:
    product: Product
    units: int
    value_inr: int
    basis: Basis
    shelf: ShelfItem  # if its label is "not sure", ask how much is left first


@dataclass(frozen=True)
class Plan:
    """What to say on one call."""

    lead: list[Suggestion]  # suggest these one at a time, with the quantity
    reminders: list[Suggestion]  # only name these when asking "anything else?"
    new_product: NewProduct | None  # name this with the reminders; he has never bought it
    out_of_stock: list[Product]  # running low, but the distributor has none

    @property
    def lead_value_inr(self) -> int:
        return sum(suggestion.value_inr for suggestion in self.lead)


def _round(numerator: int, denominator: int) -> int:
    """Divide and round to the nearest whole number, with halves going up."""
    return (2 * numerator + denominator) // (2 * denominator)


def quantity(shop: Retailer, purchase: Purchase, product: Product, stock: int) -> tuple[int, Basis]:
    """The larger of the usual quantity and what lasts until the next order, up to stock."""
    usual = _round(purchase.last_quantity + purchase.previous_quantity, 2)
    until_next = _round(purchase.monthly_average * shop.order_every_days, DAYS_IN_MONTH)
    units, basis = max(
        (usual, Basis.USUAL), (until_next, Basis.UNTIL_NEXT_ORDER), key=lambda option: option[0]
    )
    if units == 0:
        return 0, basis
    units = max(units, product.min_order_units)
    if stock < product.min_order_units:
        return 0, Basis.ALL_IN_STOCK
    return (stock, Basis.ALL_IN_STOCK) if stock < units else (units, basis)


def plan(
    data: Data,
    retailer_id: str,
    reported_left: dict[str, int] | None = None,
    today: date = settings.TODAY,
) -> Plan:
    """Choose what to suggest. Products the shopkeeper has plenty of are left out."""
    shop = data.retailers[retailer_id]
    purchases = {p.sku: p for p in data.purchases[retailer_id]}

    options, out_of_stock = [], []
    for item in shelf(data, retailer_id, reported_left, today):
        if item.label is Label.FINE:
            continue
        product, stock = data.products[item.sku], data.stock_for(retailer_id, item.sku)
        if stock == 0:
            out_of_stock.append(product)
            continue
        units, basis = quantity(shop, purchases[item.sku], product, stock)
        if units:
            options.append(Suggestion(product, units, units * product.price_inr, basis, item))

    ranked = _one_size_each(_preferred_brand_first(options, shop))
    lead = _until_typical_order(ranked[: settings.MAX_LEAD_PRODUCTS], shop.typical_order_inr)
    new_product = pick_new_product(data, retailer_id)
    reminder_places = settings.MAX_REMINDERS - (1 if new_product else 0)
    result = Plan(
        lead=lead,
        reminders=ranked[len(lead) : len(lead) + reminder_places],
        new_product=new_product,
        out_of_stock=out_of_stock,
    )
    log.debug(
        "%s: lead with %s (Rs %d, typical order Rs %d), remind about %s, out of stock %s",
        retailer_id,
        [f"{s.product.sku} x {s.units}" for s in result.lead],
        result.lead_value_inr,
        shop.typical_order_inr,
        [s.product.sku for s in result.reminders],
        [p.sku for p in result.out_of_stock],
    )
    return result


def _preferred_brand_first(options: list[Suggestion], shop: Retailer) -> list[Suggestion]:
    """Highest value first, except that the very first is from a preferred brand if possible."""
    ranked = sorted(options, key=lambda s: (-s.value_inr, s.product.sku))
    first = next((s for s in ranked if s.product.brand in shop.preferred_brands), None)
    return ranked if first is None else [first] + [s for s in ranked if s is not first]


def _one_size_each(ranked: list[Suggestion]) -> list[Suggestion]:
    """Keep only the best-ranked pack size of each product."""
    best: dict[str, Suggestion] = {}
    for suggestion in ranked:
        best.setdefault(suggestion.product.name, suggestion)
    return list(best.values())


def _until_typical_order(ranked: list[Suggestion], typical_order_inr: int) -> list[Suggestion]:
    """Stop once the total reaches the shop's typical order, but keep at least one."""
    chosen, total = [], 0
    for suggestion in ranked:
        if total >= typical_order_inr:
            break
        chosen.append(suggestion)
        total += suggestion.value_inr
    return chosen


def main(arguments: list[str] | None = None) -> int:
    shop_id, told = read_arguments("suggest", "Show what to suggest to a shop.", arguments)
    logs.start()
    log.info("Showing suggestions for %s, shopkeeper told us %s", shop_id, told)
    try:
        data = load()
        if shop_id not in data.retailers:
            raise ValueError(f"There is no shop {shop_id}")
        result = plan(data, shop_id, told)
    except (DataError, OSError, ValueError) as problem:
        log.error("%s", problem)
        print(problem, file=sys.stderr)
        return 1

    shop = data.retailers[shop_id]
    purchases = {p.sku: p for p in data.purchases[shop_id]}
    print(f"{shop.name}, {shop.city} ({shop.id}) on {settings.TODAY:%d %b %Y}")
    if shop.do_not_call:
        print("DO NOT CALL this shop.")

    print("\nSuggest, one at a time:")
    for s in result.lead:
        bought = purchases[s.product.sku]
        ask = "; ask how much is left first" if s.shelf.label is Label.NOT_SURE else ""
        print(f"  {s.product.name} {s.product.pack_size}: {s.units} units, ₹{s.value_inr:,}")
        print(
            f"    {s.shelf.label.value}: last bought {bought.last_quantity}, "
            f"{bought.days_since} days ago{ask}"
        )
        print(f"    {s.units} is {s.basis.value}")
    if not result.lead:
        print("  nothing is running low")
    print(f"  Total ₹{result.lead_value_inr:,} (typical order ₹{shop.typical_order_inr:,})")

    print("\nThen ask \"anything else?\" and name:")
    for s in result.reminders:
        print(f"  {s.product.name} (he buys it, {s.shelf.label.value})")
    if result.new_product:
        new = result.new_product
        print(f"  {new.product.name} {new.product.pack_size} (NEW for him: {new.why.value})")
    if not result.reminders and not result.new_product:
        print("  nothing more")
    if result.out_of_stock:
        names = ", ".join(f"{p.name} {p.pack_size}" for p in result.out_of_stock)
        print(f"\nRunning low, but the distributor has none: {names}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
