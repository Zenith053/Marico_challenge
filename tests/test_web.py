"""The call page with the practice AI. Nothing is sent to Gemini."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agent import ai, web
from agent.practice import to_english_letters
from sales_brain import settings
from sales_brain.data import load
from sales_brain.store import Store

ORIGIN = {"origin": "http://testserver"}


@pytest.fixture(scope="module")
def workbook():
    return load()


@pytest.fixture(autouse=True)
def no_gemini(monkeypatch):
    def refuse(*_, **__):
        raise AssertionError("A test tried to reach Gemini")

    monkeypatch.setattr("agent.gemini.genai.Client", refuse)


@pytest.fixture
def page(workbook):
    with TestClient(web.create_app(workbook)) as client:
        yield client


class Phone:
    def __init__(self, socket):
        self.socket = socket
        self.tools = []

    def hear(self):
        """Wait for the AI to speak, collecting the tools it used on the way."""
        self.tools = []
        self.closing = ""
        while (news := self.socket.receive_json())["type"] != "ai":
            if news["type"] == "tool":
                self.tools.append(news)
            else:
                assert news["type"] == "started", news
        self.closing = news["closing"]
        return news["text"]

    def say(self, text, **details):
        self.socket.send_json({"type": "say", "text": text, **details})
        return self.hear()

    def hang_up(self):
        self.socket.send_json({"type": "hang_up"})
        while (news := self.socket.receive_json())["type"] != "ended":
            pass
        return news


def dial(page, shop="R003"):
    return page.websocket_connect(f"/api/call/{shop}", headers=ORIGIN)


def row(page, shop):
    return next((r for r in page.get("/api/shops").json()["today"] if r["id"] == shop), None)


def test_the_page_opens_with_todays_calls(page):
    assert "Today's calls" in page.get("/").text
    shops = page.get("/api/shops").json()
    assert shops["ai"] == "practice" and shops["day"] == "20 Nov 2026"
    assert len(shops["today"]) == settings.CALLS_PER_DAY
    assert {r["state"] for r in shops["today"]} == {"waiting"}
    assert len(shops["all"]) == 97 and "R001" not in [s["id"] for s in shops["all"]]


def test_the_order_updates_live_until_it_is_confirmed(page, workbook):
    with dial(page) as socket:
        phone = Phone(socket)
        assert "Friends Provisions" in phone.hear()
        assert row(page, "R003")["state"] == "calling"
        phone.say("haan bolo")
        phone.say("Parachute 500 ml 10 aur Saffola Honey 4")
        assert [t["order"]["total_inr"] for t in phone.tools] == [1760, 2480]
        assert phone.tools[-1]["order"]["status"] == "taking"
        assert phone.tools[-1]["added"] == {"product": "Saffola Honey", "units": 4}  # for the waiting lines
        phone.say("Saffola Honey 6")
        assert phone.tools[-1]["order"]["total_inr"] == 2840
        assert "2,840" in phone.say("bas")
        assert phone.closing == ""
        assert [t["added"] for t in phone.tools] == [None]
        phone.say("haan")
        assert phone.tools[-1]["order"]["status"] == "confirmed"
        assert "phone rakhta hoon" in phone.closing
        ended = phone.hang_up()
    assert ended["order"]["total_inr"] == 2840
    assert row(page, "R003") | {"note": ""} == row(page, "R003") | {"state": "ordered", "note": ""}
    assert row(page, "R003")["note"] == "Ordered ₹2,840"
    assert Store(workbook).stock("D001", "P001") == 124


def test_a_voice_call_in_hindi_script(page):
    with page.websocket_connect("/api/call/R003?voice=1", headers=ORIGIN) as socket:
        phone = Phone(socket)
        assert phone.hear().startswith("नमस्ते जी, मैं Marico से")
        phone.say("हाँ बोलो")
        assert "के 10 piece लिख दिए" in phone.say("पैराशूट 500 एमएल दस भेज दो और सफ़ोला हनी चार पीस")
        assert phone.tools[-1]["order"]["total_inr"] == 2480
        phone.say("बस")
        phone.say("नहीं")
        assert phone.tools == []
        phone.say("बस")
        phone.say("हां ठीक है")
        assert phone.hang_up()["order"]["total_inr"] == 2480


def test_a_product_he_talked_over_is_suggested_again(page):
    with dial(page) as socket:
        phone = Phone(socket)
        phone.hear()
        first = phone.say("haan bolo")
        assert "khatam hone wala hoga" in first
        assert phone.say("haan bolo", heard=0) == first and phone.tools == []
        assert first in phone.say("Saffola Honey 4", heard=0)
        assert first not in phone.say("Saffola Honey 6")


def test_a_read_back_he_talked_over_is_read_again(page):
    with dial(page) as socket:
        phone = Phone(socket)
        phone.hear()
        phone.say("Parachute 500 ml 10")
        read = phone.say("bas")
        assert phone.say("haan bhej do", heard=0) == read
        assert phone.tools[-1]["order"]["status"] == "taking"
        phone.say("haan bhej do", heard=read.index("Confirm"))
        assert phone.tools[-1]["order"]["status"] == "confirmed"


def test_after_a_correction_he_hears_the_whole_order_again(page):
    with dial(page) as socket:
        phone = Phone(socket)
        phone.hear()
        phone.say("Parachute 500 ml 10 aur Saffola Honey 4")
        assert "Saffola Honey" in phone.say("bas")
        again = phone.say("nahi, Parachute 500 ml 5")
        assert "Parachute Coconut Oil 500 ml ke 5 piece" in again and "Saffola Honey" in again and "1,600" in again
        phone.say("haan")
        assert phone.tools[-1]["order"]["status"] == "confirmed"


def test_the_next_call_starts_with_what_he_could_not_get(page, workbook):
    with dial(page) as socket:
        phone = Phone(socket)
        phone.hear()
        assert "stock mein nahi hai" in phone.say("Livon Serum 100 ml 6")
        assert phone.say("yahan kabhi saaman rehta hi nahi hai").startswith("Maaf kijiye")
        phone.hang_up()
    store = Store(workbook)
    store.set_stock("D001", "P012", 40)
    store.close()
    with dial(page) as socket:
        phone = Phone(socket)
        phone.hear()
        assert phone.say("haan bolo") == "Pichli baar Livon Serum 100 ml poora nahi mil paya tha, ab aa gaya hai. 6 bhej doon?"
        phone.say("haan")
        assert phone.tools[-1]["order"]["items"][0]["units"] == 6


def test_he_says_we_call_too_often(page, workbook):
    with page.websocket_connect("/api/call/R003?voice=1", headers=ORIGIN) as socket:
        phone = Phone(socket)
        phone.hear()
        assert "कम call करेंगे" in phone.say("रोज रोज फोन क्यों करते हो")
        phone.hang_up()
    store = Store(workbook)
    assert store.update(workbook).memory_of("R003").fewer_calls == 1
    store.close()


def test_after_three_unclear_answers_a_person_is_offered(page):
    with dial(page) as socket:
        phone = Phone(socket)
        phone.hear()
        phone.say("haan bolo")
        replies = [phone.say("sapna furniture") for _ in range(4)]
        assert "samajh nahi aaya" in replies[0] and "Sirf product ka naam" in replies[1]
        assert "insaan se call" in replies[2] and replies[3] == replies[2]
        assert "team se koi" in phone.say("haan") and phone.closing
        assert [note["kind"] for note in phone.hang_up()["notes"]] == ["human_request"]


@pytest.mark.parametrize("heard", ["5", -3, 10**9, None, True, [1]])
def test_odd_messages_do_not_end_the_call(page, heard):
    with dial(page) as socket:
        phone = Phone(socket)
        phone.hear()
        assert phone.say("haan bolo", heard=heard, also_said=None)


def test_hindi_script_to_english_letters():
    assert to_english_letters("भेज दो").split() == ["bhej", "do"]
    assert to_english_letters("दो पीस").split() == ["2", "piece"]
    assert to_english_letters("Parachute १० सुनिए").split() == ["Parachute", "10"]


def test_a_no_at_the_end_places_nothing(page, workbook):
    with dial(page) as socket:
        phone = Phone(socket)
        phone.hear()
        phone.say("Parachute 500 ml 10")
        phone.say("bas")
        phone.say("nahi")
        assert phone.hang_up()["order"] is None
    assert Store(workbook).stock("D001", "P001") == 134
    assert row(page, "R003")["note"] == "No order"


def test_boxes_and_unclear_sizes_are_asked_about(page):
    with dial(page) as socket:
        phone = Phone(socket)
        phone.hear()
        assert "Kaunsa" in phone.say("Parachute Coconut Oil 5")
        assert "kitne piece" in phone.say("Parachute 500 ml 2 box")
        assert "10 piece" in phone.say("10")
        phone.hang_up()


def test_calls_that_cannot_be_made(page):
    with dial(page, "R001") as socket:
        assert "asked not to be called" in socket.receive_json()["text"]
    with dial(page, "R999") as socket:
        assert socket.receive_json() == {"type": "refused", "text": "There is no shop R999"}
    with dial(page) as first:
        Phone(first).hear()
        with dial(page) as second:
            assert "already on a call" in second.receive_json()["text"]


def test_closing_the_page_ends_the_call(page):
    with dial(page) as socket:
        Phone(socket).hear()
    with dial(page) as socket:
        assert Phone(socket).hear()


@pytest.mark.parametrize("headers", [{}, {"origin": "http://evil.example"}])
def test_other_websites_cannot_start_a_call(page, headers):
    with pytest.raises(WebSocketDisconnect):
        with page.websocket_connect("/api/call/R003", headers=headers) as socket:
            socket.receive_json()


def test_a_quick_answer_is_not_lost(page, monkeypatch):
    to_thread = web.asyncio.to_thread

    async def finish_late(*arguments):
        result = await to_thread(*arguments)
        await web.asyncio.sleep(0.1)
        return result

    monkeypatch.setattr(web.asyncio, "to_thread", finish_late)
    with dial(page) as socket:
        phone = Phone(socket)
        phone.hear()
        assert phone.say("haan bolo")
        phone.say("Parachute 500 ml 10")
        assert phone.tools[-1]["order"]["total_inr"] == 1760


def test_a_failed_reply_can_be_tried_again(page, monkeypatch):
    answer, failed = web.PracticeAI.answer, []

    def fail_once(self, history):
        if not failed:
            failed.append(True)
            raise ai.AIUnavailable("Gemini didn't answer")
        return answer(self, history)

    monkeypatch.setattr(web.PracticeAI, "answer", fail_once)
    with dial(page) as socket:
        assert socket.receive_json()["type"] == "started"
        assert socket.receive_json() == {"type": "problem", "text": "Gemini didn't answer"}
        socket.send_json({"type": "try_again"})
        assert "Namaste" in Phone(socket).hear()


def test_after_hanging_up_the_ai_cannot_change_the_order(workbook):
    from agent.conversation import CallEnded, Conversation
    from agent.ai import Answer, ToolRequest

    class Slow:
        def answer(self, history):
            talk.hang_up()
            return Answer("", [ToolRequest("1", "set_item", {"sku": "P001", "quantity": 5, "unit": "piece"})], [])

    talk = Conversation(workbook, "R003", "test", ai=Slow())
    with pytest.raises(CallEnded):
        talk.say("Parachute 5")
    assert talk.call.current_order()["status"] == "empty"


def test_the_page_has_its_own_lines_in_every_language():
    page = (Path(web.__file__).parent / "page.html").read_text()
    languages = re.findall(r"(\w+): \"\w\w-IN\"", page.split("const LANGUAGES = {")[1].split("};")[0])
    fillers = page.split("const FILLERS = {")[1].split("\n};")[0]
    blocks = dict(re.findall(r"^  (\w+): \{(.*?)\},?$", fillers, re.M | re.S))
    assert len(languages) == 11 and set(languages) == set(blocks)
    for language, block in blocks.items():
        for kind in ("wait", "stock", "added", "item", "and", "longer", "calm", "confirm", "hello", "leave", "bye"):
            assert f"{kind}: " in block, (language, kind)
        assert block.count("{items}") == 2 and "{product}" in block and "{units}" in block, language


def test_a_call_shows_in_the_history_once_it_is_over(page):
    assert page.get("/api/history").json() == {"calls": []}
    with dial(page) as socket:
        phone = Phone(socket)
        phone.hear()
        phone.say("Parachute 500 ml 10 aur Saffola Honey 4")
        phone.say("bas")
        assert page.get("/api/history").json() == {"calls": []}  # not while he is on the call
        phone.say("haan")
        phone.hang_up()
    with dial(page, "R004") as socket:
        phone = Phone(socket)
        phone.hear()
        phone.hang_up()  # no answer
    first, second = page.get("/api/history").json()["calls"]
    assert (first["shop"]["id"], first["answered"], first["result"]["note"], first["order"]) == ("R004", False, "No answer", None)
    assert second["shop"]["name"] == "Friends Provisions" and second["result"]["note"] == "Ordered ₹2,480"
    assert second["order"]["status"] == "confirmed" and second["order"]["total_inr"] == 2480
    assert [(i["name"], i["units"], i["value_inr"]) for i in second["order"]["items"]] == [
        ("Parachute Coconut Oil 500 ml", 10, 1760), ("Saffola Honey 500 g", 4, 720)]
    lines = second["lines"]
    assert lines[0]["speaker"] == "ai" and "Friends Provisions" in lines[0]["words"]
    assert {"speaker": "shopkeeper", "words": "bas"} in [{k: line[k] for k in ("speaker", "words")} for line in lines]
    assert second["started_at"] <= second["ended_at"]
    assert [c["shop"]["id"] for c in page.get("/api/history?shop=R003").json()["calls"]] == ["R003"]
    assert 'id="tabHistory"' in page.get("/").text


def test_two_servers_never_call_the_same_shop(workbook):
    with TestClient(web.create_app(workbook)) as one, TestClient(web.create_app(workbook)) as two:
        with dial(one, "R004") as first:
            assert first.receive_json()["type"] == "started"
            with dial(two, "R004") as second:
                assert second.receive_json() == {"type": "refused", "text": "This shop is already on a call"}
            Phone(first).hang_up()
        with dial(two, "R004") as again:  # free once the first call is over
            assert again.receive_json()["type"] == "started"


def test_a_message_that_is_not_json_is_ignored(page):
    with dial(page) as socket:
        phone = Phone(socket)
        phone.hear()
        socket.send_text("hello {")
        socket.send_text("[1, 2]")
        assert phone.say("haan bolo")


def test_without_the_database_nothing_starts(workbook, monkeypatch):
    monkeypatch.setattr(settings, "DATABASE", "mysql://nobody:wrong@127.0.0.1:1/none")
    with TestClient(web.create_app(workbook)) as client:
        assert client.get("/api/shops").status_code == 503 and client.get("/api/history").status_code == 503
        with dial(client) as socket:
            assert socket.receive_json() == {"type": "refused", "text": "The database can't be reached, so the call can't start"}
