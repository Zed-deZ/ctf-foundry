import json
import re
import shlex
import tempfile
import time
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from foundry import runtime
from foundry.contracts import ROOT, Rejected, parse, sha, validate
from foundry.files import File, read_file
from foundry.limits import Limits, MIB
from foundry.sandbox import Sandbox
from foundry.service import Service
from foundry.toolchain import install_wheels
from tests.probes import record

META = parse((ROOT / "tests/packages/challenge_000001/metadata.json").read_bytes())
PROBES = ROOT / "tests/probes"
PYTHON = ["python3", "-ISB", "-c"]


def checked(test, terminal, cmd):
    reply = terminal.command(cmd)
    test.assertEqual(reply["exit"], 0, reply["output"])
    return reply["output"]


class ToolImage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.box = Sandbox()

    def test_gcc_binutils_debuggers_and_compiled_permission_checks(self):
        source = read_file(PROBES / "status.c")
        with tempfile.TemporaryDirectory() as tmp:
            sentinel = Path(tmp, "host-only")
            sentinel.write_text("untouched")
            with self.box.terminal({"status.c": source}) as term:
                # Fixed text addresses let GDB resolve the test breakpoint without /proc.
                checked(self, term, "gcc -std=c11 -Wall -Werror -g -no-pie status.c -o status")
                header = checked(self, term, "readelf -h status")
                self.assertIn("ELF64", header)
                self.assertIn("i386:x86-64", checked(self, term, "objdump -f status"))
                path = shlex.quote(str(sentinel))
                result = json.loads(checked(self, term, f"./status {path}"))
                self.assertEqual(result, {
                    "uid": 1000, "no_host_file": 1, "no_proc": 1, "no_flag": 1, "no_verifier": 1,
                    "gcc_read_only": 1, "headers_read_only": 1, "unshare_denied": 1,
                    "attach_denied": 1, "seize_denied": 1,
                })
                debug = checked(self, term, 'gdb -nx -batch -ex "set disable-randomization off" '
                                f'-ex "break main" -ex run -ex continue --args ./status {path}')
                self.assertIn("Breakpoint 1, main", debug)
                self.assertIn("exited normally", debug)
                self.assertEqual(json.loads(next(v for v in debug.splitlines() if v.startswith("{"))),
                                 result)
                trace = checked(self, term, f"strace -e write -o writes ./status {path} && cat writes")
                self.assertEqual(json.loads(trace.splitlines()[0]), result)
                self.assertIn("write(1,", trace)
                self.assertIn("exited with 0", trace)
                versions = {tool: checked(self, term, tool + " --version").splitlines()[0]
                            for tool in ("gcc", "readelf", "gdb", "strace")}
                binary = term.finish()["status"]
            self.assertEqual(sentinel.read_text(), "untouched")
        self.assertTrue(binary.executable and binary.data.startswith(b"\x7fELF"))
        # Nonterminal build/verify processes get no debugger exception in seccomp.
        with self.assertRaisesRegex(Rejected, "sandbox exit"):
            self.box.run({}, ["strace", "/bin/true"], readonly=True)
        record("native", runtime_sha256=self.box.runtime_sha256, versions=versions,
               output_format="ELF64", compiled_checks=result,
               gdb_breakpoint=next(v for v in debug.splitlines() if "Breakpoint 1, main" in v).split(" (")[0],
               strace_observation=next(v for v in trace.splitlines() if v.startswith("write(1,")),
               nonterminal_trace_denied=True)

    def test_restricted_python_libraries_run_from_read_only_image(self):
        code = """
import errno, importlib.util, json, os
import capstone, elftools, pwnlib
from elftools.elf.elffile import ELFFile
from pwnlib.util.packing import p16, u16
from pwnlib.tubes.remote import remote
with open('/usr/bin/gcc', 'rb') as f:
    bits = ELFFile(f).elfclass
assert remote and u16(p16(1234)) == 1234 and bits == 64
assert importlib.util.find_spec('pwnlib.shellcraft') is None
assert importlib.util.find_spec('pwnlib.rop') is None
assert importlib.util.find_spec('pwn') is None
assert not os.path.exists('/proc') and not os.path.exists('/flag')
for lib in (capstone, elftools, pwnlib):
    assert lib.__file__.startswith('/usr/lib/python3/dist-packages/')
    try:
        fd = os.open(lib.__file__, os.O_WRONLY)
    except OSError as exc:
        assert exc.errno == errno.EROFS
    else:
        os.close(fd)
        raise RuntimeError("writable module")
print(json.dumps({"pwntools":pwnlib.__version__, "pyelftools":elftools.__version__,
                  "capstone":capstone.__version__, "elf_bits":bits}))
"""
        with self.box.terminal({}) as term:
            observed = json.loads(checked(self, term, "python3 -IB -c " + shlex.quote(code)))
        self.assertEqual(observed, {"pwntools": "4.14.1", "pyelftools": "0.32",
                                    "capstone": "5.0.3", "elf_bits": 64})
        record("python_tools", observed=observed, write_errno="EROFS", packaging="allowlist")

    def test_cold_offline_build_matches_reviewed_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "image")
            runtime.build(root)
            observed = runtime.manifest(root)
            self.assertEqual(observed, parse(runtime.LOCK.read_bytes()))
            self.assertEqual(observed["runtime_sha256"], self.box.runtime_sha256)
        record("rebuild", clean_image_sha256=observed["runtime_sha256"],
               wheels_lock_sha256=observed["wheels_lock_sha256"], tools_checked=len(observed["tools"]))

    def test_corrupted_tool_and_wheel_are_rejected_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            # A throwaway image with a fake file will never be executed.
            fake = folder / self.box.runtime_sha256 / "usr/bin"
            fake.mkdir(parents=True)
            for name in runtime.TOOLS:
                (fake / name).write_bytes(b"changed")
            with patch.object(runtime, "RUNTIME", folder):
                with self.assertRaisesRegex(Rejected, "integrity mismatch"):
                    runtime.prepare()
            (folder / "PySocks-1.7.1-py3-none-any.whl").write_bytes(b"changed")
            with self.assertRaisesRegex(Rejected, "untrusted wheel"):
                install_wheels(folder / "out", folder)


