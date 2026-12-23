import json
import sys
from pathlib import Path

submission = json.load(sys.stdin)
try:
    data = json.loads(Path("display.json").read_text())
    passed = (submission["answer"] == "ready" and data == {"oak": 7, "pine": 9}
              and all(type(v) is int for v in data.values()))
except (OSError, ValueError, RecursionError):
    passed = False
print(json.dumps({"schema_version": 1, "passed": passed, "score": int(passed),
                  "code": "ok" if passed else "incorrect"}))
