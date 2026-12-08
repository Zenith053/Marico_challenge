"""Turns speech into text and text into speech with Azure, for languages Chrome can't speak.

This is the only file that knows the speech service. To use another one, write a class with the
same `name`, `speak` and `listen`. The key stays on our server and never reaches the page.

Put AZURE_SPEECH_KEY and AZURE_SPEECH_REGION in .env, then run `python -m agent.speech` to check
them. The check doesn't use up the free hours.
"""

import json
import sys
import urllib.error
import urllib.request
from collections import OrderedDict
from collections.abc import Callable, Iterable
from xml.sax.saxutils import escape

import azure.cognitiveservices.speech as sdk

from agent.practice import in_hindi_script
from sales_brain import settings
from sales_brain.data import Data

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
        return AzureListener(config, hints, on_words, on_problem)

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


def hints(data: Data, language: str) -> list[str]:
    """Product names to listen for. Azure lists this feature only for Hindi among our languages."""
    if language != "hi-IN":
        return []
    names = dict.fromkeys(product.name for product in data.products.values())
    return ["Marico", *names, *filter(None, map(in_hindi_script, names))]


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
