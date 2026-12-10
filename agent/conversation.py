"""One call: passes the shopkeeper's words to the AI, runs its tools, and returns what it says."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from agent import instructions
from agent.ai import DEFAULT, AIUnavailable, connect, said, tool_result
from agent.tools import DECLARATIONS, Toolbox
from sales_brain import logs, settings
from sales_brain.data import Data
from sales_brain.live_call import LiveCall
from sales_brain.database import ERRORS as DATABASE_ERRORS
from sales_brain.store import Store
from sales_brain.suggest import plan

PICKED_UP = "(The shopkeeper has picked up the phone. Start the call.)"
# Gemini ends almost every sentence with "ji", even when told not to.
_JI = re.compile(r"\s+(?:जी|ji)(?=\s*(?:[,.?!।]|$))", re.IGNORECASE)
MOST_ROUNDS = 8  # of tool requests before the AI must speak; more means it is stuck
MOST_AMOUNT_NOTES = 2  # times in one turn we tell it an amount was wrong; after that we cut the sentence

# He is fed up with the questions or the call. The AI should note it, and if it doesn't, we do.
_FED_UP = re.compile(
    r"kitn[ae] (?:sawaa?l|savaa?l|question)|bahut (?:sawaa?l|savaa?l|question)|kitna time|kitni der|"
    r"bas kar[oi]|dimaa?g mat|sir mat|pak[ae]? (?:diya|gaya)|bore (?:mat|kar)|too many questions|so many questions|"
    r"stop asking|enough questions|कितन[ेा] सवाल|बहुत सवाल|सवाल ही सवाल|कितना टाइम|कितनी देर|बस कर[ोिी]|"
    r"दिमाग मत|दिमाग़ मत|सिर मत|पका (?:दिया|रहे)|बोर मत",
    re.IGNORECASE,
)

# Is a sentence of his English? Listening writes Hindi in Devanagari, and a typed chat writes it in
# English letters, so a word in English letters is English unless it is one of these Hindi words.
# Words of both languages ("to", "do", "is", "me", "the", "are") and words that say little ("ok",
# "yes", "thanks") don't count.
_HINDI = frozenset((
    "haan han haa ha haanji hanji nahi nahin nai nhi na mat kya kyu kyun kyon kaise kitna kitne kitni kab "
    "kahan kaun kuch koi hai hain hu hoon hun ho tha thi thay raha rahe rahi gaya gaye gayi gya hoga hogi "
    "honge ka ke ki ko se mein mai pe par ye yeh wo woh vo aur bhi ya phir fir abhi ab jab tab kal aaj parso "
    "bhej bhejo bhejna bhejdo bhejiye bhejte bhejenge bhijwa kar karo karna kardo karde kariye kijiye karenge "
    "karunga karta karte de dena dedo dijiye diya diye lo le lena lelo lijiye liya liye chahiye chaiye chahie "
    "wala wale wali waala maal saman samaan baar pichhli pichli agle agla agli hafte hafta din mahina mahine "
    "tarikh baje subah shaam sham dopahar raat bolo boliye bol batao bataiye batana suno suniye ruko rukiye "
    "dekho dekhiye padh padho padhiye likh likho likhiye laga lagao lagado rakh rakho rakhiye rakhna hata "
    "hatao hatado chhodo chodo rehne rehnedo ek teen char chaar paanch panch chhe saat aath nau das bees "
    "pachas sau aap aapka aapki aapke apna apni apne hum humko hame hamein mujhe mera meri mere tum tumhe "
    "uska uski uske iska iski iske isme usme inme unme isko usko bhi sirf bilkul zaroor jarur jaldi zyada "
    "jyada kam thoda thodi itna itne utna bahut bohot toh lekin magar kyunki matlab yaar arre arey bhai "
    "bhaiya ji dukaan dukan paisa paise rupaye milega milta chalega theek thik achha acha accha sahi galat "
    "bas chalo shukriya dhanyavaad dhanyawad namaste namaskar"
).split())
_BOTH = frozenset("to do is me the so us main bus in hi are he".split())
_FILLERS = frozenset("ok okay yes yeah yep no nope thanks thank sorry hello hmm uh um ah oh".split())
_ENGLISH = frozenset((
    "i i'm i'll i've i'd my you your you're we we'll we're our they them their it it's its this that that's "
    "these those what what's which who where when why how will would shall should can could can't have has "
    "had been be was were am does did don't doesn't didn't won't not and or but if of for with from at on "
    "by about than as a an all any some every enough only more less much many again also just now then "
    "there here already still quite really actually maybe please fine good great right sure let let's tell "
    "talk speak continue english go ahead come take keep put make see look wait same done finished think "
    "know need want send add remove change cancel place confirm read out total price order stock call later "
    "tomorrow today week next last time left sell sold selling buy bought got get give one two"
).split())
_UNITS = frozenset("ml l litre liter litres liters kg g gm gram grams piece pieces pc pcs box boxes dozen "
                   "carton cartons case cases packet packets bottle bottles dabba dabbe dibba dibbe peti".split())
ENGLISH_NOW = "(They are speaking English now: reply in English, also in say_if_ok and closing_line.)\n"
NOT_ENGLISH_NOW = ("(They aren't speaking English now: reply in the language they are speaking, "
                   "also in say_if_ok and closing_line.)\n")


def _speaks_english(words: str, names: frozenset[str]) -> bool:
    """A sentence in English: at least 3 words that say something, more than 65% of them English.
    Product names, units and numbers aren't counted. Listening can write a name in Hindi letters
    ("lots of \u0928\u093f\u0939\u093e\u0930 left"), which then counts as one word that isn't English."""
    tokens = [t for t in re.findall(r"[a-z']+|[\u0900-\u0dff]+", words.lower()) if t not in names and t not in _UNITS]
    meaningful = [t for t in tokens if t not in _BOTH and t not in _FILLERS]
    english = sum(t.isascii() and t not in _HINDI for t in meaningful)
    return len(meaningful) >= 3 and english / len(meaningful) > 0.65


