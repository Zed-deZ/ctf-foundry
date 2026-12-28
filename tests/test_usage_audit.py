import contextlib
import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from scripts.progress_costs import job_costs
from scripts.progress_monitor import Publisher
from scripts.synth_client import ApiClient
from scripts.usage_audit import ROLES, for_job, role_call


def reply(value):
    meta = dict(billing_source="go", allowance=value, list_cost=1, tokens={"input": 2, "other": "private"})
    return {"usage": {"opencode": meta}, "content": "private-output"}


class CostAuditTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.job = "challenge_001234"
        self.client = ApiClient("https://opencode.ai/test", "test", ["private-key"])
        self.client.usage_url = None
        self.meter = for_job(self.client, self.root, self.job)
        no_network = patch("urllib.request.urlopen", side_effect=AssertionError("unexpected network"))
        no_network.start()
        self.addCleanup(no_network.stop)

    def read(self):
        summary, body = job_costs(self.root, self.job)
        return summary, json.loads(body)

    def history(self, amounts):
        out = self.root / "logs"
        out.mkdir()
        (out / (self.job + ".json")).write_text(json.dumps({
            "steps": [reply(v) for v in amounts], "trial_solver_tokens": {"total_tokens": 100},
            "other": reply(99)}))

    def test_roles_precision_privacy_and_no_double_count(self):
        self.history([0.03])
        for role, amount in zip(ROLES, [0.03, 0.00000001, 0.07, 0]):
            answer = reply(amount)
            with patch.object(self.client, "_post", return_value=answer) as post:
                self.assertIs(role_call(self.meter, ["private-prompt"], role), answer)
                post.assert_called_once()
        summary, calls = self.read()
        self.assertEqual(summary["amount"], "0.10000001")
        self.assertFalse(summary["legacy"])
        self.assertEqual(summary["receipts"], 4)
        self.assertEqual(summary["roles"]["final"]["amount"], "0")
        self.assertEqual([c["role"] for c in calls], list(ROLES))
        self.assertNotIn("private", self.meter.path.read_text())
        self.assertEqual(self.meter.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(self.meter.path.read_text().splitlines()), 8)

    def test_retries_no_receipt_duplicates_and_interruption(self):
        with patch.object(self.client, "_post", side_effect=[TimeoutError("private"), reply(0.3), reply(None)]), \
                patch("time.sleep"):
            role_call(self.meter, [], "trial")
            role_call(self.meter, [], "review")
        lines = self.meter.path.read_bytes().splitlines(keepends=True)
        self.assertNotIn(b"private", b"".join(lines))
        self.assertEqual(json.loads(lines[0])["turn"], json.loads(lines[2])["turn"])
        with self.meter.path.open("ab") as fp:
            fp.write(lines[3])
            fp.write(b'{"event":"start","role":"author","job":"challenge_001234","request":"stopped"}\n')
            fp.write(b'{"unfinished":')
        summary, calls = self.read()
        self.assertEqual([c["state"] for c in calls], ["error", "receipt", "missing", "open"])
        self.assertEqual(calls[1]["attempt"], 2)
        self.assertEqual(summary["requests"], 4)
        self.assertEqual(summary["invalid"], 1)
        self.assertEqual(summary["amount"], "0.3")
        self.assertIsNone(summary["roles"]["review"]["amount"])

    def test_legacy_and_new_final_only(self):
        self.history([0.01, 0.05])
        summary, _ = self.read()
        self.assertTrue(summary["legacy"])
        self.assertEqual(summary["amount"], "0.06")
        self.assertEqual(list(summary["roles"]), ["author"])
        with patch.object(self.client, "_post", return_value=reply(0.11)):
            role_call(self.meter, [], "final")
        summary, calls = self.read()
        self.assertEqual(summary["amount"], "0.17")
        self.assertEqual(len(calls), 3)

    def test_io_failure_does_not_retry_or_discard_response(self):
        answer = reply(0.01)
        with patch.object(self.client, "_post", return_value=answer) as post, \
                patch("os.write", side_effect=OSError("disk full")), contextlib.redirect_stderr(io.StringIO()):
            self.assertIs(role_call(self.meter, [], "author"), answer)
            post.assert_called_once()

    def test_parallel_jobs_and_publisher(self):
        folder = self.root / "batch"
        folder.mkdir()
        (self.root / "batch.supervisor.log").write_text(
            "[2025-01-01T00:00:00Z] launch: test --keys opencode-key2.key --base-url https://opencode.ai/test\n")
        jobs = [{"id": "challenge_%06d" % i, "category": "demo"} for i in range(8)]
        (folder / "plan.json").write_text(json.dumps({"jobs": jobs}))
        def send(job):
            meter = for_job(self.client, folder, job["id"])
            for role in ROLES:
                role_call(meter, [int(job["id"][-1])], role)
        with patch.object(self.client, "_post", side_effect=lambda key, msgs, limit: reply(msgs[0])), \
                ThreadPoolExecutor(4) as pool:
            list(pool.map(send, jobs))
        publisher = Publisher(self.root, self.root / "public")
        publisher.update()
        for i, row in enumerate(publisher.last["batches"][0]["rows"]):
            self.assertEqual(row["cost"]["amount"], str(i * 4))
            raw = publisher.pages["/requests/2/%06d.json" % i][1]
            self.assertNotIn(b"private", raw)
            self.assertEqual(len(json.loads(raw)), 4)
        self.assertIn("$112.00000000", (publisher.out / "progress.md").read_text())
