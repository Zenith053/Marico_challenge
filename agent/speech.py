"""Turns speech into text and text into speech with Sarvam or Azure, for languages Chrome can't speak.

This is the only file that knows the speech services. To use another one, write a class with the
same `name`, `speak` and `listen`. The keys stay on our server and never reach the page.

Sarvam: put SARVAM_API_KEY in .env. Everything sent to it uses paid credit, so what it says is kept
in settings.SPEECH_DIR and never paid for twice, and live.log shows how much was used.

Azure: put AZURE_SPEECH_KEY and AZURE_SPEECH_REGION in .env, then run `python -m agent.speech` to
check them. The check doesn't use up the free hours.
"""

import base64
import binascii
import hashlib
import json
import re
import sys
import urllib.error
import urllib.request
from collections import OrderedDict
from collections.abc import Callable, Iterable
from contextlib import suppress
from threading import Thread
from urllib.parse import urlencode
from uuid import uuid4
from xml.sax.saxutils import escape

import azure.cognitiveservices.speech as sdk
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException
from websockets.sync.client import connect

from agent.practice import in_hindi_script
from sales_brain import settings
from sales_brain.data import Data
from sales_brain.logs import live

# Men's voices, because the agent says "bol raha hoon".
VOICES = {
    "hi-IN": "hi-IN-MadhurNeural", "ta-IN": "ta-IN-ValluvarNeural", "te-IN": "te-IN-MohanNeural",
    "kn-IN": "kn-IN-GaganNeural", "ml-IN": "ml-IN-MidhunNeural", "mr-IN": "mr-IN-ManoharNeural",
    "gu-IN": "gu-IN-NiranjanNeural", "bn-IN": "bn-IN-BashkarNeural", "or-IN": "or-IN-SukantNeural",
    "as-IN": "as-IN-PriyomNeural", "en-IN": "en-IN-PrabhatNeural",
}
SAMPLES_PER_SECOND = 16000  # of the microphone sound we are sent: 16-bit, one channel
SAVED_SENTENCES = 200  # the free plan allows only 20 requests a minute, so reuse what we can
_TICKS_PER_MS = 10_000  # how Azure counts time


class SpeechUnavailable(Exception):
    """The service can't be used right now. The message can be shown to the user."""


