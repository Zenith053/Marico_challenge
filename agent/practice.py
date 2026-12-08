"""A simple stand-in for Gemini, so the call page can be used without sending anything to Google.

It follows fixed rules and understands only simple orders such as "Parachute 500 ml 10", "haan",
"nahi" and "bas". It uses the same tools as the real AI, so the order and stock are handled the
same way. It says nothing about how good the real conversation is.
"""

import json
import re
import time
import unicodedata

from agent.gemini import Answer, ToolRequest
from sales_brain.data import Data, Product
from sales_brain.products import Match, search
from sales_brain.suggest import plan

_YES = re.compile(r"\b(haa?n|ji|yes|ok|okay|theek|thik|confirm|kar do|bhej do|done)\b", re.I)
_SEND = re.compile(r"\b(bhej|kar do|ok|okay)\b", re.I)
_TOO_OFTEN = re.compile(r"\b(baar baar|bar bar|roz roz|roz|itn[aei])\b.*\b(call|phone)", re.I)
_UPSET = re.compile(r"\b(kabhi\b.*\bnah?i|hamesha|har baar|pareshan|bekar)", re.I)
_NO = re.compile(r"\b(nahi|nahin|no|nope|rehne|mat)\b", re.I)
_ENOUGH = re.compile(r"\b(bas|that'?s all|itna hi|ho gaya)\b", re.I)
# A number of pieces. Not a size, so "500 ml" and the 500 in "500 wala" don't count.
_QUANTITY = re.compile(
    r"\b(\d+)\s*(piece|pcs|packet|bottle|box|boxe|carton|dozen)?s?\b(?!\s*(?:ml|l|ltr|litre|liter|g|gm|gram|kg|kilo|wala|wali)\b)",
    re.I,
)


# What it says: typed in English letters, and in Hindi script for the computer voice.
_PHRASES = {
    "hello": (
        "Namaste ji, main Marico se bol raha hoon. Kya meri baat {shop} se ho rahi hai?",
        "नमस्ते जी, मैं Marico से बोल रहा हूँ। क्या मेरी बात {shop} से हो रही है?",
    ),
    "not_placed": ("Theek hai ji, order nahi bheja. Kya badalna hai?", "ठीक है जी, order नहीं भेजा। क्या बदलना है?"),
    "unclear": (
        "Maaf kijiye, samajh nahi aaya. Product aur kitne piece, bataiye?",
        "माफ़ कीजिए, समझ नहीं आया। Product और कितने piece, बताइए?",
    ),
    "simpler": (
        "Sirf product ka naam bataiye ji, jaise Parachute ya Saffola?",
        "सिर्फ़ product का नाम बताइए जी, जैसे Parachute या Saffola?",
    ),
    "offer_person": (
        "Maaf kijiye, theek se samajh nahi paa raha. Kisi insaan se call karwa doon?",
        "माफ़ कीजिए, ठीक से समझ नहीं पा रहा। किसी इंसान से call करवा दूँ?",
    ),
    "person": ("Theek hai ji, hamari team se koi aapko call karega.", "ठीक है जी, हमारी team से कोई आपको call करेगा।"),
    "closing": ("Ab main phone rakhta hoon ji. Namaste!", "अब मैं phone रखता हूँ जी। नमस्ते!"),
    "sorry": ("Maaf kijiye ji, aapko pareshani hui.", "माफ़ कीजिए जी, आपको परेशानी हुई।"),
    "less_often": (
        "Maaf kijiye ji, ab hum kam call karenge. Aaj kuch chahiye, thode zyada din ke liye?",
        "माफ़ कीजिए जी, अब हम कम call करेंगे। आज कुछ चाहिए, थोड़े ज़्यादा दिन के लिए?",
    ),
    "back": (
        "Pichli baar {product} poora nahi mil paya tha, ab aa gaya hai. {units} bhej doon?",
        "पिछली बार {product} पूरा नहीं मिल पाया था, अब आ गया है। {units} भेज दूँ?",
    ),
    "which": ("Kaunsa chahiye ji, {choices}?", "कौन सा चाहिए जी, {choices}?"),
    "or": (" ya ", " या "),
    "how_many": ("{product}, kitne piece bhej doon?", "{product}, कितने piece भेज दूँ?"),
    "no_order": ("Theek hai ji, abhi koi order nahi. Dhanyavaad!", "ठीक है जी, अभी कोई order नहीं। धन्यवाद!"),
    "item": ("{product} ke {units} piece", "{product} के {units} piece"),
    "read": ("Aapka order: {items}. Total {total} rupaye. Confirm kar doon?", "आपका order: {items}। Total {total} रुपये। Confirm कर दूँ?"),
    "read_changes": ("{items}. Ab total {total} rupaye. Confirm kar doon?", "{items}। अब total {total} रुपये। Confirm कर दूँ?"),
    "placed": ("Shukriya ji, order confirm ho gaya.", "शुक्रिया जी, order confirm हो गया।"),
    "change": ("Kya badalna hai ji?", "क्या बदलना है जी?"),
    "ask_pieces": ("{product} kitne piece chahiye ji? Box ka size mujhe nahi pata.", "{product} कितने piece चाहिए जी? Box का size मुझे नहीं पता।"),
    "out_of_stock": ("{product} abhi stock mein nahi hai.", "{product} अभी stock में नहीं है।"),
    "not_enough_stock": ("{product} ke sirf {units} piece hain. Kitne bhej doon?", "{product} के सिर्फ़ {units} piece हैं। कितने भेज दूँ?"),
    "check_quantity": ("{product} ke {units} piece, sahi hai?", "{product} के {units} piece, सही है?"),
    "added": ("{product} ke {units} piece likh diye.", "{product} के {units} piece लिख दिए।"),
    "removed": ("{product} hata diya.", "{product} हटा दिया।"),
    "suggest": ("{product} khatam hone wala hoga, {units} bhej doon?", "{product} ख़त्म होने वाला होगा, {units} भेज दूँ?"),
    "more": ("Aur kuch chahiye ji, ya bas?", "और कुछ चाहिए जी, या बस?"),
}