def _left_english(words: str, names: frozenset[str]) -> bool:
    """A whole sentence in another language: at least 3 words that say something, 2 or more of
    them Hindi or in another script, and more of those than English words. "haan ji" or
    "ok send it bhai" isn't enough."""
    tokens = [t for t in re.findall(r"[a-z']+|[\u0900-\u0dff]+", words.lower()) if t not in names and t not in _UNITS]
    meaningful = [t for t in tokens if t not in _BOTH and t not in _FILLERS]
    other = sum(t in _HINDI or not t.isascii() for t in meaningful)
    return len(meaningful) >= 3 and other >= 2 and other > sum(t in _ENGLISH for t in meaningful)


def _product_words(data: Data) -> frozenset[str]:
    return frozenset(word for p in data.products.values() for word in re.findall(r"[a-z']+", f"{p.brand} {p.name}".lower()))


# Rupee amounts in a reply: "₹4,416", "4416 रुपये", "Total 4416", in any of our languages.
_NUMBER = r"(\d[\d,]*(?:\.\d+)?)"
_RUPEES = (r"(?:₹|(?<![a-z])(?:rs\.?|inr|rupees?|rupaye|rupaiye|rupiya)(?![a-z])|रुपये|रुपए|रुपया|रुपयों|रूपये|"
           r"রুপি|টাকা|টকা|ଟଙ୍କା|ரூபாய்|ரூ|రూపాయలు|రూపాయి|రూ|ರೂಪಾಯಿ|ರೂ|രൂപ|રૂપિયા|રૂ)")
_TOTAL = r"(?:(?<![a-z])total(?![a-z])|टोटल|कुल|एकूण|કુલ|মোট|ମୋଟ|மொத்தம்|మొత్తం|ಒಟ್ಟು|ആകെ)"
_AMOUNTS = [
    re.compile(_RUPEES + r"\s*" + _NUMBER, re.IGNORECASE),
    re.compile(_NUMBER + r"\s*" + _RUPEES, re.IGNORECASE),
    re.compile(_TOTAL + r"[^\d.?!।]{0,25}?" + _NUMBER, re.IGNORECASE),
]


@dataclass(frozen=True)
class ToolUse:
    name: str
    arguments: dict
    answer: dict


def _ready_reply(requests) -> str:
    """The reply the AI wrote in advance, if it only added items and gave one."""
    if not all(request.name in ("set_item", "same_as_last_time") for request in requests):
        return ""
    return str(requests[-1].arguments.get("say_if_ok") or "").strip()


def _wrong_amounts(text: str, known: set[int]) -> list[str]:
    """Amounts in the text that are not the order's total, an item's value or a price."""
    wrong = []
    for pattern in _AMOUNTS:
        for match in pattern.finditer(text):
            digits = match.group(1).rstrip(",")
            amount = float(digits.replace(",", ""))
            if pattern is _AMOUNTS[2] and amount < 100:
                continue  # "total 3 products"
            if round(amount) not in known and digits not in wrong:
                wrong.append(digits)
    return wrong


def _without(text: str, wrong: list[str]) -> str:
    """The text without the sentences that say a wrong amount."""
    sentences = re.split(r"(?<=[.?!।])\s+", text)
    kept = [s for s in sentences if not any(re.search(rf"(?<![\d,]){re.escape(w)}(?![\d,])", s) for w in wrong)]
    return " ".join(kept) if kept else text


