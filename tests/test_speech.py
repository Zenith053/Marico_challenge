"""The speech services with fake connections. Nothing is sent to Sarvam or Azure."""

import base64
import io
import json
import urllib.error
from threading import Event, Thread
from types import SimpleNamespace as Fake
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from websockets.exceptions import ConnectionClosed
from websockets.sync.server import serve

from agent import speech, web
from agent.speech import Azure, Sarvam, SpeechUnavailable
from sales_brain.data import load

ORIGIN = {"origin": "http://testserver"}


@pytest.fixture(scope="module")
def workbook():
    return load()


@pytest.fixture
def sent(monkeypatch, tmp_path):
    """Requests that would have gone to the service. Set `sent.problem` to make them fail."""
    monkeypatch.setenv("AZURE_SPEECH_KEY", "secret-key")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "centralindia")
    monkeypatch.setenv("SARVAM_API_KEY", "secret-key")
    monkeypatch.setattr(speech.settings, "SPEECH_DIR", tmp_path / "speech")
    sent = Fake(requests=[], problem=None, answer=b"mp3")

    def urlopen(request, timeout):
        sent.requests.append(request)
        if sent.problem:
            raise sent.problem
        return io.BytesIO(sent.answer)

    monkeypatch.setattr(speech.urllib.request, "urlopen", urlopen)
    return sent


def http_error(code):
    return urllib.error.HTTPError("https://azure", code, "secret-key", {}, None)


def test_a_sentence_is_spoken_once_and_then_reused(sent):
    azure = Azure()
    assert azure.speak("नमस्ते <b> & जी", "hi-IN") == b"mp3"
    assert azure.speak("नमस्ते <b> & जी", "hi-IN") == b"mp3"
    azure.speak("வணக்கம்", "ta-IN")
    first, second = sent.requests
    assert first.full_url == "https://centralindia.tts.speech.microsoft.com/cognitiveservices/v1"
    assert '<voice name="hi-IN-MadhurNeural">नमस्ते &lt;b&gt; &amp; जी</voice>' in first.data.decode()
    assert "ta-IN-ValluvarNeural" in second.data.decode()


@pytest.mark.parametrize("problem, message", [
    (http_error(401), "key or region"), (http_error(429), "free limit"), (http_error(500), "500"),
    (OSError("secret-key"), "can't be reached"),
])
def test_problems_are_explained_without_the_key(sent, problem, message):
    sent.problem = problem
    with pytest.raises(SpeechUnavailable, match=message) as raised:
        Azure().speak("Hello", "en-IN")
    assert "secret" not in str(raised.value)


def test_the_check(sent, capsys, monkeypatch, tmp_path):
    names = [f'{{"ShortName": "{voice}"}}' for voice in speech.VOICES.values()]
    sent.answer = f"[{','.join(names)}]".encode()
    assert speech.main() == 0
    sent.answer = f"[{','.join(names[1:])}]".encode()
    assert speech.main() == 1
    assert "hi-IN-MadhurNeural" in capsys.readouterr().out
    monkeypatch.delenv("AZURE_SPEECH_KEY")
    monkeypatch.setattr(speech.settings, "PROJECT_DIR", tmp_path)
    assert speech.main() == 1
    assert web.main(["--speech", "azure"]) == 1
    assert "AZURE_SPEECH_KEY" in capsys.readouterr().err


