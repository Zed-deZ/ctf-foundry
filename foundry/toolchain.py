"""Build the offline tool image from an explicit allowlist of OS files and wheel members."""
import re
import shutil
from pathlib import Path
from zipfile import ZipFile

from .contracts import ROOT, require, sha

WHEELS = ROOT / "config/tool-wheels.lock"
BINUTILS = "ar as ld nm objcopy objdump ranlib readelf size strings strip addr2line".split()
TOOLS = ("gcc", "gdb", "strace", *BINUTILS)
GCC_PROGRAMS = ("cc1", "collect2", "lto-wrapper", "liblto_plugin.so")
# Only the library modules needed for local data formatting and buffered I/O.
PWNLIB = {
    "__init__", "args", "atexit", "commandline/__init__", "config", "context/__init__",
    "device", "exception", "log", "py2compat", "timeout", "version",
    "util/__init__", "util/iters", "util/lists", "util/packing", "util/misc",
    "util/fiddling", "util/cyclic", "tubes/buffer", "tubes/tube", "tubes/sock", "tubes/remote"
}


def _include(member):
    if member.startswith("pwnlib/") and member.endswith(".py"):
        name = member[len("pwnlib/"):-3]
        return name in PWNLIB or name.startswith("term/")
    if member.startswith(("capstone/", "elftools/")):
        return member.endswith(".py") or member == "capstone/lib/libcapstone.so"
    if ".dist-info/" in member:
        return member.rsplit("/", 1)[1] in {"METADATA", "LICENSE", "LICENSE.txt", "COPYING"}
    return member in {"six.py", "socks.py"}


def install_wheels(root, cache):
    packages = root / "usr/lib/python3/dist-packages"
    for line in WHEELS.read_text().splitlines():
        spec, checksum = line.split(" --hash=sha256:")
        name, version = spec.split("==")
        matches = list(cache.glob(f"{name}-{version}-*.whl"))
        require(len(matches) == 1 and sha(matches[0].read_bytes()) == checksum,
                f"missing or untrusted wheel {name}, run make tools")
        with ZipFile(matches[0]) as wheel:
            for member in wheel.namelist():
                if not _include(member):
                    continue
                require(".." not in Path(member).parts and not member.startswith("/"), "wheel path")
                dest = packages / member
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("xb") as out:
                    out.write(wheel.read(member))
    # The upstream tubes initializer eagerly imports unavailable backends.
    (packages / "pwnlib/tubes/__init__.py").write_text('"""Restricted local tube modules."""\n')


def _copy(root, path):
    dest = root / path.relative_to("/")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, dest)


def _python_sources(src, root):
    for f in src.rglob("*.py"):
        if f.is_file() and not f.is_symlink() and "test" not in f.parts and f.name != "sitecustomize.py":
            _copy(root, f)


def install_native(root, system):
    """Only ldd these trusted OS executables. No paths come from a package."""
    gcc = Path("/usr/bin/gcc")
    gcc_dir = Path(system(str(gcc), "-print-libgcc-file-name")).parent
    require(re.fullmatch("/usr/lib/gcc/x86_64-linux-gnu/[0-9]+", str(gcc_dir)), "unsupported GCC path")
    programs = [Path("/usr/bin", tool) for tool in TOOLS]
    programs += [gcc_dir / name for name in GCC_PROGRAMS]

    for name in ("crtbegin.o", "crtbeginS.o", "crtend.o", "crtendS.o",
                 "libgcc.a", "libgcc_s.so", "libgcc_eh.a"):
        _copy(root, gcc_dir / name)
    for file in (gcc_dir / "include").rglob("*.h"):
        _copy(root, file)
    for path in system("/usr/bin/dpkg-query", "-L", "libc6-dev", "linux-libc-dev").splitlines():
        if path.startswith("/usr/include/") and path.endswith(".h"):
            _copy(root, Path(path))
    for name in ("crt1.o", "Scrt1.o", "crti.o", "crtn.o", "libc.so", "libc_nonshared.a",
                 "libm.so", "libdl.a", "libpthread.a", "librt.a"):
        _copy(root, Path("/usr/lib/x86_64-linux-gnu", name))
    _copy(root, Path("/lib/x86_64-linux-gnu/libmvec.so.1"))
    # GDB has its own embedded Python ABI, independent of the CLI interpreter.
    info = system("/usr/bin/ldd", "/usr/bin/gdb")
    version = re.search(r"libpython(3\.\d+)\.so", info)
    if version:
        std = Path("/usr/lib/python" + version.group(1))
        _python_sources(std, root)
        programs += sorted((std / "lib-dynload").glob("*.so"))
        _python_sources(Path("/usr/share/gdb/python"), root)
    return programs
