"""Finds the product a shopkeeper means, and what to offer if it is out of stock.

The words must be in English letters ("chhota Parachute", not Hindi script). Nothing is
guessed: if several products could fit, all of them are returned so the agent can ask.
"""

import re
from dataclasses import dataclass
from difflib import get_close_matches
from enum import Enum

from sales_brain.data import Data, Product

# Products that can replace each other. Coconut oils and edible oils can too, but other
# categories are too broad: a deodorant is no replacement for a hair serum.
SIMILAR_CATEGORIES = {"Coconut oil", "Edible oil"}
SIMILAR_PRODUCTS = [
    {"Saffola Oats", "Saffola Masala Oats"},
    {"Set Wet Hair Gel", "Parachute Hair Cream"},
]

SAME_WORD = {
    "tel": "oil", "nariyal": "coconut", "shahad": "honey", "deo": "deodorant",
    "advance": "advansed", "advanced": "advansed", "cooking": "edible", "khane": "edible",
}
# These don't say which product it is. "Small" is here because it doesn't give a size.
IGNORED = set(
    "a an the of and for small smaller big bigger large bottle bottles pack packs packet packets pouch "
    "jar tin sachet piece pieces size chhota chota chhoti choti chhote bada badi bade "
    "wala wali wale ka ki ke ko aur chahiye hai hain kya kitna kitne kitni ek do mujhe bhej dena".split()
)
UNITS = {  # to millilitres or grams
    "ml": ("ml", 1), "millilitre": ("ml", 1), "milliliter": ("ml", 1),
    "l": ("ml", 1000), "lt": ("ml", 1000), "ltr": ("ml", 1000), "litre": ("ml", 1000), "liter": ("ml", 1000),
    "g": ("g", 1), "gm": ("g", 1), "gram": ("g", 1),
    "kg": ("g", 1000), "kilo": ("g", 1000), "kilogram": ("g", 1000),
}
_SIZE = re.compile(rf"(\d+(?:\.\d+)?)\s*-?\s*({'|'.join(sorted(UNITS, key=len, reverse=True))})s?\b")
_COUNT = re.compile(r"\b\d+\s*(?:bottle|pack|packet|pouch|jar|tin|sachet|piece)(?:s|es)?\b")  # not a size
_HALF = re.compile(r"\b(?:half|aadha|adha)\s+(?:a\s+)?(?=[a-z])")


class Match(Enum):
    FOUND = "found"  # exactly one product fits
    SEVERAL = "several"  # ask which one he means
    SIZE_NOT_SOLD = "size_not_sold"  # we have the product, but not in that size
    UNSURE = "unsure"  # some words didn't fit, so check with him
    NOT_FOUND = "not_found"


@dataclass(frozen=True)
class Search:
    match: Match
    products: list[Product]
    not_understood: list[str]


def pack_amount(product: Product) -> tuple[str, float]:
    """The pack size in millilitres or grams, such as ("ml", 500)."""
    return _amount(*_SIZE.fullmatch(product.pack_size.lower()).groups())


def _amount(number: str, unit: str) -> tuple[str, float]:
    kind, times = UNITS[unit]
    return kind, float(number) * times


def _words(product: Product) -> set[str]:
    return set(f"{product.brand} {product.name} {product.category}".lower().split())


def search(data: Data, words: str) -> Search:
    """Find every product that fits what he said, such as "parachute 500 ml"."""
    said = _HALF.sub("0.5 ", words.lower())
    sizes = [_amount(*found) for found in _SIZE.findall(said)]
    said = _COUNT.sub(" ", _SIZE.sub(" ", said))
    numbers = re.findall(r"\d+(?:\.\d+)?", said)  # a size without its unit, as in "parachute 500"

    known = sorted(set().union(*(_words(p) for p in data.products.values())))
    understood, not_understood = set(), []
    for word in re.findall(r"[^\W\d_]+", said):
        word = SAME_WORD.get(word, word)
        if word in IGNORED:
            continue
        close = [word] if word in known else get_close_matches(word, known, n=1, cutoff=0.75)
        if close:
            understood.add(close[0])
        else:
            not_understood.append(word)

    if not understood and (not_understood or not (sizes or numbers)):
        return Search(Match.NOT_FOUND, [], not_understood)

    # Keep the products that fit the most words. A full name beats a longer one that contains
    # it, so "Saffola Oats" doesn't also bring up Saffola Masala Oats.
    fits = {sku: len(understood & _words(p)) for sku, p in data.products.items()}
    best = max(fits.values())
    products = [data.products[sku] for sku, count in fits.items() if count == best]
    full_name = [p for p in products if set(p.name.lower().split()) == understood]
    products = full_name or products

    of_size = [
        p for p in products
        if all(pack_amount(p) == size for size in sizes)
        and all(p.pack_size.split()[0] == number for number in numbers)
    ]
    if best < len(understood) or not_understood:
        match = Match.UNSURE
    elif not of_size:
        match = Match.SIZE_NOT_SOLD if understood else Match.NOT_FOUND
    else:
        match = Match.FOUND if len(of_size) == 1 else Match.SEVERAL
    if match is Match.NOT_FOUND:
        return Search(match, [], not_understood)
    products = sorted(of_size or products, key=lambda p: (p.name, pack_amount(p)))
    return Search(match, products, not_understood)


def alternative(data: Data, retailer_id: str, product: Product) -> Product | None:
    """What to offer instead: another size, or else a similar product, or else nothing."""
    in_stock = [
        p for p in data.products.values()
        if p.sku != product.sku and data.stock_for(retailer_id, p.sku) >= p.min_order_units
    ]
    _, amount = pack_amount(product)
    buys = {purchase.sku for purchase in data.purchases[retailer_id]}
    preferred = data.retailers[retailer_id].preferred_brands

    def size_gap(p: Product) -> float:
        other = pack_amount(p)[1]
        return max(amount, other) / min(amount, other)

    sizes = [p for p in in_stock if p.name == product.name]
    if sizes:
        return min(sizes, key=lambda p: (size_gap(p), p.sku not in buys, p.sku))
    similar = [p for p in in_stock if _similar(p, product)]
    return min(
        similar,
        key=lambda p: (p.sku not in buys, p.brand not in preferred, size_gap(p), p.sku),
        default=None,
    )


def _similar(one: Product, other: Product) -> bool:
    if one.category == other.category and one.category in SIMILAR_CATEGORIES:
        return True
    return any({one.name, other.name} <= group for group in SIMILAR_PRODUCTS)
