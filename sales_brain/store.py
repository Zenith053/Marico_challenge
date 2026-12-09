"""Remembers what happens on calls, in a SQLite database (decision 7).

The workbook is the starting point and never changes. The database holds only what happened
after it. `Store.update` puts the two together, so the rest of the sales brain always works
with the latest stock, orders and requests.

Run `python -m sales_brain.store` to see what is saved, `... store done 3` when the team has
dealt with follow-up 3, `... store stock D001 P012 40` when a distributor's stock changes, or
`... store reset` to delete it all and start from the workbook.
"""

import functools
import sys
from collections import defaultdict
from collections.abc import Collection, Iterable
from contextlib import suppress
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path

from sales_brain import logs, settings
from sales_brain.data import Callback, Data, DataError, Memory, Missed, Purchase, Reaction, load
from sales_brain.database import ERRORS, Database, Row, prepared, wipe

log = logs.build.getChild("store")

TABLES = """
CREATE TABLE IF NOT EXISTS stock (
    distributor_id TEXT, sku TEXT, units INTEGER NOT NULL CHECK (units >= 0),
    PRIMARY KEY (distributor_id, sku)
);
CREATE TABLE IF NOT EXISTS calls (
    number INTEGER PRIMARY KEY, call_id TEXT UNIQUE NOT NULL, retailer_id TEXT NOT NULL,
    day TEXT NOT NULL, answered INTEGER NOT NULL DEFAULT 0,
    started_at TEXT, ended_at TEXT  -- by the clock, while day is the business day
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
CREATE TABLE IF NOT EXISTS transcript (  -- what was said, line by line
    id INTEGER PRIMARY KEY, call_id TEXT NOT NULL REFERENCES calls (call_id), speaker TEXT NOT NULL,
    words TEXT NOT NULL, said_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS on_call (  -- one call to a shop at a time, even from several servers
    retailer_id TEXT PRIMARY KEY, call_id TEXT NOT NULL, since TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS calls_by_shop ON calls (retailer_id);
CREATE INDEX IF NOT EXISTS calls_by_day ON calls (day);
CREATE INDEX IF NOT EXISTS notes_by_call ON follow_ups (call_id);
CREATE INDEX IF NOT EXISTS notes_by_kind ON follow_ups (kind, done);
CREATE INDEX IF NOT EXISTS transcript_by_call ON transcript (call_id);
"""

