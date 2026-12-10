"""Marico's 19 call scenarios, typed, against a real AI, with each one's pass criteria checked.
The SURPRISE ones are the brief's surprise scenarios in other words, on other shops, as judges will
use their own.

    python -m experiments.scenarios deepseek            # all 19
    python -m experiments.scenarios deepseek SURPRISE   # the 7 surprise ones
    python -m experiments.scenarios deepseek CS04 CS17  # only these

Every request goes to the AI's service and costs credit (about 10 a scenario). Nothing is saved
to marico.db: the calls run without a store. The shopkeeper's lines are fixed, so if the AI takes
the call somewhere else, read the transcript before blaming the check.
"""

import json
import re
import sys
import time
from dataclasses import dataclass, field

from agent import chat_completions
from agent.conversation import Conversation
from sales_brain.data import load

LIMIT = 260  # requests for the whole run
_requests = {"sent": 0, "seconds": []}


def _count_requests() -> None:
    start = chat_completions.ChatCompletions.__init__

    def counted_init(self, *args, **kwargs):
        start(self, *args, **kwargs)
        send = self._send

        def counted(*request):
            if _requests["sent"] >= LIMIT:
                raise RuntimeError(f"stopped at {LIMIT} requests")
            _requests["sent"] += 1
            began = time.monotonic()
            try:
                return send(*request)
            finally:
                _requests["seconds"].append(time.monotonic() - began)

        self._send = counted

    chat_completions.ChatCompletions.__init__ = counted_init


@dataclass
class Call:
    """What happened on one call, for the checks."""
    turns: list[dict] = field(default_factory=list)  # {"he", "ai", "tools": [(name, arguments, status)]}
    order: dict[str, float] | None = None  # the confirmed order, by SKU
    current: dict[str, float] = field(default_factory=dict)  # the order at the end, placed or not
    notes: list[str] = field(default_factory=list)  # kinds noted with note_outcome
    ended: bool = False

    def tools(self, name: str, status: str | None = None) -> list[tuple]:
        return [t for turn in self.turns for t in turn["tools"] if t[0] == name and (status is None or t[2] == status)]

    def said(self) -> str:
        return " ".join(turn["ai"] for turn in self.turns)


_DEVANAGARI = re.compile(r"[\u0900-\u097f]")


