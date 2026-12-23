"""Operator CLI. Players receive only the solver protocol, never operator filesystem access."""
import argparse
import os
import sqlite3
import sys
from pathlib import Path

from .challenge import Challenge
from .contracts import ROOT, SPLITS, Rejected, encode, parse, require
from .files import materialize, read_file
from .candidate import inspect
from .registry import Registry
from .runtime import prepare
from .session import Attempt, acceptance, render


def emit(data):
    sys.stdout.buffer.write(encode(data) + b"\n")
    sys.stdout.buffer.flush()


def load(path):
    return parse(read_file(path, 1 << 20).data)


def play(challenge, prompt):
    challenge.build()
    challenge.check_verifier()
    with Attempt(challenge, prompt=prompt) as attempt:
        emit({"prompt": attempt.prompt})
        while True:
            data = sys.stdin.buffer.readline(65537)
            if not data:
                return
            event = parse(data, 65536)
            require(isinstance(event, dict) and len(event) == 1, "one operation per line")
            if "command" in event:
                emit(attempt.command(event["command"]))
            elif event.get("reset") is True:
                emit({"reset": attempt.reset()})
            elif "submit" in event:
                result = attempt.submit(event["submit"])
                emit({"passed": result["passed"], "score": result["score"]})
                return
            else:
                raise Rejected("unknown operation")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="python -m foundry")
    parser.add_argument("--db", type=Path, default=ROOT / ".state/registry.sqlite")
    commands = parser.add_subparsers(required=True, dest="action")
    commands.add_parser("prepare")
    for name in ("check", "ingest"):
        cmd = commands.add_parser(name)
        cmd.add_argument("entry", type=Path)
        if name == "ingest":
            cmd.add_argument("--policy", type=Path, default=ROOT / "config/policy.json")
    sample = commands.add_parser("sample")
    sample.add_argument("--config", type=Path, default=ROOT / "config/sampling.json")
    sample.add_argument("--seed", default="0")
    sample.add_argument("--prompt", type=Path)
    assets = commands.add_parser("assets")
    assets.add_argument("entry_id")
    assets.add_argument("destination", type=Path)
    for cmd in (assets, sample):
        cmd.add_argument("--split", required=True, choices=SPLITS)
    for name in ("verify", "play"):
        cmd = commands.add_parser(name)
        cmd.add_argument("package", type=Path)
        if name == "play":
            cmd.add_argument("--prompt", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        emit({"runtime_sha256": prepare()[1]})
    elif args.action == "check":
        candidate = inspect(args.entry)
        emit({"id": candidate.entry["id"], "input_sha256": candidate.fingerprint,
              "status": "checked_only"})
    elif args.action == "ingest":
        emit(Registry(args.db).ingest(args.entry, load(args.policy)))
    elif args.action == "sample":
        sample = Registry(args.db).sample(args.split, load(args.config), args.seed)
        prompt = render(args.prompt or ROOT / "prompts/generator.txt", context=encode(sample).decode())
        emit({"context": sample, "prompt": prompt})
    elif args.action == "assets":
        files = Registry(args.db).assets(args.split, args.entry_id)
        args.destination.mkdir(mode=0o700)
        materialize(args.destination, files)
        emit({"files": len(files)})
    elif args.action == "verify":
        emit(acceptance(Challenge(args.package)))
    elif args.action == "play":
        play(Challenge(args.package), args.prompt)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError, sqlite3.Error, KeyError) as exc:
        # Do not surface untrusted script output or private paths over player pipes.
        error = str(exc) if isinstance(exc, Rejected) and "play" not in sys.argv else "invalid input or execution failed"
        print(encode({"error": error}).decode(), file=sys.stderr)
        sys.exit(2)
