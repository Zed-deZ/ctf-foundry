"""One terminal and host-only append-only event stream per attempt."""
import time
import uuid
from dataclasses import asdict
from string import Template

from .contracts import ROOT, encode, parse, require, validate
from .files import digest, directory


def render(template, **values):
    return Template(template.read_text()).substitute(**values)


class Attempt:
    def __init__(self, challenge, actor="solver", prompt=None):
        self.challenge = challenge
        self.files = challenge.initial()
        self.terminal = None
        self.submitted = False
        self.seq = 0
        self.start = time.monotonic_ns()
        self.actor = actor
        self.prompt = render(prompt or ROOT / "prompts/solver.txt", instruction=challenge.instruction)
        self.name = "attempt_" + uuid.uuid4().hex
        self.path = directory(challenge.path / "trajectories") / self.name
        self.path.mkdir(mode=0o700)
        self.log = (self.path / "events.jsonl").open("xb")
        self.log_file = self.path / "events.jsonl"
        try:
            self.record("build", initial_sha256=digest(self.files),
                        runtime_sha256=challenge.sandbox.runtime_sha256,
                        limits=asdict(challenge.sandbox.limits))
            self.reset()
        except BaseException:
            self.close()
            raise

    def record(self, event, **data):
        meta = self.challenge.meta
        row = validate("trajectory", {
            "schema_version": 1, "attempt": self.name, "challenge": meta["id"],
            "actor": self.actor, "split": meta["split"], "seq": self.seq,
            "elapsed_ns": time.monotonic_ns() - self.start, "event": event, "data": data
        })
        self.log.write(encode(row) + b"\n")
        self.log.flush()
        self.seq += 1

    def reset(self):
        require(not self.submitted and not self.log.closed, "attempt closed")
        if self.terminal:
            self.terminal.close()
        service = self.challenge.service
        sandbox = self.challenge.sandbox
        self.terminal = sandbox.terminal(self.files, service=service)
        # No agent command has run yet. Check the actual restored files.
        restored = digest(sandbox.limits.capture(self.terminal.path))
        require(restored == digest(self.files), "reset mismatch")
        ready = {"ready_service": service.public()} if service else {}
        self.record("reset", initial_sha256=restored, **ready)
        self.record("start", prompt=self.prompt)
        return restored

    def command(self, command):
        require(not self.submitted and self.terminal, "no active terminal")
        try:
            result = self.terminal.command(command)
        except Exception:
            self.record("error", phase="command", command=command)
            raise
        self.record("command", command=command, **result)
        return result

    def submit(self, submission):
        require(not self.submitted and self.terminal, "no active terminal")
        self.submitted = True
        self.record("submission", submission=submission)
        try:
            state = self.terminal.finish()
            self.terminal = None
            verdict = self.challenge.grade(state, submission)
        except Exception:
            self.record("error", phase="grade")
            raise
        self.record("verdict", state_sha256=digest(state), verdict=verdict)
        return verdict

    def close(self):
        if self.terminal:
            self.terminal.close()
            self.terminal = None
        if not self.log.closed:
            self.record("destroy")
            self.log.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def acceptance(challenge):
    report = challenge.build()
    report["controls"] = challenge.check_verifier()
    with Attempt(challenge, "reference") as attempt:
        require(attempt.command("printf dirty > .reset-test; cd /tmp; export DIRTY=1")["exit"] == 0,
                "failed to perturb state")
        report["reset_sha256"] = attempt.reset()
        clean = attempt.command('test "$PWD" = /case && test -z "${DIRTY-}" && test ! -e .reset-test')
        require(clean["exit"] == 0, "dirty reset")
        run = attempt.command("(\n" + challenge.reference + "\n)")
        require(run["exit"] == 0, "reference command failed")
        report["verdict"] = attempt.submit(parse(run["output"].encode(), 65536))
        require(report["verdict"]["passed"], "reference rejected")
        report["trace"] = str(attempt.log_file)
    return report
