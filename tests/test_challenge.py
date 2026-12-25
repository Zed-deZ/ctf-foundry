import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from foundry.challenge import Challenge
from foundry.contracts import ROOT, Rejected, encode, parse, validate
from foundry.files import EPOCH, File, digest
from foundry.session import Attempt, acceptance


class PackageTests(unittest.TestCase):
    def package(self, number=1):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dest = Path(tmp.name) / "bundle"
        src = ROOT / "tests/packages" / f"challenge_{number:06d}"
        return shutil.copytree(src, dest, ignore=shutil.ignore_patterns("attempt_*"))

    def test_two_full_loops_and_complete_private_traces(self):
        for n in (1, 2):
            with self.subTest(n=n):
                c = Challenge(self.package(n))
                result = acceptance(c)
                self.assertEqual(result["initial_sha256"], result["reset_sha256"])
                self.assertEqual(result["controls"], {"positive": 1, "negative": 2})
                self.assertEqual(result["verdict"]["score"], 1)
                rows = [validate("trajectory", parse(line)) for line in
                        Path(result["trace"]).read_bytes().splitlines()]
                self.assertEqual([r["seq"] for r in rows], list(range(len(rows))))
                self.assertTrue(all(r["actor"] == "reference" and r["split"] == "dev" for r in rows))
                self.assertEqual([r["event"] for r in rows],
                                 ["build", "reset", "start", "command", "reset", "start",
                                  "command", "command", "submission", "verdict", "destroy"])

    def test_reference_exit_and_exec_do_not_close_terminal(self):
        exit_path = self.package(1)
        solve = exit_path / "solution/solve.sh"
        solve.write_text(solve.read_text() + "\nexit 0\n")
        exec_path = self.package(1)
        solve = exec_path / "solution/solve.sh"
        solve.write_text("exec /bin/bash <<'REF_EOF'\n" + solve.read_text().rstrip("\n")
                         + "\nREF_EOF\n")
        for path in (exit_path, exec_path):
            with self.subTest(path=path.name):
                self.assertEqual(acceptance(Challenge(path))["verdict"]["score"], 1)

    def test_live_reset_removes_processes_and_restores_files(self):
        c = Challenge(self.package())
        c.build()
        with Attempt(c) as a:
            first = a.terminal
            self.assertEqual(a.command("echo noise > ledger.csv; touch /tmp/noise; sleep 30 &")["exit"], 0)
            self.assertEqual(a.reset(), digest(c.initial()))
            self.assertIsNone(first.proc)
            self.assertFalse(first.path.exists())
            self.assertEqual(a.command('test ! -e /tmp/noise && test -z "$(jobs)"')["exit"], 0)
            self.assertEqual(int(a.command("stat -c %Y ledger.csv")["output"]), EPOCH)
            self.assertFalse(a.submit({"schema_version": 1, "answer": 1})["passed"])
            with self.assertRaises(Rejected):
                a.reset()

    def test_solver_protocol_and_private_grader(self):
        path = self.package(2)
        prompt = path.parent / "prompt.txt"
        prompt.write_text("Public only\n$instruction")
        events = [{"command": "ls -A; ls -A /payload"}, {"reset": True},
                  {"command": """echo '{"oak":7,"pine":9}' > display.json
echo 'raise Exception()' > json.py
echo 'print(0)' > verify.py"""},
                  {"submit": {"schema_version": 1, "answer": "ready"}}]
        proc = subprocess.run([sys.executable, "-m", "foundry", "play", str(path),
                               "--prompt", str(prompt)], cwd=ROOT, check=True,
                              input=b"".join(encode(e) + b"\n" for e in events), capture_output=True)
        reply = [parse(line) for line in proc.stdout.splitlines()]
        self.assertTrue(reply[0]["prompt"].startswith("Public only"))
        self.assertEqual(reply[1]["output"], "display.json\nreadings.jsonl\n")
        self.assertEqual(reply[-1], {"passed": True, "score": 1})
        self.assertNotIn(b"solution", proc.stdout)
        self.assertNotIn(b"verify.py", proc.stdout)
        self.assertEqual(proc.stderr, b"")
        trace = next((path / "trajectories").glob("attempt_*/events.jsonl"))
        self.assertTrue(all(parse(row)["actor"] == "solver" for row in trace.read_bytes().splitlines()))

    def test_nondeterministic_builder_fails(self):
        path = self.package()
        with (path / "environment/reset.sh").open("a") as f:
            f.write('tag=$(python3 -ISB -c "import os; print(os.urandom(16).hex())")\n'
                    'sed -i "s/^a,/$tag,/" ledger.csv\n')
        c = Challenge(path)
        with self.assertRaisesRegex(Rejected, "non-deterministic"):
            c.build()
        with self.assertRaises(Rejected):
            c.initial()

    def test_script_python_flags_keep_hashseed_determinism(self):
        from foundry.challenge import PYTHON
        from foundry.sandbox import Sandbox
        flags = "".join(PYTHON[1:])
        self.assertIn("S", flags)
        self.assertIn("B", flags)
        self.assertNotIn("I", flags)
        self.assertNotIn("E", flags)
        code = ("import hashlib, marshal\n"
                "src = 'VALUES = {\"0.0.0.0\", \"::1\", \"localhost\", \"127.0.0.1\"}\\n'\n"
                "print(hashlib.sha256(marshal.dumps(compile(src, 'x.py', 'exec'))).hexdigest())\n")
        outputs = {Sandbox().run({}, PYTHON + ["-c", code])[1] for _ in range(4)}
        self.assertEqual(len(outputs), 1, outputs)

    def test_dockerfile_and_public_leak_checks(self):
        path = self.package()
        docker = path / "environment/Dockerfile"
        old = docker.read_bytes()
        docker.write_text("FROM unknown\nRUN false\n")
        with self.assertRaisesRegex(Rejected, "Dockerfile"):
            Challenge(path)
        docker.write_bytes(old)
        with (path / "environment/reset.sh").open("a") as f:
            f.write("echo 'flag{secret}' >> ledger.csv\n")
        with self.assertRaisesRegex(Rejected, "leak"):
            Challenge(path).build()
        (path / "instruction.md").write_text("参考解如下")
        with self.assertRaisesRegex(Rejected, "leak"):
            Challenge(path)

    def test_extra_file_and_missing_control_fail(self):
        path = self.package()
        with (path / "environment/reset.sh").open("a") as f:
            f.write("touch unexpected\n")
        with self.assertRaisesRegex(Rejected, "unexpected public"):
            Challenge(path).build()
        shutil.rmtree(path / "tests/negative")
        with self.assertRaisesRegex(Rejected, "negative"):
            Challenge(path)

    def test_verifier_errors_fail_closed(self):
        c = Challenge(self.package())
        c.build()
        for code in ("print('ok')", "print('NaN')", "raise SystemExit(1)",
                     "print('{ \"score\": 1 }')",
                     """print('{"passed":true,"score":0,"code":"yes","schema_version":1}')""",
                     "open('/case/ledger.csv','w').write('malicious')"):
            c.verifier = File(code.encode())
            with self.subTest(code=code), self.assertRaises(Rejected):
                c.grade(c.initial(), {"schema_version": 1, "answer": 11})
        c.verifier = File(b"""print('{"passed":true,"score":1,"code":"ok","schema_version":1}')""")
        with self.assertRaisesRegex(Rejected, "negative"):
            c.check_verifier()
