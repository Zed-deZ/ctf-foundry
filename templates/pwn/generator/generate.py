import json
import re
import subprocess
from pathlib import Path


def fail(message):
    raise SystemExit(message)


parameters = json.loads(Path("/payload/parameters.json").read_text())
if not isinstance(parameters, dict) or set(parameters) != {"banner", "note_limit"}:
    fail("bad parameters")
banner = parameters["banner"]
limit = parameters["note_limit"]
if not isinstance(banner, str) or not re.fullmatch(r"[a-z0-9_]{1,16}", banner):
    fail("bad banner")
if type(limit) is not int or not 176 <= limit <= 240:
    fail("bad note_limit")

template = Path("gate.c.in").read_text()
source = template.replace("__BANNER__", banner).replace("__NOTE_LIMIT__", str(limit))
if "__BANNER__" in source or "__NOTE_LIMIT__" in source:
    fail("unresolved template placeholder")
Path("gate.c").write_text(source)
subprocess.run([
    "gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
    "-Wno-format-security", "-D_FORTIFY_SOURCE=2", "-fstack-protector-strong",
    "-fPIE", "-pie", "-Wl,-z,relro,-z,now", "-o", "gate", "gate.c",
], check=True)
