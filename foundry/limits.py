"""Per-package limits. Collector-side input limits stay independent."""
import stat
from dataclasses import asdict, dataclass

from .contracts import require
from .files import MAX_FILES, directory, read_file, safe_path

MIB = 1 << 20


@dataclass(frozen=True)
class Limits:
    timeout_seconds: float = 10
    memory_mib: int = 256
    file_mib: int = 16
    snapshot_mib: int = 16

    def __post_init__(self):
        # JSON Schema accepts 1.0 as an integer. Keep prlimit values integral.
        for name, value in asdict(self).items():
            if name.endswith("_mib"):
                require(type(value) is int, "limits must use integer MiB")
        require(type(self.timeout_seconds) in (int, float), "numeric timeout required")
        require(0.1 <= self.timeout_seconds <= 120 and 32 <= self.memory_mib <= 2048 and
                1 <= self.file_mib <= 128 and 1 <= self.snapshot_mib <= 256, "limits out of range")

    def arguments(self):
        memory, size = self.memory_mib * MIB, self.file_mib * MIB
        return ["/usr/bin/prlimit", "--core=0:0", f"--as={memory}:{memory}",
                "--cpu=30:31", "--nproc=64:64", "--nofile=128:128",
                f"--fsize={size}:{size}", "--"]

    def check(self, files):
        sizes = [len(f.data) for f in files.values()]
        require(max(sizes, default=0) <= self.file_mib * MIB, "individual file limit")
        require(sum(sizes) <= self.snapshot_mib * MIB, "snapshot limit")

    def capture(self, root):
        """Read stopped /case; bound both individual files and aggregate bytes before allocation."""
        remaining = self.snapshot_mib * MIB
        files = {}
        pending = [root]
        count = 0
        while pending:
            for path in directory(pending.pop()).iterdir():
                count += 1
                require(count <= MAX_FILES, "tree size limit")
                name = safe_path(path.relative_to(root).as_posix())
                if stat.S_ISDIR(path.lstat().st_mode):
                    pending.append(path)
                else:
                    files[name] = read_file(path, min(remaining, self.file_mib * MIB))
                    remaining -= len(files[name].data)
        return files
