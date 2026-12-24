import json
import re
from pathlib import Path

assert not Path("toyvault.py.in").exists()
puzzle = json.loads(Path("puzzle.json").read_text())
assert puzzle["kind"] == "toy-code-lock"
alphabet = puzzle["alphabet"]
length = puzzle["length"]
assert isinstance(alphabet, str) and len(set(alphabet)) == len(alphabet)
assert type(length) is int and 3 <= length <= len(alphabet)
guesses = puzzle["guesses"]
assert isinstance(guesses, list) and 3 <= len(guesses) <= 8
for guess in guesses:
    assert set(guess) == {"code", "exact", "misplaced"}
    assert len(guess["code"]) == length and len(set(guess["code"])) == length
    assert all(c in alphabet for c in guess["code"])
    assert type(guess["exact"]) is int and type(guess["misplaced"]) is int
    assert 0 <= guess["exact"] <= length and 0 <= guess["misplaced"] <= length
fmt = puzzle["format"]
assert set(fmt) == {"vault", "marker"}
assert re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,23}", fmt["vault"])
assert re.fullmatch(r"[A-Z0-9]{4,12}", fmt["marker"])
data = Path(fmt["vault"]).read_bytes()
assert 16 <= len(data) <= 1024
source = Path("toyvault.py").read_text()
compile(source, "toyvault.py", "exec")
assert "__VAULT_FILE__" not in source and "__VAULT_MAGIC__" not in source
assert ('VAULT_FILE = "' + fmt["vault"] + '"') in source
assert ('MAGIC = b"' + fmt["marker"] + '\\n"') in source
assert "def unmask(" in source
