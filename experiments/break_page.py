"""Ways to break the call page, with the practice AI only (nothing sent anywhere).

python -m experiments.break_page     (the tests in tests/test_web.py now cover each one)"""

import json
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from agent import web
from sales_brain import settings
from sales_brain.data import load

ORIGIN = {"origin": "http://testserver"}
workbook = load()
results = []


def check(name, work):
    try:
        outcome = work()
    except Exception as error:  # noqa: BLE001
        outcome = f"CRASH {type(error).__name__}: {str(error)[:150]}"
    results.append((name, outcome))
    print(json.dumps({"case": name, "outcome": outcome}, ensure_ascii=False), flush=True)


def first(client, shop="R003", say=None):
    with client.websocket_connect(f"/api/call/{shop}", headers=ORIGIN) as socket:
        news = socket.receive_json()
        if news["type"] != "started":
            return news
        while (news := socket.receive_json())["type"] != "ai":
            pass
        if say is not None:
            socket.send_text(say)
            socket.send_json({"type": "say", "text": "haan bolo"})
            while (news := socket.receive_json())["type"] != "ai":
                pass
            return "ignored; the call went on"
        socket.send_json({"type": "hang_up"})
        while socket.receive_json()["type"] != "ended":
            pass
        return "call made"


folder = Path(tempfile.mkdtemp())
settings.DATABASE = folder / "break.db"

# 1. The database can't be reached.
settings.DATABASE = "mysql://marico:wrong@127.0.0.1:1/marico"
with TestClient(web.create_app(workbook), raise_server_exceptions=False) as client:
    check("database down: today's list", lambda: client.get("/api/shops").status_code)
    check("database down: history", lambda: client.get("/api/history").status_code)
    check("database down: start a call", lambda: first(client))
settings.DATABASE = folder / "break.db"

with TestClient(web.create_app(workbook), raise_server_exceptions=False) as client:
    # 2. A shop that asked never to be called, by its address.
    check("do-not-call shop R001 by its address", lambda: first(client, "R001"))
    # 3. Not JSON at all.
    check("a message that isn't JSON", lambda: first(client, "R003", say="hello {"))

# 4. Two servers share one database and call the same shop.
one, two = TestClient(web.create_app(workbook)), TestClient(web.create_app(workbook))
with one, two:
    def both():
        with one.websocket_connect("/api/call/R004", headers=ORIGIN) as a:
            a.receive_json()
            with two.websocket_connect("/api/call/R004", headers=ORIGIN) as b:
                return f"first: {a.receive_json()['type']}, second: {b.receive_json()['type']}"
    check("two servers call the same shop", both)