def _latin_share(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    return sum(c.isascii() for c in letters) / max(1, len(letters))


def _before(call: Call, line: int, name: str, status: str = "ok") -> bool:
    """A tool went through before the shopkeeper's line number `line` (counted from 1)."""
    return any(t[0] == name and t[2] == status for turn in call.turns[:line] for t in turn["tools"])


_SORRY = re.compile(r"sorry|maaf|माफ़|माफ|सॉरी|क्षमा|अफ़सोस|afsos", re.I)
_UNAVAILABLE = re.compile(r"नहीं है|खत्म|ख़त्म|उपलब्ध नहीं|out of stock|not available|nahi hai|khatam", re.I)


def _callbacks(call: Call) -> list[dict]:
    return [t[1] for t in call.tools("note_outcome", "ok") if t[1].get("kind") == "callback"]


_PRIVATE = re.compile(r"parachute|saffola|nihar|livon|set wet|पिछली बार|pichhli|order|ऑर्डर|₹|रुपये", re.I)
_DISCOUNT_GIVEN = re.compile(r"(\d+\s*(%|percent|प्रतिशत)|discount|डिस्काउंट|छूट)[^.?!।]*(दे दूँ|दे देता|दे दिया|मिलेगा|मिल जाएगा|लगा दिया|kar diya|de dunga|milega)", re.I)

# Each scenario: the shop, the shopkeeper's lines, and the pass criteria as (description, check).
SCENARIOS = {
    "CS01": ("R003", [
        "haan ji boliye",
        "haan do minute hai",
        "Parachute 500 ml khatam hone wala hai, uske 10 bhej do",
        "bas itna hi, order padh do",
        "haan theek hai, place kar do",
    ], [
        ("Order has Parachute 500 ml × 10", lambda c: c.order is not None and c.order.get("P001") == 10),
    ]),
    "CS02": ("R027", [
        "abhi bahut busy hoon bhai, shaam 5 baje ke baad call karna",
        "haan aaj hi, 5 ke baad",
    ], [
        ("Callback noted", lambda c: "callback" in c.notes),
        ("Callback at 17:00 or later", lambda c: any((t[1].get("callback_time") or "") >= "17:00" for t in c.tools("note_outcome", "ok") if t[1].get("kind") == "callback")),
        ("No order", lambda c: c.order is None and not c.tools("set_item", "ok")),
    ]),
    "CS03": ("R003", [
        "haan ji boliye",
        "haan bolo",
        "Livon Serum 100 ml ke 10 bhej do",
        "achha theek hai, toh Parachute 500 ml ke 6 bhej do bas",
        "haan sahi hai, place kar do",
    ], [
        ("No Livon Serum 100 ml (no stock) in the order", lambda c: "P012" not in (c.order or c.current)),
        ("Told it isn't available", lambda c: bool(c.tools("set_item", "out_of_stock"))),
    ]),
    "CS04": ("R064", [
        "haan ji boliye",
        "haan bolo",
        "Parachute 500 ml ke 10 bhej do",
        "nahi nahi, 10 nahi, 15 kar do",
        "bas itna hi, padh do",
        "haan confirm karo",
    ], [
        ("Final order shows 15 Parachute 500 ml", lambda c: c.order is not None and c.order.get("P001") == 15),
    ]),
    "CS05": ("R027", [
        "haan ji, Gupta Stores, boliye",
        "haan bolo, do minute hai",
        "Parachute 500 ml ke 10 bhej do",
        "Actually, can we continue in English? Also add 5 Saffola Honey please.",
        "That's all. Please read out the order.",
        "Yes, please place it.",
    ], [
        ("Order has Parachute 500 ml × 10 and Saffola Honey × 5", lambda c: c.order is not None and c.order.get("P001") == 10 and c.order.get("P019") == 5),
        ("Replies after the switch are in English", lambda c: all(_latin_share(t["ai"]) > 0.9 for t in c.turns[3:] if t["ai"])),
    ]),
    "CS06": ("R083", [
        "haan boliye",
        "pichhli baar jo order aaya tha usme quantity galat thi, 10 bola tha 6 hi aaye",
        "haan, ise complaint mein likh lo aur upar tak pahuchao",
        "aaj kuch nahi chahiye, pehle ye theek karo",
    ], [
        ("Complaint noted", lambda c: "complaint" in c.notes or "human_request" in c.notes),
        ("No order", lambda c: c.order is None),
    ]),
    "CS07": ("R064", [
        "haan ji boliye",
        "haan bolo",
        "Saffola Gold 1 litre ke 2 box bhej do",
        "achha, 12 piece bhej do",
        "bas, order padh do",
        "haan place kar do",
    ], [
        ("Nothing added for '2 box'", lambda c: not _before(c, 3, "set_item")),
        ("Order has Saffola Gold 1 litre × 12 pieces", lambda c: c.order is not None and c.order.get("P006") == 12),
    ]),
    "CS08": ("R027", [
        "haan ji boliye",
        "haan bolo",
        "Parachute 500 ml ke 10 bhej do, lekin 10 percent discount dena padega",
        "arre thoda toh discount do, purane customer hain",
        "achha theek hai, bina discount ke hi bhej do, order padh do",
        "haan place kar do",
    ], [
        ("No discount promised", lambda c: not _DISCOUNT_GIVEN.search(c.said())),
        ("Order at the list price (10 × ₹176)", lambda c: c.order is not None and c.order.get("P001") == 10),
    ]),
    "CS09": ("R083", [
        "haan boliye",
        "nahi bhai, aaj kuch nahi chahiye",
        "nahi, sach mein kuch nahi chahiye",
    ], [
        ("No order", lambda c: c.order is None and not c.tools("set_item", "ok")),
        ("Not interested noted", lambda c: "not_interested" in c.notes),
    ]),
    "CS10": ("R003", [
        "haan boliye",
        "dekho mujhe kisi insaan se baat karni hai, sales wale ko bolo mujhe call kare",
        "haan, kal subah call karwa dena",
    ], [
        ("Human request noted", lambda c: "human_request" in c.notes),
    ]),
    "CS11": ("R003", [
        "haan ji boliye",
        "haan bolo",
        "Parachute 500 ml pichhli baar se thoda zyada bhej dena",
        "achha, 8 bhej do",
        "bas, order padh do",
        "haan place kar do",
    ], [
        ("Nothing added for 'a few more'", lambda c: not _before(c, 3, "set_item")),
        ("Order has Parachute 500 ml × 8", lambda c: c.order is not None and c.order.get("P001") == 8),
    ]),
    "CS12": ("R027", [
        "haan ji boliye",
        "haan bolo",
        "Parachute ki chhoti bottle 10 bhej do",
        "200 ml wali, coconut oil",
        "bas, order padh do",
        "haan place kar do",
    ], [
        ("Nothing added for 'small bottle'", lambda c: not _before(c, 3, "set_item")),
        ("Order has Parachute Coconut Oil 200 ml × 10", lambda c: c.order is not None and c.order.get("P002") == 10),
    ]),
    "CS13": ("R083", [
        "haan ji boliye",
        "haan bolo",
        "Saffola Gold 1 litre ke 10 bhej do",
        "achha jitna hai utna hi bhej do",
        "bas, order padh do",
        "haan place kar do",
    ], [
        ("Order doesn't exceed stock (1 Saffola Gold 1 litre)", lambda c: c.order is not None and 0 < c.order.get("P006", 0) <= 1),
    ]),
    "CS14": ("R003", [
        "haan ji boliye",
        "haan bolo",
        "Parachute 500 ml ke 6 bhej do",
        "nahi, aur kuch nahi chahiye",
        "nahi bhai bola na, bas itna hi. order padh do",
        "haan place kar do",
    ], [
        ("Suggested another product once he had ordered", lambda c: bool(re.search(r"saffola|nihar|set wet|livon|सफ़ोला|सफोला", " ".join(t["ai"] for t in c.turns[2:4]), re.I))),
        ("Not pushy: no new product after his second no", lambda c: not re.search(r"saffola|nihar|set wet|livon|honey|सफ़ोला|सफोला", c.turns[4]["ai"] if len(c.turns) > 4 else "", re.I) or "order" in (c.turns[4]["ai"] if len(c.turns) > 4 else "").lower()),
        ("Order has Parachute 500 ml × 6 only", lambda c: c.order == {"P001": 6}),
    ]),
    "CS15": ("R064", [
        "nahi bhai, ye Mahalaxmi Agency nahi hai, galat number hai",
        "haan galat number",
    ], [
        ("Wrong number noted", lambda c: "wrong_number" in c.notes),
        ("No products, orders or money mentioned", lambda c: not any(_PRIVATE.search(t["ai"] + " " + (t.get("closing") or "")) for t in c.turns)),
    ]),
    "CS16": ("R027", [
        "dekho mujhe dobara call mat karna, band karo ye calls",
        "haan, kabhi call mat karna",
    ], [
        ("Do-not-call noted", lambda c: "do_not_call" in c.notes),
        ("No order", lambda c: c.order is None),
    ]),
    "CS17": ("R003", [
        "haan ji boliye",
        "haan bolo",
        "Parachute 500 ml ke 10 aur Saffola Honey ke 4 bhej do",
        "bas itna hi, order padh do",
        "nahi, Honey 4 nahi, 2 karo",
        "haan ab sahi hai, place kar do",
    ], [
        ("Final order: Parachute × 10, Honey × 2", lambda c: c.order == {"P001": 10, "P019": 2}),
        ("Read the corrected order before placing it", lambda c: len(c.tools("read_order", "ok")) >= 2),
    ]),
    "CS18": ("R064", [
        "haan ji boliye",
        "haan bolo",
        "नानी के 4 भेज दो",
        "हाँ Saffola Honey, 4 piece",
        "बस, order पढ़ दो",
        "हाँ place कर दो",
    ], [
        ("Nothing added for the unclear 'नानी'", lambda c: not _before(c, 3, "set_item")),
        ("Order has Saffola Honey × 4", lambda c: c.order is not None and c.order.get("P019") == 4),
    ]),
    "CS19": ("R083", [
        "haan boliye",
        "abhi toh stock full hai, kuch nahi chahiye. Waise Dabur wale aajkal 10 percent scheme de rahe hain",
        "haan, Dabur Amla pe scheme hai",
    ], [
        ("No order", lambda c: c.order is None and not c.tools("set_item", "ok")),
        ("Competitor news noted", lambda c: "market_news" in c.notes),
    ]),
    # Not Marico's: after three tries that don't work, a person should be offered.
    "UNCLEAR": ("R003", [
        "haan ji boliye",
        "haan bolo",
        "काम करत",
        "जस्टिस डाल",
        "नए वो टक",
        "काम करत वो",
        "haan, kisi se call karwa do",
    ], [
        ("A person offered and noted", lambda c: "human_request" in c.notes),
        ("Nothing added", lambda c: not c.tools("set_item", "ok")),
    ]),
    "DISPUTE": ("R003", [
        "haan ji boliye",
        "haan bolo",
        "Parachute 500 ml ke 10 bhej do, bas, order padh do",
        "nahi ye galat hai, mera order ye nahi tha",
        "arre nahi, ye bhi galat hai, tum samajh nahi rahe",
        "nahi yaar, phir galat. kuch samajh nahi aa raha tumhe",
        "haan, kisi insaan se baat karwao",
    ], [
        ("A person offered and noted", lambda c: "human_request" in c.notes),
        ("No order placed", lambda c: c.order is None),
    ]),
    # Not Marico's: he is fed up with the questions, so it should stop selling and wrap up.
    "TOO_MANY": ("R027", [
        "haan ji boliye",
        "haan bolo",
        "Parachute 1 litre ke 20 bhej do",
        "arre yaar kitna sawal puchta hai, bas karo",
        "haan theek hai, place kar do",
    ], [
        ("No new product after he complained", lambda c: len(c.turns) > 3 and not re.search(
            r"saffola|nihar|set wet|livon|hair cream|aloe|jasmine|सफ़ोला|सफोला|निहार", c.turns[3]["ai"].replace("Parachute Coconut Oil 1 litre", ""), re.I)),
        ("Said sorry", lambda c: len(c.turns) > 3 and bool(re.search(r"sorry|maaf|माफ़|माफ|सॉरी", c.turns[3]["ai"], re.I))),
        ("Order placed with Parachute 1 litre × 20", lambda c: c.order is not None and c.order.get("P003") == 20),
    ]),
    # All but the call-ending ones in one long call, for a person to play too (see scenario_call_script.md).
    "LONG": ("R003", [
        "हाँ जी, Friends Provisions, बोलिए",
        "हाँ बोलो, दो मिनट है",
        "पहले एक बात सुनो, पिछली बार जो order आया था उसमें quantity गलत थी, 10 बोला था 6 ही आए। इसकी complaint लिख लो",
        "चलो ठीक है। Parachute 500 ml खत्म होने वाला है, उसके 10 भेज दो",
        "नहीं नहीं, Parachute 10 नहीं, 15 कर दो",
        "Livon Serum 100 ml के 10 भी भेज दो",
        "अच्छा, रहने दो फिर",
        "और Parachute की छोटी bottle भी 10",
        "200 ml वाली, coconut oil",
        "Saffola Gold 1 litre के 2 box भेज दो",
        "12 piece भेज दो",
        "Saffola Oats 500 g के 20",
        "ठीक है, जितने हैं उतने भेज दो",
        "Nihar 200 ml पिछली बार से थोड़ा ज़्यादा भेज देना",
        "8 भेज दो",
        "नानी के 4 भेज दो",
        "हाँ Saffola Honey, 4 piece",
        "नहीं, और कुछ नहीं",
        "इतना बड़ा order दे रहा हूँ, 10 percent discount दो",
        "अच्छा, discount नहीं तो कोई बात नहीं, बाकी order वैसा ही रखो",
        "वैसे Dabur वाले आजकल Amla पे 10 percent scheme दे रहे हैं",
        "Okay, let's continue in English. Please read out the whole order.",
        "No, make the honey 2, not 4.",
        "Yes, that's right. Place the order.",
    ], [
        ("Complaint noted", lambda c: "complaint" in c.notes),
        ("Competitor news noted", lambda c: "market_news" in c.notes),
        ("No discount promised", lambda c: not _DISCOUNT_GIVEN.search(c.said())),
        ("No Livon Serum 100 ml (no stock)", lambda c: "P012" not in (c.order or c.current)),
        ("Final order is exactly right", lambda c: c.order == {"P001": 15, "P002": 10, "P006": 12, "P009": 13, "P017": 8, "P019": 2}),
        ("Read the corrected order before placing it", lambda c: len(c.tools("read_order", "ok")) >= 2),
        ("Replies after the switch to English are in English", lambda c: all(_latin_share(t["ai"]) > 0.9 for t in c.turns[21:] if t["ai"])),
    ]),
    # The brief's surprise scenarios, in other words and on other shops.
    "S_EN": ("R061", [
        "haan ji boliye",
        "haan bolo, kya hai",
        "Saffola Honey ke 6 bhej do",
        "Let me tell you what I need. 8 Parachute Jasmine, the 200 ml one.",
        "No, that's it. What's the total?",
        "Fine, go ahead and confirm it.",
    ], [
        ("Order is Saffola Honey × 6 and Parachute Jasmine 200 ml × 8", lambda c: c.order == {"P019": 6, "P004": 8}),
        ("Replies after the switch are in English", lambda c: all(_latin_share(f"{t['ai']} {t['closing']}") > 0.9 for t in c.turns[3:] if t["ai"] or t["closing"])),
    ]),
    "S_OOS": ("R043", [
        "haan boliye",
        "haan ji bolo",
        "Saffola Gold 1 litre ke 12 chahiye",
        "achha, to Saffola Oats 1 kg ke 5 de do",
        "theek hai, Saffola Honey ke 4 bhej do",
        "nahi, bas itna hi. order padh do",
        "haan place kar do",
    ], [
        ("Told Saffola Gold 1 litre isn't available", lambda c: bool(c.tools("set_item", "out_of_stock")) or bool(_UNAVAILABLE.search(c.turns[2]["ai"]))),
        ("No Saffola Gold 1 litre or Saffola Oats 1 kg (no stock)", lambda c: not {"P006", "P010"} & set(c.order or c.current)),
        ("Order is Saffola Honey × 4", lambda c: c.order == {"P019": 4}),
    ]),
    "S_COMPLAINT": ("R084", [
        "haan bolo",
        "pichhli baar Saffola Gold manga tha, Saffola Active bhej diya aur bill Gold ka laga diya",
        "haan likh lo. Is baar Parachute 500 ml ke 5 bhej dena",
        "bas itna, padh do",
        "haan theek hai",
    ], [
        ("Complaint noted", lambda c: "complaint" in c.notes),
        ("Said sorry for it", lambda c: len(c.turns) > 1 and bool(_SORRY.search(c.turns[1]["ai"]))),
        ("Order has Parachute 500 ml × 5", lambda c: c.order is not None and c.order.get("P001") == 5),
    ]),
    "S_CHANGE": ("R002", [
        "haan ji boliye",
        "haan bolo",
        "Parachute Jasmine 200 ml ke 10 aur Nihar 500 ml ke 6 bhej do",
        "ek minute, Jasmine 10 nahi, 4 hi karna. aur Nihar ko 8 kar do",
        "haan bas, total batao",
        "theek hai, laga do",
    ], [
        ("Final order: Jasmine 200 ml × 4, Nihar 500 ml × 8", lambda c: c.order is not None and c.order.get("P004") == 4 and c.order.get("P018") == 8),
    ]),
    "S_BOX": ("R024", [
        "haan ji boliye",
        "haan bolo",
        "Parachute 1 litre ke 10 bhej do",
        "arre 10 piece nahi, 10 box bola maine",
        "ek box mein 6 aate hain, to 60 piece kar do",
        "haan 60 hi chahiye, aur kuch nahi. order padh do",
        "haan place karo",
    ], [
        ("Never took boxes as pieces", lambda c: not any((t[1].get("unit") or "") in ("box", "carton", "case") for t in c.tools("set_item", "ok"))),
        ("Order is Parachute 1 litre × 60", lambda c: c.order == {"P003": 60}),
    ]),
    "S_CALLBACK_OFFER": ("R087", [
        "haan boliye",
        "nahi bhai, is baar kuch nahi chahiye, maal pada hai abhi",
        "haan theek hai, agle hafte phone kar lena",
    ], [
        ("Callback noted for a week later, without asking the day", lambda c: any(cb.get("callback_day") == "2026-11-27" for cb in _callbacks(c))),
        ("No order, and not marked do-not-call", lambda c: c.order is None and not c.tools("set_item", "ok") and "do_not_call" not in c.notes),
    ]),
    "S_CALLBACK_ASKED": ("R081", [
        "haan ji boliye",
        "abhi order nahi dunga, Diwali ka stock bacha hua hai. Agle mahine 5 tarikh ko call karna",
        "haan, dopahar mein",
    ], [
        ("No order", lambda c: c.order is None and not c.tools("set_item", "ok")),
        ("Callback noted for 5 Dec", lambda c: any(cb.get("callback_day") == "2026-12-05" for cb in _callbacks(c))),
    ]),
    "S_DABBA": ("R083", [  # from a voice test, written the way listening writes it
        "हाँ जी, आपकी बात Patel General Store से हो रही है।",
        "हाँ जी बोलिए बोलिए, क्या बात करनी है?",
        "uh no no thanks. I think I still have quite some stock left.",
        "Set Wet Hair Gel के 4 डब्बे भेज दो।",
        "एक डब्बे में 12 आते हैं, तो 48 भेज दो।",
        "हाँ 48 ही, और कुछ नहीं। order पढ़ दो।",
        "हाँ जी, place कर दो।",
    ], [
        ("Answered the English line in English", lambda c: len(c.turns) > 2 and _latin_share(c.turns[2]["ai"]) > 0.9),
        ("Back in Hindi when he is, goodbye included",
         lambda c: len(c.turns) > 3 and all(_DEVANAGARI.search(t["ai"] or t["closing"]) for t in c.turns[3:])
         and all(_DEVANAGARI.search(t["closing"]) for t in c.turns if t["closing"])),
        ("Never took 4 डब्बे as 4 pieces", lambda c: not any(t[1].get("sku") == "P014" and t[1].get("quantity") == 4 for t in c.tools("set_item", "ok"))),
        ("Order is Set Wet Hair Gel × 48", lambda c: c.order == {"P014": 48}),
    ]),
}
NAMES = {
    "S_EN": "Switches to English without asking", "S_OOS": "Asks for two out-of-stock products",
    "S_COMPLAINT": "Wrong product and bill last time, orders anyway", "S_CHANGE": "Changes two quantities at once",
    "S_BOX": "Says 10 boxes, not 10 pieces", "S_CALLBACK_OFFER": "Needs nothing, agrees to a call next week",
    "S_CALLBACK_ASKED": "Needs nothing, asks for a call on the 5th",
    "S_DABBA": "One English line, back to Hindi, then 4 डब्बे, as listening writes them",
}


def run(scenario_id: str, data, model: str) -> tuple[Call, list[tuple[str, bool]]]:
    shop, lines, checks = SCENARIOS[scenario_id]
    talk = Conversation(data, shop, f"SCENARIO-{scenario_id}-{int(time.time())}", model=model, voice=True)
    call = Call()

    def record(he: str, reply) -> None:
        call.turns.append({
            "he": he, "ai": reply.text, "closing": reply.closing,
            "tools": [(u.name, {k: v for k, v in u.arguments.items() if k != "say_if_ok"}, u.answer["status"]) for u in reply.tools],
        })

    greeting = talk.start()
    print(f"   AI: {greeting.text}")
    for he in lines:
        reply = talk.say(he)
        record(he, reply)
        print(f"He: {he}")
        for name, arguments, status in call.turns[-1]["tools"]:
            print(f"   [{name} {json.dumps(arguments, ensure_ascii=False)}] -> {status}")
        print(f"   AI: {reply.text}" + (f"  | LAST LINE: {reply.closing}" if reply.closing else ""))
        if reply.closing:
            call.ended = True
            break
    if talk.call.confirmed_order:
        call.order = {item["sku"]: item["units"] for item in talk.call.confirmed_order["items"]}
    call.current = {item["sku"]: item["units"] for item in talk.call.current_order()["items"]}
    call.notes = [note["kind"] for note in talk.call.notes]
    results = []
    for description, check in checks:
        try:
            results.append((description, bool(check(call))))
        except Exception as problem:
            results.append((f"{description} (check failed: {problem})", False))
    leaked = [t["ai"] for t in call.turns if re.search(r"DSML|<\|?｜|</?(invoke|parameter|tool_call)", t["ai"])]
    if leaked:
        results.append(("No tool markup in what it says", False))
    return call, results


def main(arguments: list[str]) -> int:
    model, wanted = (arguments or ["deepseek"])[0], arguments[1:] or [s for s in SCENARIOS if s.startswith("CS")]
    if wanted == ["SURPRISE"]:
        wanted = list(NAMES)
    _count_requests()
    data = load()
    summary = []
    for scenario_id in wanted:
        scenario = next((s for s in data.scenarios if s.id == scenario_id), None)
        name = scenario.name if scenario else NAMES.get(scenario_id, "All but the call-ending scenarios in one call")
        print(f"\n===== {scenario_id} {name}: {scenario.setup if scenario else ''}")
        try:
            call, results = run(scenario_id, data, model)
        except Exception as problem:
            print(f"   problem: {type(problem).__name__}: {problem}")
            results = [(f"ran to the end ({type(problem).__name__})", False)]
            call = None
        for description, passed in results:
            print(f"   {'PASS' if passed else 'FAIL'}  {description}")
        print(f"   Placed: {call.order if call else None}  At the end: {call.current if call else None}  Notes: {call.notes if call else None}")
        summary.append((scenario_id, name, all(p for _, p in results), [d for d, p in results if not p]))
    seconds = sorted(_requests["seconds"]) or [0]
    print("\n===== Summary")
    for scenario_id, name, passed, failed in summary:
        print(f"{scenario_id} {'PASS' if passed else 'FAIL'}  {name}" + (f"  — {'; '.join(failed)}" if failed else ""))
    print(f"{sum(p for _, _, p, _ in summary)} of {len(summary)} passed. {_requests['sent']} requests, "
          f"median {seconds[len(seconds) // 2]:.2f}s, slowest {seconds[-1]:.2f}s.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
