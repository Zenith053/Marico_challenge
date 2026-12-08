"""The AI and the keyboard are scripted here, so nothing is sent to Gemini."""

import pytest

from agent import chat
from agent.conversation import Conversation
from agent.gemini import AIUnavailable, Answer, ToolRequest
from sales_brain.data import load


@pytest.fixture(scope="module")
def data():
    return load()


@pytest.fixture(autouse=True)
def no_gemini(monkeypatch):
    def refuse(*_, **__):
        raise AssertionError("A test tried to reach Gemini")

    monkeypatch.setattr("agent.gemini.genai.Client", refuse)


def speaks(text):
    return Answer(text, [], [])


def uses(name, **arguments):
    return Answer("", [ToolRequest("1", name, arguments)], [])


def run(data, answers, typed):
    """Run a chat and return everything shown. A typed exception is raised instead."""
    answers, typed, shown = list(answers), list(typed), []

    class AI:
        def answer(self, history):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    def ask(prompt):
        words = typed.pop(0)
        shown.append(f"{prompt}{words}")
        if isinstance(words, BaseException):
            raise words
        return words

    chat.chat(Conversation(data, "R003", "test-call", ai=AI()), ask=ask, show=shown.append)
    assert not answers and not typed
    return "\n".join(shown)


def test_a_full_order(data):
    screen = run(
        data,
        [
            speaks("Namaste ji"),
            uses("set_item", sku="P001", quantity=10, unit="piece"), uses("read_order"), speaks("Confirm kar doon?"),
            uses("confirm_order", their_answer="clear_yes"), speaks("Shukriya"),
        ],
        ["Parachute 500 ml 10, bas", "", "haan", "/end"],
    )
    assert "Calling Friends Provisions, Delhi. Language: Hindi." in screen
    assert (
        "[set_item: sku P001, quantity 10, unit piece] -> "
        "ok | Parachute Coconut Oil | 500 ml | 10 in the order | total ₹1,760"
    ) in screen
    assert "[read_order] -> ok | total ₹1,760" in screen
    assert '"confirmation_status": "confirmed"' in screen and '"total_inr": 1760' in screen
    assert "No notes" in screen


def test_a_callback_shows_the_note_and_no_order(data):
    screen = run(
        data,
        [
            speaks("Namaste ji"),
            uses("note_outcome", kind="callback", details="Busy", callback_day="2026-11-20", callback_time="17:00"), speaks("Theek hai"),
        ],
        ["busy hoon, 5 baje ke baad", "/end"],
    )
    assert "No order was confirmed." in screen
    assert '"callback_time": "17:00"' in screen


def test_the_chat_ends_when_the_ai_hangs_up(data):
    screen = run(data, [speaks("Namaste ji"), uses("end_call", closing_line="Phone rakhta hoon ji.")], ["nahi chahiye"])
    assert "AI:  Phone rakhta hoon ji." in screen and "Call ended" in screen


def test_he_can_try_again_when_the_ai_is_unavailable(data):
    screen = run(data, [AIUnavailable("Gemini didn't answer"), speaks("Namaste ji")], ["", "/end"])
    assert "Gemini didn't answer." in screen and "AI:  Namaste ji" in screen


def test_he_can_hang_up_when_the_ai_is_unavailable(data):
    assert "Call ended" in run(data, [AIUnavailable("Limit used up")], ["/end"])


@pytest.mark.parametrize("stop", [KeyboardInterrupt(), EOFError()])
def test_closing_the_chat_still_shows_the_result(data, stop):
    assert "No order was confirmed." in run(data, [speaks("Namaste ji")], [stop])


def test_command_line_problems(capsys, monkeypatch):
    assert chat.main([]) == 2
    assert chat.main(["R999"]) == 1
    assert chat.main(["R001"]) == 1
    assert "asked not to be called" in capsys.readouterr().err
    monkeypatch.setattr("agent.gemini.read_key", lambda: (_ for _ in ()).throw(AIUnavailable("There is no Gemini key")))
    assert chat.main(["R003"]) == 1
    assert "no Gemini key" in capsys.readouterr().err
