"""env-v1 profile tests: schema, Challenge immutability, strict sampling,
hand-built env packages, scripted agent loop and CLI resume behavior.

Only temporary directories are used; the real registry is copied before reading.
"""
import contextlib
import io
import json
import os
import shutil
import sqlite3
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from foundry.challenge import Challenge
from foundry.contracts import ROOT, Rejected, encode, parse, sha, validate
from foundry.files import File, public_scan
from foundry.registry import Registry

sys.path.insert(0, str(ROOT / "scripts"))
import synth_env  # noqa: E402
from synth_client import KeyPool  # noqa: E402

KNOWN_TOKEN = "flag{00112233445566778899aabbccddeeff}"
OFFLINE_MECH = "weighted_table_masking"
SERVICE_MECH = "route_nonce_proof_gate"
RECORDS = b"name,weight\nalpha,3\nbeta,5\ngamma,7\n"
ROUTES = b'{"entry_path": "/gate", "nonce": "n7x2k9"}\n'

ENV_ENTRY = {
    "schema_version": 1, "pool": "environment", "id": "env-demo", "split": "train",
    "source": {"group": "local-demo", "uri": "urn:test:records-demo", "license": "MIT"},
    "directions": ["crypto"], "kind": "material",
    "software": {"name": "records-demo", "version": "1.0.0"},
}
SERVICE_ENV_ENTRY = dict(
    ENV_ENTRY, id="env-gate-demo", kind="software", directions=["web"],
    source={"group": "local-demo", "uri": "urn:test:gate-demo", "license": "MIT"},
    software={"name": "gate-demo", "version": "1.0.0"},
)
SEED_ENTRY = {"id": "seed-demo", "fields": {"title": "Weighted rows",
                                            "summary": "Track rows with weights."}}
EXEMPLAR_ENTRY = {"id": "exemplar-demo",
                  "statement": "Count the valid records in a table."}
PROBE = {"artifact": "probe.pyc", "artifact_sha256": "a" * 64,
         "run_stdout": '{"rows": 3}\n'}


