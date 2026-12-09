"""Decides what to suggest to a shop and how much (decisions 4 and 6 in Design Decisions.md).

Run `python -m sales_brain.suggest R003` to see one shop's suggestions, or
`python -m sales_brain.suggest R003 P001=20` to see them after the shopkeeper says 20 are left.
"""

import math
import sys
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from statistics import median

from sales_brain import logs, settings
from sales_brain.cross_sell import NewProduct, pick_new_product
from sales_brain.data import Data, DataError, Missed, Product, Purchase, Retailer
from sales_brain.share import fair_shares
from sales_brain.shelf import DAYS_IN_MONTH, Label, ShelfItem, read_arguments, shelf
from sales_brain.store import open_store

log = logs.build.getChild("suggest")


class Basis(Enum):
    """Where a quantity comes from, so the agent can give a true reason for it."""

    USUAL = "usual quantity"
    UNTIL_NEXT_ORDER = "enough until the next usual order"
    WITH_EXTRA = "a little extra, as there is plenty in stock"
    FEWER_CALLS = "a little extra, so that we don't have to call him so often"
    TOP_UP = "what he usually needs, minus what he should have left"
    FAIR_SHARE = "his fair share, as other shops need it too"
    ALL_IN_STOCK = "all the distributor has"


@dataclass(frozen=True)
class Suggestion:
    """A product to bring up. `units` limits only us: he can order anything up to the stock."""

    product: Product
    units: int  # if he_decides, say this only when he asks us how many
    value_inr: int
    basis: Basis
    shelf: ShelfItem  # if its label is "not sure", ask how much is left first

    @property
    def he_decides(self) -> bool:
        """He still has enough for now, so ask him how many instead of suggesting a number."""
        return self.shelf.label is Label.FINE


@dataclass(frozen=True)
class Mention:
    """One product name to bring up, with every size of it that he needs."""

    name: str
    sizes: list[Suggestion]  # most important first; say the name once, then settle the size


@dataclass(frozen=True)
class BackInStock:
    """He couldn't get this before, and now he can, so tell him first."""

    product: Product
    units: int  # to suggest
    missed: Missed


@dataclass(frozen=True)
class Plan:
    """What to bring up on one call, most important first."""

    back: list[BackInStock]  # before everything else
    lead: list[Mention]  # one at a time, with the size and quantity of the first size
    later: list[Mention]  # names only, up to 3 at once: use next_names()
    new_product: NewProduct | None  # comes last; he has never bought it
    first_orders: dict[str, int]  # for each product he has never bought, how many to say if he asks us
    out_of_stock: list[Product]  # needed before his next order, but the distributor has none
    waiting: list[Mention] = field(default_factory=list)  # needed too, but kept for the next call

    @property
    def trial_units(self) -> int:
        """Of the new product, to say only if he asks us how many."""
        return self.first_orders[self.new_product.product.sku] if self.new_product else 0

    @property
    def lead_value_inr(self) -> int:
        return sum(mention.sizes[0].value_inr for mention in self.lead)

    def next_names(self, covered: Collection[str] = ()) -> list[str]:
        """The next set of names to say after the lead products.

        `covered` has every name already brought up by the agent or the shopkeeper.
        """
        names = [mention.name for mention in self.later]
        if self.new_product:
            names.append(self.new_product.product.name)
        return [name for name in names if name not in covered][: settings.NAMES_AT_ONCE]

    def to_save(self) -> list[tuple[str, str, int]]:
        """Every product to bring up, as (SKU, kind, units), for the database."""
        saved = [(b.product.sku, "back", b.units) for b in self.back]
        saved += [(s.product.sku, "first", s.units) for mention in self.lead for s in mention.sizes]
        saved += [(s.product.sku, "next", s.units) for mention in self.later for s in mention.sizes]
        if self.new_product:
            saved.append((self.new_product.product.sku, "new", self.trial_units))
        return saved


def _round(numerator: int, denominator: int) -> int:
    """Divide and round to the nearest whole number, with halves going up."""
    return (2 * numerator + denominator) // (2 * denominator)


