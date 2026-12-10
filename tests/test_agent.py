"""The AI is replaced by a script here, so these tests are free and always give the same result."""

import json
from types import SimpleNamespace as Fake

import pytest

from agent import gemini
from agent.conversation import ENGLISH_NOW, MOST_ROUNDS, NOT_ENGLISH_NOW, Conversation
from agent.ai import AIUnavailable, Answer, ToolRequest, said
from agent.gemini import Gemini
from agent.tools import DECLARATIONS, Toolbox
from sales_brain.data import load
from sales_brain.live_call import LiveCall
from sales_brain.store import Store


@pytest.fixture(scope="module")
def data():
    return load()


@pytest.fixture
def call(data):
    return LiveCall(data, "R003", "test-call")


@pytest.fixture
def tools(call):
    toolbox = Toolbox(call)
    toolbox.shopkeeper_spoke("Parachute 10, Honey 4")  # set_item needs a number he said
    return toolbox


ADD_10 = {"sku": "P001", "quantity": 10, "unit": "piece"}
YES = {"their_answer": "clear_yes"}
BYE = {"closing_line": "Main phone rakhta hoon ji. Namaste!"}


# Tools

def test_every_declared_tool_exists_and_runs(call):
    said = "saaman kabhi nahi rehta"
    examples = {
        "set_item": ADD_10, "same_as_last_time": {"sku": "P001"}, "read_order": {}, "confirm_order": YES,
        "update_shelf": {"sku": "P001", "units_left": 2},
        "note_outcome": {"kind": "complaint", "details": "Came short"},
        "note_trial": {"sku": "P001", "result": "selling"}, "end_call": BYE,
        "note_reaction": {"mood": "frustrated", "their_words": said},
    }
    assert {tool["name"] for tool in DECLARATIONS} == set(examples)
    for name, arguments in examples.items():
        tools = Toolbox(call)
        tools.shopkeeper_spoke(said)
        answer = tools.run(name, arguments)
        assert answer["status"] not in ("bad_request", "failed"), name
        json.dumps(answer)


@pytest.mark.parametrize("before, words, units, saved", [
    ("", "हां मुझे एक बार देखना पड़ेगा मेरे पास कितने बच्चे हैं", 4, False),  # Gemini really did this
    ("", "500 ml wala dekhna padega", 4, False),
    ("", "4 बचे हैं", 4, True),
    ("", "चार होंगे", 4, True),
    ("", "10-12 honge", 11, True),
    ("chaar bache hain", "bada wala", 4, True),  # we asked which size
    ("", "khatam ho gaya", 0, True),
    ("", "பத்து இருக்கு", 10, True),  # Tamil
    ("", "ఇరవై ఐదు ఉన్నాయి", 25, True),  # Telugu, twenty five as two words
    ("", "ಹತ್ತು ಇದೆ", 10, True),  # Kannada
    ("", "പത്ത് ഉണ്ട്", 10, True),  # Malayalam
    ("", "দশটা আছে", 10, False),  # Bengali with an ending we don't know: not saved, so the AI asks
    ("", "দশ আছে", 10, True),
    ("", "ছয় আছে", 6, True),  # a letter that can be written two ways
    ("", "दहा आहेत", 10, True),  # Marathi
    ("", "દસ છે", 10, True),  # Gujarati
    ("", "ଦଶ ଅଛି", 10, True),  # Odia
    ("", "দহ আছে", 10, True),  # Assamese
])
def test_the_ai_cannot_make_up_what_is_left(tools, before, words, units, saved):
    tools.shopkeeper_spoke(before)
    tools.shopkeeper_spoke(words)
    assert (tools.run("update_shelf", {"sku": "P001", "units_left": units})["status"] != "no_number") == saved


@pytest.mark.parametrize("text, said", [
    ("अरे नहीं जी, 6 piece कर दिए हैं जी। पक्का कर दें जी?", "अरे नहीं, 6 piece कर दिए हैं। पक्का कर दें?"),
    ("जी, बताइए", "जी, बताइए"),
    ("Haan ji", "Haan"),
])
def test_ji_is_only_in_the_greeting(data, text, said):
    talk = Conversation(data, "R003", "test-call", ai=ScriptedAI(speaks("नमस्ते जी, मैं Marico से"), speaks(text)))
    assert talk.start().text == "नमस्ते जी, मैं Marico से"
    assert talk.say("haan").text == said


