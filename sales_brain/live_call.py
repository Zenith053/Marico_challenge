"""The tools the agent uses during a call. The AI talks; this code checks every fact.

Each `LiveCall` is locked to one shop, so the AI can't look up or change another one. Every
tool returns a dictionary that can be turned into JSON. Its "status" tells the agent what
happened and so what to say next. A mistake by the AI, such as an unknown SKU, gives a
status too, so it never ends the call.
"""

from datetime import date, time
from statistics import median

from sales_brain import logs, settings
from sales_brain.data import Data, Product
from sales_brain.products import UNITS, Match, alternative, pack_amount, search
from sales_brain.shelf import estimate
from sales_brain.store import Store
from sales_brain.suggest import plan

# Ways he may count single units. A box isn't here, because we aren't told what a box holds.
PIECES = {"piece", "pack", "packet", "bottle", "pouch", "jar", "tin", "sachet", "unit"}

# What note_outcome can record, apart from the order itself.
OUTCOMES = (
    "callback", "complaint", "human_request", "do_not_call", "wrong_number", "not_interested",
    "request", "market_news",
)
# With one of these noted, a call can end while an order is still open.
CLOSING_OUTCOMES = {"callback", "human_request", "do_not_call", "wrong_number", "not_interested"}
MOODS = ("frustrated", "pleased", "neutral", "too_many_calls")
TRIAL_RESULTS = ("selling", "not_selling", "too_early")


