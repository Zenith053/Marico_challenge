"""Reads the Marico workbook and checks it before anything else uses it.

Problems that could cause a wrong call or order are errors and stop the load.
Harmless oddities are warnings and are kept in `Data.warnings`.

Run `python -m sales_brain.data` to see a summary.
"""

import re
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path

import openpyxl

from sales_brain import logs, settings

log = logs.build.getChild("data")


class DataError(Exception):
    """The workbook has problems that make it unsafe to use."""


@dataclass(frozen=True)
class Retailer:
    """One shop: its Retailer_Master row joined with its Retailer_Preferences row."""

    id: str
    name: str
    city: str
    state: str
    language: str
    outlet_type: str
    segment: str
    distributor_id: str
    contact_id: str
    monthly_sales_inr: int
    call_from: time
    call_until: time
    preferred_brands: tuple[str, ...]
    order_every_days: int
    typical_order_inr: int
    cross_sell_hint: str
    do_not_call: bool


@dataclass(frozen=True)
class Product:
    sku: str
    brand: str
    name: str
    pack_size: str
    category: str
    mrp_inr: int
    price_inr: int  # distributor billing price, used for every order value
    selling_unit: str
    min_order_units: int


@dataclass(frozen=True)
class Purchase:
    retailer_id: str
    sku: str
    order_date: date
    last_quantity: int
    previous_quantity: int
    monthly_average: int
    days_since: int
    # What was on his shelf on a later date, from the database. None: only the order is known.
    shelf_units: float | None = None
    shelf_date: date | None = None


@dataclass(frozen=True)
class Scenario:
    id: str
    name: str
    setup: str
    expected_behaviour: str
    pass_criteria: str


@dataclass(frozen=True)
class Callback:
    day: date
    at: time | None  # None: any time


@dataclass(frozen=True)
class Missed:
    """A product he asked for when the distributor didn't have enough."""

    day: date
    wanted: int | None  # None: he didn't say how many
    got: int


@dataclass(frozen=True)
class Reaction:
    day: date
    mood: str  # frustrated, pleased, neutral or too_many_calls
    words: str  # his own


@dataclass(frozen=True)
class Memory:
    """What earlier calls tell us about a shop. Read from the database by `store`."""

    last_call: date | None = None  # the last one he answered
    no_order: date | None = None  # he didn't order on the last call, for any reason
    calls_without_order: int = 0  # in a row, up to the last call
    said_no: date | None = None  # he didn't want to order on the last call
    callback: Callback | None = None
    on_hold: str | None = None  # why the AI shouldn't call until the team has acted
    complaints: tuple[tuple[date, str], ...] = ()  # not yet solved by the team
    trial: str | None = None  # SKU he ordered for the first time, so ask how it is selling
    refused: frozenset[str] = frozenset()  # new products to leave out for now
    not_taken: dict[str, date] = field(default_factory=dict)  # low, but left out of his order that day
    missed: dict[str, Missed] = field(default_factory=dict)  # by SKU, until we have offered it again
    reactions: tuple[Reaction, ...] = ()  # the last few, oldest first
    fewer_calls: int = 0  # steps towards fewer calls and bigger orders; 0 is normal

    @property
    def upset(self) -> bool:
        """The last time he showed a mood, he was frustrated."""
        moods = [reaction.mood for reaction in self.reactions if reaction.mood != "neutral"]
        return bool(moods) and moods[-1] == "frustrated"


@dataclass
class Data:
    retailers: dict[str, Retailer]
    products: dict[str, Product]
    purchases: dict[str, list[Purchase]]  # by retailer ID
    stock: dict[tuple[str, str], int]  # by (distributor ID, SKU)
    scenarios: list[Scenario]
    warnings: list[str] = field(default_factory=list)
    memory: dict[str, Memory] = field(default_factory=dict)  # by retailer ID

    def memory_of(self, retailer_id: str) -> Memory:
        return self.memory.get(retailer_id, Memory())

    def stock_for(self, retailer_id: str, sku: str) -> int:
        """Units of a product available from this shop's own distributor."""
        return self.stock[self.retailers[retailer_id].distributor_id, sku]


# How to read a cell. Each function raises ValueError if the value is unusable.


def _text(value) -> str:
    text = "" if value is None else str(value).strip()
    if not text:
        raise ValueError("is empty")
    return text