def test_the_ai_cannot_confirm_before_he_answers_the_read_back(tools, call):
    tools.run("set_item", ADD_10)
    tools.run("read_order", {})
    assert tools.run("confirm_order", YES)["status"] == "wait_for_yes"
    assert call.confirmed_order is None
    tools.shopkeeper_spoke("haan")
    assert tools.run("confirm_order", YES)["status"] == "ok"
    assert call.confirmed_order["total_inr"] == 1760


@pytest.mark.parametrize("words, answer, status", [
    ("no thanks", "clear_yes", "not_a_yes"),  # Gemini really did this
    ("nahi rehne do", "clear_yes", "not_a_yes"),
    ("नहीं", "clear_yes", "not_a_yes"),
    ("ruko zara", "clear_yes", "not_a_yes"),
    ("வேண்டாம், அப்புறம் பாக்கலாம்", "clear_yes", "not_a_yes"),
    ("না।", "clear_yes", "not_a_yes"),
    ("আমার নামে পাঠান, ঠিক আছে", "clear_yes", "ok"),  # "নামে" only begins like "না"
    ("நல்லது, அனுப்புங்க", "clear_yes", "ok"),
    ("vaddu", "no", "not_a_yes"),
    ("hmm", "unclear", "not_a_yes"),
    ("haan theek hai confirm", "clear_yes", "ok"),
    ("haan kar do na", "clear_yes", "ok"),
    ("yes, now place it", "clear_yes", "ok"),
    ("haan ji kar dijiye, naya maal bhejna", "clear_yes", "ok"),
])
def test_only_a_yes_places_the_order(tools, call, words, answer, status):
    tools.run("set_item", ADD_10)
    tools.run("read_order", {})
    tools.shopkeeper_spoke(words)
    assert tools.run("confirm_order", {"their_answer": answer})["status"] == status
    assert (call.confirmed_order is not None) == (status == "ok")


@pytest.mark.parametrize("missed, status", [
    ("Saffola Honey 4. Total 2,480 rupaye. Confirm kar doon?", "read_back_first"),
    ("Total 2,480 rupaye. Confirm kar doon?", "read_back_first"),
    ("Saffola Honey das piece. Confirm?", "read_back_first"),
    ("Confirm kar doon?", "ok"),  # he had heard the whole order
    ("", "ok"),
])
def test_a_yes_to_half_a_read_back_does_not_count(tools, call, missed, status):
    tools.run("set_item", ADD_10)
    tools.run("read_order", {})
    tools.shopkeeper_spoke("haan bhej do", missed)
    assert tools.run("confirm_order", YES)["status"] == status
    tools.shopkeeper_spoke("haan")
    if status != "ok":
        assert tools.run("confirm_order", YES)["status"] == status  # still not read in full
        tools.run("read_order", {})
        tools.shopkeeper_spoke("haan")
        assert tools.run("confirm_order", YES)["status"] == "ok"
    assert call.confirmed_order["total_inr"] == 1760


def test_a_yes_with_a_no_in_it_is_checked_only_once(tools, call):
    tools.run("set_item", ADD_10)
    tools.run("read_order", {})
    tools.shopkeeper_spoke("koi problem nahi, bhej do")
    for _ in range(2):  # the AI can't get past it by trying again
        assert tools.run("confirm_order", YES)["status"] == "not_a_yes"
    tools.shopkeeper_spoke("arre koi problem nahi, bhej do")
    assert tools.run("confirm_order", {"their_answer": "unclear"})["status"] == "not_a_yes"
    assert tools.run("confirm_order", YES)["status"] == "ok"


@pytest.mark.parametrize("missed", ["", "Saffola Honey 4. Confirm kar doon?"])
def test_he_hears_the_whole_order_after_a_correction(tools, missed):
    tools.run("set_item", ADD_10)
    tools.run("set_item", ADD_10 | {"sku": "P019", "quantity": 4})
    tools.run("read_order", {})
    tools.shopkeeper_spoke("nahi, Parachute 5 karo", missed)
    assert tools.run("set_item", ADD_10 | {"quantity": 5})["status"] == "ok"
    assert [i["units"] for i in tools.run("read_order", {})["items"]] == [5, 4]
    tools.shopkeeper_spoke("haan")
    assert tools.run("confirm_order", YES)["order"]["total_inr"] == 1600


