"""Rootless offline Linux sandbox. No fallback that executes a command on the host."""
import os
import re
import secrets
import selectors
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

from .contracts import Rejected, encode, require
from .files import materialize
from .limits import Limits
from .filter import policy_fd
from .runtime import prepare

OUTPUT_LIMIT = 256 * 1024
ENV = {"PATH": "/usr/bin:/bin", "HOME": "/case", "LANG": "C", "TZ": "UTC",
       "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0",
       "SOURCE_DATE_EPOCH": "946684800", "PWNLIB_NOTERM": "1"}


def exchange(proc, data, timeout, end=None):
    """Bounded duplex pipes. A persistent shell uses a fresh delimiter per command."""
    deadline = time.monotonic() + timeout
    output = bytearray()
    errors = bytearray()
    pending = memoryview(data)
    with selectors.DefaultSelector() as sel:
        if data:
            sel.register(proc.stdin, selectors.EVENT_WRITE)
        elif end is None:
            proc.stdin.close()
        sel.register(proc.stdout, selectors.EVENT_READ)
        if proc.stderr:
            sel.register(proc.stderr, selectors.EVENT_READ)
        while sel.get_map():
            left = deadline - time.monotonic()
            require(left > 0, "sandbox deadline exceeded")
            for key, _ in sel.select(left):
                stream = key.fileobj
                if stream is proc.stdin:
                    try:
                        pending = pending[os.write(stream.fileno(), pending[:4096]):]
                    except BrokenPipeError:
                        pending = b""
                    if not pending:
                        sel.unregister(stream)
                        if end is None:
                            stream.close()
                    continue
                block = os.read(stream.fileno(), 16384)
                if not block:
                    sel.unregister(stream)
                    continue
                buf = output if stream is proc.stdout else errors
                buf.extend(block)
                require(len(buf) <= OUTPUT_LIMIT, "sandbox output limit")
                if end and end in output:
                    return bytes(output), b""
    require(end is None, "terminal closed")
    try:
        proc.wait(timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        raise Rejected("sandbox deadline exceeded") from None
    return bytes(output), bytes(errors)


class Sandbox:
    def __init__(self, timeout=10, *, limits=None):
        self.limits = limits or Limits(timeout_seconds=timeout)
        self.timeout = self.limits.timeout_seconds
        self.root, self.runtime_sha256 = prepare()

    def _args(self, fd, case, argv, payload=None, readonly=False, service=None):
        args = [
            "/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--unshare-cgroup",
            "--uid", "1000", "--gid", "1000", "--new-session", "--die-with-parent",
            "--cap-drop", "ALL", "--hostname", "isolated",
        ]
        if service is None:
            args += ["--ro-bind", str(self.root), "/"]
        else:
            # Fresh tmpfs root. Only the service can have a /flag mount.
            for name in ("usr", "lib", "lib64", "etc"):
                args += ["--ro-bind", str(self.root / name), "/" + name]
            args += ["--symlink", "usr/bin", "/bin"]
            if service.flag:
                args += ["--ro-bind", str(case.parent / "flag"), "/flag"]
        args += ["--dev", "/dev", "--tmpfs", "/tmp",
                 "--ro-bind" if readonly else "--bind", str(case), "/case"]
        if payload:
            args += ["--ro-bind", str(payload), "/payload"]
        if service is not None:
            args += ["--remount-ro", "/"]
        return args + ["--chdir", "/case", "--seccomp", str(fd), "--",
                       *self.limits.arguments(), *argv]

    @staticmethod
    def _spawn(args, fds, terminal):
        return subprocess.Popen(args, env=ENV, close_fds=True, pass_fds=fds,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT if terminal else subprocess.PIPE)

    def start(self, case, argv, payload=None, readonly=False, terminal=False, service=None):
        with policy_fd(debug=terminal) as fd:
            args = self._args(fd, case, argv, payload, readonly)
            if not service:
                return self._spawn(args, (fd,), terminal)
            require(terminal and payload is None, "service requires an isolated player")
            with policy_fd() as server_fd:
                server = self._args(server_fd, case.parent / "server",
                                    ["/case/" + service.executable, str(service.port)],
                                    readonly=True, service=service)
                config = {"server": [server, server_fd], "player": [args, fd],
                          "net": os.stat("/proc/self/ns/net").st_ino, "owner_pid": os.getpid(),
                          "port": service.port, "timeout": self.timeout}
                pair = ["/usr/bin/unshare", "-Urn", "--", "/usr/bin/python3", "-ISB",
                        str(Path(__file__).with_name("pair.py")), encode(config).decode()]
                return self._spawn(pair, (fd, server_fd), True)

    def run(self, files, argv, *, payload=None, stdin=b"", readonly=False):
        self.limits.check(files)
        with tempfile.TemporaryDirectory() as tmp:
            case = Path(tmp, "case")
            case.mkdir()
            materialize(case, files)
            other = None
            if payload:
                other = Path(tmp, "payload")
                other.mkdir()
                materialize(other, payload)
            with self.start(case, argv, other, readonly) as proc:
                try:
                    out, _ = exchange(proc, stdin, self.timeout)
                    require(proc.returncode == 0, f"sandbox exit {proc.returncode}")
                finally:
                    stop(proc)
            return self.limits.capture(case), out

    def terminal(self, files, *, service=None):
        self.limits.check(files)
        return Terminal(self, files, service)


def stop(proc, *, paired=False):
    if paired and proc.poll() is None:
        # Let the supervisor reap both bwrap children before discarding its staged files.
        proc.terminate()
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
    if proc.poll() is None:
        proc.kill()
    proc.wait()
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream:
            stream.close()


class Terminal:
    """A live bash session. Only inspect /case after the PID namespace is gone."""
    def __init__(self, sandbox, files, service):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name, "case")
        self.path.mkdir()
        self.limits = sandbox.limits
        self.timeout = sandbox.timeout
        self.proc = None
        self.paired = service is not None
        try:
            materialize(self.path, files)
            if service:
                service.stage(self.path.parent / "server", files)
            self.proc = sandbox.start(self.path, ["/bin/bash", "--noprofile", "--norc", "-s"],
                                      terminal=True, service=service)
            require(self.command("umask 022")["exit"] == 0, "terminal startup failed")
        except BaseException:
            self.close()
            raise

    def command(self, text):
        require(self.proc and isinstance(text, str) and "\0" not in text and
                len(text.encode()) <= 65536, "invalid command or closed terminal")
        nonce = "m" + secrets.token_hex(16)
        marker = f"\0{nonce}\0".encode()
        data = ("builtin eval " + shlex.quote(text) + " </dev/null\n" +
                "builtin printf '\\0%d\\0" + nonce + "\\0' \"$?\"\n").encode()
        try:
            out, _ = exchange(self.proc, data, self.timeout, marker)
            block, _, _ = out.partition(marker)
            output, sep, code = block.rpartition(b"\0")
            require(sep and re.fullmatch(rb"[0-9]{1,3}", code), "bad terminal frame")
            return {"exit": int(code), "output": output.decode("utf-8", "replace")}
        except BaseException:
            self.close()
            raise

    def finish(self):
        require(self.proc, "terminal already closed")
        try:
            # Normal exit lets bwrap reap and kill all remaining background tasks.
            self.proc.stdin.close()
            try:
                self.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                raise Rejected("unclean terminal exit") from None
            require(self.proc.returncode == 0, "terminal failed to close")
            return self.limits.capture(self.path)
        finally:
            self.close()

    def close(self):
        if self.proc:
            stop(self.proc, paired=self.paired)
            self.proc = None
        self.tmp.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
