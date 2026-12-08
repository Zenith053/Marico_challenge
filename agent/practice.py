"""A simple stand-in for Gemini, so the call page can be used without sending anything to Google.

It follows fixed rules and understands only simple orders such as "Parachute 500 ml 10", "haan",
"nahi" and "bas". It uses the same tools as the real AI, so the order and stock are handled the
same way. It says nothing about how good the real conversation is.
"""

import json
import re

from agent.gemini import Answer, ToolRequest
from sales_brain.data import Data, Product
from sales_brain.products import Match, search
from sales_brain.suggest import plan

_YES = re.compile(r"\b(haa?n|ji|yes|ok|okay|theek|thik|confirm|kar do|bhej do|done)\b", re.I)
_NO = re.compile(r"\b(nahi|nahin|no|nope|rehne|mat)\b", re.I)
_ENOUGH = re.compile(r"\b(bas|that'?s all|itna hi|ho gaya)\b", re.I)
# A number of pieces. Not a size, so "500 ml" and the 500 in "500 wala" don't count.
_QUANTITY = re.compile(
    r"\b(\d+)\s*(piece|pcs|packet|bottle|box|boxe|carton|dozen)?s?\b(?!\s*(?:ml|l|ltr|litre|liter|g|gm|gram|kg|kilo|wala|wali)\b)",
    re.I,
)


class PracticeAI:
    def __init__(self, data: Data, retailer_id: str):
        self._data = data
        self._shop = data.retailers[retailer_id]
        result = plan(data, retailer_id)
        sizes = [s for mention in result.lead for s in mention.sizes]
        self._to_suggest = [(s.product, s.units) for s in sizes]
        self._about: Product | None = None  # the product we last asked about
        self._offer = 0  # how many we suggested of it
        self._read = False  # he is answering the read-back
        self._greeted = False
        self._number = 0

    def answer(self, history: list[dict]) -> Answer:
        last = history[-1]
        if last["type"] == "function_result":
            results = []
            for step in reversed(history):
                if step["type"] != "function_result":
                    break
                results.insert(0, (step["name"], json.loads(step["result"][0]["text"])))
            return self._after_tools(results)
        return self._after_words(last["content"][0]["text"])

    def _after_words(self, words: str) -> Answer:
        if not self._greeted:
            self._greeted = True
            return _say(f"Namaste ji, main Marico se bol raha hoon. Kya meri baat {self._shop.name} se ho rahi hai?")
        read, self._read = self._read, False

        items, unclear = self._items(words)
        if items:
            return self._use(*[("set_item", {"sku": p.sku, "quantity": n, "unit": unit}) for p, n, unit in items])
        if unclear:
            return _say(unclear)
        if _ENOUGH.search(words):
            return self._use(("read_order", {}))
        if _NO.search(words):
            if read:
                return _say("Theek hai ji, order nahi bheja. Kya badalna hai?")
            return self._next()
        if _YES.search(words):
            if read:
                return self._use(("confirm_order", {"their_answer": "clear_yes"}))
            if self._about and self._offer:
                return self._use(("set_item", {"sku": self._about.sku, "quantity": self._offer, "unit": "piece"}))
            return self._next()
        return self._next() if self._about is None else _say("Maaf kijiye, samajh nahi aaya. Product aur kitne piece, bataiye?")

    def _items(self, words: str) -> tuple[list[tuple[Product, int, str]], str | None]:
        """What he ordered, or what to ask if it isn't clear."""
        items = []
        for part in re.split(r",|\baur\b|\band\b", words, flags=re.I):
            numbers = list(_QUANTITY.finditer(part))
            quantity = numbers[-1] if numbers else None
            name = part[: quantity.start()] + part[quantity.end() :] if quantity else part
            found = search(self._data, name)
            # Ordinary words such as "haan bhej do" aren't in any product name.
            products = found.products if found.match is not Match.NOT_FOUND else []
            if not products and quantity and self._about:
                products = [self._about]
            if len(products) > 1:
                sizes = " ya ".join(f"{p.name} {p.pack_size}" for p in products[:3])
                return [], f"Kaunsa chahiye ji, {sizes}?"
            if products and not quantity:
                self._about, self._offer = products[0], 0
                return [], f"{products[0].name} {products[0].pack_size}, kitne piece bhej doon?"
            if products:
                self._about = products[0]
                items.append((products[0], int(quantity[1]), (quantity[2] or "piece").lower().replace("pcs", "piece")))
        return items, None

    def _after_tools(self, results: list[tuple[str, dict]]) -> Answer:
        name, result = results[-1]
        if name == "read_order":
            if result["status"] == "empty":
                return _say("Theek hai ji, abhi koi order nahi. Dhanyavaad, namaste!")
            self._read = True
            items = ", ".join(f"{i['product']} {i['pack_size']} ke {i['units']} piece" for i in result["items"])
            return _say(f"Aapka order: {items}. Total {result['total_inr']:,} rupaye. Confirm kar doon?")
        if name == "confirm_order":
            if result["status"] == "ok":
                return _say("Shukriya ji, order confirm ho gaya. Namaste!")
            return self._use(("read_order", {})) if result["status"] == "read_back_first" else _say("Kya badalna hai ji?")

        said = []
        for _, item in results:
            product = f"{item.get('product', '')} {item.get('pack_size', '')}".strip()
            problem = {
                "ask_pieces": f"{product} kitne piece chahiye ji? Box ka size mujhe nahi pata.",
                "out_of_stock": f"{product} abhi stock mein nahi hai.",
                "not_enough_stock": f"{product} ke sirf {item.get('available_units')} piece hain. Kitne bhej doon?",
                "check_quantity": f"{product} ke {item.get('heard_units')} piece, sahi hai?",
            }.get(item["status"])
            if problem:
                self._offer = item.get("heard_units", 0)
                return _say(" ".join([*said, problem]))
            said.append(f"{product} ke {item['units']} piece likh diye." if item.get("units") else f"{product} hata diya.")
        return self._next(" ".join(said))

    def _next(self, before: str = "") -> Answer:
        """Suggest the next low product that isn't settled yet, or ask what else he needs."""
        while self._to_suggest:
            product, units = self._to_suggest.pop(0)
            if self._about and product.sku == self._about.sku:
                continue
            self._about, self._offer = product, units
            return _say(f"{before} {product.name} {product.pack_size} khatam hone wala hoga, {units} bhej doon?".strip())
        self._about, self._offer = None, 0
        return _say(f"{before} Aur kuch chahiye ji, ya bas?".strip())

    def _use(self, *requests: tuple[str, dict]) -> Answer:
        made = []
        for name, arguments in requests:
            self._number += 1
            made.append(ToolRequest(str(self._number), name, arguments))
        return Answer("", made, [{"type": "function_call", "name": r.name} for r in made])


def _say(text: str) -> Answer:
    return Answer(text, [], [{"type": "model_output", "text": text}])