@pytest.mark.parametrize("also_said, status", [
    ("Lagta hai aap busy hain, main phone rakh raha hoon.", "read_back_first"),  # his haan may be to this
    ("Toh ji, order confirm kar doon?", "ok"),
])
def test_a_yes_to_something_else_does_not_place_the_order(tools, also_said, status):
    tools.run("set_item", ADD_10)
    tools.run("read_order", {})
    tools.shopkeeper_spoke("haan", also_said=also_said)
    assert tools.run("confirm_order", YES)["status"] == status


@pytest.mark.parametrize("quote, status", [
    ("kabhi saaman rehta hi nahi hai", "ok"),
    ("Saaman rehta hi nahi!", "ok"),
    ("the shop is always out of stock", "not_their_words"),
    ("", "not_their_words"),
])
def test_only_his_own_words_are_remembered(tools, quote, status):
    tools.shopkeeper_spoke("Arre yaar, kabhi saaman rehta hi nahi hai.")
    tools.shopkeeper_spoke("chhodo")
    assert tools.run("note_reaction", {"mood": "frustrated", "their_words": quote})["status"] == status


def test_the_call_cannot_end_while_an_order_is_open(tools):
    assert tools.run("end_call", BYE)["status"] == "ok"
    assert tools.run("end_call", {"closing_line": " "})["status"] == "needs_closing_line"
    assert tools.run("end_call", {})["status"] == "bad_request"
    tools.run("set_item", ADD_10)
    assert tools.run("end_call", BYE)["status"] == "order_open"
    tools.run("note_outcome", {"kind": "market_news", "details": "Dabur has an offer"})
    assert tools.run("end_call", BYE)["status"] == "order_open"
    tools.run("note_outcome", {"kind": "not_interested", "details": "Changed his mind"})
    assert tools.run("end_call", BYE)["status"] == "ok"


@pytest.mark.parametrize("words, quantity, unit, boxes", [
    ("उसके 4 डब्बे भेज दो", 4, "piece", True),
    ("इसके भी 1 डब्बे भेज दो", 1, "piece", True),
    ("do peti Parachute bhej do", 2, "piece", True),
    ("char dabbe bhej do", 4, "pieces", True),
    ("10 box bhej do", 10, "box", True),
    ("ek box mein 6 aate hain, to 12 piece kar do", 12, "piece", False),
    ("10 piece bhej do", 10, "piece", False),
])
def test_boxes_are_never_taken_as_pieces(tools, words, quantity, unit, boxes):
    tools.shopkeeper_spoke(words)
    status = tools.run("set_item", ADD_10 | {"quantity": quantity, "unit": unit})["status"]
    assert (status == "ask_pieces") == boxes


def test_the_ai_cannot_approve_an_unusual_quantity_itself(tools):
    tools.shopkeeper_spoke("Parachute 100 bhej do")
    many = ADD_10 | {"quantity": 100}
    assert tools.run("set_item", many)["status"] == "check_quantity"
    assert tools.run("set_item", many)["status"] == "check_quantity"
    assert tools.run("read_order", {})["status"] == "empty"
    tools.shopkeeper_spoke("haan")
    assert tools.run("set_item", many)["status"] == "ok"


def test_he_can_correct_an_unusual_quantity_in_the_same_breath(tools):
    tools.shopkeeper_spoke("Parachute 100, nahi nahi 10")
    tools.run("set_item", ADD_10 | {"quantity": 100})
    assert tools.run("set_item", ADD_10)["status"] == "ok"


@pytest.mark.parametrize("name, arguments", [
    ("delete_everything", {}),
    ("_set_item", ADD_10),
    ("set_item", {"sku": "P001"}),
    ("set_item", None),
    ("set_item", ADD_10 | {"discount": 10}),
    ("set_item", ADD_10 | {"sku": ["P001"]}),
])
def test_bad_requests_change_nothing(tools, name, arguments):
    assert tools.run(name, arguments)["status"] == "bad_request"
    assert tools.run("read_order", {})["status"] == "empty"


def test_a_broken_tool_does_not_end_the_call(tools, call, monkeypatch):
    monkeypatch.setattr(call, "read_order", lambda: 1 / 0)
    assert tools.run("read_order", {})["status"] == "failed"


# Conversation

class ScriptedAI:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.seen = []

    def answer(self, history):
        self.seen.append(list(history))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def speaks(text):
    return Answer(text, [], [{"type": "model_output", "text": text}])


