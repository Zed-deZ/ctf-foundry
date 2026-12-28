"""Independent verification for sampler runs and exported SFT datasets.

Checks:
  run:   plan vs tasks/ on disk; task_result vs attempt dirs; records.jsonl
         integrity (sequential ids, raw_request/raw_response, usage and session
         call totals); submission files; saved /case snapshots re-hashed and
         re-graded against the ORIGINAL frozen package verifier; outcome /
         first-pass / status consistency.
  export: schema {task_id, tools, messages, provenance}; message structure
         (system first, assistant last, tool_call pairing); role/tool-set and
         task_id/session_id consistency; outcome vs pool mapping; exact dedupe;
         mixed == union(success, failed); group-level train/val disjointness;
         manifest counts; optional cross-check against the run's records.
  controls (--controls): rebuild each distinct frozen source package (double
         deterministic build), compare initial_sha256, run check_verifier().

Writes a JSON report and exits non-zero when any hard issue is found.
"""
import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
for _entry in (str(ROOT), str(SCRIPTS)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from foundry.challenge import Challenge  # noqa: E402
from foundry.contracts import validate  # noqa: E402
from foundry.files import digest  # noqa: E402

from sft_engine import (GOALS_TOOLS, PLANNER_TOOLS, WORKER_TOOLS,  # noqa: E402
                        load_state)
from sft_export import UnionFind, _task_group_keys, validate_sample  # noqa: E402


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _tool_names(tools):
    names = set()
    if isinstance(tools, list):
        for tool in tools:
            fn = (tool or {}).get("function") if isinstance(tool, dict) else None
            if isinstance(fn, dict) and fn.get("name"):
                names.add(fn["name"])
    return names


ROLE_TOOL_NAMES = {
    "goals": _tool_names(GOALS_TOOLS),
    "planner": _tool_names(PLANNER_TOOLS),
    "worker": _tool_names(WORKER_TOOLS),
}


class Report:
    def __init__(self):
        self.issues = []
        self.warnings = []
        self.stats = Counter()
        self.controls = {}
        self.tasks = {}

    def issue(self, message):
        self.issues.append(message)

    def warn(self, message):
        self.warnings.append(message)

    def task_issue(self, cid, message):
        self.tasks.setdefault(cid, {"issues": [], "warnings": []})["issues"].append(message)
        self.issue("%s: %s" % (cid, message))

    def task_warn(self, cid, message):
        self.tasks.setdefault(cid, {"issues": [], "warnings": []})["warnings"].append(message)
        self.warnings.append("%s: %s" % (cid, message))


def _load_json(path):
    return json.loads(Path(path).read_text())


# ---------------------------------------------------------------- run checks

def check_records(cid, adir, result, report):
    issues = []
    path = adir / "records.jsonl"
    records = []
    if not path.exists():
        return ["missing records.jsonl"], records
    for lineno, line in enumerate(path.read_text().split("\n"), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except Exception as exc:
            issues.append("records.jsonl line %d: invalid JSON: %s" % (lineno, exc))
            continue
        if not isinstance(record, dict):
            issues.append("records.jsonl line %d: not an object" % lineno)
            continue
        records.append(record)
    if len(records) != result.get("llm_calls"):
        issues.append("records=%d != result.llm_calls=%s"
                      % (len(records), result.get("llm_calls")))
    ids = [r.get("id") for r in records]
    if ids != list(range(1, len(records) + 1)):
        issues.append("record ids not sequential 1..N")
    usage_sum = Counter()
    for record in records:
        rid = record.get("id")
        if record.get("status") != "ok":
            issues.append("record %s status=%r" % (rid, record.get("status")))
        if record.get("worker") not in ("goals", "planner", "worker"):
            issues.append("record %s worker=%r" % (rid, record.get("worker")))
        sid = record.get("session_id") or ""
        if not sid.startswith(cid + "-"):
            issues.append("record %s session_id %r lacks cid prefix" % (rid, sid))
        try:
            req = json.loads(record.get("raw_request") or "")
        except Exception as exc:
            issues.append("record %s raw_request invalid JSON: %s" % (rid, exc))
            req = {}
        messages = req.get("messages") if isinstance(req, dict) else None
        if not isinstance(messages, list) or not messages:
            issues.append("record %s raw_request.messages missing" % rid)
        elif messages[0].get("role") != "system":
            issues.append("record %s raw_request starts non-system" % rid)
        if not (record.get("raw_response") or "").strip():
            issues.append("record %s empty raw_response" % rid)
        usage = record.get("usage")
        if not isinstance(usage, dict):
            issues.append("record %s usage missing" % rid)
        else:
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = usage.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    usage_sum[key] += value
            details = usage.get("completion_tokens_details")
            if isinstance(details, dict):
                value = details.get("reasoning_tokens")
                if isinstance(value, int) and not isinstance(value, bool):
                    usage_sum["reasoning_tokens"] += value
    result_usage = result.get("usage")
    if isinstance(result_usage, dict):
        for key in ("prompt_tokens", "completion_tokens", "total_tokens",
                    "reasoning_tokens"):
            want = result_usage.get(key)
            if isinstance(want, int) and not isinstance(want, bool):
                if want != usage_sum.get(key, 0):
                    issues.append("usage %s mismatch: result=%d records=%d"
                                  % (key, want, usage_sum.get(key, 0)))
    sessions = result.get("sessions")
    if not isinstance(sessions, list):
        issues.append("result.sessions missing")
    else:
        calls = 0
        for session in sessions:
            if not isinstance(session, dict):
                issues.append("session entry not object")
                continue
            role = session.get("role")
            sid = session.get("session_id") or ""
            if role not in ("goals", "planner", "worker"):
                issues.append("session role=%r" % role)
            if not sid.startswith(cid + "-"):
                issues.append("session_id %r lacks cid prefix" % sid)
            count = session.get("calls")
            if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
                issues.append("session %s bad calls=%r" % (sid, count))
            else:
                calls += count
        if calls != len(records):
            # A session interrupted by BudgetExceeded (max_total_calls) never
            # appends its summary entry; its calls are still all in records.
            if result.get("stop") == "budget" and calls < len(records):
                report.stats["budget_aborted_sessions"] = \
                    report.stats.get("budget_aborted_sessions", 0) + 1
            else:
                issues.append("session calls sum=%d != records=%d" % (calls, len(records)))
    return issues, records


def check_attempt(cid, idx, adir, result, challenge, report, regrade):
    issues, records = check_records(cid, adir, result, report)
    if result.get("attempt") not in (None, idx):
        issues.append("result.attempt=%r != dir index %d" % (result.get("attempt"), idx))
    outcome = result.get("outcome")
    if outcome not in ("passed", "rejected", "failed", "error", "paused"):
        issues.append("bad outcome=%r" % outcome)
    submitted = bool(result.get("submitted"))
    verdict = result.get("verdict")
    submission_path = adir / "submission.json"
    state_dir = adir / "state"
    submission = None
    if submitted:
        if not submission_path.exists():
            issues.append("submitted but submission.json missing")
        else:
            try:
                submission = _load_json(submission_path)
                if submission != result.get("submission"):
                    issues.append("submission.json != result.submission")
                validate("submission", submission)
            except Exception as exc:
                issues.append("submission invalid: %s" % exc)
        if outcome == "passed":
            if not (isinstance(verdict, dict) and verdict.get("passed") is True):
                issues.append("outcome=passed but verdict.passed != True")
        elif outcome == "rejected":
            if not (isinstance(verdict, dict) and verdict.get("passed") is False):
                issues.append("outcome=rejected but verdict.passed != False")
        elif outcome == "failed":
            issues.append("outcome=failed but submitted=True")
        if state_dir.exists() and result.get("state_saved"):
            try:
                files, _manifest = load_state(state_dir)
                fresh_digest = digest(files)
                if fresh_digest != result.get("state_sha256"):
                    issues.append("saved state digest != result.state_sha256")
                if result.get("state_digest") and fresh_digest != result["state_digest"]:
                    issues.append("saved state digest != result.state_digest")
                if regrade and submission is not None:
                    fresh = challenge.grade(files, submission)
                    report.stats["regraded"] += 1
                    if outcome in ("passed", "rejected"):
                        if bool(fresh.get("passed")) != (outcome == "passed"):
                            issues.append("re-grade disagrees: fresh.passed=%r outcome=%r"
                                          % (fresh.get("passed"), outcome))
                        elif fresh.get("passed"):
                            report.stats["regrade_passed"] += 1
                    else:
                        report.stats["regraded_error_outcome"] += 1
                        report.task_warn(cid, "attempt %d: error outcome re-graded fresh.passed=%r"
                                         % (idx, fresh.get("passed")))
                elif not regrade:
                    report.stats["digest_only"] += 1
            except Exception as exc:
                issues.append("saved state/regrade failed: %s" % exc)
        elif outcome in ("passed", "rejected"):
            issues.append("submitted %s attempt without saved state" % outcome)
        elif state_dir.exists() and not result.get("state_saved"):
            report.warn("%s attempt %d: state dir exists but state_saved false" % (cid, idx))
    else:
        if outcome in ("passed", "rejected"):
            issues.append("outcome=%s without submission" % outcome)
        if state_dir.exists():
            issues.append("unsubmitted attempt has state dir")
    return issues, records


def verify_task(task, run_dir, challenges, report, regrade=True,
                allow_task_errors=False):
    cid = task["id"]
    cid_report = report.tasks.setdefault(cid, {"issues": [], "warnings": []})
    task_dir = run_dir / "tasks" / cid
    if not task_dir.exists():
        report.task_issue(cid, "task dir missing (pending)")
        report.stats["tasks_pending"] += 1
        return None
    task_json_path = task_dir / "task.json"
    if not task_json_path.exists():
        report.task_issue(cid, "task.json missing")
    else:
        try:
            task_meta = _load_json(task_json_path)
            if task_meta.get("id") != cid:
                report.task_issue(cid, "task.json id mismatch")
            if task.get("source_path") and task_meta.get("source_path") != task["source_path"]:
                report.task_issue(cid, "task.json source_path mismatch")
        except Exception as exc:
            report.task_issue(cid, "task.json invalid: %s" % exc)
    result_path = task_dir / "task_result.json"
    if not result_path.exists():
        report.task_issue(cid, "task_result.json missing (pending)")
        report.stats["tasks_pending"] += 1
        return None
    try:
        task_result = _load_json(result_path)
    except Exception as exc:
        report.task_issue(cid, "task_result.json invalid: %s" % exc)
        return None
    status = task_result.get("status")
    report.stats["task_status_" + str(status)] += 1
    if status not in ("passed", "failed", "error"):
        report.task_issue(cid, "bad task status=%r" % status)
    if status == "error":
        detail = task_result.get("error")
        if detail is None:
            attempts = task_result.get("attempts") or []
            detail = next((a.get("error") for a in attempts
                           if a.get("outcome") == "error"), None)
        message = "task status error: %s" % detail
        if allow_task_errors:
            report.task_warn(cid, message)
        else:
            report.task_issue(cid, message)

    build_path = task_dir / "build.json"
    if build_path.exists():
        try:
            build = _load_json(build_path)
            if task.get("initial_sha256") and build.get("initial_sha256") != task["initial_sha256"]:
                report.task_issue(cid, "build.json initial_sha256 mismatch")
            recorded = task_result.get("build")
            if isinstance(recorded, dict) and recorded != build:
                report.task_issue(cid, "task_result.build != build.json")
        except Exception as exc:
            report.task_issue(cid, "build.json invalid: %s" % exc)
    else:
        report.task_issue(cid, "build.json missing")

    attempts_disk = {}
    for adir in sorted(task_dir.glob("attempt_*")):
        try:
            idx = int(adir.name.split("_", 1)[1])
        except ValueError:
            report.task_issue(cid, "bad attempt dir name %s" % adir.name)
            continue
        rpath = adir / "result.json"
        if not rpath.exists():
            report.task_issue(cid, "%s missing result.json" % adir.name)
            continue
        try:
            attempts_disk[idx] = _load_json(rpath)
        except Exception as exc:
            report.task_issue(cid, "%s result.json invalid: %s" % (adir.name, exc))

    expected_k = None
    plan = getattr(report, "plan", None) or {}
    expected_k = plan.get("attempts_k")
    summary_attempts = task_result.get("attempts")
    if not isinstance(summary_attempts, list):
        report.task_issue(cid, "task_result.attempts missing")
        summary_attempts = []
    summary_by_idx = {}
    for item in summary_attempts:
        if isinstance(item, dict) and isinstance(item.get("attempt"), int):
            summary_by_idx[item["attempt"]] = item
    if set(summary_by_idx) != set(attempts_disk):
        report.task_issue(cid, "task_result attempts %s != disk %s"
                          % (sorted(summary_by_idx), sorted(attempts_disk)))
    for idx, item in summary_by_idx.items():
        disk = attempts_disk.get(idx)
        if not disk:
            continue
        for key in ("outcome", "llm_calls"):
            if item.get(key) != disk.get(key):
                report.task_issue(cid, "attempt %d summary %s mismatch" % (idx, key))
        verdict = disk.get("verdict")
        disk_passed = verdict.get("passed") if isinstance(verdict, dict) else None
        if item.get("verdict_passed") != disk_passed:
            report.task_issue(cid, "attempt %d summary verdict_passed mismatch" % idx)

    passed_indices = sorted(i for i, r in attempts_disk.items()
                            if r.get("outcome") == "passed")
    first_pass = task_result.get("first_pass_attempt")
    if status == "passed":
        if len(passed_indices) != 1:
            report.task_issue(cid, "status=passed but passed attempts=%s" % passed_indices)
        elif first_pass != passed_indices[0]:
            report.task_issue(cid, "first_pass_attempt=%r != %s"
                              % (first_pass, passed_indices[0]))
        if first_pass is not None and any(i > first_pass for i in attempts_disk):
            report.task_issue(cid, "attempts recorded after first pass")
    else:
        if passed_indices:
            report.task_issue(cid, "status=%s but passed attempts=%s" % (status, passed_indices))
        if first_pass is not None:
            report.task_issue(cid, "status=%s but first_pass_attempt=%r" % (status, first_pass))
    if status == "failed":
        if not attempts_disk:
            report.task_issue(cid, "status=failed without attempts")
        if expected_k and len(attempts_disk) < expected_k:
            report.task_issue(cid, "status=failed with only %d/%d attempts"
                              % (len(attempts_disk), expected_k))
        for idx, result in attempts_disk.items():
            if result.get("outcome") not in ("rejected", "failed"):
                report.task_issue(cid, "status=failed but attempt %d outcome=%r"
                                  % (idx, result.get("outcome")))

    if not task.get("source_path"):
        report.task_issue(cid, "task entry missing source_path")
        return task_result
    source = task["source_path"]
    if source not in challenges:
        try:
            challenges[source] = Challenge(Path(source))
        except Exception as exc:
            report.task_issue(cid, "cannot open frozen package %s: %s" % (source, exc))
            challenges[source] = None
    challenge = challenges[source]
    for idx in sorted(attempts_disk):
        result = attempts_disk[idx]
        adir = task_dir / ("attempt_%d" % idx)
        if challenge is None:
            continue
        try:
            issues, _records = check_attempt(cid, idx, adir, result, challenge,
                                             report, regrade)
        except Exception as exc:
            issues = ["check_attempt crashed: %s: %s" % (type(exc).__name__, exc)]
        for message in issues:
            report.task_issue(cid, "attempt %d: %s" % (idx, message))
        report.stats["attempts_checked"] += 1
    cid_report["status"] = status
    cid_report["attempts"] = {
        str(i): {"outcome": r.get("outcome"), "llm_calls": r.get("llm_calls")}
        for i, r in sorted(attempts_disk.items())}
    return task_result


# ------------------------------------------------------------- export checks

KEY_FIELDS = ("seed_id", "env_entry_id", "exemplar_id")


def _prov_group_keys(prov):
    keys = []
    for field in KEY_FIELDS:
        value = prov.get(field)
        if value:
            keys.append("%s=%s" % (field, value))
    if not keys:
        keys.append("challenge=%s" % prov.get("challenge_id"))
    return keys


def verify_export(export_dir, run_dir, report, check_run=True):
    manifest_path = export_dir / "manifest.json"
    if not manifest_path.exists():
        report.issue("export manifest missing: %s" % manifest_path)
        return
    try:
        manifest = _load_json(manifest_path)
    except Exception as exc:
        report.issue("export manifest invalid: %s" % exc)
        return
    rows = {}
    for name in ("success", "failed", "mixed"):
        rows[name] = {}
        for split in ("train", "val"):
            path = export_dir / name / (split + ".jsonl")
            entries = []
            if not path.exists():
                report.issue("missing export file %s" % path)
            else:
                for lineno, line in enumerate(path.read_text().split("\n"), 1):
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except Exception as exc:
                        report.issue("%s:%d invalid JSON: %s" % (path.name, lineno, exc))
                        continue
                    if not isinstance(row, dict):
                        report.issue("%s:%d not an object" % (path.name, lineno))
                        continue
                    entries.append(row)
            rows[name][split] = entries
            declared = (((manifest.get("datasets") or {}).get(name) or {})
                        .get(split))
            if declared is not None and declared != len(entries):
                report.issue("manifest %s/%s count %r != file %d"
                             % (name, split, declared, len(entries)))

    # Cross-check against run records when available.
    run_dir_path = Path(run_dir) if run_dir is not None else None
    run_records = {}

    def attempt_records(cid, idx):
        if run_dir_path is None:
            return {}
        key = (cid, idx)
        if key not in run_records:
            path = run_dir_path / "tasks" / cid / ("attempt_%d" % idx) / "records.jsonl"
            index = {}
            if path.exists():
                for line in path.read_text().split("\n"):
                    if not line.strip():
                        continue
                    try:
                        record = json.loads(line)
                    except Exception:
                        continue
                    index[record.get("id")] = record
            run_records[key] = index
        return run_records[key]

    challenge_splits = {}
    group_rows = {"train": [], "val": []}
    uf = UnionFind()
    if run_dir_path is not None:
        plan_path = run_dir_path / "plan.json"
        if plan_path.exists():
            try:
                plan = _load_json(plan_path)
                for task in plan.get("tasks") or []:
                    keys = _task_group_keys(task)
                    for extra in keys[1:]:
                        uf.union(keys[0], extra)
            except Exception as exc:
                report.warn("cannot seed union-find from plan.json: %s" % exc)
    hashes = {}
    task_ids = {}
    for name in ("success", "failed", "mixed"):
        seen_ids = set()
        seen_hash = set()
        for split in ("train", "val"):
            for row in rows[name][split]:
                report.stats["export_rows"] += 1
                info = _check_export_row(name, split, row, report, manifest, run_dir,
                                         attempt_records, check_run)
                if info is None:
                    continue
                task_id = row["task_id"]
                if task_id in seen_ids:
                    report.issue("%s: duplicate task_id %s" % (name, task_id))
                seen_ids.add(task_id)
                digest_value = hashlib.sha256(json.dumps(
                    row.get("messages"), ensure_ascii=False, sort_keys=True).encode()
                ).hexdigest()
                if digest_value in seen_hash:
                    report.issue("%s: duplicate messages hash %s (%s)"
                                 % (name, task_id, digest_value[:12]))
                seen_hash.add(digest_value)
                prov = row["provenance"]
                cid = prov.get("challenge_id")
                previous = challenge_splits.setdefault(cid, split)
                if previous != split:
                    report.issue("%s: challenge %s split %s vs %s"
                                 % (name, cid, previous, split))
                keys = _prov_group_keys(prov)
                for extra in keys[1:]:
                    uf.union(keys[0], extra)
                info["group_key"] = keys[0]
                info["challenge_id"] = cid
                if split in group_rows:
                    group_rows[split].append(info)
        hashes[name] = seen_hash
        task_ids[name] = seen_ids

    # Group-level split disjointness.
    def group_of(info):
        return uf.group(info["group_key"])

    train_groups = {group_of(i) for i in group_rows["train"]}
    val_groups = {group_of(i) for i in group_rows["val"]}
    overlap = train_groups & val_groups
    if overlap:
        report.issue("train/val group overlap: %s" % sorted(overlap)[:10])
    report.stats["export_groups_train"] = len(train_groups)
    report.stats["export_groups_val"] = len(val_groups)

    # mixed = exact deduped union of success and failed (cross-pool dedupe by messages).
    if hashes["mixed"] != (hashes["success"] | hashes["failed"]):
        missing = (hashes["success"] | hashes["failed"]) - hashes["mixed"]
        extra = hashes["mixed"] - (hashes["success"] | hashes["failed"])
        report.issue("mixed messages != success|failed union: missing=%d extra=%d"
                     % (len(missing), len(extra)))

    # Manifest totals sanity.
    totals = manifest.get("totals") or {}
    for key, name in (("success_samples", "success"), ("failed_samples", "failed"),
                      ("mixed_samples", "mixed")):
        if totals.get(key) is not None:
            actual = sum(len(rows[name][s]) for s in ("train", "val"))
            if totals[key] != actual:
                report.issue("manifest totals.%s=%r != %d" % (key, totals[key], actual))
    declared_val = totals.get("val_groups")
    if isinstance(declared_val, list):
        if set(declared_val) != val_groups:
            report.issue("manifest val_groups mismatch")


def _check_export_row(name, split, row, report, manifest, run_dir,
                      attempt_records, check_run):
    task_id = row.get("task_id")
    label = "%s/%s/%s" % (name, split, task_id)
    issues = []
    if not isinstance(task_id, str) or not task_id:
        report.issue("%s: missing task_id" % label)
        return None
    extra_keys = set(row) - {"task_id", "tools", "messages", "provenance"}
    missing_keys = {"task_id", "tools", "messages", "provenance"} - set(row)
    if missing_keys:
        report.issue("%s: missing keys %s" % (label, sorted(missing_keys)))
    if extra_keys:
        report.issue("%s: unexpected keys %s" % (label, sorted(extra_keys)))
    messages = row.get("messages")
    tools = row.get("tools")
    prov = row.get("provenance")
    if not isinstance(messages, list) or not isinstance(tools, list) \
            or not isinstance(prov, dict):
        report.issue("%s: bad field types" % label)
        return None
    for message in messages:
        if not isinstance(message, dict):
            report.issue("%s: non-object message" % label)
            return None
    for message_issue in validate_sample(row):
        report.issue("%s: %s" % (label, message_issue))
    if len(messages) >= 2 and messages[1].get("role") != "user":
        report.issue("%s: second message is not user" % label)
    if not messages[-1].get("content"):
        report.issue("%s: final assistant content empty" % label)
    role = prov.get("role")
    if role not in ROLE_TOOL_NAMES:
        report.issue("%s: bad provenance.role=%r" % (label, role))
        return None
    if prov.get("split") != split:
        report.issue("%s: provenance.split=%r != %s" % (label, prov.get("split"), split))
    required_prov = ("source", "challenge_id", "category", "attempt", "outcome",
                     "role", "session_id", "model", "record_ids", "last_record_id",
                     "finish_reason", "message_count", "tool_call_count", "split")
    for key in required_prov:
        if key not in prov:
            report.issue("%s: provenance missing %s" % (label, key))
    cid = prov.get("challenge_id")
    if not isinstance(cid, str) or not cid:
        report.issue("%s: bad challenge_id" % label)
        return None
    if not isinstance(prov.get("attempt"), int) or isinstance(prov.get("attempt"), bool):
        report.issue("%s: bad provenance.attempt" % label)
        return None
    attempt = prov["attempt"]
    outcome = prov.get("outcome")
    if name == "success" and outcome != "passed":
        report.issue("%s: success pool outcome=%r" % (label, outcome))
    if name == "failed" and outcome not in ("rejected", "failed", "error"):
        report.issue("%s: failed pool outcome=%r" % (label, outcome))
    if name == "mixed" and outcome not in ("passed", "rejected", "failed", "error"):
        report.issue("%s: mixed pool outcome=%r" % (label, outcome))
    if outcome == "passed" and prov.get("verdict_passed") is not True:
        report.issue("%s: outcome passed but verdict_passed=%r"
                     % (label, prov.get("verdict_passed")))
    if outcome == "rejected" and prov.get("verdict_passed") is not False:
        report.issue("%s: outcome rejected but verdict_passed=%r"
                     % (label, prov.get("verdict_passed")))
    if outcome in ("rejected", "failed") and not prov.get("failure_reason"):
        report.issue("%s: failed outcome without failure_reason" % label)
    if prov.get("failure_reason") == "passed":
        report.issue("%s: failure_reason=passed" % label)

    if prov.get("message_count") != len(messages):
        report.issue("%s: message_count mismatch" % label)
    assistant_turns = [m for m in messages if m.get("role") == "assistant"]
    tool_calls = sum(len(m.get("tool_calls") or []) for m in assistant_turns)
    if prov.get("tool_call_count") != tool_calls:
        report.issue("%s: tool_call_count mismatch" % label)
    reasoning_turns = sum(1 for m in assistant_turns if m.get("reasoning_content"))
    if prov.get("reasoning_turns") is not None \
            and prov.get("reasoning_turns") != reasoning_turns:
        report.issue("%s: reasoning_turns mismatch" % label)
    finish = prov.get("finish_reason")
    if finish in ("tool_calls", "length", "max_tokens"):
        report.issue("%s: unresolved/truncated finish_reason=%r" % (label, finish))
    record_ids = prov.get("record_ids")
    if not isinstance(record_ids, list) or not record_ids:
        report.issue("%s: bad record_ids" % label)
    elif prov.get("last_record_id") != max(record_ids):
        report.issue("%s: last_record_id != max(record_ids)" % label)

    # task_id / session_id conventions.
    base = "ctf-env1-%s-a%d" % (cid, attempt)
    if not task_id.startswith(base):
        report.issue("%s: task_id lacks prefix %s" % (label, base))
    session_id = prov.get("session_id") or ""
    if role == "goals":
        expected_tid = base + "-goals"
        if task_id != expected_tid:
            report.issue("%s: goals task_id should be %s" % (label, expected_tid))
        if session_id != cid + "-goals":
            report.issue("%s: goals session_id=%r" % (label, session_id))
    elif role == "planner":
        round_no = prov.get("round")
        if not isinstance(round_no, int) or round_no < 1:
            report.issue("%s: planner round=%r" % (label, round_no))
        else:
            expected_tid = base + ("-planner-round-%d" % round_no)
            if task_id != expected_tid:
                report.issue("%s: planner task_id should be %s" % (label, expected_tid))
            if session_id != "%s-planner-round-%d" % (cid, round_no):
                report.issue("%s: planner session_id=%r" % (label, session_id))
    elif role == "worker":
        if not session_id.startswith(cid + "-worker-i"):
            report.issue("%s: worker session_id=%r" % (label, session_id))
        suffix = session_id.split("-worker-i", 1)[-1]
        if not task_id.endswith("-i" + suffix):
            report.issue("%s: worker task_id suffix != -i%s" % (label, suffix))

    # Tool list and role tool usage.
    declared = _tool_names(tools)
    if declared != ROLE_TOOL_NAMES[role]:
        report.issue("%s: tools set mismatch for %s: %s vs %s"
                     % (label, role, sorted(declared), sorted(ROLE_TOOL_NAMES[role])))
    for tool in tools:
        fn = (tool or {}).get("function") if isinstance(tool, dict) else None
        if not isinstance(tool, dict) or tool.get("type") != "function" \
                or not isinstance(fn, dict) or not fn.get("name") \
                or not isinstance(fn.get("parameters"), dict):
            report.issue("%s: malformed tool definition" % label)
            break
    for message in assistant_turns:
        for call in message.get("tool_calls") or []:
            fn = call.get("function") or {}
            if fn.get("name") not in declared:
                report.issue("%s: tool_call %r not in tools list"
                             % (label, fn.get("name")))
            try:
                json.loads(fn.get("arguments") or "{}")
            except Exception:
                report.stats["export_malformed_tool_args"] += 1
                report.warn("%s: malformed tool_call arguments" % label)

    info = {"task_id": task_id, "challenge_id": cid,
            "session_id": session_id, "role": role, "record_ids": record_ids}

    if check_run and run_dir is not None:
        result = None
        key = (cid, attempt)
        try:
            result_path = run_dir / "tasks" / cid / ("attempt_%d" % attempt) / "result.json"
            if result_path.exists():
                result = _load_json(result_path)
        except Exception:
            result = None
        if result is None:
            report.issue("%s: attempt result.json missing in run" % label)
        else:
            if result.get("outcome") != outcome:
                report.issue("%s: provenance outcome=%r vs run=%r"
                             % (label, outcome, result.get("outcome")))
            verdict = result.get("verdict")
            run_passed = verdict.get("passed") if isinstance(verdict, dict) else None
            if prov.get("verdict_passed") != run_passed:
                report.issue("%s: provenance verdict_passed=%r vs run=%r"
                             % (label, prov.get("verdict_passed"), run_passed))
            if isinstance(record_ids, list) and record_ids:
                index = attempt_records(cid, attempt)
                if not index:
                    report.issue("%s: missing attempt records.jsonl" % label)
                for rid in record_ids:
                    record = index.get(rid)
                    if record is None:
                        report.issue("%s: record id %r not in run records" % (label, rid))
                        break
                    if record.get("worker") != role:
                        report.issue("%s: record %r worker=%r != role %r"
                                     % (label, rid, record.get("worker"), role))
                        break
    return info


# ------------------------------------------------------------------ controls

def run_controls(tasks, challenges, report, limit=0):
    cache = {}
    selected = tasks[:limit] if limit else tasks
    for task in selected:
        cid = task["id"]
        source = task.get("source_path")
        if not source or not Path(source).exists():
            report.task_issue(cid, "controls: source package missing")
            continue
        if source not in challenges:
            try:
                challenges[source] = Challenge(Path(source))
            except Exception as exc:
                report.task_issue(cid, "controls: open failed: %s" % exc)
                continue
        if source not in cache:
            challenge = challenges[source]
            try:
                build_report = challenge.build()
                controls = challenge.check_verifier()
                cache[source] = {"build": build_report, "controls": controls}
                report.stats["controls_built"] += 1
            except Exception as exc:
                cache[source] = {"error": "%s: %s" % (type(exc).__name__, exc)}
                report.task_issue(cid, "controls: build/check failed: %s"
                                  % cache[source]["error"])
                continue
        entry = cache[source]
        if "error" in entry:
            report.task_issue(cid, "controls: source previously failed")
            continue
        initial = entry["build"].get("initial_sha256")
        if task.get("initial_sha256") and initial != task["initial_sha256"]:
            report.task_issue(cid, "controls: initial_sha256 mismatch %s != %s"
                              % (initial, task["initial_sha256"]))
        report.controls[cid] = entry
    report.stats["controls_packages"] = len(cache)


# ---------------------------------------------------------------------- main

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, help="sampler output directory")
    parser.add_argument("--export", default="", help="export directory (default: <run>/export if present)")
    parser.add_argument("--no-export", action="store_true")
    parser.add_argument("--report", default="", help="report path (default: <run>/verify_report.json)")
    parser.add_argument("--task-ids", default="", help="comma separated subset")
    parser.add_argument("--no-regrade", action="store_true",
                        help="verify saved state digests but skip re-grading")
    parser.add_argument("--controls", action="store_true",
                        help="rebuild frozen source packages and run verifier controls")
    parser.add_argument("--controls-limit", type=int, default=0)
    parser.add_argument("--allow-pending", action="store_true")
    parser.add_argument("--allow-task-errors", action="store_true")
    arguments = parser.parse_args()

    run_dir = Path(arguments.run)
    if not run_dir.is_absolute():
        run_dir = ROOT / run_dir
    if not run_dir.exists():
        raise SystemExit("run dir missing: %s" % run_dir)
    plan_path = run_dir / "plan.json"
    plan = _load_json(plan_path) if plan_path.exists() else {}
    tasks = plan.get("tasks") or []
    if arguments.task_ids:
        wanted = set(arguments.task_ids.split(","))
        tasks = [t for t in tasks if t.get("id") in wanted]

    report = Report()
    report.plan = plan
    if not plan:
        report.issue("plan.json missing or empty")
    if plan and plan.get("attempts_k") is None:
        report.warn("plan.json has no attempts_k (older run)")
    results = {}
    results_path = run_dir / "results.json"
    if results_path.exists():
        try:
            results = _load_json(results_path)
            planned_ids = {t["id"] for t in tasks}
            missing = [cid for cid in planned_ids if cid not in results]
            if missing:
                report.stats["results_missing"] = len(missing)
        except Exception as exc:
            report.issue("results.json invalid: %s" % exc)
    else:
        report.warn("results.json missing (sampler may have paused before first task)")

    challenges = {}
    for task in tasks:
        task_result = verify_task(task, run_dir, challenges, report,
                                  regrade=not arguments.no_regrade,
                                  allow_task_errors=arguments.allow_task_errors)
        entry = results.get(task["id"])
        if task_result is not None and isinstance(entry, dict):
            if entry.get("status") != task_result.get("status"):
                report.task_issue(task["id"], "results.json status=%r != task_result=%r"
                                  % (entry.get("status"), task_result.get("status")))
            if entry.get("first_pass_attempt") != task_result.get("first_pass_attempt"):
                report.task_issue(task["id"], "results.json first_pass_attempt mismatch")
            r_attempts = {a.get("attempt"): a.get("outcome")
                          for a in entry.get("attempts") or [] if isinstance(a, dict)}
            t_attempts = {a.get("attempt"): a.get("outcome")
                          for a in task_result.get("attempts") or [] if isinstance(a, dict)}
            if r_attempts != t_attempts:
                report.task_issue(task["id"], "results.json attempts != task_result attempts")

    pending = report.stats.get("tasks_pending", 0)
    export_dir = None
    if not arguments.no_export:
        if arguments.export:
            export_dir = Path(arguments.export)
            if not export_dir.is_absolute():
                export_dir = ROOT / export_dir
        elif (run_dir / "export" / "manifest.json").exists():
            export_dir = run_dir / "export"
    if export_dir is not None:
        verify_export(export_dir, run_dir, report, check_run=True)

    if arguments.controls:
        run_controls(tasks, challenges, report, limit=arguments.controls_limit)

    if pending and arguments.allow_pending:
        # Strip pending issues recorded above from hard issues.
        report.issues = [m for m in report.issues if "(pending)" not in m]
        for cid, info in report.tasks.items():
            info["issues"] = [m for m in info["issues"] if "(pending)" not in m]

    report_path = Path(arguments.report) if arguments.report else run_dir / "verify_report.json"
    if not report_path.is_absolute():
        report_path = ROOT / report_path
    payload = {
        "generated_at": _now(),
        "run": str(run_dir),
        "export": str(export_dir) if export_dir is not None else None,
        "ok": not report.issues,
        "issues": report.issues[:500],
        "issue_count": len(report.issues),
        "warnings": report.warnings[:200],
        "warning_count": len(report.warnings),
        "stats": dict(report.stats),
        "tasks": report.tasks if len(report.tasks) <= 200 else {
            cid: info for cid, info in list(report.tasks.items())[:200]},
        "controls": report.controls,
    }
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
    print("=== SFT verify ===")
    print("ok: %s | issues: %d | warnings: %d"
          % (payload["ok"], payload["issue_count"], payload["warning_count"]))
    print("stats: %s" % json.dumps(dict(report.stats), ensure_ascii=False))
    for message in report.issues[:30]:
        print("ISSUE:", message)
    if len(report.issues) > 30:
        print("... %d more issues in report" % (len(report.issues) - 30))
    for message in report.warnings[:10]:
        print("WARN:", message)
    print("report:", report_path)
    if report.issues:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
