"""Portable collector-side preflight. Does not run a recipe or grant admission."""
import argparse
import sys
from pathlib import Path

from foundry.candidate import inspect
from foundry.contracts import Rejected, encode


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("entries", nargs="+", type=Path)
    failed = False
    for path in parser.parse_args().entries:
        try:
            result = inspect(path)
            row = {"id": result.entry["id"], "input_sha256": result.fingerprint,
                   "status": "checked_only"}
        except (ValueError, OSError, RecursionError) as e:
            row = {"path": str(path), "error": str(e) if isinstance(e, Rejected) else "invalid input"}
            failed = True
        sys.stdout.buffer.write(encode(row) + b"\n")
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