def uses(name, arguments=None, text=""):
    return Answer(text, [ToolRequest(f"id-{name}", name, arguments or {})], [{"type": "function_call", "name": name}])


def test_an_order_from_greeting_to_confirmation(data):
    ai = ScriptedAI(
        speaks("Namaste ji"),
        uses("set_item", ADD_10), uses("read_order"), speaks("10 Parachute, 1760. Confirm?"),
        uses("confirm_order", YES), speaks("Dhanyavaad"),
    )
    talk = Conversation(data, "R003", "test-call", ai=ai)
    assert talk.start().text == "Namaste ji"
    reply = talk.say("Parachute 500 ml 10 bhej do, bas")
    assert [t.name for t in reply.tools] == ["set_item", "read_order"]
    assert reply.tools[1].answer["total_inr"] == 1760
    assert talk.call.confirmed_order is None
    assert talk.say("haan").text == "Dhanyavaad"
    assert talk.call.confirmed_order["items"][0]["units"] == 10
    result = ai.seen[2][-1]
    assert result["type"] == "function_result" and result["call_id"] == "id-set_item"
    assert json.loads(result["result"][0]["text"])["status"] == "ok"


def test_every_ending_has_a_closing_line(data):
    ai = ScriptedAI(
        speaks("Namaste ji"),
        uses("end_call", BYE, "Shukriya ji."),  # no more requests to the AI after this
        uses("set_item", ADD_10), uses("end_call", BYE, "Shukriya ji."), speaks("Confirm kar doon?"),
    )
    talk = Conversation(data, "R003", "test-call", ai=ai)
    assert talk.start().closing == ""
    reply = talk.say("kuch nahi chahiye")
    assert (reply.text, reply.closing) == ("Shukriya.", "Main phone rakhta hoon. Namaste!")  # "ji" only in the greeting
    reply = talk.say("ruko, Parachute 10 bhej do")  # he can still carry on
    assert reply.closing == "" and reply.tools[-1].answer["status"] == "order_open"


def test_the_ai_is_told_what_he_may_not_have_heard(data):
    ai = ScriptedAI(speaks("10 likh diye. Saffola Honey bhi bhej doon?"), speaks("Ji"), speaks("Ji"), speaks("Ji"))
    talk = Conversation(data, "R003", "test-call", ai=ai)
    talk.start()
    talk.say("ruko, 12 kar do", heard=14)
    talk.say("haan", also_said="Hello ji?")
    talk.say("bas", heard=500)
    said = [history[-1]["content"][0]["text"] for history in ai.seen[1:]]
    assert said == [
        '(They interrupted you. They may not have heard this: "Saffola Honey bhi bhej doon?")\nruko, 12 kar do',
        '(They were quiet, so you also said: "Hello ji?")\nhaan',
        "bas",
    ]


@pytest.mark.parametrize("words, english", [
    ("Let me tell you what I need. 8 Parachute Jasmine, the 200 ml one.", True),
    ("No, that's it. What's the total?", True),
    ("Fine, go ahead and confirm it.", True),
    ("What is the price of Saffola Honey?", True),
    ("Yes, please place it.", True),
    ("Actually, can we continue in English? Also add 5 Saffola Honey please.", True),
    ("uh no no thanks. I think I still have quite some stock left.", True),
    ("No thanks. Actually, I still have lots of निहार left.", True),  # from the voice test
    ("same as last time bhej do", True),  # 4 of 5 words English
    ("ok thanks", False),
    ("yes yes ok", False),
    ("haan bolo, do minute hai", False),
    ("Parachute 500 ml ke 10 bhej do", False),
    ("Honey to bhej do, is baar 5", False),
    ("thank you bhai", False),
    ("yes yes bhej do", False),
    ("haan please, total kitna hua?", False),
    ("sahi hai, place kar do aur confirm bhi", False),
    ("हाँ please भेज दो", False),
    ("मुझे Saffola Honey चाहिए", False),
])
def test_he_is_told_to_be_answered_in_english_only_when_he_speaks_it(data, words, english):
    ai = ScriptedAI(speaks("Namaste"), speaks("Achha"))
    talk = Conversation(data, "R003", "test-call", ai=ai)
    talk.start()
    talk.say(words)
    assert ai.seen[1][-1]["content"][0]["text"] == (ENGLISH_NOW if english else "") + words