def quantity(
    shop: Retailer, purchase: Purchase, product: Product, item: ShelfItem, stock: int, share: int,
    fewer_calls: int = 0,
) -> tuple[int, Basis]:
    """How many to suggest, up to the shop's fair share of the distributor's stock."""
    usual = _round(purchase.last_quantity + purchase.previous_quantity, 2)
    until_next = _round(purchase.monthly_average * shop.order_every_days, DAYS_IN_MONTH)
    base, basis = max(
        (usual, Basis.USUAL), (until_next, Basis.UNTIL_NEXT_ORDER), key=lambda option: option[0]
    )
    if base == 0:
        return 0, basis
    if stock < product.min_order_units:
        return 0, Basis.ALL_IN_STOCK

    units = base
    if item.label is Label.FINE:
        units, basis = base - math.floor(item.units_left + 0.5), Basis.TOP_UP
    else:
        extra = settings.EXTRA_WHEN_LOW + settings.UNITS_PER_STEP * fewer_calls
        with_extra = math.floor(round(base * (1 + extra), 6) + 0.5)
        room = math.floor(round(item.daily_sales * settings.MAX_DAYS_OF_STOCK - item.units_left, 6))
        if min(with_extra, room) > base:
            units, basis = min(with_extra, room), Basis.FEWER_CALLS if fewer_calls else Basis.WITH_EXTRA
    units = max(units, product.min_order_units)

    most = min(max(share, product.min_order_units), stock)
    if units > most:
        return most, Basis.ALL_IN_STOCK if most == stock else Basis.FAIR_SHARE
    return units, basis


def plan(
    data: Data,
    retailer_id: str,
    reported_left: dict[str, int] | None = None,
    today: date = settings.TODAY,
) -> Plan:
    """List what he needs before his next order, starting with what is already low."""
    shop = data.retailers[retailer_id]
    purchases = {p.sku: p for p in data.purchases[retailer_id]}

    shares = fair_shares(data, retailer_id, reported_left, today)

    low, soon, out_of_stock = [], [], []
    for item in shelf(data, retailer_id, reported_left, today):
        if item.label is Label.FINE and item.days_left > shop.order_every_days:
            continue  # lasts until his next order
        product, stock = data.products[item.sku], data.stock_for(retailer_id, item.sku)
        if stock == 0:
            out_of_stock.append(product)
            continue
        units, basis = quantity(
            shop, purchases[item.sku], product, item, stock, shares[item.sku], data.memory_of(retailer_id).fewer_calls
        )
        if units:
            suggestion = Suggestion(product, units, units * product.price_inr, basis, item)
            (soon if suggestion.he_decides else low).append(suggestion)

    back = _back_in_stock(data, retailer_id, shares, {s.product.sku: s.units for s in low})
    told = {b.product.sku for b in back}
    low, soon = ([s for s in group if s.product.sku not in told] for group in (low, soon))
    soon.sort(key=lambda s: (s.shelf.days_left, s.product.sku))
    mentions = _by_name(_rank_low(low, shop) + soon)
    lead = _choose_lead(mentions, shop.typical_order_inr)
    new = pick_new_product(data, retailer_id)
    if new and new.product.sku in told:
        new = None
    result = Plan(
        back=back,
        lead=lead,
        later=mentions[len(lead) : len(lead) + settings.MENTION_NEXT],
        waiting=mentions[len(lead) + settings.MENTION_NEXT :],  # not saved, so the next call brings them up
        new_product=new,
        first_orders=_first_orders(data, shop, shares),
        out_of_stock=out_of_stock,
    )
    log.debug(
        "%s: lead with %s (Rs %d, typical order Rs %d), then %s, out of stock %s",
        retailer_id,
        [f"{m.sizes[0].product.sku} x {m.sizes[0].units}" for m in result.lead],
        result.lead_value_inr,
        shop.typical_order_inr,
        [[s.product.sku for s in m.sizes] for m in result.later],
        [p.sku for p in result.out_of_stock],
    )
    return result


def similar_shops_sell(data: Data, shop: Retailer) -> dict[str, float]:
    """What other shops of his size usually sell in a month, for each product. A trained model could
    replace this: experiments/first_order.py compares them."""
    sales: dict[str, list[int]] = {}
    for other in data.retailers.values():
        if other.segment == shop.segment and other.id != shop.id:
            for purchase in data.purchases[other.id]:
                sales.setdefault(purchase.sku, []).append(purchase.monthly_average)
    return {sku: median(months) for sku, months in sales.items()}


def _first_orders(data: Data, shop: Retailer, shares: dict[str, int]) -> dict[str, int]:
    """How many to take of each product he has never bought: what shops of his size sell between
    two of his orders, up to his fair share and half of his typical order. His fair share
    alone would be far too much, because it only says what other shops don't need."""
    his = {p.sku for p in data.purchases[shop.id]}
    sales, units = similar_shops_sell(data, shop), {}
    for sku, share in shares.items():
        if sku in his:
            continue
        product, sells = data.products[sku], settings.TRIAL_UNITS
        if sku in sales:
            sells = math.floor(sales[sku] * shop.order_every_days / DAYS_IN_MONTH + 0.5)
        affordable = math.floor(shop.typical_order_inr * settings.FIRST_ORDER_VALUE / product.price_inr)
        units[sku] = min(max(min(sells, affordable), product.min_order_units), share)
    return units


