import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import progress_monitor as monitor


class ProgressMonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def fixture(self, name="batch", key="2", domain="opencode.ai", start="2020-01-01"):
        folder = self.root / name
        folder.mkdir()
        (self.root / (name + ".supervisor.log")).write_text(
            f"[{start}T00:00:00Z] launch: python synth_env.py --workers 2 "
            f"--keys /private/opencode-key{key}.key --base-url https://{domain}/inference/go/openai/v1\n"
            f"[{start}T00:00:01Z] child pid=12345 started\n")
        jobs = [dict(id=f"challenge_{i:06d}", category="records") for i in range(6)]
        (folder / "plan.json").write_text(json.dumps(dict(jobs=jobs)))
        (folder / "samples").mkdir()
        for job in jobs[:5]:
            (folder / "samples" / (job["id"] + ".json")).touch()
        (folder / "versions/challenge_000003/v01").mkdir(parents=True)
        (folder / "challenge_000004").mkdir()
        (folder / "challenge_000004/metadata.json").touch()
        (folder / "results.json").write_text(json.dumps({
            "challenge_000000": dict(status="passed", blind={"status": "budget"}, elapsed_s=32.5),
            "challenge_000001": dict(status="failed", error="private-error"),
            "challenge_000002": dict(status="skipped_no_environment"),
        }))
        return folder

    def test_progress_and_dead_process(self):
        directory = self.fixture()
        args = dict(key="2", folder=directory, start=1, workers=2)
        rows = monitor.read_batch(alive=True, **args)["rows"]
        self.assertEqual([r["state"] for r in rows], ["passed", "failed", "skipped", "active", "active", "pending"])
        self.assertEqual(rows[0]["blind"], "budget")
        self.assertEqual(rows[3]["stage"], "candidate")
        self.assertEqual(rows[4]["stage"], "frozen")
        dead = monitor.read_batch(alive=False, **args)["rows"]
        self.assertEqual([r["state"] for r in dead[3:]], ["interrupted", "interrupted", "pending"])

    @patch.object(monitor, "active", return_value=True)
    def test_latest_only_and_no_private_data(self, _active):
        self.fixture(name="key-two")
        self.fixture(name="key-three", key="3")
        fourth = self.fixture(name="key-four", key="4")
        results = json.loads((fourth / "results.json").read_bytes())
        results["challenge_000001"]["error"] = (
            "[Errno 2] No such file or directory: '/tmp/qoder-remote-worker-private/temp'")
        (fourth / "results.json").write_text(json.dumps(results))
        (fourth / "logs").mkdir()
        (fourth / "logs/challenge_000001.json").write_text('{"steps":[]}')
        (fourth / "usage").mkdir()
        (fourth / "usage/challenge_000003.jsonl").write_text(json.dumps(dict(
            job="challenge_000003", request="id", event="receipt", role="author", allowance="0.0123")))
        self.fixture(name="new", start="2021-01-01")
        self.fixture(name="foreign", domain="other.example", start="2024-01-01")
        self.fixture(name="past", key="1")
        self.assertEqual(monitor.discover(self.root)["2"]["folder"].name, "new")
        publisher = monitor.Publisher(self.root, self.root / "public")
        publisher.update()
        data = json.loads(publisher.pages["/progress.json"][1])
        self.assertEqual([x["key"] for x in data["batches"]], ["2", "3", "4"])
        key4 = data["batches"][2]["rows"]
        self.assertEqual(key4[1]["issue"], "missing_tmp")
        self.assertIsNone(key4[1]["cost"])
        self.assertEqual(key4[3]["cost"]["amount"], "0.0123")
        self.assertIn("/requests/4/000003.json", publisher.pages)
        self.assertEqual(data["errors"], [])
        self.assertEqual(json.loads((publisher.out / "progress.json").read_bytes()), data)
        self.assertIn(b"./progress.json", (publisher.out / "index.html").read_bytes())
        note = (publisher.out / "progress.md").read_text()
        self.assertIn("已结束 9 / 18（50.00%）", note)
        self.assertIn("Key 4 有 1 题因临时目录缺失而失败", note)
        self.assertIn("Key 2 · RECORDS | 运行中 | 3 / 6 | 2 | 1 | 1 | 1 | 1 | 0 | 0 |", note)
        for page in publisher.out.iterdir():
            self.assertEqual(page.stat().st_mode & 0o077, 0)
            self.assertNotIn(b"private", page.read_bytes())
            self.assertNotIn(b".key --base-url", page.read_bytes())
        (self.root / "new/results.json").write_text("{")
        publisher.update()
        self.assertEqual(publisher.last["errors"], ["2"])
        self.assertEqual(publisher.last["batches"][0], data["batches"][0])
        self.assertIn("Key 2 暂时无法读取，沿用", (publisher.out / "progress.md").read_text())

    def test_workspace_note_without_data(self):
        note = monitor.progress_note(monitor.snapshot(self.root)).decode()
        self.assertIn("Key 3 暂时无法读取，未计入总数", note)
        self.assertIn("暂无可用数据", note)
