import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .candidate import inspect
from .contracts import POOLS, SPLITS, Rejected, canonical_uri, encode, parse, require, sha, validate
from .files import File, digest, safe_path


def authorize(candidate, policy):
    validate("policy", policy)
    entry = candidate.entry
    source = entry["source"]
    rule = policy["sources"].get(source["group"])
    require(rule and entry["split"] == rule["split"], "unapproved group or split")
    prefix = rule["prefix"]

    def scope(value):
        sep = "/" if value.startswith("https://") else ":"
        require(value.endswith(sep) and "?" not in value and "#" not in value, "bad source prefix")
        uri = canonical_uri(value)
        return uri + "/" if sep == "/" else uri

    require(source["uri"].startswith(prefix), "source outside approved prefix")
    approved = scope(prefix)
    for other in policy["sources"].values():
        if other["split"] != rule["split"]:
            excluded = scope(other["prefix"])
            require(not approved.startswith(excluded) and not excluded.startswith(approved),
                    "overlapping split policies")
    if entry["pool"] == "environment":
        probe = policy["probes"].get(entry["id"])
        require(probe and probe["input_sha256"] == candidate.fingerprint and
                probe["software"] == entry["software"], "unapproved environment or recipe")
        safe_path(probe["artifact"])
        return probe


def verify_environment(candidate, probe, sandbox):
    # Each boundary closes all processes. A previous stage cannot write a later result.
    entry = candidate.entry
    files = candidate.assets
    artifact = probe["artifact"]

    def execute(phase, inputs, argv, **kwargs):
        try:
            return sandbox.run(inputs, argv, **kwargs)
        except Rejected as exc:
            raise Rejected(f"{phase} failed ({exc})") from exc

    for index, argv in enumerate(entry["recipe"]["build"]):
        files, _ = execute(f"build step {index + 1}", files, argv)
    require(artifact in files and sha(files[artifact].data) == probe["artifact_sha256"],
            "missing or unexpected build artifact")
    built = digest(files)
    files, run = execute("run", files, entry["recipe"]["run"])
    require(run == probe["run_stdout"].encode(), "run output mismatch")
    _, verified = execute("verify", files, probe["verify"], readonly=True)
    require(verified == probe["verify_stdout"].encode(), "independent probe failed")
    return validate("receipt", {
        "schema_version": 1, "entry_id": entry["id"], "status": "verified",
        "input_sha256": candidate.fingerprint, "probe_sha256": sha(encode(probe)),
        "runtime_sha256": sandbox.runtime_sha256, "build_sha256": built,
        "run_sha256": sha(run), "verify_sha256": sha(verified)
    })


SQL = """
CREATE TABLE IF NOT EXISTS entries(
 id TEXT PRIMARY KEY, pool TEXT NOT NULL, split TEXT NOT NULL, entry BLOB NOT NULL,
 receipt BLOB, uses INTEGER NOT NULL DEFAULT 0,
 CHECK ((pool='environment')=(receipt IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS claims(
 kind TEXT NOT NULL, value TEXT NOT NULL, split TEXT NOT NULL, PRIMARY KEY(kind,value)
);
CREATE TABLE IF NOT EXISTS assets(
 id TEXT NOT NULL REFERENCES entries(id), path TEXT NOT NULL, data BLOB NOT NULL,
 PRIMARY KEY(id,path)
);
"""


class Registry:
    def __init__(self, db):
        self.db = Path(db)
        self.db.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(self.db, timeout=30)) as c:
            c.executescript(SQL)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.db, timeout=30)) as c, c:
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("BEGIN IMMEDIATE")
            yield c

    @staticmethod
    def _check(c, candidate):
        entry = candidate.entry
        require(not c.execute("SELECT 1 FROM entries WHERE id=?", (entry["id"],)).fetchone(),
                "duplicate id")
        for kind, value in sorted(candidate.claims):
            existing = c.execute("SELECT split FROM claims WHERE kind=? AND value=?",
                                 (kind, value)).fetchone()
            if existing:
                require(existing[0] == entry["split"], "cross-split collision")
                require(kind in ("group", "asset"), f"duplicate {kind}")

    def ingest(self, path, policy):
        candidate = inspect(path)
        entry = candidate.entry
        probe = authorize(candidate, policy)
        with self.transaction() as c:
            self._check(c, candidate)
        receipt = None
        if probe:
            from .sandbox import Sandbox
            receipt = verify_environment(candidate, probe, Sandbox())
        # Re-check under a write lock after the potentially expensive sandbox run.
        with self.transaction() as c:
            self._check(c, candidate)
            c.execute("INSERT INTO entries(id,pool,split,entry,receipt) VALUES(?,?,?,?,?)",
                      (entry["id"], entry["pool"], entry["split"], encode(entry),
                       encode(receipt) if receipt else None))
            c.executemany("INSERT OR IGNORE INTO claims VALUES(?,?,?)",
                          [(k, v, entry["split"]) for k, v in candidate.claims])
            c.executemany("INSERT INTO assets VALUES(?,?,?)",
                          [(entry["id"], k, v.data) for k, v in candidate.assets.items()])
        return {"id": entry["id"], "split": entry["split"], "receipt": receipt}

    def sample(self, split, config, seed, *, strict_directions=False):
        """Atomic least-used-first scheduling, stable tie-break within a database state."""
        require(split in SPLITS, "unknown split")
        validate("sampling", config)
        tags = set(config["directions"])
        if strict_directions:
            require(tags, "strict sampling requires directions")
        result = {}
        with self.transaction() as c:
            for pool in POOLS:
                matched = []
                fallback = []
                for raw, proof, uses in c.execute(
                    "SELECT entry,receipt,uses FROM entries WHERE split=? AND pool=?",
                    (split, pool)
                ):
                    item = parse(raw)
                    if tags and not tags.intersection(item["directions"]):
                        if strict_directions and pool in ("seed", "exemplar"):
                            fallback.append((uses, sha(encode([seed, item["id"]])), item))
                        continue
                    if pool == "environment":
                        item["verification"] = parse(proof)
                        validate("registered-environment", item)
                        require(item["verification"]["entry_id"] == item["id"], "receipt mismatch")
                    matched.append((uses, sha(encode([seed, item["id"]])), item))
                count = config["counts"][pool]
                if strict_directions and pool in ("seed", "exemplar") and len(matched) < count:
                    chosen = (sorted(matched) +
                              sorted(fallback)[:count - len(matched)])
                else:
                    require(len(matched) >= count, f"insufficient {pool} entries in split")
                    chosen = sorted(matched)[:count]
                result[pool] = [v for _, _, v in chosen]
                c.executemany("UPDATE entries SET uses=uses+1 WHERE id=?",
                              [(item["id"],) for item in result[pool]])
        return {"split": split, "pools": result}

    def assets(self, split, entry_id):
        require(split in SPLITS, "unknown split")
        with self.transaction() as c:
            row = c.execute("SELECT entry FROM entries WHERE id=? AND split=? AND receipt IS NOT NULL",
                            (entry_id, split)).fetchone()
            require(row, "no verified environment in split")
            files = {k: File(data) for k, data in
                     c.execute("SELECT path,data FROM assets WHERE id=?", (entry_id,))}
            require({a["path"]: a["sha256"] for a in parse(row[0])["assets"]} ==
                    {k: sha(v.data) for k, v in files.items()}, "stored assets corrupted")
            return files
