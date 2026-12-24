#!/bin/bash
python3 -ISB - <<'PY'
import csv
import json

with open("ledger.csv") as f:
    latest = {r["id"]: r for r in csv.DictReader(f)}
total = sum(int(v["count"]) for v in latest.values() if v["status"] == "live")
print(json.dumps({"schema_version": 1, "answer": total}))
PY
