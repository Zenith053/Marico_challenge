"""The call page: today's shops, the live conversation, and the order as it fills in.

Run `python -m agent.web` and open http://127.0.0.1:8000. It uses the practice AI, which doesn't
use Gemini. Run `python -m agent.web --gemini` to talk to the real AI.

With "Talk instead of typing", Chrome turns speech into text and back. It may use Google's servers
for both, even with the practice AI.
"""

import argparse
import asyncio
import logging
import sqlite3
import sys
from contextlib import suppress
from datetime import date, datetime
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse

from agent.chat import describe
from agent.conversation import CallEnded, Conversation, ToolUse
from agent.gemini import AIUnavailable
from agent.practice import PracticeAI
from sales_brain import logs, settings
from sales_brain.call_list import call_list
from sales_brain.data import Data, DataError, Retailer, load
from sales_brain.store import Store

PAGE = Path(__file__).with_name("page.html")
# What to show for a finished call without an order, most important first.
RESULTS = {
    "do_not_call": "Don't call again", "human_request": "Wants a person", "wrong_number": "Wrong number",
    "complaint": "Complaint", "callback": "Call back later", "not_interested": "No order today",
}


def create_app(workbook: Data, use_gemini: bool = False, today: date = settings.TODAY, delay: float = 0) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    on_call: set[str] = set()  # shops being called right now, from any browser tab

    @app.get("/")
    def page() -> FileResponse:
        return FileResponse(PAGE)

    @app.get("/api/shops")
    def shops() -> dict:
        store = Store(workbook)
        try:
            data = store.update(workbook, today)
            made = {call["retailer_id"]: call for call in store.calls_on(today)}
        finally:
            store.close()
        left = max(0, settings.CALLS_PER_DAY - len(made))
        due = {call.shop.id: call for call in call_list(data, today, left).today}
        rows = []
        for shop_id in [*on_call, *due, *made]:
            if shop_id in (row["id"] for row in rows):
                continue
            row = _shop(data.retailers[shop_id]) | {"state": "waiting", "note": ""}
            if shop_id in on_call:
                row["state"] = "calling"
            elif shop_id in due:
                call = due[shop_id]
                row["note"] = f"{call.start:%H:%M}, {call.reasons[0].value}"
            else:
                row |= _result(made[shop_id])
            rows.append(row)
        return {
            "day": f"{today:%d %b %Y}",
            "ai": "gemini" if use_gemini else "practice",
            "today": rows,
            "all": [_shop(shop) for shop in data.retailers.values() if not shop.do_not_call],
        }

    @app.websocket("/api/call/{shop_id}")
    async def call(socket: WebSocket, shop_id: str, voice: bool = False) -> None:
        # Other websites open in the same browser must not be able to start calls.
        if urlsplit(socket.headers.get("origin", "")).netloc != socket.headers.get("host"):
            await socket.close(code=1008)
            return
        await socket.accept()
        problem = None
        if shop_id not in workbook.retailers:
            problem = f"There is no shop {shop_id}"
        elif shop_id in on_call:
            problem = "This shop is already on a call"
        if problem:
            await socket.send_json({"type": "refused", "text": problem})
            await socket.close()
            return

        on_call.add(shop_id)
        store = Store(workbook)
        try:
            await _run_call(socket, shop_id, store, voice)
        except WebSocketDisconnect:
            pass  # he closed the page
        finally:
            on_call.discard(shop_id)
            store.close()

    async def _run_call(socket: WebSocket, shop_id: str, store: Store, voice: bool) -> None:
        loop, events = asyncio.get_running_loop(), asyncio.Queue()

        def show(kind: str, **details) -> None:
            """Queue something for the page. Safe to use from the thread the AI runs in."""
            loop.call_soon_threadsafe(events.put_nowait, {"type": kind, **details})

        def on_tool(use: ToolUse) -> None:
            show("tool", name=use.name, text=describe(use).strip(), order=talk.call.current_order(), notes=talk.call.notes)

        call_id = f"WEB-{datetime.now():%Y%m%d-%H%M%S-%f}-{shop_id}"
        try:
            data = store.update(workbook, today)
            ai = None if use_gemini else PracticeAI(data, shop_id, voice, delay)
            talk = Conversation(data, shop_id, call_id, today, ai=ai, store=store, on_tool=on_tool, voice=voice)
        except (AIUnavailable, ValueError, sqlite3.Error) as error:
            await socket.send_json({"type": "refused", "text": str(error)})
            await socket.close()
            return

        def reply_to(step) -> dict | None:
            try:
                reply = step()
                reading = any(use.name == "read_order" and use.answer["status"] == "ok" for use in reply.tools)
                return {"type": "ai", "text": reply.text, "reading": reading, "closing": reply.closing}
            except CallEnded:
                return None
            except AIUnavailable as error:
                return {"type": "problem", "text": str(error)}
            except Exception:
                logs.call_problem(call_id, "turn_failed")
                return {"type": "problem", "text": "Something went wrong"}

        async def take_turn(step) -> None:
            reply = await asyncio.to_thread(reply_to, step)
            # Nothing may be awaited after this: the turn must be over before he sees the reply,
            # or a quick answer would be ignored.
            if reply:
                events.put_nowait(reply)

        async def send_events() -> None:
            while True:
                await socket.send_json(await events.get())

        show("started", shop=_shop(talk.call.shop), order=talk.call.current_order())
        sender = asyncio.create_task(send_events())
        turn = asyncio.create_task(take_turn(talk.start))
        try:
            while (message := await socket.receive_json()).get("type") != "hang_up":
                if not turn.done():
                    continue  # the page waits for the reply before sending more
                words = " ".join(str(message.get("text", "")).split())[:1000]
                if message.get("type") == "say" and words:
                    heard = message.get("heard")  # only if he interrupted
                    heard = heard if type(heard) is int else None
                    also_said = " ".join(str(message.get("also_said") or "").split())[:500]
                    turn = asyncio.create_task(take_turn(partial(talk.say, words, heard, also_said)))
                elif message.get("type") == "try_again":
                    turn = asyncio.create_task(take_turn(talk.try_again))
            talk.hang_up()
            why = message.get("why")
            logs.call_event(call_id, "call_ended", why=why if why in ("finished", "silent") else "hung_up")
            sender.cancel()
            await socket.send_json({"type": "ended", "order": talk.call.confirmed_order, "notes": talk.call.notes})
            await socket.close()
        finally:
            talk.hang_up()
            sender.cancel()
            on_call.discard(shop_id)
            with suppress(asyncio.CancelledError):
                await turn  # the database must stay open until the last turn has finished

    return app


