#!/bin/bash
python3 -ISB - <<'PY'
import hashlib
import itertools
import json
from pathlib import Path

puzzle = json.loads(Path("/case/puzzle.json").read_text())
alphabet = puzzle["alphabet"]
length = puzzle["length"]
guesses = puzzle["guesses"]


def feedback(code, guess):
    exact = sum(a == b for a, b in zip(code, guess))
    common = len(set(code) & set(guess))
    return exact, common - exact


matches = []
for item in itertools.permutations(alphabet, length):
    code = "".join(item)
    if all(feedback(code, g["code"]) == (g["exact"], g["misplaced"]) for g in guesses):
        matches.append(code)
if len(matches) != 1:
    raise SystemExit("lock does not have a unique code")
code = matches[0]
fmt = puzzle["format"]
data = Path("/case", fmt["vault"]).read_bytes()
stream = bytearray()
counter = 0
while len(stream) < len(data):
    stream.extend(hashlib.sha256(("%s:%d" % (code, counter)).encode("utf-8")).digest())
    counter += 1
plain = bytes(a ^ b for a, b in zip(data, stream[:len(data)]))
magic = fmt["marker"].encode("ascii") + b"\n"
if not plain.startswith(magic):
    raise SystemExit("vault marker mismatch")
token = plain[len(magic):].strip().decode("ascii")
if not token or any(ch.isspace() for ch in token):
    raise SystemExit("bad token layout")
Path("/case/prize.txt").write_text(token + "\n", encoding="ascii")
print(json.dumps({"schema_version": 1, "answer": "ready"}))
PY