ENGLISH = "uh no no thanks. I think I still have quite some stock left."


@pytest.mark.parametrize("lines, notes", [
    # from the voice test: one English line, then Hindi again
    ([ENGLISH, "Set Wet Hair Gel के 4 डब्बे भेज दो।", "एक डब्बे में 12 आते हैं, तो 48 भेज दो।"],
     [ENGLISH_NOW, NOT_ENGLISH_NOW, ""]),
    ([ENGLISH, "haan theek hai, Parachute 10 bhej do"], [ENGLISH_NOW, NOT_ENGLISH_NOW]),
    ([ENGLISH, "No, that's it. What's the total?"], [ENGLISH_NOW, ENGLISH_NOW]),
    ([ENGLISH, "haan ji"], [ENGLISH_NOW, ""]),
    ([ENGLISH, "ok send it bhai"], [ENGLISH_NOW, ENGLISH_NOW]),  # 2 of 3 words English
    ([ENGLISH, "ok thanks", "हाँ ठीक है, भेज दो"], [ENGLISH_NOW, "", NOT_ENGLISH_NOW]),
    ([ENGLISH, "हाँ ठीक है, भेज दो", ENGLISH], [ENGLISH_NOW, NOT_ENGLISH_NOW, ENGLISH_NOW]),
    (["haan bolo, do minute hai", "Parachute 500 ml ke 10 bhej do"], ["", ""]),
])
def test_he_is_told_when_he_stops_speaking_english(data, lines, notes):
    ai = ScriptedAI(*[speaks("Achha")] * (len(lines) + 1))
    talk = Conversation(data, "R003", "test-call", ai=ai)
    talk.start()
    for words in lines:
        talk.say(words)
    assert [seen[-1]["content"][0]["text"] for seen in ai.seen[1:]] == [n + w for n, w in zip(notes, lines)]


def test_a_retry_keeps_what_was_done_and_does_not_repeat_it(data):
    ai = ScriptedAI(uses("set_item", ADD_10), AIUnavailable("busy"), speaks("Likh diya"))
    talk = Conversation(data, "R003", "test-call", ai=ai)
    with pytest.raises(AIUnavailable):
        talk.say("Parachute 10")
    reply = talk.try_again()
    assert reply.text == "Likh diya"
    assert [t.name for t in reply.tools] == ["set_item"]


def test_an_ai_that_never_speaks_is_stopped(data):
    ai = ScriptedAI(*[uses("read_order")] * (MOST_ROUNDS + 1))
    with pytest.raises(AIUnavailable, match="without replying"):
        Conversation(data, "R003", "test-call", ai=ai).start()


# Gemini

class Step(Fake):
    def model_dump(self, exclude_none):
        return dict(vars(self))


class Failure(Exception):
    def __init__(self, status_code=None, message=""):
        super().__init__(message)
        self.status_code = status_code


def result(*steps, status="completed"):
    return Fake(status=status, steps=list(steps) or None, errors=None)


HELLO = Step(type="model_output", content=[Fake(type="text", text="Namaste \n")])
THOUGHT = Step(type="thought", signature="abc")
ASK = Step(type="function_call", id="1", name="read_order", arguments={})


def connect(*results):
    """Gemini with scripted results, plus the requests it got and the waits it made."""
    results, requests, waits = list(results), [], []

    def create(**request):
        requests.append(request)
        answer = results.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    client = Fake(interactions=Fake(create=create))
    return Gemini("rules", DECLARATIONS, client=client, sleep=waits.append), requests, waits


def test_gemini_returns_words_and_keeps_every_step():
    ai, requests, _ = connect(result(THOUGHT, HELLO))
    answer = ai.answer([said("hi")])
    assert (answer.text, answer.requests) == ("Namaste", [])
    assert [s["type"] for s in answer.steps] == ["thought", "model_output"]
    assert requests[0]["store"] is False and requests[0]["system_instruction"] == "rules"


def test_gemini_returns_tool_requests():
    ai, _, _ = connect(result(ASK, status="requires_action"))
    assert ai.answer([]).requests == [ToolRequest("1", "read_order", {})]


@pytest.mark.parametrize("problem", [Failure(503), Failure(429), Failure(), result(status="failed"), result(THOUGHT)])
def test_gemini_tries_again_after_a_temporary_problem(problem):
    ai, _, waits = connect(problem, result(HELLO))
    assert ai.answer([]).text == "Namaste"
    assert waits == [1]


