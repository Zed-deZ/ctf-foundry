import csv

with open("ledger.csv") as f:
    rows = list(csv.DictReader(f))
assert len(rows) == 5 and len({r["id"] for r in rows}) == 3
assert rows[-1]["status"] == "void"
