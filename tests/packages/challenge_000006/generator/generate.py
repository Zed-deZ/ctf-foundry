import json
import re
from pathlib import Path


def fail(message):
    raise SystemExit(message)


def is_prime(n):
    if n < 2:
        return False
    d = 2
    while d * d <= n:
        if n % d == 0:
            return False
        d += 1 if d == 2 else 2
    return True


parameters = json.loads(Path("/payload/parameters.json").read_text())
keys = {"token", "p", "q", "e", "block_bytes"}
if not isinstance(parameters, dict) or set(parameters) != keys:
    fail("bad parameters")
token = parameters["token"]
p = parameters["p"]
q = parameters["q"]
e = parameters["e"]
block_bytes = parameters["block_bytes"]
if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_{}-]{8,64}", token):
    fail("bad token")
if type(p) is not int or type(q) is not int or not (1024 <= p < 65536 and 1024 <= q < 65536):
    fail("bad primes")
if p == q or not is_prime(p) or not is_prime(q):
    fail("bad primes")
if type(e) is not int or not 3 <= e < 1 << 31:
    fail("bad exponent")
if type(block_bytes) is not int or block_bytes not in (2, 3):
    fail("bad block_bytes")
n = p * q
if n <= 256 ** block_bytes:
    fail("modulus too small for block size")
phi = (p - 1) * (q - 1)
a, b = e, phi
while b:
    a, b = b, a % b
if a != 1:
    fail("exponent not coprime")
private = pow(e, -1, phi)
raw = token.encode("ascii")
values = []
for offset in range(0, len(raw), block_bytes):
    chunk = raw[offset:offset + block_bytes].ljust(block_bytes, b"\x00")
    values.append(pow(int.from_bytes(chunk, "big"), e, n))
decoded = b"".join(pow(c, private, n).to_bytes(block_bytes, "big") for c in values)
if decoded.rstrip(b"\x00") != raw:
    fail("roundtrip mismatch")
template = Path("rsa.json.in").read_text()
source = (template.replace("__BLOCK_BYTES__", str(block_bytes))
          .replace("__N__", str(n))
          .replace("__E__", str(e))
          .replace("__CIPHERTEXT__", ", ".join(str(c) for c in values)))
for marker in ("__BLOCK_BYTES__", "__N__", "__E__", "__CIPHERTEXT__"):
    if marker in source:
        fail("unresolved template placeholder")
Path("rsa.json").write_text(source)
