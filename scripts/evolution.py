"""Post-build reviewer decisions and bounded candidate evolution for env-v1."""
import json
import re
from collections import Counter

from foundry.contracts import Rejected, encode, parse, require

MAX_EVOLUTIONS = 3
MAX_RECHECKS = 1

# 六项检查：discoverable/sound 属修复级；其余四项决定是否演化。
CHECKS = {
    "grounded": "题目的构建与求解真正依赖环境中的真实数据或行为",
    "discoverable": "题面信息充分、目标与判定无歧义，必要线索可从公开现场确定",
    "sound": "环境、参考解与判分器行为正确且一致",
    "no_recipe": "题面没有直接给出操作步骤或完整算法",
    "no_shortcut": "不能绕过核心推理直接得到或验证结果",
    "dependency": "需要自主发现线索并做必要的关联决策，而非大量重复操作",
}
CHECK_KEYS = tuple(CHECKS)
REPAIR_CHECKS = ("discoverable", "sound")
EVOLVE_CHECKS = ("grounded", "no_recipe", "no_shortcut", "dependency")
DECISIONS = ("accept", "evolve", "repair", "recheck")
FINAL_DECISIONS = ("accept", "evolve", "repair")
REVIEW_FIELDS = {"decision", "checks", "feedback"}
CHECK_FIELDS = {"pass", "reason"}
CANDIDATE_FIELDS = ("round", "version", "design_sha256", "pkg_dir")


def _coherence_problem(decision, checks, solve_passed):
    failed_repair = [key for key in REPAIR_CHECKS if not checks[key]]
    failed_evolve = [key for key in EVOLVE_CHECKS if not checks[key]]
    if decision not in DECISIONS:
        return "decision 必须是 accept、evolve、repair 或 recheck"
    if decision == "accept":
        if failed_repair or failed_evolve:
            return "accept 要求全部检查通过"
    elif decision == "repair":
        if not failed_repair:
            return "repair 要求 discoverable 或 sound 至少一项不通过"
    elif decision == "evolve":
        if failed_repair:
            return "存在 discoverable/sound 失败时应选择 repair"
        if not failed_evolve:
            return "evolve 要求 grounded/no_recipe/no_shortcut/dependency 至少一项不通过"
    else:  # recheck
        if failed_repair or failed_evolve:
            return "recheck 只能在所有检查通过时使用"
        if solve_passed is not False:
            return "recheck 仅在盲解未通过且原因不明确时可用"
    return None


def _check_decision(decision, checks, solve_passed):
    problem = _coherence_problem(decision, checks, solve_passed)
    require(problem is None, problem or "")


def _scan_objects(text):
    """Spans of top-level {...} blocks, ignoring braces inside JSON strings."""
    spans = []
    depth = 0
    start = -1
    in_string = False
    escaped = False
    for i, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    spans.append((start, i + 1))
                    start = -1
    return spans


def _clean_object(value):
    try:
        return parse(encode(value))
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise Rejected("invalid or ambiguous JSON") from exc


def _repair_json(text):
    """Drop // and /* */ comments and trailing commas outside JSON strings."""
    out = []
    i = 0
    n = len(text)
    in_string = False
    escaped = False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in "\r\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        if ch == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


HEADER_FIELDS = {"decision", "checks"}
SECTION_RE = re.compile(
    r"^[\s>*•\-]*[*_`#]*\s*(grounded|discoverable|sound|no_recipe|no_shortcut|"
    r"dependency|feedback)\s*[*_`]*\s*[:：]\s*(.*)$")


def looks_like_review(value):
    """Whether a dict has the shape of a reviewer verdict or check header."""
    if not isinstance(value, dict):
        return False
    if ("decision" in value and "checks" in value
            and set(value) <= {"decision", "checks", "feedback"}):
        checks = value["checks"]
        if (value["decision"] in DECISIONS and isinstance(checks, dict)
                and checks.keys() == CHECKS.keys()
                and all(type(item) is bool for item in checks.values())):
            return True
    if set(value) == REVIEW_FIELDS:
        if value["decision"] not in DECISIONS:
            return False
        checks = value["checks"]
        if not isinstance(checks, dict) or checks.keys() != CHECKS.keys():
            return False
        return all(isinstance(entry, dict) and set(entry) == CHECK_FIELDS
                   and type(entry["pass"]) is bool
                   for entry in checks.values())
    return False


