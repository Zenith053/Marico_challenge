"""The tools the AI can use on a call, and the code that runs them.

`DECLARATIONS` is what the AI reads. The work is done by `sales_brain.live_call`.
"""

import re
import unicodedata

from sales_brain import logs
from sales_brain.live_call import MOODS, OUTCOMES, PIECES, TRIAL_RESULTS, LiveCall

_SKU = {"type": "string", "description": "The product's code from the product list, such as P001"}

# If his answer to the read-back has any of these, we ask once more before placing the order, even if
# the AI thinks it was a yes. If he answers like that again, as in "koi problem nahi, bhej do", the
# AI decides.
_NO = re.compile(
    r"\b(no|nope|not|don'?t|cancel|wait|stop|nah?i+n?|nako|mat|ruko|rukiye|rehne|chhodo|chodo)\b"
    r"|नहीं|नही|मत|रुको|रुकिए|रहने|कैंसल",
    re.IGNORECASE,
)
# "No", "don't want" and "wait" in the other languages. Whole words only, because some are very short.
_NO_WORDS = {
    unicodedata.normalize("NFC", word) for word in (
        "இல்ல இல்லை வேண்டாம் வேணாம் நில்லுங்க இருங்க లేదు వద్దు కాదు ఆగండి ఆగు ಇಲ್ಲ ಬೇಡ ನಿಲ್ಲಿ ಇರಿ "
        "ഇല്ല വേണ്ട അല്ല നിൽക്കൂ നിക്ക് नको नाही थांबा थांब ના નહીં નથી થોભો "
        "না দাঁড়ান দাঁড়াও থামুন থামো নাই নহয় নালাগে ৰওক ৰবা ନା ନାହିଁ ରୁହନ୍ତୁ ରୁହ"
    ).split()
}


# "Yes" and "go ahead", as the call page knows them. Whole words only.
_YES_WORDS = {
    unicodedata.normalize("NFC", word) for word in (
        "haan han haa ha haanji ji yes yeah ok okay theek thik sahi bilkul chalega done sure bhej bhejo bhejiye "
        "bhijwa daal dal dalo dijiye kijiye kardo confirm हां हाँ हा हांजी जी यस ओके ठीक सही बिल्कुल बिलकुल चलेगा "
        "भेज भेजो भेजिए भेजिये भिजवा डाल डालो डालिए दीजिए कीजिए कंफर्म कन्फर्म "
        "ஆமா ஆமாம் ஆமாங்க சரி சரிங்க ஓகே பண்ணுங்க அனுப்புங்க போடுங்க "
        "అవును అవునండి సరే సరేనండి అలాగే ఓకే చేయండి పంపండి పంపించండి "
        "ಹೌದು ಹೌದ್ರಿ ಸರಿ ಆಯ್ತು ಓಕೆ ಮಾಡಿ ಕಳಿಸಿ ಕಳುಹಿಸಿ "
        "അതെ ശരി ഉവ്വ് ഓക്കേ ഓകെ ചെയ്തോളൂ ചെയ്യൂ അയച്ചോളൂ അയക്കൂ "
        "हो होय बरं बरोबर चालेल ठीके करा पाठवा द्या "
        "હા હાજી સારું બરાબર ઠીક ઓકે કરો મોકલો આપો "
        "হ্যাঁ হ্যা হাঁ জি ঠিক ওকে করুন দিন পাঠান "
        "ହଁ ଆଜ୍ଞା ହଉ ଠିକ ଓକେ କରନ୍ତୁ ଦିଅନ୍ତୁ ପଠାନ୍ତୁ "
        "হয় অঁ বাৰু কৰক দিয়ক পঠাওক"
    ).split()
}


def _says_yes(words: str) -> bool:
    plain = re.sub("[\u200b-\u200d]", "", unicodedata.normalize("NFC", words)).lower()
    return not _YES_WORDS.isdisjoint(re.split(r"[^\w\u0900-\u0963\u0966-\u0dff]+", plain))


