"""Prepare an offline, content-pinned, read-only userspace."""
import fcntl
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .contracts import ROOT, encode, parse, require, sha
from .toolchain import TOOLS, WHEELS, install_native, install_wheels

RUNTIME = ROOT / ".runtime"
LOCK = ROOT / "config/runtime.lock.json"
BINS = ("bash", "python3", "prlimit")
APPLETS = """
awk base64 basename cat chmod cmp cp cut date diff dirname du echo env expr false
find grep head id ln ls mkdir mv od printf pwd readlink rm rmdir sed seq sh
sha256sum sleep sort stat tail tar tee test touch tr true uname uniq wc which xargs
""".split()
SYSTEM = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}


def system(*args):
    return subprocess.check_output(args, env=SYSTEM, text=True).strip()


def tree_hash(root):
    rows = []
    require(root.is_dir() and not root.is_symlink(), "bad runtime root")
    for f in sorted(root.rglob("*")):
        name = f.relative_to(root).as_posix()
        if f.is_symlink():
            rows.append([name, "link", os.readlink(f)])
        elif f.is_file():
            rows.append([name, f.stat().st_mode, sha(f.read_bytes())])
        else:
            require(f.is_dir(), "special object in runtime")
            rows.append([name, "dir", f.stat().st_mode])
    return sha(encode(rows))


def build(root):
    for name in ("case", "payload", "tmp", "dev", "usr/bin", "usr/lib", "etc"):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / "bin").symlink_to("usr/bin")
    std = Path(system("/usr/bin/python3", "-ISc", "import sysconfig;print(sysconfig.get_path('stdlib'))"))
    require(std.parent == Path("/usr/lib"), "requires /usr/bin/python3 with system stdlib")
    shutil.copytree(std, root / "usr/lib" / std.name, symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__", "sitecustomize.py", "test",
                                                  "dist-packages", "site-packages", "config-*",
                                                  "*.a", "ensurepip", "idlelib", "tkinter"))
    for f in (root / "usr/lib").rglob("*"):
        if f.is_symlink():
            f.unlink()
    install_wheels(root, RUNTIME / "wheels")
    paths = [Path("/usr/bin") / b for b in BINS] + install_native(root, system)
    deps = set()
    for binary in paths + sorted((std / "lib-dynload").glob("*.so")):
        info = system("/usr/bin/ldd", str(binary))
        require("not found" not in info, "missing OS runtime library")
        deps.update(re.findall(r"\s(/[^\s]+)\s+\(", info))
    executables = set()
    for path in paths + [Path(p) for p in sorted(deps)] + [Path("/usr/bin/busybox")]:
        dest = root / path.relative_to("/")
        dest.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(path, dest)
        executables.add(dest)
    supported = system("/usr/bin/busybox", "--list").splitlines()
    for name in APPLETS:
        if name in supported:
            (root / "usr/bin" / name).symlink_to("busybox")
    (root / "etc/passwd").write_text("player:x:1000:1000::/case:/bin/bash\n")
    (root / "etc/group").write_text("player:x:1000:\n")
    (root / "etc/hosts").write_text("127.0.0.1 localhost isolated\n")
    (root / "etc/nsswitch.conf").write_text("hosts: files\n")
    for item in root.rglob("*"):
        if not item.is_symlink():
            item.chmod(0o755 if item.is_dir() or item in executables else 0o644)


def manifest(root):
    return {"runtime_sha256": tree_hash(root), "wheels_lock_sha256": sha(WHEELS.read_bytes()),
            "tools": {name: sha((root / "usr/bin" / name).read_bytes()) for name in TOOLS}}


def prepare():
    expected = parse(LOCK.read_bytes())
    key = expected["runtime_sha256"]
    require(re.fullmatch("[a-f0-9]{64}", key), "invalid runtime pin")
    RUNTIME.mkdir(mode=0o700, exist_ok=True)
    root = RUNTIME / key
    with (RUNTIME / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not root.exists():
            with tempfile.TemporaryDirectory(dir=RUNTIME) as tmp:
                image = Path(tmp) / "root"
                build(image)
                require(manifest(image) == expected, "runtime build differs from reviewed lock")
                image.rename(root)
        else:
            require(manifest(root) == expected, "runtime integrity mismatch")
    return root, key
