import json
import sys

value = json.load(sys.stdin)["answer"]
passed = type(value) is int and value == 11
print(json.dumps({"schema_version": 1, "passed": passed, "score": int(passed),
                  "code": "ok" if passed else "incorrect"}))