class ResourceLimits(unittest.TestCase):
    def test_schema_defaults_bounds_and_types(self):
        self.assertNotIn("runtime", validate("metadata", META))
        schema = parse((ROOT / "contracts/metadata.schema.json").read_bytes())
        defaults = {k: v["default"] for k, v in schema["properties"]["runtime"]["properties"].items()}
        self.assertEqual(defaults, asdict(Limits()))
        self.assertEqual(defaults, dict(timeout_seconds=10, memory_mib=256, file_mib=16, snapshot_mib=16))
        for key, low, high in [("timeout_seconds", 0.1, 120), ("memory_mib", 32, 2048),
                               ("file_mib", 1, 128), ("snapshot_mib", 1, 256)]:
            for value in (low, high):
                spec = validate("metadata", dict(META, runtime={key: value}))
                self.assertEqual(getattr(Limits(**spec["runtime"]), key), value)
            for value in (0, high + 1, True, "1"):
                with self.subTest(key=key, value=value), self.assertRaises(Rejected):
                    validate("metadata", dict(META, runtime={key: value}))
        for spec in ({"extra": 1}, {"file_mib": 1.5}, {"timeout_seconds": 0.09}):
            with self.assertRaises(Rejected):
                validate("metadata", dict(META, runtime=spec))

    def test_documented_metadata_fragment_and_defaults(self):
        doc = (ROOT / "contracts/PACKAGE.md").read_text()
        snippets = [json.loads(s) for s in re.findall(r"```json\n(.*?)\n```", doc, re.DOTALL)]
        options, = [s for s in snippets if "runtime" in s and "service" in s]
        meta = validate("metadata", {**META, **options})
        self.assertEqual(meta["schema_version"], 1)
        self.assertEqual(asdict(Limits(**meta["runtime"])), options["runtime"])
        service = Service.load(meta["service"], None)
        self.assertEqual(service.sha256, sha((PROBES / "health.py").read_bytes()))
        self.assertEqual(service.executable, "health")
        schema = parse((ROOT / "contracts/metadata.schema.json").read_bytes())
        for key, item in schema["properties"]["runtime"]["properties"].items():
            row, = [line for line in doc.splitlines() if line.startswith(f"| `{key}` |")]
            self.assertIn(f'{item["minimum"]}–{item["maximum"]}', row)
            self.assertEqual(row.split("|")[3].strip(), str(item["default"]))

    def test_limits_reach_kernel_and_terminal_and_bound_snapshots(self):
        limits = Limits(timeout_seconds=1, memory_mib=96, file_mib=1, snapshot_mib=1)
        box = Sandbox(limits=limits)
        # Read the actual hard and soft limits and hit each boundary in a child.
        code = """
import errno, json, mmap, os, resource
observed = {"memory":resource.getrlimit(resource.RLIMIT_AS),
            "file":resource.getrlimit(resource.RLIMIT_FSIZE)}
try:
    mmap.mmap(-1, 128 << 20)
except OSError as exc:
    observed["memory_error"] = errno.errorcode[exc.errno]
with open("size-check", "wb") as f:
    try:
        os.ftruncate(f.fileno(), (1 << 20) + 1)
    except OSError as exc:
        observed["file_error"] = errno.errorcode[exc.errno]
os.unlink("size-check")
print(json.dumps(observed))
"""
        _, output = box.run({}, [*PYTHON, code])
        observed = json.loads(output)
        self.assertEqual(observed, {"memory": [96*MIB]*2, "file": [MIB]*2,
                                    "memory_error": "ENOMEM", "file_error": "EFBIG"})
        with box.terminal({}) as term:
            self.assertEqual(json.loads(checked(self, term, shlex.join([*PYTHON, code]))), observed)
            start = time.monotonic()
            with self.assertRaisesRegex(Rejected, "deadline"):
                term.command("sleep 4")
            terminal_elapsed = time.monotonic() - start
            self.assertFalse(term.path.exists())
        start = time.monotonic()
        with self.assertRaisesRegex(Rejected, "deadline"):
            box.run({}, ["sleep", "4"])
        elapsed = time.monotonic() - start
        with self.assertRaisesRegex(Rejected, "individual file"):
            box.run({"large": File(bytes(MIB + 1))}, ["true"])
        with self.assertRaisesRegex(Rejected, "snapshot"):
            box.run({"one": File(bytes(MIB)), "two": File(b"b")}, ["true"])
        files, _ = box.run({}, [*PYTHON, 'open("a","wb").truncate(1<<20)'])
        self.assertEqual(len(files["a"].data), MIB)
        with self.assertRaisesRegex(Rejected, "oversized"):
            box.run(files, ["sh", "-c", "echo x > b"])
        with box.terminal(files) as term:
            checked(self, term, "echo x > b")
            with self.assertRaisesRegex(Rejected, "oversized"):
                term.finish()
        record("limits", requested=asdict(limits), observed=observed,
               deadline_seconds={"run": round(elapsed, 3), "command": round(terminal_elapsed, 3)},
               snapshot_boundary_bytes=len(files["a"].data),
               oversized_rejected=["input", "build_output", "terminal_output"])

    def test_snapshot_can_exceed_old_limit_only_when_declared(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            with (path / "sparse").open("wb") as f:
                f.truncate(17 * MIB)
            with self.assertRaises(Rejected):
                Limits().capture(path)
            limits = Limits(file_mib=17, snapshot_mib=17)
            self.assertEqual(len(limits.capture(path)["sparse"].data), 17 * MIB)
