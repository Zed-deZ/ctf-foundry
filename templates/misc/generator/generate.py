import hashlib
import itertools
import json
import re
from pathlib import Path


def fail(message):
    raise SystemExit(message)


def feedback(secret, guess):
    exact = sum(a == b for a, b in zip(secret, guess))
    common = len(set(secret) & set(guess))
    return exact, common - exact


parameters = json.loads(Path("/payload/parameters.json").read_text())
keys = {"token", "alphabet", "length", "secret", "guesses", "vault_file", "marker"}
if not isinstance(parameters, dict) or set(parameters) != keys:
    fail("bad parameters")
token = parameters["token"]
alphabet = parameters["alphabet"]
length = parameters["length"]
secret = parameters["secret"]
guesses = parameters["guesses"]
vault_file = parameters["vault_file"]
marker = parameters["marker"]
if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_{}-]{8,64}", token):
    fail("bad token")
if (not isinstance(alphabet, str) or not re.fullmatch(r"[A-Z]{4,6}", alphabet) or
        len(set(alphabet)) != len(alphabet)):
    fail("bad alphabet")
if type(length) is not int or not 3 <= length <= len(alphabet):
    fail("bad length")
if (not isinstance(secret, str) or len(secret) != length or
        len(set(secret)) != length or any(c not in alphabet for c in secret)):
    fail("bad secret")
if (not isinstance(guesses, list) or not 3 <= len(guesses) <= 8 or
        len(set(guesses)) != len(guesses) or
        any(not isinstance(g, str) or len(g) != length or len(set(g)) != length or
            any(c not in alphabet for c in g) or g == secret for g in guesses)):
    fail("bad guesses")
if (not isinstance(vault_file, str) or
        not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,23}", vault_file)):
    fail("bad vault_file")
if not isinstance(marker, str) or not re.fullmatch(r"[A-Z0-9]{4,12}", marker):
    fail("bad marker")
expected_feedback = [feedback(secret, g) for g in guesses]
candidates = []
for item in itertools.permutations(alphabet, length):
    code = "".join(item)
    if all(feedback(code, g) == fb for g, fb in zip(guesses, expected_feedback)):
        candidates.append(code)
if candidates != [secret]:
    fail("clues do not identify a unique unlock code")
puzzle = {
    "kind": "toy-code-lock",
    "alphabet": alphabet,
    "length": length,
    "guesses": [{"code": g, "exact": ex, "misplaced": mi}
                for g, (ex, mi) in zip(guesses, expected_feedback)],
    "format": {"vault": vault_file, "marker": marker},
}
Path("puzzle.json").write_text(json.dumps(puzzle, indent=2) + "\n")
template = Path("toyvault.py.in").read_text()
tool = template.replace("__VAULT_FILE__", vault_file).replace("__VAULT_MAGIC__", marker)
if "__VAULT_FILE__" in tool or "__VAULT_MAGIC__" in tool:
    fail("unresolved template placeholder")
Path("toyvault.py").write_text(tool)
plain = marker.encode("ascii") + b"\n" + token.encode("ascii") + b"\n"
stream = bytearray()
counter = 0
while len(stream) < len(plain):
    stream.extend(hashlib.sha256(("%s:%d" % (secret, counter)).encode("utf-8")).digest())
    counter += 1
masked = bytes(a ^ b for a, b in zip(plain, stream[:len(plain)]))
Path(vault_file).write_bytes(masked)
