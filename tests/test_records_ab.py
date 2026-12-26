"""Unit tests and optional two-turn CLI check, all with zero inference calls."""
from decimal import Decimal
import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from scripts import records_ab as ab
from scripts import records_report as report


def receipt():
    return dict(prompt_tokens=100, completion_tokens=30, total_tokens=130, cost=0,
                opencode=dict(billing_source="go", list_cost=.000023, allowance=.0000138,
                              tokens=dict(input=20, cache_read=80, output=30, reasoning=24)))


def response():
    return dict(content="mock response", finish_reason="stop", usage=receipt())


class TestPairs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_meter_budget_and_persistence(self):
        path = self.root / "usage.jsonl"
        meter = ab.Meter("sentinel", path)
        meter.role, meter.session = "author", "s"
        with mock.patch.object(ab.env.ApiClient, "_post", return_value=response()) as post:
            meter._post("sentinel", [{"content": "not-for-ledger"}], 400)
            meter.spent = ab.CAP
            with self.assertRaises(ab.env.QuotaExhausted):
                meter._post("sentinel", [], 400)
            self.assertEqual(post.call_count, 1)
        self.assertNotIn("sentinel", path.read_text())
        self.assertNotIn("not-for-ledger", path.read_text())
        events = report.read_lines(path)
        self.assertEqual([x["event"] for x in events], ["start", "receipt"])
        self.assertEqual(events[1]["usage"]["opencode"]["list_cost"], Decimal(".000023"))

    def test_no_unbilled_fallback(self):
        meter = ab.Meter("key", self.root / "usage.jsonl")
        meter.role, meter.session = "review", "x"
        with mock.patch.object(ab.env.ApiClient, "_post", return_value=dict(usage={}, content="", finish_reason="stop")):
            with self.assertRaisesRegex(RuntimeError, "receipt"):
                meter._post("key", [], 100)
            with self.assertRaises(ab.env.QuotaExhausted):
                meter._post("key", [], 100)

    def test_role_identity_and_scope(self):
        case = SimpleNamespace(num="950001", job={"id": "challenge_950001"},
                               entry={"id": ab.CASES["950001"][0]})
        meter = mock.Mock(requests=1)
        meter.call.return_value = response()
        client = ab.PairedClient(case, "direct", self.root, meter, self.root, None)
        prompt = (ab.ROOT / "prompts/env_blind.txt").read_text()
        thread = [dict(role="system", content=prompt), dict(role="user", content="test")]
        client.call(thread)
        trial = meter.session
        self.assertEqual(meter.role, "trial")
        self.assertTrue(meter.call.call_args.args[0][0]["content"].startswith(ab.SCOPE))
        client.call(thread)
        self.assertEqual(meter.session, trial)
        client.call(list(thread))
        self.assertNotEqual(meter.session, trial)
        package = self.root / case.job["id"]
        package.mkdir()
        (package / "metadata.json").touch()
        client.call(list(thread))
        self.assertEqual(meter.role, "final")
        self.assertNotEqual(meter.session, trial)
        with self.assertRaises(ValueError):
            ab.instructions("unknown", case, False)

    def example(self, folder, num, passed=True):
        (folder / "samples").mkdir(parents=True)
        (folder / "samples" / f"challenge_{num}.json").write_text("{}")
        ab.audit(folder / "turns.jsonl", dict(event="session", role="author", session="example", initial_sha256=num))
        ab.audit(folder / "turns.jsonl", dict(event="turn", request=1))
        ab.audit(folder / "usage.jsonl", dict(event="start", request=1))
        ab.audit(folder / "usage.jsonl", dict(event="receipt", request=1, elapsed_s=5.25, session="example",
                                            role="author", usage=receipt()))
        result = dict(id=f"challenge_{num}", elapsed_s=6.5, steps=1, repairs=0, tokens=receipt(),
                      status="passed" if passed else "failed", evolution=dict(selected_decision="accept"),
                      blind=dict(status="passed" if passed else "budget"))
        (folder / "result.json").write_text(json.dumps(result))

    def test_report_includes_failed_attempts(self):
        plan = dict(arms=ab.ARMS, cases={k: dict(seed=[dict(fields=dict(title=k))]) for k in ab.CASES},
                    model=ab.MODEL, opencode="fixture", stop_after_list_usd="0.40")
        (self.root / "plan.json").write_text(json.dumps(plan))
        for num in ab.CASES:
            for arm in ab.ARMS:
                self.example(self.root / num / arm, num, arm == "direct" and num == "950001")
        results = report.report(self.root)
        self.assertTrue(results["direct"]["reconciled"])
        self.assertEqual(results["direct"]["output"], 90)
        self.assertEqual(results["direct"]["reasoning"], 72)
        self.assertEqual(results["direct"]["gates"]["qualified"]["list_per_pass"], Decimal(".000069"))
        self.assertEqual(results["direct"]["gates"]["qualified"]["worker_s_per_pass"], Decimal("19.5"))
        self.assertIsNone(results["opencode"]["gates"]["qualified"]["list_per_pass"])
        self.assertEqual(len((self.root / "pairs.csv").read_text().splitlines()), 7)
        (self.root / "950001/direct/samples/challenge_950001.json").write_text('{"changed":true}')
        with self.assertRaisesRegex(ValueError, "Inputs differ"):
            report.report(self.root)

    def test_incomplete_and_duplicate_receipts(self):
        folder = self.root / "direct"
        self.example(folder, "950001")
        path = folder / "usage.jsonl"
        ab.audit(path, dict(event="start", request=2))
        first = report.job(folder, "950001", "direct")
        self.assertEqual(first["missing_receipts"], 1)
        self.assertFalse(first["reconciled"])
        ab.audit(path, dict(event="receipt", request=1, role="author", session="example",
                            elapsed_s=1, usage=receipt()))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            report.job(folder, "950001", "direct")

    def test_real_cli_on_local_fake_provider(self):
        exe = shutil.which("opencode") or ab.ROOT.parents[1] / ".opencode-home/.opencode/bin/opencode"
        if not Path(exe).exists():
            self.skipTest("OpenCode unavailable")
        meter = mock.Mock(session="ses_" + "1" * 30, role="author")
        meter.call.return_value = response()
        for text in ("initial message", "next question"):
            result = ab.cli_turn(exe, self.root / "private", meter, ab.SCOPE, text)
            self.assertEqual(result["content"], response()["content"])
        self.assertEqual(meter.call.call_count, 2)
        second = meter.call.call_args.args[0]
        self.assertEqual([x["role"] for x in second], ["system", "user", "assistant", "user"])
        self.assertEqual(second[-2]["content"], response()["content"])
        self.assertEqual(second[-1]["content"], "next question")

    def test_empty_reply_can_resume_without_extra_billed_call(self):
        exe = shutil.which("opencode") or ab.ROOT.parents[1] / ".opencode-home/.opencode/bin/opencode"
        if not Path(exe).exists():
            self.skipTest("OpenCode unavailable")
        meter = mock.Mock(session="ses_" + "2" * 30, role="review")
        empty = dict(response(), content="")
        empty["usage"]["completion_tokens_details"] = {"reasoning_tokens": 31}
        empty["usage"]["opencode"]["tokens"]["reasoning"] = 31
        meter.call.side_effect = [empty, response()]
        home = self.root / "private"
        self.assertEqual(ab.cli_turn(exe, home, meter, ab.SCOPE, "test"), empty)
        self.assertEqual(meter.call.call_count, 1)
        second = ab.cli_turn(exe, home, meter, ab.SCOPE, "please resend")
        self.assertEqual(second["content"], "mock response")
        self.assertEqual(meter.call.call_count, 2)

    def test_technical_retry_keeps_first_spend_and_driver_gap(self):
        (self.root / "plan.json").write_text(json.dumps(dict(
            arms=ab.ARMS, cases={k: dict(seed=[dict(fields=dict(title=k))]) for k in ab.CASES},
            model=ab.MODEL, opencode="fixture", stop_after_list_usd="0.40")))
        for num in ab.CASES:
            for arm in ab.ARMS:
                self.example(self.root / num / arm, num, arm == "direct")
        sub = Path("950001/opencode")
        failed = self.root / sub
        data = json.loads((failed / "result.json").read_text())
        data["error"] = "OpenCode CLI failed (rc=1, connected=True)"
        (failed / "result.json").write_text(json.dumps(data))
        ab.audit(failed / "usage.jsonl", dict(event="start", request=2))
        u = receipt()
        u["opencode"]["tokens"]["reasoning"] = 31
        ab.audit(failed / "usage.jsonl", dict(event="receipt", request=2, elapsed_s=1.25,
                                              session="example", role="author", usage=u))
        self.example(self.root / "adapter-retry" / sub, "950001")
        oc = report.report(self.root)["opencode"]
        self.assertTrue(oc["reconciled"])
        self.assertEqual((oc["odd_details"], oc["undelivered"], oc["missing_receipts"]), (1, 1, 0))
        self.assertEqual((oc["attempts"], oc["jobs"], oc["gates"]["qualified"]["passed"]), (4, 3, 1))
        self.assertEqual(oc["gates"]["qualified"]["list_per_pass"], Decimal(".000115"))
        self.assertEqual(oc["gates"]["qualified"]["worker_s_per_pass"], Decimal(26))
        self.assertIn("首轮管线", (self.root / "comparison.md").read_text())

    def test_long_cli_session_does_not_start_early_compaction(self):
        exe = shutil.which("opencode") or ab.ROOT.parents[1] / ".opencode-home/.opencode/bin/opencode"
        if not Path(exe).exists():
            self.skipTest("OpenCode unavailable")
        meter = mock.Mock(session="ses_" + "3" * 30, role="author")
        meter.call.return_value = dict(response(), usage=dict(
            prompt_tokens=107441, completion_tokens=4692, total_tokens=112133,
            completion_tokens_details={"reasoning_tokens": 2145}))
        requests = []
        original = ab.LocalProvider.do_POST

        def count(self):
            requests.append(self.path)
            return original(self)

        with mock.patch.object(ab.LocalProvider, "do_POST", count):
            for n in range(3):
                feedback = str(n) + " a b c d e f g h i j " * 6500
                ab.cli_turn(exe, self.root / "long", meter, ab.SCOPE, feedback)
        self.assertEqual(len(requests), 3)
        self.assertEqual(meter.call.call_count, 3)
