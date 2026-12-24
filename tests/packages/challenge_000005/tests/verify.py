import hashlib
import json
import sys
from pathlib import Path

EXPECTED = "63d84b448b3cbf8c645a3de9c9125a17620349cdc82192ba0e8f5183881e4f7d"

submission = json.load(sys.stdin)
answer = submission.get("answer")
ok = False
if isinstance(answer, str) and answer == "ready":
    prize = Path("prize.txt")
    if prize.is_file() and not prize.is_symlink():
        try:
            token = prize.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            token = ""
        ok = bool(token) and hashlib.sha256(token.encode("utf-8")).hexdigest() == EXPECTED
print(json.dumps({"schema_version": 1, "passed": ok, "score": int(ok),
                  "code": "ok" if ok else "rejected"}))