def test_azure_listens(sent, monkeypatch):
    class Signal(list):
        connect = list.append

    made = []

    class Recognizer:
        def __init__(self, config, audio):
            self.recognizing, self.recognized, self.canceled, self.running = Signal(), Signal(), Signal(), False
            made.append(self)

        def start_continuous_recognition_async(self):
            self.running = True
            return Fake(get=lambda: None)

        def stop_continuous_recognition_async(self):
            self.running = False
            return Fake(get=lambda: None)

    phrases, heard, problems = [], [], []
    monkeypatch.setattr(speech.sdk, "SpeechRecognizer", Recognizer)
    monkeypatch.setattr(speech.sdk.PhraseListGrammar, "from_recognizer", lambda _: Fake(addPhrase=phrases.append))
    listener = Azure().listen("hi-IN", ["Parachute"], lambda *words: heard.append(words), problems.append)
    assert made[0].running and phrases == ["Parachute"]
    made[0].recognizing[0](Fake(result=Fake(text="दस", offset=15_000_000)))
    made[0].recognized[0](Fake(result=Fake(text="दस पीस", offset=15_000_000)))
    made[0].recognized[0](Fake(result=Fake(text="", offset=0)))  # only noise
    assert heard == [("दस", False, 1500), ("दस पीस", True, 1500)]
    error, codes = speech.sdk.CancellationReason.Error, speech.sdk.CancellationErrorCode
    made[0].canceled[0](Fake(cancellation_details=Fake(reason=error, code=codes.TooManyRequests)))
    made[0].canceled[0](Fake(cancellation_details=Fake(reason=speech.sdk.CancellationReason.EndOfStream, code=None)))
    assert problems == ["Azure is over its free limit"]
    listener.hear(b"\0\0")
    listener.close()
    assert not made[0].running


def test_product_names_are_hints_in_both_scripts(workbook):
    hints = speech.hints(workbook, "hi-IN")
    assert {"Marico", "Saffola Honey", "सफोला हनी"} <= set(hints)
    assert "Saffola Honey" in speech.hints(workbook, "ta-IN")
    assert "सफोला हनी" not in speech.hints(workbook, "ta-IN")


def test_sarvam_is_never_paid_twice_for_a_sentence(sent):
    sent.answer = json.dumps({"request_id": "1", "audios": [base64.b64encode(b"mp3").decode()]}).encode()
    assert Sarvam().speak("ନମସ୍କାର", "or-IN") == b"mp3"
    assert Sarvam().speak("ନମସ୍କାର", "or-IN") == b"mp3"  # also after a restart
    request, = sent.requests
    body = json.loads(request.data)
    assert request.full_url == "https://api.sarvam.ai/text-to-speech"
    assert (body["text"], body["language_code"], body["speaker"]) == ("ନମସ୍କାର", "od-IN", "shubh")
    with pytest.raises(SpeechUnavailable, match="Assamese"):
        Sarvam().speak("নমস্কাৰ", "as-IN")
    assert len(sent.requests) == 1


@pytest.mark.parametrize("problem, answer, message", [
    (http_error(403), b"", "key"), (http_error(402), b"", "out of credit"), (http_error(429), b"", "limit"),
    (http_error(500), b"", "500"), (OSError("secret-key"), b"", "can't be reached"),
    (None, b"<html>", "no sound"), (None, b'{"audios": []}', "no sound"),
])
def test_sarvam_problems_are_explained_and_not_saved(sent, problem, answer, message):
    sent.problem, sent.answer = problem, answer
    with pytest.raises(SpeechUnavailable, match=message) as raised:
        Sarvam().speak("Hello", "en-IN")
    assert "secret" not in str(raised.value)
    assert not speech.settings.SPEECH_DIR.exists()