# The same tables for MySQL. Text that is a key has a length; Hindi needs utf8mb4.
_ID, _KEY = "VARCHAR(100)", "VARCHAR(32)"
_MYSQL = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin"
_CALL = "FOREIGN KEY (call_id) REFERENCES calls (call_id)"
MYSQL_TABLES = f"""
CREATE TABLE IF NOT EXISTS stock (
    distributor_id {_KEY}, sku {_KEY}, units INT NOT NULL CHECK (units >= 0),
    PRIMARY KEY (distributor_id, sku)
) {_MYSQL};
CREATE TABLE IF NOT EXISTS calls (
    number BIGINT AUTO_INCREMENT PRIMARY KEY, call_id {_ID} UNIQUE NOT NULL, retailer_id {_KEY} NOT NULL,
    day VARCHAR(10) NOT NULL, answered TINYINT NOT NULL DEFAULT 0, started_at VARCHAR(32), ended_at VARCHAR(32),
    INDEX calls_by_shop (retailer_id), INDEX calls_by_day (day)
) {_MYSQL};
CREATE TABLE IF NOT EXISTS suggestions (
    call_id {_ID} NOT NULL, sku {_KEY}, kind {_KEY} NOT NULL, units INT NOT NULL, PRIMARY KEY (call_id, sku), {_CALL}
) {_MYSQL};
CREATE TABLE IF NOT EXISTS shelf_counts (
    call_id {_ID} NOT NULL, sku {_KEY}, units_left INT NOT NULL, PRIMARY KEY (call_id, sku), {_CALL}
) {_MYSQL};
CREATE TABLE IF NOT EXISTS orders (
    order_id {_ID} PRIMARY KEY, call_id {_ID} UNIQUE NOT NULL, distributor_id {_KEY} NOT NULL,
    total_inr INT NOT NULL, status {_KEY} NOT NULL, {_CALL}
) {_MYSQL};
CREATE TABLE IF NOT EXISTS order_items (
    order_id {_ID}, sku {_KEY}, units INT NOT NULL, price_inr INT NOT NULL, left_before DOUBLE NOT NULL,
    PRIMARY KEY (order_id, sku), FOREIGN KEY (order_id) REFERENCES orders (order_id)
) {_MYSQL};
CREATE TABLE IF NOT EXISTS follow_ups (
    id BIGINT AUTO_INCREMENT PRIMARY KEY, call_id {_ID} NOT NULL, kind {_KEY} NOT NULL, details TEXT NOT NULL,
    callback_day VARCHAR(10), callback_time VARCHAR(8), done TINYINT NOT NULL DEFAULT 0,
    INDEX notes_by_kind (kind, done), {_CALL}
) {_MYSQL};
CREATE TABLE IF NOT EXISTS trial_results (
    call_id {_ID}, sku {_KEY}, result {_KEY} NOT NULL, PRIMARY KEY (call_id, sku), {_CALL}
) {_MYSQL};
CREATE TABLE IF NOT EXISTS missed (
    call_id {_ID} NOT NULL, sku {_KEY}, wanted INT, PRIMARY KEY (call_id, sku), {_CALL}
) {_MYSQL};
CREATE TABLE IF NOT EXISTS reactions (
    id BIGINT AUTO_INCREMENT PRIMARY KEY, call_id {_ID} NOT NULL, mood {_KEY} NOT NULL, words TEXT NOT NULL,
    UNIQUE (call_id, words(255)), {_CALL}
) {_MYSQL};
CREATE TABLE IF NOT EXISTS on_call (
    retailer_id {_KEY} PRIMARY KEY, call_id {_ID} NOT NULL, since VARCHAR(32) NOT NULL
) {_MYSQL};
CREATE TABLE IF NOT EXISTS transcript (
    id BIGINT AUTO_INCREMENT PRIMARY KEY, call_id {_ID} NOT NULL, speaker {_KEY} NOT NULL, words TEXT NOT NULL,
    said_at VARCHAR(32) NOT NULL, {_CALL}
) {_MYSQL};
"""
# Parents first, for copying and deleting.
TABLE_ORDER = (
    "stock", "calls", "suggestions", "shelf_counts", "orders", "order_items", "follow_ups", "trial_results",
    "missed", "reactions", "transcript", "on_call",
)
CLAIM_MINUTES = 30  # a claim this old is from a server that stopped during a call

# A later note of these kinds replaces the earlier one from the same call.
ONE_PER_CALL = ("callback", "human_request")
ON_HOLD = {
    "wrong_number": "the number is wrong",
    "human_request": "he asked for a person to call",
}


def _again_if_deadlocked(method):
    """Each saving method is one transaction, so MySQL may stop it to end a deadlock: run it again."""
    @functools.wraps(method)
    def again(self, *args, **kwargs):
        return self._db.again_if_deadlocked(lambda: method(self, *args, **kwargs))
    return again


