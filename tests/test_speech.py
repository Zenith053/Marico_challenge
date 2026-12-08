"""The speech service with a fake connection. Nothing is sent to Azure."""

import io
import urllib.error
from threading import Event
from types import SimpleNamespace as Fake

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agent import speech, web
from agent.speech import Azure, SpeechUnavailable
from sales_brain.data import load

ORIGIN = {"origin": "http://testserver"}


@pytest.fixture(scope="module")
def workbook():
    return load()


@pytest.fixture
def sent(monkeypatch):
    """Requests that would have gone to Azure. Set `sent.problem` to make them fail."""
    monkeypatch.setenv("AZURE_SPEECH_KEY", "secret-key")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "centralindia")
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
    assert speech.hints(workbook, "ta-IN") == []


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
