"""What the call page does with words it hears while the AI is speaking (`judge` in agent/page.html).

The lines are real: our own voice coming back through the speakers, written a little differently by
the listening service, and stray words, which used to cut the AI off. Runs the page's own code with
Node, so it is skipped where Node isn't installed."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from agent import web

PAGE = Path(web.__file__).parent / "page.html"
NODE = shutil.which("node")

HINDI_GREETING = ("नमस्ते! मैं Marico से बोल रहा हूँ, बस यह देखने के लिए कि आपकी दुकान में सब कुछ है ना। "
                  "महालक्ष्मी एजेंसी से बात हो रही है?")
TELUGU_GREETING = ("నమస్కారం! మరికో నుంచి మాట్లాడుతున్నాను, మీ షాపులో అన్నీ ఉన్నాయో లేదో చూడ్డానికి ఫోన్ చేశాను. "
                   "కుమార్ స్టోర్స్ నుంచి మాట్లాడుతున్నారా?")
QUESTION = "Parachute Coconut Oil 1 litre पिछली बार 8 piece गए थे, 21 दिन हो गए। अब 15 piece भेज दूँ?"

# language of the call, what the AI was saying, what was heard, and whether that stops the AI
CASES = [
    ("Hindi", HINDI_GREETING, "सबको बोलो। हाँ।", False),  # "सब कुछ ... बोल" came back from the speakers
    ("Telugu", TELUGU_GREETING, "call set.", False),
    ("Telugu", TELUGU_GREETING, "ల్యో.", False),
    ("Telugu", TELUGU_GREETING, "యా.", False),
    ("Telugu", TELUGU_GREETING, "అగహి.", False),
    ("Hindi", QUESTION, "बार", False),
    ("Hindi", QUESTION, "हाँ हाँ", False),
    ("Hindi", QUESTION, "रुको रुको", True),
    ("Hindi", QUESTION, "नहीं नहीं", True),
    ("Hindi", QUESTION, "एक मिनट", True),
    ("Hindi", QUESTION, "ek minute", True),
    ("Hindi", QUESTION, "मुझे Saffola Honey चाहिए", True),
    ("Hindi", QUESTION, "10 कर दो उसके", True),
    ("Hindi", QUESTION, "Excuse me, what are you talking?", True),
    ("Telugu", TELUGU_GREETING, "Baat kar rahe ho.", True),
]

RUN = r"""
const fs = require("fs");
const page = fs.readFileSync(process.argv[1], "utf8");
const code = page.slice(page.indexOf("const COMMON = {"), page.indexOf("function withoutOurWords"));
const make = new Function("language", code + "\nreturn { judge, wordsOf };");
const cases = JSON.parse(fs.readFileSync(0, "utf8"));
console.log(JSON.stringify(cases.map(([language, said, heard]) => {
  const { judge, wordsOf } = make(language);
  return judge(heard, wordsOf(said), false, true);
})));
"""


@pytest.fixture(scope="module")
def verdicts():
    if not NODE:
        pytest.skip("needs Node to run the page's code")
    asked = [[language, said, heard] for language, said, heard, _ in CASES]
    result = subprocess.run([NODE, "-e", RUN, str(PAGE)], input=json.dumps(asked), capture_output=True,
                            text=True, timeout=30, check=True)
    return json.loads(result.stdout)


@pytest.mark.parametrize("n", range(len(CASES)), ids=[heard for _, _, heard, _ in CASES])
def test_only_a_real_interruption_stops_the_ai(verdicts, n):
    *_, stops = CASES[n]
    assert (verdicts[n] == "stop") == stops


def test_a_yes_over_a_question_still_counts(verdicts):
    assert verdicts[[heard for _, _, heard, _ in CASES].index("हाँ हाँ")] == "yes"