def _parse_sections(body):
    """Extract `key: text` sections (six checks + feedback) from free text."""
    chunks = {}
    current = None
    for raw in body.splitlines():
        match = SECTION_RE.match(raw.strip())
        if match:
            current = match.group(1)
            rest = match.group(2).strip()
            chunks[current] = [rest] if rest else []
            continue
        if current is not None:
            chunks[current].append(raw.rstrip())
    reasons = {key: "\n".join(chunks.get(key, [])).strip() for key in CHECK_KEYS}
    feedback = "\n".join(chunks.get("feedback", [])).strip()
    return reasons, feedback


def load_review_body(text, limit=16384, preferred=(), accept=None):
    """Parse one JSON object, tolerating cosmetic deviations and prose.

    A reviewer reply may pack short JSON (a command or the decision/checks
    header) inside long free text, use trailing commas or comments, or leave
    literal newlines inside strings. Exact whole-body parses are tried first;
    otherwise top-level objects are visited in textual order and the first
    acceptable one (accept / preferred keys) wins. Recovered dicts still go
    through strict parse().
    """
    require(isinstance(text, str), "评审结果必须为文本")
    require(len(text.encode("utf-8")) <= limit, "JSON size limit")
    sources = [text]
    repaired = _repair_json(text)
    if repaired != text:
        sources.append(repaired)
    for source in sources:
        for kwargs in ({}, {"strict": False}):
            try:
                value = json.loads(source, **kwargs)
            except (ValueError, RecursionError):
                continue
            if isinstance(value, dict):
                return _clean_object(value)
    dicts = []
    for source in sources:
        for start, end in _scan_objects(source):
            for kwargs in ({}, {"strict": False}):
                try:
                    value = json.loads(source[start:end], **kwargs)
                except (ValueError, RecursionError):
                    continue
                if isinstance(value, dict):
                    dicts.append(value)
                    break
    if accept is not None:
        for value in dicts:
            if accept(value):
                return _clean_object(value)
    for value in dicts:
        if preferred and any(key in value for key in preferred):
            return _clean_object(value)
    if dicts:
        return _clean_object(dicts[-1])
    raise Rejected("invalid or ambiguous JSON")


def parse_review(text, solve_passed=None, preparsed=None):
    """Strict reviewer output: decision, per-check pass with evidence, feedback.

    Accepts either the legacy single JSON object or the compact header
    {"decision", "checks"} followed by `key: text` sections for the six
    reasons and feedback.
    """
    require(isinstance(text, str), "评审结果必须为文本")
    require(solve_passed is None or type(solve_passed) is bool,
            "solve_passed 必须为布尔值")
    body = text.strip()
    if body.startswith("```"):
        lines = body.splitlines()
        require(len(lines) >= 2 and lines[-1].strip() == "```", "评审结果代码围栏未闭合")
        body = "\n".join(lines[1:-1]).strip()
    item = preparsed if preparsed is not None else load_review_body(
        body, 16384, preferred=("decision",), accept=looks_like_review)
    require(isinstance(item, dict), "评审结果须为 JSON 对象")
    decision = item.get("decision")
    require(isinstance(decision, str) and decision in DECISIONS,
            "decision 必须是 accept、evolve、repair 或 recheck")
    raw = item.get("checks")
    require(isinstance(raw, dict) and raw.keys() == CHECKS.keys(),
            "checks 必须含六项 " + ", ".join(CHECK_KEYS))
    checks, reasons = {}, {}
    entries = [raw[key] for key in CHECK_KEYS]
    if all(isinstance(entry, dict) for entry in entries):
        require(set(item) == REVIEW_FIELDS,
                "评审结果需要且只允许 " + ", ".join(sorted(REVIEW_FIELDS)))
        for key in CHECK_KEYS:
            entry = raw[key]
            require(set(entry) == CHECK_FIELDS and type(entry["pass"]) is bool,
                    f"checks.{key} 须为 {{pass: 布尔值, reason: 文本}}")
            reason = entry["reason"]
            require(isinstance(reason, str) and 0 < len(reason.strip()) <= 500,
                    f"checks.{key}.reason 应为非空文本，最多 500 字符")
            checks[key] = entry["pass"]
            reasons[key] = reason.strip()
        feedback = item["feedback"]
        require(isinstance(feedback, str) and 0 < len(feedback.strip()) <= 2000,
                "feedback 应为非空文本，最多 2000 字符")
    elif all(type(entry) is bool for entry in entries):
        require(set(item) <= {"decision", "checks", "feedback"},
                "结论 JSON 只能包含 decision、checks（以及可选的 feedback）")
        for key in CHECK_KEYS:
            checks[key] = raw[key]
        reasons, feedback = _parse_sections(body)
        inline = item.get("feedback")
        if not feedback.strip() and isinstance(inline, str):
            feedback = inline.strip()
        for key in CHECK_KEYS:
            require(0 < len(reasons[key]) <= 500,
                    f"checks.{key}.reason 应为非空文本，最多 500 字符")
        require(0 < len(feedback) <= 2000, "feedback 应为非空文本，最多 2000 字符")
    else:
        raise Rejected(
            "评审结果需要 decision、checks（布尔值或含依据的对象），"
            "也可在结论 JSON 后逐行写六项依据与 feedback")
    _check_decision(decision, checks, solve_passed)
    return {"decision": decision, "checks": checks, "reasons": reasons,
            "feedback": feedback.strip()}