# Numbers as words. Speech recognition mostly writes digits. We wrote all but Hindi and English
# ourselves, so native speakers should check them.
_NUMBER_WORDS = {
    "Hindi and English": {
        1: "ek one एक", 2: "do two दो", 3: "teen tin three तीन", 4: "char chaar four चार", 5: "paanch panch five पांच पाँच",
        6: "chhe chah cheh six छह छः छे", 7: "saat sat seven सात", 8: "aath ath eight आठ", 9: "nau nine नौ", 10: "das dus ten दस",
        11: "gyarah eleven ग्यारह", 12: "barah baarah twelve dozen darjan बारह दर्जन", 15: "pandrah fifteen पंद्रह पन्द्रह",
        20: "bees bis twenty बीस", 25: "pachees pachis पच्चीस", 30: "tees thirty तीस", 40: "chalis chaalis forty चालीस",
        50: "pachas pachaas fifty पचास", 100: "sau hundred सौ",
    },
    "Marathi": {
        1: "एक", 2: "दोन", 3: "तीन", 4: "चार", 5: "पाच", 6: "सहा", 7: "सात", 8: "आठ", 9: "नऊ", 10: "दहा",
        11: "अकरा", 12: "बारा डझन", 15: "पंधरा", 20: "वीस", 25: "पंचवीस", 30: "तीस", 40: "चाळीस", 50: "पन्नास", 100: "शंभर",
    },
    "Gujarati": {
        1: "એક", 2: "બે", 3: "ત્રણ", 4: "ચાર", 5: "પાંચ", 6: "છ", 7: "સાત", 8: "આઠ", 9: "નવ", 10: "દસ",
        11: "અગિયાર", 12: "બાર ડઝન", 15: "પંદર", 20: "વીસ", 25: "પચીસ", 30: "ત્રીસ", 40: "ચાલીસ", 50: "પચાસ", 100: "સો",
    },
    "Bengali": {  # নয় also means "isn't", which could rarely be read as 9
        1: "এক", 2: "দুই দু", 3: "তিন", 4: "চার", 5: "পাঁচ", 6: "ছয়", 7: "সাত", 8: "আট", 9: "নয়", 10: "দশ",
        11: "এগারো", 12: "বারো ডজন", 15: "পনেরো", 20: "কুড়ি বিশ", 25: "পঁচিশ", 30: "তিরিশ ত্রিশ", 40: "চল্লিশ",
        50: "পঞ্চাশ", 100: "একশো",
    },
    "Assamese": {
        1: "এক", 2: "দুই", 3: "তিনি", 4: "চাৰি", 5: "পাঁচ", 6: "ছয়", 7: "সাত", 8: "আঠ", 9: "ন", 10: "দহ",
        11: "এঘাৰ", 12: "বাৰ ডজন", 15: "পোন্ধৰ", 20: "বিছ কুৰি", 25: "পঁচিশ", 30: "ত্ৰিশ", 40: "চল্লিশ", 50: "পঞ্চাশ", 100: "এশ",
    },
    "Odia": {
        1: "ଏକ", 2: "ଦୁଇ", 3: "ତିନି", 4: "ଚାରି", 5: "ପାଞ୍ଚ", 6: "ଛଅ", 7: "ସାତ", 8: "ଆଠ", 9: "ନଅ", 10: "ଦଶ",
        11: "ଏଗାର", 12: "ବାର ଡଜନ", 15: "ପନ୍ଦର", 20: "କୋଡ଼ିଏ", 25: "ପଚିଶ", 30: "ତିରିଶ", 40: "ଚାଳିଶ", 50: "ପଚାଶ", 100: "ଶହେ",
    },
    "Tamil": {
        1: "ஒன்று ஒண்ணு ஒரு", 2: "இரண்டு ரெண்டு", 3: "மூன்று மூணு", 4: "நான்கு நாலு", 5: "ஐந்து அஞ்சு", 6: "ஆறு",
        7: "ஏழு", 8: "எட்டு", 9: "ஒன்பது", 10: "பத்து", 11: "பதினொன்று பதினொண்ணு", 12: "பன்னிரண்டு பன்னெண்டு டஜன்",
        15: "பதினைந்து பதினஞ்சு", 20: "இருபது", 25: "இருபத்தைந்து இருபத்தஞ்சு", 30: "முப்பது", 40: "நாற்பது",
        50: "ஐம்பது", 100: "நூறு",
    },
    "Telugu": {
        1: "ఒకటి ఒక", 2: "రెండు", 3: "మూడు", 4: "నాలుగు", 5: "ఐదు అయిదు", 6: "ఆరు", 7: "ఏడు", 8: "ఎనిమిది",
        9: "తొమ్మిది", 10: "పది", 11: "పదకొండు", 12: "పన్నెండు డజన్", 15: "పదిహేను", 20: "ఇరవై", 30: "ముప్పై",
        40: "నలభై", 50: "యాభై", 100: "వంద",
    },
    "Kannada": {
        1: "ಒಂದು", 2: "ಎರಡು", 3: "ಮೂರು", 4: "ನಾಲ್ಕು", 5: "ಐದು", 6: "ಆರು", 7: "ಏಳು", 8: "ಎಂಟು", 9: "ಒಂಬತ್ತು",
        10: "ಹತ್ತು", 11: "ಹನ್ನೊಂದು", 12: "ಹನ್ನೆರಡು ಡಜನ್", 15: "ಹದಿನೈದು", 20: "ಇಪ್ಪತ್ತು", 25: "ಇಪ್ಪತ್ತೈದು",
        30: "ಮೂವತ್ತು", 40: "ನಲವತ್ತು", 50: "ಐವತ್ತು", 100: "ನೂರು",
    },
    "Malayalam": {
        1: "ഒന്ന് ഒരു", 2: "രണ്ട്", 3: "മൂന്ന്", 4: "നാല്", 5: "അഞ്ച്", 6: "ആറ്", 7: "ഏഴ്", 8: "എട്ട്", 9: "ഒമ്പത്",
        10: "പത്ത്", 11: "പതിനൊന്ന്", 12: "പന്ത്രണ്ട് ഡസൻ", 15: "പതിനഞ്ച്", 20: "ഇരുപത്", 25: "ഇരുപത്തഞ്ച്",
        30: "മുപ്പത്", 40: "നാൽപത്", 50: "അമ്പത്", 100: "നൂറ്",
    },
}
_NUMBERS = {
    unicodedata.normalize("NFC", word): number
    for language in _NUMBER_WORDS.values() for number, words in language.items() for word in words.split()
}


