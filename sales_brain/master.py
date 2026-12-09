"""Shops, products, purchase history and stock kept in the database instead of the workbook (decision 15).

A workbook sheet stops at 10,48,576 rows, and 5 lakh shops have about 50 lakh purchase rows. Here
each sheet is a table with the workbook's own columns, and a program reads one distributor's shops
at a time. Rows pass through the same checks as the workbook's (`data.load_rows`).

Run `python -m sales_brain.master import` to copy the workbook into the database (MARICO_DATABASE,
or marico.db), and `python -m sales_brain.master D001` to load one distributor from it.
"""

import sys
import time
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

import openpyxl

from sales_brain import logs, settings
from sales_brain.data import COLUMNS, Data, DataError, _positive, _whole, load, load_rows
from sales_brain.database import ERRORS, Database

log = logs.build.getChild("master")

TABLES = {name: f"master_{name.lower()}" for name in COLUMNS}
_IDS = ("Retailer_ID", "Distributor_ID", "SKU_ID", "Scenario_ID")  # indexed, so MySQL needs a length
# Rows for one distributor: its shops, and what belongs to them.
_BY_SHOP = f"Retailer_ID IN (SELECT Retailer_ID FROM {TABLES['Retailer_Master']} WHERE Distributor_ID IN ({{}}))"
_ONLY = {
    "Retailer_Master": "Distributor_ID IN ({})",
    "Retailer_Preferences": _BY_SHOP,
    "Purchase_History": _BY_SHOP,
    "Distributor_Inventory": "Distributor_ID IN ({})",
}


def create(database: Database) -> None:
    """The tables, with the workbook's columns and the sheet's row order."""
    for name, columns in COLUMNS.items():
        kinds = [
            f"{column} {'BIGINT' if read in (_whole, _positive) else database.pick('TEXT', 'VARCHAR(64)' if column in _IDS else 'TEXT')}"
            for column, read in columns.items()
        ]
        indexes = [column for column in ("Retailer_ID", "Distributor_ID") if column in columns]
        database.execute(f"CREATE TABLE IF NOT EXISTS {TABLES[name]} (sheet_row BIGINT NOT NULL, {', '.join(kinds)})")
        for column in indexes:
            index = f"{TABLES[name]}_{column.lower()}"
            if database.mysql:
                if not database.execute(f"SHOW INDEX FROM {TABLES[name]} WHERE Key_name = ?", (index,)).fetchall():
                    database.execute(f"CREATE INDEX {index} ON {TABLES[name]} ({column})")
            else:
                database.execute(f"CREATE INDEX IF NOT EXISTS {index} ON {TABLES[name]} ({column})")


def save(database: Database, rows: dict[str, Iterable[dict]]) -> dict[str, int]:
    """Replace every table's rows. `rows` gives each sheet's rows as {column: value}."""
    create(database)
    counts = {}
    with database.transaction():
        for name, columns in COLUMNS.items():
            database.execute(f"DELETE FROM {TABLES[name]}")
            values = [
                (number, *(_plain(row.get(column)) for column in columns))
                for number, row in enumerate(rows.get(name, ()), start=2)
            ]
            database.executemany(
                f"INSERT INTO {TABLES[name]} (sheet_row, {', '.join(columns)}) VALUES ({', '.join('?' * (len(columns) + 1))})",
                values,
            )
            counts[name] = len(values)
    return counts


def import_workbook(database: Database, path: Path = settings.DATA_FILE) -> dict[str, int]:
    """Check the workbook as usual, then copy its sheets into the database."""
    load(path)  # stops here with a DataError if the workbook has problems
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows = {}
    for name in COLUMNS:
        sheet = workbook[name].iter_rows(values_only=True)
        header = [str(cell).strip() if cell is not None else "" for cell in next(sheet)]
        rows[name] = [dict(zip(header, row)) for row in sheet if any(cell is not None for cell in row)]
    return save(database, rows)


def load_part(database: Database, distributors: Iterable[str] | None = None, today: date = settings.SNAPSHOT_DATE) -> Data:
    """The data for these distributors' shops only (all of them if None), checked like the workbook."""
    chosen = None if distributors is None else list(dict.fromkeys(distributors))
    rows = {}
    for name, columns in COLUMNS.items():
        where, values = "", []
        if chosen is not None and name in _ONLY:
            where = " WHERE " + _ONLY[name].format(", ".join("?" * len(chosen)))
            values = chosen
        found = database.execute(f"SELECT {', '.join(columns)} FROM {TABLES[name]}{where} ORDER BY sheet_row", values)
        rows[name] = [list(columns), *(tuple(row) for row in found)]
    return load_rows(rows, today)


def _plain(value):
    """What the workbook's readers accept back: dates as text, numbers as they are."""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def main(arguments: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if arguments is None else arguments
    logs.start()
    try:
        database = Database(settings.DATABASE)
        if arguments == ["import"]:
            counts = import_workbook(database)
            print("Copied the workbook into the database: " + ", ".join(f"{n:,} {name}" for name, n in counts.items()))
            return 0
        if len(arguments) == 1:
            started = time.perf_counter()
            data = load_part(database, arguments)
            print(f"{arguments[0]}: {len(data.retailers)} shops, {sum(map(len, data.purchases.values()))} purchase records, "
                  f"loaded and checked in {time.perf_counter() - started:.2f} s")
            return 0
    except (DataError, OSError, *ERRORS) as problem:
        log.error("%s", problem)
        print(problem, file=sys.stderr)
        return 1
    print("Use: master import, or master D001", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
