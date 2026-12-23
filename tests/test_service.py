"""Local integration checks. Both test servers live behind the actual supervisor."""
import errno
import json
import os
import secrets
import shlex
import shutil
import socket
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from foundry.challenge import Challenge
from foundry.contracts import ROOT, Rejected, encode, parse, sha, validate
from foundry.files import File, digest
from foundry.limits import Limits, MIB
from foundry.sandbox import Sandbox
from foundry.service import Service
from foundry.session import Attempt
from tests.probes import record

SOURCE = (ROOT / "tests/probes/health.py").read_bytes()
EXISTING = ROOT / "tests/packages/challenge_000001"
FIELDS = ("net", "user", "mnt", "pid", "ipc", "uts", "cgroup")


def service_spec(port, private=True, code=SOURCE):
    return {"executable": "health", "sha256": sha(code), "port": port, "private_flag": private}


def public_files(tag, code=SOURCE):
    return {"health": File(code, True), "probe-tag": File(tag.encode())}


def request(port, data=b"?"):
    code = f"""
import socket
with socket.create_connection(('localhost', {port}), timeout=1) as sock:
    sock.sendall({data!r})
    print(sock.makefile('rb').readline().decode().strip())
"""
    return shlex.join(["python3", "-ISB", "-c", code])


def children(pid):
    return [int(v) for v in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]


def descendants(pid):
    for child in children(pid):
        yield child
        yield from descendants(child)


def namespaces(pid):
    return {name: os.stat(f"/proc/{pid}/ns/{name}").st_ino for name in FIELDS}


class ServiceStaging(unittest.TestCase):
    def test_manifest_must_match_and_private_file_cannot_be_replaced(self):
        marker = File(secrets.token_bytes(32))
        files = public_files("stage")
        spec = service_spec(23501)
        server = Service.load(spec, marker)
        self.assertNotIn(marker.data, encode(server.public()))
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            root = parent / "server"
            server.stage(root, files)
            private = parent / "flag"
            self.assertEqual(private.read_bytes(), marker.data)
            self.assertEqual(stat.S_IMODE(private.stat().st_mode), 0o400)
            self.assertFalse((root / "flag").exists())
            self.assertEqual((root / "health").read_bytes(), SOURCE)
            self.assertTrue(os.access(root / "health", os.X_OK))
            private.unlink()
            victim = parent / "sentinel"
            victim.write_bytes(b"unchanged")
            private.symlink_to(victim)
            with self.assertRaises(FileExistsError):
                server.stage(parent / "second", files)
            self.assertEqual(victim.read_bytes(), b"unchanged")
        for item in (None, File(SOURCE), File(b"unexpected", True)):
            with self.subTest(binary=item is not None), self.assertRaisesRegex(Rejected, "executable"):
                server.check({"health": item} if item else {})
        for value in (None, File(b""), File(bytes(4097))):
            with self.assertRaises(Rejected):
                Service.load(spec, value)
        with self.assertRaises(Rejected):
            Service.load(dict(spec, private_flag=False), marker)
        for path in ("/bin/test", "../health", "dir/../file", "a b"):
            with self.assertRaises(Rejected):
                Service.load(dict(spec, executable=path), marker)

    def test_service_schema_rejects_unknown_or_ambiguous_settings(self):
        base = parse((EXISTING / "metadata.json").read_bytes())
        spec = service_spec(23501)
        self.assertEqual(validate("metadata", dict(base, service=spec))["schema_version"], 1)
        for invalid in (dict(spec, host="0.0.0.0"), dict(spec, port=1023), dict(spec, port=65536),
                        dict(spec, sha256="no"), dict(spec, private_flag=1), {}, None):
            with self.assertRaises(Rejected):
                validate("metadata", dict(base, service=invalid))


class PairIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.limits = Limits(timeout_seconds=4, memory_mib=128, file_mib=2, snapshot_mib=4)
        cls.box = Sandbox(limits=cls.limits)

    def setUp(self):
        # Reserve a spare host port without listen(). Only private namespaces may serve it.
        host = socket.socket()
        self.addCleanup(host.close)
        host.bind(("127.0.0.1", 0))
        self.port = host.getsockname()[1]

    def host_refused(self):
        with socket.socket() as probe:
            probe.settimeout(1)
            self.assertEqual(probe.connect_ex(("127.0.0.1", self.port)), errno.ECONNREFUSED)

    def inspect_pair(self, term):
        """Observe the real child processes while both are idle, without mounting proc inside."""
        owner = term.proc.pid
        tree = list(descendants(owner))
        ends = [pid for pid in tree if not children(pid)]
        self.assertEqual(len(ends), 2)
        jobs = {}
        guards = {}
        for pid in ends:
            proc = Path(f"/proc/{pid}")
            task = "player" if (proc / "comm").read_text().strip() == "bash" else "server"
            status = dict(row.split(":", 1) for row in (proc / "status").read_text().splitlines())
            guards[task] = {key: int(status[key], 16 if key == "CapEff" else 10)
                            for key in ("NoNewPrivs", "Seccomp", "CapEff")}
            self.assertEqual(guards[task], {"NoNewPrivs": 1, "Seccomp": 2, "CapEff": 0})
            jobs[task] = namespaces(pid)
        self.assertEqual(set(jobs), {"server", "player"})
        host = namespaces("self")
        for field in FIELDS:
            a, b = jobs["server"][field], jobs["player"][field]
            self.assertNotIn(host[field], (a, b))
            self.assertEqual(a == b, field == "net", field)
        self.assertEqual(namespaces(owner)["net"], jobs["player"]["net"])
        network = Path(f"/proc/{owner}/net/dev").read_text().splitlines()[2:]
        interfaces = [row.split(":", 1)[0].strip() for row in network]
        self.assertEqual(interfaces, ["lo"])
        sockets = [p for p in Path(f"/proc/{owner}/fd").iterdir()
                   if os.readlink(p).startswith("socket:")]
        self.assertEqual(sockets, [])
        return dict(jobs, interfaces=interfaces, supervisor_sockets=len(sockets),
                    process_guards=guards), [owner, *tree]

    def assert_gone(self, pids):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if not any(Path(f"/proc/{pid}").exists() for pid in pids):
                return
            time.sleep(0.02)
        self.fail("sandbox child survived cleanup")

    def response(self, terminal):
        reply = terminal.command(request(self.port))
        self.assertEqual(reply["exit"], 0, reply["output"])
        return json.loads(reply["output"])

    def test_simultaneous_pairs_share_only_private_loopback(self):
        marker = File(secrets.token_bytes(32))
        left = Service.load(service_spec(self.port), marker)
        right = Service.load(service_spec(self.port, private=False), None)
        self.host_refused()
        with self.box.terminal(public_files("left"), service=left) as a, \
             self.box.terminal(public_files("right"), service=right) as b:
            left_ns, pids_a = self.inspect_pair(a)
            right_ns, pids_b = self.inspect_pair(b)
            self.assertNotEqual(left_ns["player"]["net"], right_ns["player"]["net"])
            self.host_refused()
            for terminal in (a, b):
                result = terminal.command("""
test ! -e /flag && test ! -e /proc && test ! -e /payload/verify.py &&
test ! -e /case/../flag && touch /tmp/player-only &&
echo changed > probe-tag && echo changed > health &&
python3 -ISB - <<'PY'
import errno, os, socket
for path in ('/flag','/case/../flag'):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    except OSError as e:
        assert e.errno in (errno.EROFS, errno.EACCES)
    else:
        os.close(fd)
        raise RuntimeError("player wrote to private path")
with socket.socket() as s:
    s.settimeout(1)
    assert s.connect_ex(("192.0.2.1", 80)) == errno.ENETUNREACH
PY""")
                self.assertEqual(result, {"exit": 0, "output": ""})
            one, two = self.response(a), self.response(b)
            common = {"count": 1, "case_write_check": "EROFS", "outside": "ENETUNREACH",
                      "uid": 1000, "proc": False, "player_tmp": False,
                      "memory": [128*MIB]*2, "file": [2*MIB]*2}
            # Owner permissions may reject the write before the mount's EROFS check.
            self.assertIn(one["write_check"], ("EACCES", "EROFS"))
            self.assertEqual(one, dict(common, tag="left", mode="0o400", read_bytes=32,
                                       mount_read_only=True, write_check=one["write_check"]))
            self.assertEqual(two, dict(common, tag="right", mode=None, read_bytes=0,
                                       mount_read_only=None, write_check="ENOENT"))
            self.assertEqual(self.response(a)["count"], 2)
            self.assertEqual((a.path.parent / "flag").read_bytes(), marker.data)
            self.assertFalse((b.path.parent / "flag").exists())
            # A concurrent read-only job (the grader path) has neither the listener nor its secret.
            _, out = self.box.run({}, ["python3", "-ISB", "-c", f"""
import errno, os, socket
assert not os.path.exists("/flag")
with socket.socket() as s:
    assert s.connect_ex(("127.0.0.1", {self.port})) == errno.ECONNREFUSED
print("separate")"""], readonly=True)
            self.assertEqual(out, b"separate\n")
            state = a.finish()
            self.assertEqual(set(state), {"health", "probe-tag"})
            self.assertFalse(any(marker.data in f.data for f in state.values()))
            self.assertEqual(self.response(b)["count"], 2)
        self.assert_gone(pids_a + pids_b)
        self.assertFalse(a.path.parent.exists() or b.path.parent.exists())
        self.host_refused()
        record("pair", host_net=namespaces("self")["net"], port=self.port,
               host_connect="ECONNREFUSED", player_external="ENETUNREACH",
               grader_connect="ECONNREFUSED", namespaces=[left_ns, right_ns],
               server_reports=[one, two], all_processes_reaped=True, player_flag_write_denied=True)

    def test_exit_and_unready_services_fail_closed(self):
        spec = service_spec(self.port, False)
        with self.box.terminal(public_files("exit"), service=Service.load(spec, None)) as terminal:
            _, pids = self.inspect_pair(terminal)
            try:
                terminal.command(request(self.port, b"X"))
            except Rejected:
                pass  # The supervisor may close the player before its last reply.
            if terminal.proc:
                self.assertNotEqual(terminal.proc.wait(timeout=2), 0)
            with self.assertRaises(Rejected):
                terminal.command("true")
        self.assert_gone(pids)
        box = Sandbox(timeout=0.6)
        for src in (b"#!/bin/bash\nexit 1\n", b"#!/bin/bash\nexec sleep 8\n"):
            invalid = Service.load(service_spec(self.port, False, src), None)
            with self.assertRaises(Rejected):
                box.terminal(public_files("unready", src), service=invalid)
        self.host_refused()

    def test_supervisor_rejects_original_network(self):
        # Without unshare the trusted helper must stop before opening a socket or spawning a job.
        config = {"owner_pid": os.getpid(), "net": namespaces("self")["net"]}
        proc = subprocess.run(["/usr/bin/python3", "-ISB", str(ROOT / "foundry/pair.py"),
                               encode(config).decode()], capture_output=True, timeout=3)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(b"expected a new loopback-only namespace", proc.stderr)

    def test_metadata_flows_through_build_reset_and_private_staging(self):
        # Add only test configuration and a neutral probe to a disposable copy of an old package.
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp, "fixture")
            shutil.copytree(EXISTING, bundle, ignore=shutil.ignore_patterns("attempt_*"))
            meta = parse((bundle / "metadata.json").read_bytes())
            meta["runtime"] = {"timeout_seconds": 3, "memory_mib": 128, "file_mib": 2, "snapshot_mib": 4}
            meta["service"] = service_spec(self.port)
            for name, file in public_files("reset").items():
                path = bundle / "environment/assets" / name
                path.write_bytes(file.data)
                path.chmod(0o755 if file.executable else 0o644)
                meta["public_files"].append(name)
            (bundle / "metadata.json").write_bytes(encode(meta))
            marker = secrets.token_hex(16).encode()
            private = bundle / "environment/private"
            private.mkdir()
            (private / "flag").write_bytes(marker)
            challenge = Challenge(bundle)
            report = challenge.build()
            self.assertEqual(report["limits"], meta["runtime"])
            self.assertEqual(report["service"]["sha256"], sha(SOURCE))
            self.assertNotIn("private/flag", challenge.initial())
            with Attempt(challenge) as attempt:
                first = attempt.terminal
                before = self.response(first)
                self.assertEqual(before["count"], 1)
                second = self.response(first)
                self.assertEqual(second["count"], 2)
                self.assertEqual(before["memory"], [128*MIB]*2)
                self.assertEqual(before["file"], [2*MIB]*2)
                self.assertEqual(attempt.reset(), report["initial_sha256"])
                self.assertFalse(first.path.parent.exists())
                after = self.response(attempt.terminal)
                self.assertEqual(after, before)
                self.assertEqual(digest(attempt.files), report["initial_sha256"])
            raw = attempt.log_file.read_bytes()
            self.assertNotIn(marker, raw)
            resets = [row["data"] for row in map(parse, raw.splitlines()) if row["event"] == "reset"]
            self.assertEqual(resets, [{"initial_sha256": report["initial_sha256"],
                                       "ready_service": report["service"]}]*2)
            record("service_reset", limits=report["limits"], ready_resets=len(resets),
                   counts=[before["count"], second["count"], after["count"]],
                   trace_contains_private_value=marker in raw, metadata_version=meta["schema_version"])
