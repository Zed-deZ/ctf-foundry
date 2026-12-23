import os
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from foundry.contracts import ROOT, Rejected
from foundry.files import File
from foundry.sandbox import Sandbox


class Isolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.box = Sandbox()

    def test_two_live_sessions_are_disjoint_and_persistent(self):
        with self.box.terminal({}) as left, self.box.terminal({}) as right:
            self.assertEqual(left.command("export TOKEN=left; echo first > local; cd /tmp; "
                                          "echo one > marker; sleep 15 & save=$!")["exit"], 0)
            self.assertEqual(left.command('kill -0 "$save" && echo "$TOKEN $PWD" && cat marker'),
                             {"exit": 0, "output": "left /tmp\none\n"})
            self.assertEqual(right.command('test -z "${TOKEN-}" && test ! -e /tmp/marker && '
                                           'test ! -e /case/local && pwd'),
                             {"exit": 0, "output": "/case\n"})
            self.assertEqual(right.command("echo right > local; cat local")["output"], "right\n")
            self.assertEqual(left.command("cat /case/local")["output"], "first\n")
            self.assertEqual(left.command("echo $$")["output"], right.command("echo $$")["output"])
            self.assertEqual(left.finish()["local"].data, b"first\n")
        self.assertFalse(left.path.exists())
        self.assertFalse(right.path.exists())

    def test_network_namespaces_are_independent_and_offline(self):
        with self.box.terminal({}) as a, self.box.terminal({}) as b:
            # Both listeners remain open on the very same local port.
            listener = """python3 -ISB -c 'import socket,time,pathlib
s=socket.socket()
s.bind(("127.0.0.1", 24893))
s.listen()
pathlib.Path("running").touch()
time.sleep(15)' &
for i in {1..50}; do test -f running && break; sleep 0.02; done
test -f running"""
            for terminal in (a, b):
                self.assertEqual(terminal.command(listener)["exit"], 0)
                self.assertEqual(terminal.command("""python3 -ISB - <<'PY'
import errno, socket
s = socket.socket()
s.settimeout(0.5)
assert s.connect_ex(("192.0.2.1", 80)) == errno.ENETUNREACH
PY""")["exit"], 0)

    def test_minimal_filesystem_environment_and_seccomp(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, HOST_ONLY="sentinel"):
            hostfile = Path(d) / "host-file"
            hostfile.write_text("host only")
            with self.box.terminal({}) as t:
                for path in [hostfile, ROOT, Path("/proc"), Path("/sys"), Path("/root"),
                             Path("/var/run/docker.sock"), Path("/solution"), Path("/tests"),
                             Path("/payload/verify.py"), Path("/generator"), Path("/trajectories")]:
                    self.assertEqual(t.command("test ! -e " + shlex.quote(str(path)))["exit"], 0)
                self.assertEqual(t.command('test -z "${HOST_ONLY-}" && test -z "$(ls -A /payload)"')["exit"], 0)
                self.assertNotEqual(t.command("touch /etc/should-fail")["exit"], 0)
                self.assertEqual(t.command("""python3 -ISB - <<'PY'
import ctypes, errno
libc = ctypes.CDLL(None, use_errno=True)
assert libc.unshare(0) == -1 and ctypes.get_errno() == errno.EPERM
PY""")["exit"], 0)
            self.assertEqual(hostfile.read_text(), "host only")

    def test_read_only_boundary_and_private_payload(self):
        files = {"visible": File(b"input")}
        _, out = self.box.run(files, ["cat", "/payload/secret"], readonly=True,
                              payload={"secret": File(b"private")})
        self.assertEqual(out, b"private")
        with self.assertRaises(Rejected):
            self.box.run(files, ["touch", "other"], readonly=True)
        with self.assertRaises(Rejected):
            self.box.run(files, ["cat", "/payload/secret"])

    def test_links_and_special_files_rejected_on_exit(self):
        for cmd in ("ln -s /etc/passwd fake", "ln visible alias",
                    "python3 -ISB -c 'import os;os.mkfifo(\"pipe\")'"):
            with self.subTest(cmd=cmd), self.assertRaises(Rejected):
                self.box.run({"visible": File(b"a")}, ["bash", "-c", cmd])

    def test_deadline_and_size_limit_release_workdir(self):
        box = Sandbox(timeout=0.5)
        with self.assertRaisesRegex(Rejected, "deadline"):
            with box.terminal({}) as t:
                t.command("sleep 10")
        self.assertFalse(t.path.exists())
        with self.assertRaisesRegex(Rejected, "output limit"):
            self.box.run({}, ["python3", "-ISB", "-c", "print('a'*300000)"])

    def test_no_host_fallback(self):
        with patch("foundry.sandbox.subprocess.Popen", side_effect=FileNotFoundError) as call:
            with self.assertRaises(FileNotFoundError):
                self.box.run({}, ["true"])
            call.assert_called_once()
            self.assertEqual(call.call_args.args[0][0], "/usr/bin/bwrap")
