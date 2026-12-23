"""Re-run real CLI acceptance and publish evidence only on a successful run."""
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
os.chdir(root)
os.umask(0o077)
evidence = Path("evidence")
evidence.mkdir(exist_ok=True)


def cli(*args):
    return json.loads(subprocess.check_output([sys.executable, "-m", "foundry", *args]))


def check(condition, message):
    if not condition:
        raise SystemExit(message)


tests = subprocess.run([sys.executable, "-m", "unittest", "discover", "-v"],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
sys.stdout.buffer.write(tests.stdout)
tests.check_returncode()
report = {"python": platform.python_version(),
          "bubblewrap": subprocess.check_output(["/usr/bin/bwrap", "--version"], text=True).strip(),
          "runtime": cli("prepare"), "split": "dev", "ingestion": [], "challenges": {}}
with tempfile.TemporaryDirectory() as tmp:
    base = ["--db", Path(tmp, "dev.sqlite")]
    for item in sorted(Path("tests/fixtures").glob("*/entry.json")):
        entry = cli(*base, "ingest", item, "--policy", "tests/fixtures/policy.json")
        report["ingestion"].append(entry)
    sample = cli(*base, "sample", "--split", "dev", "--seed", "example")["context"]
    check(sample["pools"]["environment"][0]["verification"]["status"] == "verified", "missing receipt")
    report["selected"] = {pool: [entry["id"] for entry in items]
                          for pool, items in sample["pools"].items()}
    cli(*base, "assets", "--split", "dev", "dev-meter", Path(tmp, "export"))
    check(Path(tmp, "export/meter.py").read_bytes() ==
          Path("tests/fixtures/environment/assets/meter.py").read_bytes(), "asset mismatch")
traces = {}
for case in ("challenge_000001", "challenge_000002"):
    result = cli("verify", Path("tests/packages", case))
    check(result["initial_sha256"] == result["reset_sha256"], "reset mismatch")
    check(result["verdict"]["passed"] and result["controls"] == {"negative": 2, "positive": 1},
          "acceptance failed")
    trace = Path(result["trace"]).read_bytes()
    rows = [json.loads(row) for row in trace.splitlines()]
    check([r["seq"] for r in rows] == list(range(len(rows)))
          and rows[-1]["event"] == "destroy" and rows[-2]["event"] == "verdict"
          and all(r["split"] == "dev" and r["actor"] == "reference" for r in rows),
          "incomplete or misclassified trace")
    result["trace"] = str(evidence / f"{case}.jsonl")
    result["events"] = len(rows)
    report["challenges"][case] = result
    traces[result["trace"]] = trace
    print(case, "PASS", result["initial_sha256"], "events", len(rows))
for path, content in traces.items():
    Path(path).write_bytes(content)
(evidence / "tests.txt").write_bytes(tests.stdout)
(evidence / "run.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
print("Evidence saved in", evidence.resolve())
