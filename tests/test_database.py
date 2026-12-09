"""Many calls at once: the database must never sell the same units twice, and on MySQL calls
to other distributors' shops must not wait for each other."""

import threading
import time

import pytest

from sales_brain import settings
from sales_brain.data import load
from sales_brain.database import Database, Row, is_mysql
from sales_brain.store import Store


@pytest.fixture(scope="module")
def workbook():
    return load()


def _order(store: Store, call_id: str, shop: str, distributor: str, units: int) -> list[str]:
    store.start_call(call_id, shop, settings.TODAY)
    return store.save_order(
        {"order_id": f"O-{call_id}", "call_id": call_id, "distributor_id": distributor, "total_inr": units * 100,
         "confirmation_status": "confirmed", "items": [{"sku": "P001", "units": units, "price_inr": 100}]},
        {"P001": 1.0},
    )


def test_the_last_units_go_to_one_call(workbook):
    Store(workbook).set_stock("D001", "P001", 10)
    stores = [Store(workbook) for _ in range(2)]
    start, results = threading.Barrier(2), {}

    def line(number: int) -> None:
        start.wait()
        results[number] = _order(stores[number], f"race-{number}", ("R001", "R002")[number], "D001", 10)

    threads = [threading.Thread(target=line, args=(n,)) for n in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert sorted(results.values()) == [[], ["P001"]]  # one got them, the other was told there aren't enough
    assert Store(workbook).stock("D001", "P001") == 0


def test_other_distributors_shops_do_not_wait(workbook):
    if not is_mysql(settings.DATABASE):
        pytest.skip("SQLite locks the whole file; MySQL only the rows (run with MARICO_TEST_MYSQL=1)")
    holder = Store(workbook)
    with holder._together():  # a call to a D001 shop is saving its order and holds D001's Parachute stock
        holder._db.execute("SELECT units FROM stock WHERE distributor_id = 'D001' AND sku = 'P001' FOR UPDATE")
        started = time.perf_counter()
        assert _order(Store(workbook), "other-shop", "R011", "D002", 5) == []
        assert time.perf_counter() - started < 2  # didn't wait for D001

        same, done = Store(workbook), threading.Event()
        waiting = threading.Thread(target=lambda: (_order(same, "same-stock", "R002", "D001", 5), done.set()))
        waiting.start()
        assert not done.wait(1)  # the same stock waits its turn...
    assert done.wait(10)  # ...and goes on once the first call has saved
    waiting.join()
    assert Store(workbook).stock("D001", "P001") == 134 - 5


def test_rows_work_alike_on_both():
    row = Row({"sku": 0, "units": 1}, ("P001", 4))
    assert (row["sku"], row[1], tuple(row), row.keys(), len(row)) == ("P001", 4, ("P001", 4), ["sku", "units"], 2)


def test_queries_are_written_once(tmp_path):
    sqlite = Database(tmp_path / "x.db")
    assert sqlite.pick("INSERT OR IGNORE", "INSERT IGNORE") == "INSERT OR IGNORE" and not sqlite.mysql
    sqlite.script("CREATE TABLE t (a TEXT); INSERT INTO t VALUES ('x');")
    with pytest.raises(ZeroDivisionError), sqlite.transaction():
        sqlite.execute("INSERT INTO t VALUES (?)", ("y",))
        1 / 0
    assert [tuple(r) for r in sqlite.execute("SELECT a FROM t")] == [("x",)]  # nothing half saved
