"""The tools the agent uses during a call. The AI talks; this code checks every fact.

Each `LiveCall` is locked to one shop, so the AI can't look up or change another one. Every
tool returns a dictionary that can be turned into JSON. Its "status" tells the agent what
happened and so what to say next. A mistake by the AI, such as an unknown SKU, gives a
status too, so it never ends the call.
"""

from datetime import date

from sales_brain import logs, settings
from sales_brain.data import Data, Product
from sales_brain.products import Match, alternative, search
from sales_brain.suggest import plan


class LiveCall:
    def __init__(self, data: Data, retailer_id: str, call_id: str, today: date = settings.TODAY):
        self.shop = data.retailers[retailer_id]
        if self.shop.do_not_call:
            raise ValueError(f"{retailer_id} has asked not to be called")
        self.call_id = call_id
        self._data = data
        self._today = today
        self._purchases = {p.sku: p for p in data.purchases[retailer_id]}
        self._left: dict[str, int] = {}  # what he has told us is left, by SKU

    def find_product(self, words: str) -> dict:
        """Find what he means, with price and stock. `words` are in English letters.

        found: one product fits. several: ask which one. size_not_sold: tell him the sizes
        we have. unsure: check with him before using it. not_found: ask him to say it again.
        """
        result = search(self._data, words)
        products = sorted(result.products, key=lambda p: p.sku not in self._purchases)
        answer = {"status": result.match.value, "products": [self._describe(p) for p in products]}
        if result.not_understood:
            answer["not_understood"] = result.not_understood
        if result.match is Match.FOUND:
            answer |= self._instead_of(products[0])
        return self._done("find_product", answer, words=words)

    def update_shelf(self, sku: str, units_left: int) -> dict:
        """Use his own count of what is left instead of our estimate.

        low: suggest `suggest_units`. he_decides: it runs out before his next order, so ask
        how many, and say `if_he_asks_units` only if he asks us. enough: don't push it.
        out_of_stock: he needs it, but the distributor has none.
        """
        asked = {"sku": sku, "units_left": units_left}
        product = self._data.products.get(sku)
        if product is None:
            return self._done("update_shelf", {"status": "unknown_product"}, **asked)
        if not _is_whole(units_left) or units_left < 0:
            return self._done("update_shelf", {"status": "ask_pieces"}, **asked)
        if sku not in self._purchases:
            return self._done("update_shelf", {"status": "never_bought"}, **asked)

        self._left[sku] = int(units_left)
        result = plan(self._data, self.shop.id, self._left, self._today)
        sizes = [size for mention in result.lead + result.later for size in mention.sizes]
        suggestion = next((s for s in sizes if s.product.sku == sku), None)
        if suggestion:
            status, key = ("he_decides", "if_he_asks_units") if suggestion.he_decides else ("low", "suggest_units")
            answer = {"status": status, key: suggestion.units, "reason": suggestion.basis.value}
        elif product in result.out_of_stock:
            answer = {"status": "out_of_stock"} | self._instead_of(product)
        else:
            answer = {"status": "enough"}
        return self._done("update_shelf", answer, **asked)

    def _stock(self, sku: str) -> int:
        return self._data.stock_for(self.shop.id, sku)

    def _describe(self, product: Product) -> dict:
        bought = self._purchases.get(product.sku)
        return {
            "sku": product.sku,
            "product": product.name,
            "pack_size": product.pack_size,
            "price_inr": product.price_inr,
            "mrp_inr": product.mrp_inr,
            "available_units": self._stock(product.sku),
            "last_quantity": bought.last_quantity if bought else None,  # None: never bought
        }

    def _instead_of(self, product: Product) -> dict:
        """If it is out of stock, the one product to offer instead. None if nothing is similar."""
        if self._stock(product.sku) >= product.min_order_units:
            return {}
        other = alternative(self._data, self.shop.id, product)
        return {"alternative": self._describe(other) if other else None}

    def _done(self, tool: str, answer: dict, /, **asked) -> dict:
        logs.call_event(self.call_id, tool, shop=self.shop.id, **asked, status=answer["status"])
        return answer


def _is_whole(value) -> bool:
    """True for 5 and 5.0, which is how JSON may give a whole number."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value // 1