def _said_number(number: float, words: str) -> bool:
    """He said this number, or a range around it such as "10-12"."""
    said = _numbers_in(words)
    return bool(said) and min(said) <= number <= max(said)


# Words for "finished", "run out". "No" words such as "nahi bacha" count as well.
_FINISHED = re.compile(
    r"khatam|khatm|khtm|khallas|finish|zero|empty|sold out|out of stock|ख़त्म|खत्म|खतम|ख़तम|खल्लास|"
    r"खाली|ज़ीरो|जीरो|ஆயிடுச்சு|తీరిపోయింది|ಮುಗಿದಿದೆ|തീർന്നു|संपल|સમાપ્ત|পুরো শেষ|শেষ|ସରିଗଲା",
    re.IGNORECASE,
)
_NO_BEFORE = {"not", "no", "don't", "dont", "never"}  # English puts "no" before the number it turns down


# Words for a box, carton or case. We aren't told what one holds, so they are never pieces.
BOX_WORDS = {
    unicodedata.normalize("NFC", word) for word in (
        "box boxes dabba dabbe dabbo dabbon daba dabe dibba dibbe dibbo dibbon peti petiyan petiya carton cartons "
        "case cases डब्बा डब्बे डब्बों डब्बो डिब्बा डिब्बे डिब्बों डिब्बो पेटी पेटियां पेटियाँ बॉक्स बोक्स कार्टन केस"
    ).split()
}


