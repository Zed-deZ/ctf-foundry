"""ARTEX-style goals/planner/worker engine adapted to ctf_foundry challenges.

Python reimplementation of the ARTEX multi-role loop (production/runner.go +
production/engine.py) running against a foundry Challenge Attempt:

  goals (set_goals/set_constraints)
    -> loop: planner round (fresh conversation per round, same session id)
             -> execute open intents in priority desc / id asc order
                each worker gets a fresh session; shared /case terminal
             -> worker submit seals the attempt and grades hidden
             -> planner sees "done" triggers; one final planner round after a
                submission can prove the goal; loop stops on goal_met/submitted
                or when no new intents appear.

All LLM calls are recorded raw-first (raw_request / raw_response SSE) in
records.jsonl so sft_export.py can rebuild per-session SFT rows with
reasoning_content, mirroring build_sft_bulk.py.
"""
import json
import os
import shutil
import stat
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from string import Template

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
for _entry in (str(ROOT), str(SCRIPTS)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from foundry.contracts import Rejected, encode, require, sha, validate  # noqa: E402
from foundry.files import File, digest  # noqa: E402
from foundry.session import Attempt  # noqa: E402

from sft_client import SftApiError  # noqa: E402

OUTPUT_TRUNC = 12000
HANDOFF_LIMIT = 3700


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _clip(text, limit):
    s = text if isinstance(text, str) else str(text or "")
    return s if len(s) <= limit else s[:limit] + "…[截断]"


def _find(nodes, nid):
    if not isinstance(nid, int) or isinstance(nid, bool):
        return None
    for node in nodes:
        if node.get("id") == nid:
            return node
    return None


def save_state(root, files):
    """Persist a captured /case snapshot (for independent re-grading)."""
    root = Path(root)
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    manifest = {"digest": digest(files), "files": {}}
    for name, file in sorted(files.items()):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as handle:
            handle.write(file.data)
        manifest["files"][name] = {"sha256": sha(file.data), "size": len(file.data),
                                   "executable": bool(file.executable)}
    (root / "_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return manifest["digest"]


def load_state(root):
    """Load a persisted /case snapshot and verify its digest."""
    root = Path(root)
    manifest = json.loads((root / "_manifest.json").read_text())
    files = {}
    for name, info in manifest["files"].items():
        data = (root / name).read_bytes()
        require(sha(data) == info["sha256"], "state file digest mismatch: " + name)
        files[name] = File(data, bool(info.get("executable")))
    require(digest(files) == manifest["digest"], "state digest mismatch")
    return files, manifest


class SamplerAttempt(Attempt):
    """Attempt that keeps the final /case state and verdict for verification."""

    def __init__(self, challenge, actor="solver"):
        super().__init__(challenge, actor=actor)
        self.final_state = None
        self.last_verdict = None
        self.submission = None

    def safe_command(self, command):
        if self.submitted:
            return None, "已封存，不能再执行命令或改动工作区。"
        if self.terminal is None:
            return None, "终端不可用。"
        try:
            return self.command(command), None
        except Exception as exc:
            if self.submitted:
                return None, "命令执行失败: %s" % exc
            try:
                self.reset()
                return None, ("命令执行失败或超时（终端已重置为初始 /case，之前未封存的改动已丢失）: %s"
                              % exc)
            except Exception as exc2:
                return None, "命令执行失败且无法重置终端: %s / %s" % (exc, exc2)

    def submit(self, submission):
        require(not self.submitted and self.terminal, "no active terminal")
        validate("submission", submission)
        self.submitted = True
        self.submission = submission
        self.record("submission", submission=submission)
        try:
            state = self.terminal.finish()
            self.terminal = None
            self.final_state = state
            verdict = self.challenge.grade(state, submission)
        except Exception:
            self.record("error", phase="grade")
            raise
        self.last_verdict = verdict
        self.record("verdict", state_sha256=digest(state), verdict=verdict)
        return verdict


@dataclass
class Caps:
    goals_calls: int = 6
    planner_rounds: int = 8
    planner_calls: int = 12
    worker_calls: int = 40
    max_workers: int = 8
    max_total_calls: int = 120
    attempt_seconds: float = 2700.0


class BudgetExceeded(RuntimeError):
    pass


class ToolArgError(ValueError):
    pass


def _tool(name, description, properties=None, required=None, additional=False):
    params = {"type": "object", "properties": properties or {}}
    if required:
        params["required"] = required
    if additional is not None:
        params["additionalProperties"] = additional
    return {"type": "function",
            "function": {"name": name, "description": description, "parameters": params}}


TODO_TOOL = _tool(
    "TodoWrite",
    "Records and updates a structured todo list for the current task. Use it to plan "
    "multi-step work and to mark progress — replace the whole list each call, marking "
    "exactly one item in_progress while working.\n\nstatus is one of: pending, "
    "in_progress, completed. Keep the list current: mark a task completed as soon as "
    "it's done; don't batch completions.",
    {"todos": {"type": "array", "items": {
        "type": "object",
        "properties": {"content": {"type": "string"},
                       "status": {"enum": ["pending", "in_progress", "completed"],
                                  "type": "string"}},
        "required": ["content", "status"]}}},
    required=["todos"], additional=None)

GOALS_TOOLS = [
    _tool("set_goals",
          "给本任务新增探索目标(goal)。目标=最终可交付/可核验的结果，不是操作步骤。"
          "单条用顶层 text；也可用 goals 数组一次提交多条。",
          {"text": {"type": "string", "description": "单条目标：一个独立可验证的最终目标"},
           "goals": {"type": "array",
                     "items": {"type": "object",
                               "properties": {"text": {"type": "string"}},
                               "required": ["text"]},
                     "description": "多条目标数组，元素含 text"}},
          additional=None),
    _tool("set_constraints",
          "给本任务登记操作约束，用来框定边界：type=allow（允许）或 deny（禁止）。"
          "只登记题面明确写出的约束，不要臆造。",
          {"text": {"type": "string", "description": "单条约束内容"},
           "type": {"type": "string", "description": "allow 或 deny，缺省 deny"},
           "constraints": {"type": "array",
                           "items": {"type": "object",
                                     "properties": {"text": {"type": "string"},
                                                    "type": {"type": "string"}},
                                     "required": ["text"]},
                           "description": "多条约束数组"}},
          additional=None),
]

PLANNER_TOOLS = [
    _tool("list_goals", "列出本任务的目标节点及其状态（open/met），用于判断是否达成。", {}),
    _tool("add_intent",
          "生成探索方向并写入待办。summary 一句话说明要查什么、做什么、完成/交付要求。"
          "单条用顶层 summary；多条用 intents 数组一次提交。",
          {"summary": {"type": "string", "description": "单条方向：做什么+为什么"},
           "parent_ids": {"type": "array", "items": {"type": "integer"},
                          "description": "上游事实/节点 id（可选）"},
           "priority": {"type": "integer", "description": "优先级 0-10，默认 5"},
           "intents": {"type": "array", "items": {"type": "object"},
                       "description": "多条方向数组，元素字段同顶层字段"}},
          additional=None),
    _tool("prove_goal",
          "当你判断某个事实证明了目标达成时调用：把证据节点连到目标节点并标记目标 met。",
          {"goal_id": {"type": "integer"},
           "evidence_id": {"type": "integer", "description": "证明它的发现/事实节点 id"},
           "reason": {"type": "string", "description": "为什么这个证据满足该目标"}},
          required=["goal_id", "evidence_id"]),
    _tool("goal_met",
          "【立即结束整个任务】仅当你确认任务的【全部目标都已真正达成、整体收官】时才调用；"
          "仅达成部分目标请用 prove_goal。没有新方向要派或等待 worker 时直接结束本轮，不要调用本工具。",
          {"reason": {"type": "string", "description": "达成理由，必须是目标真正达成的证据"}},
          required=["reason"]),
    _tool("list_facts",
          "列出已记录的探索事实（最新在前）。limit(默认20，上限100)、before(游标)、"
          "q(按摘要关键词过滤) 均可选。",
          {"limit": {"type": "integer"}, "before": {"type": "integer"},
           "q": {"type": "string"}},
          additional=None),
    _tool("node_detail", "按 id 取探索图节点（goal/constraint/intent/fact）的完整内容。",
          {"id": {"type": "integer"}}, required=["id"]),
    _tool("get_worker_output", "取本任务某条意图(work)的最终输出结论。",
          {"intent_id": {"type": "integer"}}, required=["intent_id"]),
    TODO_TOOL,
]

WORKER_TOOLS = [
    _tool("record_fact",
          "把探索事实/结论写入探索图并连到产生它的意图。只记录在工具输出中真实看到的结论，"
          "不要脑补。summary 一句话结论，detail 相关细节，evidence 一行关键证据，"
          "confidence 为 observed（直接看到）或 inferred（据现象推断）。",
          {"intent_id": {"type": "integer", "description": "产生本事实的意图 id（默认当前意图）"},
           "summary": {"type": "string", "description": "对本次探索结论的总结性一句话"},
           "detail": {"type": "string", "description": "相关细节"},
           "evidence": {"type": "string", "description": "一行关键证据：命令 + 关键输出"},
           "confidence": {"type": "string", "description": "observed 或 inferred"}},
          required=["summary"], additional=None),
    _tool("list_facts",
          "列出已记录的探索事实（最新在前）。limit(默认20，上限100)、before(游标)、"
          "q(按摘要关键词过滤) 均可选。",
          {"limit": {"type": "integer"}, "before": {"type": "integer"},
           "q": {"type": "string"}},
          additional=None),
    TODO_TOOL,
    _tool("bash",
          "在保留工作目录与进程的 /case 终端中执行一条 shell 命令，返回 "
          "{\"exit\":退出码,\"output\":输出文本}。单条命令有超时限制，超时会重置沙箱并"
          "丢失未封存的改动；输出过长会被截断。",
          {"command": {"type": "string",
                       "description": "要执行的 shell 命令（单条，可含多行脚本）"}},
          required=["command"]),
    _tool("submit",
          "按题面要求提交最终答案并封存，全题只能成功提交一次。参数即题面要求的完整提交 "
          "JSON 对象 {\"schema_version\":1,\"answer\":...}。提交后不能再执行 bash。",
          {"schema_version": {"type": "integer", "const": 1, "description": "固定为 1"},
           "answer": {"description": "题面要求的答案，可以是任意 JSON 值（对象/字符串/数字/数组等）"}},
          required=["schema_version", "answer"]),
]


def _args(raw):
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw)
    except Exception:
        raise ToolArgError("无效的 JSON 参数")
    if not isinstance(value, dict):
        raise ToolArgError("工具参数必须是 JSON 对象")
    return value


def _workspace_files(root, limit=80):
    if root is None:
        return []
    root = Path(root)
    if not root.exists():
        return []
    out = []
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            for name in sorted(filenames):
                path = Path(dirpath) / name
                try:
                    info = path.lstat()
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    out.append({"name": path.relative_to(root).as_posix(),
                                "bytes": info.st_size})
                except OSError:
                    continue
                if len(out) >= limit:
                    return out
    except OSError:
        return out
    return out


class Graph:
    """In-memory exploration graph mirroring ARTEX goal/fact/intent semantics."""

    def __init__(self, instruction):
        self.next_id = 101
        self.goals = []
        self.constraints = []
        self.intents = []
        self.facts = [{
            "id": 100, "kind": "fact",
            "payload": {"summary": "任务起点：" + _clip(instruction.strip(), 600),
                        "detail": instruction, "evidence": "",
                        "confidence": "observed", "intent_id": None},
            "priority": 0, "state": "origin", "origin": "task",
            "created_at": _now(),
        }]
        self.worker_outputs = {}
        self.submitted = False
        self.planner_met = False
        self.goal_met_flag = False

    def new_id(self):
        nid = self.next_id
        self.next_id += 1
        return nid

    def find_node(self, nid):
        for group in (self.goals, self.constraints, self.intents, self.facts):
            node = _find(group, nid)
            if node is not None:
                return node
        return None

    def add_goal(self, text):
        node = {"id": self.new_id(), "kind": "goal", "payload": {"text": text},
                "priority": 0, "state": "open", "origin": "goals",
                "created_at": _now()}
        self.goals.append(node)
        return node

    def add_constraint(self, text, ctype):
        ctype = str(ctype or "deny").strip().lower()
        if ctype not in ("allow", "deny"):
            ctype = "deny"
        node = {"id": self.new_id(), "kind": "constraint",
                "payload": {"text": text, "type": ctype},
                "priority": 0, "state": "active", "origin": "goals",
                "created_at": _now()}
        self.constraints.append(node)
        return node

    def add_intent(self, summary, parent_ids, priority):
        node = {"id": self.new_id(), "kind": "intent",
                "payload": {"summary": summary, "parent_ids": list(parent_ids)},
                "priority": priority, "state": "open", "origin": "planner",
                "created_at": _now()}
        self.intents.append(node)
        return node

    def add_fact(self, summary, detail, evidence, confidence, intent_id):
        node = {"id": self.new_id(), "kind": "fact",
                "payload": {"summary": summary, "detail": detail,
                            "evidence": evidence, "confidence": confidence,
                            "intent_id": intent_id},
                "priority": 0, "state": "confirmed", "origin": "worker",
                "created_at": _now()}
        self.facts.append(node)
        return node

    def overview(self, recent=8):
        done = [i for i in self.intents if i["state"] == "done"]
        return {
            "goals": [{"id": g["id"], "state": g["state"],
                       "text": _clip(g["payload"]["text"], 400)} for g in self.goals],
            "constraints": [{"id": c["id"], "type": c["payload"]["type"],
                             "text": _clip(c["payload"]["text"], 200)}
                            for c in self.constraints],
            "facts": len(self.facts),
            "open_intents": [{"id": i["id"], "priority": i["priority"],
                              "summary": _clip(i["payload"]["summary"], 240)}
                             for i in self.intents if i["state"] == "open"],
            "done_intents_total": len(done),
            "recent_done_intents": [
                {"id": i["id"], "state": "done",
                 "parents": [f["id"] for f in self.facts
                             if f["payload"].get("intent_id") == i["id"]],
                 "summary": _clip(i["payload"]["summary"], 240)}
                for i in done[-recent:]],
            "recent_facts": [{"id": f["id"], "state": f["state"],
                              "summary": _clip(f["payload"].get("summary", ""), 200)}
                             for f in reversed(self.facts[-recent:])],
            "submitted": self.submitted,
            "hints": [],
        }


def load_prompts(prompt_dir=ROOT / "prompts"):
    return {name: (Path(prompt_dir) / ("sft_%s.txt" % name)).read_text(encoding="utf-8")
            for name in ("goals", "planner", "worker")}


class AttemptRunner:
    def __init__(self, *, challenge, attempt, client, instruction, task_id, out_dir,
                 prompts, caps=None, handoff=True):
        self.challenge = challenge
        self.attempt = attempt
        self.client = client
        self.instruction = instruction
        self.task_id = task_id
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.prompts = prompts
        self.caps = caps or Caps()
        self.handoff = handoff
        self.model_name = getattr(client, "model", "unknown")
        self.graph = Graph(instruction)
        self.next_record_id = 1
        self._records_file = (self.out_dir / "records.jsonl").open("w", encoding="utf-8")
        self._events_file = (self.out_dir / "events.jsonl").open("w", encoding="utf-8")
        self.total_calls = 0
        self.usage_total = {"prompt_tokens": 0, "completion_tokens": 0,
                            "total_tokens": 0, "reasoning_tokens": 0}
        self.sessions = []
        self.workers = 0
        self.planner_rounds = 0
        self.started = time.monotonic()
        self.error = None
        self.current_intent = None
        self.todo = []

    # -- host event log -----------------------------------------------------
    def host_event(self, event, **data):
        row = {"ts": _now(), "event": event, "data": data}
        self._events_file.write(json.dumps(row, ensure_ascii=False) + "\n")
        self._events_file.flush()

    def close(self):
        for handle in (self._records_file, self._events_file):
            try:
                handle.close()
            except Exception:
                pass

    # -- LLM call -----------------------------------------------------------
    def _llm(self, role, session_id, messages, tools):
        if self.total_calls >= self.caps.max_total_calls:
            raise BudgetExceeded("total call budget exhausted")
        if time.monotonic() - self.started > self.caps.attempt_seconds:
            raise BudgetExceeded("attempt time budget exhausted")
        record_id = self.next_record_id
        record, msg, finish = self.client.call(messages, tools, role=role,
                                               session_id=session_id, record_id=record_id)
        self.next_record_id += 1
        self.total_calls += 1
        self._records_file.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._records_file.flush()
        usage = record.get("usage") or {}
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                self.usage_total[key] += value
        details = usage.get("completion_tokens_details")
        if isinstance(details, dict):
            value = details.get("reasoning_tokens")
            if isinstance(value, int) and not isinstance(value, bool):
                self.usage_total["reasoning_tokens"] += value
        return msg, finish

    # -- tool handlers ------------------------------------------------------
    def _handle_goals(self, name, raw_args):
        if name == "set_goals":
            a = _args(raw_args)
            if isinstance(a.get("goals"), list):
                ids = []
                for item in a["goals"]:
                    text = item.get("text") if isinstance(item, dict) else item
                    if not isinstance(text, str) or not text.strip():
                        raise ToolArgError("goals 数组元素必须包含非空 text")
                    node = self.graph.add_goal(text.strip())
                    ids.append(node["id"])
                    self.host_event("goal_added", id=node["id"], text=_clip(text.strip(), 200))
                if not ids:
                    raise ToolArgError("goals 不能为空")
                return _json({"ids": ids})
            text = a.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ToolArgError("需要非空 text 或 goals 数组")
            node = self.graph.add_goal(text.strip())
            self.host_event("goal_added", id=node["id"], text=_clip(text.strip(), 200))
            return "goal added: %d" % node["id"]
        if name == "set_constraints":
            a = _args(raw_args)
            items = []
            if isinstance(a.get("constraints"), list):
                for item in a["constraints"]:
                    if (isinstance(item, dict) and isinstance(item.get("text"), str)
                            and item["text"].strip()):
                        items.append((item["text"].strip(), item.get("type") or "deny"))
            elif isinstance(a.get("text"), str) and a["text"].strip():
                items.append((a["text"].strip(), a.get("type") or "deny"))
            if not items:
                raise ToolArgError("需要非空 text 或 constraints 数组")
            ids = [self.graph.add_constraint(text, ctype)["id"] for text, ctype in items]
            self.host_event("constraints_added", ids=ids)
            return _json({"ids": ids})
        raise ToolArgError("未知工具: " + name)

    def _public_node(self, node):
        out = {k: v for k, v in node.items() if k != "proof"}
        return out

    def _list_facts(self, raw_args):
        a = _args(raw_args)
        limit = a.get("limit", 20)
        if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
            limit = 20
        limit = min(limit, 100)
        before = a.get("before")
        query = a.get("q")
        facts = list(reversed(self.graph.facts))
        if isinstance(before, int) and not isinstance(before, bool):
            facts = [f for f in facts if f["id"] < before]
        if isinstance(query, str) and query.strip():
            needle = query.strip().lower()
            facts = [f for f in facts
                     if needle in str(f["payload"].get("summary", "")).lower()]
        total = len(facts)
        page = facts[:limit]
        out = {"facts": [{"id": f["id"], "state": f["state"],
                          "summary": _clip(f["payload"].get("summary", ""), 400)}
                         for f in page],
               "has_more": total > len(page), "total": total}
        if total > len(page):
            out["next_before"] = page[-1]["id"]
        return _json(out)

    def _todo_write(self, raw_args):
        a = _args(raw_args)
        todos = a.get("todos")
        if not isinstance(todos, list):
            raise ToolArgError("todos 必须是数组")
        clean = []
        for item in todos:
            if not isinstance(item, dict) or not isinstance(item.get("content"), str):
                raise ToolArgError("todos 每项需要 content")
            status = item.get("status")
            if status not in ("pending", "in_progress", "completed"):
                status = "pending"
            clean.append({"content": item["content"], "status": status})
        self.todo = clean
        return ("Todos have been modified successfully. Keep the todo list current "
                "and continue with the tasks.")

    def _handle_planner(self, name, raw_args):
        g = self.graph
        if name == "list_goals":
            _args(raw_args)
            return _json([self._public_node(goal) for goal in g.goals])
        if name == "add_intent":
            a = _args(raw_args)
            specs = []
            array_call = isinstance(a.get("intents"), list)
            if array_call:
                specs = [item for item in a["intents"] if isinstance(item, dict)]
            elif isinstance(a.get("summary"), str) and a["summary"].strip():
                specs = [a]
            made = []
            for item in specs:
                summary = item.get("summary")
                if not isinstance(summary, str) or not summary.strip():
                    continue
                parent_ids = item.get("parent_ids")
                if not isinstance(parent_ids, list):
                    parent_ids = []
                parent_ids = [x for x in parent_ids if isinstance(x, int)
                              and not isinstance(x, bool)]
                priority = item.get("priority", 5)
                if not isinstance(priority, int) or isinstance(priority, bool):
                    priority = 5
                priority = max(0, min(10, priority))
                node = g.add_intent(summary.strip(), parent_ids, priority)
                made.append(node)
                self.host_event("intent_added", id=node["id"],
                                summary=_clip(summary, 200), priority=priority)
            if not made:
                raise ToolArgError("需要非空 summary 或 intents 数组")
            if array_call:
                return _json({"ids": [n["id"] for n in made]})
            return "intent created: %d" % made[0]["id"]
        if name == "prove_goal":
            a = _args(raw_args)
            goal = _find(g.goals, a.get("goal_id"))
            if goal is None:
                raise ToolArgError("未知目标 id: %s" % a.get("goal_id"))
            evidence_id = a.get("evidence_id")
            if g.find_node(evidence_id) is None:
                raise ToolArgError("未知证据节点 id: %s" % evidence_id)
            goal["state"] = "met"
            goal.setdefault("proof", []).append(
                {"evidence_id": evidence_id, "reason": str(a.get("reason") or "")})
            self.host_event("goal_proved", goal_id=goal["id"], evidence_id=evidence_id)
            if g.goals and all(x["state"] == "met" for x in g.goals):
                g.planner_met = True
                return ("goal %d marked met；本任务所有目标均已达成，任务自动判定完成"
                        % goal["id"])
            return "goal %d marked met" % goal["id"]
        if name == "goal_met":
            a = _args(raw_args)
            reason = a.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                raise ToolArgError("需要 reason")
            g.goal_met_flag = True
            g.planner_met = True
            for goal in g.goals:
                goal["state"] = "met"
            self.host_event("goal_met", reason=_clip(reason, 200))
            return "acknowledged: goal marked met"
        if name == "list_facts":
            return self._list_facts(raw_args)
        if name == "node_detail":
            a = _args(raw_args)
            node = g.find_node(a.get("id"))
            if node is None:
                raise ToolArgError("节点不存在: %s" % a.get("id"))
            return _json(self._public_node(node))
        if name == "get_worker_output":
            a = _args(raw_args)
            iid = a.get("intent_id")
            out = g.worker_outputs.get(iid)
            if out is None:
                raise ToolArgError("该意图暂无输出: %s" % iid)
            intent = _find(g.intents, iid) or {}
            return _json({"final_text": out.get("final_text", ""),
                          "intent_id": iid,
                          "is_error": bool(out.get("is_error")),
                          "summary": intent.get("payload", {}).get("summary", "")})
        if name == "TodoWrite":
            return self._todo_write(raw_args)
        raise ToolArgError("未知工具: " + name)

    def _handle_worker(self, name, raw_args):
        g = self.graph
        if name == "record_fact":
            a = _args(raw_args)
            summary = a.get("summary")
            if not isinstance(summary, str) or not summary.strip():
                raise ToolArgError("需要非空 summary")
            intent_id = a.get("intent_id")
            if not isinstance(intent_id, int) or isinstance(intent_id, bool):
                intent_id = self.current_intent
            node = g.add_fact(summary.strip(), str(a.get("detail") or ""),
                              str(a.get("evidence") or ""),
                              str(a.get("confidence") or "observed"), intent_id)
            self.host_event("fact_recorded", id=node["id"], intent_id=intent_id)
            return "fact recorded: %d" % node["id"]
        if name == "list_facts":
            return self._list_facts(raw_args)
        if name == "TodoWrite":
            return self._todo_write(raw_args)
        if name == "bash":
            a = _args(raw_args)
            command = a.get("command")
            if not isinstance(command, str) or not command.strip():
                raise ToolArgError("需要非空 command")
            result, error = self.attempt.safe_command(command)
            if error is not None:
                self.host_event("bash_error", intent_id=self.current_intent,
                                error=_clip(error, 300))
                return _json({"error": error})
            output = result.get("output") or ""
            if len(output) > OUTPUT_TRUNC:
                hidden = len(output) - OUTPUT_TRUNC
                output = output[:OUTPUT_TRUNC] + "\n...[输出过长，已截断 %d 字符]" % hidden
            self.host_event("bash", intent_id=self.current_intent, exit=result.get("exit"))
            return _json({"exit": result.get("exit"), "output": output})
        if name == "submit":
            if self.attempt.submitted:
                return "已提交过，不能重复提交。"
            a = _args(raw_args)
            submission = {"schema_version": a.get("schema_version"),
                          "answer": a.get("answer")}
            try:
                validate("submission", submission)
                require(len(encode(submission)) <= 65536, "submission size limit")
            except Exception as exc:
                return "提交格式无效: %s" % exc
            if self.attempt.terminal is None:
                return "终端不可用，无法提交。"
            try:
                verdict = self.attempt.submit(submission)
            except Exception as exc:
                self.host_event("submit_error", error=_clip(str(exc), 300))
                if self.attempt.submitted:
                    g.submitted = True
                    return "已收到提交并封存，但判分阶段出现异常，将由外部独立验收处理。"
                return "提交失败（未能封存）: %s" % exc
            g.submitted = True
            self.host_event("submitted", passed=bool(verdict.get("passed")),
                            code=verdict.get("code"))
            return "已收到最终提交并封存。判分对求解者不可见，稍后独立验收。"
        raise ToolArgError("未知工具: " + name)

    # -- sessions -----------------------------------------------------------
    def _run_session(self, role, session_id, system, user, tools, max_calls):
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": user}]
        calls = 0
        last_msg = None
        for _step in range(max_calls):
            msg, finish = self._llm(role, session_id, messages, tools)
            calls += 1
            hist = {"role": "assistant", "content": msg.get("content") or ""}
            if msg.get("reasoning_content"):
                hist["reasoning_content"] = msg["reasoning_content"]
            if msg.get("tool_calls"):
                hist["tool_calls"] = msg["tool_calls"]
            messages.append(hist)
            last_msg = msg
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                return {"final_text": msg.get("content") or "", "finish": finish,
                        "calls": calls, "exhausted": False}
            for tc in tool_calls:
                function = tc.get("function") or {}
                name = function.get("name", "")
                raw_args = function.get("arguments", "")
                try:
                    if role == "goals":
                        result = self._handle_goals(name, raw_args)
                    elif role == "planner":
                        result = self._handle_planner(name, raw_args)
                    else:
                        result = self._handle_worker(name, raw_args)
                except ToolArgError as exc:
                    result = "错误: %s" % exc
                except Rejected as exc:
                    result = "错误: %s" % exc
                except Exception as exc:
                    result = "错误: 工具执行失败: %s" % exc
                if not isinstance(result, str):
                    result = _json(result)
                messages.append({"role": "tool",
                                 "tool_call_id": tc.get("id") or "",
                                 "content": result})
        return {"final_text": (last_msg or {}).get("content") or "",
                "finish": "budget", "calls": calls, "exhausted": True}

    def _run_goals(self):
        self.host_event("goals_start")
        session_id = self.task_id + "-goals"
        result = self._run_session(
            "goals", session_id, self.prompts["goals"],
            "任务目标：\n" + self.instruction, GOALS_TOOLS, self.caps.goals_calls)
        self.sessions.append({"role": "goals", "session_id": session_id,
                              "calls": result["calls"],
                              "exhausted": result["exhausted"]})
        self.host_event("goals_end", calls=result["calls"],
                        goals=len(self.graph.goals),
                        exhausted=result["exhausted"])
        return result

    def _planner_message(self, triggers):
        lines = ["刚有具体变动（见下面的【本次触发本轮的实际变动】），据此规划下一步：", "",
                 "【本次触发本轮的实际变动（先看这里，再决定是否补方向）】："]
        for trigger in triggers:
            if trigger["kind"] == "goal":
                for text in trigger["goals"]:
                    lines.append("- 目标已登记：%s" % _clip(text, 600))
            elif trigger["kind"] == "done":
                line = "- 意图 #%d（%s）的 worker 结束，输出结论：%s" % (
                    trigger["intent_id"], _clip(trigger.get("summary", ""), 200),
                    _clip(trigger.get("final_text", ""), 1800))
                fact_ids = trigger.get("fact_ids") or []
                if fact_ids:
                    line += "；本意图新产生的事实 id：%s" % " ".join("#%d" % x for x in fact_ids)
                if trigger.get("exhausted"):
                    line += "（该 worker 达到调用上限，被截断）"
                lines.append(line)
        if self.graph.submitted:
            lines.append("- 注意：工作区已收到最终提交并封存（判分独立进行、对求解者不可见）。"
                         "若确认目标已达成，请用 prove_goal 或 goal_met 收尾；否则直接结束本轮。")
        lines += ["",
                  "【本轮态势（graph_overview 预取，等同你调用该工具的返回；"
                  "需要细节再按需调 node_detail/list_facts/get_worker_output 等）】：",
                  _json(self.graph.overview())]
        return "\n".join(lines)

    def _run_planner_round(self, triggers, round_no):
        self.planner_rounds += 1
        goal_texts = "\n".join("- " + goal["payload"]["text"] for goal in self.graph.goals)
        system = Template(self.prompts["planner"]).safe_substitute(
            goals=goal_texts, instruction=self.instruction)
        user = self._planner_message(triggers)
        session_id = self.task_id + "-planner"
        self.host_event("planner_start", round=round_no,
                        open_intents=sum(1 for it in self.graph.intents
                                         if it.get("state") == "open"))
        result = self._run_session("planner", session_id, system, user,
                                   PLANNER_TOOLS, self.caps.planner_calls)
        self.sessions.append({"role": "planner", "session_id": session_id,
                              "round": round_no, "calls": result["calls"],
                              "exhausted": result["exhausted"]})
        self.host_event("planner_end", round=round_no, calls=result["calls"],
                        exhausted=result["exhausted"],
                        planner_met=self.graph.planner_met)
        return result

    def _handoff_text(self):
        g = self.graph
        files = _workspace_files(getattr(self.attempt.terminal, "path", None))
        payload = {
            "files": files,
            "facts": [{"id": f["id"],
                       "summary": _clip(f["payload"].get("summary", ""), 200)}
                      for f in g.facts[-8:]],
            "workers": [{"intent_id": iid,
                         "summary": _clip((_find(g.intents, iid) or {}).get(
                             "payload", {}).get("summary", ""), 160),
                         "final_text": _clip(out.get("final_text", ""), 400)}
                        for iid, out in list(g.worker_outputs.items())[-3:]],
            "submitted": bool(self.attempt.submitted),
        }
        return _json(payload)[:HANDOFF_LIMIT]

    def _worker_message(self, intent, shared_evidence):
        parts = ["", "【全局探索态势（只读，帮你把自己这条意图放进大局看）】：",
                 _json(self.graph.overview()), "",
                 "【你的意图 #%d】" % intent["id"],
                 intent["payload"]["summary"]]
        if shared_evidence:
            parts += ["", "共享交接证据（其他 worker 留下的现场摘要，只读参考）：",
                      shared_evidence]
        return "\n".join(parts)

    def _run_worker(self, intent, worker_no):
        self.workers += 1
        self.current_intent = intent["id"]
        session_id = "%s-worker-i%d" % (self.task_id, intent["id"])
        shared = self._handoff_text() if self.handoff else ""
        system = Template(self.prompts["worker"]).safe_substitute(
            timeout=int(self.challenge.sandbox.limits.timeout_seconds),
            instruction=self.instruction)
        user = self._worker_message(intent, shared)
        intent["state"] = "running"
        self.host_event("worker_start", intent_id=intent["id"], worker=worker_no,
                        summary=_clip(intent["payload"]["summary"], 200))
        facts_before = len(self.graph.facts)
        result = self._run_session("worker", session_id, system, user,
                                   WORKER_TOOLS, self.caps.worker_calls)
        fact_ids = [f["id"] for f in self.graph.facts[facts_before:]]
        intent["state"] = "done"
        out = {"final_text": result["final_text"],
               "is_error": bool(result["exhausted"]),
               "exhausted": bool(result["exhausted"]),
               "steps": result["calls"], "fact_ids": fact_ids}
        self.graph.worker_outputs[intent["id"]] = out
        self.sessions.append({"role": "worker", "session_id": session_id,
                              "intent_id": intent["id"], "worker": worker_no,
                              "calls": result["calls"],
                              "exhausted": result["exhausted"]})
        self.host_event("worker_end", intent_id=intent["id"], worker=worker_no,
                        calls=result["calls"], exhausted=result["exhausted"])
        self.current_intent = None
        return out

    # -- main loop ----------------------------------------------------------
    def _finish_result(self, stop):
        attempt = self.attempt
        verdict = attempt.last_verdict
        if attempt.submitted and verdict is not None:
            outcome = "passed" if verdict.get("passed") else "rejected"
        elif attempt.submitted and verdict is None:
            outcome = "error"
            stop = stop or "grade_error"
        elif stop == "error":
            outcome = "error"
        else:
            outcome = "failed"
        result = {
            "outcome": outcome,
            "stop": stop or "unknown",
            "submitted": bool(attempt.submitted),
            "verdict": verdict,
            "submission": attempt.submission,
            "state_sha256": (digest(attempt.final_state)
                             if attempt.final_state is not None else None),
            "error": self.error,
            "llm_calls": self.next_record_id - 1,
            "usage": dict(self.usage_total),
            "goals": len(self.graph.goals),
            "constraints": len(self.graph.constraints),
            "intents": len(self.graph.intents),
            "workers": self.workers,
            "planner_rounds": self.planner_rounds,
            "facts": len(self.graph.facts) - 1,
            "model": self.model_name,
            "sessions": self.sessions,
            "elapsed_s": round(time.monotonic() - self.started, 2),
        }
        self.host_event("finish", outcome=outcome, stop=result["stop"],
                        submitted=result["submitted"], llm_calls=result["llm_calls"])
        return result

    def run(self):
        stop = None
        try:
            self._run_goals()
            if not self.graph.goals:
                stop = "empty_goals"
            else:
                triggers = [{"kind": "goal",
                             "goals": [g["payload"]["text"] for g in self.graph.goals]}]
                while True:
                    if self.planner_rounds >= self.caps.planner_rounds:
                        stop = "planner_rounds"
                        break
                    planned = self._run_planner_round(triggers, self.planner_rounds + 1)
                    if planned["exhausted"]:
                        stop = "planner_budget"
                        break
                    if self.graph.planner_met:
                        stop = "goal_met"
                        break
                    if self.graph.submitted:
                        stop = "submitted"
                        break
                    open_intents = sorted(
                        [i for i in self.graph.intents if i["state"] == "open"],
                        key=lambda i: (-i["priority"], i["id"]))
                    if not open_intents:
                        stop = "no_new_intent"
                        break
                    triggers = []
                    for intent in open_intents:
                        if self.workers >= self.caps.max_workers:
                            stop = "max_workers"
                            break
                        out = self._run_worker(intent, self.workers + 1)
                        triggers.append({
                            "kind": "done", "intent_id": intent["id"],
                            "summary": intent["payload"]["summary"],
                            "final_text": out["final_text"],
                            "fact_ids": out["fact_ids"],
                            "exhausted": out["exhausted"],
                        })
                        if self.graph.submitted:
                            break
                    if stop == "max_workers":
                        break
                    if not triggers:
                        stop = "no_new_intent"
                        break
        except BudgetExceeded as exc:
            stop = "budget"
            self.error = str(exc)
        except SftApiError:
            self.close()
            raise
        except Exception as exc:
            stop = "error"
            self.error = "%s: %s" % (type(exc).__name__, exc)
            self.host_event("error", error=_clip(self.error, 400))
        try:
            return self._finish_result(stop)
        finally:
            self.close()
