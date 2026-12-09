"""Shop data in the database instead of the workbook, read one distributor at a time."""

import pytest

from sales_brain import master, settings
from sales_brain.data import DataError, load
from sales_brain.database import Database, is_mysql


@pytest.fixture(scope="module")
def workbook():
    return load()


@pytest.fixture
def database(tmp_path):
    database = Database(settings.DATABASE if is_mysql(settings.DATABASE) else tmp_path / "master.db")
    yield database
    database.close()


def test_the_whole_workbook_comes_back_the_same(database, workbook):
    counts = master.import_workbook(database)
    assert counts["Retailer_Master"] == 100 and counts["Purchase_History"] == 1000
    again = master.load_part(database)
    for part in ("retailers", "products", "purchases", "stock", "scenarios"):
        assert getattr(again, part) == getattr(workbook, part), part


def test_one_distributor_at_a_time(database, workbook):
    master.import_workbook(database)
    part = master.load_part(database, ["D001"])
    assert set(part.retailers) == {s.id for s in workbook.retailers.values() if s.distributor_id == "D001"}
    assert {d for d, _ in part.stock} == {"D001"} and len(part.products) == 20
    assert part.purchases == {shop: workbook.purchases[shop] for shop in part.retailers}


def test_bad_rows_are_stopped_as_in_the_workbook(database):
    master.import_workbook(database)
    database.execute(f"UPDATE {master.TABLES['Purchase_History']} SET Last_Order_Quantity_Units = -1 WHERE Retailer_ID = 'R003'")
    with pytest.raises(DataError, match="Last_Order_Quantity_Units should be at least 0"):
        master.load_part(database, ["D001"])
    assert master.load_part(database, ["D002"]).retailers  # other distributors still load
