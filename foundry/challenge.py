"""Section 9 bundle reader, deterministic builder and isolated verifier."""
import shlex
from dataclasses import asdict

from .contracts import encode, parse, require, scan, sha, validate
from .files import File, digest, directory, public_scan, read_file, safe_path, snapshot
from .limits import Limits
from .sandbox import Sandbox
from .service import Service

PYTHON = ["/usr/bin/python3", "-ISB"]
DOCKERFILE = ["FROM scratch", "COPY assets/ /case/"]


class Challenge:
    def __init__(self, path):
        self.path = directory(path)
        self.meta = validate("metadata", parse(read_file(path / "metadata.json").data))
        self.instruction = read_file(path / "instruction.md", 65536).data.decode()
        require(self.instruction.strip(), "empty instruction")
        scan(self.instruction)
        directory(path / "trajectories")
        limits = Limits(**self.meta.get("runtime", {}))
        env = limits.capture(path / "environment")
        flag = env.pop("private/flag", None)
        self.service = None
        if "service" in self.meta:
            self.service = Service.load(self.meta["service"], flag)
        else:
            require(flag is None, "private flag without a service")
        require(set(k for k in env if not k.startswith("assets/")) ==
                {"Dockerfile", "setup.sh", "reset.sh"}, "bad environment layout")
        docker = env["Dockerfile"].data.decode().strip().splitlines()
        require(docker == DOCKERFILE, "unsupported offline-v1 Dockerfile")
        self.assets = {k[7:]: v for k, v in env.items() if k.startswith("assets/")}
        directory(path / "environment" / "assets")
        self._env_initial = None
        if self.meta["profile"] == "env-v1":
            env_meta = self.meta["env"]
            injected = {rel: f for rel, f in self.assets.items() if rel.startswith("_env/")}
            require(len(injected) == env_meta["injected_count"], "injected _env file count mismatch")
            # Zero-byte assets (e.g. py.typed markers) are legitimate real files;
            # their digest is pinned by the manifest like any other injected asset.
            manifest = {rel[len("_env/"):]: sha(f.data) for rel, f in injected.items()}
            require(sha(encode(manifest)) == env_meta["manifest_sha256"],
                    "injected _env manifest mismatch")
            self._env_initial = {rel: sha(f.data) for rel, f in injected.items()}
        self.setup = env["setup.sh"]
        self.reset_script = env["reset.sh"]
        gen = snapshot(path / "generator")
        require(set(gen) == {"generate.py", "parameters.json", "validate.py"}, "bad generator")
        require(isinstance(parse(gen["parameters.json"].data), dict), "bad parameters")
        self.generator = {k: v for k, v in gen.items() if k != "validate.py"}
        self.validator = gen["validate.py"]
        solution = snapshot(path / "solution")
        source = solution.pop("solve.py", None)
        require(set(solution) == {"solve.sh", "evidence.json"}, "bad solution")
        validate("evidence", parse(solution["evidence.json"].data))
        self.reference = solution["solve.sh"].data.decode()
        if source:
            # Feed a private Python reference through the same command channel as a player.
            marker = "END_" + sha(source.data)
            self.reference = (f"bash -c {shlex.quote(self.reference)} <<'{marker}'\n"
                              + source.data.decode() + "\n" + marker)
        require(len(self.reference.encode()) <= 65536, "oversized reference")
        tests = snapshot(path / "tests")
        require("verify.py" in tests, "missing verifier")
        self.verifier = tests.pop("verify.py")
        self.cases = {"positive": [], "negative": []}
        for name, file in sorted(tests.items()):
            folder, _, filename = name.partition("/")
            require(folder in self.cases and filename.endswith(".json") and "/" not in filename,
                    "bad verifier test path")
            self.cases[folder].append(validate("verifier-case", parse(file.data)))
        require(all(self.cases.values()), "both positive and negative cases required")
        self.public = {safe_path(k) for k in self.meta["public_files"]}
        self.sandbox = Sandbox(limits=limits)
        self._initial = None

    def _rebuild(self):
        # The offline Dockerfile copies data only. Scripts are never executed on the host.
        run = self.sandbox.run
        files, _ = run(self.assets, ["/bin/bash", "-eu", "/payload/setup.sh"],
                       payload={"setup.sh": self.setup})
        files, _ = run(files, PYTHON + ["/payload/generate.py"], payload=self.generator)
        files, _ = run(files, ["/bin/bash", "-eu", "/payload/reset.sh"],
                       payload={"reset.sh": self.reset_script})
        if self._env_initial is not None:
            final_env = {k: sha(v.data) for k, v in files.items() if k.startswith("_env/")}
            require(final_env == self._env_initial,
                    "generator/reset modified _env/** (injected assets are immutable)")
        require(set(files) == self.public, "unexpected public file set")
        public_scan(files)
        if self.service:
            self.service.check(files)
            if self.service.flag:
                secret = self.service.flag.data.strip()
                require(secret and secret not in self.instruction.encode() and
                        all(secret not in f.data for f in files.values()), "private flag exposed")
        run(files, PYTHON + ["/payload/validate.py"], payload={"validate.py": self.validator},
            readonly=True)
        return files

    def build(self):
        self._initial = None
        initial = self._rebuild()
        require(initial == self._rebuild(), "non-deterministic rebuild")
        self._initial = initial
        report = {"initial_sha256": digest(initial), "runtime_sha256": self.sandbox.runtime_sha256,
                  "independent_builds": 2, "limits": asdict(self.sandbox.limits)}
        if self.service:
            report["service"] = self.service.public()
        return report

    def initial(self):
        require(self._initial is not None, "challenge must be built")
        return self._initial.copy()

    def grade(self, files, submission):
        validate("submission", submission)
        data = encode(submission)
        require(len(data) <= 65536, "submission size limit")
        _, raw = self.sandbox.run(files, PYTHON + ["/payload/verify.py"],
                                  payload={"verify.py": self.verifier}, stdin=data, readonly=True)
        result = validate("verdict", parse(raw, 4096))
        require(result["passed"] == (result["score"] == 1), "inconsistent verdict")
        return result

    def check_verifier(self):
        counts = {}
        for label, cases in self.cases.items():
            counts[label] = 0
            for case in cases:
                files = self.initial()
                files.update({safe_path(k): File(v.encode()) for k, v in case["files"].items()})
                verdict = self.grade(files, case["submission"])
                require(verdict["passed"] == (label == "positive"), f"failed {label} control")
                counts[label] += 1
        return counts
