#!/bin/bash
python3 -ISB - <<'PY'
import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("toyfs", "/case/toyfs.py")
toyfs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(toyfs)
data, entries = toyfs.load("/case/evidence.img")
recovered = []
for entry in entries:
    if entry["flags"] & 2:
        plain = toyfs.payload(data, entry)
        lines = plain.split(b"\n")
        if len(lines) >= 2 and lines[0] == b"toyfs sealed record v1":
            recovered.append(lines[1].strip())
if len(recovered) != 1 or not recovered[0]:
    raise SystemExit("no recoverable record")
token = recovered[0].decode("ascii")
if any(ch.isspace() for ch in token):
    raise SystemExit("bad token layout")
Path("/case/prize.txt").write_text(token + "\n", encoding="ascii")
print(json.dumps({"schema_version": 1, "answer": "ready"}))
PY
