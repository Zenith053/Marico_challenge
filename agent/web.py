"""The call page: today's shops, the live conversation, and the order as it fills in.

Run `python -m agent.web` and open http://127.0.0.1:8000. It uses the practice AI, which sends
nothing anywhere. Run `python -m agent.web --ai gemini` (or another name from ai.MODELS) to talk to
a real AI.

With "Talk instead of typing", Chrome turns speech into text and back. It may use Google's servers
for both, even with the practice AI. `--speech sarvam` or `--speech azure` uses that service instead
(see speech.py), and goes back to Chrome if it can't be used. Sarvam uses paid credit on every call.
"""

import argparse
import asyncio
import json
import logging
import sys
from contextlib import suppress
from datetime import date, datetime
from functools import partial
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from agent.chat import describe
from agent.conversation import CallEnded, Conversation, ToolUse
from agent.ai import MODELS, AIUnavailable
from agent.practice import PracticeAI
from agent.speech import VOICES, Azure, Sarvam, SpeechUnavailable, hints
from sales_brain import logs, settings
from sales_brain.call_list import call_list
from sales_brain.data import Data, DataError, Retailer, load
from sales_brain.database import ERRORS as DATABASE_ERRORS, Row
from sales_brain.share import distributors_shops
from sales_brain.store import Store

PAGE = Path(__file__).with_name("page.html")
SERVICES = {"sarvam": Sarvam, "azure": Azure}
# What to show for a finished call without an order, most important first.
RESULTS = {
    "do_not_call": "Don't call again", "human_request": "Wants a person", "wrong_number": "Wrong number",
    "complaint": "Complaint", "callback": "Call back later", "not_interested": "No order today",
}


class Sentence(BaseModel):
    text: str = Field(min_length=1, max_length=600)
    language: str


def create_app(
    workbook: Data, model: str = "practice", today: date = settings.TODAY, delay: float = 0, speech=None
) -> FastAPI:
    """`model` is "practice" or a name from ai.MODELS. `speech` is a speech service such as
    `Sarvam`. Without one, the page uses Chrome's."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    on_call: set[str] = set()  # shops being called right now, from any browser tab

    async def no_database(_request, _error) -> JSONResponse:
        return JSONResponse({"error": "The database can't be reached"}, status_code=503)

    for error in DATABASE_ERRORS:
        app.add_exception_handler(error, no_database)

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
            "ai": model,
            "speech": speech.name if speech else None,
            "today": rows,
            "all": [_shop(shop) for shop in data.retailers.values() if not shop.do_not_call],
        }

    @app.get("/api/history")
    def history(shop: str | None = None) -> dict:
        """Calls that are over, newest first, with their bills and what was said."""
        store = Store(workbook)
        try:
            calls = store.history(shop, limit=200)
        finally:
            store.close()
        for call in calls:
            known = workbook.retailers.get(call["retailer_id"])
            call["shop"] = _shop(known) if known else {"id": call["retailer_id"], "name": call["retailer_id"], "city": "", "language": ""}
            notes = [note["kind"] for note in call["notes"]]
            call["result"] = _result({
                "status": call["order"] and call["order"]["status"], "total_inr": call["order"] and call["order"]["total_inr"],
                "notes": ",".join(notes), "answered": call["answered"],
            })
            for item in call["order"]["items"] if call["order"] else []:
                product = workbook.products.get(item["sku"])
                item["name"] = f"{product.name} {product.pack_size}" if product else item["sku"]
                item["value_inr"] = item["units"] * item["price_inr"]
        return {"calls": calls}

    @app.post("/api/speak")
    def speak(sentence: Sentence, request: Request) -> Response:
        if not _from_our_page(request.headers):
            return Response(status_code=403)
        if speech is None or sentence.language not in VOICES:
            return Response(status_code=404)
        try:
            return Response(speech.speak(sentence.text, sentence.language), media_type="audio/mpeg")
        except SpeechUnavailable as problem:
            return Response(str(problem), status_code=503)

    @app.websocket("/api/listen")
    async def listen(socket: WebSocket, language: str) -> None:
        """Takes the microphone's sound and sends back the words."""
        if not _from_our_page(socket.headers) or speech is None or language not in VOICES:
            await socket.close(code=1008)
            return
        await socket.accept()
        loop, events = asyncio.get_running_loop(), asyncio.Queue()

        def show(event: dict) -> None:
            with suppress(RuntimeError):  # the page has closed, and so has the loop
                loop.call_soon_threadsafe(events.put_nowait, event)

        async def send_events() -> None:
            while True:
                await socket.send_json(await events.get())

        def on_words(text: str, final: bool, at: int) -> None:
            show({"type": "words", "text": text, "final": final, "at": at})

        def on_problem(text: str) -> None:
            show({"type": "problem", "text": text})

        sender, listener = asyncio.create_task(send_events()), None
        try:
            listener = await asyncio.to_thread(speech.listen, language, hints(workbook, language), on_words, on_problem)
            while True:
                await asyncio.to_thread(listener.hear, await socket.receive_bytes())
        except WebSocketDisconnect:
            pass  # the call is over, or he changed language
        except SpeechUnavailable as problem:
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.send_json({"type": "problem", "text": str(problem)})
        except Exception:
            logging.getLogger("marico.live").exception("listening_failed")
            with suppress(RuntimeError, WebSocketDisconnect):
                await socket.send_json({"type": "problem", "text": f"{speech.name} couldn't start listening"})
        finally:
            sender.cancel()
            if listener:
                Thread(target=listener.close).start()  # can't be cancelled, so it never keeps listening

    @app.websocket("/api/call/{shop_id}")
    async def call(socket: WebSocket, shop_id: str, voice: bool = False) -> None:
        if not _from_our_page(socket.headers):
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

        call_id = f"WEB-{datetime.now():%Y%m%d-%H%M%S-%f}-{shop_id}"
        try:
            store = Store(workbook)
        except DATABASE_ERRORS:
            logs.call_problem(call_id, "database_unreachable")
            await socket.send_json({"type": "refused", "text": "The database can't be reached, so the call can't start"})
            await socket.close()
            return
        # The database, not this server's memory, says who is on a call: there may be several servers.
        if not store.claim(shop_id, call_id):
            store.close()
            await socket.send_json({"type": "refused", "text": "This shop is already on a call"})
            await socket.close()
            return
        on_call.add(shop_id)
        try:
            await _run_call(socket, shop_id, call_id, store, voice)
        except WebSocketDisconnect:
            pass  # he closed the page
        finally:
            on_call.discard(shop_id)
            with suppress(*DATABASE_ERRORS):
                store.release(shop_id, call_id)
            store.close()

    async def _run_call(socket: WebSocket, shop_id: str, call_id: str, store: Store, voice: bool) -> None:
        loop, events = asyncio.get_running_loop(), asyncio.Queue()

        def show(kind: str, **details) -> None:
            """Queue something for the page. Safe to use from the thread the AI runs in."""
            loop.call_soon_threadsafe(events.put_nowait, {"type": kind, **details})

        def on_tool(use: ToolUse) -> None:
            added = use.name in ("set_item", "same_as_last_time") and use.answer["status"] == "ok" and use.answer["units"] > 0
            show(
                "tool", name=use.name, text=describe(use).strip(), order=talk.call.current_order(), notes=talk.call.notes,
                added={"product": use.answer["product"], "units": use.answer["units"]} if added else None,
            )

        try:
            # Only this distributor's shops: they share its stock. Not every shop, which took minutes at 1 lakh.
            distributor = workbook.retailers[shop_id].distributor_id
            data = store.update(workbook, today, [shop.id for shop in distributors_shops(workbook, distributor)])
            ai = PracticeAI(data, shop_id, voice, delay) if model == "practice" else None
            talk = Conversation(
                data, shop_id, call_id, today, ai=ai, store=store, on_tool=on_tool, voice=voice,
                model=model if ai is None else "",
            )
        except (AIUnavailable, ValueError, *DATABASE_ERRORS) as error:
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
            while (message := await _next_message(socket)).get("type") != "hang_up":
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


