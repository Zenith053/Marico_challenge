"""How the sales brain behaved with lakhs of made-up shops BEFORE the scale fixes (see Where it breaks.md).
No AI or speech calls. Its numbers in that file came from the code before commit 4d20834; run today,
it measures the fixed code with the old method (the whole history read at every call start).

python -m experiments.scale_before SHOPS     -> one JSON line per step
Each made-up shop is a copy of one of the 100 real shops, with dates and quantities moved a little.
"""

import json
import os
import random
import resource
import signal
import sqlite3
import sys
import threading
import time
from collections import Counter
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from sales_brain import settings
from sales_brain.call_list import call_list
from sales_brain.data import Data, load
from sales_brain.store import TABLES, Store
from sales_brain.suggest import plan

LIMIT_GB = float(os.environ.get("LIMIT_GB", "4.5"))
STEP_SECONDS = int(os.environ.get("STEP_SECONDS", "600"))
SHOPS_PER_DISTRIBUTOR = 500  # our assumption: a distributor serves a few hundred shops
DAYS_OF_CALLS = 30
TODAY = settings.TODAY
OUT = Path(os.environ.get("OUT", "/var/tmp/marico-scale"))  # big files: keep them out of the project

resource.setrlimit(resource.RLIMIT_AS, (int(LIMIT_GB * 2**30),) * 2)
rng = random.Random(7)


def rss_gb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20, 2)


def report(step: str, **details) -> None:
    print(json.dumps({"step": step, **details, "peak_memory_gb": rss_gb()}), flush=True)


class TooSlow(Exception):
    pass


def _alarm(*_):
    raise TooSlow


signal.signal(signal.SIGALRM, _alarm)


def timed(step: str, work, **details):
    """Run one step and report its time, or how it broke."""
    signal.alarm(STEP_SECONDS)
    start = time.perf_counter()
    try:
        result = work()
    except TooSlow:
        report(step, broke=f"still running after {STEP_SECONDS} s", **details)
        return None
    except MemoryError:
        report(step, broke=f"out of memory (limit {LIMIT_GB} GB)", **details)
        return None
    except sqlite3.OperationalError as error:
        report(step, broke=f"database: {error}", **details)
        return None
    finally:
        signal.alarm(0)
    report(step, seconds=round(time.perf_counter() - start, 3), **details)
    return result