def _whole(value, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
        raise ValueError(f"should be a whole number, got {value!r}")
    if value < minimum:
        raise ValueError(f"should be at least {minimum}, got {value!r}")
    return int(value)


def _positive(value) -> int:
    return _whole(value, minimum=1)


def _date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    try:
        return date.fromisoformat(_text(value))
    except ValueError:
        raise ValueError(f"should be a date like 2026-11-20, got {value!r}") from None


def _yes_no(value) -> bool:
    answer = _text(value).lower()
    if answer not in ("yes", "no"):
        raise ValueError(f"should be Yes or No, got {value!r}")
    return answer == "yes"


def _window(value) -> tuple[time, time]:
    try:
        start, end = (time.fromisoformat(part.strip()) for part in _text(value).split("-"))
    except ValueError:
        raise ValueError(f"should be a time range like 15:00-17:00, got {value!r}") from None
    if start >= end:
        raise ValueError(f"should end after it starts, got {value!r}")
    return start, end


def _list(value) -> tuple[str, ...]:
    return tuple(part.strip() for part in _text(value).split(",") if part.strip())


COLUMNS = {
    "Retailer_Master": {
        "Retailer_ID": _text,
        "Retailer_Name": _text,
        "City": _text,
        "State": _text,
        "Preferred_Language": _text,
        "Outlet_Type": _text,
        "Retailer_Segment": _text,
        "Distributor_ID": _text,
        "Synthetic_Contact_ID": _text,
        "Estimated_Monthly_Sales_INR": _whole,
    },
    "Retailer_Preferences": {
        "Retailer_ID": _text,
        "Preferred_Calling_Window": _window,
        "Preferred_Language": _text,
        "Preferred_Brands": _list,
        "Purchase_Frequency_Days": _positive,
        "Typical_Order_Value_INR": _positive,
        "Cross_Sell_Opportunity": _text,
        "Do_Not_Call_Flag": _yes_no,
    },
    "Product_Master": {
        "SKU_ID": _text,
        "Brand": _text,
        "Product_Name": _text,
        "Pack_Size": _text,
        "Category": _text,
        "MRP_INR": _positive,
        "Distributor_Billing_Price_INR": _positive,
        "Selling_Unit": _text,
        "MOQ_Units": _positive,
    },
    "Purchase_History": {
        "Retailer_ID": _text,
        "SKU_ID": _text,
        "Order_Date": _date,
        "Last_Order_Quantity_Units": _whole,
        "Previous_Order_Quantity_Units": _whole,
        "Average_Monthly_Quantity_Units": _whole,
        "Days_Since_Last_Order": _whole,
    },
    "Distributor_Inventory": {
        "Distributor_ID": _text,
        "SKU_ID": _text,
        "Available_Stock_Units": _whole,
        "Stock_Status": _text,
        "Last_Updated": _date,
    },
    "Call_Scenarios": {
        "Scenario_ID": _text,
        "Scenario_Name": _text,
        "Retailer_Statement_or_Setup": _text,
        "Expected_Agent_Behaviour": _text,
        "Pass_Criteria": _text,
    },
}

# The column or columns that must be unique in each sheet.
KEYS = {
    "Retailer_Master": ("Retailer_ID",),
    "Retailer_Preferences": ("Retailer_ID",),
    "Product_Master": ("SKU_ID",),
    "Purchase_History": ("Retailer_ID", "SKU_ID"),
    "Distributor_Inventory": ("Distributor_ID", "SKU_ID"),
    "Call_Scenarios": ("Scenario_ID",),
}

# Words in the README sheet's "Records" line, and the sheet each one counts.
README_COUNTS = {
    "retailers": "Retailer_Master",
    "SKUs": "Product_Master",
    "purchase-history": "Purchase_History",
    "inventory": "Distributor_Inventory",
    "preference": "Retailer_Preferences",
    "scenarios": "Call_Scenarios",
}


def load(path: Path = settings.DATA_FILE, today: date = settings.SNAPSHOT_DATE) -> Data:
    """Read and check the workbook. Raises DataError listing every serious problem."""
    log.info("Loading %s", path)
    workbook = openpyxl.load_workbook(path, data_only=True)
    errors: list[str] = []
    sheets = {name: _read_sheet(workbook, name, errors) for name in COLUMNS}
    _stop_if(errors)

    _check_links(sheets, errors)
    _stop_if(errors)

    return _checked(sheets, workbook, today)


def load_rows(rows: dict[str, Iterable[Sequence]], today: date = settings.SNAPSHOT_DATE) -> Data:
    """The same as `load`, from each sheet's rows (header first) kept somewhere else, such as a
    database (see `master`). Raises DataError in the same way."""
    errors: list[str] = []
    sheets = {name: _read_rows(name, iter(rows.get(name, ())), errors) for name in COLUMNS}
    _stop_if(errors)
    _check_links(sheets, errors)
    _stop_if(errors)
    return _checked(sheets, None, today)


def _checked(sheets: dict, workbook, today: date) -> Data:
    for name, rows in sheets.items():
        log.debug("%s: %d rows", name, len(rows))
    warnings = _find_warnings(workbook, sheets, today)
    for warning in warnings:
        log.warning("%s", warning)
    log.info("Loaded and checked the %s, with %d warnings", "data" if workbook is None else "workbook", len(warnings))
    return _build(sheets, warnings)


def _stop_if(errors: list[str]) -> None:
    if errors:
        raise DataError("The workbook can't be used:\n" + "\n".join(f"- {e}" for e in errors))


def _read_sheet(workbook, name: str, errors: list[str]) -> list[dict]:
    if name not in workbook.sheetnames:
        errors.append(f"{name}: sheet is missing")
        return []

    return _read_rows(name, workbook[name].iter_rows(values_only=True), errors)


def _read_rows(name: str, rows: Iterator[Sequence], errors: list[str]) -> list[dict]:
    header = [str(cell).strip() if cell is not None else "" for cell in next(rows, ())]
    missing = [column for column in COLUMNS[name] if column not in header]
    if missing:
        errors.append(f"{name}: missing columns {', '.join(missing)}")
        return []

    records, seen = [], set()
    for number, row in enumerate(rows, start=2):
        if all(cell is None for cell in row):
            continue
        raw = dict(zip(header, row))
        record = {}
        for column, read in COLUMNS[name].items():
            try:
                record[column] = read(raw[column])
            except ValueError as problem:
                errors.append(f"{name} row {number}: {column} {problem}")
        if len(record) < len(COLUMNS[name]):
            continue

        key = tuple(record[column] for column in KEYS[name])
        if key in seen:
            errors.append(f"{name} row {number}: {' + '.join(key)} appears more than once")
        seen.add(key)
        records.append(record)

    if not records:
        errors.append(f"{name}: no usable rows")
    return records


def _check_links(sheets: dict, errors: list[str]) -> None:
    """Every ID must point to something that exists in the other sheets."""
    retailers = {row["Retailer_ID"] for row in sheets["Retailer_Master"]}
    preferences = {row["Retailer_ID"] for row in sheets["Retailer_Preferences"]}
    products = {row["SKU_ID"] for row in sheets["Product_Master"]}
    stock = {(row["Distributor_ID"], row["SKU_ID"]) for row in sheets["Distributor_Inventory"]}

    for retailer in sorted(retailers - preferences):
        errors.append(f"Retailer_Preferences: no row for {retailer}")
    for retailer in sorted(preferences - retailers):
        errors.append(f"Retailer_Preferences: {retailer} is not in Retailer_Master")

    for row in sheets["Purchase_History"]:
        if row["Retailer_ID"] not in retailers:
            errors.append(f"Purchase_History: {row['Retailer_ID']} is not in Retailer_Master")
        if row["SKU_ID"] not in products:
            errors.append(f"Purchase_History: {row['SKU_ID']} is not in Product_Master")

    for sku in sorted({sku for _, sku in stock} - products):
        errors.append(f"Distributor_Inventory: {sku} is not in Product_Master")
    distributors = {row["Distributor_ID"] for row in sheets["Retailer_Master"]}
    for distributor in sorted(distributors):
        for sku in sorted(products):
            if (distributor, sku) not in stock:
                errors.append(f"Distributor_Inventory: no stock row for {distributor} + {sku}")


def _find_warnings(workbook, sheets: dict, today: date) -> list[str]:
    warnings = _compare_with_readme(workbook, sheets)

    language = {r["Retailer_ID"]: r["Preferred_Language"] for r in sheets["Retailer_Master"]}
    for row in sheets["Retailer_Preferences"]:
        if row["Preferred_Language"] != language[row["Retailer_ID"]]:
            warnings.append(
                f"{row['Retailer_ID']}: language is {language[row['Retailer_ID']]} in "
                f"Retailer_Master but {row['Preferred_Language']} in Retailer_Preferences; "
                "using Retailer_Preferences"
            )

    for row in sheets["Purchase_History"]:
        if row["Order_Date"] + timedelta(days=row["Days_Since_Last_Order"]) != today:
            warnings.append(
                f"{row['Retailer_ID']} + {row['SKU_ID']}: order date {row['Order_Date']} and "
                f"{row['Days_Since_Last_Order']} days since don't add up to {today}"
            )

    for row in sheets["Distributor_Inventory"]:
        place = f"{row['Distributor_ID']} + {row['SKU_ID']}"
        if (row["Available_Stock_Units"] == 0) != (row["Stock_Status"] == "Out of stock"):
            warnings.append(
                f"{place}: status is '{row['Stock_Status']}' but stock is "
                f"{row['Available_Stock_Units']}; using the number"
            )
        if row["Last_Updated"] != today:
            warnings.append(f"{place}: stock was updated on {row['Last_Updated']}, not {today}")

    return warnings


def _compare_with_readme(workbook, sheets: dict) -> list[str]:
    if workbook is None or "README" not in workbook.sheetnames:
        return []
    records_line = next(
        (str(row[1]) for row in workbook["README"].iter_rows(values_only=True)
         if len(row) > 1 and row[0] == "Records"),
        "",
    )
    warnings = []
    for claim in records_line.split(";"):
        number = re.search(r"[\d,]*\d", claim)
        sheet = next((s for word, s in README_COUNTS.items() if word in claim), None)
        if number and sheet:
            claimed, actual = int(number[0].replace(",", "")), len(sheets[sheet])
            if claimed != actual:
                warnings.append(f"README says {claimed:,} rows in {sheet}, but there are {actual:,}")
    return warnings


def _build(sheets: dict, warnings: list[str]) -> Data:
    preferences = {row["Retailer_ID"]: row for row in sheets["Retailer_Preferences"]}
    retailers = {}
    for row in sheets["Retailer_Master"]:
        prefs = preferences[row["Retailer_ID"]]
        call_from, call_until = prefs["Preferred_Calling_Window"]
        retailers[row["Retailer_ID"]] = Retailer(
            id=row["Retailer_ID"],
            name=row["Retailer_Name"],
            city=row["City"],
            state=row["State"],
            language=prefs["Preferred_Language"],
            outlet_type=row["Outlet_Type"],
            segment=row["Retailer_Segment"],
            distributor_id=row["Distributor_ID"],
            contact_id=row["Synthetic_Contact_ID"],
            monthly_sales_inr=row["Estimated_Monthly_Sales_INR"],
            call_from=call_from,
            call_until=call_until,
            preferred_brands=prefs["Preferred_Brands"],
            order_every_days=prefs["Purchase_Frequency_Days"],
            typical_order_inr=prefs["Typical_Order_Value_INR"],
            cross_sell_hint=prefs["Cross_Sell_Opportunity"],
            do_not_call=prefs["Do_Not_Call_Flag"],
        )

    products = {
        row["SKU_ID"]: Product(
            sku=row["SKU_ID"],
            brand=row["Brand"],
            name=row["Product_Name"],
            pack_size=row["Pack_Size"],
            category=row["Category"],
            mrp_inr=row["MRP_INR"],
            price_inr=row["Distributor_Billing_Price_INR"],
            selling_unit=row["Selling_Unit"],
            min_order_units=row["MOQ_Units"],
        )
        for row in sheets["Product_Master"]
    }

    purchases: dict[str, list[Purchase]] = {retailer_id: [] for retailer_id in retailers}
    for row in sheets["Purchase_History"]:
        purchases[row["Retailer_ID"]].append(
            Purchase(
                retailer_id=row["Retailer_ID"],
                sku=row["SKU_ID"],
                order_date=row["Order_Date"],
                last_quantity=row["Last_Order_Quantity_Units"],
                previous_quantity=row["Previous_Order_Quantity_Units"],
                monthly_average=row["Average_Monthly_Quantity_Units"],
                days_since=row["Days_Since_Last_Order"],
            )
        )

    return Data(
        retailers=retailers,
        products=products,
        purchases=purchases,
        stock={
            (row["Distributor_ID"], row["SKU_ID"]): row["Available_Stock_Units"]
            for row in sheets["Distributor_Inventory"]
        },
        scenarios=[
            Scenario(
                id=row["Scenario_ID"],
                name=row["Scenario_Name"],
                setup=row["Retailer_Statement_or_Setup"],
                expected_behaviour=row["Expected_Agent_Behaviour"],
                pass_criteria=row["Pass_Criteria"],
            )
            for row in sheets["Call_Scenarios"]
        ],
        warnings=warnings,
    )


def main() -> int:
    logs.start()
    try:
        data = load()
    except (DataError, OSError) as problem:
        log.error("%s", problem)
        print(problem, file=sys.stderr)
        return 1

    do_not_call = [r.id for r in data.retailers.values() if r.do_not_call]
    print(f"Shops:            {len(data.retailers):>5,}")
    print(f"Products:         {len(data.products):>5,}")
    print(f"Purchase records: {sum(map(len, data.purchases.values())):>5,}")
    print(f"Stock records:    {len(data.stock):>5,}")
    print(f"Test scenarios:   {len(data.scenarios):>5,}")
    print(f"Do not call:      {len(do_not_call):>5,}  ({', '.join(do_not_call)})")
    print(f"\nWarnings: {len(data.warnings)}")
    for warning in data.warnings:
        print(f"- {warning}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
