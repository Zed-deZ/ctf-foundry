#!/bin/bash
python3 -ISB - <<'PY'
import json
from pathlib import Path

rows = [json.loads(s) for s in Path("readings.jsonl").read_text().splitlines()]
display = {row["station"]: row["value"] for row in sorted(rows, key=lambda r: r["seq"])}
Path("display.json").write_text(json.dumps(display))
print(json.dumps({"schema_version": 1, "answer": "ready"}))
PY
