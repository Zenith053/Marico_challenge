"""Remembers what happens on calls, in a SQLite database (decision 7).

The workbook is the starting point and never changes. The database holds only what happened
after it. `Store.update` puts the two together, so the rest of the sales brain always works
with the latest stock, orders and requests.

Run `python -m sales_brain.store` to see what is saved, `... store done 3` when the team has
dealt with follow-up 3, `... store stock D001 P012 40` when a distributor's stock changes, or
`... store reset` to delete it all and start from the workbook.
"""

import sqlite3
import sys
from collections import defaultdict
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, time
from pathlib import Path

from sales_brain import logs, settings
from sales_brain.data import Callback, Data, DataError, Memory, Missed, Purchase, Reaction, load

log = logs.build.getChild("store")

TABLES = """
CREATE TABLE IF NOT EXISTS stock (
    distributor_id TEXT, sku TEXT, units INTEGER NOT NULL CHECK (units >= 0),
    PRIMARY KEY (distributor_id, sku)
);
CREATE TABLE IF NOT EXISTS calls (
    number INTEGER PRIMARY KEY, call_id TEXT UNIQUE NOT NULL, retailer_id TEXT NOT NULL,
    day TEXT NOT NULL, answered INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS suggestions (  -- what we planned to bring up
    call_id TEXT NOT NULL REFERENCES calls (call_id), sku TEXT, kind TEXT NOT NULL, units INTEGER NOT NULL,
    PRIMARY KEY (call_id, sku)
);
CREATE TABLE IF NOT EXISTS shelf_counts (  -- what he said is left
    call_id TEXT NOT NULL REFERENCES calls (call_id), sku TEXT, units_left INTEGER NOT NULL,
    PRIMARY KEY (call_id, sku)
);
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY, call_id TEXT UNIQUE NOT NULL REFERENCES calls (call_id),
    distributor_id TEXT NOT NULL, total_inr INTEGER NOT NULL, status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS order_items (
    order_id TEXT REFERENCES orders (order_id), sku TEXT, units INTEGER NOT NULL,
    price_inr INTEGER NOT NULL, left_before REAL NOT NULL,  -- on his shelf when he ordered
    PRIMARY KEY (order_id, sku)
);
CREATE TABLE IF NOT EXISTS follow_ups (
    id INTEGER PRIMARY KEY, call_id TEXT NOT NULL REFERENCES calls (call_id), kind TEXT NOT NULL,
    details TEXT NOT NULL, callback_day TEXT, callback_time TEXT, done INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS trial_results (  -- how a product he tried is selling
    call_id TEXT REFERENCES calls (call_id), sku TEXT, result TEXT NOT NULL,
    PRIMARY KEY (call_id, sku)
);
CREATE TABLE IF NOT EXISTS missed (  -- what he asked for when there wasn't enough
    call_id TEXT NOT NULL REFERENCES calls (call_id), sku TEXT, wanted INTEGER,  -- empty if he gave no number
    PRIMARY KEY (call_id, sku)
);
CREATE TABLE IF NOT EXISTS reactions (
    id INTEGER PRIMARY KEY, call_id TEXT NOT NULL REFERENCES calls (call_id), mood TEXT NOT NULL,
    words TEXT NOT NULL, UNIQUE (call_id, words)
);
"""

# A later note of these kinds replaces the earlier one from the same call.
ONE_PER_CALL = ("callback", "human_request")
ON_HOLD = {
    "wrong_number": "the number is wrong",
    "human_request": "he asked for a person to call",
}


