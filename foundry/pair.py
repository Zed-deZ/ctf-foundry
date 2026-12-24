"""Trusted Linux supervisor run by unshare, never imported by the sandboxed programs.

Both bwrap jobs get fresh user/PID/mount/IPC namespaces. The only shared namespace
is an already isolated loopback network. There are no host listeners or forwards.
"""
import ctypes
import fcntl
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import time
from contextlib import ExitStack


def private_network(owner_pid, previous):
    # PR_SET_PDEATHSIG; cover a parent exit before prctl as well.
    if ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0) or os.getppid() != owner_pid:
        raise RuntimeError("owner disappeared")
    if os.stat("/proc/self/ns/net").st_ino == previous or socket.if_nameindex() != [(1, "lo")]:
        raise RuntimeError("expected a new loopback-only namespace")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
        # SIOCSIFFLAGS / IFF_UP. Runs only after unshare -Urn succeeded.
        fcntl.ioctl(control, 0x8914, struct.pack("16sH22x", b"lo", 1))


def launch(stack, spec, **io):
    args, fd = spec
    if args[:2] != ["/usr/bin/bwrap", "--unshare-all"]:
        raise RuntimeError("invalid child specification")
    # Only inserted in this process, after checking that we left the host network.
    args.insert(2, "--share-net")
    proc = subprocess.Popen(args, pass_fds=(fd,), close_fds=True, **io)
    os.close(fd)
    stack.callback(proc.wait)
    stack.callback(proc.kill)
    return proc


def main(config):
    private_network(config["owner_pid"], config["net"])
    stopping = False

    def terminate(_signal, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, terminate)
    with ExitStack() as stack:
        devnull = subprocess.DEVNULL
        server = launch(stack, config["server"], stdin=devnull, stdout=devnull, stderr=devnull)
        deadline = time.monotonic() + config["timeout"]
        while not stopping and server.poll() is None and time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", config["port"]), timeout=0.05):
                    break
            except OSError:
                time.sleep(0.01)
        else:
            return 1
        player = launch(stack, config["player"])
        while not stopping and server.poll() is None:
            try:
                return player.wait(timeout=0.05)
            except subprocess.TimeoutExpired:
                continue
        return 1


if __name__ == "__main__":
    sys.exit(main(json.loads(sys.argv[1])))
