"""Private temporary storage for detached jobs, independent of editor sessions."""
import os
import stat
import tempfile


def configure_workspace_temp(root):
    state = root / ".state"
    tmp = state / "tmp"
    for directory in (state, tmp):
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise PermissionError(f"Expected an owned directory at {directory}")
    if tmp.stat().st_mode & 0o077:
        tmp.chmod(0o700)
    path = str(tmp.absolute())
    for name in ("TMPDIR", "TEMP", "TMP"):
        os.environ[name] = path
    # tempfile may already have cached a session directory during imports.
    tempfile.tempdir = path
    return tmp
