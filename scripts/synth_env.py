"""env-v1 真环境出题驱动。

每题：三池抽样（environment 严格方向）→ 模型在仅含本题 `_env` 真实资产的
一次性沙箱里用 `===RUN===` 调研并提交 FILE → 凑齐槽位后自动装配、注入原始 `_env`
字节、替换占位符、沙箱预检与 `python -m foundry verify` → Trial Solver 独立试解
→ Reviewer 在另一副本核对试解轨迹、参考解、生成器与判分器 → Author 按反馈修改。
候选版本写入 versions/，选中版本冻结到正式目录后才由 Final Solver 盲解。
"""
import argparse
import concurrent.futures
import json
import os
import re
import secrets
import shlex
import shutil
import string
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
for _entry in (str(ROOT), str(SCRIPTS)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from evolution import (  # noqa: E402
    Evolution, MAX_EVOLUTIONS, MAX_RECHECKS, load_review_body, looks_like_review,
    parse_review, resolve_recheck,
)
from foundry.challenge import Challenge  # noqa: E402
from foundry.contracts import Rejected, encode, parse, require, sha, validate, validator  # noqa: E402
from foundry.files import File, read_file, safe_path  # noqa: E402
from foundry.limits import Limits  # noqa: E402
from foundry.registry import Registry  # noqa: E402
from foundry.sandbox import Sandbox  # noqa: E402
from foundry.session import Attempt  # noqa: E402
from synth_client import ApiClient, QuotaExhausted, parse_file_blocks, FILE_HEAD  # noqa: E402
from usage_audit import for_job, role_call  # noqa: E402

# 不使用 -I/-E：它们会忽略 PYTHONHASHSEED，使 collect/frozenset 常量的编译结果随哈希种子变化。
PYTHON = ["/usr/bin/python3", "-SB"]
DOCKERFILE = ["FROM scratch", "COPY assets/ /case/"]
PLACEHOLDER_RE = re.compile(r"@@[A-Z][A-Z0-9_]*@@")
MECH_RE = re.compile(r"^[a-z][a-z0-9_-]{2,47}$")
EXPECTED_SLOT = re.compile(r"""^EXPECTED\s*=\s*['"]@@TOKEN_SHA256@@['"]\s*$""", re.MULTILINE)
V2_CASE_RE = re.compile(r"^tests/(positive|negative)/[A-Za-z0-9][A-Za-z0-9._-]*\.json$")
MAX_VERIFIER_CASES = 8
DEFAULT_BLIND_STEPS = 20
REVIEW_COMMAND_LIMIT = 6
REVIEW_MAX_INVALID = 3
REVIEW_PHASE_RETRIES = 2


class ReviewFormatError(RuntimeError):
    """Reviewer exhausted its turns without a parseable verdict."""

REQUIRED_SLOTS = [
    "metadata.json", "instruction.md",
    "environment/Dockerfile", "environment/setup.sh", "environment/reset.sh",
    "generator/generate.py", "generator/parameters.json", "generator/validate.py",
    "solution/solve.sh", "solution/evidence.json",
    "tests/verify.py", "tests/positive/ready.json",
    "tests/negative/missing.json", "tests/negative/wrong-token.json",
]
OPTIONAL_SLOTS = {"solution/solve.py"}
MAX_TEMPLATES = 12

PACKAGE_SPEC = """- 调研沙箱：/case/_env 是本题真实资产的一次性可写副本（无网络、无 /flag、无 /payload、无仓库或密钥）；你可以用 bash、python3、gcc、binutils、strings 等做实验。
- 成品构建期：/case 由 environment/assets/ 物化（其中 _env/** 由驱动在构建前按原始字节放好），/payload 只读挂入本步脚本；generate.py 的 /payload 还包含 parameters.json。构建期没有 /flag，也没有 /payload/verify.py。setup.sh → generate.py → reset.sh 依次在独立沙箱中执行，跨阶段只复制 /case 文件快照。
- `_env/**` 在构建期不可增删改：setup.sh、generate.py、reset.sh 不能写、删或改 _env 下任何文件；派生文件写到其他路径。
- 服务题：主控为服务端与选手分别创建独立只读/可写 /case 快照，二者仅共享私有回环网络；只有服务端运行期能看到 /flag。service.executable 必须出现在最终公开快照中且具有可执行位（generate.py 里 os.chmod(..., 0o755)），其 sha256 由预检写入 metadata.service.sha256；environment/private/flag 由主控写入，模型不得写。
- 公开面扫描：最终公开文件集合必须与 metadata.public_files 完全一致；public_scan 检查公开文件名与内容，先做 NFKC 归一化与大小写折叠，检查泄漏前缀、敏感词邻近赋值、解题文档或脚本名等，并扫描二进制可打印片段、递归解码 base64 候选；任何残留占位符 @@[A-Z][A-Z0-9_]*@@ 也会使预检失败。
- 预检会按最终快照回填 metadata.public_files，校验两次独立构建一致、stdio-v2 控制用例（至少 1 份正例与 2 份负例，并为每份正例自动派生锚点负例）通过、参考解提交通过。"""


def redact(text, token=None, limit=None):
    """先脱敏（token 替换成 ***），再按 limit 截断。"""
    value = "" if text is None else str(text)
    if token:
        value = value.replace(token, "***")
        stripped = token.strip()
        if stripped and stripped != token:
            value = value.replace(stripped, "***")
    if limit is not None and len(value) > limit:
        value = value[:limit]
    return value


def new_token():
    return "flag{" + secrets.token_hex(16) + "}"


def build_env_brief(entry, assets, probe):
    """仅做纯字符串/JSON 整理，不执行任何环境代码。"""
    manifest = {rel: sha(f.data) for rel, f in assets.items()}
    raw_run = probe.get("run_stdout", "") if isinstance(probe, dict) else ""
    try:
        parsed_stdout = json.loads(raw_run) if isinstance(raw_run, str) else None
    except (ValueError, TypeError):
        parsed_stdout = None
    if parsed_stdout is not None:
        probe_body = parsed_stdout
    else:
        probe_body = (raw_run if isinstance(raw_run, str) else str(raw_run))[:2000]
    brief = {
        "identity": {
            "entry_id": entry["id"],
            "kind": entry["kind"],
            "software": {"name": entry["software"]["name"],
                         "version": entry["software"]["version"]},
            "directions": list(entry["directions"]),
            "source_uri": entry["source"]["uri"],
            "source_license": entry["source"]["license"],
            "asset_count": len(assets),
            "total_bytes": sum(len(f.data) for f in assets.values()),
            "manifest_sha256": sha(encode(manifest)),
        },
        "probe_summary": {
            "note": "入库沙箱真实运行摘要，仅供参考；题目不要求调用 probe.pyc。",
            "artifact": probe.get("artifact") if isinstance(probe, dict) else None,
            "artifact_sha256": probe.get("artifact_sha256") if isinstance(probe, dict) else None,
            "run_stdout": probe_body,
        },
        "files": [{"path": "_env/" + rel, "size_bytes": len(f.data)}
                  for rel, f in sorted(assets.items())],
    }
    files = brief["files"]
    total = len(files)
    while len(json.dumps(brief, ensure_ascii=False, indent=2)) > 6000 and files:
        keep = max(1, len(files) // 2)
        if keep == len(files):
            keep = len(files) - 1
        brief["files"] = files[:keep]
        brief["files_note"] = f"…共{total}项（已截断）"
        files = brief["files"]
    if len(brief["files"]) < total:
        brief["files_note"] = f"…共{total}项（已截断）"
    return brief


def open_research_terminal(assets, timeout_seconds=20):
    timeout = float(timeout_seconds)
    timeout = min(120.0, max(0.1, timeout))
    sandbox = Sandbox(limits=Limits(timeout_seconds=timeout))
    files = {"_env/" + rel: File(f.data) for rel, f in assets.items()}
    return sandbox.terminal(files, service=None)


def run_tool(terminal, command, *, max_chars=8000, reopen=None):
    if not isinstance(command, str) or not command.strip():
        return terminal, {"exit": -1, "output": "sandbox error: empty command"}
    if len(command.encode("utf-8", "replace")) > 65536:
        return terminal, {"exit": -1, "output": "sandbox error: command exceeds 65536 bytes"}
    try:
        result = terminal.command(command)
    except Exception as exc:
        try:
            terminal.close()
        except Exception:
            pass
        detail = str(exc)[:1000]
        new_terminal = reopen() if reopen is not None else None
        return new_terminal, {"exit": -1, "output": "sandbox error: " + detail}
    output = result["output"]
    if len(output) > max_chars:
        output = output[:max_chars] + "\n...[truncated]"
    return terminal, {"exit": result["exit"], "output": output}


def _resolve_pkg_dir(job):
    if job.get("pkg_dir"):
        return Path(job["pkg_dir"])
    base = job.get("out_dir") or job.get("run_dir")
    require(base is not None, "job 缺少 pkg_dir/out_dir")
    return Path(base) / job["id"]


def _write_bytes(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)
    path.chmod(mode)


def _json_error_detail(exc):
    cause = exc.__cause__
    if isinstance(cause, UnicodeDecodeError):
        return f"不是合法 UTF-8（偏移 {cause.start}）"
    if isinstance(cause, json.JSONDecodeError):
        return f"{cause.msg}（第 {cause.lineno} 行第 {cause.colno} 列）"
    if isinstance(cause, Rejected) and str(cause) and str(cause) != "invalid or ambiguous JSON":
        return str(cause)[:200]
    text = str(exc)
    return text[:200] if text and text != "invalid or ambiguous JSON" else "invalid or ambiguous JSON"


def _parse_labeled(path, text, limit=1 << 20):
    try:
        data = text.encode("utf-8")
    except UnicodeEncodeError:
        raise Rejected(f"{path}: JSON 解析失败: 不是合法 UTF-8") from None
    try:
        return parse(data, limit)
    except Rejected as exc:
        raise Rejected(f"{path}: JSON 解析失败: {_json_error_detail(exc)}") from None


def _v2_schema_issue(error):
    where = ".".join(map(str, error.absolute_path)) or "顶层"
    schema = error.schema if isinstance(error.schema, dict) else {}
    kind = error.validator
    if kind == "required":
        missing = [str(k) for k in error.validator_value
                   if not isinstance(error.instance, dict) or k not in error.instance]
        detail = "缺少必填键 " + ", ".join(missing)
        if where == "顶层" and "files" in missing:
            detail += '（无文件产物也须在顶层写 "files": {}）'
        return where, detail
    if kind == "additionalProperties":
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        extra = sorted(str(k) for k in error.instance if k not in props) \
            if isinstance(error.instance, dict) else []
        detail = "不允许的键 " + ", ".join(extra)
        if where == "submission" and "files" in extra:
            detail += "（files 必须与 submission 同级放在顶层，不能放进 submission）"
        return where, detail
    if kind == "type":
        expected = error.validator_value
        if isinstance(expected, list):
            expected = "/".join(map(str, expected))
        return where, f"类型必须是 {expected}"
    if kind == "const":
        return where, f"值必须为 {json.dumps(error.validator_value, ensure_ascii=False)}"
    if kind in ("maxLength", "maxProperties", "maxItems"):
        return where, f"超过上限 {error.validator_value}"
    if kind in ("minLength", "minProperties", "minItems"):
        return where, f"低于下限 {error.validator_value}"
    return where, "不符合用例 schema"


def _validate_v2_case_schema(path, value):
    errors = list(validator("verifier-case").iter_errors(value))
    if not errors:
        return
    issues = [f"{where} {detail}" for where, detail in
              (_v2_schema_issue(error) for error in errors[:4])]
    more = f"（另有 {len(errors) - 4} 处）" if len(errors) > 4 else ""
    raise Rejected(f"{path} 用例结构错误: " + "; ".join(issues) + more)


def _normalize_v2_case(raw):
    """缺顶层 files 时补 {}；误把 files 放进 submission 时移到顶层。"""
    if not isinstance(raw, dict) or "files" in raw:
        return raw, False
    submission = raw.get("submission")
    raw["files"] = submission.pop("files") if isinstance(submission, dict) and \
        "files" in submission else {}
    return raw, True


def _file_path_problem(path, verifier):
    if not isinstance(path, str) or not path:
        return "文件块路径必须是非空字符串"
    try:
        safe_path(path)
    except Rejected as exc:
        return f"非法文件路径: {path}（{exc}）"
    if path.startswith("environment/assets/"):
        rel = path[len("environment/assets/"):]
        if not rel or rel == "_env" or rel.startswith("_env/"):
            return f"禁止写入 environment/assets/_env/**（{path}）"
        return None
    if path in REQUIRED_SLOTS or path in OPTIONAL_SLOTS:
        return None
    if verifier == "stdio-v2" and V2_CASE_RE.fullmatch(path):
        return None
    return (f"未知的文件路径: {path}（只允许 14 个必填槽位、可选 solution/solve.py、"
            "tests/positive|negative/*.json（stdio-v2 总≤8）与 environment/assets/ 下非 _env 模板（≤12）；"
            "中间脚本请放 /tmp）")


def _file_batch_problem(files, existing, verifier):
    for path in sorted(files, key=str):
        problem = _file_path_problem(path, verifier)
        if problem:
            return problem + "。该批文件块未保存，请修正路径后重新提交。"
    merged = set(existing) | set(files)
    templates = [p for p in merged if p.startswith("environment/assets/")]
    if len(templates) > MAX_TEMPLATES:
        return (f"environment/assets 自有模板最多 {MAX_TEMPLATES} 个，本次提交后会达到 "
                f"{len(templates)} 个；该批文件块未保存，请精简后重新提交。")
    cases = [p for p in merged if V2_CASE_RE.fullmatch(p)]
    if verifier == "stdio-v2" and len(cases) > MAX_VERIFIER_CASES:
        return (f"verifier 用例最多 {MAX_VERIFIER_CASES} 个，本次提交后会达到 "
                f"{len(cases)} 个；该批文件块未保存，请精简后重新提交。")
    return None


def _validate_v2_cases(normalized, texts):
    case_paths = sorted(p for p in normalized
                        if p.startswith("tests/") and p != "tests/verify.py")
    require(len(case_paths) <= MAX_VERIFIER_CASES,
            f"verifier 用例最多 {MAX_VERIFIER_CASES} 个，实际 {len(case_paths)} 个")
    positives = [p for p in case_paths if p.startswith("tests/positive/")]
    negatives = [p for p in case_paths if p.startswith("tests/negative/")]
    require(positives and len(negatives) >= 2,
            "stdio-v2 需要至少 1 份正例和 2 份负例")
    for required in ("tests/positive/ready.json", "tests/negative/missing.json",
                     "tests/negative/wrong-token.json"):
        require(required in normalized, f"缺少验证用例 {required}")
    parsed_raw = {}
    parsed = {}
    for path in case_paths:
        raw = _parse_labeled(path, normalized[path])
        raw, raw_changed = _normalize_v2_case(raw)
        expanded = _parse_labeled(path, texts[path])
        expanded, expanded_changed = _normalize_v2_case(expanded)
        if raw_changed:
            normalized[path] = encode(raw).decode("utf-8")
        if raw_changed or expanded_changed:
            texts[path] = encode(expanded).decode("utf-8")
        _validate_v2_case_schema(path, raw)
        _validate_v2_case_schema(path, expanded)
        answer = raw["submission"]["answer"]
        require(isinstance(answer, dict), f"{path} 的 submission.answer 必须是 JSON 对象")
        anchor = answer.get("anchor")
        require(isinstance(anchor, str) and anchor.strip(),
                f"{path} 的 answer.anchor 必须是非空字符串")
        parsed_raw[path] = raw
        parsed[path] = expanded
    for path in positives:
        require(parsed_raw[path]["submission"]["answer"]["anchor"] == "@@TOKEN@@",
                f"{path} 的 answer.anchor 必须写 @@TOKEN@@")
    wrong_path = "tests/negative/wrong-token.json"
    require(parsed_raw[wrong_path]["submission"]["answer"]["anchor"] == "@@WRONG_TOKEN@@",
            "negative/wrong-token.json 的 answer.anchor 必须写 @@WRONG_TOKEN@@")
    require("@@TOKEN@@" not in normalized[wrong_path],
            "negative/wrong-token.json 不得包含 @@TOKEN@@")
    shapes = {encode({"submission": parsed[p]["submission"], "files": parsed[p]["files"]})
              for p in positives}
    missing_path = "tests/negative/missing.json"
    require(parsed_raw[missing_path]["submission"]["answer"]["anchor"] == "@@TOKEN@@",
            "negative/missing.json 的 answer.anchor 必须写 @@TOKEN@@")
    require(encode({"submission": parsed[missing_path]["submission"],
                    "files": parsed[missing_path]["files"]}) not in shapes,
            "negative/missing.json 必须在锚点之外与正例不同")


def assemble_package(model_files, job, env_entry, assets, seed_entry,
                     exemplar_entry=None, token=None, port=None, verifier=None):
    # 兼容 (model_files, job, env_entry, assets, sample_ids, token, port) 的调用形式。
    if port is None and isinstance(seed_entry, dict) and \
            {"seed_id", "exemplar_id"} <= set(seed_entry) and \
            isinstance(exemplar_entry, str) and isinstance(token, int):
        sample_ids = seed_entry
        real_token = exemplar_entry
        seed_entry = {"id": sample_ids["seed_id"]}
        exemplar_entry = {"id": sample_ids["exemplar_id"]}
        token, port = real_token, token
    require(token is not None and port is not None, "token/port 必须提供")
    require(seed_entry is not None and exemplar_entry is not None, "seed/exemplar 必须提供")
    verifier = "stdio-v1" if verifier is None else str(verifier)
    require(verifier in ("stdio-v1", "stdio-v2"), f"未知 verifier: {verifier}")
    service = bool(job.get("service", False))
    category = job["category"]
    port = int(port)
    token = str(token)
    require(re.fullmatch(r"[A-Za-z0-9_.+-]+", str(category)), "非法 category")
    safe_path(str(job["id"]))

    # 1. 路径白名单与文本解析
    normalized = {}
    for path, content in model_files.items():
        require(isinstance(path, str) and isinstance(content, str),
                "文件块必须是相对路径与 UTF-8 文本")
        safe_path(path)
        if path.startswith("environment/assets/"):
            rel = path[len("environment/assets/"):]
            require(rel and rel != "_env" and not rel.startswith("_env/"),
                    "禁止写入 environment/assets/_env/**")
        elif path in REQUIRED_SLOTS or path in OPTIONAL_SLOTS:
            pass
        elif verifier == "stdio-v2" and V2_CASE_RE.fullmatch(path):
            pass
        else:
            raise Rejected(
                f"禁止或未知的文件路径: {path}（只允许 14 个必填槽位、可选 solution/solve.py、"
                "tests/positive|negative/*.json（stdio-v2 总≤8）与 environment/assets/ 下非 _env 模板（≤12）；"
                "中间脚本请放 /tmp）")
        normalized[path] = content
    missing = [slot for slot in REQUIRED_SLOTS if slot not in normalized]
    require(not missing, "缺少必填文件块: " + ", ".join(missing))
    templates = [p for p in normalized if p.startswith("environment/assets/")]
    require(len(templates) <= MAX_TEMPLATES,
            f"environment/assets 自有模板最多 {MAX_TEMPLATES} 个，实际 {len(templates)} 个")

    design_sha = sha(encode({p: sha(c.encode("utf-8"))
                             for p, c in sorted(normalized.items())}))
    token_sha = sha(token.encode("utf-8"))
    wrong = "flag{toy_wrong_" + token_sha[:16] + "}"
    replacements = [
        ("@@ID@@", str(job["id"])),
        ("@@DIRECTION@@", str(category)),
        ("@@PORT@@", str(port)),
        ("@@TOKEN_SHA256@@", token_sha),
        ("@@WRONG_TOKEN@@", wrong),
        ("@@TOKEN@@", token),
    ]
    texts = {}
    for path, content in normalized.items():
        for key, value in replacements:
            content = content.replace(key, value)
        texts[path] = content

    require(EXPECTED_SLOT.search(normalized["tests/verify.py"]),
            'tests/verify.py 必须包含一行 EXPECTED = "@@TOKEN_SHA256@@"')
    expected_after = re.compile(
        r"""^EXPECTED\s*=\s*['"]%s['"]\s*$""" % re.escape(token_sha), re.MULTILINE)
    require(expected_after.search(texts["tests/verify.py"]),
            "tests/verify.py 的 EXPECTED 常量未按占位符替换")

    # 2. metadata 草稿
    meta_draft = _parse_labeled("metadata.json", texts["metadata.json"])
    require(isinstance(meta_draft, dict), "metadata.json 必须是 JSON 对象")
    prov_draft = meta_draft.get("provenance")
    require(isinstance(prov_draft, dict), "metadata 草稿必须包含 provenance.mechanism_family")
    mech = prov_draft.get("mechanism_family")
    require(isinstance(mech, str) and MECH_RE.fullmatch(mech),
            "mechanism_family 不合法（需满足 ^[a-z][a-z0-9_-]{2,47}$）")

    # 3. evidence
    try:
        evidence = _parse_labeled("solution/evidence.json", texts["solution/evidence.json"])
    except Rejected as exc:
        raise Rejected(
            "solution/evidence.json 解析失败（需严格 JSON 对象：observations 为 1–16 条"
            "不重复字符串数组，expected 为对象，不得有注释、尾逗号、重复键或额外顶层键）: "
            + str(exc).split("解析失败: ", 1)[-1]) from exc
    require(isinstance(evidence, dict), "evidence.json 必须是 JSON 对象")
    expected = evidence.get("expected")
    require(isinstance(expected, dict), "evidence.expected 必须是 JSON 对象")
    expected["token_sha256"] = token_sha
    texts["solution/evidence.json"] = encode(evidence).decode("utf-8")

    # 4. parameters
    params = _parse_labeled("generator/parameters.json", texts["generator/parameters.json"])
    require(isinstance(params, dict), "parameters.json 必须是 JSON 对象")
    if service:
        require("token" not in params, "service 题 parameters.json 不得包含 token 键")
        params["port"] = port
    else:
        params["token"] = token
    texts["generator/parameters.json"] = encode(params).decode("utf-8")

    # 5. verifier 控制用例
    if verifier == "stdio-v2":
        _validate_v2_cases(normalized, texts)
    else:
        ready = {"schema_version": 1, "answer": "ready"}
        cases = {
            "tests/positive/ready.json": {
                "submission": ready, "files": {"prize.txt": token + "\n"}},
            "tests/negative/missing.json": {
                "submission": ready, "files": {}},
            "tests/negative/wrong-token.json": {
                "submission": ready, "files": {"prize.txt": wrong + "\n"}},
        }
        for path, case in cases.items():
            texts[path] = encode(case).decode("utf-8")

    # 6. metadata 强制字段
    meta = dict(meta_draft)
    meta.pop("mechanism_family", None)
    package_split = job.get("package_split") or job.get("split") or "train"
    draft_public = meta.get("public_files")
    manifest = {rel: sha(f.data) for rel, f in assets.items()}
    require(assets, "环境资产为空")
    meta["schema_version"] = 1
    meta["id"] = job["id"]
    meta["split"] = package_split
    meta["directions"] = [category]
    meta["profile"] = "env-v1"
    meta["verifier"] = verifier
    meta["public_files"] = draft_public if isinstance(draft_public, list) else []
    meta["env"] = {
        "entry_id": env_entry["id"],
        "pool_split": env_entry["split"],
        "kind": env_entry["kind"],
        "asset_root": "_env",
        "manifest_sha256": sha(encode(manifest)),
        "injected_count": len(assets),
    }
    meta["provenance"] = {
        "seed_id": seed_entry["id"],
        "exemplar_id": exemplar_entry["id"],
        "mechanism_family": mech,
        "design_sha256": design_sha,
        "pipeline_version": "env-v1.0",
    }
    if service:
        draft_svc = meta_draft.get("service")
        require(isinstance(draft_svc, dict), "service 模式 metadata 草稿必须包含 service 对象")
        exe = draft_svc.get("executable")
        require(isinstance(exe, str) and exe, "service.executable 缺失")
        safe_path(exe)
        require(exe != "_env" and not exe.startswith("_env/"),
                "service.executable 不得位于 _env/**")
        draft_sha = draft_svc.get("sha256", "@@EXECUTABLE_SHA256@@")
        require(isinstance(draft_sha, str) and draft_sha, "service.sha256 必须为字符串")
        meta["service"] = {"executable": exe, "sha256": draft_sha,
                           "port": port, "private_flag": True}
    else:
        meta.pop("service", None)
    texts["metadata.json"] = encode(meta).decode("utf-8")

    # 7. 清空包目录并完整落盘
    pkg_dir = _resolve_pkg_dir(job)
    require(pkg_dir.resolve() != ROOT.resolve(), "unsafe package directory")
    if pkg_dir.exists():
        shutil.rmtree(pkg_dir)
    pkg_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    assets_root = pkg_dir / "environment" / "assets"
    assets_root.mkdir(parents=True, exist_ok=True)
    for rel, item in sorted(assets.items()):
        safe_path("_env/" + rel)
        _write_bytes(assets_root / "_env" / rel, item.data, 0o600)
    for path, content in sorted(texts.items()):
        _write_bytes(pkg_dir / path, content.encode("utf-8"), 0o600)
    if service:
        flag_path = pkg_dir / "environment" / "private" / "flag"
        flag_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(flag_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
        with os.fdopen(fd, "wb") as out:
            os.fchmod(out.fileno(), 0o400)
            out.write((token + "\n").encode("utf-8"))
    (pkg_dir / "trajectories").mkdir(mode=0o700)
    return {
        "design_sha256": design_sha,
        "mechanism_family": mech,
        "manifest_sha256": meta["env"]["manifest_sha256"],
        "injected_count": len(assets),
        "pkg_dir": str(pkg_dir),
    }


def _run_build_stage(sandbox, label, files, argv, payload):
    try:
        built, _ = sandbox.run(files, argv, payload=payload)
        return built
    except Rejected as exc:
        detail = ""
        replay_cmd = shlex.join(argv) + " 2>&1; echo __EXIT__=$?; exit 0"
        try:
            _, raw = sandbox.run(files, ["/bin/bash", "-c", replay_cmd], payload=payload)
            detail = raw.decode("utf-8", "replace")[-4000:]
        except Exception as replay_exc:
            detail = "replay failed: " + str(replay_exc)
        raise Rejected(f"{label} 失败: {exc}\n{detail}") from None


def preflight_and_wire(pkg_dir, service, port):
    pkg_dir = Path(pkg_dir)
    require((pkg_dir / "metadata.json").is_file(), "缺少 metadata.json")
    meta = parse(read_file(pkg_dir / "metadata.json", 1 << 20).data)
    try:
        limits = Limits(**meta.get("runtime", {}))
    except (TypeError, ValueError) as exc:
        raise Rejected(f"runtime 配置无效: {exc}") from None
    try:
        env = limits.capture(pkg_dir / "environment")
        flag = env.pop("private/flag", None)
        require(set(k for k in env if not k.startswith("assets/")) ==
                {"Dockerfile", "setup.sh", "reset.sh"}, "bad environment layout")
        docker = env["Dockerfile"].data.decode().strip().splitlines()
        require(docker == DOCKERFILE, "unsupported Dockerfile")
        setup_script = env["setup.sh"]
        reset_script = env["reset.sh"]
        case_files = {k[len("assets/"):]: v for k, v in env.items() if k.startswith("assets/")}
        gen = {}
        for name in ("generate.py", "parameters.json"):
            gen[name] = read_file(pkg_dir / "generator" / name, 1 << 20)
        validate_py = pkg_dir / "generator" / "validate.py"
        require(validate_py.is_file(), "缺少 generator/validate.py")
    except Rejected:
        raise
    except Exception as exc:
        raise Rejected(f"读取题包失败: {exc}") from None

    if service:
        require(flag is not None, "service 题缺少 environment/private/flag")
    else:
        require(flag is None, "offline 题不得包含 environment/private/flag")
        require("service" not in meta, "offline 题 metadata 不得包含 service")
    initial_env = {k: sha(v.data) for k, v in case_files.items() if k.startswith("_env/")}
    require(initial_env, "题包缺少注入的 _env/** 资产")

    sandbox = Sandbox(limits=limits)
    current = case_files
    stages = [
        ("setup.sh", ["/bin/bash", "-eu", "/payload/setup.sh"],
         {"setup.sh": setup_script}),
        ("generate.py", PYTHON + ["/payload/generate.py"],
         {"generate.py": gen["generate.py"], "parameters.json": gen["parameters.json"]}),
        ("reset.sh", ["/bin/bash", "-eu", "/payload/reset.sh"],
         {"reset.sh": reset_script}),
    ]
    for label, argv, payload in stages:
        current = _run_build_stage(sandbox, label, current, argv, payload)
        final_env = {k: sha(v.data) for k, v in current.items() if k.startswith("_env/")}
        require(final_env == initial_env,
                f"{label} 篡改了 _env/**（注入资产在构建期不可增删改）")

    public = sorted(current)
    require(0 < len(public) <= 256, f"公开文件数量 {len(public)} 超过上限 256")
    meta["public_files"] = public
    service_sha = None
    if service:
        svc = meta.get("service")
        require(isinstance(svc, dict), "service 模式 metadata 缺少 service 对象")
        exe = svc.get("executable")
        require(isinstance(exe, str) and exe, "service.executable 缺失")
        try:
            safe_path(exe)
        except Rejected:
            raise Rejected("service.executable 路径不合法") from None
        require(exe != "_env" and not exe.startswith("_env/"),
                "service.executable 不得位于 _env/**")
        require(exe in current, f"service.executable 不在最终公开文件中: {exe}")
        require(current[exe].executable,
                f"service 可执行文件缺少可执行位，请在 generate.py 中 os.chmod('{exe}', 0o755)")
        service_sha = sha(current[exe].data)
        svc["sha256"] = service_sha
        svc["port"] = int(port)
        svc["private_flag"] = True
    validate("metadata", meta)
    (pkg_dir / "metadata.json").write_bytes(encode(meta))

    leftovers = []
    for path in sorted(pkg_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(pkg_dir).as_posix()
        if rel.startswith("trajectories/") or rel == "environment/private/flag":
            continue
        data = path.read_bytes()
        if b"\x00" in data:
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        found = sorted(set(PLACEHOLDER_RE.findall(text)))
        if found:
            leftovers.append(f"{rel}: {', '.join(found)}")
    require(not leftovers, "残留占位符: " + "; ".join(leftovers))

    proc = subprocess.run(
        [sys.executable, "-m", "foundry", "verify", str(pkg_dir)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=600)

    def last_json(stream):
        for line in reversed(stream.splitlines()):
            line = line.strip()
            if not line:
                continue
            try:
                return parse(line.encode("utf-8"), 1 << 20)
            except Exception:
                return None
        return None

    if proc.returncode != 0:
        err_obj = last_json(proc.stderr)
        detail = err_obj.get("error") if isinstance(err_obj, dict) and "error" in err_obj \
            else (proc.stderr or proc.stdout)
        raise Rejected(f"foundry verify 失败 (rc={proc.returncode}): {str(detail)[-3000:]}")
    report = last_json(proc.stdout)
    require(isinstance(report, dict), "foundry verify 输出无法解析")
    verdict = report.get("verdict")
    require(isinstance(verdict, dict) and verdict.get("passed") is True,
            f"verdict 未通过: {verdict}")
    controls = report.get("controls")
    if meta.get("verifier") == "stdio-v2":
        require(isinstance(controls, dict) and
                set(controls) == {"positive", "negative", "derived_negative"} and
                controls["positive"] >= 1 and controls["negative"] >= 2 and
                controls["derived_negative"] == controls["positive"],
                f"stdio-v2 controls 不合法: {controls}")
    else:
        require(controls == {"negative": 2, "positive": 1},
                f"controls 必须为 positive=1, negative=2，实际: {controls}")
    require(report.get("initial_sha256") == report.get("reset_sha256"),
            "initial_sha256 与 reset_sha256 不一致")
    if service:
        require(isinstance(report.get("service"), dict) and
                report["service"].get("sha256") == service_sha,
                "service 摘要不一致")
    return {
        "initial_sha256": report["initial_sha256"],
        "reset_sha256": report["reset_sha256"],
        "controls": report["controls"],
        "verdict": verdict,
        "public_files": public,
        "service_sha256": service_sha,
        "independent_builds": report.get("independent_builds"),
    }


RUN_HEAD = re.compile(r"^===RUN===$")


MARKER_RUN = re.compile(r"^={3}\s*RUN\s*={3}$")
MARKER_END = re.compile(r"^={3}\s*END\s*={3}$")
MARKER_FILE = re.compile(r"^={3}\s*FILE\s+(.+?)\s*={3}$")
DSML_BAR = r"[|｜]"
DSML_OPEN = r"<\s*" + DSML_BAR + r"\s*DSML\s*" + DSML_BAR
DSML_CLOSE = r"</\s*" + DSML_BAR + r"\s*DSML\s*" + DSML_BAR
DSML_INVOKE = re.compile(
    DSML_OPEN + r'\s*invoke\s+name\s*=\s*"([A-Za-z0-9_]+)(?:=+)?"?\s*>?')
DSML_PARAM = re.compile(
    DSML_OPEN + r'\s*parameter\s+name\s*=\s*"([^"]+)"[^>]*>(.*?)(?='
    + DSML_CLOSE + r'\s*parameter\s*>|\Z)', re.S)
DSML_CLOSE_LINE = re.compile(
    r"^" + DSML_CLOSE + r"\s*(?:parameter|invoke|calls)\s*>$")


def _clean_marker(line):
    """去掉整行外层的 Markdown 装饰（引用符、反引号、粗体/斜体等）。"""
    value = line.strip()
    changed = True
    while changed and value:
        changed = False
        if value.startswith(">"):
            value = value[1:].strip()
            changed = True
        for char in ("`", "*", "_", "~"):
            if len(value) >= 2 and value.startswith(char) and value.endswith(char):
                value = value[1:-1].strip()
                changed = True
    return value


def _run_marker(line):
    return bool(MARKER_RUN.match(_clean_marker(line)))


def _design_marker(line):
    return _clean_marker(line) == "===DESIGN==="


def _end_marker(line):
    value = _clean_marker(line)
    return bool(MARKER_END.match(value) or DSML_CLOSE_LINE.match(value))


def _file_marker(line):
    match = MARKER_FILE.match(_clean_marker(line))
    if not match:
        return None
    path = match.group(1).strip().strip("`\"'")
    if path.lower().startswith("path="):
        path = path[5:].strip().strip("`\"'")
    return path or None


def _trim_dsml_command(value):
    value = value.replace("\r\n", "\n")
    value = re.sub(
        r"\n?(?:" + DSML_CLOSE + r"\s*(?:parameter|invoke|calls)\s*>\s*)+$",
        "", value)
    lines = value.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and (not lines[-1].strip() or lines[-1].strip() == "===END==="):
        lines.pop()
    return "\n".join(lines)


def _trim_dsml_file_content(value):
    value = value.replace("\r\n", "\n")
    value = re.sub(
        r"\n?(?:" + DSML_CLOSE + r"\s*(?:parameter|invoke|calls)\s*>\s*)+$",
        "", value)
    if value.startswith("\n"):
        value = value[1:]
    return value


def _parse_dsml_action(text):
    """兜底解析模型偶发的 DeepSeek 原生 DSML 工具调用文本。"""
    matches = list(DSML_INVOKE.finditer(text))
    if not matches:
        return None
    closed = bool(re.search(DSML_CLOSE + r"\s*(?:parameter|invoke|calls)\s*>", text)) or any(
        line.strip() == "===END===" for line in text.split("\n"))
    if not closed:
        raise ValueError("DSML 动作块未闭合（需要 ===END=== 或闭合标签）")
    kinds = set()
    commands = []
    files = {}
    file_names = ("FILE", "WRITE", "WRITE_FILE", "CREATE_FILE", "SAVE_FILE")
    run_names = ("RUN", "BASH", "SHELL", "EXEC", "COMMAND")
    for pos, match in enumerate(matches):
        name = match.group(1).upper()
        start = match.end()
        end = matches[pos + 1].start() if pos + 1 < len(matches) else len(text)
        body = text[start:end]
        params = {}
        for pm in DSML_PARAM.finditer(body):
            key = pm.group(1).strip().lower()
            if key not in params:
                params[key] = pm.group(2)
        is_run = name in run_names or (
            name not in file_names and any(k in params for k in ("command", "cmd", "script")))
        if is_run:
            kinds.add("run")
            command = None
            for key in ("command", "cmd", "script", "input", "bash"):
                if key in params:
                    command = params[key]
                    break
            if command is None:
                if name in run_names:
                    command = next(iter(params.values()), body)
                else:
                    raise ValueError(f"未知 DSML 动作: {name}")
            command = _trim_dsml_command(command)
            if not command.strip():
                raise ValueError("RUN 命令为空")
            commands.append(command)
            continue
        if name in file_names:
            kinds.add("file")
            path = None
            used_key = None
            for key in ("path", "file_path", "filepath", "filename", "target", "name"):
                if key in params:
                    path = params[key].strip()
                    used_key = key
                    break
            if not path:
                raise ValueError("DSML FILE 缺少路径参数")
            path = path.strip().strip("`\"'")
            if path.lower().startswith("path="):
                path = path[5:].strip().strip("`\"'")
            content = None
            for key in ("content", "text", "data", "body", "value"):
                if key in params:
                    content = params[key]
                    break
            if content is None:
                remaining = [(k, v) for k, v in params.items() if k != used_key]
                if len(remaining) == 1:
                    content = remaining[0][1]
            if content is None:
                content = body
            content = _trim_dsml_file_content(content)
            if path in files:
                raise ValueError(f"重复文件块: {path}")
            files[path] = content
            continue
        raise ValueError(f"未知 DSML 动作: {name}")
    if len(kinds) > 1:
        raise ValueError("一轮只能包含一个动作，不能混合 RUN 与 FILE")
    if kinds == {"run"}:
        return {"kind": "run", "command": "\n".join(commands)}
    if kinds == {"file"}:
        if not files:
            raise ValueError("没有解析到文件块")
        return {"kind": "files", "files": files}
    return None


def parse_action(text):
    """提取唯一动作：一个 RUN、一个 DESIGN 或一组 FILE 块。"""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("空回复")
    normalized = text.replace("\r\n", "\n")
    lines = normalized.split("\n")
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    lines = lines[start:end]
    if lines and lines[0].strip().startswith("```") and lines[-1].strip() == "```":
        lines = lines[1:-1]
    blocks = []
    index = 0
    while index < len(lines):
        current = lines[index].strip()
        path = _file_marker(current)
        if _run_marker(current) or _design_marker(current):
            kind = "design" if _design_marker(current) else "run"
            body = []
            index += 1
            closed = False
            while index < len(lines):
                if _end_marker(lines[index]):
                    closed = True
                    index += 1
                    break
                if _run_marker(lines[index]) or _file_marker(lines[index]) or _design_marker(lines[index]):
                    raise ValueError("一轮只能包含一个动作")
                body.append(lines[index])
                index += 1
            if not closed:
                raise ValueError(f"{kind.upper()} 块未闭合（需要 ===END===）")
            if not "\n".join(body).strip():
                raise ValueError(f"{kind.upper()} 块为空")
            blocks.append((kind, None, body))
            continue
        if path:
            body = []
            index += 1
            closed = False
            while index < len(lines):
                if _end_marker(lines[index]):
                    closed = True
                    index += 1
                    break
                body.append(lines[index])
                index += 1
            if not closed:
                raise ValueError(f"文件块未闭合: {path}")
            blocks.append(("file", path, body))
            continue
        index += 1
    if not blocks:
        if "DSML" in normalized:
            action = _parse_dsml_action(normalized)
            if action is not None:
                return action
        raise ValueError("未找到动作块")
    kinds = {block[0] for block in blocks}
    if len(kinds) > 1:
        raise ValueError("一轮只能包含一个动作，不能混合不同类型的块")
    if kinds == {"design"}:
        if len(blocks) != 1:
            raise ValueError("一次只能提交一个 DESIGN")
        return {"kind": "design", "body": "\n".join(blocks[0][2])}
    if kinds == {"run"}:
        if len(blocks) > 1:
            raise ValueError("一轮只能包含一个 RUN 或 FILE 动作")
        return {"kind": "run", "command": "\n".join(blocks[0][2])}
    chunks = []
    for _, path, body in blocks:
        chunks.append(f"===FILE {path}===\n")
        chunks.extend(line + "\n" for line in body)
        chunks.append("===END===\n")
    files, problems = parse_file_blocks("".join(chunks))
    if problems:
        raise ValueError("; ".join(problems))
    if not files:
        raise ValueError("没有解析到文件块")
    return {"kind": "files", "files": files}


def _atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp." + secrets.token_hex(6))
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _atomic_write_json(path, value):
    _atomic_write(path, (json.dumps(value, ensure_ascii=False, indent=2,
                                    allow_nan=False) + "\n").encode("utf-8"))


def _accumulate_usage(tokens, usage):
    if not isinstance(usage, dict):
        return
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = usage.get(key, 0)
        if isinstance(value, int) and not isinstance(value, bool):
            tokens[key] += value


def _empty_solve_report():
    return {"status": "budget", "steps": 0, "tool_calls": 0,
            "tokens": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}


def _clip_text(value, limit):
    text = "" if value is None else str(value)
    if len(text) > limit:
        return text[:limit] + "…[截断]"
    return text


def _trial_transcript(log_file, token, output_cap=1200, total_cap=24000):
    """Only hand off Trial Solver evidence. Mask private values before clipping."""
    entries = []
    path = Path(log_file)
    if path.is_file():
        for raw in path.read_bytes().splitlines():
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            require(row.get("actor") == "trial_solver", "expected a Trial Solver trajectory")
            event = row.get("event")
            if event not in ("command", "submission", "verdict", "error"):
                continue
            data = row.get("data") if isinstance(row.get("data"), dict) else {}
            data = _redact_data(data, token)
            if event == "command":
                entries.append({
                    "event": "command",
                    "command": _clip_text(data.get("command"), 4000),
                    "exit": data.get("exit"),
                    "output": _clip_text(data.get("output"), output_cap),
                })
            elif event == "submission":
                submission = data.get("submission")
                encoded = json.dumps(submission, ensure_ascii=False)
                if len(encoded) > 4000:
                    entries.append({"event": "submission",
                                    "submission_truncated": encoded[:4000] + "…[截断]"})
                else:
                    entries.append({"event": "submission", "submission": submission})
            elif event == "verdict":
                entries.append({"event": "verdict", "verdict": data.get("verdict")})
            elif event == "error":
                item = {"event": "error", "phase": data.get("phase")}
                if isinstance(data.get("command"), str):
                    item["command"] = _clip_text(data["command"], 500)
                entries.append(item)

    def size():
        return len(json.dumps(entries, ensure_ascii=False))

    if size() > total_cap:
        for item in entries:
            if item.get("event") == "command":
                item["output"] = _clip_text(item.get("output"), 400)
    dropped = 0
    while entries and size() > total_cap:
        entries.pop(0)
        dropped += 1
    if dropped:
        entries.insert(0, {"event": "note",
                           "text": f"更早的 {dropped} 条解题记录已省略"})
    return entries


def _solve_attempt(challenge, api, budget, output_chars, actor):
    """Trial and final solvers get the same public interface, never the review context."""
    require(actor in ("trial_solver", "solver"), "invalid solve role")
    report = _empty_solve_report()
    try:
        protocol = (ROOT / "prompts/env_blind.txt").read_text(encoding="utf-8")
        with Attempt(challenge, actor=actor) as attempt:
            report["attempt"] = attempt.name
            messages = [{"role": "system", "content": protocol},
                        {"role": "user", "content": attempt.prompt}]
            for step in range(1, budget + 1):
                report["steps"] = step
                reply = role_call(api, messages, "trial" if actor == "trial_solver" else "final")
                _accumulate_usage(report["tokens"], reply.get("usage"))
                content = (reply.get("content") or "").strip()
                if content.startswith(("```json\n", "```\n")) and content.endswith("\n```"):
                    content = content.split("\n", 1)[1][:-4]
                try:
                    require(reply.get("finish_reason") != "length", "truncated")
                    action = parse(content.encode(), 65536)
                    require(isinstance(action, dict) and len(action) == 1, "invalid action")
                    if "submit" in action:
                        validate("submission", action["submit"])
                    elif "command" in action:
                        require(isinstance(action["command"], str) and action["command"].strip()
                                and "\x00" not in action["command"], "invalid command")
                    else:
                        require(action.get("skip") is True, "invalid action")
                except Rejected:
                    messages.append({"role": "user",
                                     "content": "请按协议返回一个完整的 JSON 动作。"})
                    continue
                if "submit" in action:
                    verdict = attempt.submit(action["submit"])
                    report["status"] = "passed" if verdict["passed"] else "rejected"
                    break
                if "skip" in action:
                    report["status"] = "skipped"
                    break
                report["tool_calls"] += 1
                reset_note = ""
                try:
                    observation = attempt.command(action["command"])
                except Exception as exc:
                    detail = str(exc)[:300]
                    output = "sandbox error: " + detail
                    if "output limit" in detail:
                        output += ("（单条命令输出超过 256 KiB 上限；"
                                   "请用 head/tail/sed/grep/wc 等缩小输出）")
                    observation = {"exit": -1, "output": output}
                    try:
                        attempt.reset()
                        reset_note = "\n（终端已重置，/case 已恢复初始状态）"
                    except Exception:
                        reset_note = "\n（终端重置失败）"
                observation["output"] = observation["output"][:output_chars]
                messages.extend([{"role": "assistant", "content": content},
                                 {"role": "user",
                                  "content": encode(observation).decode() + reset_note}])
    except QuotaExhausted:
        report["status"] = "quota_exhausted"
    except Exception as exc:
        # Provider errors may contain the submission. Keep them out of public summaries.
        report.update(status="error", error_type=type(exc).__name__)
    return report


def _trial_solve(challenge, api, budget, output_chars, trial_solver_tokens):
    """Finish the public-only trial before assembling any private review material."""
    report = _solve_attempt(challenge, api, budget, output_chars, "trial_solver")
    _accumulate_usage(trial_solver_tokens, report["tokens"])
    if report["status"] == "quota_exhausted":
        raise QuotaExhausted("Trial Solver 试解阶段额度耗尽")
    if report["status"] == "error":
        raise RuntimeError("Trial Solver 试解阶段异常: " + str(report.get("error_type")))
    return report


def _blind_evaluation(pkg_dir, initial_sha256, api, budget, output_chars):
    """Final Solver after freeze. Keep the existing solver actor for published traces."""
    try:
        challenge = Challenge(pkg_dir)
        require(challenge.build()["initial_sha256"] == initial_sha256,
                "blind snapshot mismatch")
    except Exception as exc:
        report = _empty_solve_report()
        report.update(status="error", error_type=type(exc).__name__)
        return report
    return _solve_attempt(challenge, api, budget, output_chars, "solver")


def _redact_review(review, token):
    if not token:
        return review
    return {
        "decision": review["decision"],
        "checks": dict(review["checks"]),
        "reasons": {key: redact(text, token) for key, text in review["reasons"].items()},
        "feedback": redact(review["feedback"], token),
    }


def _strip_fence(text):
    content = text.strip()
    if content.startswith(("```json\n", "```\n")) and content.endswith("\n```"):
        content = content.split("\n", 1)[1][:-4]
    return content


def _redact_data(value, token):
    if not token:
        return value
    if isinstance(value, str):
        return redact(value, token)
    if isinstance(value, list):
        return [_redact_data(item, token) for item in value]
    if isinstance(value, dict):
        return {redact(key, token): _redact_data(item, token) for key, item in value.items()}
    return value


def _review_payload(challenge, brief, category, service, solve_report,
                    review_round, max_evolutions, step_limit, token):
    """Hand off the trial evidence and selected source files, never private test cases."""
    pkg_dir = Path(challenge.path)
    trial_log = pkg_dir / "trajectories" / solve_report["attempt"] / "events.jsonl"
    transcript = _trial_transcript(trial_log, token)
    if solve_report["status"] == "skipped":
        transcript.append({"event": "skip"})
    meta = challenge.meta
    instruction = redact(challenge.instruction, token)
    solution_files = {}
    for rel in ("solution/solve.sh", "solution/solve.py"):
        path = pkg_dir / rel
        if path.is_file():
            solution_files[rel] = redact(path.read_text(encoding="utf-8"), token)
    generator_logic = {}
    for rel in ("generator/generate.py", "generator/validate.py"):
        path = pkg_dir / rel
        if path.is_file():
            generator_logic[rel] = redact(path.read_text(encoding="utf-8"), token)
    verifier = challenge.verifier.data.decode("utf-8")
    if token:
        verifier = verifier.replace(sha(token.encode("utf-8")), "@@TOKEN_SHA256@@")
    identity = brief.get("identity", {}) if isinstance(brief, dict) else {}
    env_files = brief.get("files", []) if isinstance(brief, dict) else []
    context = {
        "category": category,
        "mode": "service" if service else "offline",
        "software": identity.get("software"),
        "directions": identity.get("directions"),
        "source_uri": identity.get("source_uri"),
        "asset_count": identity.get("asset_count"),
        "total_bytes": identity.get("total_bytes"),
        "env_files": env_files[:60],
        "public_files": meta.get("public_files", []),
    }
    if len(env_files) > 60:
        context["env_files_note"] = f"仅列出前 60 个环境资产，共 {len(env_files)} 个"
    return _redact_data({
        "phase": "评审",
        "task_context": context,
        "review_round": review_round,
        "max_evolutions": max_evolutions,
        "instruction": instruction,
        "solve_report": {
            "status": solve_report["status"],
            "steps": solve_report["steps"],
            "tool_calls": solve_report["tool_calls"],
            "step_limit": step_limit,
        },
        "solve_trajectory": transcript,
        "reference_solution": {
            "verified_by_foundry_verify": True,
            "files": solution_files,
        },
        "generator_logic": generator_logic,
        "verifier_logic": {"tests/verify.py": verifier},
        "request": ("核对 Trial Solver 的试解轨迹、参考解、生成器与判分器，"
                    "逐项给出评审依据和最终决策。"),
    }, token)


def _evaluate_review(challenge, payload, api, output_chars, solve_passed, token,
                     reviewer_tokens):
    """Independent Reviewer with a clean terminal and no submission action."""
    protocol = (ROOT / "prompts/env_review.txt").read_text(encoding="utf-8")
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    commands = 0
    invalid = 0
    problem = None
    max_turns = REVIEW_COMMAND_LIMIT + REVIEW_MAX_INVALID + 3
    with Attempt(challenge, actor="reviewer",
                 prompt=ROOT / "prompts/env_review.txt") as attempt:
        messages = [
            {"role": "system", "content": protocol},
            {"role": "user",
             "content": json.dumps(payload, ensure_ascii=False, indent=2)},
        ]
        for _ in range(max_turns):
            reply = role_call(api, messages, "review")
            if not isinstance(reply, dict):
                reply = {}
            _accumulate_usage(usage, reply.get("usage"))
            _accumulate_usage(reviewer_tokens, reply.get("usage"))
            content = reply.get("content") if isinstance(reply.get("content"), str) else ""
            if not content.strip() or reply.get("finish_reason") == "length":
                problem = "回复被截断或为空"
                invalid += 1
                if invalid >= REVIEW_MAX_INVALID:
                    raise ReviewFormatError("评审代理未返回合法结果: " + problem)
                messages.append({"role": "user", "content":
                                 "上次输出无效（被截断或为空）。请继续用 "
                                 "{\"command\":\"...\"} 检查，或直接输出最终评审："
                                 "第一行是 {\"decision\":\"...\",\"checks\":{六项布尔值}}，"
                                 "空一行后逐行写 grounded:、discoverable:、sound:、"
                                 "no_recipe:、no_shortcut:、dependency: 的依据"
                                 "（每项≤500字），最后写 feedback: 反馈（≤2000字）。"})
                continue
            body = _strip_fence(content)
            parsed = None
            parse_problem = None
            try:
                parsed = load_review_body(
                    body, 65536, preferred=("decision", "command"),
                    accept=lambda value: (
                        set(value) == {"command"} or looks_like_review(value)))
            except Rejected as exc:
                parse_problem = str(exc)
            if isinstance(parsed, dict) and set(parsed) == {"command"}:
                command = parsed.get("command")
                if not (isinstance(command, str) and command.strip()
                        and "\x00" not in command
                        and len(command.encode("utf-8")) <= 65536):
                    problem = "command 必须是非空 Bash 命令文本（≤64 KiB）"
                    invalid += 1
                    if invalid >= REVIEW_MAX_INVALID:
                        raise ReviewFormatError("评审代理未返回合法结果: " + problem)
                    messages.append({"role": "assistant", "content": content})
                    messages.append({"role": "user", "content": redact(
                        f"上次输出不合法：{problem}。请修正后重试。", token, 2000)})
                    continue
                if commands >= REVIEW_COMMAND_LIMIT:
                    messages.append({"role": "assistant", "content": content})
                    messages.append({"role": "user", "content":
                                     "检查命令预算已用尽，请根据现有材料直接输出最终评审："
                                     "第一行 {\"decision\":\"...\",\"checks\":{六项布尔值}}，"
                                     "空一行后逐行写六项依据和 feedback: 反馈。"})
                    continue
                commands += 1
                reset_note = ""
                try:
                    observation = attempt.command(command)
                except Exception as exc:
                    detail = str(exc)[:300]
                    output = "sandbox error: " + detail
                    if "output limit" in detail:
                        output += ("（单条命令输出超过 256 KiB 上限；"
                                   "请用 head/tail/sed/grep/wc 等缩小输出）")
                    observation = {"exit": -1, "output": output}
                    try:
                        attempt.reset()
                        reset_note = "\n（评审终端已重置，/case 已恢复初始状态）"
                    except Exception:
                        reset_note = "\n（评审终端重置失败）"
                observation["output"] = redact(observation["output"], token, output_chars)
                messages.extend([
                    {"role": "assistant", "content": content},
                    {"role": "user",
                     "content": encode(observation).decode() + reset_note},
                ])
                continue
            try:
                if parse_problem is not None:
                    raise Rejected(parse_problem)
                review = parse_review(body, solve_passed=solve_passed,
                                      preparsed=parsed)
                review = _redact_review(review, token)
                return {"review": review, "attempts": invalid + 1, "usage": usage,
                        "commands": commands, "review_attempt": attempt.name}
            except Rejected as exc:
                problem = redact(str(exc), token, 2000)
                invalid += 1
                if invalid >= REVIEW_MAX_INVALID:
                    head = redact(body[:400], token, 400)
                    tail = (redact(body[-200:], token, 200)
                            if len(body) > 400 else "")
                    detail = ""
                    if head.strip():
                        detail = "；最后输出片段: " + head
                        if tail.strip():
                            detail += " ... " + tail
                    raise ReviewFormatError(
                        "评审代理未返回合法结果: " + problem + detail)
                messages.append({"role": "assistant", "content": content})
                hint = redact(
                    f"上次输出不合法：{problem}。你可以继续用 {{\"command\":\"...\"}} 检查；"
                    "若已完成检查，请输出最终评审：第一行是 "
                    "{\"decision\":\"...\",\"checks\":{六项布尔值}}，空一行后逐行写 "
                    "grounded:、discoverable:、sound:、no_recipe:、no_shortcut:、"
                    "dependency: 的依据（每项≤500字），最后写 feedback: 反馈（≤2000字）。",
                    token, 2000)
                messages.append({"role": "user", "content": hint})
                continue
    raise ReviewFormatError("评审代理未在步数上限内提交结果")


def _trial_and_review_candidate(pkg_dir, initial_sha256, brief, category, service, api,
                                blind_steps, output_chars, evolution, token,
                                trial_solver_tokens, reviewer_tokens):
    """Each pass gives Trial Solver and Reviewer separate Attempts from the same snapshot."""
    challenge = Challenge(pkg_dir)
    require(challenge.build()["initial_sha256"] == initial_sha256,
            "reviewer snapshot mismatch")
    passes = []
    rechecks = 0
    while True:
        report = _trial_solve(challenge, api, blind_steps, output_chars, trial_solver_tokens)
        solve_passed = report["status"] == "passed"
        payload = _review_payload(
            challenge, brief, category, service, report,
            evolution.round, evolution.limit, blind_steps, token)
        phase_retries = 0
        while True:
            try:
                evaluation = _evaluate_review(
                    challenge, payload, api, output_chars, solve_passed, token,
                    reviewer_tokens)
                break
            except ReviewFormatError:
                # Retry only the Review phase with the same snapshot and Trial
                # report; Author work and the Trial Solver run stay intact.
                if phase_retries >= REVIEW_PHASE_RETRIES:
                    raise
                phase_retries += 1
        review = evaluation["review"]
        passes.append({
            "solve": report,
            "review": review,
            "attempts": evaluation["attempts"],
            "commands": evaluation["commands"],
            "review_attempt": evaluation["review_attempt"],
            "phase_retries": phase_retries,
            "usage": evaluation["usage"],
        })
        if review["decision"] == "recheck":
            if rechecks < MAX_RECHECKS:
                rechecks += 1
                continue
            resolved = resolve_recheck(review)
            passes[-1]["resolved_decision"] = resolved["decision"]
            review = resolved
        break
    return {
        "round": evolution.round,
        "solve": passes[-1]["solve"],
        "review": review,
        "review_passes": passes,
        "rechecks": rechecks,
    }


def _freeze_package(source, target):
    source = Path(source)
    target = Path(target)
    require(source.is_dir() and (source / "metadata.json").is_file(),
            "冻结源题包不完整")
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target)
    return target


def _candidate_log(item, rid):
    entry = {key: value for key, value in item.items() if key != "pkg_dir"}
    entry["version_dir"] = f"versions/{rid}/v{item['version']:02d}"
    return entry


def _retry_blind(job, ctx, previous):
    """Keep a verified package and its author history across evaluation outages."""
    started = time.monotonic()
    root = Path(ctx["run_dir"])
    rid = job["id"]
    history = [*previous.get("blind_history", []), previous["blind"]]
    blind = _blind_evaluation(root / rid, previous["initial_sha256"], for_job(ctx["api"], root, rid),
                              ctx["blind_steps"], ctx["tool_output_chars"])
    result = dict(previous, blind=blind, blind_history=history,
                  elapsed_s=round(previous["elapsed_s"] + time.monotonic() - started, 3))
    log_path = root / "logs" / f"{rid}.json"
    if log_path.is_file():
        try:
            log = json.loads(log_path.read_text(encoding="utf-8"))
            log.update(blind=blind, blind_history=history)
            _atomic_write_json(log_path, log)
        except (OSError, ValueError, AttributeError):
            print(f"[{rid}] could not update evaluation log", file=sys.stderr)
    return result


def _result_template(job):
    return {
        "id": job["id"],
        "category": job["category"],
        "service": bool(job.get("service", False)),
        "status": "failed",
        "steps": 0,
        "tool_calls": 0,
        "repairs": 0,
        "tokens": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "initial_sha256": None,
        "controls": None,
        "env_entry_id": None,
        "seed_id": None,
        "exemplar_id": None,
        "mechanism_family": None,
        "design_sha256": None,
        "error": None,
        "elapsed_s": 0.0,
    }


def run_job(job, ctx):
    started = time.monotonic()
    rid = job["id"]
    category = job["category"]
    service = bool(job.get("service", False))
    seed = str(job.get("seed", rid))
    port = int(job["port"])
    seed_split = ctx.get("seed_split", "train")
    package_split = ctx.get("package_split") or seed_split
    max_steps = int(ctx.get("max_steps", 100))
    max_repairs = int(ctx.get("max_repairs", 5))
    limit = ctx.get("max_evolutions", MAX_EVOLUTIONS)
    evolution = Evolution(limit) if limit else None
    blind_steps = ctx.get("blind_steps")
    if blind_steps is None:
        blind_steps = DEFAULT_BLIND_STEPS if evolution else 0
    blind_steps = int(blind_steps)
    tool_timeout = float(ctx.get("tool_timeout", 20))
    tool_output_chars = int(ctx.get("tool_output_chars", 8000))
    run_dir = Path(ctx["run_dir"])
    samples_dir = run_dir / "samples"
    logs_dir = run_dir / "logs"
    samples_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    logs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    registry = ctx["registry"]
    policy = ctx["policy"]
    api = for_job(ctx["api"], run_dir, rid)

    result = _result_template(job)
    if evolution:
        result["trial_solver_tokens"] = dict(result["tokens"])
        result["reviewer_tokens"] = dict(result["tokens"])
    log = {"id": rid, "category": category, "service": service, "seed": seed,
           "port": port, "sample": None, "steps": [], "status": "failed", "error": None}
    token = None
    terminal = None
    pkg_dir = None
    candidate_logs = []
    versions_dir = run_dir / "versions" / rid
    try:
        try:
            sample = registry.sample(
                seed_split,
                {"counts": {"environment": 1, "seed": 1, "exemplar": 1},
                 "directions": [category]},
                seed, strict_directions=True)
        except Rejected as exc:
            if "insufficient environment entries in split" in str(exc):
                result["status"] = "skipped_no_environment"
                log["status"] = "skipped_no_environment"
                return result
            raise
        pools = sample["pools"]
        env_entry = pools["environment"][0]
        seed_entry = pools["seed"][0]
        exemplar_entry = pools["exemplar"][0]
        result["env_entry_id"] = env_entry["id"]
        result["seed_id"] = seed_entry["id"]
        result["exemplar_id"] = exemplar_entry["id"]
        assets = registry.assets(env_entry["split"], env_entry["id"])
        probe = policy["probes"][env_entry["id"]]
        brief = build_env_brief(env_entry, assets, probe)
        _atomic_write_json(samples_dir / f"{rid}.json", {
            "id": rid, "category": category, "seed": seed, "port": port,
            "service": service, "split": seed_split,
            "env_entry_id": env_entry["id"], "seed_id": seed_entry["id"],
            "exemplar_id": exemplar_entry["id"], "env_brief": brief,
        })
        log["sample"] = {"env_entry_id": env_entry["id"], "seed_id": seed_entry["id"],
                         "exemplar_id": exemplar_entry["id"]}

        if evolution:
            # The canonical package directory only appears after a candidate is frozen.
            shutil.rmtree(versions_dir, ignore_errors=True)
            shutil.rmtree(run_dir / rid, ignore_errors=True)

        template_text = (ROOT / "prompts/env_agent.txt").read_text(encoding="utf-8")
        author_protocol = "每次只发一条 RUN 或一组 FILE。"
        if evolution:
            protocol = (ROOT / "prompts/env_design.txt").read_text(encoding="utf-8")
            author_protocol = string.Template(protocol).substitute(limit=limit)
        system_prompt = string.Template(template_text).substitute(
            rid=rid, category=category,
            author_protocol=author_protocol,
            max_steps=str(max_steps),
            service_mode="service" if service else "offline",
            port=str(port),
            env_brief_json=json.dumps(brief, ensure_ascii=False, indent=2),
            seed_json=json.dumps(seed_entry, ensure_ascii=False, indent=2),
            exemplar_statement=str(exemplar_entry.get("statement", "")),
            package_spec=PACKAGE_SPEC,
        )
        messages = [{"role": "system", "content": system_prompt},
                    {"role": "user", "content": "开始调研并完成本题包。"}]
        terminal = open_research_terminal(assets, timeout_seconds=tool_timeout)
        model_files = {}
        verifier = ctx.get("verifier") or "stdio-v1"
        next_version = 1
        while result["steps"] < max_steps:
            result["steps"] += 1
            step_no = result["steps"]
            try:
                reply = role_call(api, messages, "author")
            except QuotaExhausted as exc:
                result["error"] = redact(f"额度耗尽: {exc}", token, 2000)
                break
            except Exception as exc:
                result["error"] = redact(f"API 错误: {exc}", token, 2000)
                break
            if not isinstance(reply, dict):
                reply = {}
            usage = reply.get("usage") if isinstance(reply.get("usage"), dict) else {}
            _accumulate_usage(result["tokens"], usage)
            content = reply.get("content") if isinstance(reply.get("content"), str) else ""
            finish_reason = reply.get("finish_reason")
            entry_log = {"step": step_no, "usage": usage, "finish_reason": finish_reason}
            if not content.strip() or finish_reason == "length":
                feedback = ("回复被截断或为空，请重发一个完整的动作块"
                            "（===RUN=== 或 ===FILE 路径===）。")
                messages.append({"role": "user", "content": feedback})
                entry_log.update({"action": "truncated_or_empty", "feedback": feedback})
                log["steps"].append(entry_log)
                continue
            messages.append({"role": "assistant", "content": content})
            try:
                action = parse_action(content)
                if action["kind"] == "design":
                    raise ValueError("当前流程不接受 DESIGN，请用 ===RUN=== 调研，"
                                     "凑齐 14 个必填槽位后用 ===FILE 路径=== 提交")
            except ValueError as exc:
                feedback = redact(
                    f"格式错误：{exc}。当前可用动作 ===RUN=== 或 ===FILE 路径===，"
                    "用 ===END=== 结束。", token, 2000)
                messages.append({"role": "user", "content": feedback})
                entry_log.update({"action": "invalid", "feedback": feedback,
                                  "content_preview": redact(content, token, 400)})
                log["steps"].append(entry_log)
                continue
            if action["kind"] == "run":
                result["tool_calls"] += 1
                replaced = {"flag": False}

                def reopen():
                    replaced["flag"] = True
                    return open_research_terminal(assets, timeout_seconds=tool_timeout)

                try:
                    terminal, res = run_tool(
                        terminal, action["command"],
                        max_chars=tool_output_chars + (len(token) if token else 0),
                        reopen=reopen)
                except Exception as exc:
                    result["error"] = redact(f"调研终端错误: {exc}", token, 2000)
                    break
                out = redact(res["output"], token)
                if len(out) > tool_output_chars:
                    out = out[:tool_output_chars] + "\n...[truncated]"
                if replaced["flag"]:
                    out += "\n[提示] 终端已更换，/case 与 /tmp 中的草稿已丢失（/case/_env 仍为原始资产副本）。"
                hint = ("同一条回复中可一次发送多个 ===FILE 路径=== 块；"
                        "凑齐 14 个必填槽位后自动装配并验收。")
                feedback = f"===RESULT step={step_no}/{max_steps} exit={res['exit']}===\n{out}\n[提示] {hint}\n===END==="
                messages.append({"role": "user", "content": feedback})
                entry_log.update({
                    "action": "run",
                    "command": redact(action["command"], token, 2000),
                    "exit": res["exit"],
                    "output": out[:2000],
                    "terminal_replaced": replaced["flag"],
                })
                log["steps"].append(entry_log)
                continue

            # FILE 动作：先累积槽位，凑齐 14 个后装配与工程验收
            if token is None:
                token = new_token()
            files = action["files"]
            problem = _file_batch_problem(files, model_files, verifier)
            if problem:
                feedback = redact(problem, token, 2000)
                messages.append({"role": "user", "content": feedback})
                entry_log.update({"action": "file", "files": sorted(files),
                                  "path_error": feedback})
                log["steps"].append(entry_log)
                continue
            model_files.update(files)
            missing = [slot for slot in REQUIRED_SLOTS if slot not in model_files]
            if missing:
                feedback = ("已接收文件块：" + ", ".join(sorted(files)) +
                            "\n仍缺少必填槽位：" + ", ".join(missing) +
                            "\n[提示] 同一条回复中可一次发送多个 ===FILE 路径=== 块。")
                feedback = redact(feedback, token, 2000)
                messages.append({"role": "user", "content": feedback})
                entry_log.update({"action": "file", "files": sorted(files),
                                  "missing": missing, "feedback": feedback})
                log["steps"].append(entry_log)
                continue

            if evolution is None:
                # 线性流程（max_evolutions=0）：直接装配到正式目录，无 Reviewer。
                job_full = dict(job, package_split=package_split,
                                pkg_dir=str(run_dir / rid))
                pkg_dir = Path(job_full["pkg_dir"])
                try:
                    assembled = assemble_package(model_files, job_full, env_entry, assets,
                                                 seed_entry, exemplar_entry, token, port,
                                                 verifier=verifier)
                    pkg_dir = Path(assembled["pkg_dir"])
                    pre = preflight_and_wire(pkg_dir, service, port)
                except Exception as exc:
                    shutil.rmtree(pkg_dir, ignore_errors=True)
                    pkg_dir = None
                    result["repairs"] += 1
                    err = redact(str(exc) or type(exc).__name__, token, 2000)
                    entry_log.update({"action": "file", "files": sorted(files),
                                      "repairs": result["repairs"], "rejected": err})
                    if result["repairs"] > max_repairs:
                        result["error"] = err
                        log["steps"].append(entry_log)
                        break
                    feedback = f"===PACKAGE-REJECTED===\n{err}"
                    messages.append({"role": "user", "content": feedback})
                    entry_log["feedback"] = feedback
                    log["steps"].append(entry_log)
                    continue
                result["status"] = "passed"
                result["initial_sha256"] = pre["initial_sha256"]
                result["controls"] = pre["controls"]
                result["mechanism_family"] = assembled["mechanism_family"]
                result["design_sha256"] = assembled["design_sha256"]
                result["error"] = None
                entry_log.update({
                    "action": "file", "files": sorted(files),
                    "passed": True, "initial_sha256": pre["initial_sha256"],
                    "controls": pre["controls"],
                    "public_files": pre["public_files"],
                    "service_sha256": pre["service_sha256"],
                    "mechanism_family": assembled["mechanism_family"],
                    "design_sha256": assembled["design_sha256"],
                })
                log["steps"].append(entry_log)
                break

            # 自适应流程：候选装配到 versions/<rid>/vNN，工程验收后再试解、评审。
            version = next_version
            pkg_dir = versions_dir / f"v{version:02d}"
            job_full = dict(job, package_split=package_split, pkg_dir=str(pkg_dir))
            try:
                assembled = assemble_package(model_files, job_full, env_entry, assets,
                                             seed_entry, exemplar_entry, token, port,
                                             verifier=verifier)
                pkg_dir = Path(assembled["pkg_dir"])
            except Exception as exc:
                shutil.rmtree(pkg_dir, ignore_errors=True)
                pkg_dir = None
                result["repairs"] += 1
                err = redact(str(exc) or type(exc).__name__, token, 2000)
                entry_log.update({"action": "file", "files": sorted(files),
                                  "repairs": result["repairs"], "rejected": err})
                if result["repairs"] > max_repairs:
                    evolution.mark_unusable()
                    result["error"] = err
                    log["steps"].append(entry_log)
                    break
                feedback = f"===PACKAGE-REJECTED===\n{err}"
                messages.append({"role": "user", "content": feedback})
                entry_log["feedback"] = feedback
                log["steps"].append(entry_log)
                continue
            if evolution.duplicate(assembled["design_sha256"]):
                shutil.rmtree(pkg_dir, ignore_errors=True)
                pkg_dir = None
                feedback = redact(
                    "重复提交：该设计与已评审版本完全相同，未消耗演化或修复次数。"
                    "请做出实质修改后重发受影响的文件块。", token, 2000)
                messages.append({"role": "user", "content": feedback})
                entry_log.update({"action": "file", "files": sorted(files),
                                  "duplicate": True,
                                  "design_sha256": assembled["design_sha256"],
                                  "feedback": feedback})
                log["steps"].append(entry_log)
                continue
            try:
                pre = preflight_and_wire(pkg_dir, service, port)
            except Exception as exc:
                shutil.rmtree(pkg_dir, ignore_errors=True)
                pkg_dir = None
                result["repairs"] += 1
                err = redact(str(exc) or type(exc).__name__, token, 2000)
                entry_log.update({"action": "file", "files": sorted(files),
                                  "repairs": result["repairs"], "rejected": err})
                if result["repairs"] > max_repairs:
                    evolution.mark_unusable()
                    result["error"] = err
                    log["steps"].append(entry_log)
                    break
                feedback = f"===PACKAGE-REJECTED===\n{err}"
                messages.append({"role": "user", "content": feedback})
                entry_log["feedback"] = feedback
                log["steps"].append(entry_log)
                continue

            candidate = {
                "round": evolution.round,
                "version": version,
                "design_sha256": assembled["design_sha256"],
                "pkg_dir": str(pkg_dir),
                "solve": None,
                "rechecks": 0,
                "review_runs": [],
                "initial_sha256": pre["initial_sha256"],
                "controls": pre["controls"],
                "mechanism_family": assembled["mechanism_family"],
            }
            try:
                reviewed = _trial_and_review_candidate(
                    pkg_dir, pre["initial_sha256"], brief, category, service, api,
                    blind_steps, tool_output_chars, evolution, token,
                    result["trial_solver_tokens"], result["reviewer_tokens"])
            except Exception as exc:
                entry_log.update({
                    "action": "file", "files": sorted(files),
                    "version": version,
                    "design_sha256": assembled["design_sha256"],
                    "review_error": redact(
                        str(exc) or type(exc).__name__, token, 2000),
                })
                log["steps"].append(entry_log)
                raise
            review_runs = reviewed["review_passes"]
            candidate["solve"] = reviewed["solve"]
            candidate["rechecks"] = reviewed["rechecks"]
            candidate["review_runs"] = review_runs
            item = evolution.review(candidate, reviewed["review"])
            candidate_logs.append(_candidate_log(item, rid))
            log["candidates"] = candidate_logs
            next_version += 1
            entry_log.update({
                "action": "file", "files": sorted(files),
                "version": version,
                "design_sha256": assembled["design_sha256"],
                "solve": reviewed["solve"],
                "review": reviewed["review"],
                "rechecks": reviewed["rechecks"],
                "review_runs": review_runs,
                "decision": item["decision"], "gaps": item["gaps"],
            })
            if evolution.stop:
                selected = evolution.selected()
                if selected is None:
                    if not result["error"]:
                        result["error"] = "演化结束，仍无满足工程验收与评审要求的候选题包"
                    log["steps"].append(entry_log)
                    break
                try:
                    pkg_dir = _freeze_package(selected["pkg_dir"], run_dir / rid)
                except Exception as exc:
                    pkg_dir = None
                    evolution.mark_unusable()
                    result["error"] = redact(f"冻结候选题包失败: {exc}", token, 2000)
                    log["steps"].append(entry_log)
                    break
                result["status"] = "passed"
                result["initial_sha256"] = selected["initial_sha256"]
                result["controls"] = selected["controls"]
                result["mechanism_family"] = selected["mechanism_family"]
                result["design_sha256"] = selected["design_sha256"]
                result["error"] = None
                entry_log.update({
                    "passed": True,
                    "selected_round": selected["round"],
                    "selected_version": selected["version"],
                    "initial_sha256": selected["initial_sha256"],
                    "controls": selected["controls"],
                    "mechanism_family": selected["mechanism_family"],
                })
                log["steps"].append(entry_log)
                break
            if item["decision"] == "repair":
                result["repairs"] += 1
                if result["repairs"] > max_repairs:
                    evolution.mark_unusable()
                    result["error"] = redact(
                        f"超出最大修复次数 ({max_repairs})：{item['feedback']}",
                        token, 2000)
                    log["steps"].append(entry_log)
                    break
                feedback = redact(
                    evolution.feedback(item, result["repairs"], max_repairs), token)
            else:
                feedback = redact(evolution.feedback(item), token)
            messages.append({"role": "user", "content": feedback})
            entry_log["feedback"] = feedback
            log["steps"].append(entry_log)
            continue

        if result["status"] != "passed" and not result["error"]:
            result["error"] = redact(f"超过最大步数 ({max_steps})", token, 2000)
    except QuotaExhausted as exc:
        result["status"] = "failed"
        result["error"] = redact(f"额度耗尽: {exc}", token, 2000)
    except Exception as exc:
        result["status"] = "failed"
        result["error"] = redact(str(exc) or type(exc).__name__, token, 2000)
    finally:
        if evolution:
            log["evolution"] = result["evolution"] = evolution.summary()
            log["trial_solver_tokens"] = result["trial_solver_tokens"]
            log["reviewer_tokens"] = result["reviewer_tokens"]
            log["candidates"] = candidate_logs
        if terminal is not None:
            try:
                terminal.close()
            except Exception:
                pass
        if result["status"] == "passed" and blind_steps and pkg_dir is not None:
            result["blind"] = _blind_evaluation(
                pkg_dir, result["initial_sha256"], api, blind_steps, tool_output_chars)
            log["blind"] = result["blind"]
        result["elapsed_s"] = round(time.monotonic() - started, 3)
        log["status"] = result["status"]
        log["error"] = result["error"]
        try:
            _atomic_write_json(logs_dir / f"{rid}.json", log)
        except Exception:
            pass
    return result


def _load_keys(path):
    path = Path(path)
    if not path.is_file():
        return []
    keys = []
    for line in path.read_text(encoding="utf-8").splitlines():
        key = line.strip()
        if key and not key.startswith("#"):
            keys.append(key)
    return keys


def _resolve_path(path):
    path = Path(path)
    return path if path.is_absolute() else (ROOT / path)


def _keys_alive(api):
    try:
        return int(api.pool.alive_count())
    except Exception:
        return 0


def _summary(results, args, jobs, todo, out, package_split, api):
    counts = {"passed": 0, "failed": 0, "skipped_no_environment": 0}
    by_category = {}
    for category in [job["category"] for job in jobs]:
        by_category.setdefault(category, {"passed": 0, "failed": 0,
                                          "skipped_no_environment": 0})
    for item in results.values():
        status = item.get("status")
        if status in counts:
            counts[status] += 1
        category = item.get("category")
        if category is not None:
            bucket = by_category.setdefault(category, {"passed": 0, "failed": 0,
                                                       "skipped_no_environment": 0})
            if status in bucket:
                bucket[status] += 1
    reviews = [r["evolution"] for r in results.values() if r.get("evolution")]
    blind = [r["blind"] for r in results.values() if r.get("blind")]
    previous_blind = [b for r in results.values() for b in r.get("blind_history", [])]
    decisions = Counter()
    for review in reviews:
        decisions.update(review.get("decisions", {}))
    return {
        "run_dir": str(out),
        "model": args.model,
        "base_url": args.base_url,
        "seed_split": args.seed_split,
        "package_split": package_split,
        "total_jobs": len(jobs),
        "todo": len(todo),
        "counts": counts,
        "by_category": by_category,
        "evolution": {
            "limit": args.max_evolutions,
            "rounds": sum(r["rounds"] for r in reviews),
            "candidates": sum(r.get("candidates", 0) for r in reviews),
            "stops": dict(Counter(r["stop"] for r in reviews if r["stop"])),
            "selected_rounds": dict(Counter(str(r["selected_round"]) for r in reviews
                                            if r["selected_round"] is not None and r["stop"])),
            "selected_versions": dict(Counter(str(r["selected_version"]) for r in reviews
                                              if r.get("selected_version") is not None
                                              and r["stop"])),
            "decisions": dict(decisions),
            "rechecks": sum(r.get("rechecks", 0) for r in reviews),
        },
        "blind": {
            "step_limit": args.blind_steps,
            "counts": dict(Counter(r["status"] for r in blind)),
            "retries": len(previous_blind),
            "total_tokens": sum(r["tokens"]["total_tokens"] for r in blind + previous_blind),
        },
        "author_tokens": sum(r.get("tokens", {}).get("total_tokens", 0) for r in results.values()),
        "trial_solver_tokens": sum(r.get("trial_solver_tokens", {}).get("total_tokens", 0)
                                   for r in results.values()),
        "reviewer_tokens": sum(r.get("reviewer_tokens", {}).get("total_tokens", 0)
                               for r in results.values()),
        "keys_alive": _keys_alive(api) if api is not None else 0,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="synth_env.py",
        description="CTF Foundry env-v1（Author 出题 → 工程验收 → Trial Solver 试解 → "
                    "Reviewer 评审与演化 → 冻结 → Final Solver 盲解）")
    parser.add_argument("--out", type=Path, default=None,
                        help="输出目录，默认 synth/run-env-v1-<UTC时间戳>")
    parser.add_argument("--categories", default="crypto,forensics,web,misc")
    parser.add_argument("--service-categories", default="web,rev,pwn")
    parser.add_argument("--per-category", type=int, default=3)
    parser.add_argument("--start-id", type=int, default=900001)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--max-steps", type=int, default=100)
    parser.add_argument("--max-repairs", type=int, default=5)
    parser.add_argument("--max-evolutions", type=int, choices=range(MAX_EVOLUTIONS + 1),
                        help="Reviewer 驱动的演化轮数上限，默认 3，0 沿用无评审的线性流程")
    parser.add_argument("--blind-steps", type=int,
                        help="盲解调用上限（Trial Solver 和 Final Solver 各自独立计数）；"
                             "演化模式默认 20 且至少为 1，线性模式默认 0")
    parser.add_argument("--tool-timeout", type=float, default=20)
    parser.add_argument("--tool-output-chars", type=int, default=8000)
    parser.add_argument("--max-tokens", type=int, default=32768)
    parser.add_argument("--db", type=Path, default=ROOT / ".state/registry.sqlite")
    parser.add_argument("--policy", type=Path, default=ROOT / "config/policy.json")
    parser.add_argument("--keys", type=Path, default=ROOT / ".state/synth-keys.txt")
    parser.add_argument("--base-url", default="https://maas.qianwenaiapi.com/compatible-mode/v1")
    parser.add_argument("--model", default="deepseek-v4.1-flash-1017")
    parser.add_argument("--seed-split", default="train", choices=("train", "eval", "dev"))
    parser.add_argument("--package-split", default=None, choices=("train", "eval", "dev"))
    parser.add_argument("--verifier", default="stdio-v2",
                        choices=("stdio-v1", "stdio-v2"))
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--retry-failed", action="store_true")
    args = parser.parse_args(argv)
    if args.blind_steps is not None and args.blind_steps < 0:
        parser.error("--blind-steps must be non-negative")

    categories = [c.strip() for c in args.categories.split(",") if c.strip()]
    service_categories = {c.strip() for c in args.service_categories.split(",") if c.strip()}
    if not categories or args.per_category < 1:
        print("invalid --categories or --per-category", file=sys.stderr)
        return 2
    for category in categories:
        if not re.fullmatch(r"[A-Za-z0-9_.+-]+", category):
            print(f"invalid category: {category}", file=sys.stderr)
            return 2
    package_split = args.package_split or args.seed_split
    if args.out is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        out = ROOT / "synth" / f"run-env-v1-{stamp}"
    else:
        out = _resolve_path(args.out)
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    (out / "samples").mkdir(parents=True, exist_ok=True, mode=0o700)
    (out / "logs").mkdir(parents=True, exist_ok=True, mode=0o700)

    jobs = []
    index = args.start_id
    for category in categories:
        for _ in range(args.per_category):
            port = 20000 + (index % 40000)
            if not (1024 <= port <= 65535):
                print(f"invalid port {port}", file=sys.stderr)
                return 2
            jobs.append({
                "id": f"challenge_{index:06d}",
                "category": category,
                "service": category in service_categories,
                "seed": f"synth-{index:06d}",
                "port": port,
                "seed_split": args.seed_split,
                "package_split": package_split,
            })
            index += 1

    plan_path = out / "plan.json"
    # Old plans predate post-build Reviewer and resume in the linear protocol (0, 0).
    if plan_path.exists():
        plan = parse(plan_path.read_bytes())
        for key in ("max_evolutions", "blind_steps"):
            saved = plan.get(key, 0)
            if type(saved) is not int or saved < 0 or (key == "max_evolutions" and saved > MAX_EVOLUTIONS):
                print(f"invalid {key} in plan.json", file=sys.stderr)
                return 2
            if getattr(args, key) not in (None, saved):
                print(f"{key} conflicts with plan.json, use a separate --out", file=sys.stderr)
                return 2
            setattr(args, key, saved)
        new_plan = False
    else:
        if args.max_evolutions is None:
            args.max_evolutions = MAX_EVOLUTIONS
        if args.blind_steps is None:
            args.blind_steps = DEFAULT_BLIND_STEPS if args.max_evolutions else 0
        new_plan = True
    if args.max_evolutions > 0 and args.blind_steps < 1:
        print("blind_steps must be at least 1 when max_evolutions > 0", file=sys.stderr)
        return 2
    if new_plan:
        _atomic_write_json(plan_path, {
            "out": str(out), "model": args.model, "base_url": args.base_url,
            "seed_split": args.seed_split, "package_split": package_split,
            "categories": categories, "service_categories": sorted(service_categories),
            "per_category": args.per_category, "start_id": args.start_id,
            "verifier": args.verifier,
            "max_evolutions": args.max_evolutions, "blind_steps": args.blind_steps,
            "jobs": jobs,
        })

    results_path = out / "results.json"
    summary_path = out / "summary.json"
    existing = {}
    if results_path.exists():
        try:
            loaded = parse(results_path.read_bytes())
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            existing = {}
    plan_ids = {job["id"] for job in jobs}
    results = {rid: item for rid, item in existing.items() if rid not in plan_ids}
    todo = []
    retry_blind = set()
    for job in jobs:
        rid = job["id"]
        prev = existing.get(rid)
        if prev and not args.force:
            status = prev.get("status")
            pkg_ok = (out / rid / "metadata.json").is_file()
            if status == "passed" and pkg_ok:
                results[rid] = prev
                if (args.retry_failed and args.blind_steps
                        and prev.get("blind", {}).get("status") in ("error", "quota_exhausted")):
                    retry_blind.add(rid)
                    todo.append(job)
                continue
            if status == "failed" and not args.retry_failed:
                results[rid] = prev
                continue
            if status == "skipped_no_environment":
                results[rid] = prev
                continue
        todo.append(job)

    api = None
    registry = None
    policy = None
    if todo:
        keys = _load_keys(_resolve_path(args.keys))
        if not keys:
            print("no API keys available; provide --keys", file=sys.stderr)
            return 2
        api = ApiClient(args.base_url, args.model, keys, max_tokens=args.max_tokens)
        if len(retry_blind) != len(todo):
            registry = Registry(_resolve_path(args.db))
            policy = parse(_resolve_path(args.policy).read_bytes())

    ctx = {
        "registry": registry,
        "policy": policy,
        "api": api,
        "run_dir": out,
        "max_steps": args.max_steps,
        "max_repairs": args.max_repairs,
        "max_evolutions": args.max_evolutions,
        "blind_steps": args.blind_steps,
        "tool_timeout": args.tool_timeout,
        "tool_output_chars": args.tool_output_chars,
        "seed_split": args.seed_split,
        "package_split": package_split,
        "model": args.model,
        "max_tokens": args.max_tokens,
        "verifier": args.verifier,
    }
    quota_hit = False
    if todo:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = {}
            for job in todo:
                rid = job["id"]
                if rid in retry_blind:
                    future = pool.submit(_retry_blind, job, ctx, existing[rid])
                else:
                    future = pool.submit(run_job, job, ctx)
                futures[future] = job
            for future in concurrent.futures.as_completed(futures):
                job = futures[future]
                try:
                    res = future.result()
                except concurrent.futures.CancelledError:
                    continue
                except Exception as exc:
                    res = _result_template(job)
                    res["error"] = str(exc)[:2000]
                results[job["id"]] = res
                _atomic_write_json(results_path, results)
                summary = _summary(results, args, jobs, todo, out, package_split, api)
                _atomic_write_json(summary_path, summary)
                print(f"[{job['id']}] status={res.get('status')} steps={res.get('steps')} "
                      f"tool_calls={res.get('tool_calls')} repairs={res.get('repairs')} "
                      f"evolutions={res.get('evolution', {}).get('rounds', 0)} "
                      f"blind={res.get('blind', {}).get('status', '-')}",
                      flush=True)
                if (res.get("blind", {}).get("status") == "quota_exhausted" or
                        (res.get("status") == "failed"
                         and str(res.get("error") or "").startswith("额度耗尽"))):
                    quota_hit = True
                    for pending in futures:
                        pending.cancel()
    if not results_path.exists():
        _atomic_write_json(results_path, results)
    summary = _summary(results, args, jobs, todo, out, package_split, api)
    _atomic_write_json(summary_path, summary)
    counts = summary["counts"]
    print(f"done: passed={counts['passed']} failed={counts['failed']} "
          f"skipped_no_environment={counts['skipped_no_environment']} "
          f"todo={len(todo)} out={out}", flush=True)
    return 3 if quota_hit else 0


if __name__ == "__main__":
    from workspace_temp import configure_workspace_temp

    configure_workspace_temp(ROOT)
    sys.exit(main())