def resolve_recheck(review):
    """Resolve an unresolved recheck by check precedence: repair > evolve > accept."""
    require(isinstance(review, dict) and review.get("decision") == "recheck",
            "只能解析 recheck 评审")
    checks = review.get("checks")
    require(isinstance(checks, dict) and checks.keys() == CHECKS.keys(),
            "评审 checks 格式无效")
    if any(not checks[key] for key in REPAIR_CHECKS):
        decision = "repair"
    elif any(not checks[key] for key in EVOLVE_CHECKS):
        decision = "evolve"
    else:
        decision = "accept"
    return dict(review, decision=decision)


def _rank(candidate):
    gaps = candidate["gaps"]
    return (sum(1 for key in REPAIR_CHECKS if key in gaps),
            sum(1 for key in EVOLVE_CHECKS if key in gaps),
            len(gaps))


class Evolution:
    """Candidate history after package construction; rounds only advance on EVOLVE."""

    def __init__(self, limit):
        require(type(limit) is int and 1 <= limit <= MAX_EVOLUTIONS, "invalid evolution limit")
        self.limit = limit
        self.round = 0
        self.candidates = []
        self.best = None
        self.stop = None
        self.seen_designs = set()

    def duplicate(self, design_sha256):
        return design_sha256 in self.seen_designs

    def mark_unusable(self):
        if self.stop is None:
            self.stop = "unusable"

    def review(self, candidate, review):
        require(self.stop is None, "演化已结束，不能再评审候选版本")
        require(isinstance(candidate, dict)
                and set(CANDIDATE_FIELDS) <= set(candidate),
                "候选版本缺少必要字段")
        require(type(candidate["round"]) is int and candidate["round"] == self.round,
                "候选版本轮次与当前演化轮次不一致")
        require(type(candidate["version"]) is int and candidate["version"] >= 1,
                "候选版本号无效")
        require(isinstance(candidate["design_sha256"], str)
                and candidate["design_sha256"], "候选 design_sha256 无效")
        require(isinstance(candidate["pkg_dir"], str) and candidate["pkg_dir"],
                "候选 pkg_dir 无效")
        require(not self.duplicate(candidate["design_sha256"]),
                "不能重复评审相同设计")
        require(not any(item["version"] == candidate["version"] for item in self.candidates),
                "候选版本号重复")
        require(isinstance(review, dict), "评审结果格式无效")
        decision = review.get("decision")
        checks = review.get("checks")
        reasons = review.get("reasons")
        feedback = review.get("feedback")
        require(decision in FINAL_DECISIONS, "评审决策必须是 accept、evolve 或 repair")
        require(isinstance(checks, dict) and checks.keys() == CHECKS.keys()
                and all(type(value) is bool for value in checks.values()),
                "checks 必须含六项布尔值")
        require(isinstance(reasons, dict) and reasons.keys() == CHECKS.keys()
                and all(isinstance(value, str) and 0 < len(value.strip()) <= 500
                        for value in reasons.values()),
                "reasons 必须为六项判定各给非空依据，最多 500 字符")
        require(isinstance(feedback, str) and 0 < len(feedback.strip()) <= 2000,
                "feedback 应为非空文本，最多 2000 字符")
        _check_decision(decision, checks, True)
        item = dict(candidate)
        item["checks"] = {key: checks[key] for key in CHECK_KEYS}
        item["reasons"] = {key: reasons[key].strip() for key in CHECK_KEYS}
        item["feedback"] = feedback.strip()
        item["gaps"] = [key for key in CHECK_KEYS if not checks[key]]
        item["decision"] = decision
        self.seen_designs.add(candidate["design_sha256"])
        self.candidates.append(item)
        improved = self.best is None or _rank(item) < _rank(self.best)
        if improved:
            self.best = item
        if decision == "accept":
            self.stop = "accepted"
        elif decision == "evolve":
            if self.round >= self.limit:
                self.stop = "limit"
            else:
                self.round += 1
        if self.stop == "limit" and self.best is not None and any(
                key in self.best["gaps"] for key in REPAIR_CHECKS):
            self.stop = "unusable"
        return item

    def selected(self):
        if self.stop not in ("accepted", "limit") or self.best is None:
            return None
        if any(key in self.best["gaps"] for key in REPAIR_CHECKS):
            return None
        return self.best

    def feedback(self, item, repairs=None, max_repairs=None):
        require(isinstance(item, dict) and item.get("decision") in ("evolve", "repair"),
                "只有 evolve 或 repair 需要反馈")
        decision = item["decision"]
        marker = "EVOLVE" if decision == "evolve" else "REPAIR"
        solve = item.get("solve") if isinstance(item.get("solve"), dict) else {}
        status = solve.get("status", "unknown")
        lines = [
            f"==={marker}===",
            f"Trial Solver 盲解结果：{status}"
            f"（步数 {solve.get('steps', '?')}，终端调用 {solve.get('tool_calls', '?')}）。",
        ]
        if decision == "evolve":
            lines.append(
                f"第 {item.get('round', 0)} 轮评审决定 EVOLVE；初版之外最多 {self.limit} 轮演化，"
                f"请基于当前版本修改后重新提交，接下来为第 {self.round}/{self.limit} 轮。")
        else:
            count = ""
            if repairs is not None and max_repairs is not None:
                count = f"（累计修复 {repairs}/{max_repairs}）"
            lines.append(
                f"第 {item.get('round', 0)} 轮评审决定 REPAIR{count}；工程验收已通过，"
                "但题包存在需要修复的问题，修复不消耗演化轮次。")
        gaps = item.get("gaps") or []
        reasons = item.get("reasons") or {}
        if gaps:
            lines.append("未通过项：")
            for key in gaps:
                lines.append(f"- {key}（{CHECKS[key]}）：{reasons.get(key, '')}")
        feedback = (item.get("feedback") or "").strip()
        if feedback:
            lines.append("评审意见：" + feedback)
        if decision == "evolve":
            lines.append(
                "请消除上述缺陷后重新发送受影响的完整文件块；驱动会重新装配、工程验收，"
                "并由 Trial Solver 重新试解、Reviewer 独立评审。")
        else:
            lines.append(
                "请修复上述问题后重新发送受影响的完整文件块；驱动会重新装配、工程验收，"
                "并由 Trial Solver 重新试解、Reviewer 独立评审。")
        return "\n".join(lines)

    def summary(self):
        winner = self.selected()
        decisions = Counter(item["decision"] for item in self.candidates)
        return {
            "limit": self.limit,
            "rounds": max((item["round"] for item in self.candidates), default=0),
            "candidates": len(self.candidates),
            "stop": self.stop,
            "selected_round": winner["round"] if winner else None,
            "selected_version": winner["version"] if winner else None,
            "selected_decision": winner["decision"] if winner else None,
            "gaps": self.best["gaps"] if self.best else None,
            "decisions": dict(decisions),
            "rechecks": sum(item.get("rechecks", 0) for item in self.candidates),
        }