def _add(said: str, more: str) -> str:
    """`more` after `said`, without any sentence that has already been said."""
    sentences = [s for s in re.split(r"(?<=[.?!।])\s+", more.strip()) if s]
    known = set(re.split(r"(?<=[.?!।])\s+", said))
    fresh = []
    for sentence in sentences:  # DeepSeek can write its reply alongside a tool and again after it
        if sentence not in known:
            fresh.append(sentence)
            known.add(sentence)
    return " ".join([said, *fresh]).strip()


def _no_question(text: str) -> str:
    """As it hangs up, a question would get no answer: DeepSeek once offered a new product there."""
    return " ".join(s for s in re.split(r"(?<=[.?!।])\s+", text.strip()) if s and not s.endswith("?"))


def _names(product, text: str) -> bool:
    """The text names the product: "Jasmine" for Parachute Advansed Jasmine, as said in English letters."""
    brand = set(product.brand.lower().split())
    words = [w for w in product.name.lower().split() if w not in brand] or product.name.lower().split()
    return any(re.search(rf"\b{re.escape(w)}\b", text, re.IGNORECASE) for w in words)


class CallEnded(Exception):
    """He hung up while the AI was still working on its reply."""


@dataclass
class Reply:
    text: str = ""
    closing: str = ""  # said last, just before hanging up; empty if the call goes on
    tools: list[ToolUse] = field(default_factory=list)


