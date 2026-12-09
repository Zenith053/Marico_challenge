"""The scale test again, after the fixes, on SQLite or MySQL. No AI or speech calls.

python -m experiments.scale_after SHOPS sqlite|mysql   -> one JSON line per step
MySQL uses the database marico_scale on the server of MARICO_DATABASE (experiments/mysql_local.sh).
"""

import json
import os
import random
import sys
import threading
import time
from collections import Counter
from datetime import timedelta
from pathlib import Path

from experiments import scale_before as scale  # its memory limit, timer and made-up shops
from experiments.scale_before import TODAY, made_up, one_call, report, timed

from sales_brain import settings
from sales_brain.call_list import call_list
from sales_brain.data import Data, load
from sales_brain.database import Database, wipe
from sales_brain.share import distributors_shops
from sales_brain.store import MYSQL_TABLES, TABLE_ORDER, TABLES, Store
from sales_brain.suggest import plan

rng = random.Random(7)
MYSQL = settings.secret("MARICO_DATABASE").rsplit("/", 1)[0] + "/marico_scale"


def fill(where, data: Data) -> int:
    """A month of calls, every shop about every 14 days, as in scale.py."""
    wipe(where, TABLE_ORDER)
    db = Database(where)
    db.script(db.pick(TABLES, MYSQL_TABLES))
    if db.mysql:
        db.execute("SET FOREIGN_KEY_CHECKS = 0")  # only while filling: every row is made right here
        db.execute("SET unique_checks = 0")
    shops, skus = list(data.retailers), list(data.products)
    per_day, number = max(1, len(shops) // 14), 0
    for back in range(scale.DAYS_OF_CALLS, 0, -1):
        day = (TODAY - timedelta(days=back)).isoformat()
        rows = {table: [] for table in ("calls", "suggestions", "shelf_counts", "orders", "order_items", "follow_ups", "reactions")}
        for shop in rng.sample(shops, per_day):
            number += 1
            call_id = f"C{number:09d}"
            answered = rng.random() < 0.8
            rows["calls"].append((number, call_id, shop, day, int(answered), f"{day}T10:00:00", f"{day}T10:03:00"))
            chosen = rng.sample(skus, 5)
            rows["suggestions"] += [(call_id, sku, "first", 6) for sku in chosen[:3]] + [(call_id, chosen[3], "new", 2)]
            if not answered:
                continue
            rows["shelf_counts"] += [(call_id, sku, rng.randint(0, 5)) for sku in chosen[:2]]
            if rng.random() < 0.6:
                order_id = f"O{number:09d}"
                rows["orders"].append((order_id, call_id, data.retailers[shop].distributor_id, 4000, "confirmed"))
                rows["order_items"] += [(order_id, sku, 6, 100, 1.0) for sku in chosen[:3]]
            if rng.random() < 0.1:
                kind = rng.choice(["callback", "complaint", "not_interested", "human_request"])
                rows["follow_ups"].append((call_id, kind, "made up", day, None))
            if rng.random() < 0.05:
                rows["reactions"].append((call_id, rng.choice(["pleased", "frustrated", "too_many_calls"]), f"words {number}"))
        with db.transaction():
            db.executemany("INSERT INTO calls (number, call_id, retailer_id, day, answered, started_at, ended_at) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?)", rows["calls"])
            db.executemany("INSERT INTO suggestions VALUES (?, ?, ?, ?)", rows["suggestions"])
            db.executemany("INSERT INTO shelf_counts VALUES (?, ?, ?)", rows["shelf_counts"])
            db.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", rows["orders"])
            db.executemany("INSERT INTO order_items VALUES (?, ?, ?, ?, ?)", rows["order_items"])
            db.executemany("INSERT INTO follow_ups (call_id, kind, details, callback_day, callback_time) "
                           "VALUES (?, ?, ?, ?, ?)", rows["follow_ups"])
            db.executemany("INSERT INTO reactions (call_id, mood, words) VALUES (?, ?, ?)", rows["reactions"])
    db.close()
    return number


def at_once(where, data: Data, lines: int, each: int) -> dict:
    shops = list(data.retailers)
    done, failed, slowest = Counter(), Counter(), [0.0]

    def line(number: int) -> None:
        try:
            store = Store(Data({}, {}, {}, {}, []), where)
        except Exception as error:  # noqa: BLE001
            failed[f"could not open: {error}"] += each
            return
        for turn in range(each):
            start = time.perf_counter()
            try:
                one_call(store, data, rng.choice(shops), number * 1000 + turn)
                done["calls"] += 1
            except Exception as error:  # noqa: BLE001
                failed[str(error)[:80]] += 1
            slowest[0] = max(slowest[0], time.perf_counter() - start)
        store.close()

    start = time.perf_counter()
    threads = [threading.Thread(target=line, args=(n,)) for n in range(lines)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    seconds = time.perf_counter() - start
    return {"lines": lines, "saved": done["calls"], "failed": dict(failed),
            "calls_saved_per_second": round(done["calls"] / seconds, 1), "slowest_call_s": round(slowest[0], 2)}


def main() -> None:
    shops, backend = int(sys.argv[1]), sys.argv[2]
    where = MYSQL if backend == "mysql" else f"{scale.OUT}/after_{shops}.db"
    data = timed("make shops in memory", lambda: made_up(load(), shops), shops=shops)
    calls = timed("database: a month of calls", lambda: fill(where, data), shops=shops, backend=backend)
    store = timed("open the database (each call)", lambda: Store(data, where), backend=backend)
    some = rng.sample(list(data.retailers), 5)

    def call_start(shop: str) -> Data:
        distributor = data.retailers[shop].distributor_id
        return store.update(data, TODAY, [s.id for s in distributors_shops(data, distributor)])

    distributors_shops(data, "D00000")  # once, as the page does when it starts
    timed("call start: read his distributor's 500 shops (each of 5)", lambda: [call_start(s) for s in some], calls=calls)
    fresh = call_start(some[0])
    timed("plan for one call (each of 5)", lambda: [plan(fresh, s, today=TODAY) for s in some], shops=shops)
    timed("one call's saves (start, answered, order)", lambda: one_call(store, data, some[0], 1), calls=calls)
    timed("today's calls for the page", lambda: len(store.calls_on(TODAY - timedelta(days=1))), calls=calls)
    timed("history: the latest 200 calls", lambda: len(store.history(limit=200)), calls=calls)
    store.close()
    for lines in (10, 100):
        result = timed(f"{lines} calls at once", lambda: at_once(where, data, lines, 5), backend=backend)
        if result:
            report(f"{lines} calls at once: result", backend=backend, **result)

    # The nightly list, one distributor at a time, so memory stays that of 500 shops.
    store = Store(data, where)
    groups = sorted({shop.distributor_id for shop in data.retailers.values()})

    def one_group(distributor: str):
        members = distributors_shops(data, distributor)
        ids = [shop.id for shop in members]
        part = Data({shop.id: shop for shop in members}, data.products, {i: data.purchases[i] for i in ids}, data.stock, [])
        return call_list(store.update(part, TODAY, ids), TODAY, limit=len(ids))

    sample = groups[:: max(1, len(groups) // 20)][:20]
    started = time.perf_counter()
    timed("nightly list: one distributor (500 shops), 20 of them", lambda: [one_group(d) for d in sample], distributors=len(groups))
    each = (time.perf_counter() - started) / len(sample)
    report("nightly list: all distributors (worked out)", one_process_minutes=round(each * len(groups) / 60, 1),
           twelve_processes_minutes=round(each * len(groups) / 60 / 12, 1))
    timed("nightly full read of every shop at once", lambda: len(store.update(data, TODAY).memory), calls=calls)
    store.close()


if __name__ == "__main__":
    main()
