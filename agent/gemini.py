"""The connection to Gemini. This is the only file that knows which AI we use.

The conversation stays with us (store=False), so every request sends all of it.
"""

import os
import re
import time
from dataclasses import dataclass

from google import genai
from google.genai import types

from sales_brain import logs, settings

# On the free plan, gemini-4-hydrogen allows only 20 requests a day, about one call. This one
# allows far more and replies faster. With "minimal" thinking it ignored what the shopkeeper said.
MODEL = "gemini-3.5-flash-lite"
THINKING = "medium"
TIMEOUT_SECONDS = 30
WAITS_SECONDS = (1, 3, 6)  # before each new try, when Gemini is busy or fails

log = logs.build.getChild("gemini")


class AIUnavailable(Exception):
    """Gemini couldn't answer. The message is safe to show and never has the key."""


@dataclass(frozen=True)
class ToolRequest:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class Answer:
    text: str
    requests: list[ToolRequest]
    steps: list[dict]  # exactly as received, because Gemini needs them back unchanged


def said(text: str) -> dict:
    """What the shopkeeper said, as Gemini expects it."""
    return {"type": "user_input", "content": [{"type": "text", "text": text}]}


def tool_result(request: ToolRequest, result: str) -> dict:
    return {
        "type": "function_result",
        "name": request.name,
        "call_id": request.id,
        "result": [{"type": "text", "text": result}],
    }


def read_key() -> str:
    """The key from GEMINI_API_KEY, or from the .env file in the project folder."""
    key = os.environ.get("GEMINI_API_KEY", "")
    env_file = settings.PROJECT_DIR / ".env"
    if not key and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "GEMINI_API_KEY":
                key = value.strip().strip("\"'")
    if not key:
        raise AIUnavailable("There is no Gemini key. Put GEMINI_API_KEY=your-key in the .env file.")
    return key


class Gemini:
    def __init__(self, instructions: str, tools: list[dict], client=None, sleep=time.sleep):
        # We do the retries ourselves, so that waits are short and show up in the log.
        self._client = client or genai.Client(
            api_key=read_key(),
            http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)),
        )
        self._instructions = instructions
        self._tools = tools
        self._sleep = sleep

    def answer(self, history: list[dict]) -> Answer:
        """Gemini's next words, its tool requests, or both."""
        problem = ""
        for wait in (*WAITS_SECONDS, None):
            started = time.monotonic()
            try:
                result = self._client.interactions.create(
                    model=MODEL,
                    store=False,
                    system_instruction=self._instructions,
                    tools=self._tools,
                    input=history,
                    generation_config={"thinking_level": THINKING},
                    timeout=TIMEOUT_SECONDS,
                )
            except Exception as error:  # the package has several unrelated error types
                code = getattr(error, "status_code", None)
                problem = f"{type(error).__name__} {code or ''}".strip()
                log.warning("Gemini failed after %.1fs: %s", time.monotonic() - started, problem)
                if code == 429 and "per day" in str(error):
                    raise AIUnavailable(f"Today's free limit for {MODEL} is used up") from None
                if code is not None and code < 500 and code not in (408, 429):
                    log.error("Gemini refused the request: %s", error)
                    break  # trying again won't help, for example with a wrong key
                asked = re.search(r"retry in (\d+)s", str(error))
                if asked and wait is not None:  # the free plan's limit per minute
                    wait = max(wait, int(asked[1]) + 1)
            else:
                answer = _read(result)
                if answer.text or answer.requests:
                    log.debug("Gemini answered in %.1fs", time.monotonic() - started)
                    return answer
                problem = f"empty answer, {result.status}"
                log.warning("Gemini gave no answer: %s %s", result.status, getattr(result, "errors", None))
            if wait is not None:
                self._sleep(wait)
        raise AIUnavailable(f"Gemini didn't answer ({problem})")


def _read(result) -> Answer:
    steps = result.steps or []
    if result.status not in ("completed", "requires_action"):
        return Answer("", [], [])  # failed or cut off, so none of it can be trusted
    requests = [ToolRequest(s.id, s.name, dict(s.arguments or {})) for s in steps if s.type == "function_call"]
    text = " ".join(
        part.text.strip()
        for step in steps if step.type == "model_output"
        for part in step.content or [] if part.type == "text" and part.text
    )
    return Answer(text.strip(), requests, [s.model_dump(exclude_none=True) for s in steps])