def test_gemini_gives_up_after_the_last_try():
    ai, requests, _ = connect(*[Failure(503)] * 10)
    with pytest.raises(AIUnavailable, match="503"):
        ai.answer([])
    assert len(requests) == len(gemini.WAITS_SECONDS) + 1


def test_gemini_does_not_repeat_a_refused_request():
    ai, requests, _ = connect(Failure(400), result(HELLO))
    with pytest.raises(AIUnavailable):
        ai.answer([])
    assert len(requests) == 1


def test_gemini_waits_as_long_as_it_is_told():
    ai, _, waits = connect(Failure(429, "limit: 15 requests per minute. Please retry in 17s"), result(HELLO))
    assert ai.answer([]).text == "Namaste"
    assert waits == [18]


def test_gemini_does_not_wait_when_the_daily_limit_is_used_up():
    ai, requests, waits = connect(Failure(429, "Rate limit exceeded (limit: 20 requests per day on Free Tier)"))
    with pytest.raises(AIUnavailable, match="free limit"):
        ai.answer([])
    assert len(requests) == 1 and waits == []


def test_the_key_comes_from_the_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(gemini.settings, "PROJECT_DIR", tmp_path)
    with pytest.raises(AIUnavailable, match="no Gemini key"):
        gemini.read_key()
    (tmp_path / ".env").write_text('OTHER=1\nGEMINI_API_KEY="abc"\n')
    assert gemini.read_key() == "abc"


# One request instead of two when an item is added

def adds(quantity, say_if_ok, sku="P001"):
    return uses("set_item", {"sku": sku, "quantity": quantity, "unit": "piece", "say_if_ok": say_if_ok})


def test_a_reply_written_in_advance_saves_a_request(data):
    ai = ScriptedAI(speaks("Namaste ji"), adds(10, "10 likh diye. Aur kuch?"))
    talk = Conversation(data, "R003", "test-call", ai=ai)
    talk.start()
    reply = talk.say("Parachute 500 ml 10 bhej do")
    assert reply.text == "10 likh diye. Aur kuch?" and len(ai.seen) == 2  # no third request
    assert talk.call.current_order()["total_inr"] == 1760
    assert talk._history[-1] == {"type": "model_output", "content": [{"type": "text", "text": "10 likh diye. Aur kuch?"}]}


def test_a_reply_written_in_advance_is_dropped_if_the_item_was_not_added(data):
    ai = ScriptedAI(speaks("Namaste ji"), adds(90, "90 likh diye."), speaks("90? Aam taur pe 9 lete hain."),
                    adds(90, "Theek hai, 90 likh diye."))
    talk = Conversation(data, "R003", "test-call", ai=ai)
    talk.start()
    reply = talk.say("Parachute 90 ml 90 bhej do")
    assert reply.text == "90? Aam taur pe 9 lete hain." and reply.tools[0].answer["status"] == "check_quantity"
    # The words it wrote in advance differ, but it is the same request, so he has confirmed it.
    assert talk.say("haan 90").text == "Theek hai, 90 likh diye."
    assert talk.call.current_order()["items"][0]["units"] == 90


def test_words_alongside_a_tool_that_failed_are_not_said(data):
    ai = ScriptedAI(speaks("Namaste ji"), uses("set_item", ADD_10 | {"quantity": 500}, "500 add kar diye"), speaks("500? Pakka?"))
    talk = Conversation(data, "R003", "test-call", ai=ai)
    talk.start()
    assert talk.say("Parachute 500").text == "500? Pakka?"


def test_a_reply_written_in_advance_waits_if_other_tools_ran(data):
    both = Answer("", [ToolRequest("a", "set_item", {**ADD_10, "say_if_ok": "10 likh diye."}),
                       ToolRequest("b", "read_order", {})], [])
    ai = ScriptedAI(speaks("Namaste ji"), both, speaks("Order: ..."))
    talk = Conversation(data, "R003", "test-call", ai=ai)
    talk.start()
    assert talk.say("Parachute 10, bas").text == "Order: ..."


# What it says must be true: numbers he agreed to, and amounts that are in the order

