"""Closed snapshots of ordinary files. No links, devices, host metadata or archives."""
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from .contracts import encode, require, scan, sha

MAX_BYTES = 16 << 20
MAX_FILES = 512
EPOCH = 946684800


@dataclass(frozen=True)
class File:
    data: bytes
    executable: bool = False


def safe_path(name):
    require(len(name) <= 240 and len(name.split("/")) <= 16 and
            all(p not in (".", "..") and re.fullmatch(r"[A-Za-z0-9_.+-]+", p)
                for p in name.split("/")), "unsafe relative path")
    return name


def read_file(path, limit=MAX_BYTES):
    """Read once, without following the final link or blocking on a FIFO."""
    require(stat.S_ISREG(path.lstat().st_mode), "expected ordinary file")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit,
                "linked, special or oversized file")
        data = f.read(limit + 1)
        require(len(data) <= limit, "file size limit")
        return File(data, bool(info.st_mode & 0o111))


def directory(path):
    require(stat.S_ISDIR(path.lstat().st_mode), "expected directory without symlinks")
    return path


def snapshot(root):
    files = {}
    remaining = MAX_BYTES
    count = 0

    def walk(folder):
        nonlocal remaining, count
        for item in directory(folder).iterdir():
            count += 1
            require(count <= MAX_FILES, "tree size limit")
            name = safe_path(item.relative_to(root).as_posix())
            if stat.S_ISDIR(item.lstat().st_mode):
                walk(item)
            else:
                files[name] = read_file(item, remaining)
                remaining -= len(files[name].data)
    walk(root)
    return files


def materialize(root, files):
    directory(root)
    require(not any(root.iterdir()), "non-empty destination")
    dirs = {root}
    for name, file in sorted(files.items()):
        path = root / safe_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        dirs.update(path.parents[i] for i in range(len(Path(name).parts)))
        with path.open("xb") as f:
            f.write(file.data)
        path.chmod(0o755 if file.executable else 0o644)
        os.utime(path, (EPOCH, EPOCH))
    for folder in dirs:
        folder.chmod(0o755)
        os.utime(folder, (EPOCH, EPOCH))


def digest(files):
    return sha(encode({k: [sha(v.data), v.executable] for k, v in files.items()}))


def public_scan(files):
    for name, file in files.items():
        scan(name)
        # Inspect printable fragments in binary files as well.
        scan(file.data.decode("utf-8", "replace").replace("\x00", ""))
