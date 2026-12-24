"""Emit an operator-reviewable candidate without updating the trusted runtime lock."""
import json
from pathlib import Path
import tempfile

from foundry.runtime import build, manifest

with tempfile.TemporaryDirectory() as tmp:
    image = Path(tmp, "root")
    build(image)
    print(json.dumps(manifest(image), indent=2, sort_keys=True))
