"""Reproduce the dev ELF with the pinned sandbox toolchain, never execute it on the host."""
import argparse

from foundry.contracts import ROOT, require, sha
from foundry.files import read_file
from foundry.sandbox import Sandbox

SOURCE = ROOT / "tests/sources/lantern.c"
TARGET = ROOT / "tests/packages/challenge_000003/environment/assets/lantern"
COMPILE = ["gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
           "-D_FORTIFY_SOURCE=2", "-fstack-protector-strong", "-fPIE", "-pie",
           "-Wl,-z,relro,-z,now", "-s", "-o", "lantern", "lantern.c"]


def reproduce(create=False):
    built, _ = Sandbox().run({"lantern.c": read_file(SOURCE)}, COMPILE)
    binary = built["lantern"]
    require(binary.data.startswith(b"\x7fELF") and binary.executable, "expected ELF")
    if create:
        with TARGET.open("xb") as out:
            out.write(binary.data)
        TARGET.chmod(0o755)
    require(binary == read_file(TARGET), "precompiled sample differs from source")
    return sha(binary.data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--create", action="store_true", help="create only if missing")
    print(reproduce(parser.parse_args().create))
