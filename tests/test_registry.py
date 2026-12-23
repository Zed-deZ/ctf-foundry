import copy
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from foundry.contracts import ROOT, Rejected, encode, parse, sha, validate, validator
from foundry.candidate import inspect
from foundry.registry import Registry

FIX = ROOT / "tests/fixtures"
CONFIG = parse((ROOT / "config/sampling.json").read_bytes())


class Ingestion(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        shutil.copytree(FIX, self.root / "input")
        self.policy = parse((FIX / "policy.json").read_bytes())
        self.reg = Registry(self.root / "registry.sqlite")

    def path(self, name):
        return self.root / "input" / name / "entry.json"

    def entry(self, name):
        return parse(self.path(name).read_bytes())

    def update(self, name, value):
        self.path(name).write_bytes(encode(value))

    def ingest(self, name):
        return self.reg.ingest(self.path(name), self.policy)

    def total(self):
        with self.reg.transaction() as c:
            return c.execute("SELECT count(*) FROM entries").fetchone()[0]

    def test_all_schemas_compile(self):
        for f in (ROOT / "contracts").glob("*.schema.json"):
            self.assertIsNotNone(validator(f.name.split(".")[0]))

    def test_strict_json_and_unknown_keys(self):
        for bad in (b'{"x":2,"x":3}', b'{"a":NaN}', b'1e999', b'Infinity', b'[]\n{}'):
            with self.assertRaises(Rejected):
                parse(bad)
        example = self.entry("exemplar")
        for extra in ("solution", "answer", "private", "notes"):
            self.update("exemplar", {**example, extra: "value"})
            with self.assertRaisesRegex(Rejected, "schema"):
                self.ingest("exemplar")
        self.assertEqual(self.total(), 0)

    def test_leaks_in_every_pool(self):
        for s in ("CTF{test}", "ＦＬＡＧ｛test｝", "fl\u200bag{test}", "f l a g {test}",
                  "flag%7btest%7d", "Ｗrite-up", "题解如下", "解题思路", "answer: 11",
                  "## Solution", "ZmxhZ3t0ZXN0fQ==", "见 /solution/solve.sh"):
            with self.subTest(s=s):
                obj = self.entry("exemplar")
                obj["statement"] = s
                self.update("exemplar", obj)
                with self.assertRaisesRegex(Rejected, "leak"):
                    self.ingest("exemplar")
        seed = self.entry("seed")
        seed["fields"]["relations"] = ["参考答案为 12"]
        self.update("seed", seed)
        with self.assertRaisesRegex(Rejected, "leak"):
            self.ingest("seed")
        env = self.entry("environment")
        env["recipe"]["build"][0].append("flag{foo}")
        self.update("environment", env)
        with self.assertRaisesRegex(Rejected, "leak"):
            self.ingest("environment")
        self.assertEqual(self.total(), 0)

    def test_pinned_assets_and_forged_status(self):
        env = self.entry("environment")
        for version in ("latest", "v1.x", "1.2-SNAPSHOT", "*", "^1.0", "main"):
            changed = copy.deepcopy(env)
            changed["software"]["version"] = version
            self.update("environment", changed)
            with self.assertRaises(Rejected):
                self.ingest("environment")
        self.update("environment", {**env, "verification": {"status": "verified"}})
        with self.assertRaisesRegex(Rejected, "schema"):
            self.ingest("environment")
        self.update("environment", env)
        asset = self.path("environment").parent / "assets/meter.py"
        asset.write_bytes(b"changed")
        with self.assertRaisesRegex(Rejected, "manifest"):
            self.ingest("environment")
        asset.unlink()
        asset.symlink_to(self.path("seed"))
        with self.assertRaises(Rejected):
            self.ingest("environment")
        self.assertEqual(self.total(), 0)

    def test_unapproved_condition_fails_closed(self):
        self.policy["probes"].clear()
        with self.assertRaisesRegex(Rejected, "unapproved"):
            self.ingest("environment")
        self.policy["sources"].clear()
        with self.assertRaisesRegex(Rejected, "unapproved"):
            self.ingest("seed")

    def test_each_sandbox_stage_can_veto(self):
        path = self.path("environment")
        initial = self.entry("environment")
        for stage in ("build", "run", "verify", "artifact_sha256", "run_stdout", "verify_stdout"):
            with self.subTest(stage=stage):
                self.policy = parse((FIX / "policy.json").read_bytes())
                probe = self.policy["probes"]["dev-meter"]
                current = copy.deepcopy(initial)
                if stage in ("build", "run"):
                    current["recipe"][stage] = [["false"]] if stage == "build" else ["false"]
                elif stage == "verify":
                    probe["verify"] = ["false"]
                else:
                    probe[stage] = "0" * 64
                self.update("environment", current)
                probe["input_sha256"] = inspect(path).fingerprint
                with self.assertRaises(Rejected):
                    self.ingest("environment")
                self.assertEqual(self.total(), 0)

    def test_duplicate_ids_canonical_source_and_content(self):
        self.ingest("exemplar")
        with self.assertRaisesRegex(Rejected, "duplicate id"):
            self.ingest("exemplar")
        ex = self.entry("exemplar")
        ex["id"] = "new"
        self.update("exemplar", ex)
        with self.assertRaisesRegex(Rejected, "duplicate"):
            self.ingest("exemplar")
        ex["source"]["uri"] += "?v=2#part"
        ex["statement"] = "Another task"
        self.update("exemplar", ex)
        with self.assertRaisesRegex(Rejected, "duplicate source"):
            self.ingest("exemplar")
        ex["source"]["uri"] = "urn:demo:two"
        ex["statement"] = "Count 123 Boxes!"
        self.update("exemplar", ex)
        self.ingest("exemplar")
        ex["id"] = "new2"
        ex["statement"] = "COUNT 456 BOXES"
        ex["source"]["uri"] = "urn:demo:three"
        self.update("exemplar", ex)
        with self.assertRaisesRegex(Rejected, "duplicate content"):
            self.ingest("exemplar")

    def test_cross_split_group_asset_and_content(self):
        self.ingest("exemplar")
        self.ingest("environment")
        ex = self.entry("exemplar")
        ex.update(split="eval", id="other")
        self.update("exemplar", ex)
        with self.assertRaisesRegex(Rejected, "unapproved"):
            self.ingest("exemplar")
        self.policy["sources"]["evalset"] = {"split": "eval", "prefix": "urn:holdout:"}
        ex["source"].update(group="evalset", uri="urn:holdout:sample")
        self.update("exemplar", ex)
        with self.assertRaisesRegex(Rejected, "cross-split"):
            self.ingest("exemplar")
        env = self.entry("environment")
        env.update(split="eval", id="other-meter")
        env["source"].update(group="evalset", uri="urn:holdout:meter")
        self.update("environment", env)
        self.policy["probes"][env["id"]] = self.policy["probes"]["dev-meter"]
        with self.assertRaisesRegex(Rejected, "cross-split"):
            self.ingest("environment")
        with self.assertRaises(Rejected):
            self.reg.assets("eval", "dev-meter")
        self.policy["sources"]["local-demo"]["split"] = "train"
        seed = self.entry("seed")
        seed["split"] = "train"
        self.update("seed", seed)
        with self.assertRaisesRegex(Rejected, "cross-split"):
            self.ingest("seed")

    def test_concurrent_registry(self):
        def submit(_):
            try:
                self.ingest("seed")
                return 1
            except Rejected:
                return 0
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(submit, range(8))), 1)
        self.assertEqual(self.total(), 1)

    def test_sampling_is_atomic_configured_and_scoped(self):
        self.ingest("environment")
        self.ingest("seed")
        with self.assertRaisesRegex(Rejected, "insufficient"):
            self.reg.sample("dev", CONFIG, 9)
        with self.reg.transaction() as c:
            self.assertEqual(c.execute("SELECT sum(uses) FROM entries").fetchone()[0], 0)
        self.ingest("exemplar")
        ex = self.entry("exemplar")
        ex.update(id="another", statement="Inspect a different table")
        ex["source"]["uri"] = "urn:demo:second"
        self.update("exemplar", ex)
        self.ingest("exemplar")
        with self.assertRaisesRegex(Rejected, "insufficient"):
            self.reg.sample("train", CONFIG, 9)
        with self.assertRaisesRegex(Rejected, "insufficient"):
            self.reg.sample("dev", dict(CONFIG, directions=["unused"]), 9)
        results = [self.reg.sample("dev", CONFIG, 9)["pools"] for _ in range(2)]
        self.assertNotEqual(results[0]["exemplar"], results[1]["exemplar"])
        env = validate("registered-environment", results[0]["environment"][0])
        self.assertEqual(env["verification"]["status"], "verified")
        self.assertIn("meter.py", self.reg.assets("dev", "dev-meter"))

    def test_train_and_eval_can_coexist_without_mixing(self):
        for split in ("train", "eval"):
            group = "g-" + split
            self.policy["sources"][group] = {"split": split, "prefix": "urn:" + group + ":"}
            for name in ("seed", "exemplar"):
                obj = self.entry(name)
                obj.update(split=split, id=split + "-" + name, directions=["新标签"])
                obj["source"].update(group=group, uri="urn:" + group + ":" + name)
                if name == "seed":
                    obj["fields"].update(title="title " + split, summary="text " + split)
                else:
                    obj["statement"] = "question " + split
                self.update(name, obj)
                self.ingest(name)
            env = self.entry("environment")
            env.update(id=split + "-meter", split=split, directions=["新标签"])
            env["source"].update(group=group, uri="urn:" + group + ":meter")
            script = self.path("environment").parent / "assets/meter.py"
            raw = (FIX / "environment/assets/meter.py").read_bytes() + b"# " + split.encode() + b"\n"
            script.write_bytes(raw)
            env["assets"][0]["sha256"] = sha(raw)
            self.update("environment", env)
            self.policy["probes"][env["id"]] = dict(
                self.policy["probes"]["dev-meter"],
                input_sha256=inspect(self.path("environment")).fingerprint,
                artifact_sha256=sha(raw.replace(b"@VERSION@", b"1.0.0")))
            self.ingest("environment")
        for split in ("train", "eval"):
            config = dict(CONFIG, directions=["新标签"])
            pools = self.reg.sample(split, config, "fixed")["pools"]
            self.assertEqual({entry["split"] for entries in pools.values() for entry in entries},
                             {split})
            self.assertEqual(len(pools), 3)

    def test_ambiguous_policy_scopes(self):
        self.policy["sources"]["other"] = {"split": "eval", "prefix": "urn:demo:holdout:"}
        with self.assertRaisesRegex(Rejected, "overlapping"):
            self.ingest("seed")

    def test_scan_assets_after_manifest_check(self):
        env = self.entry("environment")
        data = "flag{not_allowed}".encode("utf-16le")
        (self.path("environment").parent / "assets/meter.py").write_bytes(data)
        env["assets"][0]["sha256"] = sha(data)
        self.update("environment", env)
        with self.assertRaisesRegex(Rejected, "leak"):
            inspect(self.path("environment"))