class Azure:
    name = "Azure"

    def __init__(self):
        self._key, self._region = (settings.secret(name) for name in ("AZURE_SPEECH_KEY", "AZURE_SPEECH_REGION"))
        if not self._key or not self._region:
            raise SpeechUnavailable("Put AZURE_SPEECH_KEY and AZURE_SPEECH_REGION in the .env file")
        self._saved: OrderedDict[tuple[str, str], bytes] = OrderedDict()

    def speak(self, text: str, language: str) -> bytes:
        """The text as MP3 sound."""
        if (saved := self._saved.get((text, language))) is not None:
            self._saved.move_to_end((text, language))
            return saved
        body = (
            f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="{language}">'
            f'<voice name="{VOICES[language]}">{escape(text)}</voice></speak>'
        )
        sound = self._request("v1", body.encode(), {
            "Content-Type": "application/ssml+xml", "X-Microsoft-OutputFormat": "audio-24khz-48kbitrate-mono-mp3",
        })
        self._saved[text, language] = sound
        if len(self._saved) > SAVED_SENTENCES:
            self._saved.popitem(last=False)
        return sound

    def listen(
        self, language: str, hints: Iterable[str], on_words: Callable[[str, bool, int], None],
        on_problem: Callable[[str], None],
    ) -> "AzureListener":
        """Start listening. `on_words` gets the words so far, whether they are final, and when he
        started saying them, in milliseconds of sound. Both are called from another thread."""
        config = sdk.SpeechConfig(subscription=self._key, region=self._region)
        config.speech_recognition_language = language
        # Azure lists hints only for Hindi among our languages.
        return AzureListener(config, hints if language == "hi-IN" else (), on_words, on_problem)

    def missing_voices(self) -> list[str]:
        """Our voices that this region doesn't have. Also shows that the key works."""
        available = {voice["ShortName"] for voice in json.loads(self._request("voices/list"))}
        return [voice for voice in VOICES.values() if voice not in available]

    def _request(self, path: str, body: bytes | None = None, headers: dict | None = None) -> bytes:
        request = urllib.request.Request(
            f"https://{self._region}.tts.speech.microsoft.com/cognitiveservices/{path}", body,
            {"Ocp-Apim-Subscription-Key": self._key, "User-Agent": "call-page", **(headers or {})},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as answer:
                return answer.read()
        except urllib.error.HTTPError as problem:
            reasons = {401: "didn't accept the key or region", 403: "didn't accept the key or region", 429: "is over its free limit"}
            raise SpeechUnavailable(f"Azure {reasons.get(problem.code, f'had a problem ({problem.code})')}") from None
        except OSError:
            raise SpeechUnavailable("Azure can't be reached") from None


class AzureListener:
    def __init__(self, config, hints, on_words, on_problem):
        sound = sdk.audio.AudioStreamFormat(samples_per_second=SAMPLES_PER_SECOND, bits_per_sample=16, channels=1)
        self._stream = sdk.audio.PushAudioInputStream(sound)
        self._recognizer = sdk.SpeechRecognizer(config, sdk.audio.AudioConfig(stream=self._stream))
        phrases = sdk.PhraseListGrammar.from_recognizer(self._recognizer)
        for hint in hints:
            phrases.addPhrase(hint)

        def heard(event, final: bool) -> None:
            if event.result.text:
                on_words(event.result.text, final, event.result.offset // _TICKS_PER_MS)

        def cancelled(event) -> None:
            details = event.cancellation_details
            if details.reason == sdk.CancellationReason.Error:
                reasons = {
                    sdk.CancellationErrorCode.AuthenticationFailure: "didn't accept the key or region",
                    sdk.CancellationErrorCode.Forbidden: "is over its free limit",
                    sdk.CancellationErrorCode.TooManyRequests: "is over its free limit",
                }
                on_problem(f"Azure {reasons.get(details.code, 'stopped listening')}")

        self._recognizer.recognizing.connect(lambda event: heard(event, False))
        self._recognizer.recognized.connect(lambda event: heard(event, True))
        self._recognizer.canceled.connect(cancelled)
        self._recognizer.start_continuous_recognition_async().get()

    def hear(self, sound: bytes) -> None:
        self._stream.write(sound)

    def close(self) -> None:
        self._stream.close()
        self._recognizer.stop_continuous_recognition_async().get()


SARVAM_SPEAK = "https://api.sarvam.ai/text-to-speech"
SARVAM_LISTEN = "wss://api.sarvam.ai/speech-to-text-realtime/ws"
# A man's voice that speaks all of Sarvam's languages. The cheaper v4 voices leave out Malayalam and Odia.
SARVAM_VOICE = {"model": "bulbul:v3", "speaker": "shubh", "output_audio_codec": "mp3", "speech_sample_rate": 24000}
_SARVAM_HINTS = 50  # the most it takes
_SARVAM_NOTICES_AFTER = 250  # milliseconds of speech before it tells us that he has started
_SARVAM_REASONS = {
    401: "didn't accept the key", 403: "didn't accept the key", 402: "is out of credit", 429: "is over its limit",
}


class Sarvam:
    name = "Sarvam"

    def __init__(self):
        self._key = settings.secret("SARVAM_API_KEY")
        if not self._key:
            raise SpeechUnavailable("Put SARVAM_API_KEY in the .env file")

    def speak(self, text: str, language: str) -> bytes:
        """The text as MP3 sound."""
        if language == "as-IN":
            raise SpeechUnavailable("Sarvam can't speak Assamese")
        code = "od-IN" if language == "or-IN" else language  # its code for Odia when speaking, but not when listening
        body = json.dumps({"text": text, "language_code": code, **SARVAM_VOICE}).encode()
        saved = settings.SPEECH_DIR / f"{hashlib.sha256(body).hexdigest()}.mp3"
        if saved.exists():
            return saved.read_bytes()
        request = urllib.request.Request(SARVAM_SPEAK, body, {
            "api-subscription-key": self._key, "Content-Type": "application/json", "User-Agent": "call-page",
        })
        try:
            with urllib.request.urlopen(request, timeout=15) as answer:
                sound = base64.b64decode(json.load(answer)["audios"][0])
        except urllib.error.HTTPError as problem:
            raise SpeechUnavailable(_sarvam_problem(problem.code)) from None
        except OSError:
            raise SpeechUnavailable("Sarvam can't be reached") from None
        except (ValueError, KeyError, IndexError, TypeError, binascii.Error):
            raise SpeechUnavailable("Sarvam sent no sound") from None
        live.info("speech_used", extra={"details": {"service": self.name, "characters_spoken": len(text)}})
        settings.SPEECH_DIR.mkdir(exist_ok=True)
        unfinished = saved.with_suffix(f".{uuid4().hex}")
        unfinished.write_bytes(sound)
        unfinished.replace(saved)
        return sound

    def listen(
        self, language: str, hints: Iterable[str], on_words: Callable[[str, bool, int], None],
        on_problem: Callable[[str], None],
    ) -> "SarvamListener":
        """Start listening. See `Azure.listen`."""
        hints = list(hints)
        # Hints in Hindi script came back as words he never said ("पैराशूट नारियल तेल, सफोला हनी…"
        # in a quiet moment), and codemix writes product names in English letters anyway.
        terms = [hint for hint in hints if hint.isascii()][:_SARVAM_HINTS]
        options = urlencode({
            "language_code": language, "model": "saaras:v4", "sample_rate": SAMPLES_PER_SECOND, "encoding": "linear16",
            "mode": "codemix",  # English words in English letters, as in our product names
            "silence_duration_ms": 500,  # the page itself waits a little longer before it answers
            "min_speech_duration_ms": _SARVAM_NOTICES_AFTER,
            "keyterms": json.dumps(terms, ensure_ascii=False),
        })
        try:
            connection = connect(
                f"{SARVAM_LISTEN}?{options}", additional_headers={"api-subscription-key": self._key},
                user_agent_header="call-page", close_timeout=2, legacy=True,
            )
        except InvalidStatus as problem:
            raise SpeechUnavailable(_sarvam_problem(problem.response.status_code)) from None
        except (OSError, WebSocketException):
            raise SpeechUnavailable("Sarvam can't be reached") from None
        return SarvamListener(connection, on_words, on_problem, hints)


def _sarvam_problem(status: int) -> str:
    return f"Sarvam {_SARVAM_REASONS.get(status, f'had a problem ({status})')}"


# Words that can come with made-up hints: "haan", "hmm", "aur".
_FILLER = {"haan", "han", "ha", "haa", "हाँ", "हां", "हा", "ji", "जी", "hmm", "हम्म", "हम", "ok", "okay", "ओके", "aur", "और", "and", "yes"}


def hints_only(text: str, hints: Iterable[str]) -> int:
    """How many hint names the text is made of, if it is nothing else but "haan" and the like; else 0.

    Speech models can "hear" their hints in silence or noise. A real order has a number or a verb."""
    rest, found = f" {text.lower()} ", 0
    for hint in sorted({h.lower() for h in hints}, key=len, reverse=True):
        pattern = re.compile(rf"(?<![\w\u0900-\u0963\u0966-\u097f]){re.escape(hint)}(?![\w\u0900-\u0963\u0966-\u097f])")
        rest, count = pattern.subn(" ", rest)
        found += count
    left = [word for word in re.split(r"[\s,.;:!?।…-]+", rest) if word]
    return found if found and all(word in _FILLER for word in left) else 0


class SarvamListener:
    def __init__(self, connection, on_words, on_problem, hints: Iterable[str] = ()):
        self._connection, self._on_words, self._on_problem = connection, on_words, on_problem
        self._hints = [hint for hint in hints if hint != "Marico"]
        self._heard = 0  # milliseconds of sound sent so far
        self._closing = False
        self._reader = Thread(target=self._read, daemon=True)
        self._reader.start()

    def hear(self, sound: bytes) -> None:
        with suppress(ConnectionClosed):  # _read tells the page
            self._connection.send(json.dumps({"event": "audio_input", "audio": base64.b64encode(sound).decode()}))
            self._heard += len(sound) * 1000 // (2 * SAMPLES_PER_SECOND)

    def close(self) -> None:
        self._closing = True
        with suppress(ConnectionClosed):
            self._connection.send(json.dumps({"event": "end"}))
        self._connection.close()
        self._reader.join(3)
        live.info("speech_used", extra={"details": {"service": Sarvam.name, "seconds_heard": self._heard / 1000}})

    def _read(self) -> None:
        started = {}  # when he began each thing he said. Sarvam doesn't say, so we go by the sound sent.
        why = "Sarvam stopped listening"
        try:
            for message in self._connection:
                news = json.loads(message)
                event, spoken = news.get("event"), news.get("utterance_idx")
                if event == "vad.speech_start":
                    started[spoken] = max(0, self._heard - _SARVAM_NOTICES_AFTER)
                elif event in ("transcript.partial", "transcript.final") and news.get("text") and not self._closing:
                    at = started.setdefault(spoken, self._heard)
                    final, names = event == "transcript.final", hints_only(news["text"], self._hints)
                    if not names or (final and names == 1):  # "Saffola Honey" alone can answer "which one?"
                        self._on_words(news["text"], final, at)
                    elif final:
                        live.info("phantom_words", extra={"details": {"names": names}})
                        self._on_words("", True, at)  # clears anything the page has shown
                elif event == "error":
                    live.warning("listening_problem", extra={"details": {"code": news.get("code"), "message": news.get("message")}})
                    if news.get("is_fatal"):
                        why = _sarvam_problem(news["status_code"]) if news.get("status_code") in _SARVAM_REASONS else why
        except ConnectionClosed as problem:
            if problem.rcvd and not self._closing:
                live.warning("listening_closed", extra={"details": {"code": problem.rcvd.code, "reason": problem.rcvd.reason}})
                if problem.rcvd.code == 1003 and why == "Sarvam stopped listening":
                    why = "Sarvam is out of credit or over its limit"
        except Exception:
            live.exception("listening_failed")
        if not self._closing:
            self._on_problem(why)


def hints(data: Data, language: str) -> list[str]:
    """Product names to listen for."""
    names = dict.fromkeys(product.name for product in data.products.values())
    return ["Marico", *names, *(filter(None, map(in_hindi_script, names)) if language == "hi-IN" else ())]


def main() -> int:
    try:
        missing = Azure().missing_voices()
    except SpeechUnavailable as problem:
        print(problem, file=sys.stderr)
        return 1
    print("The key works." + (f" This region doesn't have: {', '.join(missing)}" if missing else " All our voices are there."))
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
