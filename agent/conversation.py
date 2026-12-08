"""One call: passes the shopkeeper's words to the AI, runs its tools, and returns what it says."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from agent import gemini, instructions
from agent.tools import DECLARATIONS, Toolbox
from sales_brain import logs, settings
from sales_brain.data import Data
from sales_brain.live_call import LiveCall
from sales_brain.store import Store
from sales_brain.suggest import plan

PICKED_UP = "(The shopkeeper has picked up the phone. Start the call.)"
MOST_ROUNDS = 8  # of tool requests before the AI must speak; more means it is stuck


@dataclass(frozen=True)
class ToolUse:
    name: str
    arguments: dict
    answer: dict


class CallEnded(Exception):
    """He hung up while the AI was still working on its reply."""


@dataclass
class Reply:
    text: str = ""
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
    ):
        """Without a `store`, nothing is remembered after the call. `on_tool` hears about each
        tool as soon as it has run, so that a screen can follow the order live."""
        self.call = LiveCall(data, retailer_id, call_id, today, store)
        self._ai = ai or gemini.Gemini(instructions.for_shop(data, retailer_id, today, voice), DECLARATIONS)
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

    def say(self, words: str) -> Reply:
        """The AI's reply to the shopkeeper.

        If this raises AIUnavailable, nothing is lost: use `try_again`, or `say` something else.
        """
        if self._store and not self._answered:
            self._store.answered(self.call.call_id)
            self._answered = True
        return self._send(words)

    def _send(self, words: str) -> Reply:
        self._toolbox.shopkeeper_spoke(words)
        self._history.append(gemini.said(words))
        self._reply = Reply()
        return self.try_again()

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
            reply.text = f"{reply.text} {answer.text}".strip()
            if not answer.requests:
                return reply
            for request in answer.requests:
                result = self._toolbox.run(request.name, request.arguments)
                use = ToolUse(request.name, request.arguments, result)
                reply.tools.append(use)
                if self._on_tool:
                    self._on_tool(use)
                self._history.append(gemini.tool_result(request, json.dumps(result, ensure_ascii=False)))
        logs.call_event(self.call.call_id, "ai_stuck", rounds=MOST_ROUNDS)
        raise gemini.AIUnavailable("The AI kept using tools without replying")
