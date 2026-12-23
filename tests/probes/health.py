#!/usr/bin/python3 -ISB
"""Local health probe for supervisor tests. Does not export file contents."""
import errno
import json
import os
from pathlib import Path
import resource
import socket
import stat
import sys


def write_check(path):
    try:
        with path.open("r+b"):
            return "writable"
    except OSError as exc:
        return errno.errorcode[exc.errno]


def serve():
    if Path("/proc").exists():
        raise SystemExit("only run as a sandbox test service")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", int(sys.argv[1])))
        listener.listen()
        count = 0
        while True:
            with listener.accept()[0] as conn:
                conn.settimeout(2)
                data = conn.recv(1)
                if not data:  # supervisor readiness check
                    continue
                if data == b"X":
                    sys.exit(0)
                count += 1
                path = Path("/flag")
                with socket.socket() as outside:
                    outside.settimeout(0.5)
                    route = outside.connect_ex(("192.0.2.1", 80))
                result = {
                    "count": count,
                    "tag": Path("probe-tag").read_text(),
                    "mode": oct(stat.S_IMODE(path.stat().st_mode)) if path.exists() else None,
                    "read_bytes": len(path.read_bytes()) if path.exists() else 0,
                    "mount_read_only": bool(os.statvfs(path).f_flag & os.ST_RDONLY) if path.exists() else None,
                    "write_check": write_check(path),
                    "case_write_check": write_check(Path("probe-tag")),
                    "player_tmp": Path("/tmp/player-only").exists(),
                    "proc": Path("/proc").exists(),
                    "outside": errno.errorcode.get(route, "unexpected"),
                    "memory": resource.getrlimit(resource.RLIMIT_AS),
                    "file": resource.getrlimit(resource.RLIMIT_FSIZE),
                    "uid": os.getuid()
                }
                conn.sendall(json.dumps(result).encode() + b"\n")


if __name__ == "__main__":
    serve()
