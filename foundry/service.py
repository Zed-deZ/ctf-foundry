"""Declarative, private service image built from a pinned, public executable."""
import os
from dataclasses import dataclass, field
from typing import Optional

from .contracts import require, sha
from .files import File, materialize, safe_path


@dataclass(frozen=True)
class Service:
    executable: str
    sha256: str
    port: int
    flag: Optional[File] = field(repr=False)

    @classmethod
    def load(cls, spec, flag):
        require(spec["private_flag"] == (flag is not None), "missing or undeclared private flag")
        if flag is not None:
            require(0 < len(flag.data) <= 4096, "invalid private flag size")
        require(type(spec["port"]) is int, "integer port required")
        return cls(safe_path(spec["executable"]), spec["sha256"], spec["port"], flag)

    def check(self, files):
        binary = files.get(self.executable)
        require(binary and binary.executable and sha(binary.data) == self.sha256,
                "service executable missing or hash mismatch")

    def stage(self, folder, files):
        self.check(files)
        # Never bind the player's writable files into the service, even before its first command.
        folder.mkdir(mode=0o700)
        materialize(folder, files)
        if self.flag:
            path = folder.parent / "flag"
            # Create once, with no writable or group-readable interval and no link following.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
            with os.fdopen(fd, "wb") as out:
                os.fchmod(out.fileno(), 0o400)
                out.write(self.flag.data)

    def public(self):
        return {"host": "localhost", "port": self.port, "executable": self.executable,
                "sha256": self.sha256}
