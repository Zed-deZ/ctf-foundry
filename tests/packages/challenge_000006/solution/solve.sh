#!/bin/bash
python3 -ISB - <<'PY'
import json
from pathlib import Path

data = json.loads(Path("/case/rsa.json").read_text())
n = data["modulus"]
e = data["exponent"]
block_bytes = data["block_bytes"]
factor = None
if n % 2 == 0:
    factor = 2
else:
    candidate = 3
    while candidate * candidate <= n:
        if n % candidate == 0:
            factor = candidate
            break
        candidate += 2
if factor is None or factor == n // factor:
    raise SystemExit("factorization failed")
phi = (factor - 1) * (n // factor - 1)
private = pow(e, -1, phi)
raw = b"".join(pow(c, private, n).to_bytes(block_bytes, "big") for c in data["ciphertext"])
token = raw.rstrip(b"\x00").decode("ascii")
if not token or any(ch.isspace() for ch in token):
    raise SystemExit("bad token layout")
Path("/case/prize.txt").write_text(token + "\n", encoding="ascii")
print(json.dumps({"schema_version": 1, "answer": "ready"}))
PY
