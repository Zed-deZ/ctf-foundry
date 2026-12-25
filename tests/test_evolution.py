"""Author, Trial Solver, Reviewer and Final Solver in the env-v1 pipeline."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from foundry.contracts import ROOT, Rejected, sha

sys.path.insert(0, str(ROOT / "scripts"))
import synth_env  # noqa: E402
from evolution import (  # noqa: E402
    Evolution, MAX_RECHECKS, load_review_body, parse_review, resolve_recheck,
)
from tests.test_env_v1 import (  # noqa: E402
    AGENT_ASSETS, AGENT_POLICY, KNOWN_TOKEN, ScriptedAPI, StubRegistry,
    file_blocks, offline_v2_model_files,
)

CHECK_KEYS = ("grounded", "discoverable", "sound",
              "no_recipe", "no_shortcut", "dependency")
REPAIR_KEYS = ("discoverable", "sound")
EVOLVE_KEYS = ("grounded", "no_recipe", "no_shortcut", "dependency")
DEFAULT_FAILED = {
    "accept": (),
    "evolve": ("no_recipe",),
    "repair": ("discoverable",),
    "recheck": (),
}
DEFAULT_FEEDBACK = {
    "accept": "通过：盲解轨迹显示需要发现环境线索并做关联推理。",
    "evolve": "需要演化：题面直接给出了操作步骤，删去步骤并保留必要规则。",
    "repair": "需要修复：题面缺少必要规则，判定存在歧义。",
    "recheck": "需要进一步复核：盲解未通过且原因尚不明确。",
}
ANSWER = json.dumps({"submit": {"schema_version": 1, "answer": {
    "anchor": KNOWN_TOKEN, "record_count": 3, "weight_sum": 15}}})
BAD_ANSWER = json.dumps({"submit": {"schema_version": 1, "answer": {}}})
SKIP = '{"skip": true}'


def review_obj(decision="accept", failed=None, feedback=None, reasons=None):
    if failed is None:
        failed = DEFAULT_FAILED[decision]
    failed = set(failed)
    custom = dict(reasons or {})
    checks, texts = {}, {}
    for key in CHECK_KEYS:
        checks[key] = key not in failed
        texts[key] = custom.get(key, f"{key}：依据与题面、环境材料和盲解轨迹一致。")
    return {
        "decision": decision,
        "checks": checks,
        "reasons": texts,
        "feedback": feedback if feedback is not None else DEFAULT_FEEDBACK[decision],
    }


def review_reply(decision="accept", failed=None, feedback=None, reasons=None):
    obj = review_obj(decision, failed, feedback, reasons)
    return json.dumps({
        "decision": obj["decision"],
        "checks": {key: {"pass": obj["checks"][key], "reason": obj["reasons"][key]}
                   for key in CHECK_KEYS},
        "feedback": obj["feedback"],
    }, ensure_ascii=False)


def candidate(round_=0, version=1, digest=None, **fields):
    item = {"round": round_, "version": version,
            "design_sha256": digest or (f"{version:064x}"),
            "pkg_dir": f"/tmp/pkg{version}"}
    item.update(fields)
    return item


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class ParseReviewTests(unittest.TestCase):
    def test_parse_review_accepts_valid_reviews_and_coherence(self):
        cases = [
            ("accept", (), True),
            ("evolve", ("no_recipe",), True),
            ("evolve", ("grounded", "dependency"), False),
            ("repair", ("discoverable",), False),
            ("repair", ("sound",), True),
        ]
        for decision, failed, solve_passed in cases:
            with self.subTest(decision=decision, failed=failed):
                obj = review_obj(decision, failed=failed, feedback="  具体意见。  ",
                                 reasons={key: f"  {key}：具体依据。" for key in CHECK_KEYS})
                parsed = parse_review(
                    review_reply(decision, failed=failed, feedback="  具体意见。  ",
                                 reasons={key: f"  {key}：具体依据。" for key in CHECK_KEYS}),
                    solve_passed=solve_passed)
                self.assertEqual(parsed["decision"], decision)
                self.assertEqual(parsed["checks"], obj["checks"])
                self.assertEqual(parsed["reasons"],
                                 {key: obj["reasons"][key].strip() for key in CHECK_KEYS})
                self.assertEqual(parsed["feedback"], "具体意见。")
        # fenced JSON is accepted; recheck needs an unsolved blind attempt.
        raw = review_obj("recheck", failed=(), feedback="原因不明。")
        body = {"decision": raw["decision"],
                "checks": {key: {"pass": raw["checks"][key], "reason": raw["reasons"][key]}
                           for key in CHECK_KEYS},
                "feedback": raw["feedback"]}
        fenced = "```json\n" + json.dumps(body, ensure_ascii=False) + "\n```"
        self.assertEqual(parse_review(fenced, solve_passed=False), raw)

    def test_parse_review_accepts_header_json_with_free_text_sections(self):
        header = {"decision": "evolve", "checks": {
            "grounded": True, "discoverable": True, "sound": True,
            "no_recipe": False, "no_shortcut": True, "dependency": True}}
        reasons = {key: f"- **{key}**: 依据 {key}：引用“题面原句”。"
                   for key in CHECK_KEYS}
        sections = ("\n".join(reasons[key] for key in CHECK_KEYS) +
                    "\nfeedback: 第一行，带 \"引号\" 与 {花括号}\n第二行继续。")
        text = json.dumps(header, ensure_ascii=False) + "\n\n" + sections
        parsed = parse_review(text, solve_passed=True)
        self.assertEqual(parsed["decision"], "evolve")
        self.assertFalse(parsed["checks"]["no_recipe"])
        self.assertTrue(parsed["checks"]["grounded"])
        self.assertEqual(parsed["reasons"]["grounded"],
                         "依据 grounded：引用“题面原句”。")
        self.assertIn('带 "引号" 与 {花括号}', parsed["feedback"])
        self.assertIn("第二行继续。", parsed["feedback"])
        pretty = (json.dumps(header, ensure_ascii=False, indent=2) +
                  "\n\n" + sections)
        self.assertEqual(parse_review(pretty, solve_passed=True)["decision"],
                         "evolve")
        with self.assertRaises(Rejected):
            parse_review(json.dumps(header), solve_passed=True)
        with self.assertRaises(Rejected):
            parse_review(text.replace("feedback:", "note:"), solve_passed=True)

    def test_parse_review_tolerates_raw_newlines_and_preamble(self):
        obj = review_obj("repair", failed=("discoverable",),
                         feedback="第一行\n第二行\t缩进")
        body = {"decision": obj["decision"],
                "checks": {key: {"pass": obj["checks"][key],
                                 "reason": obj["reasons"][key]}
                           for key in CHECK_KEYS},
                "feedback": obj["feedback"]}
        raw = (json.dumps(body, ensure_ascii=False)
               .replace("\\n", "\n").replace("\\t", "\t"))
        parsed = parse_review(raw, solve_passed=False)
        self.assertEqual(parsed["feedback"], "第一行\n第二行\t缩进")
        example = json.dumps({"decision": "accept", "checks": {},
                              "feedback": "示例"}, ensure_ascii=False)
        verdict = json.dumps(body, ensure_ascii=False)
        wrapped = ("分析如下：\n```json\n" + example +
                   "\n```\n最终输出：\n" + verdict)
        self.assertEqual(parse_review(wrapped, solve_passed=False)["decision"],
                         "repair")
        # trailing commas and inline comments are repaired before strict parse.
        broken = ('{"decision":"accept", // 结论\n'
                  ' "checks":{' + ",".join(
                      '"%s":{"pass":true,"reason":"依据 %s",}' % (key, key)
                      for key in CHECK_KEYS) + ',},'
                  ' /* 总评 */ "feedback":"通过。",}')
        self.assertEqual(parse_review(broken, solve_passed=True)["feedback"],
                         "通过。")
        command = load_review_body(
            "先检查环境：\n{\"command\": \"ls -la /case\"}\n",
            preferred=("decision", "command"))
        self.assertEqual(command, {"command": "ls -la /case"})
        with self.assertRaises(Rejected):
            load_review_body("没有 JSON 的分析。", preferred=("decision",))

    def test_parse_review_rejects_bad_shapes_and_incoherent_decisions(self):
        good = json.loads(review_reply("accept"))
        bads = [
            "not json", "[]", "{}",
            json.dumps(dict(good, extra=1)),
            json.dumps({k: v for k, v in good.items() if k != "feedback"}),
            json.dumps({"decision": "accept", "checks": good["checks"], "feedback": "  "}),
            json.dumps({"decision": "accept", "checks": good["checks"],
                        "feedback": "x" * 2001}),
            json.dumps({"decision": "unknown", "checks": good["checks"],
                        "feedback": "意见"}),
            json.dumps({"decision": "accept",
                        "checks": {k: v for k, v in good["checks"].items()
                                   if k != "dependency"},
                        "feedback": "意见"}),
            json.dumps({"decision": "accept",
                        "checks": dict(good["checks"], extra={"pass": True, "reason": "依据"}),
                        "feedback": "意见"}),
            json.dumps({"decision": "accept",
                        "checks": dict(good["checks"],
                                       grounded={"pass": 1, "reason": "依据"}),
                        "feedback": "意见"}),
            json.dumps({"decision": "accept",
                        "checks": dict(good["checks"],
                                       grounded={"pass": True, "reason": " "}),
                        "feedback": "意见"}),
            json.dumps({"decision": "accept",
                        "checks": dict(good["checks"],
                                       grounded={"pass": True, "reason": "x" * 501}),
                        "feedback": "意见"}),
            json.dumps({"decision": "accept",
                        "checks": dict(good["checks"],
                                       grounded={"pass": True, "reason": "依据", "extra": 1}),
                        "feedback": "意见"}),
        ]
        for text in bads:
            with self.subTest(text=text[:80]), self.assertRaises(Rejected):
                parse_review(text, solve_passed=True)
        with self.assertRaises(Rejected):
            parse_review(good, solve_passed="yes")
        # Decision/check coherence.
        for decision, failed, solve_passed in [
            ("accept", ("grounded",), True),
            ("accept", ("discoverable",), False),
            ("evolve", ("discoverable",), True),
            ("evolve", (), True),
            ("repair", (), True),
            ("repair", ("no_recipe",), False),
            ("recheck", (), None),
            ("recheck", (), True),
            ("recheck", ("no_shortcut",), False),
        ]:
            with self.subTest(decision=decision, failed=failed, solve_passed=solve_passed), \
                    self.assertRaises(Rejected):
                parse_review(review_reply(decision, failed=failed), solve_passed=solve_passed)

    def test_resolve_recheck_precedence(self):
        base = review_obj("recheck", failed=(), feedback="需要复核。")
        repair = dict(base, checks=dict(base["checks"], discoverable=False))
        self.assertEqual(resolve_recheck(repair)["decision"], "repair")
        evolve = dict(base, checks=dict(base["checks"], no_recipe=False))
        self.assertEqual(resolve_recheck(evolve)["decision"], "evolve")
        both = dict(base, checks=dict(base["checks"], sound=False, no_shortcut=False))
        self.assertEqual(resolve_recheck(both)["decision"], "repair")
        clean = dict(base, checks=dict(base["checks"]))
        self.assertEqual(resolve_recheck(clean)["decision"], "accept")
        with self.assertRaises(Rejected):
            resolve_recheck(review_obj("accept"))


class EvolutionTests(unittest.TestCase):
    def make(self, limit=3):
        return Evolution(limit)

    def test_limits_duplicates_and_repair_does_not_advance_round(self):
        for limit in (-1, 0, 4, True, None, "1"):
            with self.subTest(limit=limit), self.assertRaises(Rejected):
                Evolution(limit)
        state = self.make(2)
        self.assertFalse(state.duplicate("a" * 64))
        self.assertIsNone(state.selected())
        first = candidate(0, 1, "a" * 64)
        item = state.review(first, review_obj(
            "repair", failed=("discoverable",), feedback="缺少规则。",
            reasons={"discoverable": "discoverable：未说明计数规则。"}))
        self.assertEqual(item["gaps"], ["discoverable"])
        self.assertEqual(item["decision"], "repair")
        self.assertEqual(state.round, 0)
        self.assertIsNone(state.stop)
        self.assertIsNone(state.selected())
        self.assertTrue(state.duplicate("a" * 64))
        feedback = state.feedback(item, repairs=1, max_repairs=3)
        self.assertIn("===REPAIR===", feedback)
        self.assertIn("累计修复 1/3", feedback)
        self.assertIn("discoverable", feedback)
        self.assertIn("未说明计数规则", feedback)
        self.assertIn("盲解结果", feedback)
        self.assertNotIn("===EVOLVE===", feedback)
        # Duplicate design and duplicate version are rejected without state changes.
        with self.assertRaises(Rejected):
            state.review(candidate(0, 2, "a" * 64), review_obj("accept"))
        with self.assertRaises(Rejected):
            state.review(candidate(0, 1, "b" * 64), review_obj("accept"))
        with self.assertRaises(Rejected):
            state.review(candidate(1, 2, "b" * 64), review_obj("accept"))
        with self.assertRaises(Rejected):
            state.review(candidate(0, 2, "b" * 64), review_obj("recheck"))
        with self.assertRaises(Rejected):
            state.review(candidate(0, 2, "b" * 64),
                         {"decision": "evolve", "checks": {k: True for k in CHECK_KEYS},
                          "reasons": review_obj()["reasons"], "feedback": "意见"})
        self.assertEqual(len(state.candidates), 1)
        self.assertEqual(state.round, 0)
        self.assertFalse(state.duplicate("b" * 64))
        second = state.review(
            candidate(0, 2, "b" * 64, rechecks=2, solve={"status": "passed"}),
            review_obj("evolve", failed=("no_recipe",), feedback="步骤过细。",
                       reasons={"no_recipe": "no_recipe：题面列出了操作步骤。"}))
        self.assertEqual(state.round, 1)
        self.assertIsNone(state.stop)
        self.assertEqual(state.best["version"], 2)
        evolve_feedback = state.feedback(second)
        self.assertIn("===EVOLVE===", evolve_feedback)
        self.assertIn("第 0 轮评审决定 EVOLVE", evolve_feedback)
        self.assertIn("第 1/2 轮", evolve_feedback)
        self.assertIn("no_recipe", evolve_feedback)
        self.assertIn("步骤过细", evolve_feedback)
        third = state.review(candidate(1, 3, "c" * 64), review_obj("accept"))
        self.assertEqual(state.stop, "accepted")
        self.assertEqual(state.selected()["version"], 3)
        self.assertEqual(third["version"], 3)
        summary = state.summary()
        self.assertEqual(summary["limit"], 2)
        self.assertEqual(summary["rounds"], 1)
        self.assertEqual(summary["candidates"], 3)
        self.assertEqual(summary["stop"], "accepted")
        self.assertEqual(summary["selected_round"], 1)
        self.assertEqual(summary["selected_version"], 3)
        self.assertEqual(summary["selected_decision"], "accept")
        self.assertEqual(summary["gaps"], [])
        self.assertEqual(summary["decisions"], {"repair": 1, "evolve": 1, "accept": 1})
        self.assertEqual(summary["rechecks"], 2)
        with self.assertRaises(Rejected):
            state.review(candidate(1, 4, "d" * 64), review_obj("accept"))

    def test_default_stops_after_three_evolutions_beyond_draft(self):
        state = Evolution(synth_env.MAX_EVOLUTIONS)
        for i in range(4):
            self.assertIsNone(state.stop)
            self.assertEqual(state.round, i)
            state.review(candidate(i, i + 1, str(i) * 64), review_obj("evolve"))
        self.assertEqual(state.stop, "limit")
        self.assertEqual(state.summary()["rounds"], 3)
        self.assertEqual(state.summary()["candidates"], 4)
        with self.assertRaises(Rejected):
            state.review(candidate(4, 5, "e" * 64), review_obj("accept"))

    def test_limit_selects_best_and_ties_keep_earlier(self):
        state = self.make(1)
        state.review(candidate(0, 1, "a" * 64),
                     review_obj("evolve", failed=("no_recipe",)))
        self.assertEqual(state.round, 1)
        self.assertIsNone(state.stop)
        second = state.review(candidate(1, 2, "b" * 64),
                              review_obj("evolve", failed=("no_recipe", "no_shortcut")))
        self.assertEqual(second["gaps"], ["no_recipe", "no_shortcut"])
        self.assertEqual(state.stop, "limit")
        self.assertEqual(state.round, 1)
        self.assertEqual(state.selected()["version"], 1)
        summary = state.summary()
        self.assertEqual(summary["selected_round"], 0)
        self.assertEqual(summary["selected_version"], 1)
        self.assertEqual(summary["selected_decision"], "evolve")
        self.assertEqual(summary["gaps"], ["no_recipe"])
        self.assertEqual(summary["decisions"], {"evolve": 2})
        # Equal rank keeps the earlier candidate.
        state = self.make(1)
        state.review(candidate(0, 1, "a" * 64),
                     review_obj("evolve", failed=("no_recipe",)))
        state.review(candidate(1, 2, "b" * 64),
                     review_obj("evolve", failed=("dependency",)))
        self.assertEqual(state.stop, "limit")
        self.assertEqual(state.selected()["version"], 1)
        # The candidate at the final round may still be accepted.
        state = self.make(1)
        state.review(candidate(0, 1, "a" * 64),
                     review_obj("evolve", failed=("no_recipe",)))
        self.assertEqual(state.round, 1)
        self.assertIsNone(state.stop)
        state.review(candidate(1, 2, "b" * 64), review_obj("accept"))
        self.assertEqual(state.stop, "accepted")
        self.assertEqual(state.selected()["version"], 2)

    def test_unusable_and_missing_candidate_fields(self):
        state = self.make(1)
        state.mark_unusable()
        self.assertEqual(state.stop, "unusable")
        self.assertIsNone(state.selected())
        summary = state.summary()
        self.assertIsNone(summary["selected_round"])
        self.assertIsNone(summary["selected_version"])
        self.assertIsNone(summary["gaps"])
        with self.assertRaises(Rejected):
            state.review(candidate(0, 1, "a" * 64), review_obj("accept"))
        state = self.make(2)
        for bad in (
            {"round": 0, "version": 1, "design_sha256": "a" * 64},
            dict(candidate(0, 1, "a" * 64), pkg_dir=""),
            dict(candidate(0, 1, "a" * 64), version=0),
            dict(candidate(0, 1, "a" * 64), round=True),
        ):
            with self.subTest(bad=bad), self.assertRaises(Rejected):
                state.review(bad, review_obj("accept"))
        self.assertEqual(state.candidates, [])


class AdaptiveLoopTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "run"
        self.rid = "challenge_900001"
        self.job = {"id": self.rid, "category": "misc", "service": False,
                    "seed": "synth-900001", "port": 40001}
        self.files = offline_v2_model_files()
        self.instruction = self.files["instruction.md"]
        self.run_table = "===RUN===\ncat /case/_env/records.csv\n===END==="
        self.policy = self.root / "policy.json"
        self.policy.write_text(json.dumps(AGENT_POLICY))

    def cli(self, api, *flags, out=None, registry=None):
        args = ["--out", str(out or self.out), "--policy", str(self.policy),
                "--categories", "misc", "--per-category", "1",
                "--start-id", "900001", "--workers", "1", *flags]
        with patch.object(synth_env, "_load_keys", return_value=["dummy"]), \
                patch.object(synth_env, "ApiClient", return_value=api), \
                patch.object(synth_env, "Registry",
                             return_value=registry or StubRegistry(AGENT_ASSETS)), \
                patch.object(synth_env, "new_token", return_value=KNOWN_TOKEN), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            return synth_env.main(args)

    def ctx(self, api, registry=None, **changes):
        base = {
            "run_dir": self.out,
            "registry": registry or StubRegistry(AGENT_ASSETS),
            "policy": AGENT_POLICY,
            "api": api,
            "max_steps": 20,
            "max_repairs": 3,
            "max_evolutions": 3,
            "blind_steps": 5,
            "tool_timeout": 1,
            "tool_output_chars": 8000,
            "seed_split": "train",
            "package_split": "train",
            "model": "fake-model",
            "verifier": "stdio-v2",
        }
        base.update(changes)
        return base

    def run_job(self, api, **changes):
        with patch.object(synth_env, "new_token", return_value=KNOWN_TOKEN):
            return synth_env.run_job(self.job, self.ctx(api, **changes))

    def read(self, name, base=None):
        return read_json((base or self.out) / name)

    def test_cli_four_roles_have_separate_contexts_records_and_usage(self):
        files = dict(self.files)
        files["generator/generate.py"] += "\n# GEN_ONLY_MARKER\n"
        files["solution/solve.sh"] += "\n# REF_ONLY_MARKER\n"
        files["tests/verify.py"] += "\n# VERIFIER_ONLY_MARKER\n"
        files["solution/evidence.json"] = json.dumps({
            "observations": ["EVIDENCE_ONLY_MARKER"],
            "expected": {"token_sha256": "@@TOKEN_SHA256@@"},
        }, ensure_ascii=False, sort_keys=True) + "\n"
        accept = review_reply(
            "accept",
            feedback="通过：需从环境记录与掩码表关联推理（复核 " + KNOWN_TOKEN + "）。",
            reasons={"grounded": "grounded：盲解提交 " + KNOWN_TOKEN + " 与环境一致。"})
        api = ScriptedAPI([
            self.run_table,
            file_blocks(files),
            ANSWER,
            "这不是 JSON",
            '{"command":"cat /case/_env/records.csv"}',
            accept,
            ANSWER,
        ])
        self.assertEqual(self.cli(api, "--blind-steps", "5"), 0)
        self.assertFalse(api.replies)
        result = self.read("results.json")[self.rid]
        self.assertEqual(result["status"], "passed", result["error"])
        self.assertEqual(result["steps"], 2)
        self.assertEqual(result["tool_calls"], 1)
        self.assertEqual(result["repairs"], 0)
        self.assertEqual(result["tokens"]["total_tokens"], 50)
        self.assertEqual(result["trial_solver_tokens"]["total_tokens"], 25)
        self.assertEqual(result["reviewer_tokens"]["total_tokens"], 75)
        self.assertEqual(result["evolution"], {
            "limit": 3, "rounds": 0, "candidates": 1, "stop": "accepted",
            "selected_round": 0, "selected_version": 1,
            "selected_decision": "accept", "gaps": [],
            "decisions": {"accept": 1}, "rechecks": 0,
        })
        self.assertEqual(result["blind"]["status"], "passed")
        self.assertEqual(result["blind"]["steps"], 1)
        self.assertEqual(result["blind"]["tool_calls"], 0)
        self.assertEqual(result["blind"]["tokens"]["total_tokens"], 25)
        summary = self.read("summary.json")
        self.assertEqual(summary["author_tokens"], 50)
        self.assertEqual(summary["trial_solver_tokens"], 25)
        self.assertEqual(summary["reviewer_tokens"], 75)
        self.assertEqual(summary["evolution"]["selected_rounds"], {"0": 1})
        self.assertEqual(summary["evolution"]["selected_versions"], {"1": 1})
        self.assertEqual(summary["evolution"]["stops"], {"accepted": 1})
        self.assertEqual(summary["evolution"]["decisions"], {"accept": 1})
        self.assertEqual(summary["evolution"]["candidates"], 1)
        self.assertEqual(summary["evolution"]["rechecks"], 0)
        self.assertEqual(summary["blind"]["counts"], {"passed": 1})
        self.assertEqual(summary["blind"]["total_tokens"], 25)
        self.assertEqual(summary["blind"]["step_limit"], 5)
        plan = self.read("plan.json")
        self.assertEqual((plan["max_evolutions"], plan["blind_steps"]), (3, 5))

        author_system = api.calls[0][0]["content"]
        self.assertIn("环境题包出题代理", author_system)
        phase1_system = api.calls[2][0]["content"]
        review_system = api.calls[3][0]["content"]
        env_blind = (synth_env.ROOT / "prompts/env_blind.txt").read_text()
        self.assertEqual(api.calls[2][0]["content"], env_blind)
        self.assertEqual(len(api.calls[2]), 2)
        self.assertNotEqual(phase1_system, author_system)
        self.assertNotEqual(review_system, author_system)
        self.assertNotEqual(phase1_system, review_system)
        self.assertIn("独立", review_system)
        # Trial Solver sees only the public task.
        phase1_text = json.dumps(api.calls[2], ensure_ascii=False)
        self.assertIn("加权掩码表恢复", phase1_text)
        for marker in ("GEN_ONLY_MARKER", "REF_ONLY_MARKER", "EVIDENCE_ONLY_MARKER",
                       "generator/generate.py", "solution/solve.sh", "VERIFIER_ONLY_MARKER"):
            self.assertNotIn(marker, phase1_text)
        # Reviewer receives the trial transcript and allowlisted private sources.
        self.assertEqual(len(api.calls[3]), 2)
        self.assertEqual(api.calls[3][0]["content"],
                         (synth_env.ROOT / "prompts/env_review.txt").read_text())
        payload = json.loads(api.calls[3][1]["content"])
        self.assertEqual(payload["phase"], "评审")
        self.assertEqual(payload["review_round"], 0)
        self.assertEqual(payload["max_evolutions"], 3)
        self.assertEqual(payload["instruction"].strip(), self.instruction.strip())
        self.assertEqual(payload["solve_report"], {
            "status": "passed", "steps": 1, "tool_calls": 0, "step_limit": 5})
        submissions = [item for item in payload["solve_trajectory"]
                       if item.get("event") == "submission"]
        self.assertEqual(len(submissions), 1)
        self.assertEqual(submissions[0]["submission"]["answer"]["anchor"], "***")
        self.assertIn("GEN_ONLY_MARKER",
                      payload["generator_logic"]["generator/generate.py"])
        self.assertEqual(set(payload["generator_logic"]),
                         {"generator/generate.py", "generator/validate.py"})
        self.assertIn("REF_ONLY_MARKER",
                      payload["reference_solution"]["files"]["solution/solve.sh"])
        self.assertEqual(set(payload["reference_solution"]["files"]),
                         {"solution/solve.sh"})
        self.assertTrue(payload["reference_solution"]["verified_by_foundry_verify"])
        self.assertEqual(set(payload["verifier_logic"]), {"tests/verify.py"})
        self.assertIn("VERIFIER_ONLY_MARKER", payload["verifier_logic"]["tests/verify.py"])
        self.assertIn("@@TOKEN_SHA256@@", payload["verifier_logic"]["tests/verify.py"])
        payload_text = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn(sha(KNOWN_TOKEN.encode()), payload_text)
        self.assertNotIn("tests/positive/ready.json", payload_text)
        self.assertNotIn("EVIDENCE_ONLY_MARKER", payload_text)
        self.assertNotIn("parameters.json", payload["generator_logic"])
        self.assertNotIn(author_system, payload_text)
        self.assertNotIn("环境题包出题代理", payload_text)
        self.assertNotIn(KNOWN_TOKEN, payload_text)
        self.assertEqual(payload["task_context"]["category"], "misc")
        self.assertEqual(payload["task_context"]["mode"], "offline")
        self.assertIn("_env/records.csv",
                      json.dumps(payload["task_context"]["env_files"], ensure_ascii=False))
        # Reviewer retains only its own context across retries and commands.
        self.assertEqual(len(api.calls[4]), 4)
        self.assertEqual(api.calls[4][1], api.calls[3][1])
        self.assertEqual(api.calls[4][2],
                         {"role": "assistant", "content": "这不是 JSON"})
        self.assertIn("不合法", api.calls[4][3]["content"])
        self.assertEqual(len(api.calls[5]), 6)
        self.assertEqual(api.calls[5][4],
                         {"role": "assistant",
                          "content": '{"command":"cat /case/_env/records.csv"}'})
        self.assertIn("alpha,3", api.calls[5][5]["content"])
        # Final Solver is a new blind conversation with only public materials.
        final_call = api.calls[6]
        self.assertEqual(len(final_call), 2)
        self.assertEqual(final_call[0]["content"], env_blind)
        self.assertEqual(api.calls[2], final_call)
        self.assertIn("加权掩码表恢复", final_call[1]["content"])
        final_text = json.dumps(final_call, ensure_ascii=False)
        for marker in ("GEN_ONLY_MARKER", "REF_ONLY_MARKER", "EVIDENCE_ONLY_MARKER",
                       "VERIFIER_ONLY_MARKER", "通过：需从环境记录与掩码表关联推理", "这不是 JSON"):
            self.assertNotIn(marker, final_text)
        self.assertNotIn(KNOWN_TOKEN, json.dumps(api.calls, ensure_ascii=False))

        raw_results = (self.out / "results.json").read_text()
        raw_log = (self.out / "logs" / f"{self.rid}.json").read_text()
        raw_summary = (self.out / "summary.json").read_text()
        for raw in (raw_results, raw_log, raw_summary):
            self.assertNotIn(KNOWN_TOKEN, raw)
            self.assertNotIn("GEN_ONLY_MARKER", raw)
            self.assertNotIn("REF_ONLY_MARKER", raw)
            self.assertNotIn("VERIFIER_ONLY_MARKER", raw)
        log = json.loads(raw_log)
        self.assertEqual([step["action"] for step in log["steps"]], ["run", "file"])
        self.assertIn("alpha,3", log["steps"][0]["output"])
        file_step = log["steps"][1]
        self.assertEqual(file_step["version"], 1)
        self.assertEqual(file_step["decision"], "accept")
        self.assertEqual(file_step["gaps"], [])
        self.assertEqual(file_step["solve"]["status"], "passed")
        self.assertEqual(file_step["review"]["decision"], "accept")
        self.assertIn("***", file_step["review"]["reasons"]["grounded"])
        self.assertIn("***", file_step["review"]["feedback"])
        self.assertEqual(len(file_step["review_runs"]), 1)
        self.assertEqual(file_step["review_runs"][0]["attempts"], 2)
        self.assertEqual(file_step["review_runs"][0]["commands"], 1)
        self.assertTrue(file_step["passed"])
        self.assertEqual(file_step["selected_version"], 1)
        self.assertEqual(log["evolution"], result["evolution"])
        self.assertEqual(log["trial_solver_tokens"], result["trial_solver_tokens"])
        self.assertEqual(log["reviewer_tokens"], result["reviewer_tokens"])
        self.assertEqual(file_step["review_runs"][0]["usage"], result["reviewer_tokens"])
        self.assertEqual(len(log["candidates"]), 1)
        cand = log["candidates"][0]
        self.assertEqual(cand["version"], 1)
        self.assertEqual(cand["decision"], "accept")
        self.assertEqual(cand["review_runs"][0]["attempts"], 2)
        self.assertNotIn("pkg_dir", cand)
        self.assertEqual(cand["version_dir"], f"versions/{self.rid}/v01")

        pkg = self.out / self.rid
        self.assertTrue((pkg / "metadata.json").is_file())
        self.assertTrue((self.out / "versions" / self.rid / "v01" /
                         "metadata.json").is_file())
        self.assertEqual((pkg / "instruction.md").read_text().strip(),
                         self.instruction.strip())
        actors = {}
        reviewer_commands = []
        for log_file in sorted((pkg / "trajectories").glob("*/events.jsonl")):
            rows = [json.loads(line) for line in log_file.read_text().splitlines()]
            actor = rows[0]["actor"]
            self.assertEqual({row["actor"] for row in rows}, {actor})
            self.assertNotIn(actor, actors)
            actors[actor] = rows[0]["attempt"]
            self.assertEqual(rows[0]["data"]["initial_sha256"], result["initial_sha256"])
            if actor == "reviewer":
                self.assertNotIn("submission", {row["event"] for row in rows})
            for row in rows:
                if row["actor"] == "reviewer" and row["event"] == "command":
                    reviewer_commands.append(row["data"]["command"])
        self.assertEqual(set(actors), {"reference", "trial_solver", "reviewer", "solver"})
        self.assertEqual(actors["trial_solver"], file_step["solve"]["attempt"])
        self.assertEqual(actors["reviewer"], file_step["review_runs"][0]["review_attempt"])
        self.assertEqual(actors["solver"], result["blind"]["attempt"])
        self.assertIn("cat /case/_env/records.csv", reviewer_commands)

        before = len(api.calls)
        self.assertEqual(self.cli(api, "--max-evolutions", "0"), 2)
        self.assertEqual(len(api.calls), before)
        self.assertEqual(self.cli(api), 0)
        self.assertEqual(len(api.calls), before)

    def test_trial_transcript_masks_before_clipping_and_rejects_final_solver(self):
        trail = self.root / "events.jsonl"
        row = {"actor": "trial_solver", "event": "command",
               "data": {"command": "read", "exit": 0, "output": KNOWN_TOKEN + " ok"}}
        trail.write_text(json.dumps(row))
        evidence = synth_env._trial_transcript(trail, KNOWN_TOKEN, output_cap=8)
        self.assertEqual(evidence[0]["output"], "*** ok")
        row["actor"] = "solver"
        trail.write_text(json.dumps(row))
        with self.assertRaises(Rejected):
            synth_env._trial_transcript(trail, KNOWN_TOKEN)

    def test_trial_hands_off_evidence_without_sharing_terminal_state(self):
        api = ScriptedAPI([
            "===RUN===\ntouch /tmp/author-only\n===END===",
            file_blocks(self.files),
            json.dumps({"command": "test ! -e /tmp/author-only && touch /tmp/trial-only && echo trial-ok"}),
            ANSWER,
            json.dumps({"command": "test ! -e /tmp/trial-only && touch /tmp/review-only && echo review-ok"}),
            review_reply("accept"),
            json.dumps({"command": "test ! -e /tmp/trial-only && test ! -e /tmp/review-only && echo final-ok"}),
            ANSWER,
        ])
        result = self.run_job(api, blind_steps=2)
        self.assertEqual(result["status"], "passed", result["error"])
        self.assertEqual(result["blind"]["status"], "passed")
        self.assertEqual(len(api.calls), 8)
        # The same model sees identical starts in both solver roles.
        self.assertEqual(api.calls[2], api.calls[6])
        trial_event = json.loads(api.calls[4][1]["content"])["solve_trajectory"][0]
        self.assertEqual(trial_event["output"].strip(), "trial-ok")
        self.assertEqual(json.loads(api.calls[5][-1]["content"])["output"].strip(), "review-ok")
        self.assertEqual(json.loads(api.calls[7][-1]["content"])["output"].strip(), "final-ok")
        self.assertNotIn("trial-ok", str(api.calls[6:]))
        self.assertNotIn("review-ok", str(api.calls[6:]))

    def test_evolve_feedback_deduplicates_design_and_freezes_v2(self):
        evolve = review_reply(
            "evolve", failed=("no_recipe",),
            feedback="需要演化：题面给出步骤（令牌 " + KNOWN_TOKEN + " 不应泄露）。",
            reasons={"no_recipe": "no_recipe：题面直接列出步骤。"})
        modified = self.instruction + "\n补充：必须基于公开记录与环境文件推导，不得猜测。\n"
        api = ScriptedAPI([
            file_blocks(self.files),
            ANSWER,
            evolve,
            file_blocks(self.files),
            file_blocks({"instruction.md": modified}),
            ANSWER,
            review_reply("accept"),
            ANSWER,
        ])
        result = self.run_job(api, max_evolutions=3, blind_steps=1)
        self.assertFalse(api.replies)
        self.assertEqual(result["status"], "passed", result["error"])
        self.assertEqual(result["steps"], 3)
        self.assertEqual(result["repairs"], 0)
        self.assertEqual(result["tokens"]["total_tokens"], 75)
        self.assertEqual(result["trial_solver_tokens"]["total_tokens"], 50)
        self.assertEqual(result["reviewer_tokens"]["total_tokens"], 50)
        self.assertEqual(result["evolution"], {
            "limit": 3, "rounds": 1, "candidates": 2, "stop": "accepted",
            "selected_round": 1, "selected_version": 2,
            "selected_decision": "accept", "gaps": [],
            "decisions": {"evolve": 1, "accept": 1}, "rechecks": 0,
        })
        self.assertEqual(result["blind"]["status"], "passed")
        self.assertEqual(len(api.calls), 8)
        self.assertNotIn(KNOWN_TOKEN, str(api.calls))
        evolve_message = api.calls[3][-1]["content"]
        self.assertIn("===EVOLVE===", evolve_message)
        self.assertIn("no_recipe", evolve_message)
        self.assertIn("题面直接列出步骤", evolve_message)
        self.assertIn("***", evolve_message)
        self.assertNotIn("===REPAIR===", evolve_message)
        duplicate_message = api.calls[4][-1]["content"]
        self.assertIn("重复提交", duplicate_message)
        # The next trial and review start fresh, without earlier feedback.
        self.assertEqual(len(api.calls[5]), 2)
        self.assertNotIn("题面直接列出步骤",
                         json.dumps(api.calls[5:7], ensure_ascii=False))
        log = read_json(self.out / "logs" / f"{self.rid}.json")
        self.assertNotIn(KNOWN_TOKEN, json.dumps(log, ensure_ascii=False))
        self.assertEqual([step["action"] for step in log["steps"]],
                         ["file", "file", "file"])
        self.assertEqual(log["steps"][0]["decision"], "evolve")
        self.assertEqual(log["steps"][0]["version"], 1)
        self.assertEqual(log["steps"][0]["gaps"], ["no_recipe"])
        self.assertIn("***", log["steps"][0]["review"]["feedback"])
        self.assertTrue(log["steps"][1]["duplicate"])
        self.assertIn("重复提交", log["steps"][1]["feedback"])
        self.assertNotIn("version", log["steps"][1])
        self.assertEqual(log["steps"][2]["version"], 2)
        self.assertEqual(log["steps"][2]["decision"], "accept")
        self.assertTrue(log["steps"][2]["passed"])
        self.assertEqual(log["steps"][2]["selected_version"], 2)
        self.assertEqual([cand["version"] for cand in log["candidates"]], [1, 2])
        self.assertEqual(log["candidates"][0]["decision"], "evolve")
        self.assertEqual(log["candidates"][0]["gaps"], ["no_recipe"])
        self.assertIn("***", log["candidates"][0]["feedback"])
        self.assertEqual(log["candidates"][1]["decision"], "accept")
        versions = self.out / "versions" / self.rid
        canonical = self.out / self.rid
        self.assertTrue((versions / "v01" / "metadata.json").is_file())
        self.assertTrue((versions / "v02" / "metadata.json").is_file())
        self.assertEqual((versions / "v01" / "instruction.md").read_text().strip(),
                         self.instruction.strip())
        self.assertEqual((versions / "v02" / "instruction.md").read_text().strip(),
                         modified.strip())
        self.assertEqual((canonical / "instruction.md").read_text().strip(),
                         modified.strip())

    def test_repair_is_not_auto_accept_and_fixes_without_new_round(self):
        modified = self.instruction + "\n补充：数据行数按表头之外记录计。\n"
        api = ScriptedAPI([
            file_blocks(self.files),
            '{"command":"head -n 2 /case/_env/records.csv"}',
            review_reply(
                "repair", failed=("discoverable",),
                feedback="需要修复：题面缺少判定规则。",
                reasons={"discoverable": "discoverable：未说明记录计数规则。"}),
            file_blocks({"instruction.md": modified}),
            ANSWER,
            review_reply("accept"),
            ANSWER,
        ])
        result = self.run_job(api, max_evolutions=2, blind_steps=1, max_repairs=3)
        self.assertFalse(api.replies)
        self.assertEqual(result["status"], "passed", result["error"])
        self.assertEqual(result["steps"], 2)
        self.assertEqual(result["repairs"], 1)
        self.assertEqual(result["evolution"]["rounds"], 0)
        self.assertEqual(result["evolution"]["candidates"], 2)
        self.assertEqual(result["evolution"]["selected_round"], 0)
        self.assertEqual(result["evolution"]["selected_version"], 2)
        self.assertEqual(result["evolution"]["decisions"],
                         {"repair": 1, "accept": 1})
        self.assertEqual(result["blind"]["status"], "passed")
        repair_message = api.calls[3][-1]["content"]
        self.assertIn("===REPAIR===", repair_message)
        self.assertIn("累计修复 1/3", repair_message)
        self.assertIn("discoverable", repair_message)
        self.assertIn("未说明记录计数规则", repair_message)
        self.assertIn("盲解结果：budget", repair_message)
        self.assertIn("步数 1", repair_message)
        self.assertIn("终端调用 1", repair_message)
        self.assertNotIn("===EVOLVE===", repair_message)
        self.assertNotIn(KNOWN_TOKEN, str(api.calls))
        log = read_json(self.out / "logs" / f"{self.rid}.json")
        self.assertEqual(log["steps"][0]["solve"]["status"], "budget")
        self.assertEqual(log["steps"][0]["solve"]["steps"], 1)
        self.assertEqual(log["steps"][0]["solve"]["tool_calls"], 1)
        self.assertEqual(log["steps"][0]["review_runs"][0]["solve"]["status"], "budget")
        self.assertEqual(log["steps"][0]["decision"], "repair")
        self.assertEqual(log["steps"][1]["version"], 2)
        self.assertEqual(log["steps"][1]["decision"], "accept")
        payload = json.loads(api.calls[2][1]["content"])
        self.assertEqual(payload["solve_report"]["status"], "budget")
        self.assertEqual(payload["solve_report"]["tool_calls"], 1)
        commands = [item for item in payload["solve_trajectory"]
                    if item.get("event") == "command"]
        self.assertEqual(commands[0]["command"], "head -n 2 /case/_env/records.csv")
        self.assertIn("alpha,3", commands[0]["output"])

    def test_repair_budget_exhaustion_marks_unusable_without_freeze_or_blind(self):
        modified = self.instruction + "\n补充：数据行数按表头之外记录计。\n"
        api = ScriptedAPI([
            file_blocks(self.files),
            SKIP,
            review_reply("repair", failed=("discoverable",)),
            file_blocks({"instruction.md": modified}),
            '{"command":"true"}',
            review_reply("repair", failed=("sound",),
                         feedback="需要修复：判分器拒绝参考解。"),
        ])
        result = self.run_job(api, max_evolutions=2, blind_steps=1, max_repairs=1)
        self.assertFalse(api.replies)
        self.assertEqual(result["status"], "failed")
        self.assertIn("超出最大修复次数 (1)", result["error"])
        self.assertIn("判分器拒绝参考解", result["error"])
        self.assertEqual(result["repairs"], 2)
        self.assertNotIn("blind", result)
        self.assertEqual(result["evolution"]["stop"], "unusable")
        self.assertIsNone(result["evolution"]["selected_round"])
        self.assertIsNone(result["evolution"]["selected_version"])
        self.assertEqual(result["evolution"]["candidates"], 2)
        self.assertEqual(result["evolution"]["decisions"], {"repair": 2})
        self.assertFalse((self.out / self.rid).exists())
        self.assertTrue((self.out / "versions" / self.rid / "v01").is_dir())
        self.assertTrue((self.out / "versions" / self.rid / "v02").is_dir())
        self.assertEqual(len(api.calls), 6)
        self.assertNotIn(KNOWN_TOKEN, str(result))
        log = read_json(self.out / "logs" / f"{self.rid}.json")
        self.assertNotIn(KNOWN_TOKEN, json.dumps(log, ensure_ascii=False))
        self.assertEqual(log["status"], "failed")
        self.assertEqual(len(log["steps"]), 2)
        self.assertTrue(all(step["decision"] == "repair" for step in log["steps"]))
        self.assertEqual(log["steps"][0]["solve"]["status"], "skipped")

    def test_engineering_rejection_precedes_reviewer_and_counts_as_repair(self):
        faulty = dict(self.files, **{"metadata.json": "{}\n"})
        api = ScriptedAPI([file_blocks(faulty), file_blocks(faulty)])
        result = self.run_job(api, max_evolutions=2, blind_steps=1, max_repairs=1)
        self.assertFalse(api.replies)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["steps"], 2)
        self.assertEqual(result["repairs"], 2)
        self.assertEqual(result["tokens"]["total_tokens"], 50)
        self.assertEqual(result["reviewer_tokens"]["total_tokens"], 0)
        self.assertNotIn("blind", result)
        self.assertEqual(result["evolution"]["stop"], "unusable")
        self.assertEqual(result["evolution"]["candidates"], 0)
        self.assertFalse((self.out / self.rid).exists())
        self.assertFalse((self.out / "versions" / self.rid / "v01").exists())
        self.assertEqual(len(api.calls), 2)
        self.assertEqual(sum(1 for call in api.calls
                             if "环境题包出题代理" in call[0]["content"]), 2)
        self.assertIn("===PACKAGE-REJECTED===", api.calls[1][-1]["content"])
        log = read_json(self.out / "logs" / f"{self.rid}.json")
        self.assertEqual([step["action"] for step in log["steps"]], ["file", "file"])
        self.assertIn("rejected", log["steps"][0])
        self.assertIn("===PACKAGE-REJECTED===", log["steps"][0]["feedback"])
        self.assertNotIn(KNOWN_TOKEN, json.dumps(log, ensure_ascii=False))

    def test_recheck_repeats_fresh_solve_and_resolves_after_limit(self):
        api = ScriptedAPI([
            file_blocks(self.files),
            SKIP,
            review_reply("recheck", failed=()),
            SKIP,
            review_reply("recheck", failed=()),
            ANSWER,
        ])
        result = self.run_job(api, max_evolutions=2, blind_steps=1)
        self.assertFalse(api.replies)
        self.assertEqual(result["status"], "passed", result["error"])
        self.assertEqual(result["steps"], 1)
        self.assertEqual(result["evolution"]["stop"], "accepted")
        self.assertEqual(result["evolution"]["candidates"], 1)
        self.assertEqual(result["evolution"]["selected_version"], 1)
        self.assertEqual(result["evolution"]["decisions"], {"accept": 1})
        self.assertEqual(result["evolution"]["rechecks"], MAX_RECHECKS)
        self.assertEqual(result["trial_solver_tokens"]["total_tokens"], 50)
        self.assertEqual(result["reviewer_tokens"]["total_tokens"], 50)
        self.assertEqual(result["blind"]["status"], "passed")
        self.assertEqual(len(api.calls), 6)
        log = read_json(self.out / "logs" / f"{self.rid}.json")
        step = log["steps"][0]
        self.assertEqual(step["review"]["decision"], "accept")
        self.assertEqual(step["rechecks"], 1)
        self.assertEqual(len(step["review_runs"]), 2)
        first, second = step["review_runs"]
        self.assertEqual(first["review"]["decision"], "recheck")
        self.assertEqual(first["solve"]["status"], "skipped")
        self.assertEqual(second["review"]["decision"], "recheck")
        self.assertEqual(second["resolved_decision"], "accept")
        self.assertEqual(second["solve"]["status"], "skipped")
        self.assertEqual(log["candidates"][0]["decision"], "accept")
        self.assertEqual(log["candidates"][0]["checks"],
                         {key: True for key in CHECK_KEYS})
        # Both reviewer passes saw a fresh solve; the second was a new conversation.
        self.assertEqual(len(api.calls[1]), 2)
        self.assertEqual(len(api.calls[3]), 2)
        self.assertEqual(api.calls[1][0]["content"], api.calls[3][0]["content"])
        self.assertEqual(api.calls[1][1]["content"], api.calls[3][1]["content"])
        self.assertNotEqual(first["solve"]["attempt"], second["solve"]["attempt"])
        self.assertNotEqual(first["review_attempt"], second["review_attempt"])

    def test_limit_freezes_best_earlier_candidate(self):
        modified = self.instruction + "\n补充：仅按公开数据计算。\n"
        api = ScriptedAPI([
            file_blocks(self.files),
            ANSWER,
            review_reply("evolve", failed=("no_recipe",)),
            file_blocks({"instruction.md": modified}),
            ANSWER,
            review_reply("evolve", failed=("no_recipe", "no_shortcut")),
            ANSWER,
        ])
        result = self.run_job(api, max_evolutions=1, blind_steps=1)
        self.assertFalse(api.replies)
        self.assertEqual(result["status"], "passed", result["error"])
        self.assertEqual(result["steps"], 2)
        self.assertEqual(result["evolution"]["stop"], "limit")
        self.assertEqual(result["evolution"]["rounds"], 1)
        self.assertEqual(result["evolution"]["candidates"], 2)
        self.assertEqual(result["evolution"]["selected_round"], 0)
        self.assertEqual(result["evolution"]["selected_version"], 1)
        self.assertEqual(result["evolution"]["selected_decision"], "evolve")
        self.assertEqual(result["evolution"]["gaps"], ["no_recipe"])
        self.assertEqual(result["evolution"]["decisions"], {"evolve": 2})
        self.assertEqual(result["blind"]["status"], "passed")
        versions = self.out / "versions" / self.rid
        canonical = self.out / self.rid
        self.assertEqual((versions / "v01" / "instruction.md").read_text().strip(),
                         self.instruction.strip())
        self.assertEqual((versions / "v02" / "instruction.md").read_text().strip(),
                         modified.strip())
        self.assertEqual((canonical / "instruction.md").read_text().strip(),
                         self.instruction.strip())
        log = read_json(self.out / "logs" / f"{self.rid}.json")
        self.assertEqual([cand["gaps"] for cand in log["candidates"]],
                         [["no_recipe"], ["no_recipe", "no_shortcut"]])
        self.assertEqual(log["steps"][1]["selected_version"], 1)

    def test_reviewer_failure_does_not_loop_back_to_author(self):
        api = ScriptedAPI([
            file_blocks(self.files), ANSWER,
            "坏输出", "坏输出", "坏输出",
            "坏输出", "坏输出", "坏输出",
            "坏输出", "坏输出", "坏输出",
        ])
        result = self.run_job(api, max_evolutions=2, blind_steps=2)
        self.assertFalse(api.replies)
        self.assertEqual(result["status"], "failed")
        self.assertIn("评审代理未返回合法结果", result["error"])
        self.assertEqual(result["steps"], 1)
        self.assertEqual(result["evolution"]["candidates"], 0)
        self.assertEqual(result["trial_solver_tokens"]["total_tokens"], 25)
        self.assertEqual(result["reviewer_tokens"]["total_tokens"], 225)
        self.assertNotIn("blind", result)
        self.assertFalse((self.out / self.rid).exists())
        self.assertTrue((self.out / "versions" / self.rid / "v01").is_dir())
        self.assertEqual(len(api.calls), 11)
        self.assertEqual(sum(1 for call in api.calls
                             if "环境题包出题代理" in call[0]["content"]), 1)
        self.assertEqual(sum(1 for call in api.calls
                             if "你独立评估一道题" in call[0]["content"]), 1)
        log = read_json(self.out / "logs" / f"{self.rid}.json")
        self.assertEqual(len(log["steps"]), 1)
        self.assertIn("评审代理未返回合法结果", log["steps"][0]["review_error"])
        self.assertNotIn(KNOWN_TOKEN, json.dumps(log, ensure_ascii=False))

    def test_reviewer_phase_retry_reuses_trial_report(self):
        api = ScriptedAPI([
            file_blocks(self.files), ANSWER,
            "坏输出", "坏输出", "坏输出",
            review_reply("accept"),
            ANSWER,
        ])
        result = self.run_job(api, max_evolutions=2, blind_steps=1)
        self.assertFalse(api.replies)
        self.assertEqual(result["status"], "passed", result["error"])
        self.assertEqual(result["steps"], 1)
        self.assertEqual(result["evolution"]["candidates"], 1)
        self.assertEqual(result["trial_solver_tokens"]["total_tokens"], 25)
        self.assertEqual(result["reviewer_tokens"]["total_tokens"], 100)
        self.assertEqual(result["blind"]["status"], "passed")
        log = read_json(self.out / "logs" / f"{self.rid}.json")
        runs = log["steps"][0]["review_runs"]
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["phase_retries"], 1)
        # Trial Solver and Final Solver ran once each; Reviewer retries reused the report.
        self.assertEqual(sum(1 for call in api.calls
                             if "你独立评估一道题" in call[0]["content"]), 2)

    def test_trial_solver_quota_exhaustion_fails_job_and_cli_exits_three(self):
        api = ScriptedAPI([file_blocks(self.files),
                           synth_env.QuotaExhausted(KNOWN_TOKEN)])
        self.assertEqual(self.cli(api, "--blind-steps", "1"), 3)
        self.assertFalse(api.replies)
        result = self.read("results.json")[self.rid]
        self.assertEqual(result["status"], "failed")
        self.assertIn("Trial Solver 试解阶段额度耗尽", result["error"])
        self.assertEqual(result["trial_solver_tokens"]["total_tokens"], 0)
        self.assertNotIn("blind", result)
        self.assertEqual(result["evolution"]["candidates"], 0)
        self.assertEqual(result["reviewer_tokens"]["total_tokens"], 0)
        self.assertFalse((self.out / self.rid).exists())
        self.assertEqual(len(api.calls), 2)
        raw = (self.out / "results.json").read_text()
        log_raw = (self.out / "logs" / f"{self.rid}.json").read_text()
        self.assertNotIn(KNOWN_TOKEN, raw)
        self.assertNotIn(KNOWN_TOKEN, log_raw)

    def test_cli_blind_rejection_does_not_modify_engineering_acceptance(self):
        api = ScriptedAPI([
            file_blocks(self.files), ANSWER, review_reply("accept"),
            BAD_ANSWER,
        ])
        self.assertEqual(self.cli(api, "--blind-steps", "1"), 0)
        self.assertFalse(api.replies)
        result = self.read("results.json")[self.rid]
        self.assertEqual(result["status"], "passed", result["error"])
        self.assertEqual(result["evolution"]["stop"], "accepted")
        self.assertEqual(result["blind"]["status"], "rejected")
        self.assertEqual(result["blind"]["steps"], 1)
        summary = self.read("summary.json")
        self.assertEqual(summary["blind"]["counts"], {"rejected": 1})
        self.assertEqual(summary["blind"]["step_limit"], 1)
        self.assertEqual(summary["author_tokens"], 25)
        self.assertEqual(summary["trial_solver_tokens"], 25)
        self.assertEqual(summary["reviewer_tokens"], 25)

    def test_retry_after_final_blind_outage_keeps_package_and_author_log(self):
        api = ScriptedAPI([
            file_blocks(self.files), ANSWER, review_reply("accept"),
            '{"command":"true"}',
            synth_env.QuotaExhausted(KNOWN_TOKEN),
        ])
        self.assertEqual(self.cli(api, "--blind-steps", "2"), 3)
        result = self.read("results.json")[self.rid]
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["blind"]["status"], "quota_exhausted")
        self.assertEqual(result["blind"]["steps"], 2)
        self.assertEqual(result["blind"]["tool_calls"], 1)
        self.assertEqual(result["blind"]["tokens"]["total_tokens"], 25)
        self.assertEqual(len(api.calls), 5)
        log_path = self.out / "logs" / f"{self.rid}.json"
        original = read_json(log_path)
        api_retry = ScriptedAPI(['{"command":"pwd"}', '{"command":"ls"}'])
        with patch.object(synth_env, "run_job") as author:
            self.assertEqual(self.cli(api_retry, "--retry-failed"), 0)
            self.assertEqual(self.cli(api_retry, "--retry-failed"), 0)
        author.assert_not_called()
        self.assertEqual(len(api_retry.calls), 2)
        retried = self.read("results.json")[self.rid]
        self.assertEqual(retried["status"], "passed")
        self.assertEqual(retried["blind"]["status"], "budget")
        self.assertEqual(retried["blind"]["steps"], 2)
        self.assertEqual(retried["blind"]["tool_calls"], 2)
        self.assertEqual(retried["initial_sha256"], result["initial_sha256"])
        self.assertEqual(retried["blind_history"], [result["blind"]])
        self.assertEqual(retried["reviewer_tokens"], result["reviewer_tokens"])
        self.assertEqual(retried["trial_solver_tokens"], result["trial_solver_tokens"])
        self.assertNotIn(KNOWN_TOKEN, str(retried))
        self.assertEqual(read_json(log_path)["steps"], original["steps"])
        self.assertEqual(self.read("summary.json")["blind"]["total_tokens"], 75)

    def test_final_solver_sandbox_error_resets_and_continues(self):
        oversized = json.dumps({"command": "python3 -c \"print('x' * 300000)\""})
        api = ScriptedAPI([
            file_blocks(self.files), ANSWER, review_reply("accept"),
            oversized, ANSWER,
        ])
        self.assertEqual(self.cli(api, "--blind-steps", "3"), 0)
        self.assertFalse(api.replies)
        result = self.read("results.json")[self.rid]
        self.assertEqual(result["status"], "passed", result["error"])
        self.assertEqual(result["blind"]["status"], "passed", result["blind"])
        self.assertEqual(result["blind"]["steps"], 2)
        self.assertEqual(result["blind"]["tool_calls"], 1)
        last = api.calls[-1][-1]["content"]
        self.assertIn("sandbox error: sandbox output limit", last)
        self.assertIn("终端已重置", last)
        self.assertNotIn(KNOWN_TOKEN, json.dumps(api.calls, ensure_ascii=False))

    def test_plan_requires_blind_steps_and_legacy_plan_resumes_zero(self):
        api = ScriptedAPI([])
        bad_out = self.root / "bad"
        self.assertEqual(self.cli(api, "--max-evolutions", "3",
                                  "--blind-steps", "0", out=bad_out), 2)
        self.assertFalse((bad_out / "plan.json").exists())
        self.assertEqual(api.calls, [])
        registry = StubRegistry(AGENT_ASSETS)
        registry.fail = Rejected("insufficient environment entries in split")
        out_default = self.root / "defaults"
        self.assertEqual(self.cli(api, "--categories", "pwn", "--per-category", "1",
                                  out=out_default, registry=registry), 0)
        plan = self.read("plan.json", base=out_default)
        self.assertEqual((plan["max_evolutions"], plan["blind_steps"]), (3, 20))
        entry = self.read("results.json", base=out_default)["challenge_900001"]
        self.assertEqual(entry["status"], "skipped_no_environment")
        self.assertEqual(entry["evolution"]["limit"], 3)
        self.assertEqual(entry["reviewer_tokens"]["total_tokens"], 0)
        out_linear = self.root / "linear"
        registry = StubRegistry(AGENT_ASSETS)
        registry.fail = Rejected("insufficient environment entries in split")
        self.assertEqual(self.cli(api, "--categories", "pwn", "--per-category", "1",
                                  "--max-evolutions", "0",
                                  out=out_linear, registry=registry), 0)
        plan = self.read("plan.json", base=out_linear)
        self.assertEqual((plan["max_evolutions"], plan["blind_steps"]), (0, 0))
        entry = self.read("results.json", base=out_linear)["challenge_900001"]
        self.assertNotIn("evolution", entry)
        self.assertNotIn("reviewer_tokens", entry)
        self.assertEqual(self.cli(api, "--max-evolutions", "0",
                                  out=out_default, registry=registry), 2)
        self.assertEqual(self.cli(api, "--blind-steps", "5",
                                  out=out_default, registry=registry), 2)
        self.assertEqual(api.calls, [])
        out_legacy = self.root / "legacy"
        out_legacy.mkdir()
        (out_legacy / "plan.json").write_text('{"jobs":[]}')
        with patch.object(synth_env, "run_job",
                          return_value={"status": "failed"}) as run:
            self.assertEqual(self.cli(api, out=out_legacy), 0)
        ctx = run.call_args.args[1]
        self.assertEqual((ctx["max_evolutions"], ctx["blind_steps"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
