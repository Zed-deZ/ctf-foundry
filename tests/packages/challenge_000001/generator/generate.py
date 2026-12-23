import csv
import json
from pathlib import Path

parameters = json.loads(Path("/payload/parameters.json").read_text())
with open("ledger.csv", "w", newline="") as f:
    writer = csv.writer(f)
    writer.writerow(parameters["columns"])
    writer.writerows(json.loads(Path("source.json").read_text()))
