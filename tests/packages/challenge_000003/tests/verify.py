import hashlib
import json
import sys
from pathlib import Path

EXPECTED = "00ae4d99fbbdcabd204b5313e09c83e1c476af4f5c2a75685cc64410e4b19e46"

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