def made_up(real: Data, shops: int) -> Data:
    """`shops` copies of the real ones, spread over a distributor per 500 shops."""
    templates = list(real.retailers.values())
    distributors = max(1, shops // SHOPS_PER_DISTRIBUTOR)
    real_distributors = sorted({shop.distributor_id for shop in templates})
    retailers, purchases, stock = {}, {}, {}
    for number in range(distributors):
        model = real_distributors[number % len(real_distributors)]
        for sku in real.products:
            # The real ones serve 10 shops each, so scale the stock to 500.
            stock[f"D{number:05d}", sku] = real.stock[model, sku] * SHOPS_PER_DISTRIBUTOR // 10
    for number in range(shops):
        model = templates[number % len(templates)]
        shop_id = f"R{number:07d}"
        retailers[shop_id] = replace(model, id=shop_id, distributor_id=f"D{number % distributors:05d}")
        shift = timedelta(days=rng.randint(-4, 4))
        purchases[shop_id] = [
            replace(p, retailer_id=shop_id, order_date=p.order_date + shift,
                    last_quantity=max(1, p.last_quantity + rng.randint(-2, 2)))
            for p in real.purchases[model.id]
        ]
    return Data(retailers, real.products, purchases, stock, real.scenarios)


def fill_database(path: Path, data: Data) -> int:
    """A month of calls: every shop about every 14 days. Returns how many calls."""
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path, isolation_level=None)
    db.executescript(TABLES)
    db.execute("PRAGMA journal_mode = WAL")
    shops = list(data.retailers)
    skus = list(data.products)
    per_day = max(1, len(shops) // 14)
    number = 0
    db.execute("BEGIN")
    for back in range(DAYS_OF_CALLS, 0, -1):
        day = (TODAY - timedelta(days=back)).isoformat()
        calls, suggestions, counts, orders, items, notes, moods = [], [], [], [], [], [], []
        for shop in rng.sample(shops, per_day):
            number += 1
            call_id = f"C{number:09d}"
            answered = rng.random() < 0.8
            calls.append((number, call_id, shop, day, int(answered)))
            chosen = rng.sample(skus, 5)
            suggestions += [(call_id, sku, "low", 6) for sku in chosen[:3]] + [(call_id, chosen[3], "new", 2)]
            if not answered:
                continue
            counts += [(call_id, sku, rng.randint(0, 5)) for sku in chosen[:2]]
            if rng.random() < 0.6:
                order_id = f"O{number:09d}"
                orders.append((order_id, call_id, data.retailers[shop].distributor_id, 4000, "confirmed"))
                items += [(order_id, sku, 6, 100, 1.0) for sku in chosen[:3]]
            if rng.random() < 0.1:
                kind = rng.choice(["callback", "complaint", "not_interested", "human_request"])
                notes.append((call_id, kind, "made up", day, None))
            if rng.random() < 0.05:
                moods.append((call_id, rng.choice(["pleased", "frustrated", "too_many_calls"]), f"words {number}"))
        db.executemany("INSERT INTO calls (number, call_id, retailer_id, day, answered) VALUES (?, ?, ?, ?, ?)", calls)
        db.executemany("INSERT INTO suggestions VALUES (?, ?, ?, ?)", suggestions)
        db.executemany("INSERT INTO shelf_counts VALUES (?, ?, ?)", counts)
        db.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", orders)
        db.executemany("INSERT INTO order_items VALUES (?, ?, ?, ?, ?)", items)
        db.executemany(
            "INSERT INTO follow_ups (call_id, kind, details, callback_day, callback_time) VALUES (?, ?, ?, ?, ?)", notes)
        db.executemany("INSERT INTO reactions (call_id, mood, words) VALUES (?, ?, ?)", moods)
    db.execute("COMMIT")
    db.close()
    return number


def one_call(store: Store, data: Data, shop_id: str, number: int) -> None:
    """What the database does for one call: start, answered, order."""
    call_id = f"T{number:09d}-{shop_id}"
    store.start_call(call_id, shop_id, TODAY, [("P001", "low", 6)])
    store.answered(call_id)
    distributor = data.retailers[shop_id].distributor_id
    store.save_order(
        {"order_id": f"OT{call_id}", "call_id": call_id, "distributor_id": distributor, "total_inr": 600,
         "confirmation_status": "confirmed", "items": [{"sku": "P001", "units": 1, "price_inr": 100}]},
        {"P001": 2.0},
    )


def calls_at_once(path: Path, data: Data, lines: int, each: int) -> dict:
    """`lines` calls going on together, each saving `each` calls' worth, like many phone lines."""
    shops = list(data.retailers)
    done, failed, slowest = Counter(), Counter(), [0.0]

    def line(number: int) -> None:
        try:
            store = Store(Data({}, {}, {}, {}, []), path)
        except sqlite3.OperationalError as error:
            failed["could not open: " + str(error)] += each
            return
        for turn in range(each):
            start = time.perf_counter()
            try:
                one_call(store, data, rng.choice(shops), number * 1000 + turn)
                done["calls"] += 1
            except sqlite3.OperationalError as error:
                failed[str(error)] += 1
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
    shops = int(sys.argv[1])
    real = load()
    data = timed("make shops in memory", lambda: made_up(real, shops), shops=shops)
    if data is None:
        return
    report("size", shops=shops, distributors=len({s.distributor_id for s in data.retailers.values()}),
           purchase_rows=sum(len(p) for p in data.purchases.values()))

    # The daily list, over every shop, without a database (a fresh start).
    timed("daily call list (no history)", lambda: call_list(data, TODAY, limit=shops // 14), shops=shops)

    # One call's plan: fair shares + similar shops + shelf, for three shops.
    some = rng.sample(list(data.retailers), 3)
    timed("plan for one call (each of 3)", lambda: [plan(data, shop, today=TODAY) for shop in some], shops=shops)

    path = OUT / f"scale_{shops}.db"
    calls = timed("database: a month of calls", lambda: fill_database(path, data), shops=shops)
    if calls is None:
        return
    report("database size", calls=calls, megabytes=round(path.stat().st_size / 2**20))
    store = Store(data, path)
    merged = timed("merge history into data (each call start)", lambda: store.update(data, TODAY), calls=calls)
    timed("one call's saves (start, answered, order)", lambda: one_call(store, data, some[0], 1), calls=calls)
    timed("today's calls for the page", lambda: len(store.calls_on(TODAY - timedelta(days=1))), calls=calls)
    if merged is not None:
        timed("daily call list (with history)", lambda: call_list(merged, TODAY, limit=shops // 14), shops=shops)
    store.close()
    for lines in (10, 100):
        result = timed(f"{lines} calls at once", lambda: calls_at_once(path, data, lines, 5))
        if result:
            report(f"{lines} calls at once: result", **result)


if __name__ == "__main__":
    main()
