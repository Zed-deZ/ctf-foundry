import os
from pathlib import Path

assert not Path("lantern.c").exists() and not Path("lantern.c.in").exists()
binary = Path("lantern")
data = binary.read_bytes()
assert data.startswith(b"\x7fELF")
assert os.access(binary, os.X_OK)
assert 8192 <= len(data) <= 65536
for marker in (b"BEST", b"SCORE", b"NO PRIZE", b"WIN %s", b"INVALID", b"/flag"):
    assert marker in data, marker