class Store:
    def __init__(self, data: Data, path: Path | None = None):
        """Open the database, creating it from the workbook's stock the first time."""
        # The call page may use one connection from several threads, but only one at a time.
        self._db = sqlite3.connect(path or settings.DATABASE, isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.executescript(TABLES)
        with self._together():
            self._db.executemany(
                "INSERT OR IGNORE INTO stock VALUES (?, ?, ?)",
                [(distributor, sku, units) for (distributor, sku), units in data.stock.items()],
            )

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _together(self):
        """Save everything inside, or nothing if something fails. Other calls wait their turn."""
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    # Saving

    def start_call(
        self, call_id: str, retailer_id: str, day: date, suggestions: Iterable[tuple[str, str, int]] = ()
    ) -> None:
        """Record a call and what we plan to bring up (see `Plan.to_save`)."""
        with self._together():
            self._db.execute(
                "INSERT INTO calls (call_id, retailer_id, day) VALUES (?, ?, ?)",
                (call_id, retailer_id, day.isoformat()),
            )
            self._db.executemany(
                "INSERT INTO suggestions VALUES (?, ?, ?, ?)", [(call_id, *s) for s in suggestions]
            )

    def answered(self, call_id: str) -> None:
        """He picked up and spoke, so any callback he was waiting for is done."""
        with self._together():
            self._db.execute("UPDATE calls SET answered = 1 WHERE call_id = ?", (call_id,))
            self._db.execute(
                """UPDATE follow_ups SET done = 1 WHERE kind = 'callback' AND call_id IN (
                       SELECT old.call_id FROM calls old JOIN calls new USING (retailer_id)
                       WHERE new.call_id = ? AND old.number < new.number)""",
                (call_id,),
            )

    def save_count(self, call_id: str, sku: str, units_left: int) -> None:
        self._db.execute("INSERT OR REPLACE INTO shelf_counts VALUES (?, ?, ?)", (call_id, sku, units_left))

    def save_trial_result(self, call_id: str, sku: str, result: str) -> None:
        self._db.execute("INSERT OR REPLACE INTO trial_results VALUES (?, ?, ?)", (call_id, sku, result))

    def save_missed(self, call_id: str, sku: str, wanted: int | None) -> None:
        self._db.execute(
            """INSERT INTO missed VALUES (?, ?, ?)
               ON CONFLICT DO UPDATE SET wanted = COALESCE(excluded.wanted, wanted)""",
            (call_id, sku, wanted),
        )

    def forget_suggestion(self, call_id: str, sku: str) -> None:
        """We planned to bring it up but didn't, so it mustn't count as turned down."""
        self._db.execute("DELETE FROM suggestions WHERE call_id = ? AND sku = ?", (call_id, sku))

    def forget_missed(self, call_id: str, sku: str) -> None:
        self._db.execute("DELETE FROM missed WHERE call_id = ? AND sku = ?", (call_id, sku))

    def save_reaction(self, call_id: str, mood: str, words: str) -> None:
        self._db.execute(
            """INSERT INTO reactions (call_id, mood, words) VALUES (?, ?, ?)
               ON CONFLICT DO UPDATE SET mood = excluded.mood""",
            (call_id, mood, words),
        )

    def set_stock(self, distributor_id: str, sku: str, units: int) -> bool:
        """The distributor told us what it has now. False if we don't know the distributor or product."""
        changed = self._db.execute(
            "UPDATE stock SET units = ? WHERE distributor_id = ? AND sku = ?", (units, distributor_id, sku)
        )
        return changed.rowcount == 1

    def save_note(self, note: dict) -> None:
        with self._together():
            if note["kind"] in ONE_PER_CALL:
                self._db.execute(
                    "DELETE FROM follow_ups WHERE call_id = ? AND kind = ?", (note["call_id"], note["kind"])
                )
            self._db.execute(
                "INSERT INTO follow_ups (call_id, kind, details, callback_day, callback_time) VALUES (?, ?, ?, ?, ?)",
                (note["call_id"], note["kind"], note["details"], note["callback_day"], note["callback_time"]),
            )

    def save_order(self, order: dict, left_before: dict[str, float]) -> list[str]:
        """Save a confirmed or changed order and take it out of stock, all together.

        Returns the SKUs that no longer have enough stock. If there are any, nothing is saved.
        """
        order_id, distributor = order["order_id"], order["distributor_id"]
        new = {item["sku"]: item for item in order["items"]}
        with self._together():
            old = {
                row["sku"]: row["units"]
                for row in self._db.execute("SELECT sku, units FROM order_items WHERE order_id = ?", (order_id,))
            }
            more = {sku: (new[sku]["units"] if sku in new else 0) - old.get(sku, 0) for sku in new | old}
            short = [sku for sku, units in more.items() if units > self.stock(distributor, sku)]
            if short:
                return short
            self._db.executemany(
                "UPDATE stock SET units = units - ? WHERE distributor_id = ? AND sku = ?",
                [(units, distributor, sku) for sku, units in more.items()],
            )
            self._db.execute("DELETE FROM order_items WHERE order_id = ?", (order_id,))
            self._db.execute(
                """INSERT INTO orders VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT (order_id) DO UPDATE SET total_inr = excluded.total_inr, status = excluded.status""",
                (order_id, order["call_id"], distributor, order["total_inr"], order["confirmation_status"]),
            )
            self._db.executemany(
                "INSERT INTO order_items VALUES (?, ?, ?, ?, ?)",
                [(order_id, sku, i["units"], i["price_inr"], left_before[sku]) for sku, i in new.items()],
            )
        return []

    def mark_done(self, follow_up_id: int) -> bool:
        """The team has dealt with it. False if there is no such open follow-up."""
        changed = self._db.execute("UPDATE follow_ups SET done = 1 WHERE id = ? AND done = 0", (follow_up_id,))
        return changed.rowcount == 1

    # Reading

    def stock(self, distributor_id: str, sku: str) -> int:
        row = self._db.execute(
            "SELECT units FROM stock WHERE distributor_id = ? AND sku = ?", (distributor_id, sku)
        ).fetchone()
        return row["units"]

    def update(self, data: Data, today: date = settings.TODAY) -> Data:
        """The workbook's data with everything that has happened since."""
        stock = {(r["distributor_id"], r["sku"]): r["units"] for r in self._db.execute("SELECT * FROM stock")}
        purchases, trials = self._purchases(data, today)
        blocked = {r["retailer_id"] for r in self._notes("do_not_call")}
        return replace(
            data,
            stock=data.stock | stock,
            purchases=data.purchases | purchases,
            retailers={
                shop.id: replace(shop, do_not_call=True) if shop.id in blocked else shop
                for shop in data.retailers.values()
            },
            memory=self._memory(trials, today),
        )

    def _purchases(self, data: Data, today: date) -> tuple[dict[str, list[Purchase]], dict[str, str]]:
        """Each shop's updated history, and the product it is trying, if any."""
        # Within one call he tells us what is left before he orders, so counts come first.
        events = self._db.execute(
            """SELECT c.number, c.retailer_id, c.day, 0 AS is_order, s.sku, s.units_left AS units, 0 AS left_before
                 FROM shelf_counts s JOIN calls c USING (call_id)
               UNION ALL
               SELECT c.number, c.retailer_id, c.day, 1, i.sku, i.units, i.left_before
                 FROM order_items i JOIN orders o USING (order_id) JOIN calls c USING (call_id)
               ORDER BY 1, 4, 5"""
        ).fetchall()
        history: dict[str, dict[str, Purchase]] = {}
        first_orders: dict[tuple[str, str], list[tuple[date, int]]] = defaultdict(list)
        for event in events:
            shop, sku, day = event["retailer_id"], event["sku"], date.fromisoformat(event["day"])
            mine = history.setdefault(shop, {p.sku: p for p in data.purchases[shop]})
            before = mine.get(sku)
            if not event["is_order"]:
                if before:
                    mine[sku] = replace(before, shelf_units=event["units"], shelf_date=day)
                continue
            average = before.monthly_average if before else 0
            if before is None or (shop, sku) in first_orders:  # not in the workbook
                first_orders[shop, sku].append((day, event["units"]))
                average = _average(first_orders[shop, sku])
            mine[sku] = Purchase(
                retailer_id=shop,
                sku=sku,
                order_date=day,
                last_quantity=event["units"],
                previous_quantity=before.last_quantity if before else 0,
                monthly_average=average,
                days_since=(today - day).days,
                shelf_units=event["left_before"] + event["units"],
                shelf_date=day,
            )

        settled = {
            (r["retailer_id"], r["sku"])
            for r in self._db.execute(
                "SELECT retailer_id, sku FROM trial_results JOIN calls USING (call_id) WHERE result != 'too_early'"
            )
        }
        trials = {
            shop: sku for (shop, sku), orders in first_orders.items()
            if len({day for day, _ in orders}) == 1 and (shop, sku) not in settled
        }
        return {shop: list(mine.values()) for shop, mine in history.items()}, trials

    def _memory(self, trials: dict[str, str], today: date) -> dict[str, Memory]:
        calls = defaultdict(list)  # answered calls by shop, oldest first
        for row in self._db.execute(
            """SELECT c.*, o.status, EXISTS (
                   SELECT 1 FROM follow_ups f WHERE f.call_id = c.call_id AND f.kind = 'not_interested') AS said_no
               FROM calls c LEFT JOIN orders o USING (call_id) WHERE answered = 1 ORDER BY number"""
        ):
            calls[row["retailer_id"]].append(row)
        callbacks = {r["retailer_id"]: r for r in self._notes("callback")}
        complaints = defaultdict(list)
        for row in self._notes("complaint"):
            complaints[row["retailer_id"]].append((date.fromisoformat(row["day"]), row["details"]))
        on_hold = {r["retailer_id"]: reason for kind, reason in ON_HOLD.items() for r in self._notes(kind)}

        reactions, annoyed = defaultdict(list), set()
        for row in self._db.execute("SELECT * FROM reactions JOIN calls USING (call_id) ORDER BY id"):
            day = date.fromisoformat(row["day"])
            if row["mood"] == "too_many_calls":
                annoyed.add(row["call_id"])
            if (today - day).days <= settings.REMEMBER_DAYS:
                reactions[row["retailer_id"]].append(Reaction(day, row["mood"], row["words"]))

        memory = {}
        for shop in calls.keys() | callbacks.keys() | complaints.keys() | on_hold.keys():
            last = calls[shop][-1] if calls[shop] else None
            last_day = date.fromisoformat(last["day"]) if last else None
            callback = callbacks.get(shop)
            memory[shop] = Memory(
                last_call=last_day,
                no_order=last_day if last and last["status"] != "confirmed" else None,
                calls_without_order=_without_order(calls[shop]),
                said_no=last_day if last and last["said_no"] and last["status"] != "confirmed" else None,
                callback=callback and Callback(
                    date.fromisoformat(callback["callback_day"]),
                    time.fromisoformat(callback["callback_time"]) if callback["callback_time"] else None,
                ),
                on_hold=on_hold.get(shop),
                complaints=tuple(complaints[shop]),
                trial=trials.get(shop),
                refused=self._refused(calls[shop][-settings.CALLS_AFTER_REFUSAL :]),
                not_taken=self._not_taken(calls[shop]),
                missed=self._missed(calls[shop], today),
                reactions=tuple(reactions[shop][-3:]),
                fewer_calls=_steps(calls[shop], annoyed),
            )
        return memory

    def _notes(self, kind: str) -> list[sqlite3.Row]:
        """Open follow-ups of one kind, oldest first. A request not to be called never closes."""
        return self._db.execute(
            """SELECT f.*, c.retailer_id, c.day FROM follow_ups f JOIN calls c USING (call_id)
               WHERE kind = ? AND (done = 0 OR kind = 'do_not_call') ORDER BY f.id""",
            (kind,),
        ).fetchall()

    def _refused(self, calls: list[sqlite3.Row]) -> frozenset[str]:
        """New products he didn't take. We offer one on every order call, so if he ordered
        without it, he didn't want it."""
        refused = set()
        for call in calls:
            if call["status"] == "confirmed":
                refused |= {
                    row["sku"] for row in self._db.execute(
                        """SELECT sku FROM suggestions WHERE call_id = :call AND kind = 'new' AND sku NOT IN (
                               SELECT sku FROM order_items JOIN orders USING (order_id) WHERE call_id = :call)""",
                        {"call": call["call_id"]},
                    )
                }
        return frozenset(refused)

    def _not_taken(self, calls: list[sqlite3.Row]) -> dict[str, date]:
        """Products we planned to bring up on an order call that he left out, until he orders them."""
        not_taken = {}
        for call in calls:
            if call["status"] != "confirmed":
                continue
            ordered = {
                row["sku"] for row in self._db.execute(
                    "SELECT sku FROM order_items JOIN orders USING (order_id) WHERE call_id = ?", (call["call_id"],)
                )
            }
            for row in self._db.execute("SELECT sku FROM suggestions WHERE call_id = ?", (call["call_id"],)):
                not_taken[row["sku"]] = date.fromisoformat(call["day"])
            for sku in ordered:
                not_taken.pop(sku, None)
        return not_taken

    def _missed(self, calls: list[sqlite3.Row], today: date) -> dict[str, Missed]:
        """What he couldn't get, until he orders it or turns it down when it is back."""
        missed = {}
        for call in calls:
            day = date.fromisoformat(call["day"])
            ordered = {
                row["sku"]: row["units"] for row in self._db.execute(
                    "SELECT sku, units FROM order_items JOIN orders USING (order_id) WHERE call_id = ?", (call["call_id"],)
                )
            }
            settled = set(ordered)
            if call["status"] == "confirmed" or call["said_no"]:
                settled |= {
                    row["sku"] for row in self._db.execute(
                        "SELECT sku FROM suggestions WHERE call_id = ? AND kind = 'back'", (call["call_id"],)
                    )
                }
            for sku in settled:
                missed.pop(sku, None)
            for row in self._db.execute("SELECT * FROM missed WHERE call_id = ?", (call["call_id"],)):
                got = ordered.get(row["sku"], 0)
                if row["wanted"] is None or got < row["wanted"]:
                    missed[row["sku"]] = Missed(day, row["wanted"], got)
        return {sku: m for sku, m in missed.items() if (today - m.day).days <= settings.REMEMBER_DAYS}

    def calls_on(self, day: date) -> list[sqlite3.Row]:
        """Each call made that day, with its order and the kinds of notes taken, oldest first."""
        return self._db.execute(
            """SELECT c.*, o.status, o.total_inr, (
                   SELECT group_concat(kind) FROM follow_ups f WHERE f.call_id = c.call_id) AS notes
               FROM calls c LEFT JOIN orders o USING (call_id) WHERE c.day = ? ORDER BY c.number""",
            (day.isoformat(),),
        ).fetchall()

    def orders(self) -> list[sqlite3.Row]:
        return self._db.execute(
            """SELECT o.*, c.retailer_id, c.day, group_concat(i.sku || ' x ' || i.units, ', ') AS items
               FROM orders o JOIN calls c USING (call_id) LEFT JOIN order_items i USING (order_id)
               GROUP BY order_id ORDER BY c.number"""
        ).fetchall()

    def follow_ups(self) -> list[sqlite3.Row]:
        return self._db.execute(
            """SELECT f.*, c.retailer_id, c.day FROM follow_ups f JOIN calls c USING (call_id)
               WHERE done = 0 AND kind != 'not_interested' ORDER BY f.id"""
        ).fetchall()


def _without_order(calls: list[sqlite3.Row]) -> int:
    """How many of the latest calls in a row ended without an order."""
    return next((n for n, call in enumerate(reversed(calls)) if call["status"] == "confirmed"), len(calls))


def _steps(calls: list[sqlite3.Row], annoyed: set[str]) -> int:
    """How far we have moved towards fewer calls for this shop."""
    steps = orders = 0
    for call in calls:
        if call["call_id"] in annoyed:
            steps, orders = min(steps + 1, settings.MOST_STEPS), 0
        elif call["status"] == "confirmed" and steps:
            orders += 1
            if orders == settings.ORDERS_TO_STEP_BACK:
                steps, orders = steps - 1, 0
    return steps


def _average(orders: list[tuple[date, int]]) -> int:
    """Monthly sales of a product that isn't in the workbook. 0 until he has ordered it on two
    different days, because one order doesn't show how fast it sells."""
    days = (orders[-1][0] - orders[0][0]).days
    if days == 0:
        return 0
    sold = sum(units for day, units in orders if day < orders[-1][0])
    return max(1, round(sold * 30 / days))


def open_store(today: date = settings.TODAY) -> tuple[Data, Store]:
    """Today's data and the database. Programs should start here."""
    data = load()
    store = Store(data)
    return store.update(data, today), store


def main(arguments: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if arguments is None else arguments
    logs.start()
    if arguments == ["reset"]:
        settings.DATABASE.unlink(missing_ok=True)
        print("Deleted all saved calls and orders. The next command starts from the workbook.")
        return 0
    try:
        data, store = open_store()
    except (DataError, OSError, sqlite3.Error) as problem:
        log.error("%s", problem)
        print(problem, file=sys.stderr)
        return 1
    if len(arguments) == 2 and arguments[0] == "done" and arguments[1].isdecimal():
        if store.mark_done(int(arguments[1])):
            print(f"Follow-up {arguments[1]} is done.")
            return 0
        print(f"There is no open follow-up {arguments[1]}", file=sys.stderr)
        return 1
    if len(arguments) == 4 and arguments[0] == "stock" and arguments[3].isdecimal():
        _, distributor, sku, units = arguments
        if store.set_stock(distributor, sku, int(units)):
            print(f"{distributor} now has {units} of {sku}.")
            return 0
        print(f"We don't know {sku} at {distributor}", file=sys.stderr)
        return 1
    if arguments:
        print("Use: store, store done 3, store stock D001 P012 40, or store reset", file=sys.stderr)
        return 2

    orders, follow_ups = store.orders(), store.follow_ups()
    print(f"Orders: {len(orders)}")
    for order in orders:
        name = data.retailers[order["retailer_id"]].name
        print(f"  {order['day']} {order['retailer_id']} {name}: ₹{order['total_inr']:,} {order['status']}, {order['items'] or 'nothing'}")
    print(f"\nOpen follow-ups: {len(follow_ups)}")
    for note in follow_ups:
        name = data.retailers[note["retailer_id"]].name
        when = f", call on {note['callback_day']} {note['callback_time'] or 'at any time'}" if note["callback_day"] else ""
        print(f"  {note['id']}. {note['day']} {note['retailer_id']} {name}: {note['kind']}, {note['details']}{when}")
    print("\nWhat shops couldn't get, and what they said:")
    for shop, memory in sorted(data.memory.items()):
        name = data.retailers[shop].name
        for sku, missed in memory.missed.items():
            product = data.products[sku]
            print(
                f"  {missed.day} {shop} {name}: wanted {missed.wanted or 'some'} {product.name} {product.pack_size} ({sku}), "
                f"got {missed.got}, {data.stock_for(shop, sku)} in stock now"
            )
        for reaction in memory.reactions:
            print(f"  {reaction.day} {shop} {name}: {reaction.mood}, \"{reaction.words}\"")
    return 0


if __name__ == "__main__":
    sys.exit(main())