async def _next_message(socket: WebSocket) -> dict:
    """The page's next message. Anything that isn't a JSON object is ignored, not the end of the call."""
    while True:
        message = await socket.receive()
        if message["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(message.get("code", 1000))
        try:
            parsed = json.loads(message.get("text") or "")
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed


def _from_our_page(headers) -> bool:
    """Other websites open in the same browser must not be able to start calls or use our limits."""
    return urlsplit(headers.get("origin", "")).netloc == headers.get("host")


def _shop(shop: Retailer) -> dict:
    return {"id": shop.id, "name": shop.name, "city": shop.city, "language": shop.language}


def _result(call: Row | dict) -> dict:
    if call["status"] == "confirmed":
        return {"state": "ordered", "note": f"Ordered ₹{call['total_inr']:,}"}
    notes = (call["notes"] or "").split(",")
    note = next((text for kind, text in RESULTS.items() if kind in notes), "No order")
    return {"state": "done", "note": note if call["answered"] else "No answer"}


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agent.web", description="Open the call page.")
    parser.add_argument("--ai", choices=["practice", *MODELS], default="practice",
                        help="practice sends nothing anywhere; the others use your limit or paid credit")
    parser.add_argument("--gemini", action="store_true", help="the same as --ai gemini")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--delay", type=float, default=0, help="seconds the practice AI takes to answer, to try a slow call")
    parser.add_argument("--speech", choices=["chrome", *SERVICES], default="chrome", help="sarvam uses your paid credit, and azure your free limit")
    options = parser.parse_args(arguments)
    model = "gemini" if options.gemini else options.ai
    logs.start(live_mode=True)
    try:
        workbook = load()
        Store(workbook).close()
        speech = SERVICES[options.speech]() if options.speech in SERVICES else None
    except (DataError, OSError, SpeechUnavailable, *DATABASE_ERRORS) as problem:
        print(problem, file=sys.stderr)
        return 1
    print(f"Call page: http://127.0.0.1:{options.port}  (AI: {model}, Ctrl+C stops it)")
    logging.getLogger("uvicorn.error").setLevel(logging.WARNING)
    # Only this computer can open it.
    uvicorn.run(create_app(workbook, model, delay=options.delay, speech=speech), host="127.0.0.1", port=options.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