# Chrome writes what it hears in Hindi script. These are the words the rules above and the
# product search need. Gemini needs none of this.
_HINDI = {
    "haan": "हां हाँ हा", "ji": "जी", "nahi": "नहीं नही", "bas": "बस", "theek": "ठीक", "rehne": "रहने", "mat": "मत",
    "kar": "कर", "do": "दो", "bhej": "भेज", "aur": "और", "confirm": "कंफर्म कन्फर्म कंफ़र्म", "ok": "ओके",
    "ho": "हो", "gaya": "गया", "itna": "इतना", "hi": "ही", "wala": "वाला वाली वाले",
    "kabhi": "कभी", "hamesha": "हमेशा", "har": "हर", "baar": "बार", "pareshan": "परेशान", "roz": "रोज", "itne": "इतने",
    "call": "कॉल", "phone": "फोन", "bekar": "बेकार",
    "parachute": "पैराशूट पेराशूट पैराशुट पाराशूट", "saffola": "सफोला सफ़ोला सैफोला साफोला", "gold": "गोल्ड",
    "oats": "ओट्स ओट", "masala": "मसाला", "honey": "हनी शहद", "active": "एक्टिव", "peanut": "पीनट", "butter": "बटर",
    "nihar": "निहार", "livon": "लिवोन लिवॉन लीवोन", "serum": "सीरम", "set": "सेट", "wet": "वेट", "gel": "जेल",
    "hair": "हेयर", "cream": "क्रीम", "deodorant": "डियो डिओ डियोडरेंट डिओडरेंट", "jasmine": "जैस्मिन जैस्मीन",
    "aloe": "एलो", "vera": "वेरा", "coconut": "नारियल कोकोनट", "oil": "तेल ऑयल",
    "ml": "एमएल मिली", "litre": "लीटर लिटर", "kg": "किलो केजी", "gram": "ग्राम",
    "piece": "पीस", "box": "बॉक्स डिब्बा डिब्बे पेटी", "dozen": "दर्जन", "bottle": "बोतल", "packet": "पैकेट",
    "1": "एक", "3": "तीन", "4": "चार", "5": "पांच पाँच", "6": "छह छः छे", "7": "सात", "8": "आठ", "9": "नौ", "10": "दस",
    "11": "ग्यारह", "12": "बारह", "15": "पंद्रह", "20": "बीस", "25": "पच्चीस", "50": "पचास", "100": "सौ",
}


