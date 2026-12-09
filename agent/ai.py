"""The one interface that every AI uses, so that we can switch AI with a setting.

An AI is anything with `answer(history) -> Answer`. The conversation and our checks never know which
AI it is. To add one, give it a name in MODELS. Most AI services accept the same "chat completions"
requests, so a new one is usually a single line there.

Run `python -m agent.chat R003 --ai sarvam` or `python -m agent.web --ai sarvam` to use another AI.
"""

from dataclasses import dataclass
from typing import Protocol

from sales_brain import settings


class AIUnavailable(Exception):
    """The AI couldn't answer. The message is safe to show and never has the key."""


@dataclass(frozen=True)
class ToolRequest:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class Answer:
    text: str
    requests: list[ToolRequest]
    steps: list[dict]  # what the AI said and asked for, to add to the history exactly as they are


class AI(Protocol):
    def answer(self, history: list[dict]) -> Answer:
        """The AI's next words, its tool requests, or both. Raises AIUnavailable."""


# The history of a call, which every AI gets on every turn, is a list of these. The AI's own
# steps are "model_output" (its words) and "function_call" (a tool request). Each AI turns the
# list into what its service expects.
def said(text: str) -> dict:
    """What the shopkeeper said."""
    return {"type": "user_input", "content": [{"type": "text", "text": text}]}


def tool_result(request: ToolRequest, result: str) -> dict:
    """What our code answered to a tool request."""
    return {
        "type": "function_result",
        "name": request.name,
        "call_id": request.id,
        "result": [{"type": "text", "text": result}],
    }


DEFAULT = "gemini"
SARVAM = "https://api.sarvam.ai/v2/chat/completions"

# name: (kind, details). Prices are per 10 lakh tokens of input, as we read them in December 2026.
MODELS = {
    # Free, but often slow or busy. Its own kind, because it uses Google's interactions API.
    "gemini": ("gemini", {}),
    # Made for voice agents in Indian languages, no thinking. About ₹10 on your Sarvam credit.
    "sarvam": ("chat", {"url": SARVAM, "model": "sarvam-105b-conversations", "key": "SARVAM_API_KEY",
                        "options": {"temperature": 0.3}}),
    # DeepSeek V4.1 Flash, run by Sarvam with thinking off. About ₹14 on your Sarvam credit. Sarvam's
    # own model answers a turn on which DeepSeek gives two empty answers.
    "deepseek": ("chat", {"url": SARVAM, "model": "deepseekv4.1-flash-1017", "key": "SARVAM_API_KEY",
                          "options": {"temperature": 0.3, "reasoning_effort": "none"},
                          "backup": "sarvam-105b-conversations"}),
}


def connect(name: str, instructions: str, tools: list[dict]) -> AI:
    """The AI called `name` in MODELS, ready for one call."""
    if name not in MODELS:
        raise AIUnavailable(f"There is no AI called {name}. Choose from: {', '.join(MODELS)}")
    kind, details = MODELS[name]
    if kind == "gemini":
        from agent.gemini import Gemini

        return Gemini(instructions, tools)
    from agent.chat_completions import ChatCompletions

    return ChatCompletions(instructions, tools, name=name, **details)


def read_key(name: str, service: str) -> str:
    """A key from the environment, or from the .env file in the project folder."""
    key = settings.secret(name)
    if not key:
        raise AIUnavailable(f"There is no {service} key. Put {name}=your-key in the .env file.")
    return key
