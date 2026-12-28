"""Build SFT datasets from the ARTEX-style sampler output.

Mirrors artex-lab-sft/build_sft_bulk.py conventions:
  - one sample per session = last ok record raw_request.messages + final
    assistant turn parsed from that record's SSE (reasoning_content/content/
    tool_calls + finish_reason); prior assistant turns are enriched with their
    reasoning_content from per-call SSE when the request history omitted it
  - roles goals/planner/worker all included; provenance.role labels them
  - drop sessions with no ok record / empty trajectory / unresolved final turn
    (finish_reason == tool_calls)
  - exact sha256(messages) dedupe
  - group split (seed_id / env_entry_id / exemplar_id union-find) so variants
    of the same task never cross train/val

Outputs (three parallel datasets for the ablation):
  <out>/success/{train,val}.jsonl   only the first passing attempt per task
  <out>/failed/{train,val}.jsonl    all rejected/unsubmitted attempts
  <out>/mixed/{train,val}.jsonl     union of success and failed
  <out>/manifest.json
"""
import argparse
import hashlib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
for _entry in (str(ROOT), str(SCRIPTS)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from sft_client import parse_sse_assistant  # noqa: E402


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# Lightweight token-count heuristic (no tokenizer dependency): whitespace+ASCII
# word chunk = 1, 1-3 digit group = 1, CJK char = 1.5, other punctuation = 1.
_EST_TOK_RE = re.compile(
    r"\s?[A-Za-z]+|\d{1,3}|[\u4e00-\u9fff]|[^\sA-Za-z\d\u4e00-\u9fff]")


def estimate_text_tokens(text):
    ascii_chunks = cjk_chars = 0
    for match in _EST_TOK_RE.findall(text or ""):
        if "\u4e00" <= match[0] <= "\u9fff":
            cjk_chars += 1
        else:
            ascii_chunks += 1
    return int(ascii_chunks + 1.5 * cjk_chars)


def estimate_row_tokens(sample):
    total = 0
    for message in sample.get("messages") or []:
        total += estimate_text_tokens(
            (message.get("content") or "")
            + json.dumps(message.get("tool_calls") or [], ensure_ascii=False)
            + (message.get("reasoning_content") or ""))
    return total


def load_json(value):
    return json.loads(value) if isinstance(value, str) else value


def is_currentDate_reminder(message):
    if not isinstance(message, dict) or message.get("role") != "user":
        return False
    content = message.get("content")
    content = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    return "system-reminder" in content and "currentDate" in content


def intent_suffix(role, session_id):
    if role == "worker":
        import re
        match = re.search(r"-i(\d+)$", session_id or "")
        return "-i%s" % match.group(1) if match else "-%s" % (session_id or "worker")
    return ""


def _parse_assistant(record):
    return parse_sse_assistant(record.get("raw_response") or "")


def split_conversations(records):
    """Split one (worker, session_id) stream into complete conversations.

    The planner reuses one session_id across rounds but starts a fresh message
    window every round; a round ends with an assistant turn that has no tool
    calls (mirrors ARTEX production/audit.py split_rounds). Worker/goals
    sessions produce a single segment. A trailing segment cut off by a call
    budget ends with tool calls and is dropped later by reconstruct().
    """
    records = sorted(records, key=lambda r: r.get("id", 0))
    segments, current = [], []
    for record in records:
        current.append(record)
        if not (record.get("tools_used") or []):
            segments.append(current)
            current = []
    if current:
        segments.append(current)
    return segments


def reconstruct(records):
    """Return (session_dict, None) or (None, drop_reason)."""
    records = sorted(records, key=lambda r: r.get("id", 0))
    ok = [r for r in records if r.get("status") == "ok"]
    if not ok:
        return None, "no_ok"
    last = ok[-1]
    request = load_json(last["raw_request"])
    messages = list(request.get("messages") or [])
    tools = request.get("tools") or []
    parsed = []
    for record in ok:
        try:
            parsed.append(_parse_assistant(record))
        except Exception:
            parsed.append(None)
    # Any truncated intermediate call can carry broken tool arguments.
    if any(item is not None and item[1] in ("length", "max_tokens") for item in parsed):
        return None, "truncated"
    final_msg, finish, _usage, _ids, _models = _parse_assistant(last)
    # Enrich prior assistant turns with reasoning_content from per-call SSE.
    history_assistants = [m for m in messages if isinstance(m, dict)
                          and m.get("role") == "assistant"]
    if (len(parsed) == len(history_assistants) + 1
            and all(item is not None for item in parsed)):
        enriched = []
        index = 0
        for message in messages:
            if isinstance(message, dict) and message.get("role") == "assistant":
                parsed_msg = parsed[index][0]
                index += 1
                copy_msg = dict(message)
                if copy_msg.get("content") is None:
                    copy_msg["content"] = parsed_msg.get("content") or ""
                if "content" not in copy_msg:
                    copy_msg["content"] = parsed_msg.get("content") or ""
                if not copy_msg.get("reasoning_content") and parsed_msg.get("reasoning_content"):
                    copy_msg["reasoning_content"] = parsed_msg["reasoning_content"]
                enriched.append(copy_msg)
            else:
                enriched.append(message)
        messages = enriched
    # Quality filters
    history_tc = sum(len(m.get("tool_calls") or []) for m in messages
                     if isinstance(m, dict))
    total_tc = history_tc + len(final_msg.get("tool_calls") or [])
    if total_tc == 0 and not final_msg.get("content"):
        return None, "empty"
    if finish == "tool_calls" or final_msg.get("tool_calls"):
        return None, "unresolved"
    if finish not in ("stop", "end_turn"):
        return None, "unresolved"
    if not str(final_msg.get("content") or "").strip():
        return None, "empty_final"
    messages = [m for m in messages if not is_currentDate_reminder(m)]
    messages.append(final_msg)
    return {"messages": messages, "tools": tools, "finish": finish,
            "last": last, "ok_ids": [r["id"] for r in ok]}, None


def validate_sample(record):
    messages = record.get("messages") or []
    issues = []
    if not messages or messages[0].get("role") != "system":
        issues.append("首条非 system")
    if not messages or messages[-1].get("role") != "assistant":
        issues.append("末条非 assistant")
    declared = {(t.get("function") or {}).get("name") for t in record.get("tools") or []}
    pending = set()
    for message in messages:
        role = message.get("role")
        if role == "assistant":
            if pending:
                issues.append("assistant 前仍有未应答 tool_call: %s" % sorted(pending))
            for call in message.get("tool_calls") or []:
                call_id = call.get("id")
                fn_name = (call.get("function") or {}).get("name")
                if fn_name not in declared:
                    issues.append("tool_call %r not in tools list" % fn_name)
                try:
                    json.loads((call.get("function") or {}).get("arguments") or "{}")
                except Exception:
                    issues.append("tool_call %r 的 arguments 不是合法 JSON" % call_id)
                if not call_id:
                    issues.append("assistant tool_call 缺少 id")
                elif call_id in pending:
                    issues.append("重复 tool_call id: %s" % call_id)
                else:
                    pending.add(call_id)
        if role == "tool":
            call_id = message.get("tool_call_id")
            if call_id not in pending:
                issues.append("tool_call_id 无对应调用: %s" % call_id)
            else:
                pending.remove(call_id)
    if pending:
        issues.append("末尾存在未应答 tool_call: %s" % sorted(pending))
    return issues


def _task_group_keys(task):
    keys = []
    for field in ("seed_id", "env_entry_id", "exemplar_id"):
        value = task.get(field)
        if value:
            keys.append("%s=%s" % (field, value))
    if not keys:
        keys.append("challenge=%s" % task.get("id"))
    return keys


class UnionFind:
    def __init__(self):
        self.parent = {}

    def find(self, item):
        parent = self.parent.setdefault(item, item)
        if parent != item:
            self.parent[item] = self.find(parent)
        return self.parent[item]

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb

    def group(self, key):
        return self.find(key)


def choose_val_groups(group_sizes, group_categories, seed, val_frac):
    groups = sorted(group_sizes)
    if len(groups) <= 1:
        return set()
    total = sum(group_sizes.values())
    target = max(1, round(total * val_frac))
    all_categories = set()
    for cats in group_categories.values():
        all_categories |= cats
    rng = random.Random(seed)
    max_k = max(1, min(len(groups) - 1, max(1, round(len(groups) * val_frac) + 3)))
    best = None
    for _ in range(20000):
        k = rng.randint(1, max_k)
        combo = tuple(sorted(rng.sample(groups, k)))
        size = sum(group_sizes[g] for g in combo)
        cats = set()
        for g in combo:
            cats |= group_categories[g]
        cand = (abs(size - target), -len(cats), -len(combo), combo)
        if best is None or cand < best:
            best = cand
    return set(best[3])


def role_counts(records):
    return dict(Counter(r["provenance"]["role"] for r in records))


def category_counts(records):
    return dict(Counter(r["provenance"]["category"] for r in records))


def reasoning_stats(records):
    assistant_total, reasoning_assistant, rows_with = 0, 0, 0
    tool_calls = 0
    for record in records:
        found = False
        for message in record["messages"]:
            if message.get("role") == "assistant":
                assistant_total += 1
                tool_calls += len(message.get("tool_calls") or [])
                if message.get("reasoning_content"):
                    reasoning_assistant += 1
                    found = True
        rows_with += 1 if found else 0
    return {"assistant_turns": assistant_total, "reasoning_turns": reasoning_assistant,
            "rows_with_reasoning": rows_with, "tool_calls": tool_calls}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, help="sampler output directory")
    parser.add_argument("--out", default="", help="export directory (default: <run>/export)")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--val-frac", type=float, default=0.10)
    parser.add_argument("--include-error", action="store_true",
                        help="also include infra-error attempts in the failed set")
    parser.add_argument("--max-row-tokens", type=int, default=0,
                        help="opt-in: drop rows whose estimated token length "
                             "exceeds this limit (0 = disabled)")
    arguments = parser.parse_args()

    run_dir = Path(arguments.run)
    if not run_dir.is_absolute():
        run_dir = ROOT / run_dir
    out_dir = Path(arguments.out) if arguments.out else run_dir / "export"
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    plan_path = run_dir / "plan.json"
    plan = json.loads(plan_path.read_text()) if plan_path.exists() else {}
    tasks_by_id = {t["id"]: t for t in plan.get("tasks", [])}
    model = plan.get("model", "")

    union = UnionFind()
    for task in tasks_by_id.values():
        keys = _task_group_keys(task)
        for key in keys[1:]:
            union.union(keys[0], key)

    def group_of(task_id):
        task = tasks_by_id.get(task_id) or {}
        return union.group(_task_group_keys(task)[0])

    pools = {"success": [], "failed": [], "mixed": []}
    dropped = Counter()
    dup_dropped = Counter()
    seen_hash = {"success": set(), "failed": set(), "mixed": set()}
    invalid = []
    attempt_stats = Counter()
    excluded_errors = 0
    success_tasks = set()
    tasks_dir = run_dir / "tasks"
    samples_by_task = defaultdict(list)

    def add_sample(pool_name, sample):
        digest = hashlib.sha256(json.dumps(sample["messages"], ensure_ascii=False,
                                           sort_keys=True).encode()).hexdigest()
        if digest in seen_hash[pool_name]:
            dup_dropped[pool_name] += 1
            return
        seen_hash[pool_name].add(digest)
        issues = validate_sample(sample)
        if issues:
            invalid.append({"task_id": sample["task_id"], "issues": issues})
            dropped["invalid_" + pool_name] += 1
            return
        pools[pool_name].append(sample)

    for task_dir in sorted(tasks_dir.glob("challenge_*")):
        if not task_dir.is_dir():
            continue
        task_meta = {}
        task_json = task_dir / "task.json"
        if task_json.exists():
            task_meta = json.loads(task_json.read_text())
        cid = task_meta.get("id") or task_dir.name
        task = tasks_by_id.get(cid, task_meta)
        if cid not in tasks_by_id:
            tasks_by_id[cid] = task
            keys = _task_group_keys(task)
            for key in keys[1:]:
                union.union(keys[0], key)
        attempts = []
        for adir in task_dir.glob("attempt_*"):
            try:
                idx = int(adir.name.split("_", 1)[1])
            except ValueError:
                continue
            result_path = adir / "result.json"
            records_path = adir / "records.jsonl"
            if not result_path.exists() or not records_path.exists():
                continue
            attempts.append((idx, adir, json.loads(result_path.read_text())))
        attempts.sort(key=lambda item: item[0])
        for idx, adir, result in attempts:
            outcome = result.get("outcome")
            attempt_stats[outcome] += 1
            if outcome == "passed":
                if cid in success_tasks:
                    continue  # only the first passing attempt per task
                success_tasks.add(cid)
                pool_name = "success"
            elif outcome in ("rejected", "failed"):
                pool_name = "failed"
            elif arguments.include_error and outcome == "error":
                pool_name = "failed"
            else:
                excluded_errors += 1
                continue
            records = []
            for line in (adir / "records.jsonl").read_text().split("\n"):
                if line.strip():
                    records.append(json.loads(line))
            by_session = defaultdict(list)
            for record in records:
                by_session[(record.get("worker"), record.get("session_id"))].append(record)
            ordered = sorted(by_session.items(),
                             key=lambda item: min(r.get("id", 0) for r in item[1]))
            for (role, session_id), session_records in ordered:
                segments = split_conversations(session_records)
                base_id = "ctf-env1-%s-a%d" % (cid, idx)
                for seg_idx, segment in enumerate(segments, 1):
                    if role == "worker":
                        seg_sid = session_id
                        suffix = intent_suffix(role, session_id)
                    elif role == "planner":
                        seg_sid = "%s-round-%d" % (session_id, seg_idx)
                        suffix = "-planner-round-%d" % seg_idx
                    else:
                        seg_sid = session_id if len(segments) == 1 else \
                            "%s-round-%d" % (session_id, seg_idx)
                        suffix = "-%s" % role if len(segments) == 1 else \
                            "-%s-round-%d" % (role, seg_idx)
                    built, reason = reconstruct(segment)
                    if built is None:
                        dropped[reason] += 1
                        continue
                    last = built["last"]
                    messages = built["messages"]
                    finish = built["finish"]
                    tool_calls = sum(len(m.get("tool_calls") or []) for m in messages)
                    reasoning_turns = sum(1 for m in messages
                                          if m.get("role") == "assistant"
                                          and m.get("reasoning_content"))
                    provenance = {
                        "source": "ctf_foundry env-v1 ARTEX-style multi-role sampler",
                        "challenge_id": cid,
                        "category": task.get("category") or task_meta.get("category"),
                        "source_run": task.get("source_run"),
                        "seed_id": task.get("seed_id"),
                        "env_entry_id": task.get("env_entry_id"),
                        "exemplar_id": task.get("exemplar_id"),
                        "mechanism_family": task.get("mechanism_family"),
                        "blind_status": task.get("blind_status"),
                        "attempt": idx,
                        "outcome": outcome,
                        "failure_reason": result.get("stop") if pool_name == "failed" else None,
                        "verdict_passed": (result.get("verdict") or {}).get("passed")
                        if isinstance(result.get("verdict"), dict) else None,
                        "role": role,
                        "session_id": seg_sid,
                        "round": seg_idx if role == "planner" else None,
                        "model": last.get("model") or model,
                        "record_ids": built["ok_ids"],
                        "last_record_id": last.get("id"),
                        "finish_reason": finish,
                        "message_count": len(messages),
                        "tool_call_count": tool_calls,
                        "reasoning_turns": reasoning_turns,
                        "split": None,
                    }
                    sample = {
                        "task_id": base_id + suffix,
                        "tools": built["tools"],
                        "messages": messages,
                        "provenance": provenance,
                    }
                    add_sample(pool_name, sample)
                    samples_by_task[cid].append(sample)

    # Mixed = deduped union of success and failed pools (no extra copies).
    for sample in pools["success"] + pools["failed"]:
        digest = hashlib.sha256(json.dumps(sample["messages"], ensure_ascii=False,
                                           sort_keys=True).encode()).hexdigest()
        if digest in seen_hash["mixed"]:
            dup_dropped["mixed"] += 1
            continue
        seen_hash["mixed"].add(digest)
        pools["mixed"].append(sample)

    # Group-level train/val split shared across all three datasets.
    group_sizes = Counter()
    group_categories = defaultdict(set)
    for sample in pools["mixed"]:
        group = group_of(sample["provenance"]["challenge_id"])
        group_sizes[group] += 1
        category = sample["provenance"].get("category")
        if category:
            group_categories[group].add(category)
    val_groups = choose_val_groups(group_sizes, group_categories,
                                   arguments.seed, arguments.val_frac)
    for name in ("success", "failed", "mixed"):
        for sample in pools[name]:
            group = group_of(sample["provenance"]["challenge_id"])
            sample["provenance"]["split"] = "val" if group in val_groups else "train"

    length_filter = None
    if arguments.max_row_tokens > 0:
        limit = arguments.max_row_tokens
        length_dropped = Counter()
        for name in ("success", "failed", "mixed"):
            kept = []
            for sample in pools[name]:
                if estimate_row_tokens(sample) > limit:
                    length_dropped[name] += 1
                    continue
                kept.append(sample)
            pools[name] = kept
        # Recompute group bookkeeping over kept rows; splits stay as assigned.
        group_sizes = Counter()
        group_categories = defaultdict(set)
        for sample in pools["mixed"]:
            group = group_of(sample["provenance"]["challenge_id"])
            group_sizes[group] += 1
            category = sample["provenance"].get("category")
            if category:
                group_categories[group].add(category)
        val_groups = {group_of(sample["provenance"]["challenge_id"])
                      for sample in pools["mixed"]
                      if sample["provenance"]["split"] == "val"}
        length_filter = {
            "max_row_tokens": limit,
            "estimator": "regex heuristic (ASCII word/1-3 digits = 1, CJK = 1.5, "
                         "punct = 1) over content + tool_calls + reasoning_content; "
                         "tools schema excluded; approx +-15% of real tokenizer",
            "dropped": dict(length_dropped),
        }

    datasets = {}
    for name in ("success", "failed", "mixed"):
        samples = pools[name]
        train = [s for s in samples if s["provenance"]["split"] == "train"]
        val = [s for s in samples if s["provenance"]["split"] == "val"]
        dataset_dir = out_dir / name
        dataset_dir.mkdir(parents=True, exist_ok=True)
        (dataset_dir / "train.jsonl").write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in train),
            encoding="utf-8")
        (dataset_dir / "val.jsonl").write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in val),
            encoding="utf-8")
        datasets[name] = {
            "train": len(train), "val": len(val),
            "by_role": role_counts(samples),
            "by_category": category_counts(samples),
            "train_by_role": role_counts(train),
            "val_by_role": role_counts(val),
            "train_by_category": category_counts(train),
            "val_by_category": category_counts(val),
            "reasoning": reasoning_stats(samples),
            "sessions_per_task_mean": round(
                len(samples) / max(1, len({s["provenance"]["challenge_id"]
                                           for s in samples})), 2) if samples else 0,
        }

    task_ids_in_samples = sorted({s["provenance"]["challenge_id"]
                                  for s in pools["mixed"]})
    manifest = {
        "spec": {
            "granularity": "per-session full trajectory",
            "roles": ["goals", "planner", "worker"],
            "quality_filter": "drop no_ok / empty / unresolved(finish=tool_calls) / invalid",
            "dedup": "exact sha256(messages) guard",
            "reasoning": "assistant turns carry reasoning_content from streamed SSE "
                         "(enriched from per-call records when request history omitted it)",
            "split": "group-by-(seed_id,env_entry_id,exemplar_id union-find), "
                     "seed=%d, val_frac=%.2f" % (arguments.seed, arguments.val_frac),
            "schema": "{task_id, tools, messages, provenance}",
            "datasets": {
                "success": "first passing attempt per task",
                "failed": "all rejected/unsubmitted attempts (non-infra)",
                "mixed": "union of success and failed",
            },
        },
        "run": str(run_dir),
        "generated_at": _now(),
        "model": model,
        "attempts": dict(attempt_stats),
        "excluded_errors": excluded_errors,
        "tokens_by_task_usage": "see sampler results.json/summary.json",
        "dropped": dict(dropped),
        "dup_dropped": dict(dup_dropped),
        "invalid_dropped": invalid[:50],
        "totals": {
            "success_samples": len(pools["success"]),
            "failed_samples": len(pools["failed"]),
            "mixed_samples": len(pools["mixed"]),
            "tasks_with_samples": len(task_ids_in_samples),
            "groups": len(group_sizes),
            "val_groups": sorted(val_groups),
            "val_val_groups": [
                {"group": g, "sessions": group_sizes[g]}
                for g in sorted(val_groups)],
        },
        "datasets": datasets,
    }
    if length_filter is not None:
        manifest["length_filter"] = length_filter
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("=== SFT export done ===")
    for name in ("success", "failed", "mixed"):
        info = datasets[name]
        print("%s: total=%d train=%d val=%d roles=%s reasoning=%s"
              % (name, info["train"] + info["val"], info["train"], info["val"],
                 info["by_role"], info["reasoning"]))
    print("attempts=%s excluded_errors=%d dropped=%s dup_dropped=%s"
          % (dict(attempt_stats), excluded_errors, dict(dropped), dict(dup_dropped)))
    print("groups=%d val_groups=%s" % (len(group_sizes), sorted(val_groups)))
    if length_filter is not None:
        print("length_filter max_row_tokens=%d dropped=%s"
              % (length_filter["max_row_tokens"], length_filter["dropped"]))
    print("invalid=%d" % len(invalid))
    print("written to", out_dir)


if __name__ == "__main__":
    main()
