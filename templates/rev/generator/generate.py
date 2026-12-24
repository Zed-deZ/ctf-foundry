import json
import subprocess
from pathlib import Path


def fail(message):
    raise SystemExit(message)


parameters = json.loads(Path("/payload/parameters.json").read_text())
if not isinstance(parameters, dict) or set(parameters) != {"max_length", "win_score", "weights"}:
    fail("bad parameters")
max_length = parameters["max_length"]
win_score = parameters["win_score"]
weights = parameters["weights"]
if type(max_length) is not int or not 3 <= max_length <= 9:
    fail("bad max_length")
if type(win_score) is not int or not 1 <= win_score <= 60:
    fail("bad win_score")
if not isinstance(weights, dict) or set(weights) != {"L", "M", "N"}:
    fail("bad weights")
if any(type(value) is not int or not 0 <= value <= 20 for value in weights.values()):
    fail("bad weights")
if win_score > max_length * max(weights.values()):
    fail("unreachable win_score")

text = (Path("lantern.c.in").read_text()
        .replace("__ROW_CAP__", str(max_length + 2))
        .replace("__MAX_LEN__", str(max_length))
        .replace("__WIN_SCORE__", str(win_score))
        .replace("__W_L__", str(weights["L"]))
        .replace("__W_M__", str(weights["M"]))
        .replace("__W_N__", str(weights["N"])))
if "__" in text:
    fail("unresolved template placeholder")
Path("lantern.c").write_text(text)
subprocess.run([
    "gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
    "-D_FORTIFY_SOURCE=2", "-fstack-protector-strong", "-fPIE", "-pie",
    "-Wl,-z,relro,-z,now", "-s", "-o", "lantern", "lantern.c",
], check=True)