def _boxes_in(words: str) -> set[int]:
    """The numbers he said right before a box word: 4 in "4 डब्बे" or "char dabbe", but not 60 in
    "ek box mein 6 aate hain, to 60 piece"."""
    tokens = re.findall(r"\d+|[^\s\d.,!?;:\"'()।…-]+", unicodedata.normalize("NFC", words).lower())
    return {
        int(before) if before.isdigit() else _NUMBERS[before]
        for before, token in zip(tokens, tokens[1:])
        if token in BOX_WORDS and (before.isdigit() or before in _NUMBERS)
    }


def _said_exactly(number: float, words: str) -> bool:
    """He said this number, and not "9 nahi" or "नौ पीस नहीं"."""
    return number in _numbers_in(words, without_denied=True)


def _numbers_in(words: str, without_denied: bool = False) -> list[int]:
    """The numbers in what was said, as digits or as words, in order."""
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", unicodedata.normalize("NFC", words).lower())
    tokens = re.findall(r"\d+|[^\s\d.,!?;:\"'()।…-]+", text)
    said, at, tens = [], [], False  # tens: the last word was "twenty", "thirty" and so on
    for i, token in enumerate(tokens):
        value = int(token) if token.isdigit() else _NUMBERS.get(token)
        if value is not None and tens and not token.isdigit() and value < 10:
            said[-1] += value  # "ఇరవై ఐదు", twenty five
            at[-1] = i
            tens = False
            continue
        if value is not None:
            said.append(value)
            at.append(i)
        tens = value is not None and not token.isdigit() and value >= 20 and value % 10 == 0
    if without_denied:  # "10 nahi, 15" and "नौ पीस नहीं" say no after the number, "2, not 4" before it
        said = [n for n, i in zip(said, at)
                if not any(_says_no(t) and t not in _NO_BEFORE for t in tokens[i + 1 : i + 3])
                and not any(t in _NO_BEFORE for t in tokens[max(0, i - 2) : i])]
    return said


def _says_no(words: str) -> bool:
    plain = re.sub("[\u200b-\u200d]", "", unicodedata.normalize("NFC", words))
    # Vowel signs aren't letters to Python, so the Indian scripts are listed as a range.
    return bool(_NO.search(plain)) or not _NO_WORDS.isdisjoint(re.split(r"[^\w\u0900-\u0963\u0966-\u0dff]+", plain))


def _tool(name: str, description: str, **properties) -> dict:
    optional = {"callback_day", "callback_time", "product_sku", "say_if_ok"}
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": [key for key in properties if key not in optional],
        },
    }