def _back_in_stock(data: Data, retailer_id: str, shares: dict[str, int], low: dict[str, int]) -> list[BackInStock]:
    """What he couldn't get before and can have now, oldest first. `low` has our usual suggestions."""
    back = []
    for sku, missed in sorted(data.memory_of(retailer_id).missed.items(), key=lambda item: (item[1].day, item[0])):
        product, stock = data.products[sku], data.stock_for(retailer_id, sku)
        if stock >= product.min_order_units:
            units = max((missed.wanted or 0) - missed.got, low.get(sku, 0), product.min_order_units)
            back.append(BackInStock(product, min(units, max(shares[sku], product.min_order_units)), missed))
    return back


def _rank_low(low: list[Suggestion], shop: Retailer) -> list[Suggestion]:
    """Start with a preferred brand if possible, then likely low before not sure, then value."""
    ranked = sorted(
        low,
        key=lambda s: (s.shelf.label is not Label.LIKELY_LOW, -s.value_inr, s.product.sku),
    )
    first = next((s for s in ranked if s.product.brand in shop.preferred_brands), None)
    return ranked if first is None else [first] + [s for s in ranked if s is not first]


def _by_name(ranked: list[Suggestion]) -> list[Mention]:
    """Put all sizes of a product together, at the place of its most important size."""
    sizes: dict[str, list[Suggestion]] = {}
    for suggestion in ranked:
        sizes.setdefault(suggestion.product.name, []).append(suggestion)
    return [Mention(name, group) for name, group in sizes.items()]


def _choose_lead(mentions: list[Mention], typical_order_inr: int) -> list[Mention]:
    """Up to SUGGEST_FIRST low products, stopping once they reach the shop's typical order."""
    lead, total = [], 0
    for mention in mentions[: settings.SUGGEST_FIRST]:
        first = mention.sizes[0]
        if first.he_decides or total >= typical_order_inr:
            break
        lead.append(mention)
        total += first.value_inr
    return lead


def _sizes(suggestions: list[Suggestion]) -> str:
    """For example "500 ml: likely low, suggest 6; 250 g: runs out ~01 Dec, he decides (14 if he asks)"."""
    return "; ".join(
        f"{s.product.pack_size}: "
        + (
            f"runs out ~{s.shelf.run_out_date:%d %b}, he decides ({s.units} if he asks)"
            if s.he_decides
            else f"{s.shelf.label.value}, suggest {s.units}"
        )
        for s in suggestions
    )


def main(arguments: list[str] | None = None) -> int:
    shop_id, told = read_arguments("suggest", "Show what to suggest to a shop.", arguments)
    logs.start()
    log.info("Showing suggestions for %s, shopkeeper told us %s", shop_id, told)
    try:
        data, _ = open_store()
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

    if result.back:
        print("\nTell him first, as he couldn't get it last time:")
        for b in result.back:
            print(f"  {b.product.name} {b.product.pack_size}: {b.units} units (wanted {b.missed.wanted or 'some'}, got {b.missed.got})")
    print("\nSet 1, one at a time with the quantity:")
    for mention in result.lead:
        first, *others = mention.sizes
        bought = purchases[first.product.sku]
        ask = "; ask how much is left first" if first.shelf.label is Label.NOT_SURE else ""
        print(f"  {mention.name} {first.product.pack_size}: {first.units} units, ₹{first.value_inr:,}")
        print(
            f"    {first.shelf.label.value}: last bought {bought.last_quantity}, "
            f"{(settings.TODAY - bought.order_date).days} days ago{ask}"
        )
        print(f"    {first.units} is {first.basis.value}")
        if others:
            print(f"    then ask about {_sizes(others)}")
    if not result.lead:
        print("  nothing is low")
    print(f"  Total ₹{result.lead_value_inr:,} (typical order ₹{shop.typical_order_inr:,})")

    sizes = {mention.name: _sizes(mention.sizes) for mention in result.later}
    if result.new_product:
        new = result.new_product
        sizes[new.product.name] = f"NEW for him, {new.product.pack_size}: {new.why.value}, he decides ({result.trial_units} if he asks)"
    covered: set[str] = set()
    number = 2
    while names := result.next_names(covered):
        print(f"\nSet {number}, names only:")
        for name in names:
            print(f"  {name} ({sizes[name]})")
        covered.update(names)
        number += 1

    if result.waiting:
        print("\nNext call, so that this one stays short:")
        for mention in result.waiting:
            print(f"  {mention.name} ({_sizes(mention.sizes)})")

    if result.out_of_stock:
        names = ", ".join(f"{p.name} {p.pack_size}" for p in result.out_of_stock)
        print(f"\nHe needs these, but the distributor has none: {names}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