class Store:
    def __init__(self, data: Data, where: Path | str | None = None):
        """Open the database (a SQLite file or a mysql:// address), adding the workbook's stock
        the first time. Opening writes nothing unless something is missing, so it never waits."""
        self._db = Database(where or settings.DATABASE)
        self._shops: list[str] | None = None  # only these shops, while `update` runs
        where = str(where or settings.DATABASE)
        if where not in prepared or not self._db.mysql:  # MySQL: once for each program, not on every call
            self._db.script(self._db.pick(TABLES, MYSQL_TABLES))
            for column in ("started_at", "ended_at"):  # added after the first databases were made
                try:
                    self._db.execute(f"SELECT {column} FROM calls LIMIT 0")
                except ERRORS:
                    with suppress(*ERRORS):  # another call may have just added it
                        self._db.execute(f"ALTER TABLE calls ADD COLUMN {column} TEXT")
            prepared.add(where)
        if self._db.execute("SELECT COUNT(*) FROM stock").fetchone()[0] >= len(data.stock):
            return  # nothing from the workbook can be missing
        known = {(row["distributor_id"], row["sku"]) for row in self._db.execute("SELECT distributor_id, sku FROM stock")}
        new = [(distributor, sku, units) for (distributor, sku), units in data.stock.items() if (distributor, sku) not in known]
        if new:
            with self._together():
                self._db.executemany(
                    self._db.pick("INSERT OR IGNORE INTO stock VALUES (?, ?, ?)", "INSERT IGNORE INTO stock VALUES (?, ?, ?)"),
                    new,
                )

    def close(self) -> None:
        self._db.close()

    def _together(self):
        return self._db.transaction()

    # Saving

    @_again_if_deadlocked
    def start_call(
        self, call_id: str, retailer_id: str, day: date, suggestions: Iterable[tuple[str, str, int]] = ()
    ) -> None:
        """Record a call and what we plan to bring up (see `Plan.to_save`)."""
        with self._together():
            self._db.execute(
                "INSERT INTO calls (call_id, retailer_id, day, started_at) VALUES (?, ?, ?, ?)",
                (call_id, retailer_id, day.isoformat(), _now()),
            )
            self._db.executemany(
                "INSERT INTO suggestions VALUES (?, ?, ?, ?)", [(call_id, *s) for s in suggestions]
            )

    @_again_if_deadlocked
    def answered(self, call_id: str) -> None:
        """He picked up and spoke, so any callback he was waiting for is done."""
        with self._together():
            self._db.execute("UPDATE calls SET answered = 1 WHERE call_id = ?", (call_id,))
            self._db.execute(
                """UPDATE follow_ups SET done = 1 WHERE kind = 'callback' AND call_id IN (
                       SELECT earlier.call_id FROM calls earlier JOIN calls this USING (retailer_id)
                       WHERE this.call_id = ? AND earlier.number < this.number)""",
                (call_id,),
            )

    @_again_if_deadlocked
    def claim(self, retailer_id: str, call_id: str) -> bool:
        """Mark the shop as on a call. False if another call, from any server, has it."""
        now = datetime.now()
        with self._together():
            if self._db.execute(
                "UPDATE on_call SET call_id = ?, since = ? WHERE retailer_id = ? AND since < ?",
                (call_id, now.isoformat(timespec="seconds"), retailer_id,
                 (now - timedelta(minutes=CLAIM_MINUTES)).isoformat(timespec="seconds")),
            ).rowcount:
                return True
            self._db.execute(
                self._db.pick("INSERT OR IGNORE INTO", "INSERT IGNORE INTO") + " on_call VALUES (?, ?, ?)",
                (retailer_id, call_id, now.isoformat(timespec="seconds")),
            )
            holder = self._db.execute("SELECT call_id FROM on_call WHERE retailer_id = ?", (retailer_id,)).fetchone()
        return holder is not None and holder["call_id"] == call_id

    @_again_if_deadlocked
    def release(self, retailer_id: str, call_id: str) -> None:
        self._db.execute("DELETE FROM on_call WHERE retailer_id = ? AND call_id = ?", (retailer_id, call_id))

    @_again_if_deadlocked
    def end_call(self, call_id: str) -> None:
        """The call is over, so it shows in the history."""
        self._db.execute("UPDATE calls SET ended_at = ? WHERE call_id = ? AND ended_at IS NULL", (_now(), call_id))

    @_again_if_deadlocked
    def save_line(self, call_id: str, speaker: str, words: str) -> None:
        """One line of the conversation. `speaker` is "ai" or "shopkeeper"."""
        self._db.execute(
            "INSERT INTO transcript (call_id, speaker, words, said_at) VALUES (?, ?, ?, ?)",
            (call_id, speaker, words, _now()),
        )

    @_again_if_deadlocked
    def save_count(self, call_id: str, sku: str, units_left: int) -> None:
        self._db.execute(self._replace("shelf_counts", 3), (call_id, sku, units_left))

    @_again_if_deadlocked
    def save_trial_result(self, call_id: str, sku: str, result: str) -> None:
        self._db.execute(self._replace("trial_results", 3), (call_id, sku, result))

    def _replace(self, table: str, columns: int) -> str:
        values = ", ".join("?" * columns)
        return self._db.pick(f"INSERT OR REPLACE INTO {table} VALUES ({values})", f"REPLACE INTO {table} VALUES ({values})")

    @_again_if_deadlocked
    def save_missed(self, call_id: str, sku: str, wanted: int | None) -> None:
        self._db.execute(
            self._db.pick(
                "INSERT INTO missed VALUES (?, ?, ?) ON CONFLICT DO UPDATE SET wanted = COALESCE(excluded.wanted, wanted)",
                """INSERT INTO missed VALUES (?, ?, ?) AS incoming
                   ON DUPLICATE KEY UPDATE wanted = COALESCE(incoming.wanted, missed.wanted)""",
            ),
            (call_id, sku, wanted),
        )

    @_again_if_deadlocked
    def forget_suggestion(self, call_id: str, sku: str) -> None:
        """We planned to bring it up but didn't, so it mustn't count as turned down."""
        self._db.execute("DELETE FROM suggestions WHERE call_id = ? AND sku = ?", (call_id, sku))

    @_again_if_deadlocked
    def forget_missed(self, call_id: str, sku: str) -> None:
        self._db.execute("DELETE FROM missed WHERE call_id = ? AND sku = ?", (call_id, sku))

    @_again_if_deadlocked
    def save_reaction(self, call_id: str, mood: str, words: str) -> None:
        self._db.execute(
            self._db.pick(
                "INSERT INTO reactions (call_id, mood, words) VALUES (?, ?, ?) ON CONFLICT DO UPDATE SET mood = excluded.mood",
                "INSERT INTO reactions (call_id, mood, words) VALUES (?, ?, ?) AS incoming ON DUPLICATE KEY UPDATE mood = incoming.mood",
            ),
            (call_id, mood, words),
        )

    @_again_if_deadlocked
    def set_stock(self, distributor_id: str, sku: str, units: int) -> bool:
        """The distributor told us what it has now. False if we don't know the distributor or product."""
        changed = self._db.execute(
            "UPDATE stock SET units = ? WHERE distributor_id = ? AND sku = ?", (units, distributor_id, sku)
        )
        return changed.rowcount == 1

    @_again_if_deadlocked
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
        Only this distributor's stock of these products is locked while it saves (on MySQL), so
        other calls go on, and two calls can't both take the last units.
        """
        return self._db.again_if_deadlocked(lambda: self._save_order(order, left_before))

    def _save_order(self, order: dict, left_before: dict[str, float]) -> list[str]:
        order_id, distributor = order["order_id"], order["distributor_id"]
        new = {item["sku"]: item for item in order["items"]}
        with self._together():
            old = {
                row["sku"]: row["units"]
                for row in self._db.execute("SELECT sku, units FROM order_items WHERE order_id = ?", (order_id,))
            }
            more = {sku: (new[sku]["units"] if sku in new else 0) - old.get(sku, 0) for sku in sorted(new | old)}
            # In SKU order, so that two orders lock rows in the same order and don't wait for each other.
            held = {
                row["sku"]: row["units"] for row in self._db.execute(
                    f"SELECT sku, units FROM stock WHERE distributor_id = ? AND sku IN ({', '.join('?' * len(more))}) "
                    f"ORDER BY sku{self._db.pick('', ' FOR UPDATE')}",
                    (distributor, *more),
                )
            } if more else {}
            short = [sku for sku, units in more.items() if units > held.get(sku, 0)]
            if short:
                return short
            self._db.executemany(
                "UPDATE stock SET units = units - ? WHERE distributor_id = ? AND sku = ?",
                [(units, distributor, sku) for sku, units in more.items()],
            )
            self._db.execute("DELETE FROM order_items WHERE order_id = ?", (order_id,))
            self._db.execute(
                self._db.pick(
                    """INSERT INTO orders VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT (order_id) DO UPDATE SET total_inr = excluded.total_inr, status = excluded.status""",
                    """INSERT INTO orders VALUES (?, ?, ?, ?, ?) AS incoming
                       ON DUPLICATE KEY UPDATE total_inr = incoming.total_inr, status = incoming.status""",
                ),
                (order_id, order["call_id"], distributor, order["total_inr"], order["confirmation_status"]),
            )
            self._db.executemany(
                "INSERT INTO order_items VALUES (?, ?, ?, ?, ?)",
                [(order_id, sku, i["units"], i["price_inr"], left_before[sku]) for sku, i in new.items()],
            )
        return []

    @_again_if_deadlocked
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

    def update(self, data: Data, today: date = settings.TODAY, shops: Collection[str] | None = None) -> Data:
        """The workbook's data with everything that has happened since.

        With `shops`, only their history is read: a call needs its own shop and the other shops of
        its distributor (for fair shares), not all 5 lakh. Other shops keep what `data` has."""
        self._shops = None if shops is None else list(dict.fromkeys(shops))
        stock = {(r["distributor_id"], r["sku"]): r["units"] for r in self._db.execute("SELECT * FROM stock")}
        purchases, trials = self._purchases(data, today)
        blocked = {
            r["retailer_id"] for r in self._notes("do_not_call")
            if r["retailer_id"] in data.retailers and not data.retailers[r["retailer_id"]].do_not_call
        }
        memory = self._memory(trials, today)
        if shops is not None:
            memory = {shop: known for shop, known in data.memory.items() if shop not in self._shops} | memory
        return replace(
            data,
            stock=data.stock | stock,
            purchases=data.purchases | purchases,
            # The same dictionary if nothing changed, so that what is worked out from it can be kept.
            retailers=data.retailers | {shop: replace(data.retailers[shop], do_not_call=True) for shop in blocked}
            if blocked else data.retailers,
            memory=memory,
        )

    def _among(self, column: str) -> tuple[str, list[str]]:
        """A condition for only the shops `update` was asked about, and its values."""
        if self._shops is None:
            return "", []
        if not self._shops:
            return " AND 0 = 1", []
        return f" AND {column} IN ({', '.join('?' * len(self._shops))})", self._shops

    def _purchases(self, data: Data, today: date) -> tuple[dict[str, list[Purchase]], dict[str, str]]:
        """Each shop's updated history, and the product it is trying, if any."""
        # Within one call he tells us what is left before he orders, so counts come first.
        among, shops = self._among("c.retailer_id")
        events = self._db.execute(
            f"""SELECT c.number, c.retailer_id, c.day, 0 AS is_order, s.sku, s.units_left AS units, 0 AS left_before
                 FROM shelf_counts s JOIN calls c USING (call_id) WHERE 1 = 1{among}
               UNION ALL
               SELECT c.number, c.retailer_id, c.day, 1, i.sku, i.units, i.left_before
                 FROM order_items i JOIN orders o USING (order_id) JOIN calls c USING (call_id) WHERE 1 = 1{among}
               ORDER BY 1, 4, 5""",
            [*shops, *shops],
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
                f"SELECT retailer_id, sku FROM trial_results JOIN calls USING (call_id) WHERE result != 'too_early'"
                f"{self._among('retailer_id')[0]}",
                self._among("retailer_id")[1],
            )
        }
        trials = {
            shop: sku for (shop, sku), orders in first_orders.items()
            if len({day for day, _ in orders}) == 1 and (shop, sku) not in settled
        }
        return {shop: list(mine.values()) for shop, mine in history.items()}, trials

    def _memory(self, trials: dict[str, str], today: date) -> dict[str, Memory]:
        among, shops = self._among("c.retailer_id")
        calls = defaultdict(list)  # answered calls by shop, oldest first
        for row in self._db.execute(
            f"""SELECT c.*, o.status, EXISTS (
                   SELECT 1 FROM follow_ups f WHERE f.call_id = c.call_id AND f.kind = 'not_interested') AS said_no
               FROM calls c LEFT JOIN orders o USING (call_id) WHERE answered = 1{among} ORDER BY number""",
            shops,
        ):
            calls[row["retailer_id"]].append(row)
        # What each call planned, ordered and couldn't get: three queries, not three for every call.
        self._planned, self._ordered, self._wanted = defaultdict(list), defaultdict(dict), defaultdict(list)
        for row in self._db.execute(
            f"SELECT s.call_id, s.sku, s.kind FROM suggestions s JOIN calls c USING (call_id) WHERE answered = 1{among}"
            " ORDER BY s.call_id, s.sku", shops,
        ):
            self._planned[row["call_id"]].append((row["sku"], row["kind"]))
        for row in self._db.execute(
            f"""SELECT o.call_id, i.sku, i.units FROM order_items i JOIN orders o USING (order_id) JOIN calls c USING (call_id)
                WHERE answered = 1{among} ORDER BY o.call_id, i.sku""", shops,
        ):
            self._ordered[row["call_id"]][row["sku"]] = row["units"]
        for row in self._db.execute(
            f"SELECT m.* FROM missed m JOIN calls c USING (call_id) WHERE answered = 1{among} ORDER BY m.call_id, m.sku", shops,
        ):
            self._wanted[row["call_id"]].append(row)
        callbacks = {r["retailer_id"]: r for r in self._notes("callback")}  # the latest one
        complaints = defaultdict(list)
        for row in self._notes("complaint"):
            complaints[row["retailer_id"]].append((date.fromisoformat(row["day"]), row["details"]))
        on_hold = {r["retailer_id"]: reason for kind, reason in ON_HOLD.items() for r in self._notes(kind)}

        reactions, annoyed = defaultdict(list), set()
        for row in self._db.execute(
            f"SELECT * FROM reactions JOIN calls USING (call_id) WHERE 1 = 1{self._among('retailer_id')[0]} ORDER BY id", shops,
        ):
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

    def _notes(self, kind: str) -> list[Row]:
        """Open follow-ups of one kind, oldest first. A request not to be called never closes."""
        among, shops = self._among("c.retailer_id")
        return self._db.execute(
            f"""SELECT f.*, c.retailer_id, c.day FROM follow_ups f JOIN calls c USING (call_id)
               WHERE kind = ? AND (done = 0 OR kind = 'do_not_call'){among} ORDER BY f.id""",
            (kind, *shops),
        ).fetchall()

    def _refused(self, calls: list[Row]) -> frozenset[str]:
        """New products he didn't take. We offer one on every order call, so if he ordered
        without it, he didn't want it."""
        refused = set()
        for call in calls:
            if call["status"] == "confirmed":
                ordered = self._ordered[call["call_id"]]
                refused |= {sku for sku, kind in self._planned[call["call_id"]] if kind == "new" and sku not in ordered}
        return frozenset(refused)

    def _not_taken(self, calls: list[Row]) -> dict[str, date]:
        """Products we planned to bring up on an order call that he left out, until he orders them."""
        not_taken = {}
        for call in calls:
            if call["status"] != "confirmed":
                continue
            ordered = set(self._ordered[call["call_id"]])
            for sku, _ in self._planned[call["call_id"]]:
                not_taken[sku] = date.fromisoformat(call["day"])
            for sku in ordered:
                not_taken.pop(sku, None)
        return not_taken

    def _missed(self, calls: list[Row], today: date) -> dict[str, Missed]:
        """What he couldn't get, until he orders it or turns it down when it is back."""
        missed = {}
        for call in calls:
            day = date.fromisoformat(call["day"])
            ordered = self._ordered[call["call_id"]]
            settled = set(ordered)
            if call["status"] == "confirmed" or call["said_no"]:
                settled |= {sku for sku, kind in self._planned[call["call_id"]] if kind == "back"}
            for sku in settled:
                missed.pop(sku, None)
            for row in self._wanted[call["call_id"]]:
                got = ordered.get(row["sku"], 0)
                if row["wanted"] is None or got < row["wanted"]:
                    missed[row["sku"]] = Missed(day, row["wanted"], got)
        return {sku: m for sku, m in missed.items() if (today - m.day).days <= settings.REMEMBER_DAYS}

    def copy_from(self, path: Path) -> str:
        """Move everything from a SQLite file into this database, which must have no calls yet."""
        if not path.exists():
            raise OSError(f"There is no {path}")
        old, copied = Database(path), []
        try:
            with self._together():
                for table in TABLE_ORDER:
                    try:
                        rows = old.execute(f"SELECT * FROM {table}").fetchall()
                    except ERRORS:  # an older file, made before this table
                        continue
                    if not rows:
                        continue
                    columns = ", ".join(rows[0].keys())
                    values = ", ".join("?" * len(rows[0]))
                    into = self._db.pick("INSERT OR REPLACE INTO", "REPLACE INTO") if table == "stock" else "INSERT INTO"
                    self._db.executemany(f"{into} {table} ({columns}) VALUES ({values})", rows)
                    copied.append(f"{len(rows)} {table}")
                # Calls from before the history existed have no end time, but they are all over.
                self._db.execute("UPDATE calls SET ended_at = day WHERE ended_at IS NULL")
        finally:
            old.close()
        return f"Copied {', '.join(copied) or 'nothing'} from {path}"

    def history(self, shop: str | None = None, limit: int = 100) -> list[dict]:
        """Calls that are over, newest first, each with its bill, notes, moods and conversation."""
        calls = self._db.execute(
            f"""SELECT c.call_id, c.retailer_id, c.day, c.answered, c.started_at, c.ended_at,
                       o.order_id, o.status, o.total_inr
                FROM calls c LEFT JOIN orders o USING (call_id)
                WHERE c.ended_at IS NOT NULL{" AND c.retailer_id = ?" if shop else ""}
                ORDER BY c.number DESC LIMIT ?""",
            (*([shop] if shop else []), limit),
        ).fetchall()
        result = {
            call["call_id"]: {
                **{key: call[key] for key in ("call_id", "retailer_id", "day", "started_at", "ended_at")},
                "answered": bool(call["answered"]),
                "order": call["order_id"] and {
                    "order_id": call["order_id"], "status": call["status"], "total_inr": call["total_inr"], "items": [],
                },
                "notes": [], "moods": [], "lines": [],
            }
            for call in calls
        }
        if not result:
            return []
        ids = list(result)
        among = f"IN ({', '.join('?' * len(ids))})"
        for row in self._db.execute(
            f"""SELECT o.call_id, i.sku, i.units, i.price_inr FROM order_items i JOIN orders o USING (order_id)
                WHERE o.call_id {among} ORDER BY i.sku""", ids,
        ):
            result[row["call_id"]]["order"]["items"].append(
                {"sku": row["sku"], "units": row["units"], "price_inr": row["price_inr"]}
            )
        for row in self._db.execute(f"SELECT * FROM follow_ups WHERE call_id {among} ORDER BY id", ids):
            result[row["call_id"]]["notes"].append({
                "kind": row["kind"], "details": row["details"], "callback_day": row["callback_day"],
                "callback_time": row["callback_time"], "done": bool(row["done"]),
            })
        for row in self._db.execute(f"SELECT * FROM reactions WHERE call_id {among} ORDER BY id", ids):
            result[row["call_id"]]["moods"].append({"mood": row["mood"], "words": row["words"]})
        for row in self._db.execute(f"SELECT * FROM transcript WHERE call_id {among} ORDER BY id", ids):
            result[row["call_id"]]["lines"].append({"speaker": row["speaker"], "words": row["words"], "at": row["said_at"]})
        return list(result.values())

    def calls_on(self, day: date) -> list[Row]:
        """Each call made that day, with its order and the kinds of notes taken, oldest first."""
        return self._db.execute(
            """SELECT c.*, o.status, o.total_inr, (
                   SELECT group_concat(kind) FROM follow_ups f WHERE f.call_id = c.call_id) AS notes
               FROM calls c LEFT JOIN orders o USING (call_id) WHERE c.day = ? ORDER BY c.number""",
            (day.isoformat(),),
        ).fetchall()

    def orders(self) -> list[Row]:
        return self._db.execute(
            f"""SELECT o.*, c.retailer_id, c.day, {self._db.pick("group_concat(i.sku || ' x ' || i.units, ', ')",
                                                                "GROUP_CONCAT(CONCAT(i.sku, ' x ', i.units) SEPARATOR ', ')")} AS items
               FROM orders o JOIN calls c USING (call_id) LEFT JOIN order_items i USING (order_id)
               GROUP BY o.order_id ORDER BY MIN(c.number)"""
        ).fetchall()

    def follow_ups(self) -> list[Row]:
        return self._db.execute(
            """SELECT f.*, c.retailer_id, c.day FROM follow_ups f JOIN calls c USING (call_id)
               WHERE done = 0 AND kind != 'not_interested' ORDER BY f.id"""
        ).fetchall()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _without_order(calls: list[Row]) -> int:
    """How many of the latest calls in a row ended without an order."""
    return next((n for n, call in enumerate(reversed(calls)) if call["status"] == "confirmed"), len(calls))


def _steps(calls: list[Row], annoyed: set[str]) -> int:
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
        wipe(settings.DATABASE, TABLE_ORDER)
        print("Deleted all saved calls and orders. The next command starts from the workbook.")
        return 0
    try:
        data, store = open_store()
        if len(arguments) == 2 and arguments[0] == "copy":
            print(store.copy_from(Path(arguments[1])))
            return 0
    except (DataError, OSError, *ERRORS) as problem:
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
        print("Use: store, store done 3, store stock D001 P012 40, store copy marico.db, or store reset", file=sys.stderr)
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
