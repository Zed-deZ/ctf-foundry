#!/bin/bash
python3 -ISB - <<'PY'
import json
import socket
from pathlib import Path

with socket.create_connection(("127.0.0.1", 23613), timeout=3) as sock:
    sock.settimeout(3)
    sock.sendall(b"LMLM\n")
    data = b""
    while b"\n" not in data:
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            break
        if not chunk:
            break
        data += chunk
lines = [row for row in data.splitlines() if row.startswith(b"WIN ")]
if len(lines) != 1 or not lines[0][4:].strip():
    raise SystemExit("no token returned")
Path("/case/prize.txt").write_bytes(lines[0][4:].strip() + b"\n")
print(json.dumps({"schema_version": 1, "answer": "ready"}))
PY
