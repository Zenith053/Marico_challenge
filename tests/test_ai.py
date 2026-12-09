"""Choosing an AI, and the connection to "chat completions" services such as Sarvam. Nothing is sent
anywhere: the service is a fake that answers from a script."""

import io
import json
import urllib.error

import pytest

from agent import ai
from agent.ai import MODELS, AIUnavailable, ToolRequest, connect, said, tool_result
from agent.chat_completions import WAITS_SECONDS, ChatCompletions, to_messages
from agent.conversation import Conversation
from agent.gemini import Gemini
from agent.tools import DECLARATIONS
from sales_brain.data import load


@pytest.fixture(scope="module")
def data():
    return load()


@pytest.fixture(autouse=True)
def fake_keys(monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "sarvam-key")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")


def reply(text=None, *calls, finish="stop"):
    """What a chat completions service sends back."""
    message = {"role": "assistant", "content": text}
    if calls:
        message["tool_calls"] = [
            {"id": f"call-{name}", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
            for name, arguments in calls
        ]
        finish = "tool_calls"
    return {"choices": [{"finish_reason": finish, "message": message}]}


def http_error(code, retry_after=""):
    headers = {"retry-after": retry_after} if retry_after else {}
    return urllib.error.HTTPError("https://example", code, "problem", headers, io.BytesIO(b"details"))


def service(*answers, name="sarvam"):
    """A connection whose service answers from the script, plus what it was sent and the waits."""
    answers, sent, waits = list(answers), [], []

    def send(url, headers, body, timeout):
        sent.append({"url": url, "headers": headers, "body": json.loads(json.dumps(body))})
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    kind, details = MODELS[name]
    return ChatCompletions("rules", DECLARATIONS, name=name, send=send, sleep=waits.append, **details), sent, waits


def test_every_ai_can_be_chosen_by_name():
    assert isinstance(connect("gemini", "rules", DECLARATIONS), Gemini)
    for name in ("sarvam", "deepseek"):
        assert isinstance(connect(name, "rules", DECLARATIONS), ChatCompletions)
    with pytest.raises(AIUnavailable, match="no AI called gpt"):
        connect("gpt", "rules", DECLARATIONS)


def test_a_missing_key_is_said_plainly(monkeypatch, tmp_path):
    monkeypatch.delenv("SARVAM_API_KEY")
    monkeypatch.setattr(ai.settings, "PROJECT_DIR", tmp_path)
    with pytest.raises(AIUnavailable, match="no Sarvam key"):
        connect("sarvam", "rules", DECLARATIONS)


def test_the_request_has_our_rules_tools_and_options():
    bot, sent, _ = service(reply("Namaste"))
    assert bot.answer([said("hello")]).text == "Namaste"
    request = sent[0]
    assert request["url"] == ai.SARVAM
    assert request["headers"] == {"Authorization": "Bearer sarvam-key"}
    body = request["body"]
    assert body["model"] == "sarvam-105b-conversations" and body["temperature"] == 0.3
    assert body["messages"] == [{"role": "system", "content": "rules"}, {"role": "user", "content": "hello"}]
    assert [tool["function"]["name"] for tool in body["tools"]] == [tool["name"] for tool in DECLARATIONS]
    assert body["tools"][0]["function"]["parameters"] == DECLARATIONS[0]["parameters"]


def test_our_history_becomes_chat_messages():
    ask = ToolRequest("c1", "set_item", {"sku": "P001", "quantity": 10, "unit": "piece"})
    history = [
        said("Parachute 10 bhej do"),
        {"type": "thought", "signature": "only Gemini understands this"},
        {"type": "model_output", "content": [{"type": "text", "text": "Ek second."}]},
        {"type": "function_call", "id": "c1", "name": "set_item", "arguments": ask.arguments},
        tool_result(ask, '{"status": "ok"}'),
    ]
    assert to_messages(history) == [
        {"role": "user", "content": "Parachute 10 bhej do"},
        {"role": "assistant", "content": "Ek second.", "tool_calls": [{
            "id": "c1", "type": "function",
            "function": {"name": "set_item", "arguments": '{"sku": "P001", "quantity": 10, "unit": "piece"}'},
        }]},
        {"role": "tool", "tool_call_id": "c1", "content": '{"status": "ok"}'},
    ]


def test_tool_requests_and_words_come_back_in_our_format():
    bot, _, _ = service(reply("Likh raha hoon", ("set_item", {"sku": "P008", "quantity": 10, "unit": "piece"})))
    answer = bot.answer([said("Saffola Active das")])
    assert answer.text == "Likh raha hoon"
    assert answer.requests == [ToolRequest("call-set_item", "set_item", {"sku": "P008", "quantity": 10, "unit": "piece"})]
    assert to_messages(answer.steps)[0]["tool_calls"][0]["id"] == "call-set_item"  # goes back unchanged


def test_broken_tool_arguments_reach_our_checks_as_empty():
    broken = reply(None, ("read_order", {}))
    broken["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = "{not json"
    bot, _, _ = service(broken)
    assert bot.answer([said("bas")]).requests == [ToolRequest("call-read_order", "read_order", {})]


@pytest.mark.parametrize("problem", [http_error(503), http_error(429), TimeoutError()])
def test_it_tries_again_after_a_temporary_problem(problem):
    bot, sent, waits = service(problem, reply("Namaste"))
    assert bot.answer([said("hello")]).text == "Namaste"
    assert len(sent) == 2 and waits == [WAITS_SECONDS[0]]


@pytest.mark.parametrize("empty", [reply("cut off", finish="length"), reply(None)])
def test_an_empty_answer_is_tried_again_at_once(empty):
    bot, sent, waits = service(empty, reply("Namaste"), name="deepseek")
    assert bot.answer([said("hello")]).text == "Namaste"
    assert len(sent) == 2 and waits == []
    assert {request["body"]["model"] for request in sent} == {MODELS["deepseek"][1]["model"]}


def test_after_two_empty_answers_the_backup_model_answers_the_turn():
    empty = reply(None, finish="length")
    bot, sent, waits = service(empty, empty, reply("Namaste"), reply("Achha"), name="deepseek")
    assert bot.answer([said("hello")]).text == "Namaste"
    first, backup = MODELS["deepseek"][1]["model"], MODELS["deepseek"][1]["backup"]
    assert [request["body"]["model"] for request in sent] == [first, first, backup] and waits == []
    bot.answer([said("hello")])
    assert sent[-1]["body"]["model"] == first  # the next turn starts with DeepSeek again


def test_without_a_backup_it_keeps_its_own_model():
    empty = reply(None)
    bot, sent, _ = service(empty, empty, reply("Namaste"), name="sarvam")
    bot.answer([said("hello")])
    assert {request["body"]["model"] for request in sent} == {MODELS["sarvam"][1]["model"]}


def test_only_empty_answers_end_quickly():
    bot, sent, waits = service(*[reply(None)] * (len(WAITS_SECONDS) + 1), name="deepseek")
    with pytest.raises(AIUnavailable, match="empty answer"):
        bot.answer([said("hello")])
    assert len(sent) == len(WAITS_SECONDS) + 1 and waits == []


def test_no_wait_after_the_last_try():
    bot, _, waits = service(reply(None), *[http_error(503)] * len(WAITS_SECONDS))
    with pytest.raises(AIUnavailable):
        bot.answer([said("hello")])
    assert waits == list(WAITS_SECONDS[:-1])


def test_it_gives_up_after_the_last_try():
    bot, sent, _ = service(*[http_error(503)] * (len(WAITS_SECONDS) + 1))
    with pytest.raises(AIUnavailable, match="Sarvam didn't answer \\(HTTP 503\\)"):
        bot.answer([said("hello")])
    assert len(sent) == len(WAITS_SECONDS) + 1


def test_a_refused_request_is_not_repeated():
    bot, sent, _ = service(http_error(401))
    with pytest.raises(AIUnavailable, match="HTTP 401"):
        bot.answer([said("hello")])
    assert len(sent) == 1


def test_it_waits_as_long_as_the_service_asks():
    bot, _, waits = service(http_error(429, retry_after="7"), reply("Namaste"))
    bot.answer([said("hello")])
    assert waits == [7]


def test_a_whole_call_works_the_same_with_another_ai(data):
    bot, sent, _ = service(
        reply("Namaste ji! Friends Provisions?"),
        reply(None, ("set_item", {"sku": "P001", "quantity": 10, "unit": "piece"})),
        reply("10 likh diye."),
        reply(None, ("read_order", {})),
        reply("Parachute 10, total 1760. Bhej doon?"),
        reply(None, ("confirm_order", {"their_answer": "clear_yes"}), ("end_call", {"closing_line": "Shukriya, namaste!"})),
    )
    talk = Conversation(data, "R003", "test-call", ai=bot)
    talk.start()
    assert talk.say("haan, Parachute 500 ml 10").tools[0].answer["status"] == "ok"
    assert talk.say("bas").tools[0].answer["total_inr"] == 1760
    assert talk.say("haan bhej do").closing == "Shukriya, namaste!"
    assert talk.call.confirmed_order["total_inr"] == 1760
    # The service saw our code's answers to its tool requests.
    messages = sent[2]["body"]["messages"]
    assert messages[-1]["role"] == "tool" and json.loads(messages[-1]["content"])["status"] == "ok"
    assert messages[-2]["tool_calls"][0]["function"]["name"] == "set_item"


def test_our_checks_still_stop_another_ai(data):
    """The AI can't place an order the shopkeeper hasn't said yes to, whichever AI it is."""
    bot, _, _ = service(
        reply(None, ("set_item", {"sku": "P001", "quantity": 10, "unit": "piece"}), ("read_order", {}),
              ("confirm_order", {"their_answer": "clear_yes"})),
        reply("Bhej doon?"),
    )
    talk = Conversation(data, "R003", "test-call", ai=bot)
    talk.say("Parachute 10")
    assert talk.call.confirmed_order is None


def test_leftovers_of_a_tool_request_are_never_said():
    words = "Livon Serum 100 ml भी 12 रख दूँ?</｜DSML｜ parameter>\n</｜DSML｜ invoke>\n</｜DSML｜ calls>"  # DeepSeek wrote this
    connection, _, _ = service(reply(words, ("set_item", {"sku": "P001", "quantity": 10, "unit": "piece"})), name="deepseek")
    answer = connection.answer([said("10 bhej do")])
    assert answer.text == "Livon Serum 100 ml भी 12 रख दूँ?"
    assert answer.steps[0]["content"][0]["text"] == answer.text and answer.requests[0].name == "set_item"


def test_leftovers_are_cut_from_a_ready_reply_too():
    ready = "Parachute 500 ml के 10 piece लग गए। Livon भी भेज दूँ?</｜DSML｜ parameter>\n</｜DSML｜ invoke>"
    connection, _, _ = service(reply(None, ("set_item", {"sku": "P001", "quantity": 10, "unit": "piece", "say_if_ok": ready})), name="deepseek")
    answer = connection.answer([said("10 bhej do")])
    assert answer.requests[0].arguments["say_if_ok"] == "Parachute 500 ml के 10 piece लग गए। Livon भी भेज दूँ?"
    assert answer.requests[0].arguments["quantity"] == 10
