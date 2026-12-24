import json
from pathlib import Path

keys = json.loads(Path("/payload/parameters.json").read_text())["keys"]
with open("readings.jsonl", "w") as f:
    for row in json.loads(Path("source.json").read_text()):
        print(json.dumps(dict(zip(keys, row))), file=f)
