import os
from pathlib import Path

source = Path("gate.c").read_text()
assert "__BANNER__" not in source and "__NOTE_LIMIT__" not in source
assert 'dprintf(fd, "hello ");' in source
assert "static size_t note_limit = 192;" in source
assert 'fopen("/flag", "r")' in source
gate = Path("gate")
data = gate.read_bytes()
assert data.startswith(b"\x7fELF")
assert os.access(gate, os.X_OK)
assert 8192 <= len(data) <= 65536
for marker in (b"tag> ", b"note> ", b"stored", b"WIN %s", b"/flag"):
    assert marker in data, marker