DECLARATIONS = [
    _tool(
        "set_item",
        "Add a product to the order or change its quantity. Use it each time the shopkeeper gives or "
        "changes a quantity, or agrees to yours. The order changes only if the status is ok. "
        "ask_pieces: ask how many pieces they want. out_of_stock: say so and offer the alternative once, "
        "if there is one. not_enough_stock: say how many are available and ask if that works. "
        "below_minimum: say the minimum. check_quantity: this is far more than usual, so repeat the number, "
        "say usual_units, and ask if the number is right: '75? Aap aam taur pe 5 lete hain, 75 hi bhejun?' "
        "If usual_of is his_other_products, they have never bought it, so say it is their first order of it "
        "instead of a usual amount. If they say yes, send the same request again. "
        "not_in_order: it wasn't in the order, so there is nothing to remove. "
        "ask_how_many: they haven't said this number, or yes to it, so ask how many they want.",
        sku=_SKU,
        quantity={
            "type": "number",
            "description": "The new total for this product, not the change. 0 removes it.",
        },
        unit={
            "type": "string",
            "description": "The unit the shopkeeper used, in English and singular: piece, dozen, litre, ml, "
            "kg, gram, box (also dabba, डब्बा, डिब्बा, peti, पेटी), carton or case. Use piece if they said only a "
            "number. Never convert it yourself.",
        },
        say_if_ok={
            "type": "string",
            "description": "Your whole reply if the status is ok, in the language and script they are speaking now: "
            "that it is added, and what comes next, such as your next question. We say it at once, so you "
            "needn't reply again. If the status isn't ok, it is never said and you reply after reading it. "
            "With several set_item at once, give it only on the last one.",
        },
    ),
    _tool(
        "same_as_last_time",
        "Order the quantity of one product that the shop took last time. Use it only if they ask for the "
        "same as last time. Say the units aloud so they can correct them. never_bought: ask how many they "
        "want. Other statuses are the same as for set_item.",
        sku=_SKU,
        say_if_ok={
            "type": "string",
            "description": "Your whole reply if the status is ok, in the language and script they are speaking now: "
            "that it is added, and what comes next, such as your next question. We say it at once, so you "
            "needn't reply again. If the status isn't ok, it is never said and you reply after reading it. "
            "With several set_item at once, give it only on the last one.",
        },
    ),
    _tool(
        "update_shelf",
        "Use this when the shopkeeper says how many pieces of a product are left in the shop. It is not for "
        "orders. low: suggest suggest_units. he_decides: ask how many they want, and say if_he_asks_units "
        "only if they ask you. enough: don't push it. out_of_stock: the distributor has none. "
        "ask_pieces: ask how many pieces are left. never_bought: ask how many they want. no_number: they "
        "didn't say this number, so nothing is saved. If they are still checking, let them. Never make up a count.",
        sku=_SKU,
        units_left={"type": "integer", "description": "Pieces left. 0 if it has run out."},
    ),
    _tool(
        "read_order",
        "Get the order and total to read back. Use it when the shopkeeper has finished ordering, and again "
        "after any change. Say every item, size, quantity and the total, every time, then ask for a clear yes.",
    ),
    _tool(
        "confirm_order",
        "Place the order. Use it only after the shopkeeper has heard the full read-back and clearly said "
        "yes to it. Never use it after a no, a correction or a question. ok: it is placed, so thank them, "
        "and don't talk about delivery. not_a_yes: it is NOT placed. If they want a change, make it. "
        "Otherwise ask once more, plainly, whether to place it. read_back_first: use read_order and ask again. wait_for_yes: they haven't "
        "answered the read-back yet, so say it and wait. stock_changed: say how many are available now. "
        "cancelled: the earlier order is cancelled. empty: nothing is ordered.",
        their_answer={
            "type": "string",
            "enum": ["clear_yes", "no", "unclear"],
            "description": "What their last words mean, as an answer to 'shall I place this order?'",
        },
    ),
    _tool(
        "note_outcome",
        "Record something for Marico's team. callback: they want a call later. complaint: a problem, such "
        "as a wrong delivery. human_request: they want to speak to a person. do_not_call: they don't want "
        "any more calls. wrong_number: this isn't the shop. not_interested: they don't want to order. "
        "request: something you can't give, such as a discount. market_news: useful news, such as a "
        "competitor's offer. ok: you can say it is noted. ask_time: ask when suits them. check_time: the day "
        "or time is in the past or written wrongly, so correct it, or ask them if you aren't sure.",
        kind={"type": "string", "enum": list(OUTCOMES)},
        details={"type": "string", "description": "What they said, in one short English sentence"},
        callback_day={
            "type": "string",
            "description": "The day to call back, as YYYY-MM-DD. Needed for a callback. Work it out from "
            "today's date: '5 baje ke baad' is today, 'kal' is tomorrow, 'agle hafte' is 7 days from today, and 'kuch din baad' or a yes with no day is 3 days. Don't press them for an exact day. Otherwise never make up a day.",
        },
        callback_time={
            "type": "string",
            "description": "The earliest time to call, as 24-hour HH:MM. Shops mean daytime, so 5 baje is "
            "17:00. Leave it out if they gave no time. For 'subah' use 10:00, 'dopahar' 13:00, 'shaam' 17:00.",
        },
    ),
    _tool(
        "note_trial",
        "Record how a product the shop is trying is selling. Use it when they answer your question about "
        "the product under 'Trying now'. too_early: they can't tell yet, or it hasn't arrived.",
        sku=_SKU,
        result={"type": "string", "enum": list(TRIAL_RESULTS)},
    ),
    _tool(
        "note_reaction",
        "Remember how they reacted, so that the next call starts better. Use it when they are clearly "
        "frustrated or pleased, or say something worth knowing next time, such as 'kabhi saaman rehta hi "
        "nahi hai'. too_many_calls: they are annoyed by how often we call, so we will call less often. If they "
        "want no calls at all, use note_outcome with do_not_call instead. Not for ordinary answers. Don't tell them you are noting it. "
        "not_their_words: copy the words exactly as they said them.",
        mood={"type": "string", "enum": list(MOODS), "description": "neutral if it is only useful to know"},
        their_words={"type": "string", "description": "The important part, copied exactly, at most one sentence"},
        product_sku={"type": "string", "description": "The product they couldn't get, if it was about one"},
    ),
    _tool(
        "end_call",
        "Hang up, once there is nothing more to talk about. The phone system says closing_line and hangs up, "
        "unless they speak again. "
        "order_open: they asked for something that isn't placed, so read it back and ask, or if they don't "
        "want it, use note_outcome first.",
        closing_line={
            "type": "string",
            "description": "The last thing they hear, in the language and script they are speaking now. Don't "
            "repeat it in your words alongside end_call. One or two short, "
            "warm sentences: thank them if you haven't yet, say the order is placed if it is, and say that "
            "you are putting the phone down now.",
        },
    ),
]