class Conversation:
    def __init__(
        self,
        data: Data,
        retailer_id: str,
        call_id: str,
        today: date = settings.TODAY,
        ai=None,
        store: Store | None = None,
        on_tool: Callable[[ToolUse], None] | None = None,
        voice: bool = False,
        model: str = DEFAULT,
    ):
        """Without a `store`, nothing is remembered after the call. `on_tool` hears about each
        tool as soon as it has run, so that a screen can follow the order live. `model` is a name
        from ai.MODELS, and `ai` an AI that is already connected, such as the practice AI."""
        self.call = LiveCall(data, retailer_id, call_id, today, store)
        self._ai = ai or connect(model, instructions.for_shop(data, retailer_id, today, voice), DECLARATIONS)
        self._toolbox = Toolbox(self.call)
        self._history: list[dict] = []
        self._reply = Reply()
        self._store = store
        self._on_tool = on_tool
        self._answered = False
        self._ended = False
        self._amount_notes = 0  # in this turn
        self._words = ""  # his last words
        self._fed_up_noted = False
        self._new_product = None  # the one we offer this call, until the AI says its name
        self._names = _product_words(data)
        self._in_english = False  # since we told the AI they speak English
        if store:
            planned = plan(data, retailer_id, today=today)
            store.start_call(call_id, retailer_id, today, planned.to_save())
            self._new_product = planned.new_product and planned.new_product.product

    def start(self) -> Reply:
        """The AI's greeting."""
        return self._send(PICKED_UP)

    def say(self, words: str, heard: int | None = None, also_said: str = "") -> Reply:
        """The AI's reply to the shopkeeper.

        If he interrupted, `heard` is how many characters of the last reply had been said for
        certain. `also_said` is what the page said by itself to fill a silence.
        If this raises AIUnavailable, nothing is lost: use `try_again`, or `say` something else.
        """
        if self._store and not self._answered:
            self._store.answered(self.call.call_id)
        self._answered = True
        self._save_line("ai", also_said)
        self._save_line("shopkeeper", words)
        missed = "" if heard is None else self._reply.text[max(0, heard) :].strip()
        asked = self._reply.text if heard is None else self._reply.text[: max(0, heard)]
        notes = ""
        if missed:
            logs.call_event(self.call.call_id, "interrupted", missed_characters=len(missed))
            notes += f'(They interrupted you. They may not have heard this: "{missed}")\n'
        if also_said:
            notes += f'(They were quiet, so you also said: "{also_said}")\n'
        if _speaks_english(words, self._names):
            notes += ENGLISH_NOW
            self._in_english = True
        elif self._in_english and _left_english(words, self._names):
            notes += NOT_ENGLISH_NOW
            self._in_english = False
        return self._send(words, missed, also_said, notes, f"{asked} {also_said}".strip())

    def _send(self, words: str, missed: str = "", also_said: str = "", notes: str = "", asked: str = "") -> Reply:
        self._toolbox.shopkeeper_spoke(words, missed, also_said, asked)
        self._amount_notes = 0
        self._words = words
        self._history.append(said(notes + words))
        self._reply = Reply()
        return self.try_again()

    def _less_ji(self, text: str) -> str:
        """Keep "ji" in the greeting only."""
        return _JI.sub("", text) if self._answered else text

    def _checked(self, text: str) -> str | None:
        """The text, or None if it says an amount that isn't true, so the AI must try again.

        Sarvam's AI once read the order from memory and gave a made-up total."""
        wrong = _wrong_amounts(text, self.call.known_amounts())
        if not wrong:
            return text
        total = round(self.call.total_inr())
        logs.call_event(self.call.call_id, "wrong_amount", said=wrong, total_inr=total)
        if self._amount_notes >= MOST_AMOUNT_NOTES:
            return _without(text, wrong)
        self._amount_notes += 1
        order = f"the order total is ₹{total}" if total else "the order is empty"
        self._history.append(said(
            f"(From our system, not from them. They have not heard your last reply: it said ₹{', ₹'.join(wrong)}, "
            f"but {order}. Never say an amount from memory: to read the order, use read_order and say "
            f"its items and total. Give your reply again.)"
        ))
        return None

    def hang_up(self) -> None:
        """End the call. If the AI is still working, it can't change the order any more."""
        if self._store and not self._ended:
            self._store.end_call(self.call.call_id)
        self._ended = True
        if self._new_product and self._store:  # he may have said "bas" first, so it wasn't offered
            self._store.forget_suggestion(self.call.call_id, self._new_product.sku)
            self._new_product = None

    def _save_line(self, speaker: str, words: str) -> None:
        """For the history. A problem saving it must not stop the call."""
        if not (self._store and words.strip()):
            return
        try:
            self._store.save_line(self.call.call_id, speaker, words.strip())
        except DATABASE_ERRORS:
            logs.call_problem(self.call.call_id, "line_not_saved")

    def _heard_about(self, text: str) -> None:
        """Once the AI has said the new product's name, it counts as offered."""
        if self._new_product and _names(self._new_product, text):
            self._new_product = None

    def try_again(self) -> Reply:
        """Ask for the reply again after AIUnavailable. Tools that already ran don't run again."""
        reply = self._answer()
        self._save_line("ai", reply.text)
        self._save_line("ai", reply.closing)
        self._heard_about(f"{reply.text} {reply.closing}")
        self._note_if_fed_up(reply)
        return reply

    def _note_if_fed_up(self, reply: Reply) -> None:
        """In testing, the AI stopped selling when he said "kitna sawal puchta hai" but didn't note it."""
        if self._fed_up_noted or not _FED_UP.search(self._words):
            return
        self._fed_up_noted = True
        if not any(use.name == "note_reaction" and use.answer["status"] == "ok" for use in reply.tools):
            self.call.note_reaction("frustrated", self._words)
            logs.call_event(self.call.call_id, "reaction_noted_for_the_ai", mood="frustrated")

    def _answer(self) -> Reply:
        reply = self._reply
        for _ in range(MOST_ROUNDS):
            answer = self._ai.answer(self._history)
            if self._ended:
                raise CallEnded
            self._history += answer.steps
            if not answer.requests:
                text = self._checked(answer.text)
                if text is None:
                    continue
                reply.text = _add(reply.text, self._less_ji(text))
                return reply
            closing, all_ok = "", True
            for request in answer.requests:
                result = self._toolbox.run(request.name, request.arguments)
                use = ToolUse(request.name, request.arguments, result)
                reply.tools.append(use)
                if self._on_tool:
                    self._on_tool(use)
                self._history.append(tool_result(request, json.dumps(result, ensure_ascii=False)))
                all_ok = all_ok and result["status"] == "ok"
                if request.name == "end_call" and all_ok:
                    line = request.arguments["closing_line"].strip()
                    closing = self._less_ji(_without(line, _wrong_amounts(line, self.call.known_amounts())))
            ready = _ready_reply(answer.requests) if all_ok else ""
            if ready:
                ready = self._checked(ready)
                if ready is None:
                    continue
            # Its words along with tools are said only if they all went through, or they could say
            # "added" for something that wasn't. Otherwise it gets the results and replies again.
            if all_ok and not ready:
                text = _no_question(answer.text) if closing else self._checked(answer.text)
                if text is None:
                    continue
                if closing:  # it can't check amounts again once the call is over
                    text = _without(text, _wrong_amounts(text, self.call.known_amounts()))
                reply.text = _add(reply.text, self._less_ji(text))
            if ready:
                # It wrote its reply in advance, and everything went through, so we save a request.
                text = self._less_ji(ready)
                self._history.append({"type": "model_output", "content": [{"type": "text", "text": text}]})
                reply.text = _add(reply.text, text)
                return reply
            if closing and all_ok:  # the goodbye has been said, so the AI needn't speak again
                reply.closing = closing
                return reply
        logs.call_event(self.call.call_id, "ai_stuck", rounds=MOST_ROUNDS)
        raise AIUnavailable("The AI kept using tools without replying")