@pytest.mark.parametrize("words, asked, quantity, status", [
    ("यह बहुत बढ़िया चला था", "Nihar 500 ml के 6 piece भेज दूँ?", 6, "ask_how_many"),  # Sarvam's AI took this as yes
    ("haan bhej do", "Nihar 500 ml के 6 piece भेज दूँ?", 6, "ok"),
    ("हाँ, नौ पीस नहीं", "9 piece भेज दूँ?", 9, "ask_how_many"),
    ("haan", "Kitne piece bhejun?", 6, "ask_how_many"),  # a yes, but to no number
    ("haan", "6 piece bhej doon?", 8, "ask_how_many"),
    ("5 piece", "Kitne bhejun?", 5, "ok"),
    ("पाँच भेज दो", "", 5, "ok"),
    ("9 nahi, 5 karo", "9 bhej doon?", 9, "ask_how_many"),
    ("9 nahi, 5 karo", "9 bhej doon?", 5, "ok"),
    ("No, make the honey 2, not 4.", "Honey 4 pieces. Shall I place it?", 2, "ok"),  # DeepSeek's long call
    ("No, make the honey 2, not 4.", "Honey 4 pieces. Shall I place it?", 4, "ask_how_many"),
    ("4 नहीं, 5 कर दो", "", 4, "ask_how_many"),
    ("4 नहीं, 5 कर दो", "", 5, "ok"),
    ("rehne do", "", 0, "ok"),  # removing needs no number
])
def test_a_quantity_needs_his_number_or_his_yes_to_ours(call, words, asked, quantity, status):
    tools = Toolbox(call)
    tools.shopkeeper_spoke(words, asked=asked)
    if quantity == 0:
        call.set_item("P018", 6)
    assert tools.run("set_item", {"sku": "P018", "quantity": quantity, "unit": "piece"})["status"] == status


def test_a_yes_counts_only_for_a_number_he_heard(data):
    ai = ScriptedAI(speaks("Namaste"), speaks("Achha. Nihar 500 ml ke 6 piece bhej doon?"),
                    uses("set_item", {"sku": "P018", "quantity": 6, "unit": "piece"}), speaks("Kitne bhejun?"))
    talk = Conversation(data, "R003", "test-call", ai=ai)
    talk.start()
    talk.say("haan bolo")
    reply = talk.say("haan", heard=6)  # he cut in after "Achha."
    assert reply.tools[0].answer["status"] == "ask_how_many" and reply.text == "Kitne bhejun?"


def test_a_made_up_total_is_never_said(data):
    ai = ScriptedAI(speaks("Namaste"), uses("set_item", ADD_10), speaks("10 Parachute. Total 4608 रुपये। Place kar doon?"),
                    uses("read_order"), speaks("10 Parachute, ₹1,760. Place kar doon?"))
    talk = Conversation(data, "R003", "test-call", ai=ai)
    talk.start()
    reply = talk.say("Parachute 10 bhej do")
    assert reply.text == "10 Parachute, ₹1,760. Place kar doon?"
    note = ai.seen[3][-1]["content"][0]["text"]
    assert "₹4608" in note and "₹1760" in note and "read_order" in note


def test_prices_and_item_values_may_be_said(data):
    ai = ScriptedAI(speaks("Namaste"), adds(10, "10 likh diye, 1760 rupaye ke. Ek piece ₹176 ka hai. Aur kuch?"))
    talk = Conversation(data, "R003", "test-call", ai=ai)
    talk.start()
    assert talk.say("Parachute 10").text == "10 likh diye, 1760 rupaye ke. Ek piece ₹176 ka hai. Aur kuch?"


def test_a_ready_reply_with_a_wrong_total_is_asked_again(data):
    ai = ScriptedAI(speaks("Namaste"), adds(10, "10 likh diye. Total 2000 rupaye. Aur kuch?"), speaks("10 likh diye. Aur kuch?"))
    talk = Conversation(data, "R003", "test-call", ai=ai)
    talk.start()
    assert talk.say("Parachute 10").text == "10 likh diye. Aur kuch?"
    assert talk.call.current_order()["total_inr"] == 1760  # the item was added once


def test_a_total_still_wrong_after_two_notes_is_cut(data):
    wrong = "Order ho gaya. Total 999 rupaye. Aur kuch?"
    ai = ScriptedAI(speaks("Namaste"), speaks(wrong), speaks(wrong), speaks(wrong))
    talk = Conversation(data, "R003", "test-call", ai=ai)
    talk.start()
    assert talk.say("kitna hua?").text == "Order ho gaya. Aur kuch?"
    assert len(ai.seen) == 4


