from datetime import time

import openpyxl
import pytest

from sales_brain import settings
from sales_brain.data import DataError, load


@pytest.fixture(scope="module")
def data():
    return load()


@pytest.fixture
def broken(tmp_path):
    """Load a copy of the workbook after changing it. The original is never touched."""

    def change_and_load(change):
        workbook = openpyxl.load_workbook(settings.DATA_FILE)
        change(workbook)
        path = tmp_path / "changed.xlsx"
        workbook.save(path)
        return load(path)

    return change_and_load


def set_cell(sheet, column, row, value):
    def change(workbook):
        header = [cell.value for cell in workbook[sheet][1]]
        workbook[sheet].cell(row=row, column=header.index(column) + 1).value = value

    return change


def test_reads_every_record(data):
    assert len(data.retailers) == 100
    assert len(data.products) == 20
    assert sum(map(len, data.purchases.values())) == 1000
    assert len(data.stock) == 200
    assert len(data.scenarios) == 19


def test_joins_a_shop_with_its_preferences(data):
    shop = data.retailers["R003"]
    assert (shop.name, shop.city, shop.language) == ("Friends Provisions", "Delhi", "Hindi")
    assert (shop.call_from, shop.call_until) == (time(15), time(17))
    assert shop.preferred_brands == ("Parachute", "Nihar")
    assert shop.order_every_days == 12
    assert not shop.do_not_call


def test_finds_do_not_call_shops(data):
    assert {r.id for r in data.retailers.values() if r.do_not_call} == {"R001", "R025", "R082"}


def test_order_price_is_billing_price_not_mrp(data):
    assert data.products["P001"].price_inr == 176
    assert data.products["P001"].mrp_inr == 220


def test_stock_comes_from_the_shops_own_distributor(data):
    assert data.retailers["R003"].distributor_id == "D001"
    assert data.stock_for("R003", "P001") == data.stock["D001", "P001"] == 134


def test_only_warnings_are_the_two_wrong_readme_counts(data):
    assert data.warnings == [
        "README says 100 rows in Distributor_Inventory, but there are 200",
        "README says 20 rows in Call_Scenarios, but there are 19",
    ]


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda wb: wb.remove(wb["Product_Master"]), "Product_Master: sheet is missing"),
        (set_cell("Product_Master", "MRP_INR", 1, "Price"), "missing columns MRP_INR"),
        (set_cell("Product_Master", "Distributor_Billing_Price_INR", 2, None), "row 2"),
        (set_cell("Distributor_Inventory", "Available_Stock_Units", 2, -5), "at least 0"),
        (set_cell("Retailer_Preferences", "Do_Not_Call_Flag", 2, "maybe"), "Yes or No"),
        (set_cell("Retailer_Preferences", "Preferred_Calling_Window", 2, "evening"), "time range"),
        (set_cell("Retailer_Master", "Retailer_ID", 3, "R001"), "R001 appears more than once"),
        (set_cell("Retailer_Master", "Distributor_ID", 2, "D999"), "no stock row for D999"),
        (set_cell("Purchase_History", "SKU_ID", 2, "P999"), "P999 is not in Product_Master"),
        (lambda wb: wb["Retailer_Preferences"].delete_rows(2), "no row for R001"),
    ],
)
def test_stops_on_data_that_could_cause_a_wrong_order(broken, change, message):
    with pytest.raises(DataError, match=message):
        broken(change)


def test_warns_when_stock_status_and_number_disagree(broken):
    data = broken(set_cell("Distributor_Inventory", "Stock_Status", 2, "Out of stock"))
    assert any("D001 + P001" in w and "using the number" in w for w in data.warnings)
    assert data.stock["D001", "P001"] == 134