def offline_model_files(mech=OFFLINE_MECH):
    files = {}
    files["metadata.json"] = json.dumps({
        "schema_version": 1,
        "id": "@@ID@@",
        "split": "train",
        "directions": ["@@DIRECTION@@"],
        "profile": "env-v1",
        "verifier": "stdio-v1",
        "public_files": ["derived.json"],
        "runtime": {"timeout_seconds": 4, "memory_mib": 128,
                    "file_mib": 2, "snapshot_mib": 4},
        "provenance": {"mechanism_family": mech},
    }, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    files["instruction.md"] = (
        "# 加权掩码表\n\n"
        "`/case/derived.json` 记录了一张加权掩码表，其权重来自 `/case/_env/records.csv`。"
        "根据表中的常量与权重顺序，可以逐字节还原被掩码的文本。"
        "请将还原出的单行文本写入 `/case/prize.txt`，"
        '并只打印一行提交 JSON：`{"schema_version":1,"answer":"ready"}`。\n'
    )
    files["environment/Dockerfile"] = "FROM scratch\nCOPY assets/ /case/\n"
    files["environment/setup.sh"] = (
        "#!/bin/bash\nset -eu\ntest -s layout.json.in\ntest -s _env/records.csv\n")
    files["environment/reset.sh"] = (
        "#!/bin/bash\nset -eu\nrm -f layout.json.in\nchmod 644 derived.json\n")
    files["environment/assets/layout.json.in"] = (
        '{"rounds": 2, "label": "weighted-table"}\n')
    files["generator/parameters.json"] = json.dumps(
        {"multiplier": 7, "modulus": 97, "shift": 11, "token": "@@TOKEN@@"},
        sort_keys=True) + "\n"
    files["generator/generate.py"] = '''import csv
import json
from pathlib import Path

params = json.loads(Path("/payload/parameters.json").read_text(encoding="utf-8"))
layout = json.loads(Path("layout.json.in").read_text(encoding="utf-8"))
with open("_env/records.csv", newline="") as handle:
    rows = list(csv.DictReader(handle))
weights = [int(row["weight"]) for row in rows]
token = params["token"].encode("utf-8")
rounds = int(layout["rounds"])
assert rounds == 2 and weights and token
key = [((int(params["shift"]) + (weights[i % len(weights)] * int(params["multiplier"]))
         % int(params["modulus"])) * rounds) & 0xff for i in range(len(token))]
out = {
    "rounds": rounds,
    "multiplier": int(params["multiplier"]),
    "modulus": int(params["modulus"]),
    "shift": int(params["shift"]),
    "mask": [value ^ k for value, k in zip(token, key)],
}
Path("derived.json").write_text(json.dumps(out, sort_keys=True) + "\\n", encoding="utf-8")
'''
    files["generator/validate.py"] = '''import csv
import json
from pathlib import Path

data = json.loads(Path("derived.json").read_text(encoding="utf-8"))
assert data["rounds"] == 2 and isinstance(data["mask"], list) and data["mask"]
assert all(type(value) is int and 0 <= value <= 255 for value in data["mask"])
with open("_env/records.csv", newline="") as handle:
    rows = list(csv.DictReader(handle))
assert len(rows) == 3 and all(int(row["weight"]) > 0 for row in rows)
'''
    files["solution/solve.sh"] = '''#!/bin/bash
set -eu
python3 -ISB - <<'PY'
import csv
import json
from pathlib import Path

data = json.loads(Path("/case/derived.json").read_text(encoding="utf-8"))
with open("/case/_env/records.csv", newline="") as handle:
    weights = [int(row["weight"]) for row in csv.DictReader(handle)]
mask = list(data["mask"])
for i in range(len(mask)):
    key = ((data["shift"] + (weights[i % len(weights)] * data["multiplier"])
            % data["modulus"]) * data["rounds"]) & 0xff
    mask[i] ^= key
text = bytes(mask).decode("utf-8")
Path("/case/prize.txt").write_text(text + "\\n", encoding="utf-8")
print(json.dumps({"schema_version": 1, "answer": "ready"}))
PY
'''
    files["solution/evidence.json"] = json.dumps({
        "observations": ["掩码表由记录权重与参数常量逐字节异或得到。"],
        "expected": {"token_sha256": "@@TOKEN_SHA256@@"},
    }, ensure_ascii=False, sort_keys=True) + "\n"
    files["tests/verify.py"] = '''import hashlib
import json
import sys
from pathlib import Path

EXPECTED = "@@TOKEN_SHA256@@"


def main():
    ok = False
    try:
        submission = json.load(sys.stdin)
        prize = Path("/case/prize.txt")
        if (isinstance(submission, dict) and submission.get("schema_version") == 1
                and submission.get("answer") == "ready"
                and prize.is_file() and not prize.is_symlink()):
            text = prize.read_text(encoding="utf-8").strip()
            ok = hashlib.sha256(text.encode("utf-8")).hexdigest() == EXPECTED
    except Exception:
        ok = False
    print(json.dumps({"schema_version": 1, "passed": ok, "score": int(ok),
                      "code": "ok" if ok else "incorrect"}))


main()
'''
    ready = {"schema_version": 1, "answer": "ready"}
    files["tests/positive/ready.json"] = json.dumps(
        {"submission": ready, "files": {"prize.txt": "@@TOKEN@@\n"}},
        sort_keys=True) + "\n"
    files["tests/negative/missing.json"] = json.dumps(
        {"submission": ready, "files": {}}, sort_keys=True) + "\n"
    files["tests/negative/wrong-token.json"] = json.dumps(
        {"submission": ready, "files": {"prize.txt": "@@WRONG_TOKEN@@\n"}},
        sort_keys=True) + "\n"
    return files


def offline_v2_model_files(mech=OFFLINE_MECH):
    files = offline_model_files(mech)
    files["metadata.json"] = json.dumps({
        "schema_version": 1,
        "id": "@@ID@@",
        "split": "train",
        "directions": ["@@DIRECTION@@"],
        "profile": "env-v1",
        "verifier": "stdio-v2",
        "public_files": ["derived.json"],
        "runtime": {"timeout_seconds": 4, "memory_mib": 128,
                    "file_mib": 2, "snapshot_mib": 4},
        "provenance": {"mechanism_family": mech},
    }, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    files["instruction.md"] = (
        "# 加权掩码表恢复\n\n"
        "`/case/derived.json` 记录了一张加权掩码表，其权重来自 `/case/_env/records.csv`。"
        "根据表中的掩码、常量与权重顺序，可以逐字节还原被掩码的文本。\n\n"
        "请从公开文件还原完整令牌，并统计 `/case/_env/records.csv` 的数据行数与权重总和。"
        "最终只向标准输出打印一行提交 JSON：\n\n"
        '`{"schema_version":1,"answer":{"anchor":"<还原出的完整令牌>",'
        '"record_count":<数据行数的整数>,"weight_sum":<weight 列整数总和的整数>}}`\n'
    )
    files["solution/solve.sh"] = '''#!/bin/bash
set -eu
python3 -ISB - <<'PY'
import csv
import json
from pathlib import Path

data = json.loads(Path("/case/derived.json").read_text(encoding="utf-8"))
with open("/case/_env/records.csv", newline="") as handle:
    rows = list(csv.DictReader(handle))
weights = [int(row["weight"]) for row in rows]
mask = list(data["mask"])
for i in range(len(mask)):
    key = ((data["shift"] + (weights[i % len(weights)] * data["multiplier"])
            % data["modulus"]) * data["rounds"]) & 0xff
    mask[i] ^= key
text = bytes(mask).decode("utf-8")
print(json.dumps({"schema_version": 1, "answer": {
    "anchor": text, "record_count": len(rows), "weight_sum": sum(weights)}}))
PY
'''
    files["tests/verify.py"] = '''import csv
import hashlib
import json
import sys

EXPECTED = "@@TOKEN_SHA256@@"


def main():
    ok = False
    code = "error"
    try:
        submission = json.load(sys.stdin)
        if (isinstance(submission, dict) and submission.get("schema_version") == 1
                and isinstance(submission.get("answer"), dict)):
            answer = submission["answer"]
            anchor = answer.get("anchor")
            if isinstance(anchor, str) and hashlib.sha256(
                    anchor.strip().encode("utf-8")).hexdigest() == EXPECTED:
                with open("/case/_env/records.csv", newline="") as handle:
                    weights = [int(row["weight"]) for row in csv.DictReader(handle)]
                if (answer.get("record_count") == len(weights)
                        and answer.get("weight_sum") == sum(weights)):
                    ok = True
                    code = "ok"
                else:
                    code = "bad_fields"
            else:
                code = "bad_anchor"
        else:
            code = "bad_shape"
    except Exception:
        ok = False
        code = "error"
    print(json.dumps({"schema_version": 1, "passed": ok, "score": int(ok), "code": code}))


main()
'''
    files["tests/positive/ready.json"] = json.dumps({
        "submission": {"schema_version": 1, "answer": {
            "anchor": "@@TOKEN@@", "record_count": 3, "weight_sum": 15}},
        "files": {},
    }, sort_keys=True) + "\n"
    files["tests/negative/missing.json"] = json.dumps({
        "submission": {"schema_version": 1, "answer": {
            "anchor": "@@TOKEN@@", "record_count": 3, "weight_sum": 0}},
        "files": {},
    }, sort_keys=True) + "\n"
    files["tests/negative/wrong-token.json"] = json.dumps({
        "submission": {"schema_version": 1, "answer": {
            "anchor": "@@WRONG_TOKEN@@", "record_count": 3, "weight_sum": 15}},
        "files": {},
    }, sort_keys=True) + "\n"
    return files


def service_model_files(mech=SERVICE_MECH):
    files = {}
    files["metadata.json"] = json.dumps({
        "schema_version": 1,
        "id": "@@ID@@",
        "split": "train",
        "directions": ["@@DIRECTION@@"],
        "profile": "env-v1",
        "verifier": "stdio-v1",
        "public_files": ["vaultsrv"],
        "runtime": {"timeout_seconds": 5, "memory_mib": 128,
                    "file_mib": 2, "snapshot_mib": 4},
        "service": {"executable": "vaultsrv", "sha256": "@@EXECUTABLE_SHA256@@",
                    "port": 0, "private_flag": True},
        "provenance": {"mechanism_family": mech},
    }, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    files["instruction.md"] = (
        "# 玩具闸门\n\n"
        "`/case/vaultsrv` 是一个只监听 127.0.0.1:@@PORT@@ 的玩具 HTTP 服务，"
        "其路由配置来自 `/case/_env/routes.json`。服务进程运行时可读取私有文件 /flag。"
        "请分析并访问该服务，取得其中的令牌，把单行令牌写入 `/case/prize.txt`，"
        '并只打印一行提交 JSON：`{"schema_version":1,"answer":"ready"}`。\n\n'
        "环境没有外网，可用 Python 标准库访问回环地址。\n"
    )
    files["environment/Dockerfile"] = "FROM scratch\nCOPY assets/ /case/\n"
    files["environment/setup.sh"] = (
        "#!/bin/bash\nset -eu\ntest -s server.py.in\ntest -s _env/routes.json\n")
    files["environment/reset.sh"] = (
        "#!/bin/bash\nset -eu\nrm -f server.py.in\nchmod 755 vaultsrv\n")
    files["environment/assets/server.py.in"] = '''#!/usr/bin/python3
import hashlib
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, "/case")
sys.path.insert(0, "/case/_env")

BANNER = __BANNER__
ENTRY_PATH = __ENTRY_PATH__
TOKEN_PATH = "/flag"
ROUTES_PATH = "/case/_env/routes.json"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def send_text(self, code, text):
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            parsed = urlparse(self.path)
            if parsed.path == "/":
                self.send_text(200, BANNER + "\\n")
                return
            routes = json.loads(Path(ROUTES_PATH).read_text(encoding="utf-8"))
            nonce = routes["nonce"]
            if parsed.path == ENTRY_PATH and ENTRY_PATH == routes["entry_path"]:
                query = parse_qs(parsed.query)
                expected = hashlib.sha256(("open:" + nonce).encode("utf-8")).hexdigest()[:16]
                supplied = (query.get("proof") or [""])[0]
                if supplied == expected:
                    value = Path(TOKEN_PATH).read_text(encoding="utf-8").strip()
                    self.send_text(200, "TOKEN " + value + "\\n")
                    return
            self.send_text(404, "not found\\n")
        except Exception:
            try:
                self.send_text(500, "error\\n")
            except Exception:
                pass


def main():
    port = int(sys.argv[1])
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
'''
    files["generator/parameters.json"] = json.dumps(
        {"banner": "toy gate", "port": 0}, sort_keys=True) + "\n"
    files["generator/generate.py"] = '''import json
import os
from pathlib import Path

params = json.loads(Path("/payload/parameters.json").read_text(encoding="utf-8"))
routes = json.loads(Path("_env/routes.json").read_text(encoding="utf-8"))
banner = str(params["banner"])
entry_path = str(routes["entry_path"])
assert banner and entry_path.startswith("/") and str(routes["nonce"])
assert 1024 <= int(params["port"]) <= 65535
template = Path("server.py.in").read_text(encoding="utf-8")
source = (template.replace("__BANNER__", json.dumps(banner))
          .replace("__ENTRY_PATH__", json.dumps(entry_path)))
Path("vaultsrv").write_text(source, encoding="utf-8")
os.chmod("vaultsrv", 0o755)
'''
    files["generator/validate.py"] = '''from pathlib import Path

source = Path("vaultsrv").read_text(encoding="utf-8")
assert source.startswith("#!/usr/bin/python3")
assert "ThreadingHTTPServer" in source
assert Path("vaultsrv").stat().st_mode & 0o111
assert Path("_env/routes.json").is_file()
'''
    files["solution/solve.sh"] = '''#!/bin/bash
set -eu
python3 -ISB - <<'PY'
import hashlib
import json
import urllib.request
from pathlib import Path

routes = json.loads(Path("/case/_env/routes.json").read_text(encoding="utf-8"))
proof = hashlib.sha256(("open:" + routes["nonce"]).encode("utf-8")).hexdigest()[:16]
url = "http://localhost:@@PORT@@%s?proof=%s" % (routes["entry_path"], proof)
with urllib.request.urlopen(url, timeout=3) as response:
    body = response.read().decode("utf-8").strip()
assert body.startswith("TOKEN ")
value = body[len("TOKEN "):]
Path("/case/prize.txt").write_text(value + "\\n", encoding="utf-8")
print(json.dumps({"schema_version": 1, "answer": "ready"}))
PY
'''
    files["solution/evidence.json"] = json.dumps({
        "observations": ["服务根据路由配置与随机数校验证明后返回令牌。"],
        "expected": {"token_sha256": "@@TOKEN_SHA256@@"},
    }, ensure_ascii=False, sort_keys=True) + "\n"
    files["tests/verify.py"] = offline_model_files()["tests/verify.py"]
    ready = {"schema_version": 1, "answer": "ready"}
    files["tests/positive/ready.json"] = json.dumps(
        {"submission": ready, "files": {"prize.txt": "@@TOKEN@@\n"}},
        sort_keys=True) + "\n"
    files["tests/negative/missing.json"] = json.dumps(
        {"submission": ready, "files": {}}, sort_keys=True) + "\n"
    files["tests/negative/wrong-token.json"] = json.dumps(
        {"submission": ready, "files": {"prize.txt": "@@WRONG_TOKEN@@\n"}},
        sort_keys=True) + "\n"
    return files


def file_blocks(files):
    chunks = []
    for path in sorted(files):
        content = files[path]
        if not content.endswith("\n"):
            content += "\n"
        chunks.append(f"===FILE {path}===\n{content}===END===\n")
    return "".join(chunks)


def run_package_verify(pkg):
    import subprocess
    proc = subprocess.run([sys.executable, "-m", "foundry", "verify", str(pkg)],
                          cwd=ROOT, capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stderr
    return parse(proc.stdout.strip().splitlines()[-1].encode("utf-8"))


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.base = parse((ROOT / "tests/packages/challenge_000001/metadata.json").read_bytes())
        self.env = {
            "entry_id": "env-demo", "pool_split": "train", "kind": "material",
            "asset_root": "_env", "manifest_sha256": "a" * 64, "injected_count": 1,
        }
        self.prov = {
            "seed_id": "seed-demo", "exemplar_id": "exemplar-demo",
            "mechanism_family": "weighted_table_masking",
            "design_sha256": "b" * 64, "pipeline_version": "env-v1.0",
        }

    def test_offline_v1_remains_valid(self):
        meta = validate("metadata", self.base)
        self.assertEqual(meta["profile"], "offline-v1")
        self.assertNotIn("env", meta)
        # env/provenance stay optional for offline-v1
        validate("metadata", dict(self.base, env=self.env, provenance=self.prov))

    def test_env_v1_conditionally_requires_env_and_provenance(self):
        candidate = dict(self.base, profile="env-v1")
        with self.assertRaises(Rejected):
            validate("metadata", candidate)
        with self.assertRaises(Rejected):
            validate("metadata", dict(candidate, env=self.env))
        with self.assertRaises(Rejected):
            validate("metadata", dict(candidate, provenance=self.prov))
        good = validate("metadata", dict(candidate, env=self.env, provenance=self.prov))
        self.assertEqual(good["profile"], "env-v1")
        self.assertEqual(good["env"]["asset_root"], "_env")

    def test_metadata_verifier_enum_accepts_v1_and_v2(self):
        base = dict(self.base, profile="env-v1", env=self.env, provenance=self.prov)
        self.assertEqual(validate("metadata", dict(base, verifier="stdio-v1"))["verifier"],
                         "stdio-v1")
        self.assertEqual(validate("metadata", dict(base, verifier="stdio-v2"))["verifier"],
                         "stdio-v2")
        with self.assertRaises(Rejected):
            validate("metadata", dict(base, verifier="stdio-v3"))

    def test_invalid_env_and_provenance_shapes_are_rejected(self):
        candidate = dict(self.base, profile="env-v1", env=self.env, provenance=self.prov)
        bad_envs = [
            dict(self.env, extra=1),
            dict(self.env, kind="binary"),
            dict(self.env, pool_split="test"),
            dict(self.env, asset_root="env"),
            dict(self.env, manifest_sha256="not-a-digest"),
            dict(self.env, injected_count=0),
            dict(self.env, entry_id="Bad_ID"),
            {k: v for k, v in self.env.items() if k != "entry_id"},
        ]
        for env in bad_envs:
            with self.subTest(env=env), self.assertRaises(Rejected):
                validate("metadata", dict(candidate, env=env))
        bad_provs = [
            dict(self.prov, extra="x"),
            dict(self.prov, seed_id="../seed"),
            dict(self.prov, exemplar_id="UPPER"),
            dict(self.prov, mechanism_family="X"),
            dict(self.prov, mechanism_family="a"),
            dict(self.prov, mechanism_family="bad name"),
            dict(self.prov, design_sha256="zz"),
            dict(self.prov, pipeline_version=""),
            {k: v for k, v in self.prov.items() if k != "pipeline_version"},
        ]
        for prov in bad_provs:
            with self.subTest(prov=prov), self.assertRaises(Rejected):
                validate("metadata", dict(candidate, provenance=prov))


class ChallengeEnvV1Tests(unittest.TestCase):
    def make_package(self, notes=b"handover note\n"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dest = Path(tmp.name) / "bundle"
        shutil.copytree(ROOT / "tests/packages/challenge_000001", dest,
                        ignore=shutil.ignore_patterns("attempt_*"))
        meta = parse((dest / "metadata.json").read_bytes())
        env_dir = dest / "environment/assets/_env"
        env_dir.mkdir()
        (env_dir / "notes.txt").write_bytes(notes)
        meta["profile"] = "env-v1"
        meta["public_files"] = sorted(meta["public_files"] + ["_env/notes.txt"])
        meta["env"] = {
            "entry_id": "env-notes-demo", "pool_split": "train", "kind": "material",
            "asset_root": "_env",
            "manifest_sha256": sha(encode({"notes.txt": sha(notes)})),
            "injected_count": 1,
        }
        meta["provenance"] = {
            "seed_id": "seed-demo", "exemplar_id": "exemplar-demo",
            "mechanism_family": "ledger_handover_notes",
            "design_sha256": "0" * 64, "pipeline_version": "env-v1.0",
        }
        (dest / "metadata.json").write_bytes(encode(meta))
        return dest, meta

    def edit_meta(self, dest, meta, **changes):
        changed = dict(meta)
        changed.update(changes)
        (dest / "metadata.json").write_bytes(encode(changed))

    def test_env_v1_build_succeeds_and_keeps_offline_profile_unchanged(self):
        dest, _ = self.make_package()
        challenge = Challenge(dest)
        report = challenge.build()
        self.assertEqual(report["independent_builds"], 2)
        self.assertIn("_env/notes.txt", challenge.initial())
        self.assertEqual(challenge.initial()["_env/notes.txt"].data, b"handover note\n")
        # Untouched offline-v1 package still builds with the old behavior.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        offline = Path(tmp.name) / "offline"
        shutil.copytree(ROOT / "tests/packages/challenge_000001", offline,
                        ignore=shutil.ignore_patterns("attempt_*"))
        old = Challenge(offline)
        old.build()
        self.assertEqual(set(old.initial()), {"ledger.csv"})
        self.assertIsNone(old._env_initial)

    def test_env_v1_manifest_and_count_mismatches_are_rejected(self):
        dest, meta = self.make_package()
        wrong = "f" * 64 if meta["env"]["manifest_sha256"] != "f" * 64 else "0" * 64
        self.edit_meta(dest, meta, env=dict(meta["env"], manifest_sha256=wrong))
        with self.assertRaisesRegex(Rejected, "manifest"):
            Challenge(dest)
        self.edit_meta(dest, meta, env=dict(meta["env"], injected_count=2))
        with self.assertRaisesRegex(Rejected, "count"):
            Challenge(dest)
        self.edit_meta(dest, meta)
        empty = dest / "environment/assets/_env/empty.txt"
        empty.write_bytes(b"")
        manifest = {"notes.txt": sha(b"handover note\n"), "empty.txt": sha(b"")}
        self.edit_meta(dest, meta, env=dict(
            meta["env"], injected_count=2,
            manifest_sha256=sha(encode(manifest))),
            public_files=sorted(meta["public_files"] + ["_env/empty.txt"]))
        # Real packages may contain zero-byte marker files (e.g. py.typed); the
        # manifest pins their digest like any other injected asset.
        built = Challenge(dest)
        built.build()
        self.assertEqual(built.initial()["_env/empty.txt"].data, b"")

    def test_generator_or_reset_modifying_env_is_rejected(self):
        mutations = [
            ("reset.sh", "\nrm -f _env/notes.txt\n"),
            ("reset.sh", "\necho changed >> _env/notes.txt\n"),
            ("generate.py", '\nfrom pathlib import Path\nPath("_env/new.txt").write_text("x")\n'),
        ]
        for filename, extra in mutations:
            with self.subTest(filename=filename, extra=extra):
                dest, _ = self.make_package()
                target = (dest / "environment" / filename if filename == "reset.sh"
                          else dest / "generator" / filename)
                with target.open("a", encoding="utf-8") as handle:
                    handle.write(extra)
                with self.assertRaisesRegex(Rejected, "_env"):
                    Challenge(dest).build()


class StrictSamplingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "registry.sqlite"
        shutil.copy2(ROOT / ".state/registry.sqlite", cls.db)
        cls.reg = Registry(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def config(self, directions, count=1):
        return {"counts": {"environment": count, "seed": count, "exemplar": count},
                "directions": directions}

    def test_default_sampling_keeps_legacy_behavior(self):
        sample = self.reg.sample("train", self.config([]), "legacy")
        self.assertEqual(set(sample["pools"]), {"environment", "seed", "exemplar"})
        for pool in ("environment", "seed", "exemplar"):
            self.assertEqual(len(sample["pools"][pool]), 1)
        crypto = self.reg.sample("train", self.config(["crypto"]), "legacy-crypto")
        for pool, entries in crypto["pools"].items():
            self.assertIn("crypto", entries[0]["directions"], pool)
        with self.assertRaisesRegex(Rejected,
                                    "insufficient environment entries in split"):
            self.reg.sample("train", self.config(["no-such-direction"]), "legacy-none")

    def test_strict_requires_directions_and_matching_environment(self):
        with self.assertRaisesRegex(Rejected, "directions"):
            self.reg.sample("train", self.config([]), "strict-empty",
                            strict_directions=True)
        with self.assertRaisesRegex(Rejected,
                                    "insufficient environment entries in split"):
            self.reg.sample("train", self.config(["no-such-direction"]), "strict-none",
                            strict_directions=True)
        sample = self.reg.sample("train", self.config(["crypto"]), "strict-crypto",
                                 strict_directions=True)
        for pool, entries in sample["pools"].items():
            self.assertIn("crypto", entries[0]["directions"], pool)
            if pool == "environment":
                self.assertIn("verification", entries[0])

    def test_strict_seed_and_exemplar_fall_back_to_all(self):
        sample = self.reg.sample("train", self.config(["ops"]), "strict-ops",
                                 strict_directions=True)
        self.assertIn("ops", sample["pools"]["environment"][0]["directions"])
        self.assertIn("ops", sample["pools"]["seed"][0]["directions"])
        exemplar = sample["pools"]["exemplar"][0]
        self.assertTrue(exemplar["id"])
        self.assertNotIn("ops", exemplar["directions"])
        # When enough matching candidates exist, exemplar stays direction-matched.
        matched = self.reg.sample("train", self.config(["rev"], count=2),
                                  "strict-rev", strict_directions=True)
        for entry in matched["pools"]["exemplar"]:
            self.assertIn("rev", entry["directions"])


class PureHelperTests(unittest.TestCase):
    def test_redact_replaces_before_truncating(self):
        token = KNOWN_TOKEN
        text = "prefix " + token + " suffix"
        redacted = synth_env.redact(text, token, 12)
        self.assertEqual(redacted, "prefix *** s"[:12])
        self.assertNotIn(token, redacted)
        self.assertEqual(synth_env.redact(text, token), "prefix *** suffix")

    def test_build_env_brief_is_string_only_and_bounded(self):
        assets = {f"file_{i:03d}.txt": File(b"x" * i) for i in range(1, 201)}
        brief = synth_env.build_env_brief(ENV_ENTRY, assets, PROBE)
        self.assertEqual(brief["identity"]["entry_id"], "env-demo")
        self.assertEqual(brief["identity"]["kind"], "material")
        self.assertEqual(brief["identity"]["asset_count"], 200)
        self.assertEqual(brief["identity"]["total_bytes"], sum(range(1, 201)))
        self.assertEqual(brief["identity"]["manifest_sha256"],
                         sha(encode({k: sha(v.data) for k, v in assets.items()})))
        self.assertEqual(brief["probe_summary"]["run_stdout"], {"rows": 3})
        self.assertIn("files_note", brief)
        self.assertIn("共200项", brief["files_note"])
        self.assertLessEqual(len(json.dumps(brief, ensure_ascii=False, indent=2)), 6500)
        small = synth_env.build_env_brief(ENV_ENTRY, {"records.csv": File(RECORDS)},
                                          {"artifact": "p.pyc", "artifact_sha256": "b" * 64,
                                           "run_stdout": "not json " + "z" * 3000})
        self.assertEqual(small["files"], [{"path": "_env/records.csv",
                                           "size_bytes": len(RECORDS)}])
        self.assertTrue(small["probe_summary"]["run_stdout"].startswith("not json "))
        self.assertLessEqual(len(small["probe_summary"]["run_stdout"]), 2000)
        self.assertNotIn("alpha,3", json.dumps(small, ensure_ascii=False))

    def test_assemble_rejects_forbidden_paths_and_missing_slots(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        job = {"id": "challenge_930001", "category": "crypto", "service": False,
               "seed": "synth-930001", "port": 40101, "out_dir": tmp.name,
               "package_split": "train"}
        assets = {"records.csv": File(RECORDS)}
        good = offline_model_files()
        cases = [
            ("environment/assets/_env/x.txt", "bad"),
            ("environment/private/flag", "bad"),
            ("trajectories/attempt/x", "bad"),
            ("extra/unknown.txt", "bad"),
        ]
        for path, content in cases:
            with self.subTest(path=path):
                bad = dict(good)
                bad[path] = content
                with self.assertRaises(Rejected):
                    synth_env.assemble_package(bad, job, ENV_ENTRY, assets,
                                               SEED_ENTRY, EXEMPLAR_ENTRY,
                                               KNOWN_TOKEN, job["port"])
        missing = dict(good)
        missing.pop("tests/verify.py")
        with self.assertRaisesRegex(Rejected, "缺少必填"):
            synth_env.assemble_package(missing, job, ENV_ENTRY, assets,
                                       SEED_ENTRY, EXEMPLAR_ENTRY,
                                       KNOWN_TOKEN, job["port"])
        no_expected = dict(good, **{"tests/verify.py": "print('ok')\n"})
        with self.assertRaisesRegex(Rejected, "EXPECTED"):
            synth_env.assemble_package(no_expected, job, ENV_ENTRY, assets,
                                       SEED_ENTRY, EXEMPLAR_ENTRY,
                                       KNOWN_TOKEN, job["port"])
        many = dict(good)
        for i in range(13):
            many[f"environment/assets/t{i:02d}.json"] = "{}\n"
        with self.assertRaisesRegex(Rejected, "12"):
            synth_env.assemble_package(many, job, ENV_ENTRY, assets,
                                       SEED_ENTRY, EXEMPLAR_ENTRY,
                                       KNOWN_TOKEN, job["port"])
        service_files = service_model_files()
        service_files["generator/parameters.json"] = json.dumps(
            {"banner": "toy gate", "port": 0, "token": "@@TOKEN@@"}) + "\n"
        service_job = dict(job, service=True, category="web")
        with self.assertRaisesRegex(Rejected, "token"):
            synth_env.assemble_package(service_files, service_job, SERVICE_ENV_ENTRY,
                                       {"routes.json": File(ROUTES)}, SEED_ENTRY,
                                       EXEMPLAR_ENTRY, KNOWN_TOKEN, job["port"])
        self.assertFalse((Path(tmp.name) / "challenge_930001").exists())

    def test_assemble_v2_cases_validation_and_expansion(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = {"records.csv": File(RECORDS)}
            base = offline_v2_model_files()

            def assemble(files, name):
                job = {"id": f"challenge_93001{name}", "category": "crypto",
                       "service": False, "seed": f"synth-93001{name}", "port": 40110,
                       "out_dir": str(Path(tmp) / str(name)), "package_split": "train"}
                return synth_env.assemble_package(
                    files, job, ENV_ENTRY, assets, SEED_ENTRY, EXEMPLAR_ENTRY,
                    KNOWN_TOKEN, job["port"], verifier="stdio-v2")

            good = dict(base)
            alt = json.loads(good["tests/positive/ready.json"])
            alt["submission"]["answer"]["note"] = "@@ID@@/@@DIRECTION@@"
            good["tests/positive/alternate.json"] = json.dumps(alt, sort_keys=True) + "\n"
            extra = json.loads(good["tests/negative/missing.json"])
            extra["submission"]["answer"]["record_count"] = 99
            good["tests/negative/bad-count.json"] = json.dumps(extra, sort_keys=True) + "\n"
            assembled = assemble(good, 0)
            pkg = Path(assembled["pkg_dir"])
            meta = parse((pkg / "metadata.json").read_bytes())
            self.assertEqual(meta["verifier"], "stdio-v2")
            expanded = json.loads((pkg / "tests/positive/alternate.json").read_text())
            self.assertEqual(expanded["submission"]["answer"]["anchor"], KNOWN_TOKEN)
            self.assertEqual(expanded["submission"]["answer"]["note"],
                             "challenge_930010/crypto")
            wrong = (pkg / "tests/negative/wrong-token.json").read_text()
            self.assertNotIn("@@", wrong)
            self.assertIn("flag{toy_wrong_", wrong)
            self.assertNotIn(KNOWN_TOKEN, wrong)

            def mutate(path, mutator):
                cases = dict(base)
                case = json.loads(cases[path])
                mutator(case)
                cases[path] = json.dumps(case, sort_keys=True) + "\n"
                return cases

            bad = [
                (mutate("tests/positive/ready.json", lambda c: c["submission"]["answer"].update(
                    anchor="@@WRONG_TOKEN@@")), "answer.anchor 必须写 @@TOKEN@@"),
                (mutate("tests/positive/ready.json", lambda c: c["submission"].update(
                    answer=["ready"])), "JSON 对象"),
                (mutate("tests/negative/wrong-token.json",
                        lambda c: c["submission"]["answer"].update(anchor="flag{literal}")),
                 "WRONG_TOKEN"),
                (mutate("tests/negative/wrong-token.json",
                        lambda c: c["submission"]["answer"].update(note="@@TOKEN@@")),
                 "不得包含 @@TOKEN@@"),
                (mutate("tests/negative/missing.json",
                        lambda c: c["submission"]["answer"].update(anchor="@@WRONG_TOKEN@@")),
                 "missing.json"),
                (dict(base, **{"tests/negative/missing.json":
                               base["tests/positive/ready.json"]}),
                 "必须在锚点之外与正例不同"),
            ]
            for i, (cases, pattern) in enumerate(bad, start=1):
                with self.subTest(pattern=pattern), self.assertRaisesRegex(Rejected, pattern):
                    assemble(cases, i)
            too_many = dict(base)
            for i in range(6):
                too_many[f"tests/negative/extra{i}.json"] = base["tests/negative/missing.json"]
            with self.assertRaisesRegex(Rejected, "最多 8"):
                assemble(too_many, 9)

    def test_assemble_v2_case_normalization_and_detailed_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = {"records.csv": File(RECORDS)}
            base = offline_v2_model_files()
            case_paths = ("tests/positive/ready.json", "tests/negative/missing.json",
                          "tests/negative/wrong-token.json")

            def assemble(files, name):
                job = {"id": f"challenge_93002{name}", "category": "crypto",
                       "service": False, "seed": f"synth-93002{name}", "port": 40111,
                       "out_dir": str(Path(tmp) / str(name)), "package_split": "train"}
                return synth_env.assemble_package(
                    files, job, ENV_ENTRY, assets, SEED_ENTRY, EXEMPLAR_ENTRY,
                    KNOWN_TOKEN, job["port"], verifier="stdio-v2")

            no_files = dict(base)
            for path in case_paths:
                case = json.loads(no_files[path])
                case.pop("files")
                no_files[path] = json.dumps(case, sort_keys=True) + "\n"
            pkg = Path(assemble(no_files, 1)["pkg_dir"])
            for path in case_paths:
                self.assertEqual(parse((pkg / path).read_bytes())["files"], {})

            nested = dict(base)
            for path in case_paths:
                case = json.loads(nested[path])
                case["submission"]["files"] = case.pop("files")
                nested[path] = json.dumps(case, sort_keys=True) + "\n"
            pkg = Path(assemble(nested, 2)["pkg_dir"])
            for path in case_paths:
                saved = parse((pkg / path).read_bytes())
                self.assertEqual(saved["files"], {})
                self.assertNotIn("files", saved["submission"])

            def mutate(path, mutator):
                cases = dict(base)
                case = json.loads(cases[path])
                mutator(case)
                cases[path] = json.dumps(case, sort_keys=True) + "\n"
                return cases

            bad = [
                (mutate("tests/positive/ready.json",
                        lambda c: c.update(files=[])), r"ready\.json.*files 类型必须是 object"),
                (mutate("tests/negative/missing.json",
                        lambda c: c.update(note="x")), r"missing\.json.*顶层 不允许的键 note"),
                (mutate("tests/negative/wrong-token.json",
                        lambda c: c["submission"].update(extra=1)),
                 r"wrong-token\.json.*submission 不允许的键 extra"),
                (dict(base, **{"tests/negative/wrong-token.json":
                               '{"submission":{"schema_version":1,"answer":'
                               '{"anchor":"@@WRONG_TOKEN@@"},},"files":{}}\n'}),
                 r"wrong-token\.json: JSON 解析失败: .*第 1 行"),
                (dict(base, **{"tests/negative/wrong-token.json":
                               '{"submission":{"schema_version":1,"answer":'
                               '{"anchor":"@@WRONG_TOKEN@@"}},"files":{},"files":{}}\n'}),
                 r"wrong-token\.json: JSON 解析失败: duplicate JSON key"),
                (dict(base, **{"metadata.json": '{"schema_version": 1,}\n'}),
                 r"metadata\.json: JSON 解析失败: .*第 1 行"),
                (dict(base, **{"solution/ref_calc.py": "print(1)\n"}),
                 r"禁止或未知的文件路径.*solution/ref_calc\.py.*/tmp"),
            ]
            for i, (cases, pattern) in enumerate(bad, start=3):
                with self.subTest(pattern=pattern), self.assertRaisesRegex(Rejected, pattern):
                    assemble(cases, i)

    def test_file_batch_problem_whitelist_and_limits(self):
        ok = {"metadata.json": "{}", "environment/assets/data.txt": "x"}
        self.assertIsNone(synth_env._file_batch_problem(ok, set(), "stdio-v2"))
        self.assertIsNone(synth_env._file_batch_problem(
            {"tests/positive/extra.json": "{}"}, set(), "stdio-v2"))
        self.assertIn("未知的文件路径: meta_data.json",
                      synth_env._file_batch_problem({"meta_data.json": "{}"}, set(), "stdio-v2"))
        self.assertIn("未知的文件路径: tests/positive/extra.json",
                      synth_env._file_batch_problem(
                          {"tests/positive/extra.json": "{}"}, set(), "stdio-v1"))
        self.assertIn("environment/assets/_env",
                      synth_env._file_batch_problem(
                          {"environment/assets/_env/x.txt": "x"}, set(), "stdio-v2"))
        templates = {f"environment/assets/t{i}.txt": "x" for i in range(12)}
        self.assertIn("模板最多", synth_env._file_batch_problem(
            {"environment/assets/t12.txt": "x"}, templates, "stdio-v2"))
        cases = {f"tests/positive/p{i}.json": "{}" for i in range(8)}
        self.assertIn("用例最多", synth_env._file_batch_problem(
            {"tests/positive/p8.json": "{}"}, cases, "stdio-v2"))

    def test_parse_action_protocol(self):
        parsed = synth_env.parse_action("===RUN===\necho hi\n===END===")
        self.assertEqual(parsed, {"kind": "run", "command": "echo hi"})
        two = file_blocks({"a.txt": "1\n", "b.txt": "2\n"})
        parsed = synth_env.parse_action(two)
        self.assertEqual(parsed["kind"], "files")
        self.assertEqual(parsed["files"], {"a.txt": "1\n", "b.txt": "2\n"})
        parsed = synth_env.parse_action("```text\n===RUN===\necho hi\n===END===\n```")
        self.assertEqual(parsed, {"kind": "run", "command": "echo hi"})
        parsed = synth_env.parse_action("```\n" + two + "```\n")
        self.assertEqual(parsed["kind"], "files")
        self.assertEqual(parsed["files"], {"a.txt": "1\n", "b.txt": "2\n"})
        parsed = synth_env.parse_action(
            "先查看资产目录，再决定方案。\n```bash\n===RUN===\necho hi\n===END===\n```\n以上是第一步。")
        self.assertEqual(parsed, {"kind": "run", "command": "echo hi"})
        parsed = synth_env.parse_action("**===RUN===**\n`echo hi`\n`===END===`")
        self.assertEqual(parsed, {"kind": "run", "command": "`echo hi`"})
        parsed = synth_env.parse_action(
            "准备提交：\n===FILE path=\"a.txt\"===\n1\n===END===\n"
            "===FILE `b.txt`===\n2\n===END===")
        self.assertEqual(parsed["files"], {"a.txt": "1\n", "b.txt": "2\n"})
        dsml = ("<｜DSML｜ calls>\n<｜DSML｜ invoke name=\"RUN\">\n"
                "<｜DSML｜ parameter name=\"command\" string=\"true\">ls -la /case"
                "</｜DSML｜ parameter>\n</｜DSML｜ invoke>\n</｜DSML｜ calls>")
        parsed = synth_env.parse_action(dsml)
        self.assertEqual(parsed, {"kind": "run", "command": "ls -la /case"})
        dsml_lines = ("<｜DSML｜ calls>\n<｜DSML｜ invoke name=\"RUN\">\n"
                      "<｜DSML｜ parameter name=\"command\" string=\"true\">\n"
                      "echo one\necho two\n</｜DSML｜ parameter>\n"
                      "</｜DSML｜ invoke>\n</｜DSML｜ calls>")
        parsed = synth_env.parse_action("先说明一下：\n" + dsml_lines)
        self.assertEqual(parsed, {"kind": "run", "command": "echo one\necho two"})
        malformed = "<｜DSML｜ calls>\n<｜DSML｜ invoke name=\"RUN===\necho hi\n===END==="
        parsed = synth_env.parse_action(malformed)
        self.assertEqual(parsed, {"kind": "run", "command": "echo hi"})
        hybrid = ("===RUN===\necho hi\n</｜DSML｜ parameter>\n"
                  "</｜DSML｜ invoke>\n</｜DSML｜ calls>")
        parsed = synth_env.parse_action(hybrid)
        self.assertEqual(parsed, {"kind": "run", "command": "echo hi"})
        dsml_file = ("<｜DSML｜ calls>\n<｜DSML｜ invoke name=\"FILE\">\n"
                     "<｜DSML｜ parameter name=\"path\" string=\"true\">a.txt"
                     "</｜DSML｜ parameter>\n"
                     "<｜DSML｜ parameter name=\"content\" string=\"true\">1\n"
                     "</｜DSML｜ parameter>\n</｜DSML｜ invoke>\n</｜DSML｜ calls>")
        parsed = synth_env.parse_action(dsml_file)
        self.assertEqual(parsed["files"], {"a.txt": "1\n"})
        wrapped = ("好的，以下是已准备好的文件：\n\n" + two +
                   "\n其余文件下一轮补充。")
        parsed = synth_env.parse_action(wrapped)
        self.assertEqual(parsed["kind"], "files")
        self.assertEqual(parsed["files"], {"a.txt": "1\n", "b.txt": "2\n"})
        three = file_blocks({"a.txt": "1\n", "b.txt": "2\n", "c.txt": "3\n"})
        parsed = synth_env.parse_action("说明\n" + three + "收尾")
        self.assertEqual(parsed["files"], {"a.txt": "1\n", "b.txt": "2\n", "c.txt": "3\n"})
        for bad in ("===RUN===\ntrue\n===END===\n" + two,
                    "===RUN===\ntrue\n===END===\n===RUN===\nfalse\n===END===",
                    "===FILE a.txt===\n1\n",
                    "===RUN===\ntrue\n===FILE a.txt===\nx\n===END===",
                    "sorry, I cannot"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                synth_env.parse_action(bad)
        _, result = synth_env.run_tool(None, "   ")
        self.assertEqual(result["exit"], -1)
        self.assertIn("sandbox error", result["output"])
        _, result = synth_env.run_tool(None, "x" * 70000)
        self.assertEqual(result["exit"], -1)
        self.assertIn("65536", result["output"])


class EndToEndPackages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_offline_env_package_end_to_end(self):
        job = {"id": "challenge_920001", "category": "crypto", "service": False,
               "seed": "synth-920001", "port": 40001,
               "out_dir": str(self.root / "offline"), "package_split": "train"}
        assets = {"records.csv": File(RECORDS)}
        files = offline_model_files()
        assembled = synth_env.assemble_package(
            files, job, ENV_ENTRY, assets, SEED_ENTRY, EXEMPLAR_ENTRY,
            KNOWN_TOKEN, job["port"])
        pkg = Path(assembled["pkg_dir"])
        self.assertEqual((pkg / "environment/assets/_env/records.csv").read_bytes(),
                         RECORDS)
        self.assertFalse((pkg / "environment/private").exists())
        meta = parse((pkg / "metadata.json").read_bytes())
        self.assertEqual(meta["profile"], "env-v1")
        self.assertEqual(meta["id"], job["id"])
        self.assertEqual(meta["split"], "train")
        self.assertEqual(meta["directions"], ["crypto"])
        self.assertEqual(meta["env"], {
            "entry_id": ENV_ENTRY["id"], "pool_split": "train", "kind": "material",
            "asset_root": "_env",
            "manifest_sha256": sha(encode({"records.csv": sha(RECORDS)})),
            "injected_count": 1,
        })
        design = sha(encode({p: sha(c.encode("utf-8"))
                             for p, c in sorted(files.items())}))
        self.assertEqual(meta["provenance"], {
            "seed_id": SEED_ENTRY["id"], "exemplar_id": EXEMPLAR_ENTRY["id"],
            "mechanism_family": OFFLINE_MECH, "design_sha256": design,
            "pipeline_version": "env-v1.0",
        })
        self.assertNotIn("service", meta)
        parameters = parse((pkg / "generator/parameters.json").read_bytes())
        self.assertEqual(parameters["token"], KNOWN_TOKEN)
        self.assertNotIn(KNOWN_TOKEN, (pkg / "environment/assets/_env/records.csv").read_text())
        result = synth_env.preflight_and_wire(pkg, False, job["port"])
        self.assertTrue(result["verdict"]["passed"])
        self.assertEqual(result["controls"], {"negative": 2, "positive": 1})
        self.assertEqual(result["initial_sha256"], result["reset_sha256"])
        self.assertEqual(result["public_files"], ["_env/records.csv", "derived.json"])
        self.assertIsNone(result["service_sha256"])
        final_meta = parse((pkg / "metadata.json").read_bytes())
        self.assertEqual(final_meta["public_files"], ["_env/records.csv", "derived.json"])
        self.assertEqual((pkg / "environment/assets/_env/records.csv").read_bytes(),
                         RECORDS)
        report = run_package_verify(pkg)
        self.assertTrue(report["verdict"]["passed"])
        self.assertEqual(report["controls"], {"negative": 2, "positive": 1})
        # 7-argument (sample_ids, token, port) calling form remains supported.
        job2 = dict(job, id="challenge_920011", out_dir=str(self.root / "offline2"))
        assembled2 = synth_env.assemble_package(
            files, job2, ENV_ENTRY, assets,
            {"seed_id": SEED_ENTRY["id"], "exemplar_id": EXEMPLAR_ENTRY["id"]},
            KNOWN_TOKEN, job2["port"])
        meta2 = parse((Path(assembled2["pkg_dir"]) / "metadata.json").read_bytes())
        self.assertEqual(meta2["provenance"]["seed_id"], SEED_ENTRY["id"])
        self.assertEqual(meta2["provenance"]["exemplar_id"], EXEMPLAR_ENTRY["id"])

    def test_service_env_package_end_to_end(self):
        job = {"id": "challenge_920002", "category": "web", "service": True,
               "seed": "synth-920002", "port": 24567,
               "out_dir": str(self.root / "service"), "package_split": "train"}
        assets = {"routes.json": File(ROUTES)}
        files = service_model_files()
        assembled = synth_env.assemble_package(
            files, job, SERVICE_ENV_ENTRY, assets, SEED_ENTRY, EXEMPLAR_ENTRY,
            KNOWN_TOKEN, job["port"])
        pkg = Path(assembled["pkg_dir"])
        self.assertEqual((pkg / "environment/assets/_env/routes.json").read_bytes(),
                         ROUTES)
        flag = pkg / "environment/private/flag"
        self.assertEqual(flag.read_bytes(), (KNOWN_TOKEN + "\n").encode())
        self.assertEqual(stat.S_IMODE(flag.stat().st_mode), 0o400)
        meta = parse((pkg / "metadata.json").read_bytes())
        self.assertEqual(meta["service"], {
            "executable": "vaultsrv", "sha256": "@@EXECUTABLE_SHA256@@",
            "port": job["port"], "private_flag": True,
        })
        parameters = parse((pkg / "generator/parameters.json").read_bytes())
        self.assertEqual(parameters["port"], job["port"])
        self.assertNotIn("token", parameters)
        self.assertNotIn(KNOWN_TOKEN, (pkg / "generator/parameters.json").read_text())
        result = synth_env.preflight_and_wire(pkg, True, job["port"])
        self.assertTrue(result["verdict"]["passed"])
        self.assertEqual(result["controls"], {"negative": 2, "positive": 1})
        self.assertEqual(result["initial_sha256"], result["reset_sha256"])
        self.assertEqual(result["public_files"], ["_env/routes.json", "vaultsrv"])
        self.assertRegex(result["service_sha256"], r"^[0-9a-f]{64}$")
        final_meta = parse((pkg / "metadata.json").read_bytes())
        self.assertEqual(final_meta["service"]["sha256"], result["service_sha256"])
        self.assertEqual(final_meta["service"]["port"], job["port"])
        self.assertNotIn("@@", (pkg / "tests/verify.py").read_text())
        report = run_package_verify(pkg)
        self.assertTrue(report["verdict"]["passed"])
        self.assertEqual(report["controls"], {"negative": 2, "positive": 1})

    def test_offline_v2_package_end_to_end(self):
        job = {"id": "challenge_920003", "category": "crypto", "service": False,
               "seed": "synth-920003", "port": 40003,
               "out_dir": str(self.root / "offline_v2"), "package_split": "train"}
        assets = {"records.csv": File(RECORDS)}
        files = offline_v2_model_files()
        alt = json.loads(files["tests/positive/ready.json"])
        alt["submission"]["answer"]["note"] = "alternate"
        files["tests/positive/alternate.json"] = json.dumps(alt, sort_keys=True) + "\n"
        negative = json.loads(files["tests/negative/missing.json"])
        negative["submission"]["answer"]["weight_sum"] = 14
        files["tests/negative/bad-sum.json"] = json.dumps(negative, sort_keys=True) + "\n"
        assembled = synth_env.assemble_package(
            files, job, ENV_ENTRY, assets, SEED_ENTRY, EXEMPLAR_ENTRY,
            KNOWN_TOKEN, job["port"], verifier="stdio-v2")
        pkg = Path(assembled["pkg_dir"])
        meta = parse((pkg / "metadata.json").read_bytes())
        self.assertEqual(meta["verifier"], "stdio-v2")
        self.assertNotIn(KNOWN_TOKEN, (pkg / "instruction.md").read_text())
        self.assertNotIn(KNOWN_TOKEN, (pkg / "tests/verify.py").read_text())
        result = synth_env.preflight_and_wire(pkg, False, job["port"])
        self.assertTrue(result["verdict"]["passed"])
        self.assertEqual(result["controls"],
                         {"positive": 2, "negative": 3, "derived_negative": 2})
        self.assertEqual(result["initial_sha256"], result["reset_sha256"])
        self.assertEqual(result["public_files"], ["_env/records.csv", "derived.json"])
        report = run_package_verify(pkg)
        self.assertTrue(report["verdict"]["passed"])
        self.assertEqual(report["controls"],
                         {"positive": 2, "negative": 3, "derived_negative": 2})

    def test_v2_derived_anchor_negative_rejects_anchor_blind_verifier(self):
        job = {"id": "challenge_920004", "category": "crypto", "service": False,
               "seed": "synth-920004", "port": 40004,
               "out_dir": str(self.root / "offline_v2_bad"), "package_split": "train"}
        assets = {"records.csv": File(RECORDS)}
        files = offline_v2_model_files()
        files["tests/verify.py"] = '''import json
import sys
from pathlib import Path

EXPECTED = "@@TOKEN_SHA256@@"


def main():
    ok = False
    try:
        submission = json.load(sys.stdin)
        answer = submission["answer"]
        rows = Path("/case/_env/records.csv").read_text(encoding="utf-8").splitlines()[1:]
        weights = [int(row.split(",")[1]) for row in rows if row]
        if (isinstance(submission, dict) and submission.get("schema_version") == 1
                and isinstance(answer, dict)
                and answer.get("record_count") == len(weights)
                and answer.get("weight_sum") == sum(weights)):
            ok = True
    except Exception:
        ok = False
    print(json.dumps({"schema_version": 1, "passed": ok, "score": int(ok),
                      "code": "ok" if ok else "invalid"}))


main()
'''
        wrong = json.loads(files["tests/negative/wrong-token.json"])
        wrong["submission"]["answer"]["record_count"] = 0
        wrong["submission"]["answer"]["weight_sum"] = 0
        files["tests/negative/wrong-token.json"] = json.dumps(wrong, sort_keys=True) + "\n"
        assembled = synth_env.assemble_package(
            files, job, ENV_ENTRY, assets, SEED_ENTRY, EXEMPLAR_ENTRY,
            KNOWN_TOKEN, job["port"], verifier="stdio-v2")
        pkg = Path(assembled["pkg_dir"])
        meta = parse((pkg / "metadata.json").read_bytes())
        meta["public_files"] = ["_env/records.csv", "derived.json"]
        (pkg / "metadata.json").write_bytes(encode(meta))
        challenge = Challenge(pkg)
        challenge.build()
        with self.assertRaisesRegex(Rejected, "derived anchor negative"):
            challenge.check_verifier()


class ScriptedAPI:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.pool = KeyPool(["dummy-key"])

    def call(self, messages):
        self.calls.append([dict(m) for m in messages])
        if not self.replies:
            raise AssertionError("unexpected extra API call")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, str):
            reply = {"content": reply}
        return {
            "content": reply.get("content", ""),
            "finish_reason": reply.get("finish_reason", "stop"),
            "usage": reply.get("usage", {"prompt_tokens": 10,
                                         "completion_tokens": 15,
                                         "total_tokens": 25}),
        }


class StubRegistry:
    def __init__(self, assets, env_entry=ENV_ENTRY, split="train"):
        self._assets = assets
        self._env_entry = env_entry
        self._split = split
        self.sample_calls = []
        self.fail = None

    def sample(self, split, config, seed, *, strict_directions=False):
        self.sample_calls.append((split, config, seed, strict_directions))
        if self.fail is not None:
            raise self.fail
        return {"split": split, "pools": {
            "environment": [self._env_entry],
            "seed": [SEED_ENTRY],
            "exemplar": [EXEMPLAR_ENTRY],
        }}

    def assets(self, split, entry_id):
        assert entry_id == self._env_entry["id"]
        return dict(self._assets)


def make_sqlite_bytes():
    tmp = tempfile.TemporaryDirectory()
    try:
        path = Path(tmp.name) / "probe.sqlite"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE items(id INTEGER, weight INTEGER)")
        conn.executemany("INSERT INTO items VALUES(?, ?)",
                         [(1, 2), (2, 4), (3, 9)])
        conn.commit()
        conn.close()
        return path.read_bytes()
    finally:
        tmp.cleanup()


SQLITE_BYTES = make_sqlite_bytes()
AGENT_ASSETS = {"records.csv": File(RECORDS), "probe.sqlite": File(SQLITE_BYTES)}
AGENT_POLICY = {"probes": {"env-demo": dict(
    PROBE, run_stdout='{"rows": 3, "sum": 15}\n')}}


class AgentLoopTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run_dir = self.root / "run"
        self.job = {"id": "challenge_900050", "category": "crypto", "service": False,
                    "seed": "synth-900050", "port": 40050}
        self.ctx_base = {
            "run_dir": self.run_dir,
            "policy": AGENT_POLICY,
            "max_evolutions": 0,  # Original two-action protocol, including its exact result schema.
            "max_steps": 10,
            "max_repairs": 3,
            "tool_timeout": 1,
            "tool_output_chars": 8000,
            "seed_split": "train",
            "package_split": "train",
            "model": "fake-model",
        }

    def ctx(self, api, registry):
        return dict(self.ctx_base, api=api, registry=registry)

    def test_agent_tool_loop_repair_and_redaction(self):
        good = offline_model_files()
        bad = dict(good)
        bad["generator/generate.py"] = '''import json
from pathlib import Path

params = json.loads(Path("/payload/parameters.json").read_text())
print("leaked " + params["token"])
raise SystemExit(1)
'''
        replies = [
            "===RUN===\nls -la /case/_env\n===END===",
            "===RUN===\ncat /case/_env/records.csv && python3 -ISB -c "
            "\"import sqlite3; c=sqlite3.connect('/case/_env/probe.sqlite'); "
            "print(c.execute('select count(*), sum(weight) from items').fetchone())\"\n"
            "===END===",
            "===RUN===\nsleep 5\n===END===",
            "===RUN===\nno_such_command_xyz\n===END===",
            file_blocks(bad),
            file_blocks({"generator/generate.py": good["generator/generate.py"]}),
        ]
        api = ScriptedAPI(replies)
        registry = StubRegistry(AGENT_ASSETS)
        with patch.object(synth_env, "new_token", return_value=KNOWN_TOKEN):
            result = synth_env.run_job(self.job, self.ctx(api, registry))
        self.assertEqual(result["id"], self.job["id"])
        self.assertEqual(result["category"], "crypto")
        self.assertFalse(result["service"])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["steps"], 6)
        self.assertEqual(result["tool_calls"], 4)
        self.assertEqual(result["repairs"], 1)
        self.assertEqual(result["tokens"], {"prompt_tokens": 60,
                                            "completion_tokens": 90,
                                            "total_tokens": 150})
        self.assertEqual(result["env_entry_id"], "env-demo")
        self.assertEqual(result["seed_id"], SEED_ENTRY["id"])
        self.assertEqual(result["exemplar_id"], EXEMPLAR_ENTRY["id"])
        self.assertEqual(result["mechanism_family"], OFFLINE_MECH)
        self.assertEqual(result["design_sha256"],
                         sha(encode({p: sha(c.encode("utf-8"))
                                     for p, c in sorted(good.items())})))
        self.assertTrue(result["initial_sha256"])
        self.assertEqual(result["controls"], {"negative": 2, "positive": 1})
        self.assertIsNone(result["error"])
        self.assertEqual(set(result), {
            "id", "category", "service", "status", "steps", "tool_calls", "repairs",
            "tokens", "initial_sha256", "controls", "env_entry_id", "seed_id",
            "exemplar_id", "mechanism_family", "design_sha256", "error", "elapsed_s"})
        self.assertEqual(registry.sample_calls, [(
            "train", {"counts": {"environment": 1, "seed": 1, "exemplar": 1},
                      "directions": ["crypto"]}, "synth-900050", True)])
        self.assertTrue((self.run_dir / self.job["id"] / "metadata.json").is_file())
        sample_raw = (self.run_dir / "samples" / f"{self.job['id']}.json").read_text()
        sample = parse((self.run_dir / "samples" / f"{self.job['id']}.json").read_bytes())
        self.assertEqual(sample["env_entry_id"], "env-demo")
        self.assertEqual(sample["env_brief"]["identity"]["asset_count"], 2)
        paths = [row["path"] for row in sample["env_brief"]["files"]]
        self.assertEqual(paths, ["_env/probe.sqlite", "_env/records.csv"])
        self.assertNotIn("alpha,3", sample_raw)
        log_raw = (self.run_dir / "logs" / f"{self.job['id']}.json").read_text()
        log = parse(log_raw.encode("utf-8"))
        self.assertEqual(len(log["steps"]), 6)
        self.assertEqual(log["status"], "passed")
        self.assertNotIn(KNOWN_TOKEN, log_raw)
        self.assertIn("***", log_raw)
        self.assertNotIn(KNOWN_TOKEN, json.dumps(result, ensure_ascii=False))
        final_messages = api.calls[-1]
        joined = "\n".join(m["content"] for m in final_messages
                           if m["role"] == "user")
        self.assertIn("===RESULT step=1/10 exit=0===", joined)
        self.assertIn("records.csv", joined)
        self.assertIn("(3, 15)", joined)
        self.assertIn("===RESULT step=2/10 exit=0===", joined)
        self.assertIn("===RESULT step=3/10 exit=-1===", joined)
        self.assertIn("sandbox error", joined)
        self.assertIn("终端已更换", joined)
        self.assertIn("===RESULT step=4/10 exit=127===", joined)
        self.assertIn("===PACKAGE-REJECTED===", joined)
        self.assertIn("leaked ***", joined)
        self.assertNotIn(KNOWN_TOKEN, joined)
        self.assertTrue(any("===RUN===" in m["content"] for m in final_messages
                            if m["role"] == "assistant"))

    def test_unknown_file_path_rejected_before_storage(self):
        good = offline_model_files()
        replies = [
            file_blocks({"meta_data.json": "{}\n"}),
            file_blocks(good),
        ]
        api = ScriptedAPI(replies)
        registry = StubRegistry(AGENT_ASSETS)
        with patch.object(synth_env, "new_token", return_value=KNOWN_TOKEN):
            result = synth_env.run_job(self.job, self.ctx(api, registry))
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["steps"], 2)
        self.assertEqual(result["repairs"], 0)
        log = parse((self.run_dir / "logs" / f"{self.job['id']}.json")
                    .read_text().encode("utf-8"))
        self.assertEqual(log["steps"][0]["action"], "file")
        self.assertIn("未知的文件路径: meta_data.json", log["steps"][0]["path_error"])
        self.assertIn("该批文件块未保存", log["steps"][0]["path_error"])
        self.assertTrue((self.run_dir / self.job["id"] / "metadata.json").is_file())

    def test_max_steps_and_max_repairs_converge_to_failed(self):
        registry = StubRegistry(AGENT_ASSETS)
        api = ScriptedAPI(["===RUN===\ntrue\n===END===", "===RUN===\ntrue\n===END==="])
        ctx = dict(self.ctx(api, registry), max_steps=2)
        result = synth_env.run_job(self.job, ctx)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["steps"], 2)
        self.assertEqual(result["tool_calls"], 2)
        self.assertEqual(result["repairs"], 0)
        self.assertIn("最大步数", result["error"])
        bad = dict(offline_model_files(), **{"tests/verify.py": "print('ok')\n"})
        api = ScriptedAPI([file_blocks(bad), file_blocks(bad)])
        ctx = dict(self.ctx(api, registry), max_steps=5, max_repairs=1)
        with patch.object(synth_env, "new_token", return_value=KNOWN_TOKEN):
            result = synth_env.run_job(self.job, ctx)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["steps"], 2)
        self.assertEqual(result["repairs"], 2)
        self.assertIn("EXPECTED", result["error"])
        log_raw = (self.run_dir / "logs" / f"{self.job['id']}.json").read_text()
        self.assertNotIn(KNOWN_TOKEN, log_raw)
        self.assertNotIn(KNOWN_TOKEN, json.dumps(result, ensure_ascii=False))
        self.assertFalse((self.run_dir / self.job["id"]).exists())


class CliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.policy = self.root / "policy.json"
        self.policy.write_text(json.dumps(AGENT_POLICY))
        self.keys = self.root / "keys.txt"
        self.keys.write_text("dummy-key-for-test\n")
        self.db = self.root / "empty.sqlite"

    def base_args(self, out, **extra):
        args = ["--out", str(out), "--db", str(self.db),
                "--policy", str(self.policy), "--keys", str(self.keys),
                "--workers", "1"]
        for key, value in extra.items():
            flag = "--" + key.replace("_", "-")
            if value is True:
                args.append(flag)
            elif value is False:
                continue
            else:
                args += [flag, str(value)]
        return args

    def test_cli_skips_pwn_environment_gap_and_resumes(self):
        out = self.root / "run"
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = synth_env.main(self.base_args(
                out, categories="pwn", per_category=1, start_id=900001))
        self.assertEqual(code, 0)
        self.assertNotIn("dummy-key", buffer.getvalue())
        plan = parse((out / "plan.json").read_bytes())
        self.assertEqual(len(plan["jobs"]), 1)
        job = plan["jobs"][0]
        self.assertEqual(job["id"], "challenge_900001")
        self.assertEqual(job["seed"], "synth-900001")
        self.assertEqual(job["port"], 40001)
        self.assertTrue(job["service"])
        self.assertFalse((out / "challenge_900001").exists())
        results = parse((out / "results.json").read_bytes())
        entry = results["challenge_900001"]
        self.assertEqual(entry["status"], "skipped_no_environment")
        self.assertEqual(entry["steps"], 0)
        self.assertEqual(entry["tool_calls"], 0)
        self.assertEqual(entry["repairs"], 0)
        self.assertEqual(entry["tokens"], {"prompt_tokens": 0,
                                           "completion_tokens": 0,
                                           "total_tokens": 0})
        self.assertIsNone(entry["initial_sha256"])
        self.assertIsNone(entry["env_entry_id"])
        summary = parse((out / "summary.json").read_bytes())
        self.assertEqual(summary["counts"], {"passed": 0, "failed": 0,
                                             "skipped_no_environment": 1})
        self.assertEqual(summary["by_category"]["pwn"]["skipped_no_environment"], 1)
        self.assertEqual(summary["total_jobs"], 1)
        self.assertEqual(summary["todo"], 1)
        self.assertEqual(summary["keys_alive"], 1)
        self.assertEqual(summary["model"], "deepseek-v4.1-flash-1017")
        self.assertEqual(summary["package_split"], "train")
        # Default resume keeps skipped_no_environment without touching keys.
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = synth_env.main(self.base_args(
                out, categories="pwn", per_category=1, start_id=900001))
        self.assertEqual(code, 0)
        summary = parse((out / "summary.json").read_bytes())
        self.assertEqual(summary["todo"], 0)
        self.assertEqual(summary["by_category"]["pwn"]["skipped_no_environment"], 1)
        # --force plans the job again.
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = synth_env.main(self.base_args(
                out, categories="pwn", per_category=1, start_id=900001, force=True))
        self.assertEqual(code, 0)
        summary = parse((out / "summary.json").read_bytes())
        self.assertEqual(summary["todo"], 1)

    def test_cli_resume_reruns_failed_and_force(self):
        out = self.root / "resume"
        (out / "challenge_900010").mkdir(parents=True)
        (out / "challenge_900010" / "metadata.json").write_text("{}")

        def prev(rid, category, service, status):
            return {"id": rid, "category": category, "service": service,
                    "status": status, "steps": 0, "tool_calls": 0, "repairs": 0,
                    "tokens": {"prompt_tokens": 0, "completion_tokens": 0,
                               "total_tokens": 0},
                    "initial_sha256": None, "controls": None,
                    "env_entry_id": None, "seed_id": None, "exemplar_id": None,
                    "mechanism_family": None, "design_sha256": None,
                    "error": None, "elapsed_s": 0.1}

        initial = {
            "challenge_900010": prev("challenge_900010", "crypto", False, "passed"),
            "challenge_900011": prev("challenge_900011", "web", True, "failed"),
            "challenge_900012": prev("challenge_900012", "misc", False,
                                     "skipped_no_environment"),
        }
        synth_env._atomic_write_json(out / "results.json", initial)
        calls = []

        def fake_run_job(job, ctx):
            calls.append(job["id"])
            result = prev(job["id"], job["category"], job["service"], "passed")
            result.update(steps=1, tool_calls=0, repairs=0,
                          tokens={"prompt_tokens": 1, "completion_tokens": 2,
                                  "total_tokens": 3},
                          initial_sha256="c" * 64,
                          controls={"negative": 2, "positive": 1})
            pkg = Path(ctx["run_dir"]) / job["id"]
            pkg.mkdir(parents=True, exist_ok=True)
            (pkg / "metadata.json").write_text("{}")
            return result

        args = self.base_args(out, categories="crypto,web,misc", per_category=1,
                              start_id=900010)
        buffer = io.StringIO()
        with patch.object(synth_env, "run_job", side_effect=fake_run_job), \
                contextlib.redirect_stdout(buffer):
            code = synth_env.main(args)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [])
        self.assertNotIn("dummy-key", buffer.getvalue())
        summary = parse((out / "summary.json").read_bytes())
        self.assertEqual(summary["todo"], 0)
        self.assertEqual(summary["counts"], {"passed": 1, "failed": 1,
                                             "skipped_no_environment": 1})
        self.assertEqual(summary["keys_alive"], 0)
        # --retry-failed reruns only the failed job.
        buffer = io.StringIO()
        with patch.object(synth_env, "run_job", side_effect=fake_run_job), \
                contextlib.redirect_stdout(buffer):
            code = synth_env.main(args + ["--retry-failed"])
        self.assertEqual(code, 0)
        self.assertEqual(calls, ["challenge_900011"])
        summary = parse((out / "summary.json").read_bytes())
        self.assertEqual(summary["todo"], 1)
        self.assertEqual(summary["counts"], {"passed": 2, "failed": 0,
                                             "skipped_no_environment": 1})
        self.assertEqual(summary["keys_alive"], 1)
        results = parse((out / "results.json").read_bytes())
        self.assertEqual(results["challenge_900011"]["status"], "passed")
        self.assertEqual(results["challenge_900010"]["steps"], 0)
        # --force reruns everything.
        buffer = io.StringIO()
        with patch.object(synth_env, "run_job", side_effect=fake_run_job), \
                contextlib.redirect_stdout(buffer):
            code = synth_env.main(args + ["--force"])
        self.assertEqual(code, 0)
        self.assertEqual(calls, ["challenge_900011", "challenge_900010",
                                 "challenge_900011", "challenge_900012"])
        summary = parse((out / "summary.json").read_bytes())
        self.assertEqual(summary["todo"], 3)
        self.assertEqual(summary["counts"], {"passed": 3, "failed": 0,
                                             "skipped_no_environment": 0})
        results = parse((out / "results.json").read_bytes())
        self.assertEqual(results["challenge_900010"]["steps"], 1)

    def test_cli_scripted_end_to_end_writes_results_and_artifacts(self):
        out = self.root / "full"
        api = ScriptedAPI([file_blocks(offline_v2_model_files())])
        registry = StubRegistry(AGENT_ASSETS)
        args = self.base_args(out, categories="crypto", per_category=1,
                              start_id=900020, max_steps=5, max_repairs=2,
                              tool_timeout=1, max_evolutions=0)
        buffer = io.StringIO()
        with patch.object(synth_env, "ApiClient", lambda *a, **k: api), \
                patch.object(synth_env, "Registry", lambda *a, **k: registry), \
                patch.object(synth_env, "new_token", return_value=KNOWN_TOKEN), \
                contextlib.redirect_stdout(buffer):
            code = synth_env.main(args)
        self.assertEqual(code, 0)
        console = buffer.getvalue()
        self.assertNotIn(KNOWN_TOKEN, console)
        self.assertNotIn("dummy-key", console)
        results_raw = (out / "results.json").read_text()
        results = parse((out / "results.json").read_bytes())
        entry = results["challenge_900020"]
        self.assertEqual(entry["status"], "passed")
        self.assertEqual(entry["steps"], 1)
        self.assertEqual(entry["tool_calls"], 0)
        self.assertEqual(entry["repairs"], 0)
        self.assertEqual(entry["env_entry_id"], "env-demo")
        self.assertEqual(entry["seed_id"], SEED_ENTRY["id"])
        self.assertEqual(entry["exemplar_id"], EXEMPLAR_ENTRY["id"])
        self.assertEqual(entry["mechanism_family"], OFFLINE_MECH)
        self.assertEqual(entry["controls"],
                         {"positive": 1, "negative": 2, "derived_negative": 1})
        self.assertTrue(entry["initial_sha256"])
        self.assertEqual(entry["tokens"]["total_tokens"], 25)
        self.assertIsNone(entry["error"])
        self.assertNotIn(KNOWN_TOKEN, results_raw)
        summary = parse((out / "summary.json").read_bytes())
        self.assertEqual(summary["counts"], {"passed": 1, "failed": 0,
                                             "skipped_no_environment": 0})
        self.assertEqual(summary["keys_alive"], 1)
        self.assertEqual(summary["by_category"]["crypto"]["passed"], 1)
        sample_raw = (out / "samples" / "challenge_900020.json").read_text()
        log_raw = (out / "logs" / "challenge_900020.json").read_text()
        self.assertIn("env_brief", sample_raw)
        self.assertNotIn(KNOWN_TOKEN, sample_raw)
        self.assertNotIn(KNOWN_TOKEN, log_raw)
        pkg = out / "challenge_900020"
        meta = parse((pkg / "metadata.json").read_bytes())
        self.assertEqual(meta["id"], "challenge_900020")
        self.assertEqual(meta["verifier"], "stdio-v2")
        self.assertEqual(meta["env"]["entry_id"], "env-demo")
        self.assertEqual((pkg / "environment/assets/_env/records.csv").read_bytes(),
                         RECORDS)


class PublicContractTests(unittest.TestCase):
    def test_public_scan_rejects_leaks_in_content_and_names(self):
        for files in (
            {"note.txt": File(b"secret = 1\n")},
            {"note.txt": File(b"python3 solve.py\n")},
            {"note.txt": File(b"print('flag{test}')")},
            {"solve.py": File(b"print(1)\n")},
        ):
            with self.subTest(files=list(files)), self.assertRaises(Rejected):
                public_scan(files)
        public_scan({"note.txt": File(RECORDS)})


if __name__ == "__main__":
    unittest.main()