def test_a_sentence_is_never_said_twice(data):
    twice = "Nihar 500 ml के 4 piece लगा दिए। Honey चाहिए?"  # DeepSeek wrote it alongside the tool and again after
    ai = ScriptedAI(speaks("Namaste"), uses("set_item", {"sku": "P018", "quantity": 4, "unit": "piece"}, twice), speaks(twice))
    talk = Conversation(data, "R003", "test-call", ai=ai)
    talk.start()
    assert talk.say("Nihar 500 ml 4 bhej do").text == twice


def test_no_question_as_it_hangs_up(data):
    bye = Answer("Order लग गया। एक नई चीज़ है, 1 piece रख लें?", [ToolRequest("e", "end_call", BYE)], [])
    talk = Conversation(data, "R003", "test-call", ai=ScriptedAI(speaks("Namaste"), bye))
    talk.start()
    reply = talk.say("bas itna hi")
    assert reply.text == "Order लग गया।" and reply.closing


@pytest.mark.parametrize("words, units_left, status", [
    ("500 ग्राम भी काफी बचा है", 0, "no_number"),  # DeepSeek saved this as 0
    ("khatam ho gaya", 0, "ok"),
    ("नहीं बचा एक भी", 0, "ok"),
    ("zero hai", 0, "ok"),
    ("abhi 0 hai", 0, "ok"),
])
def test_a_shelf_is_empty_only_if_he_says_so(tools, words, units_left, status):
    tools.shopkeeper_spoke(words)
    result = tools.run("update_shelf", {"sku": "P001", "units_left": units_left})
    assert (result["status"] == "no_number") == (status == "no_number")


def test_a_new_product_never_offered_is_not_counted_as_turned_down(data, tmp_path):
    store = Store(data, tmp_path / "calls.db")
    talk = Conversation(data, "R003", "call-1", ai=ScriptedAI(speaks("Namaste"), speaks("Theek hai, order padh deta hoon.")), store=store)
    talk.start()
    talk.say("bas itna hi")  # he was done before the AI got to Livon Serum 50 ml
    talk.hang_up()
    assert "P013" not in [row["sku"] for row in store._db.execute("SELECT sku FROM suggestions WHERE call_id = 'call-1'")]
    store.close()


def test_a_new_product_it_offered_stays_in_the_plan(data, tmp_path):
    store = Store(data, tmp_path / "calls.db")
    talk = Conversation(data, "R003", "call-1", ai=ScriptedAI(speaks("Namaste"), speaks("Livon Serum 50 ml naya aaya hai, 5 rakh loon?")), store=store)
    talk.start()
    talk.say("haan bolo")
    talk.hang_up()
    assert "P013" in [row["sku"] for row in store._db.execute("SELECT sku FROM suggestions WHERE call_id = 'call-1'")]
    store.close()


@pytest.mark.parametrize("words, noted", [
    ("arre yaar kitna sawal puchta hai, bas karo", True),
    ("अरे यार कितना सवाल पूछता है", True),
    ("dimaag mat khao bhai", True),
    ("Parachute 10 bhej do", False),
    ("bas itna hi", False),  # done, not fed up
])
def test_being_fed_up_is_remembered_even_if_the_ai_forgets(data, tmp_path, words, noted):
    store = Store(data, tmp_path / "calls.db")
    talk = Conversation(data, "R003", "call-1", ai=ScriptedAI(speaks("Namaste"), speaks("Sorry. Order padh deta hoon.")), store=store)
    talk.start()
    talk.say(words)
    saved = [tuple(row) for row in store._db.execute("SELECT mood, words FROM reactions WHERE call_id = 'call-1'")]
    assert saved == ([("frustrated", words)] if noted else [])
    store.close()


def test_a_reaction_the_ai_noted_is_not_noted_twice(data, tmp_path):
    store = Store(data, tmp_path / "calls.db")
    words = "arre yaar kitna sawal puchta hai"
    ai = ScriptedAI(speaks("Namaste"), uses("note_reaction", {"mood": "frustrated", "their_words": words}), speaks("Sorry."))
    talk = Conversation(data, "R003", "call-1", ai=ai, store=store)
    talk.start()
    talk.say(words)
    assert store._db.execute("SELECT count(*) FROM reactions WHERE call_id = 'call-1'").fetchone()[0] == 1
    store.close()
