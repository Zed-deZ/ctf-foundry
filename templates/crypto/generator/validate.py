import json
from pathlib import Path

assert not Path("rsa.json.in").exists()
text = Path("rsa.json").read_text()
assert "__BLOCK_BYTES__" not in text and "__N__" not in text
assert "__E__" not in text and "__CIPHERTEXT__" not in text
data = json.loads(text)
assert data["scheme"] == "toy-rsa-block"
block_bytes = data["block_bytes"]
assert type(block_bytes) is int and block_bytes in (2, 3)
n = data["modulus"]
e = data["exponent"]
assert type(n) is int and n > 256 ** block_bytes
assert type(e) is int and 3 <= e < 1 << 31
blocks = data["ciphertext"]
assert isinstance(blocks, list) and 1 <= len(blocks) <= 128
assert all(type(c) is int and 0 <= c < n for c in blocks)
assert 64 <= len(text.encode()) <= 8192
