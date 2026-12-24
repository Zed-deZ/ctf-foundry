"""Re-run real CLI acceptance and publish evidence only on a successful run."""
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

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


baseline = json.loads(Path("tests/regression-baseline.json").read_text())


def check_frozen():
    observed = {path: hashlib.sha256(Path(path).read_bytes()).hexdigest()
                for path in baseline["frozen_sha256"]}
    check(observed == baseline["frozen_sha256"], "frozen pool contract or collector kit changed")
    with ZipFile("collector-kit-v1.zip") as archive:
        for name in archive.namelist():
            check(archive.read(name) == Path(name).read_bytes(), "collector preflight drift: " + name)
    return observed


check_frozen()
with tempfile.TemporaryDirectory() as tmp:
    tests = subprocess.run([sys.executable, "-m", "unittest", "discover", "-v"],
                           env=dict(os.environ, FOUNDRY_TEST_EVIDENCE=tmp),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    sys.stdout.buffer.write(tests.stdout)
    tests.check_returncode()
    infra = {file.stem: json.loads(file.read_text()) for file in Path(tmp).glob("*.json")}
    check(set(infra) == {"native", "python_tools", "limits", "pair", "service_reset", "rebuild"},
          "missing runtime integration evidence")
    check(b"skipped=" not in tests.stdout, "skipped regression checks")

infra["runtime_lock"] = json.loads(Path("config/runtime.lock.json").read_bytes())
report = {"python": platform.python_version(),
          "bubblewrap": subprocess.check_output(["/usr/bin/bwrap", "--version"], text=True).strip(),
          "runtime": cli("prepare"), "split": "dev", "ingestion": [], "challenges": {},
          "infrastructure": "evidence/infrastructure.json"}
check(report["runtime"]["runtime_sha256"] == infra["native"]["runtime_sha256"]
      == infra["runtime_lock"]["runtime_sha256"] == infra["rebuild"]["clean_image_sha256"],
      "runtime changed during verification")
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
for case, expected in baseline["initial_sha256"].items():
    result = cli("verify", Path("tests/packages", case))
    check(result["initial_sha256"] == result["reset_sha256"] == expected, case + " baseline mismatch")
    check(result["runtime_sha256"] == report["runtime"]["runtime_sha256"], "runtime mismatch")
    verifier = json.loads(Path("tests/packages", case, "metadata.json").read_text()).get("verifier")
    controls = result["controls"]
    if verifier == "stdio-v2":
        ok_controls = (isinstance(controls, dict)
                       and set(controls) == {"positive", "negative", "derived_negative"}
                       and controls["positive"] >= 1 and controls["negative"] >= 2
                       and controls["derived_negative"] == controls["positive"])
    else:
        ok_controls = controls == {"negative": 2, "positive": 1}
    check(result["verdict"]["passed"] and ok_controls, "acceptance failed")
    trace = Path(result["trace"]).read_bytes()
    rows = [json.loads(row) for row in trace.splitlines()]
    check([r["seq"] for r in rows] == list(range(len(rows)))
          and rows[-1]["event"] == "destroy" and rows[-2]["event"] == "verdict"
          and all(r["split"] == "dev" and r["actor"] == "reference" for r in rows),
          "incomplete or misclassified trace")
    resets = [r["data"]["initial_sha256"] for r in rows if r["event"] == "reset"]
    check(resets == [expected, expected], "trace reset mismatch")
    result["baseline_match"] = True
    result["trace"] = str(evidence / f"{case}.jsonl")
    result["events"] = len(rows)
    report["challenges"][case] = result
    traces[result["trace"]] = trace
    print(case, "PASS", result["initial_sha256"], "events", len(rows))
infra["frozen_sha256"] = check_frozen()
(evidence / "infrastructure.json").write_text(json.dumps(infra, indent=2, sort_keys=True) + "\n")
for path, content in traces.items():
    Path(path).write_bytes(content)
(evidence / "tests.txt").write_bytes(tests.stdout)
(evidence / "run.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
print("Evidence saved in", evidence.resolve())