def _shop(shop: Retailer) -> dict:
    return {"id": shop.id, "name": shop.name, "city": shop.city, "language": shop.language}


def _result(call: sqlite3.Row) -> dict:
    if call["status"] == "confirmed":
        return {"state": "ordered", "note": f"Ordered ₹{call['total_inr']:,}"}
    notes = (call["notes"] or "").split(",")
    note = next((text for kind, text in RESULTS.items() if kind in notes), "No order")
    return {"state": "done", "note": note if call["answered"] else "No answer"}


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agent.web", description="Open the call page.")
    parser.add_argument("--gemini", action="store_true", help="use the real AI, which uses your Gemini limit")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--delay", type=float, default=0, help="seconds the practice AI takes to answer, to try a slow call")
    options = parser.parse_args(arguments)
    logs.start(live_mode=True)
    try:
        workbook = load()
        Store(workbook).close()
    except (DataError, OSError, sqlite3.Error) as problem:
        print(problem, file=sys.stderr)
        return 1
    print(f"Call page: http://127.0.0.1:{options.port}  ({'Gemini' if options.gemini else 'practice AI'}, Ctrl+C stops it)")
    logging.getLogger("uvicorn.error").setLevel(logging.WARNING)
    # Only this computer can open it.
    uvicorn.run(create_app(workbook, options.gemini, delay=options.delay), host="127.0.0.1", port=options.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
