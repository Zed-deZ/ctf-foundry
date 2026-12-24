import json
from pathlib import Path

assert json.loads(Path("display.json").read_text()) == {}
rows = [json.loads(s) for s in Path("readings.jsonl").read_text().splitlines()]
assert len(rows) == 4 and all(type(row["seq"]) is int for row in rows)
