"""Works out how much of each product to suggest without leaving other shops short (decision 4).

This limits only what we suggest. If the shopkeeper asks for more, he can have anything the
distributor has in stock.
"""

import math
from collections import Counter, defaultdict
from datetime import date

from sales_brain import settings
from sales_brain.data import Data, Memory, Retailer
from sales_brain.shelf import shelf


def extra_weight(memory: Memory) -> float:
    """How much more a shop counts for a product it couldn't get last time. 1.1 means 10% more."""
    return 1 + settings.EXTRA_FOR_MISSED + (settings.EXTRA_IF_UPSET if memory.upset else 0)


def fair_shares(
    data: Data,
    retailer_id: str,
    reported_left: dict[str, int] | None = None,
    today: date = settings.TODAY,
) -> dict[str, int]:
    """The most to suggest to this shop, for every product its distributor has in stock."""
    distributor_id = data.retailers[retailer_id].distributor_id
    others: Counter[str] = Counter()  # what the distributor's other shops need, by SKU
    for shop in distributors_shops(data, distributor_id):
        if shop.id != retailer_id and not shop.do_not_call:
            for item in shelf(data, shop.id, today=today):
                others[item.sku] += _need(item.daily_sales, item.units_left)
    memory = data.memory_of(retailer_id)
    mine = {item.sku: item for item in shelf(data, retailer_id, reported_left, today)}

    shares = {}
    for sku, product in data.products.items():
        stock = data.stock_for(retailer_id, sku)
        if stock == 0:
            continue
        item = mine.get(sku)
        need = _need(item.daily_sales, item.units_left) if item else 0
        if missed := memory.missed.get(sku):
            # What he asked for counts only if we don't know his usual need. Otherwise asking for
            # a lot would take stock from other shops.
            need = (need if item else (missed.wanted or 0) - missed.got) * extra_weight(memory)
        spare = stock - others[sku]
        if need > spare:  # not enough for everyone, so divide it by need
            spare = stock * need / (need + others[sku])
        at_least = math.ceil(item.daily_sales * settings.MIN_SHARE_DAYS) if item else 0
        share = max(math.floor(round(spare, 6)), at_least, product.min_order_units)
        shares[sku] = min(share, stock)
    return shares


_grouped: tuple[dict, dict[str, list[Retailer]]] | None = None


def distributors_shops(data: Data, distributor_id: str) -> list[Retailer]:
    """The shops a distributor serves. Worked out once for each list of shops, not on every call:
    with 5 lakh shops, going through all of them took most of a call's start."""
    global _grouped
    if _grouped is None or _grouped[0] is not data.retailers:
        groups = defaultdict(list)
        for shop in data.retailers.values():
            groups[shop.distributor_id].append(shop)
        _grouped = (data.retailers, groups)
    return _grouped[1].get(distributor_id, [])


def _need(daily_sales: float, units_left: float) -> float:
    """Units to add to the shelf so it lasts as long as the distributor's stock must."""
    return max(0.0, daily_sales * settings.STOCK_MUST_LAST_DAYS - units_left)
