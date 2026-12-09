"""One call: passes the shopkeeper's words to the AI, runs its tools, and returns what it says."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from agent import instructions
from agent.ai import DEFAULT, AIUnavailable, connect, said, tool_result
from agent.tools import DECLARATIONS, Toolbox
from sales_brain import logs, settings
from sales_brain.data import Data
from sales_brain.live_call import LiveCall
from sales_brain.store import Store
from sales_brain.suggest import plan

PICKED_UP = "(The shopkeeper has picked up the phone. Start the call.)"
# Gemini ends almost every sentence with "ji", even when told not to.
_JI = re.compile(r"\s+(?:जी|ji)(?=\s*(?:[,.?!।]|$))", re.IGNORECASE)
MOST_ROUNDS = 8  # of tool requests before the AI must speak; more means it is stuck


@dataclass(frozen=True)
class ToolUse:
    name: str
    arguments: dict
    answer: dict


def _ready_reply(requests) -> str:
    """The reply the AI wrote in advance, if it only added items and gave one."""
    if not all(request.name in ("set_item", "same_as_last_time") for request in requests):
        return ""
    return str(requests[-1].arguments.get("say_if_ok") or "").strip()


class CallEnded(Exception):
    """He hung up while the AI was still working on its reply."""


@dataclass
class Reply:
    text: str = ""
    closing: str = ""  # said last, just before hanging up; empty if the call goes on
    tools: list[ToolUse] = field(default_factory=list)


class Conversation:
    def __init__(
        self,
        data: Data,
        retailer_id: str,
        call_id: str,
        today: date = settings.TODAY,
        ai=None,
        store: Store | None = None,
        on_tool: Callable[[ToolUse], None] | None = None,
        voice: bool = False,
        model: str = DEFAULT,
    ):
        """Without a `store`, nothing is remembered after the call. `on_tool` hears about each
        tool as soon as it has run, so that a screen can follow the order live. `model` is a name
        from ai.MODELS, and `ai` an AI that is already connected, such as the practice AI."""
        self.call = LiveCall(data, retailer_id, call_id, today, store)
        self._ai = ai or connect(model, instructions.for_shop(data, retailer_id, today, voice), DECLARATIONS)
        self._toolbox = Toolbox(self.call)
        self._history: list[dict] = []
        self._reply = Reply()
        self._store = store
        self._on_tool = on_tool
        self._answered = False
        self._ended = False
        if store:
            store.start_call(call_id, retailer_id, today, plan(data, retailer_id, today=today).to_save())

    def start(self) -> Reply:
        """The AI's greeting."""
        return self._send(PICKED_UP)

    def say(self, words: str, heard: int | None = None, also_said: str = "") -> Reply:
        """The AI's reply to the shopkeeper.

        If he interrupted, `heard` is how many characters of the last reply had been said for
        certain. `also_said` is what the page said by itself to fill a silence.
        If this raises AIUnavailable, nothing is lost: use `try_again`, or `say` something else.
        """
        if self._store and not self._answered:
            self._store.answered(self.call.call_id)
        self._answered = True
        missed = "" if heard is None else self._reply.text[max(0, heard) :].strip()
        notes = ""
        if missed:
            logs.call_event(self.call.call_id, "interrupted", missed_characters=len(missed))
            notes += f'(They interrupted you. They may not have heard this: "{missed}")\n'
        if also_said:
            notes += f'(They were quiet, so you also said: "{also_said}")\n'
        return self._send(words, missed, also_said, notes)

    def _send(self, words: str, missed: str = "", also_said: str = "", notes: str = "") -> Reply:
        self._toolbox.shopkeeper_spoke(words, missed, also_said)
        self._history.append(said(notes + words))
        self._reply = Reply()
        return self.try_again()

    def _less_ji(self, text: str) -> str:
        """Keep "ji" in the greeting only."""
        return _JI.sub("", text) if self._answered else text

    def hang_up(self) -> None:
        """End the call. If the AI is still working, it can't change the order any more."""
        self._ended = True

    def try_again(self) -> Reply:
        """Ask for the reply again after AIUnavailable. Tools that already ran don't run again."""
        reply = self._reply
        for _ in range(MOST_ROUNDS):
            answer = self._ai.answer(self._history)
            if self._ended:
                raise CallEnded
            self._history += answer.steps
            if not answer.requests:
                reply.text = f"{reply.text} {self._less_ji(answer.text)}".strip()
                return reply
            closing, all_ok = "", True
            for request in answer.requests:
                result = self._toolbox.run(request.name, request.arguments)
                use = ToolUse(request.name, request.arguments, result)
                reply.tools.append(use)
                if self._on_tool:
                    self._on_tool(use)
                self._history.append(tool_result(request, json.dumps(result, ensure_ascii=False)))
                all_ok = all_ok and result["status"] == "ok"
                if request.name == "end_call" and all_ok:
                    closing = self._less_ji(request.arguments["closing_line"].strip())
            ready = _ready_reply(answer.requests) if all_ok else ""
            # Its words along with tools are said only if they all went through, or they could say
            # "added" for something that wasn't. Otherwise it gets the results and replies again.
            if all_ok and not ready:
                reply.text = f"{reply.text} {self._less_ji(answer.text)}".strip()
            if ready:
                # It wrote its reply in advance, and everything went through, so we save a request.
                text = self._less_ji(ready)
                self._history.append({"type": "model_output", "content": [{"type": "text", "text": text}]})
                reply.text = f"{reply.text} {text}".strip()
                return reply
            if closing and all_ok:  # the goodbye has been said, so the AI needn't speak again
                reply.closing = closing
                return reply
        logs.call_event(self.call.call_id, "ai_stuck", rounds=MOST_ROUNDS)
        raise AIUnavailable("The AI kept using tools without replying")