_PARAMETERS = {tool["name"]: tool["parameters"] for tool in DECLARATIONS}


class Toolbox:
    """Runs the AI's tool requests on one call. A bad request gets a status, never an error."""

    def __init__(self, call: LiveCall):
        self._call = call
        self._words = ""  # what he said last
        self._words_before = ""  # what he said before that
        self._asked = ""  # what he heard us say just before his words
        self._all_words: set[str] = set()  # everything he has said on this call
        self._read_this_turn = False
        self._read_again = False  # he interrupted the read-back, so he hasn't heard the whole order
        self._doubted = False  # the AI took his last words as a yes, but they had a "no" in them
        self._asked_again = False  # he is answering after we doubted his yes
        self._unusual: list[dict] = []  # quantities to check with him before adding them

    def shopkeeper_spoke(self, words: str, missed: str = "", also_said: str = "", asked: str = "") -> None:
        """Start a new turn. Anything that needed an answer can now go ahead.

        `missed` is the part of our last reply that he may not have heard. `also_said` is what we
        said after it. If that wasn't a question, his yes may be to that and not to the order.
        `asked` is what he heard us say, so that a yes can agree to a number in it.
        """
        unheard = missed and not _only_the_question(missed)
        if self._read_this_turn and (unheard or (also_said and not also_said.endswith("?"))):
            self._read_again = True
        self._words_before, self._words = self._words, words
        self._asked = asked
        self._all_words |= _split(words)
        self._read_this_turn = False
        self._asked_again, self._doubted = self._doubted, False
        self._unusual.clear()

    def run(self, name: str, arguments: dict | None) -> dict:
        arguments = arguments or {}
        problem = _check(name, arguments)
        arguments = {key: value for key, value in arguments.items() if key != "say_if_ok"}  # for Conversation
        if problem:
            logs.call_event(self._call.call_id, "bad_tool_request", tool=name, problem=problem)
            return {"status": "bad_request", "problem": problem}

        # The AI could ask and then answer for the shopkeeper in the same turn. Don't let it.
        too_early = None
        if name == "confirm_order":
            if self._read_this_turn:
                too_early = "wait_for_yes"
            elif arguments["their_answer"] != "clear_yes":
                too_early = "not_a_yes"
            elif _says_no(self._words) and not self._asked_again:
                too_early = "not_a_yes"
                self._doubted = True
            elif self._read_again:
                too_early = "read_back_first"
            arguments = {}  # their_answer was only for this check
        elif name == "update_shelf" and not self._counted(arguments["units_left"]):
            too_early = "no_number"
        elif name == "note_reaction" and not self._are_his(arguments["their_words"]):
            too_early = "not_their_words"
        elif name == "set_item" and self._boxes_as_pieces(arguments):
            too_early = "ask_pieces"
        elif name == "set_item" and arguments in self._unusual:
            too_early = "check_quantity"
        elif name == "set_item" and not self._agreed(arguments["quantity"]):
            too_early = "ask_how_many"
        if too_early:
            logs.call_event(self._call.call_id, "tool_blocked", tool=name, status=too_early)
            return {"status": too_early}
        try:
            answer = getattr(self._call, name)(**arguments)
        except Exception:
            logs.call_problem(self._call.call_id, "tool_failed", tool=name)
            return {"status": "failed", "problem": "Nothing was changed. Say you couldn't do it."}
        if name == "read_order":
            self._read_this_turn = True
            self._read_again = False
        if answer["status"] == "check_quantity":
            self._unusual.append(arguments)
        return answer

    def _boxes_as_pieces(self, arguments: dict) -> bool:
        """He said that many boxes, and the AI sent them as pieces: "4 डब्बे" as 4 pieces."""
        unit = str(arguments.get("unit") or "piece").strip().lower()
        if unit not in PIECES and unit.removesuffix("s") not in PIECES:
            return False
        return arguments.get("quantity") in _boxes_in(f"{self._words_before} {self._words}")

    def _agreed(self, quantity) -> bool:
        """He said this number, or yes to it. Sarvam's AI once took "it sold very well" as a yes to 6."""
        if type(quantity) not in (int, float) or quantity == 0:  # "rehne do" removes it without a number
            return True
        if _said_exactly(quantity, f"{self._words_before} {self._words}"):
            return True
        return _said_exactly(quantity, self._asked) and _says_yes(self._words) and not _says_no(self._words)

    def _counted(self, units_left) -> bool:
        """Gemini once made up a count when he only said that he would have to look."""
        if type(units_left) not in (int, float):
            return True
        if units_left == 0:  # "khatam ho gaya" has no number, but "kaafi bacha hai" isn't 0 either
            words = f"{self._words_before} {self._words}"
            return _says_no(words) or bool(_FINISHED.search(words)) or 0 in _numbers_in(words)
        return _said_number(units_left, f"{self._words_before} {self._words}")

    def _are_his(self, quote: str) -> bool:
        """The AI may shorten what he said, but not make it up."""
        words = _split(quote)
        return bool(words) and len(words & self._all_words) >= 0.8 * len(words)


def _split(text: str) -> set[str]:
    return set(re.sub(r"[.,!?;:\"'()।…-]", " ", text.lower()).split())


def _only_the_question(missed: str) -> bool:
    """He talked over "Confirm kar doon?", but had already heard every product and the total."""
    return missed.endswith("?") and len(missed.split()) <= 6 and not re.search(r"\d|[.!?।]\s", missed)


def _check(name: str, arguments: dict) -> str | None:
    """What is wrong with the AI's request, or None if it is fine."""
    if name not in _PARAMETERS:
        return f"There is no tool called {name}"
    known, needed = _PARAMETERS[name]["properties"], _PARAMETERS[name]["required"]
    missing = [key for key in needed if key not in arguments]
    if missing:
        return f"Missing: {', '.join(missing)}"
    unknown = [key for key in arguments if key not in known]
    if unknown:
        return f"Not used by this tool: {', '.join(unknown)}"
    not_text = [key for key, value in arguments.items() if known[key]["type"] == "string" and not isinstance(value, str)]
    if not_text:
        return f"Must be text: {', '.join(not_text)}"
    return None
