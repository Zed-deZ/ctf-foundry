"""Prepare and test the collector kit, explicitly excluding operator code and secrets."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

root = Path(__file__).resolve().parents[1]
out = root / "collector-kit-v1.zip"
sources = [
    "check.py", "requirements.lock", "foundry/__init__.py", "foundry/contracts.py",
    "foundry/candidate.py", "foundry/files.py", "contracts/README.md",
]
for pool in ("environment", "seed", "exemplar"):
    sources += [f"contracts/{pool}.schema.json", f"tests/fixtures/{pool}/entry.json"]
sources.append("tests/fixtures/environment/assets/meter.py")
with ZipFile(out, "w") as z:
    for source in sorted(sources):
        info = ZipInfo(source)
        info.compress_type = ZIP_DEFLATED
        z.writestr(info, (root / source).read_bytes())
with tempfile.TemporaryDirectory() as tmp:
    with ZipFile(out) as z:
        z.extractall(tmp)
    paths = sorted(Path(tmp).glob("tests/fixtures/*/entry.json"))
    result = subprocess.check_output([sys.executable, "-E", "check.py", *paths], cwd=tmp)
    rows = [json.loads(line) for line in result.splitlines()]
    if len(rows) != 3 or not all(r["status"] == "checked_only" for r in rows):
        raise SystemExit("collector kit preflight failed")
print(out)
