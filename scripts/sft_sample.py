"""Sample ARTEX-style multi-role solving trajectories on frozen ctf_foundry tasks.

Each task is copied to a scratch package (frozen packages are never mutated),
built once, then attempted up to K times sequentially with fresh state. The
first whole-task pass stops further attempts; failed attempts are retained for
separate SFT export (success / failed / mixed ablation datasets).

Outputs under --out:
  plan.json                     selected tasks + sampling parameters
  tasks/<id>/task.json          frozen task metadata snapshot
  tasks/<id>/package/           scratch copy (Challenge + Attempt trajectories)
  tasks/<id>/attempt_<n>/       records.jsonl (raw LLM calls), events.jsonl,
                                result.json, submission.json,
                                state/ (for submitted attempts)
  tasks/<id>/task_result.json   final task status
  results.json                  incremental results keyed by task id
  summary.json                  totals
"""
import argparse
import concurrent.futures
import hashlib
import json
import os
import random
import shutil
import sys
import threading
import time
import traceback
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
for _entry in (str(ROOT), str(SCRIPTS)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from foundry.challenge import Challenge  # noqa: E402
from foundry.files import digest  # noqa: E402

from sft_client import QuotaExhausted, SftApiError, StreamClient, load_keys  # noqa: E402
from sft_engine import (AttemptRunner, Caps, SamplerAttempt, load_prompts,  # noqa: E402
                        save_state)


def _now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    os.replace(tmp, path)


def _clip(text, limit=200):
    text = text if isinstance(text, str) else str(text or "")
    return text if len(text) <= limit else text[:limit] + "…"


def discover_pool(root=ROOT):
    """All frozen passed env-v1 packages across synth/run-env-v1-* (dedup by id)."""
    candidates = {}
    for run in sorted((root / "synth").glob("run-env-v1-*")):
        results_path = run / "results.json"
        if not results_path.exists():
            continue
        try:
            results = json.loads(results_path.read_text())
        except Exception:
            continue
        if not isinstance(results, dict):
            continue
        for cid, entry in results.items():
            if not isinstance(entry, dict) or entry.get("status") != "passed":
                continue
            pkg = run / cid
            if not (pkg / "metadata.json").exists() or not (pkg / "instruction.md").exists():
                continue
            # Multiple runs may replay the same id; latest run name wins deterministically.
            if cid not in candidates or run.name > candidates[cid][0]:
                candidates[cid] = (run.name, entry, pkg)
    tasks = []
    for cid in sorted(candidates):
        run_name, entry, pkg = candidates[cid]
        try:
            meta = json.loads((pkg / "metadata.json").read_text())
        except Exception:
            continue
        provenance = meta.get("provenance") or {}
        blind = entry.get("blind")
        tasks.append({
            "id": cid,
            "category": entry.get("category") or (meta.get("directions") or ["unknown"])[0],
            "source_run": run_name,
            "source_path": str(pkg),
            "initial_sha256": entry.get("initial_sha256"),
            "blind": blind,
            "blind_status": blind.get("status") if isinstance(blind, dict) else None,
            "seed_id": entry.get("seed_id") or provenance.get("seed_id"),
            "env_entry_id": entry.get("env_entry_id") or (meta.get("env") or {}).get("entry_id"),
            "exemplar_id": entry.get("exemplar_id") or provenance.get("exemplar_id"),
            "mechanism_family": entry.get("mechanism_family") or provenance.get("mechanism_family"),
            "service": bool(entry.get("service") or meta.get("service")),
            "verifier": meta.get("verifier"),
            "profile": meta.get("profile"),
        })
    return tasks


def select_pilot(tasks, per_category, seed):
    """Deterministic stratified sample: per_category tasks from each category."""
    by_category = defaultdict(list)
    for task in tasks:
        by_category[task["category"]].append(task)
    selected = []
    for category in sorted(by_category):
        items = sorted(by_category[category], key=lambda t: t["id"])
        digest = hashlib.sha256(("%d:%s" % (seed, category)).encode()).digest()
        rng = random.Random(int.from_bytes(digest[:8], "big"))
        rng.shuffle(items)
        selected.extend(items[:per_category])
    return selected


def interleave_categories(tasks):
    by_category = defaultdict(list)
    for task in tasks:
        by_category[task["category"]].append(task)
    out, idx = [], 0
    while True:
        added = False
        for category in sorted(by_category):
            if idx < len(by_category[category]):
                out.append(by_category[category][idx])
                added = True
        if not added:
            break
        idx += 1
    return out


def prepare_package(source, destination):
    source, destination = Path(source), Path(destination)
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    for name in ("environment", "generator", "solution", "tests"):
        shutil.copytree(source / name, destination / name)
    shutil.copy2(source / "metadata.json", destination / "metadata.json")
    shutil.copy2(source / "instruction.md", destination / "instruction.md")
    (destination / "trajectories").mkdir()
    return destination


def summarize_attempts(done):
    out = []
    for idx in sorted(done):
        result = done[idx]
        verdict = result.get("verdict")
        out.append({
            "attempt": idx,
            "outcome": result.get("outcome"),
            "stop": result.get("stop"),
            "submitted": result.get("submitted"),
            "verdict_passed": verdict.get("passed") if isinstance(verdict, dict) else None,
            "llm_calls": result.get("llm_calls"),
            "workers": result.get("workers"),
            "planner_rounds": result.get("planner_rounds"),
            "facts": result.get("facts"),
            "usage": result.get("usage"),
            "elapsed_s": result.get("elapsed_s"),
            "error": _clip(result["error"], 200) if result.get("error") else None,
        })
    return out


def load_done_attempts(task_dir):
    done = {}
    for adir in sorted(task_dir.glob("attempt_*")):
        try:
            idx = int(adir.name.split("_", 1)[1])
        except ValueError:
            continue
        result_path = adir / "result.json"
        record = None
        if result_path.exists():
            try:
                record = json.loads(result_path.read_text())
            except Exception:
                record = None
        if record and record.get("outcome") != "paused":
            done[idx] = record
        else:
            shutil.rmtree(adir, ignore_errors=True)
    return done


def _task_result_paths(task_dir):
    return task_dir / "task_result.json"


def process_task(task, client, prompts, out_root, *, attempts_k, caps, handoff, model):
    cid = task["id"]
    task_dir = out_root / "tasks" / cid
    task_dir.mkdir(parents=True, exist_ok=True)
    write_json(task_dir / "task.json", task)
    result_path = _task_result_paths(task_dir)
    if result_path.exists():
        existing = json.loads(result_path.read_text())
        if existing.get("status") in ("passed", "failed", "error"):
            return existing
    done = load_done_attempts(task_dir)
    passed = [i for i, r in sorted(done.items()) if r.get("outcome") == "passed"]
    pkg = task_dir / "package"
    if not pkg.exists() or not (pkg / "metadata.json").exists():
        prepare_package(task["source_path"], pkg)
    challenge = Challenge(pkg)
    build_json = task_dir / "build.json"
    if passed and build_json.exists():
        shas = json.loads(build_json.read_text())
        build_report = None
    else:
        build_report = challenge.build()
        initial_sha = build_report["initial_sha256"]
        if task.get("initial_sha256") and initial_sha != task["initial_sha256"]:
            raise RuntimeError("initial_sha256 mismatch for %s: %s != %s"
                               % (cid, initial_sha, task["initial_sha256"]))
        shas = {"initial_sha256": initial_sha,
                "runtime_sha256": build_report["runtime_sha256"]}
        write_json(build_json, shas)

    if not passed:
        next_idx = (max(done) + 1) if done else 1
        for idx in range(next_idx, attempts_k + 1):
            adir = task_dir / ("attempt_%d" % idx)
            if adir.exists():
                shutil.rmtree(adir)
            adir.mkdir(parents=True)
            attempt = SamplerAttempt(challenge, actor="solver")
            runner = AttemptRunner(challenge=challenge, attempt=attempt, client=client,
                                   instruction=challenge.instruction, task_id=cid,
                                   out_dir=adir, prompts=prompts, caps=caps, handoff=handoff)
            try:
                result = runner.run()
            except QuotaExhausted:
                attempt.close()
                shutil.rmtree(adir, ignore_errors=True)
                raise
            except SftApiError as exc:
                attempt.close()
                result = {
                    "outcome": "error", "stop": "api_error",
                    "submitted": bool(attempt.submitted),
                    "submission": attempt.submission,
                    "verdict": attempt.last_verdict,
                    "state_sha256": (digest(attempt.final_state)
                                     if attempt.final_state is not None else None),
                    "error": str(exc), "llm_calls": runner.next_record_id - 1,
                    "usage": dict(runner.usage_total),
                    "goals": len(runner.graph.goals),
                    "constraints": len(runner.graph.constraints),
                    "intents": len(runner.graph.intents),
                    "workers": runner.workers,
                    "planner_rounds": runner.planner_rounds,
                    "facts": len(runner.graph.facts) - 1,
                    "model": model, "sessions": runner.sessions,
                    "elapsed_s": round(time.monotonic() - runner.started, 2),
                }
            finally:
                try:
                    runner.close()
                except Exception:
                    pass
                attempt.close()
            result["attempt"] = idx
            result["task_id"] = cid
            if (result.get("submission") is not None
                    and attempt.final_state is not None):
                try:
                    digest_value = save_state(adir / "state", attempt.final_state)
                    result["state_saved"] = True
                    result["state_digest"] = digest_value
                except Exception as exc:
                    result["state_saved"] = False
                    result["state_save_error"] = str(exc)
            if result.get("submission") is not None:
                write_json(adir / "submission.json", result["submission"])
            write_json(adir / "result.json", result)
            done[idx] = result
            write_json(result_path, {
                "task_id": cid, "category": task["category"], "status": "in_progress",
                "attempts": summarize_attempts(done), "updated_at": _now()})
            if result.get("outcome") == "passed":
                break
            if result.get("outcome") == "error":
                break

    outcomes = [r.get("outcome") for r in done.values()]
    first_pass = next((i for i, r in sorted(done.items())
                       if r.get("outcome") == "passed"), None)
    if first_pass is not None:
        status = "passed"
    elif (len(done) >= attempts_k and done
          and all(o in ("rejected", "failed") for o in outcomes)):
        status = "failed"
    else:
        status = "error"
    task_result = {
        "task_id": cid, "category": task["category"], "status": status,
        "first_pass_attempt": first_pass,
        "attempts": summarize_attempts(done),
        "build": shas, "updated_at": _now(),
    }
    write_json(result_path, task_result)
    return task_result


def result_entry(task, task_result):
    attempts = task_result.get("attempts") or []
    usage_total = Counter()
    calls = 0
    for attempt in attempts:
        usage = attempt.get("usage") or {}
        for key in ("prompt_tokens", "completion_tokens", "total_tokens",
                    "reasoning_tokens"):
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                usage_total[key] += value
        calls += attempt.get("llm_calls") or 0
    return {
        "id": task["id"], "category": task["category"],
        "status": task_result.get("status"),
        "first_pass_attempt": task_result.get("first_pass_attempt"),
        "attempts": attempts, "llm_calls": calls,
        "usage": dict(usage_total),
        "source_run": task.get("source_run"),
        "blind_status": task.get("blind_status"),
        "seed_id": task.get("seed_id"),
        "env_entry_id": task.get("env_entry_id"),
        "updated_at": _now(),
    }


def build_summary(results, plan):
    entries = [results[t["id"]] for t in plan["tasks"] if t["id"] in results]
    status_ct = Counter(entry["status"] for entry in entries)
    outcome_ct = Counter()
    first_pass_ct = Counter()
    tokens = Counter()
    for entry in entries:
        for attempt in entry.get("attempts") or []:
            outcome_ct[attempt.get("outcome")] += 1
            usage = attempt.get("usage") or {}
            for key in ("prompt_tokens", "completion_tokens", "total_tokens",
                        "reasoning_tokens"):
                value = usage.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    tokens[key] += value
        if entry.get("first_pass_attempt"):
            first_pass_ct[entry["first_pass_attempt"]] += 1
    return {
        "generated_at": _now(),
        "model": plan.get("model"), "base_url": plan.get("base_url"),
        "tasks_planned": len(plan["tasks"]),
        "tasks_finished": len(entries),
        "task_status": dict(status_ct),
        "attempt_outcomes": dict(outcome_ct),
        "first_pass_attempt": dict(first_pass_ct),
        "tokens": dict(tokens),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    parser.add_argument("--keys", action="append", default=[],
                        help="key file path(s); comma separated or repeated")
    parser.add_argument("--base-url", default="https://opencode.ai/inference/go/openai/v1")
    parser.add_argument("--model", default="deepseek-v4.1-flash")
    parser.add_argument("--pilot", type=int, default=0)
    parser.add_argument("--per-category", type=int, default=5)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--task-ids", default="")
    parser.add_argument("--seed", type=int, default=20261228)
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--max-tokens", type=int, default=32768)
    parser.add_argument("--request-timeout", type=int, default=180)
    parser.add_argument("--stream-timeout", type=int, default=1800)
    parser.add_argument("--strip-reasoning-history", action="store_true")
    parser.add_argument("--no-handoff", action="store_true")
    parser.add_argument("--goals-calls", type=int, default=Caps.goals_calls)
    parser.add_argument("--planner-rounds", type=int, default=Caps.planner_rounds)
    parser.add_argument("--planner-calls", type=int, default=Caps.planner_calls)
    parser.add_argument("--worker-calls", type=int, default=Caps.worker_calls)
    parser.add_argument("--max-workers", type=int, default=Caps.max_workers)
    parser.add_argument("--max-total-calls", type=int, default=Caps.max_total_calls)
    parser.add_argument("--attempt-seconds", type=float, default=Caps.attempt_seconds)
    parser.add_argument("--replan", action="store_true")
    arguments = parser.parse_args()

    out_root = Path(arguments.out)
    if not out_root.is_absolute():
        out_root = ROOT / out_root
    out_root.mkdir(parents=True, exist_ok=True)
    plan_path = out_root / "plan.json"
    if plan_path.exists() and not arguments.replan:
        plan = json.loads(plan_path.read_text())
        tasks = plan["tasks"]
        print("[plan] reusing %d tasks from %s" % (len(tasks), plan_path), flush=True)
    else:
        pool = discover_pool()
        print("[pool] frozen passed tasks: %d" % len(pool), flush=True)
        if arguments.task_ids:
            wanted = set(arguments.task_ids.split(","))
            tasks = [t for t in pool if t["id"] in wanted]
            selection = "task_ids"
        elif arguments.all:
            tasks = pool
            selection = "all"
        else:
            per = arguments.per_category
            tasks = select_pilot(pool, per, arguments.seed)
            if arguments.pilot:
                tasks = tasks[:arguments.pilot]
            tasks = interleave_categories(tasks)
            selection = "pilot"
        plan = {
            "created_at": _now(), "seed": arguments.seed, "pool_size": len(pool),
            "selection": selection,
            "per_category": None if selection != "pilot" else arguments.per_category,
            "attempts_k": arguments.attempts,
            "caps": {"goals_calls": arguments.goals_calls,
                     "planner_rounds": arguments.planner_rounds,
                     "planner_calls": arguments.planner_calls,
                     "worker_calls": arguments.worker_calls,
                     "max_workers": arguments.max_workers,
                     "max_total_calls": arguments.max_total_calls,
                     "attempt_seconds": arguments.attempt_seconds},
            "handoff": not arguments.no_handoff,
            "model": arguments.model, "base_url": arguments.base_url,
            "tasks": tasks,
        }
        write_json(plan_path, plan)
        print("[plan] wrote %s with %d tasks (%s)" % (plan_path, len(tasks), selection),
              flush=True)

    if not arguments.keys:
        raise SystemExit("--keys is required (path to key file, never echoed)")
    key_paths = [item for chunk in arguments.keys for item in chunk.split(",") if item]
    keys = load_keys([str(Path(p) if Path(p).is_absolute() else ROOT / p)
                      for p in key_paths])
    if not keys:
        raise SystemExit("no keys loaded from configured files")
    print("[keys] loaded %d key(s) from %d file(s)" % (len(keys), len(key_paths)),
          flush=True)
    client = StreamClient(arguments.base_url, arguments.model, keys,
                          max_tokens=arguments.max_tokens,
                          timeout=arguments.request_timeout,
                          stream_timeout=arguments.stream_timeout,
                          strip_reasoning_history=arguments.strip_reasoning_history)
    prompts = load_prompts()
    caps = Caps(goals_calls=arguments.goals_calls,
                planner_rounds=arguments.planner_rounds,
                planner_calls=arguments.planner_calls,
                worker_calls=arguments.worker_calls,
                max_workers=arguments.max_workers,
                max_total_calls=arguments.max_total_calls,
                attempt_seconds=arguments.attempt_seconds)

    results_path = out_root / "results.json"
    results = json.loads(results_path.read_text()) if results_path.exists() else {}
    lock = threading.Lock()
    stop_event = threading.Event()

    def run_one(task):
        if stop_event.is_set():
            return None
        try:
            task_result = process_task(
                task, client, prompts, out_root, attempts_k=arguments.attempts,
                caps=caps, handoff=not arguments.no_handoff, model=arguments.model)
        except QuotaExhausted as exc:
            stop_event.set()
            with lock:
                print("[quota] paused before %s: %s" % (task["id"], exc), flush=True)
            return None
        except Exception as exc:
            traceback.print_exc()
            task_dir = out_root / "tasks" / task["id"]
            task_dir.mkdir(parents=True, exist_ok=True)
            task_result = {
                "task_id": task["id"], "category": task["category"],
                "status": "error", "first_pass_attempt": None,
                "attempts": [], "error": "%s: %s" % (type(exc).__name__, exc),
                "updated_at": _now(),
            }
            write_json(task_dir / "task_result.json", task_result)
        with lock:
            results[task["id"]] = result_entry(task, task_result)
            write_json(results_path, results)
            attempts = task_result.get("attempts") or []
            print("[task] %s %s attempts=%s first_pass=%s"
                  % (task["id"], task_result.get("status"),
                     ["%s/%s" % (a.get("outcome"), a.get("llm_calls"))
                      for a in attempts],
                     task_result.get("first_pass_attempt")), flush=True)
        return task_result

    started = time.monotonic()
    if arguments.workers <= 1:
        for task in tasks:
            if stop_event.is_set():
                break
            run_one(task)
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=arguments.workers) as pool:
            futures = []
            for task in tasks:
                if stop_event.is_set():
                    break
                futures.append(pool.submit(run_one, task))
            for future in concurrent.futures.as_completed(futures):
                future.result()

    summary = build_summary(results, plan)
    summary["elapsed_s"] = round(time.monotonic() - started, 1)
    write_json(out_root / "summary.json", summary)
    print("[summary]", json.dumps(summary, ensure_ascii=False), flush=True)
    if stop_event.is_set():
        print("[quota] remaining tasks paused; rerun with the same --out to resume",
              flush=True)


if __name__ == "__main__":
    main()
