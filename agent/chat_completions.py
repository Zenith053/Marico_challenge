"""A connection to any AI service that accepts "chat completions" requests: Sarvam, DeepSeek, Groq,
OpenAI and most others. ai.py says which service and model to use.

The conversation stays with us, so every request sends all of it. Uses only Python's own library.
"""

import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable

from agent.ai import AIUnavailable, Answer, ToolRequest, read_key
from sales_brain import logs

TIMEOUT_SECONDS = 30
WAITS_SECONDS = (1, 3, 6)  # before each new try, when the service is busy or fails
# An empty or cut-off answer is a bad answer, not a busy service, so it is tried again at once. After
# this many, the backup model answers the turn: DeepSeek on Sarvam sometimes gives the same empty
# answer again and again.
EMPTY_BEFORE_BACKUP = 2
MAX_TOKENS = 1024  # a reply is a few sentences; this only stops a runaway answer

log = logs.build.getChild("chat_completions")
# DeepSeek sometimes writes the end of its tool request into its words, as "</｜DSML｜ parameter>".
_LEFTOVERS = re.compile(r"<\s*/?\s*[｜|]\s*DSML|<\s*/?\s*(?:invoke|parameter|function_calls?|tool_calls?)\b", re.IGNORECASE)


def post(url: str, headers: dict, body: dict, timeout: float) -> dict:
    """Send one request. Raises urllib's errors."""
    request = urllib.request.Request(url, json.dumps(body).encode(), headers | {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


class ChatCompletions:
    def __init__(
        self, instructions: str, tools: list[dict], *, name: str, url: str, model: str, key: str,
        options: dict | None = None, backup: str | None = None, send: Callable[..., dict] = post, sleep=time.sleep,
    ):
        """`tools` are in our own format (see tools.py). `options` go into every request as they are.
        `backup` is another model of the same service, for a turn that gets only empty answers."""
        self.name = name
        self._url, self._model, self._options, self._backup = url, model, options or {}, backup
        self._headers = {"Authorization": f"Bearer {read_key(key, name.capitalize())}"}
        self._instructions = instructions
        self._tools = [
            {"type": "function", "function": {key: tool[key] for key in ("name", "description", "parameters")}}
            for tool in tools
        ]
        self._send, self._sleep = send, sleep

    def answer(self, history: list[dict]) -> Answer:
        body = {
            "model": self._model,
            "messages": [{"role": "system", "content": self._instructions}, *to_messages(history)],
            "tools": self._tools,
            "tool_choice": "auto",
            "max_tokens": MAX_TOKENS,
            **self._options,
        }
        problem, empty, waits = "", 0, iter(WAITS_SECONDS)
        tries = len(WAITS_SECONDS) + 1
        for attempt in range(tries):
            started, wait = time.monotonic(), None
            try:
                result = self._send(self._url, self._headers, body, TIMEOUT_SECONDS)
            except urllib.error.HTTPError as error:
                problem = f"HTTP {error.code}"
                log.warning("%s failed after %.1fs: %s", self.name, time.monotonic() - started, problem)
                if error.code < 500 and error.code not in (408, 429):
                    log.error("%s refused the request: %s", self.name, error.read()[:500])
                    break  # trying again won't help, for example with a wrong key
                wait = next(waits, None)
                asked = error.headers.get("retry-after", "")
                if asked.isdigit() and wait is not None:
                    wait = max(wait, int(asked))
            except (OSError, ValueError) as error:  # no connection, a timeout, or not JSON
                problem = type(error).__name__
                log.warning("%s failed after %.1fs: %s", self.name, time.monotonic() - started, problem)
                wait = next(waits, None)
            else:
                answer = _read(result)
                if answer.text or answer.requests:
                    log.debug("%s answered in %.1fs", self.name, time.monotonic() - started)
                    return answer
                problem, empty = "empty answer", empty + 1
                log.warning("%s gave no answer: %s", self.name, str(result)[:300])
                if empty == EMPTY_BEFORE_BACKUP and self._backup:
                    log.warning("%s gave %d empty answers, so %s answers this turn", self.name, empty, self._backup)
                    body = body | {"model": self._backup}
            if wait is not None and attempt < tries - 1:
                self._sleep(wait)
        raise AIUnavailable(f"{self.name.capitalize()} didn't answer ({problem})")


def to_messages(history: list[dict]) -> list[dict]:
    """Our history (see ai.py) as chat messages. One AI turn becomes one assistant message."""
    messages = []
    for step in history:
        kind = step["type"]
        if kind == "user_input":
            messages.append({"role": "user", "content": _text(step["content"])})
        elif kind == "function_result":
            messages.append({"role": "tool", "tool_call_id": step["call_id"], "content": _text(step["result"])})
        elif kind in ("model_output", "function_call"):
            if not messages or messages[-1]["role"] != "assistant":
                messages.append({"role": "assistant", "content": None})
            turn = messages[-1]
            if kind == "model_output":
                turn["content"] = " ".join(filter(None, [turn["content"], _text(step["content"])]))
            else:
                turn.setdefault("tool_calls", []).append({
                    "id": step["id"], "type": "function",
                    "function": {"name": step["name"], "arguments": json.dumps(step["arguments"], ensure_ascii=False)},
                })
        # Other steps, such as Gemini's thoughts, mean nothing to another AI.
    return messages


def _text(content: list[dict]) -> str:
    return " ".join(part["text"] for part in content if part.get("type") == "text" and part.get("text"))


def _without_leftovers(text: str) -> str:
    """The text up to any leftovers of a tool request: they can be in its words or in say_if_ok."""
    leftover = _LEFTOVERS.search(text)
    if not leftover:
        return text
    log.warning("Cut tool request leftovers from the AI's words")
    return text[: leftover.start()].strip()


def _read(result: dict) -> Answer:
    """The service's answer in our own format, or an empty one if it was cut off or failed."""
    try:
        choice = result["choices"][0]
        message = choice["message"]
    except (KeyError, IndexError, TypeError):
        return Answer("", [], [])
    if choice.get("finish_reason") not in ("stop", "tool_calls"):
        return Answer("", [], [])  # cut off, so none of it can be trusted
    text = _without_leftovers((message.get("content") or "").strip())
    requests = []
    for call in message.get("tool_calls") or []:
        try:
            arguments = json.loads(call["function"]["arguments"] or "{}")
        except (json.JSONDecodeError, TypeError):
            arguments = {}  # our checks then answer that something is missing
        arguments = arguments if isinstance(arguments, dict) else {}
        arguments = {key: _without_leftovers(value) if isinstance(value, str) else value for key, value in arguments.items()}
        requests.append(ToolRequest(call["id"], call["function"]["name"], arguments))
    steps = [{"type": "model_output", "content": [{"type": "text", "text": text}]}] if text else []
    steps += [{"type": "function_call", "id": r.id, "name": r.name, "arguments": r.arguments} for r in requests]
    return Answer(text, requests, steps)