class LiveCall:
    def __init__(
        self, data: Data, retailer_id: str, call_id: str, today: date = settings.TODAY, store: Store | None = None
    ):
        """Without a `store`, nothing is remembered after the call. With one, the call must
        already be saved in it (`Store.start_call`)."""
        self.shop = data.retailers[retailer_id]
        if self.shop.do_not_call:
            raise ValueError(f"{retailer_id} has asked not to be called")
        self.call_id = call_id
        self._data = data
        self._store = store
        self._today = today
        self._purchases = {p.sku: p for p in data.purchases[retailer_id]}
        self._left: dict[str, int] = {}  # what he has told us is left, by SKU
        self._order: dict[str, int] = {}  # units by SKU, in the order he asked for them
        self._asked_to_check: tuple[str, int] | None = None  # the unusual quantity we repeated
        self._read_back: dict[str, int] | None = None  # the order as last read out to him
        # The order record. If he changes something after confirming, this stays as it is until
        # he confirms the new version.
        self.confirmed_order: dict | None = None
        self._confirmed_units: dict[str, int] = {}
        self.notes: list[dict] = []  # callbacks, complaints and so on, for the team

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

        if self._store:
            self._store.save_count(self.call_id, sku, int(units_left))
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

    def set_item(self, sku: str, quantity: float, unit: str = "piece") -> dict:
        """Add a product to the order or change its quantity. `quantity` is the new total, and
        0 removes it. `unit` is the word he used: piece, dozen, litre, kg, box and so on.

        ok: say the product and `units`. Otherwise the order has not changed:
        ask_pieces: ask how many pieces he wants. out_of_stock: offer the alternative once.
        not_enough_stock: say how many are available and ask if that works. check_quantity:
        repeat the number and say `usual_units`, and if he says yes, send the same request again.
        """
        asked = {"sku": sku, "quantity": quantity, "unit": unit}
        return self._done("set_item", self._set_item(sku, quantity, unit), **asked)

    def same_as_last_time(self, sku: str) -> dict:
        """Order the quantity he took last time. Say `units` aloud so he can correct it.

        never_bought: ask how many he wants. Otherwise the answer is the same as for set_item.
        """
        if sku in self._purchases and self._purchases[sku].last_quantity > 0:
            answer = self._set_item(sku, self._purchases[sku].last_quantity, "piece")
        else:
            answer = {"status": "never_bought" if sku in self._data.products else "unknown_product"}
        return self._done("same_as_last_time", answer, sku=sku)

    def read_order(self) -> dict:
        """Get the order to read back to him before he confirms it.

        ok: say every item and the total, then ask him to confirm. Every time, also after a
        correction, so that he hears exactly what he is agreeing to. empty: nothing is ordered.
        """
        answer = {"status": "ok" if self._order else "empty"} | self._items()
        self._read_back = dict(self._order)
        return self._done("read_order", answer, total_inr=self._total())

    def confirm_order(self) -> dict:
        """Finalise the order. Use it only after he clearly says yes to the read-back.

        ok: the order is placed. cancelled: he removed everything from an order he had already
        confirmed. already_confirmed: nothing has changed since he confirmed. read_back_first:
        the order has changed or was never read out, so read it all and ask again.
        stock_changed: tell him how many are available now. empty: there is nothing to confirm.
        """
        return self._done("confirm_order", self._confirm_order())

    def note_trial(self, sku: str, result: str) -> dict:
        """Record how a product he tried is selling. `result` is one of TRIAL_RESULTS.

        ok: it is noted. never_bought: he hasn't tried this product.
        """
        if result not in TRIAL_RESULTS:
            answer = {"status": "unknown_result", "results": list(TRIAL_RESULTS)}
        elif sku not in self._purchases:
            answer = {"status": "never_bought" if sku in self._data.products else "unknown_product"}
        else:
            if self._store:
                self._store.save_trial_result(self.call_id, sku, result)
            answer = {"status": "ok"}
        return self._done("note_trial", answer, sku=sku, result=result)

    def note_outcome(self, kind: str, details: str, callback_day: str = "", callback_time: str = "") -> dict:
        """Record something for the team. `kind` is one of OUTCOMES. The day looks like 2026-11-20
        and the time like 17:00. An empty time means any time.

        ok: say it is noted. ask_time: a callback needs a day, so ask when suits him.
        check_time: the day or time is in the past or written wrongly.
        """
        day, at = callback_day.strip(), callback_time.strip()
        asked = {"kind": kind, "callback_day": day, "callback_time": at}  # his words stay out of the log
        if kind not in OUTCOMES:
            return self._done("note_outcome", {"status": "unknown_kind", "kinds": list(OUTCOMES)}, **asked)
        if kind == "callback" and not day:
            return self._done("note_outcome", {"status": "ask_time"}, **asked)
        try:
            day = date.fromisoformat(day).isoformat() if day else None
            at = f"{time.fromisoformat(at):%H:%M}" if at else None
        except ValueError:
            return self._done("note_outcome", {"status": "check_time"}, **asked)
        if day and day < self._today.isoformat():
            return self._done("note_outcome", {"status": "check_time", "today": self._today.isoformat()}, **asked)
        note = {
            "call_id": self.call_id,
            "retailer_id": self.shop.id,
            "kind": kind,
            "details": details.strip(),
            "callback_day": day,
            "callback_time": at,
        }
        if self._store and note not in self.notes:
            self._store.save_note(note)
        if kind in ("callback", "human_request"):  # a new time replaces the old one
            self.notes = [n for n in self.notes if n["kind"] != kind]
        if note not in self.notes:
            self.notes.append(note)
        return self._done("note_outcome", {"status": "ok", "kind": kind}, **asked)

    def note_reaction(self, mood: str, their_words: str, product_sku: str = "") -> dict:
        """Remember how he reacted, for the next call. `mood` is one of MOODS. `product_sku` is the
        product he couldn't get, if it was about that."""
        words = " ".join(their_words.replace('"', "'").split())[:200]
        asked = {"mood": mood, "product_sku": product_sku}  # his words stay out of the log
        if mood not in MOODS:
            answer = {"status": "unknown_mood", "moods": list(MOODS)}
        elif product_sku and product_sku not in self._data.products:
            answer = {"status": "unknown_product"}
        else:
            if self._store:
                self._store.save_reaction(self.call_id, mood, words)
                product = self._data.products.get(product_sku)
                if product and self._stock(product_sku) < product.min_order_units:
                    self._store.save_missed(self.call_id, product_sku, None)
            answer = {"status": "ok"}
        return self._done("note_reaction", answer, **asked)

    def end_call(self, closing_line: str) -> dict:
        """End the call after a goodbye. `closing_line` is said last, just before hanging up.

        ok: the call ends unless he says something more. order_open: he asked for something but
        hasn't said yes or no to the order. needs_closing_line: the line is empty.
        """
        noted = {note["kind"] for note in self.notes}
        if self.current_order()["status"] in ("taking", "changed") and not noted & CLOSING_OUTCOMES:
            status = "order_open"
        else:
            status = "ok" if closing_line.strip() else "needs_closing_line"
        return self._done("end_call", {"status": status})

    def current_order(self) -> dict:
        """The order as it is now, to show on a screen. Unlike read_order, this changes nothing.

        empty, taking (not confirmed yet), confirmed, or changed (since he confirmed).
        """
        if self.confirmed_order:
            status = "confirmed" if self._order == self._confirmed_units else "changed"
        else:
            status = "taking" if self._order else "empty"
        if status == "confirmed" and not self._order:
            status = "empty"  # he cancelled it
        return {"status": status} | self._items()

    def _confirm_order(self) -> dict:
        if self.confirmed_order and self._order == self._confirmed_units:
            return {"status": "already_confirmed", "order": self.confirmed_order}
        if not self._order and not self._confirmed_units:
            return {"status": "empty"}
        if self._read_back != self._order:
            return {"status": "read_back_first"}
        # Another shop may have bought some since he asked for it.
        short = [
            self._line(sku) | {"available_units": self._stock(sku)}
            for sku, units in self._order.items() if units > self._stock(sku)
        ]
        order = {
            "order_id": f"ORD-{self.call_id}",
            "call_id": self.call_id,
            "order_date": self._today.isoformat(),
            "retailer_id": self.shop.id,
            "distributor_id": self.shop.distributor_id,
            **self._items(),
            "confirmation_status": "confirmed" if self._order else "cancelled",
        }
        if self._store and not short:
            left = {sku: self._left_before(sku) for sku in self._order}
            # Checks the stock again while saving, in case another call takes it at this moment.
            short = [
                self._line(sku) | {"available_units": self._stock(sku)}
                for sku in self._store.save_order(order, left)
            ]
        if short:
            self._read_back = None
            return {"status": "stock_changed", "items": short}

        self._confirmed_units = dict(self._order)
        self.confirmed_order = order
        return {"status": "ok" if self._order else "cancelled", "order": self.confirmed_order}

    def total_inr(self) -> float:
        return self._total()

    def known_amounts(self) -> set[int]:
        """Rupee amounts that are true right now: the total, each item's value and every price."""
        amounts = {self._total(), *(product.price_inr for product in self._data.products.values())}
        amounts |= {units * self._data.products[sku].price_inr for sku, units in self._order.items()}
        return {round(amount) for amount in amounts}

    def _items(self) -> dict:
        return {"items": [self._item(sku) for sku in self._order], "total_inr": self._total()}

    def _item(self, sku: str) -> dict:
        product, units = self._data.products[sku], self._order.get(sku, 0)
        return {
            "sku": sku,
            "product": product.name,
            "pack_size": product.pack_size,
            "units": units,
            "price_inr": product.price_inr,
            "value_inr": units * product.price_inr,
        }

    def _set_item(self, sku: str, quantity: float, unit: str) -> dict:
        product = self._data.products.get(sku)
        if product is None:
            return {"status": "unknown_product"}
        units = _to_units(product, quantity, unit)
        if units is None:
            return {"status": "ask_pieces"} | self._line(sku)
        if units == 0:
            was_ordered = self._order.pop(sku, None) is not None
            self._remember_missed(sku, None)
            return {"status": "ok" if was_ordered else "not_in_order"} | self._line(sku)

        stock = self._stock(sku)
        if stock < max(units, product.min_order_units):
            self._remember_missed(sku, units)
        if stock < product.min_order_units:
            return {"status": "out_of_stock"} | self._line(sku) | self._instead_of(product)
        if units > stock:
            return {"status": "not_enough_stock", "available_units": stock} | self._line(sku)
        if units < product.min_order_units:
            return {"status": "below_minimum", "minimum_units": product.min_order_units} | self._line(sku)
        usual = self._usual(sku)
        if units > settings.UNUSUAL_TIMES * usual and self._asked_to_check != (sku, units):
            self._asked_to_check = (sku, units)
            # For a product he never bought, his usual is what he takes of his other products.
            usual_of = "this_product" if sku in self._purchases else "his_other_products"
            return {"status": "check_quantity", "heard_units": units, "usual_units": round(usual),
                    "usual_of": usual_of} | self._line(sku)

        self._asked_to_check = None
        self._order[sku] = units
        if units < stock:  # he could have had more, so he isn't missing any
            self._remember_missed(sku, None)
        return {"status": "ok"} | self._line(sku)

    def _remember_missed(self, sku: str, wanted: int | None) -> None:
        """He wanted this many and can't have them. None: he isn't missing any after all."""
        if self._store is None:
            return
        if wanted is None:
            self._store.forget_missed(self.call_id, sku)
        else:
            self._store.save_missed(self.call_id, sku, wanted)

    def _usual(self, sku: str) -> float:
        """How many he usually takes of it, or of his other products if he has never bought it."""
        bought = [self._purchases[sku]] if sku in self._purchases else self._purchases.values()
        usual = median((p.last_quantity + p.previous_quantity) / 2 for p in bought) if bought else 1
        return max(usual, 1)

    def _line(self, sku: str) -> dict:
        """What the order now has for one product, and the order total."""
        product, units = self._data.products[sku], self._order.get(sku, 0)
        return {
            "sku": sku,
            "product": product.name,
            "pack_size": product.pack_size,
            "units": units,
            "price_inr": product.price_inr,
            "value_inr": units * product.price_inr,
            "order_total_inr": self._total(),
        }

    def _total(self) -> int:
        return sum(units * self._data.products[sku].price_inr for sku, units in self._order.items())

    def _stock(self, sku: str) -> int:
        if self._store is None:
            return self._data.stock_for(self.shop.id, sku)
        # What he has already confirmed on this call is out of stock, but it is his to change.
        return self._store.stock(self.shop.distributor_id, sku) + self._confirmed_units.get(sku, 0)

    def _left_before(self, sku: str) -> float:
        """What is on his shelf as he orders: his own count if he gave one, or our estimate."""
        if sku in self._left:
            return self._left[sku]
        bought = self._purchases.get(sku)
        if bought is None or bought.monthly_average == 0:
            return 0  # we don't know how fast it sells, but he wants more
        return estimate(bought, today=self._today).units_left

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


def _to_units(product: Product, quantity: float, unit: str) -> int | None:
    """Turn what he said into sellable units, or None if we would have to guess."""
    if not isinstance(quantity, (int, float)) or isinstance(quantity, bool) or not isinstance(unit, str):
        return None
    if not 0 <= quantity < 1_000_000:  # also false for "not a number"
        return None
    unit = unit.strip().lower()
    unit = unit if unit in UNITS else unit.removesuffix("s")
    if unit in PIECES:
        units = quantity
    elif unit in ("dozen", "darjan"):
        units = quantity * 12
    elif unit in UNITS:  # 10 litres of a 1-litre pack is 10 units
        kind, times = UNITS[unit]
        pack_kind, pack = pack_amount(product)
        if kind != pack_kind:
            return None
        units = quantity * times / pack
    else:
        return None
    return int(units) if _is_whole(units) else None
