"""Picks one product a shop has never bought but might like (decision 6).

Only products from categories the shop already buys are considered, so a shop that sells
only food is never offered hair gel. A product he recently didn't take is left out. While he is
trying one new product, we ask how it is selling instead of offering another.
"""

from collections import Counter
from dataclasses import dataclass
from enum import Enum

from sales_brain import logs, settings
from sales_brain.data import Data, Product

log = logs.build.getChild("cross_sell")

# The products each hint in Retailer_Preferences points to. The "Parachute 200 ml to 500 ml
# trade-up" hint is left out because it is a bigger size of something he buys, not a new product.
HINTED_PRODUCTS = {
    "Saffola Gold replenishment": {"Saffola Gold"},
    "Saffola Oats cross-sell": {"Saffola Oats", "Saffola Masala Oats"},
    "Livon / Set Wet personal care cross-sell": {
        "Livon Serum", "Set Wet Hair Gel", "Set Wet Deodorant",
    },
}


class Why(Enum):
    """The strongest reason for the choice, so the agent can give a true one."""

    NEW_LAUNCH = "newly launched, in a category he buys"
    HINT = "matches Marico's cross-sell hint for this shop"
    PREFERRED_BRAND = "from a brand he prefers"
    CATEGORY = "in a category he buys"


@dataclass(frozen=True)
class NewProduct:
    product: Product
    why: Why


def pick_new_product(data: Data, retailer_id: str) -> NewProduct | None:
    """The best new product for this shop, or None if nothing suits it."""
    unknown = set(settings.NEW_LAUNCHES) - set(data.products)
    if unknown:
        raise ValueError(f"NEW_LAUNCHES has unknown SKUs: {', '.join(sorted(unknown))}")

    memory = data.memory_of(retailer_id)
    if memory.trial:
        log.debug("%s: already trying %s", retailer_id, memory.trial)
        return None

    shop = data.retailers[retailer_id]
    hinted = HINTED_PRODUCTS.get(shop.cross_sell_hint, set())
    bought_names = set()
    monthly_spend: Counter[str] = Counter()  # by category
    for purchase in data.purchases[retailer_id]:
        product = data.products[purchase.sku]
        bought_names.add(product.name)
        monthly_spend[product.category] += purchase.monthly_average * product.price_inr

    def why(product: Product) -> Why:
        if product.sku in settings.NEW_LAUNCHES:
            return Why.NEW_LAUNCH
        if product.name in hinted:
            return Why.HINT
        if product.brand in shop.preferred_brands:
            return Why.PREFERRED_BRAND
        return Why.CATEGORY

    def rank(product: Product) -> tuple:
        return (
            product.sku not in settings.NEW_LAUNCHES,
            product.name not in hinted,
            product.brand not in shop.preferred_brands,
            -monthly_spend[product.category],
            product.price_inr,  # the cheapest pack is the easiest to try
            product.sku,
        )

    options = [
        product
        for product in data.products.values()
        if product.name not in bought_names  # another size of what he buys isn't new
        and product.sku not in memory.refused
        and product.category in monthly_spend
        and data.stock_for(retailer_id, product.sku) >= product.min_order_units
    ]
    if not options:
        log.debug("%s: no suitable new product", retailer_id)
        return None
    best = min(options, key=rank)
    choice = NewProduct(best, why(best))
    log.debug("%s: new product %s, %s", retailer_id, best.sku, choice.why.value)
    return choice