def _plain(word: str) -> str:
    """The same word can be typed with different marks, so remove the ones that vary."""
    return unicodedata.normalize("NFD", word).replace("\u093c", "").replace("\u0901", "\u0902")


_TO_ENGLISH = {_plain(word): english for english, words in _HINDI.items() for word in words.split()}


def to_english_letters(words: str) -> str:
    """Change Hindi script to English letters. Words we don't need are left out."""
    words = re.sub(r"दो(?=\s+(?:पीस|बॉक्स|दर्जन|बोतल|पैकेट|लीटर|किलो))", "2", words)  # "two", not "give"
    words = re.sub(r"[०-९]", lambda digit: str(int(digit[0])), words)
    return re.sub(r"[\u0900-\u0963\u0970-\u097f]+", lambda word: _TO_ENGLISH.get(_plain(word[0]), ""), words)


def in_hindi_script(name: str) -> str | None:
    """A product name as Hindi speakers write it, or None if we don't know one of its words."""
    words = [_HINDI.get(word.lower(), "").split(" ")[0] for word in name.split()]
    return " ".join(words) if all(words) else None


class PracticeAI:
    def __init__(self, data: Data, retailer_id: str, voice: bool = False, delay: float = 0):
        """`delay` is how many seconds each answer takes, to see what a slow AI feels like."""
        self._delay = delay
        self._script = 1 if voice else 0
        self._data = data
        self._shop = data.retailers[retailer_id]
        result = plan(data, retailer_id)
        sizes = [s for mention in result.lead for s in mention.sizes]
        self._back = {b.product.sku for b in result.back}
        self._to_suggest = [(b.product, b.units) for b in result.back] + [(s.product, s.units) for s in sizes]
        self._annoyed = False  # he has just said we call too often
        self._unavailable = ""  # the SKU we last said isn't available
        self._heard = ""  # his last words, as he said them
        self._about: Product | None = None  # the product we last asked about
        self._offer = 0  # how many we suggested of it
        self._read = False  # he is answering the read-back
        self._correcting = False  # he changed something after the read-back
        self._greeted = False
        self._started = False  # he has answered the greeting
        self._unclear = 0  # how many times in a row we didn't understand him
        self._number = 0

    def answer(self, history: list[dict]) -> Answer:
        time.sleep(self._delay)
        last = history[-1]
        if last["type"] == "function_result":
            results = []
            for step in reversed(history):
                if step["type"] != "function_result":
                    break
                results.insert(0, (step["name"], json.loads(step["result"][0]["text"])))
            return self._after_tools(results)
        notes, _, words = last["content"][0]["text"].rpartition("\n")
        self._heard = words
        return self._after_words(to_english_letters(words), "interrupted" in notes)

    def _after_words(self, words: str, interrupted: bool) -> Answer:
        if not self._greeted:
            self._greeted = True
            return _say(self._phrase("hello", shop=self._shop.name))
        read, self._read = self._read, False
        started, self._started = self._started, True
        unclear_before, self._unclear = self._unclear, 0
        if unclear_before == 3 and _YES.search(words) and not _NO.search(words):
            return self._use(("note_outcome", {"kind": "human_request", "details": "The AI couldn't understand him"}))

        if _TOO_OFTEN.search(words):
            self._annoyed = True
            return self._use(("note_reaction", {"mood": "too_many_calls", "their_words": self._heard}))
        if _UPSET.search(words) and not _QUANTITY.search(words):
            about = {"product_sku": self._unavailable} if self._unavailable else {}
            return self._use(("note_reaction", {"mood": "frustrated", "their_words": self._heard} | about))
        offered = (self._about, self._offer)
        items, unclear = self._items(words)
        if interrupted and offered[1] and offered[0] not in [self._about, *(item[0] for item in items)]:
            self._to_suggest.insert(0, offered)  # he may not have heard it, so suggest it again later
        self._correcting = read and bool(items)
        if items:
            return self._use(*[("set_item", {"sku": p.sku, "quantity": n, "unit": unit}) for p, n, unit in items])
        if unclear:
            return _say(unclear)
        if _ENOUGH.search(words):
            return self._use(("read_order", {}))
        if _NO.search(words):
            if read:
                return _say(self._phrase("not_placed"))
            return self._next()
        if _YES.search(words):
            if read:
                return self._use(("confirm_order", {"their_answer": "clear_yes"}))
            if interrupted and self._offer and not _SEND.search(words):  # "haan bolo" only means "go on"
                self._to_suggest.insert(0, offered)
                self._about = None
                return self._next()
            if self._about and self._offer:
                return self._use(("set_item", {"sku": self._about.sku, "quantity": self._offer, "unit": "piece"}))
            return self._next()
        if not started:
            return self._next()
        self._unclear = min(unclear_before + 1, 3)
        return _say(self._phrase(("unclear", "simpler", "offer_person")[self._unclear - 1]))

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
                choices = self._phrase("or").join(f"{p.name} {p.pack_size}" for p in products[:3])
                return [], self._phrase("which", choices=choices)
            if products and not quantity:
                self._about, self._offer = products[0], 0
                return [], self._phrase("how_many", product=f"{products[0].name} {products[0].pack_size}")
            if products:
                self._about = products[0]
                items.append((products[0], int(quantity[1]), (quantity[2] or "piece").lower().replace("pcs", "piece")))
        return items, None

    def _after_tools(self, results: list[tuple[str, dict]]) -> Answer:
        name, result = results[-1]
        if name == "read_order":
            if result["status"] == "empty":
                return self._goodbye("no_order")
            self._read = True
            items = ", ".join(
                self._phrase("item", product=f"{i['product']} {i['pack_size']}", units=i["units"])
                for i in result.get("changed", result["items"])
            )
            return _say(self._phrase("read_changes" if "changed" in result else "read", items=items, total=f"{result['total_inr']:,}"))
        if name == "confirm_order":
            if result["status"] == "ok":
                return self._goodbye("placed")
            if result["status"] == "read_back_first":
                return self._use(("read_order", {}))
            return _say(self._phrase("change"))
        if name == "note_outcome":
            return self._goodbye("person")
        if name == "note_reaction" and self._annoyed:
            self._annoyed, self._about, self._offer = False, None, 0
            return _say(self._phrase("less_often"))
        if name == "note_reaction":
            return self._next(self._phrase("sorry"))

        said = []
        for _, item in results:
            product = f"{item.get('product', '')} {item.get('pack_size', '')}".strip()
            if item["status"] in ("ask_pieces", "out_of_stock", "not_enough_stock", "check_quantity"):
                self._offer = item.get("heard_units", 0)
                self._unavailable = item["sku"] if item["status"] in ("out_of_stock", "not_enough_stock") else ""
                units = item.get("heard_units", item.get("available_units"))
                return _say(" ".join([*said, self._phrase(item["status"], product=product, units=units)]))
            said.append(self._phrase("added" if item.get("units") else "removed", product=product, units=item.get("units")))
        if self._correcting:
            self._correcting = False
            return self._use(("read_order", {}))
        return self._next(" ".join(said))

    def _next(self, before: str = "") -> Answer:
        """Suggest the next low product that isn't settled yet, or ask what else he needs."""
        while self._to_suggest:
            product, units = self._to_suggest.pop(0)
            if self._about and product.sku == self._about.sku:
                continue
            self._about, self._offer = product, units
            suggestion = self._phrase("back" if product.sku in self._back else "suggest", product=f"{product.name} {product.pack_size}", units=units)
            return _say(f"{before} {suggestion}".strip())
        self._about, self._offer = None, 0
        return _say(f"{before} {self._phrase('more')}".strip())

    def _goodbye(self, phrase: str) -> Answer:
        ending = self._use(("end_call", {"closing_line": self._phrase("closing")}))
        return Answer(self._phrase(phrase), ending.requests, ending.steps)

    def _phrase(self, name: str, **details) -> str:
        return _PHRASES[name][self._script].format(**details)

    def _use(self, *requests: tuple[str, dict]) -> Answer:
        made = []
        for name, arguments in requests:
            self._number += 1
            made.append(ToolRequest(str(self._number), name, arguments))
        return Answer("", made, [{"type": "function_call", "name": r.name} for r in made])


def _say(text: str) -> Answer:
    return Answer(text, [], [{"type": "model_output", "text": text}])