def test_sarvam_needs_a_key(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.setattr(speech.settings, "PROJECT_DIR", tmp_path)
    assert web.main(["--speech", "sarvam"]) == 1
    assert "SARVAM_API_KEY" in capsys.readouterr().err


@pytest.fixture
def sarvam(sent, monkeypatch):
    """A Sarvam on this computer. After each second of sound it sends the next of `answers`."""
    fake = Fake(answers=[], events=[], request=None, close=None, refuse=None, ended=Event())

    def handle(connection):
        fake.request, sound = connection.request, 0
        try:
            for message in connection:
                news = json.loads(message)
                fake.events.append(news["event"])
                if news["event"] == "end":
                    break
                sound += len(base64.b64decode(news["audio"]))
                if sound % 32000 == 0 and fake.answers:
                    for answer in fake.answers.pop(0):
                        connection.send(json.dumps(answer))
                    if fake.close and not fake.answers:
                        connection.close(*fake.close)
        except ConnectionClosed:
            pass
        fake.ended.set()

    def check(connection, request):
        return connection.respond(fake.refuse, "") if fake.refuse else None

    with serve(handle, "127.0.0.1", 0, process_request=check) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        monkeypatch.setattr(speech, "SARVAM_LISTEN", f"ws://127.0.0.1:{server.socket.getsockname()[1]}/ws")
        yield fake
        server.shutdown()


class Page:
    """Collects what a listener tells the page."""

    def __init__(self):
        self.heard, self.problems, self.told = [], [], Event()

    def listen(self, hints=()):
        return Sarvam().listen("hi-IN", hints, self.on_words, self.on_problem)

    def on_words(self, *words):
        self.heard.append(words)
        if words[1]:
            self.told.set()

    def on_problem(self, text):
        self.problems.append(text)
        self.told.set()


SECOND = [bytes(3200)] * 10


def test_sarvam_listens(sarvam):
    sarvam.answers = [
        [{"event": "session.begin"}, {"event": "vad.speech_start", "utterance_idx": 0}],
        [{"event": "transcript.partial", "utterance_idx": 0, "text": "दस"},
         {"event": "error", "code": "chunk_too_large", "is_fatal": False},
         {"event": "transcript.final", "utterance_idx": 0, "text": "दस piece"}],
    ]
    page = Page()
    listener = page.listen(["Saffola Honey", "सफोला हनी", *["x"] * 60])
    for chunk in SECOND:
        listener.hear(chunk)
    Event().wait(0.3)  # time to be told that he has started speaking
    for chunk in SECOND:
        listener.hear(chunk)
    assert page.told.wait(5)
    assert page.heard == [("दस", False, 750), ("दस piece", True, 750)]
    listener.close()
    assert sarvam.ended.wait(5) and sarvam.events[-1] == "end" and page.problems == []
    options = parse_qs(urlsplit(sarvam.request.path).query)
    assert options["language_code"] == ["hi-IN"] and options["sample_rate"] == ["16000"]
    terms = json.loads(options["keyterms"][0])
    assert terms[:2] == ["Saffola Honey", "x"] and len(terms) == 50  # no Hindi-script hints: they came back as words
    assert sarvam.request.headers["api-subscription-key"] == "secret-key" and "secret" not in sarvam.request.path


@pytest.mark.parametrize("error, close, message", [
    ([{"event": "error", "code": "invalid_subscription_key", "is_fatal": True, "status_code": 401}], (1003, ""), "Sarvam didn't accept the key"),
    ([], (1003, "Rate limit exceeded"), "Sarvam is out of credit or over its limit"),
    ([], (1011, ""), "Sarvam stopped listening"),
    ([], (1000, ""), "Sarvam stopped listening"),
])
def test_the_page_is_told_once_if_sarvam_stops(sarvam, error, close, message):
    sarvam.answers, sarvam.close = [error], close
    page = Page()
    listener = page.listen()
    for chunk in SECOND:
        listener.hear(chunk)
    assert page.told.wait(5)
    listener.hear(bytes(3200))  # the page hasn't stopped sending yet
    listener.close()
    assert page.problems == [message]


def test_sarvam_can_refuse_to_listen(sarvam, workbook):
    sarvam.refuse = 403
    with TestClient(web.create_app(workbook, speech=Sarvam())) as client:
        with client.websocket_connect("/api/listen?language=hi-IN", headers=ORIGIN) as socket:
            assert socket.receive_json() == {"type": "problem", "text": "Sarvam didn't accept the key"}


# The page's side

class Service:
    name = "Test speech"

    def __init__(self):
        self.closed, self.sound, self.problem = Event(), b"", None

    def speak(self, text, language):
        if self.problem:
            raise SpeechUnavailable(self.problem)
        return f"{language} {text}".encode()

    def listen(self, language, hints, on_words, on_problem):
        if self.problem:
            raise RuntimeError(self.problem)

        def hear(sound):
            self.sound += sound
            on_words("हाँ", True, 0)

        return Fake(hear=hear, close=self.closed.set)


@pytest.fixture
def service():
    return Service()


@pytest.fixture
def page(workbook, service):
    with TestClient(web.create_app(workbook, speech=service)) as client:
        yield client


def test_the_page_can_speak(page, service):
    ask = {"text": "नमस्ते", "language": "hi-IN"}
    assert page.get("/api/shops").json()["speech"] == "Test speech"
    answer = page.post("/api/speak", json=ask, headers=ORIGIN)
    assert answer.content.decode() == "hi-IN नमस्ते" and answer.headers["content-type"] == "audio/mpeg"
    assert page.post("/api/speak", json=ask).status_code == 403  # another website
    assert page.post("/api/speak", json=ask | {"language": "fr-FR"}, headers=ORIGIN).status_code == 404
    assert page.post("/api/speak", json=ask | {"text": "a" * 601}, headers=ORIGIN).status_code == 422
    service.problem = "Over its limit"
    answer = page.post("/api/speak", json=ask, headers=ORIGIN)
    assert (answer.status_code, answer.text) == (503, "Over its limit")


def test_the_page_can_listen(page, service):
    with page.websocket_connect("/api/listen?language=hi-IN", headers=ORIGIN) as socket:
        socket.send_bytes(b"\1\2")
        assert socket.receive_json() == {"type": "words", "text": "हाँ", "final": True, "at": 0}
    assert service.sound == b"\1\2"
    assert service.closed.wait(5)


def test_the_page_is_told_if_listening_cannot_start(page, service):
    service.problem = "Broken"
    with page.websocket_connect("/api/listen?language=hi-IN", headers=ORIGIN) as socket:
        assert socket.receive_json() == {"type": "problem", "text": "Test speech couldn't start listening"}


@pytest.mark.parametrize("language, headers", [("hi-IN", {}), ("fr-FR", ORIGIN)])
def test_others_cannot_listen(page, language, headers):
    with pytest.raises(WebSocketDisconnect):
        with page.websocket_connect(f"/api/listen?language={language}", headers=headers) as socket:
            socket.receive_json()


def test_without_a_service_the_page_uses_chrome(workbook):
    with TestClient(web.create_app(workbook)) as client:
        assert client.get("/api/shops").json()["speech"] is None
        assert client.post("/api/speak", json={"text": "a", "language": "hi-IN"}, headers=ORIGIN).status_code == 404


PHANTOM = "पैराशूट नारियल तेल, पैराशूट हेयर क्रीम, सफोला हनी, सफोला पीनट बटर। हाँ।"  # in a quiet moment on a real call
HINTS = ["Marico", "Parachute Coconut Oil", "Saffola Honey", "पैराशूट नारियल तेल", "पैराशूट हेयर क्रीम", "सफोला हनी", "सफोला पीनट बटर"]


@pytest.mark.parametrize("text, names", [
    (PHANTOM, 4),
    ("Parachute Coconut Oil, Saffola Honey", 2),
    ("सफोला हनी", 1),
    ("सफोला हनी के 4 भेज दो", 0),  # a real order
    ("Parachute Coconut Oil 10 bhej do", 0),
    ("haan", 0),
    ("सफोला हनीमून", 0),  # only part of a word
])
def test_lines_made_only_of_hints(text, names):
    assert speech.hints_only(text, HINTS) == names


def test_made_up_hints_never_reach_the_page(sarvam):
    sarvam.answers = [
        [{"event": "vad.speech_start", "utterance_idx": 0},
         {"event": "transcript.partial", "utterance_idx": 0, "text": "पैराशूट नारियल तेल"},
         {"event": "transcript.final", "utterance_idx": 0, "text": PHANTOM},
         {"event": "vad.speech_start", "utterance_idx": 1},
         {"event": "transcript.final", "utterance_idx": 1, "text": "सफोला हनी"},
         {"event": "transcript.final", "utterance_idx": 1, "text": "सफोला हनी के 4 भेज दो"}],
    ]
    page = Page()
    listener = page.listen(HINTS)
    for chunk in SECOND * 2:
        listener.hear(chunk)
    Event().wait(0.5)
    listener.close()
    assert [(text, final) for text, final, _ in page.heard] == [
        ("", True),  # the phantom line, so that the page shows nothing
        ("सफोला हनी", True),  # one name can answer "which one?"
        ("सफोला हनी के 4 भेज दो", True),
    ]
