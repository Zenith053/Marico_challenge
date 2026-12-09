"""How long the workbook takes to load as it grows. python -m experiments.scale_workbook SHOPS"""

import json
import sys
import time
from pathlib import Path

import openpyxl

from sales_brain import settings
from sales_brain.data import load

shops = int(sys.argv[1])
source = openpyxl.load_workbook(settings.DATA_FILE, read_only=True, data_only=True)
sheets = {ws.title: [list(row) for row in ws.iter_rows(values_only=True)] for ws in source}
masters = sheets["Retailer_Master"]
head = masters[0]
rid, did = head.index("Retailer_ID"), head.index("Distributor_ID")
real = masters[1:]
preferences = {row[0]: row for row in sheets["Retailer_Preferences"][1:]}
bought = {}
for row in sheets["Purchase_History"][1:]:
    bought.setdefault(row[1], []).append(row)
stock = {}
for row in sheets["Distributor_Inventory"][1:]:
    stock.setdefault(row[0], []).append(row)
real_distributors = sorted(stock)

out = openpyxl.Workbook(write_only=True)
for name in ("README", "Product_Master", "Call_Scenarios"):
    sheet = out.create_sheet(name)
    for row in sheets[name]:
        sheet.append(row)
master, prefs, history, inventory = (out.create_sheet(n) for n in
                                     ("Retailer_Master", "Retailer_Preferences", "Purchase_History", "Distributor_Inventory"))
master.append(head)
prefs.append(sheets["Retailer_Preferences"][0])
history.append(sheets["Purchase_History"][0])
inventory.append(sheets["Distributor_Inventory"][0])
distributors = max(1, shops // 500)
for number in range(distributors):
    for row in stock[real_distributors[number % len(real_distributors)]]:
        inventory.append([f"D{number:05d}", *row[1:]])
rows = 0
for number in range(shops):
    model = real[number % len(real)]
    shop = f"R{number:07d}"
    row = list(model)
    row[rid], row[did] = shop, f"D{number % distributors:05d}"
    master.append(row)
    prefs.append([shop, *preferences[model[rid]][1:]])
    for purchase in bought.get(model[rid], []):
        rows += 1
        history.append([f"T{rows:08d}", shop, *purchase[2:]])
path = Path(f"/var/tmp/marico-scale/workbook_{shops}.xlsx")
out.save(path)
start = time.perf_counter()
data = load(path)
print(json.dumps({"shops": shops, "purchase_rows": rows, "megabytes": round(path.stat().st_size / 2**20, 1),
                  "load_seconds": round(time.perf_counter() - start, 1), "shops_loaded": len(data.retailers)}))
path.unlink()
