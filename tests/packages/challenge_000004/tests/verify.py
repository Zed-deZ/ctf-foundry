import hashlib
import json
import sys
from pathlib import Path

EXPECTED = "1280e2e89c82cef00d5e3ef61dc1bebe9fa62640b6822eae9330ee9ca2992762"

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
