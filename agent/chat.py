"""Chat with the AI in the terminal. You type as the shopkeeper.

Run `python -m agent.chat R003`, or `python -m agent.chat R003 --ai sarvam` for another AI from
ai.MODELS. Orders and notes are saved, and `python -m sales_brain.store` shows them. Each reply
uses requests to the AI, which are limited or paid.
"""

import json
import sys
from datetime import datetime

from agent.conversation import Conversation, Reply, ToolUse
from agent.ai import DEFAULT, MODELS, AIUnavailable
from sales_brain import logs
from sales_brain.data import DataError
from sales_brain.database import ERRORS as DATABASE_ERRORS
from sales_brain.store import open_store

HANG_UP = "/end"
# The parts of a tool's answer worth showing, and how to say them.
_SHOWN = {
    "product": "{}", "pack_size": "{}", "units": "{} in the order", "heard_units": "heard {}",
    "available_units": "{} available", "suggest_units": "suggest {}", "if_he_asks_units": "{} if he asks",
    "order_total_inr": "total ₹{:,}", "total_inr": "total ₹{:,}", "problem": "{}",
}


def describe(use: ToolUse) -> str:
    """One line on what the AI asked our code for, and what our code answered."""
    asked = ", ".join(f"{key} {value}" for key, value in use.arguments.items())
    facts = [text.format(use.answer[key]) for key, text in _SHOWN.items() if use.answer.get(key) is not None]
    return f"   [{use.name}{': ' if asked else ''}{asked}] -> {' | '.join([use.answer['status'], *facts])}"


def chat(talk: Conversation, ask=input, show=print) -> None:
    """Run the call until he hangs up, then show the order and the notes."""
    shop = talk.call.shop
    show(f"Calling {shop.name}, {shop.city}. Language: {shop.language}.")
    show(f"Type as the shopkeeper. {HANG_UP} hangs up. Lines in [ ] are the tools the AI used.\n")
    try:
        reply = _get(talk.start, talk, ask, show)
        _show_reply(reply, show)
        while not reply.closing and (words := ask("You: ").strip()) != HANG_UP:
            if words:
                reply = _get(lambda: talk.say(words), talk, ask, show)
                _show_reply(reply, show)
    except (EOFError, KeyboardInterrupt):
        show("")
    _show_result(talk, show)


def _get(first_try, talk: Conversation, ask, show) -> Reply:
    """The AI's reply. If it is unavailable, wait for him to press Enter and try again."""
    attempt = first_try
    while True:
        try:
            return attempt()
        except AIUnavailable as problem:
            show(f"\n{problem}.")
            if ask(f"Press Enter to try again, or type {HANG_UP}: ").strip() == HANG_UP:
                raise EOFError from None
            attempt = talk.try_again


def _show_reply(reply: Reply, show) -> None:
    for use in reply.tools:
        show(describe(use))
    show(f"AI:  {f'{reply.text} {reply.closing}'.strip()}\n")


def _show_result(talk: Conversation, show) -> None:
    show("\n--- Call ended ---")
    order, notes = talk.call.confirmed_order, talk.call.notes
    show(f"Order record:\n{_json(order)}" if order else "No order was confirmed.")
    show(f"Notes for the team:\n{_json(notes)}" if notes else "No notes for the team.")


def _json(value) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False)


def _open(shop_id: str, model: str = DEFAULT) -> Conversation:
    data, store = open_store()
    if shop_id not in data.retailers:
        raise ValueError(f"There is no shop {shop_id}")
    return Conversation(data, shop_id, f"CHAT-{datetime.now():%Y%m%d-%H%M%S}", store=store, model=model)


def main(arguments: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if arguments is None else arguments
    model = DEFAULT
    if len(arguments) == 3 and arguments[1] == "--ai" and arguments[2] in MODELS:
        arguments, model = arguments[:1], arguments[2]
    if len(arguments) != 1:
        print(f"Give one shop, for example: python -m agent.chat R003 [--ai {'|'.join(MODELS)}]", file=sys.stderr)
        return 2
    try:
        import readline  # noqa: F401  lets the arrow keys work while typing
    except ImportError:
        pass  # not on Windows
    logs.start(live_mode=True)
    try:
        talk = _open(arguments[0].upper(), model)
    except (AIUnavailable, DataError, OSError, ValueError, *DATABASE_ERRORS) as problem:
        print(problem, file=sys.stderr)
        return 1
    chat(talk)
    return 0


if __name__ == "__main__":
    sys.exit(main())
