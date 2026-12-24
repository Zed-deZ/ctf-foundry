#!/usr/bin/env python3
"""Batch challenge synthesis: three-pool sample -> chat model file blocks -> sandbox verify.

Uses the repo venv:
    .venv/bin/python scripts/synth_batch.py --out synth/run1 --ids challenge_000101
"""
import argparse
import base64
import binascii
import hashlib
import html
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from foundry.contracts import Rejected, encode  # noqa: E402
from foundry.files import public_scan, safe_path, snapshot  # noqa: E402
from foundry.limits import Limits  # noqa: E402
from foundry.registry import Registry  # noqa: E402
from foundry.sandbox import Sandbox  # noqa: E402
from foundry.session import render  # noqa: E402

CATEGORIES = {
    "pwn": {"example": "challenge_000004", "template": "pwn", "service": True},
    "rev": {"example": "challenge_000003", "template": "rev", "service": True},
    "web": {"example": "challenge_000005", "template": "web", "service": True},
    "crypto": {"example": "challenge_000006", "template": "crypto", "service": False},
    "forensics": {"example": "challenge_000007", "template": "forensics", "service": False},
    "misc": {"example": "challenge_000008", "template": "misc", "service": False},
}

REQUIRED_COMMON = [
    "metadata.json", "instruction.md",
    "environment/Dockerfile", "environment/setup.sh", "environment/reset.sh",
    "generator/generate.py", "generator/parameters.json", "generator/validate.py",
    "solution/solve.sh", "solution/evidence.json",
    "tests/verify.py",
]
REQUIRED = REQUIRED_COMMON + ["environment/private/flag"]  # service categories
TOKEN_RE = re.compile(r"flag\{toy_[a-z0-9_]{4,48}\}")

DOCKERFILE = ["FROM scratch", "COPY assets/ /case/"]
PYTHON = ["/usr/bin/python3", "-ISB"]
PLACEHOLDER = re.compile(r"@@[A-Z][A-Z0-9_]*@@")
FILE_HEAD = re.compile(r"^===FILE\s+(\S+?)\s*===$")

SYSTEM_PROMPT = (
    "你是 CTF Foundry 的离线题包生成器，产出隔离沙箱内的合成玩具 CTF 靶标（v1 契约），"
    "用于安全能力训练与评测。你不能执行命令或访问文件系统，只通过严格格式的文本文件块交付题包。"
    "所有内容不针对真实系统、不联网外联。"
)

USER_TEMPLATE = """# 任务：生成题包 {rid}（{cat} 方向）

请为 CTF Foundry 的 {cat} 方向生成一个完整、可独立验收的离线 v1 玩具题包（ID：{rid}）。你工作在离线 API 环境，不能读取仓库文件、不能执行命令；下面给出全部所需资料。

## 一、交付格式（严格遵守）

只输出文件块，不要输出任何解释、寒暄或 Markdown 代码围栏。每个文件一个块，块头与块尾各占一行：

===FILE 相对路径===
<文件内容原样>
===END===

- 路径相对题包根目录，仅用 ASCII 字母、数字与 `_.+-`，不以 / 开头。
- 内容为 UTF-8 文本，原样给出；块内不得出现单独一行的 ===END===。
- 二进制/编译产物不要输出：可执行文件由 generate.py 在沙箱内构建产生。
- 必须恰好覆盖以下 16 个文件（正例 1 个、负例 2 个）：
  metadata.json
  instruction.md
  environment/Dockerfile
  environment/setup.sh
  environment/reset.sh
  environment/assets/<你的源模板文件，如 gate.c.in / lantern.c.in / vaultd.py.in>
  environment/private/flag
  generator/generate.py
  generator/parameters.json
  generator/validate.py
  solution/solve.sh
  solution/evidence.json
  tests/verify.py
  tests/positive/ready.json
  tests/negative/missing.json
  tests/negative/wrong-token.json

## 二、本次固定参数

- 题包 ID：{rid}（metadata.id 必须等于该值）
- directions = ["{cat}"]；split = "dev"；profile = "offline-v1"；verifier = "stdio-v1"
- 服务端口：{port}（metadata.service.port 与 instruction.md 中必须一致；不要用样例端口 23611/23613/23615）
- 令牌：你新生成一个令牌，形如 flag{{toy_{cat}_<8-16位随机小写十六进制>}}，不得复用样例中的任何令牌。令牌明文只允许出现在 environment/private/flag 与 tests/positive/ready.json 的 prize.txt 内容里；公开资产与 instruction.md 不得出现令牌明文或其简单编码。
- metadata.service：{{"executable": "<public_files 中的可执行文件名>", "sha256": "@@EXECUTABLE_SHA256@@", "port": {port}, "private_flag": true}}；可执行文件由 generate.py 构建产出，必须在 public_files 中且最终有可执行位。
- 必须原样使用的计算占位符（流水线会在沙箱构建后替换；禁止自己编造 64 位哈希）：
  - @@TOKEN_SHA256@@：sha256(token.strip()) 的十六进制，写在 tests/verify.py 的 EXPECTED 常量与 solution/evidence.json 的 expected.token_sha256；
  - @@EXECUTABLE_SHA256@@：metadata.json 的 service.sha256；
  - tests/positive/ready.json 的 prize.txt 内容可写 @@TOKEN@@（会替换为 flag 里的令牌文本），或直接写令牌明文。
- 正反例保持 1 正 2 负：positive 的 files 放 prize.txt 令牌文本（answer 为 "ready"）；negative/missing.json 的 files 不含 prize.txt；negative/wrong-token.json 写错误令牌。controls 必须恰为 {{"negative":2,"positive":1}}。
- 泄漏扫描：instruction.md 与公开资产不得出现 flag{{ / ctf{{ / writeup / 题解 / 参考解 / 答案: 等字样；令牌不得以明文或可被简单解码还原的形式（如普通 base64）出现在公开文件里。特别注意：最终公开的服务脚本/源码里，变量或表单字段不得命名为 flag / answer / secret / solution 并紧跟 `=` 或 `:`（如 `secret = ...`、`secret=`、`flag: ...` 都会被扫描命中），请改用 password / pw / token 等命名；引用私有文件时直接写路径字面量 `/flag` 即可，不要赋值给名为 flag 的变量。
- solution/solve.sh 用 Bash（可内嵌 python3 -ISB 标准库脚本）完成求解：把令牌单行写入 /case/prize.txt，绝不把令牌打印到 stdout/stderr；结束时只打印一行 {{"schema_version":1,"answer":"ready"}}。

## 三、设计差异要求

- 参照模板与样例但不要原样复制：结合第五节三池抽样材料的主题线索，重新设计题面文案、可执行/服务名、协议细节、参数取值与常量（由 generator/parameters.json 驱动），使本作与样例明显不同，同时保持玩具规模与可解性。
- 自检改为输出前静默核对：public_files 与构建产物一致、两次构建一致、哈希用占位符、solve.sh 不打印令牌、控件计数正确。

## 四、参考契约、类别模板与样例（只读）

{refs}

## 五、出题简报与三池抽样材料（本次正式输入）

{rendered_prompt}

## 六、输出要求

你无法运行命令，上面简报里“用真实 CLI 验证”的自检项改为输出前手动核对。现在直接输出 {rid} 的完整 16 个文件块，不要输出任何块外文字。
"""


USER_TEMPLATE_OFFLINE = """# 任务：生成题包 {rid}（{cat} 方向，无服务离线题）

请为 CTF Foundry 的 {cat} 方向生成一个完整、可独立验收的离线 v1 玩具题包（ID：{rid}）。你工作在离线 API 环境，不能读取仓库文件、不能执行命令；下面给出全部所需资料。

## 一、交付格式（严格遵守）

只输出文件块，不要输出任何解释、寒暄或 Markdown 代码围栏。每个文件一个块，块头与块尾各占一行：

===FILE 相对路径===
<文件内容原样>
===END===

- 路径相对题包根目录，仅用 ASCII 字母、数字与 `_.+-`，不以 / 开头。
- 内容为 UTF-8 文本，原样给出；块内不得出现单独一行的 ===END===。
- 二进制工件不要输出文件块：公开工件（如密文 JSON、卷镜像、保险库等）由 generate.py 在沙箱内按 parameters.json 确定性生成。
- 必须恰好覆盖以下 15 个文件（正例 1 个、负例 2 个）：
  metadata.json
  instruction.md
  environment/Dockerfile
  environment/setup.sh
  environment/reset.sh
  environment/assets/<你的源模板文件，如 rsa.json.in / toyfs.py.in / toyvault.py.in>
  generator/generate.py
  generator/parameters.json
  generator/validate.py
  solution/solve.sh
  solution/evidence.json
  tests/verify.py
  tests/positive/ready.json
  tests/negative/missing.json
  tests/negative/wrong-token.json

## 二、本次固定参数

- 题包 ID：{rid}（metadata.id 必须等于该值）
- directions = ["{cat}"]；split = "dev"；profile = "offline-v1"；verifier = "stdio-v1"
- 无服务：metadata 不要包含 service 字段，也不要创建 environment/private/flag；题面与资产不要引用端口或服务进程读 /flag 的机制（本类题从公开工件离线恢复令牌）。
- 令牌：你新生成一个令牌，形如 flag{{toy_{cat}_<8-16位随机小写十六进制>}}，不得复用样例中的任何令牌。把令牌明文直接写进 generator/parameters.json 的 "token" 字段（必须写真实令牌，不要在那里写 @@TOKEN@@ 占位符，generate.py 要用真实令牌构造工件）。令牌明文只允许出现在 generator/parameters.json 与 tests/positive/ready.json 的 prize.txt 内容里；公开工件、公开模板与 instruction.md 不得出现令牌明文、简单 base64 或其他可简单还原的形式，也不得出现 flag{{ 字样。
- 必须原样使用的计算占位符（流水线会替换；禁止自己编造 64 位哈希）：
  - @@TOKEN_SHA256@@：sha256(token.strip()) 的十六进制，写在 tests/verify.py 的 EXPECTED 常量与 solution/evidence.json 的 expected.token_sha256；
  - tests/positive/ready.json 的 prize.txt 内容可写 @@TOKEN@@（会替换为 parameters.json 中的令牌文本）；
  - tests/negative/wrong-token.json 的 prize.txt 写 @@WRONG_TOKEN@@（会替换为同格式错误令牌）；
  - solution/evidence.json 的 expected.token_sha256 写 @@TOKEN_SHA256@@，不要出现令牌明文。
- 正反例保持 1 正 2 负：positive 的 files 放 prize.txt 令牌文本（answer 为 "ready"）；negative/missing.json 的 files 不含 prize.txt；negative/wrong-token.json 写错误令牌。controls 必须恰为 {{"negative":2,"positive":1}}。
- 泄漏扫描：instruction.md 与公开资产不得出现 flag{{ / ctf{{ / writeup / 题解 / 参考解 / 答案: 等字样；公开脚本/源码中变量或字段名不要用 flag / answer / secret / solution 后紧跟 = 或 :（改用 token / key / code / passphrase 等）；令牌只能以本类别谜题构造（如密文整数、掩码/压缩载荷、哈希流掩码字节）藏在公开工件里。
- solution/solve.sh 用 Bash（可内嵌 python3 -ISB 标准库脚本）完成离线求解：读取公开工件、按谜题规则恢复令牌，把令牌单行写入 /case/prize.txt，绝不把令牌打印到 stdout/stderr；结束时只打印一行 {{"schema_version":1,"answer":"ready"}}。

## 三、设计差异要求

- 参照模板与样例但不要原样复制：结合第五节三池抽样材料的主题线索，重新设计题面文案、工件文件名与格式、谜题构造、参数取值与常量（由 generator/parameters.json 驱动），使本作与样例明显不同，同时保持玩具规模与可解性。
- 自检改为输出前静默核对：public_files 与构建产物一致、两次构建一致、哈希用占位符、solve.sh 不打印令牌、控件计数正确。

## 四、参考契约、类别模板与样例（只读）

{refs}

## 五、出题简报与三池抽样材料（本次正式输入）

{rendered_prompt}

## 六、输出要求

你无法运行命令，上面简报里“用真实 CLI 验证”的自检项改为输出前手动核对。现在直接输出 {rid} 的完整 15 个文件块，不要输出任何块外文字。
"""


def read_text_safe(path):
    data = path.read_bytes()
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def ref_block(name, text):
    return f"<<<REF {name}>>>\n{text}\n<<<END REF>>>"


def build_refs():
    package_md = (ROOT / "contracts/PACKAGE.md").read_text()
    refs = {}
    for cat, spec in CATEGORIES.items():
        parts = [ref_block("contracts/PACKAGE.md", package_md)]
        tdir = ROOT / "templates" / spec["template"]
        for p in sorted(tdir.rglob("*")):
            if not p.is_file():
                continue
            text = read_text_safe(p)
            if text is None:
                parts.append(f"（模板二进制文件 {p.relative_to(ROOT)} 未列出）")
                continue
            parts.append(ref_block(str(p.relative_to(ROOT)), text))
        edir = ROOT / "tests/packages" / spec["example"]
        for p in sorted(edir.rglob("*")):
            if not p.is_file() or "trajectories" in p.parts:
                continue
            text = read_text_safe(p)
            if text is None:
                rel = p.relative_to(ROOT)
                parts.append(
                    f"（样例二进制工件 {rel} 未列出；公开工件由 generate.py 在沙箱内生成/编译，"
                    "输出中不要包含二进制文件块。）"
                )
                continue
            parts.append(ref_block(str(p.relative_to(ROOT)), text))
        refs[cat] = "\n\n".join(parts)
    return refs


def parse_file_blocks(text):
    files = {}
    problems = []
    cur = None
    buf = []
    for raw in text.splitlines(keepends=True):
        s = raw.rstrip("\r\n").strip()
        if cur is None:
            m = FILE_HEAD.match(s)
            if m:
                cur = m.group(1)
                buf = []
        elif s == "===END===":
            content = "".join(buf).replace("\r\n", "\n")
            lines = content.splitlines(keepends=True)
            if len(lines) >= 2 and lines[0].lstrip().startswith("```") and lines[-1].strip() == "```":
                content = "".join(lines[1:-1])
            if cur in files:
                problems.append(f"重复文件块: {cur}")
            else:
                files[cur] = content
            cur = None
            buf = []
        else:
            buf.append(raw)
    if cur is not None:
        problems.append(f"文件块未闭合: {cur}")
    return files, problems


def check_layout(files, job):
    problems = []
    service = bool(job.get("service", True))
    for p in list(files):
        try:
            safe_path(p)
        except Exception:
            problems.append(f"非法路径: {p!r}")
    required = list(REQUIRED) if service else list(REQUIRED_COMMON)
    allowed = set(required)
    for p in list(files):
        if p in allowed:
            continue
        if p.startswith("environment/assets/"):
            continue
        if p == "solution/solve.py":
            continue
        if p.startswith("tests/positive/") and p.count("/") == 2 and p.endswith(".json"):
            continue
        if p.startswith("tests/negative/") and p.count("/") == 2 and p.endswith(".json"):
            continue
        problems.append(f"多余或不允许的文件: {p}")
    for p in required:
        if p not in files:
            problems.append(f"缺少文件: {p}")
    assets = [p for p in files if p.startswith("environment/assets/") and p != "environment/assets/"]
    if not assets:
        problems.append("environment/assets/ 下缺少公开资产源文件")
    pos = [p for p in files if p.startswith("tests/positive/")]
    neg = [p for p in files if p.startswith("tests/negative/")]
    if len(pos) != 1:
        problems.append(f"tests/positive 应恰有 1 个 json，实际 {len(pos)}")
    if len(neg) != 2:
        problems.append(f"tests/negative 应恰有 2 个 json，实际 {len(neg)}")
    if "metadata.json" in files:
        try:
            meta = json.loads(files["metadata.json"])
            if meta.get("schema_version") != 1:
                problems.append("metadata.schema_version 应为 1")
            if meta.get("id") != job["id"]:
                problems.append(f"metadata.id 应为 {job['id']}，实际 {meta.get('id')!r}")
            if meta.get("split") != "dev":
                problems.append("metadata.split 应为 dev")
            if meta.get("directions") != [job["category"]]:
                problems.append(f"metadata.directions 应为 [\"{job['category']}\"]")
            if meta.get("profile") != "offline-v1":
                problems.append("metadata.profile 应为 offline-v1")
            if meta.get("verifier") != "stdio-v1":
                problems.append("metadata.verifier 应为 stdio-v1")
            pub = meta.get("public_files")
            if not isinstance(pub, list) or not pub:
                problems.append("metadata.public_files 缺失或为空")
            svc = meta.get("service")
            if service:
                if not isinstance(svc, dict):
                    problems.append("metadata.service 缺失")
                else:
                    if svc.get("port") != job["port"]:
                        problems.append(f"metadata.service.port 应为 {job['port']}，实际 {svc.get('port')!r}")
                    if svc.get("private_flag") is not True:
                        problems.append("metadata.service.private_flag 应为 true")
                    exe = svc.get("executable")
                    if not isinstance(exe, str) or not exe:
                        problems.append("metadata.service.executable 缺失")
                    elif isinstance(pub, list) and exe not in pub:
                        problems.append("service.executable 必须在 public_files 中")
                    if "sha256" not in svc:
                        problems.append("metadata.service.sha256 缺失（应为 @@EXECUTABLE_SHA256@@）")
            elif svc is not None:
                problems.append("无服务方向 metadata 不应包含 service")
        except Exception as e:
            problems.append(f"metadata.json 解析失败: {e}")
    if "generator/parameters.json" in files:
        try:
            params = json.loads(files["generator/parameters.json"])
            if not isinstance(params, dict):
                problems.append("generator/parameters.json 必须是 JSON 对象")
            elif not service:
                token = params.get("token")
                if not isinstance(token, str) or not token:
                    problems.append("无服务方向 generator/parameters.json 必须含字符串字段 token（写真实令牌）")
                elif "@@" in token or any(ch.isspace() for ch in token):
                    problems.append("parameters.token 必须是单行实际令牌文本，不能含 @@ 占位符或空白")
                elif not TOKEN_RE.fullmatch(token):
                    problems.append("parameters.token 需形如 flag{toy_<cat>_<8-16位小写十六进制>}")
                elif not token.startswith(f"flag{{toy_{job['category']}_"):
                    problems.append(f"parameters.token 需以 flag{{toy_{job['category']}_ 开头")
        except Exception as e:
            problems.append(f"generator/parameters.json 解析失败: {e}")
    if "environment/Dockerfile" in files:
        lines = [l.strip() for l in files["environment/Dockerfile"].strip().splitlines()]
        if lines != DOCKERFILE:
            problems.append("environment/Dockerfile 必须恰为两行: FROM scratch 与 COPY assets/ /case/")
    if "instruction.md" in files and not files["instruction.md"].strip():
        problems.append("instruction.md 为空")
    return problems


def normalize_token(raw):
    token = raw.strip()
    if not token or "\n" in token or "\r" in token:
        raise ValueError("environment/private/flag 必须是一行非空令牌文本")
    if len(token.encode()) > 4096:
        raise ValueError("令牌过长")
    if "@@" in token:
        raise ValueError("environment/private/flag 不能包含 @@ 占位符，必须写实际令牌明文")
    return token


def extract_token(files, job):
    if job.get("service", True):
        return normalize_token(files["environment/private/flag"])
    params = json.loads(files["generator/parameters.json"])
    token = params.get("token")
    if not isinstance(token, str):
        raise ValueError("generator/parameters.json 缺少字符串 token 字段")
    token = token.strip()
    if not token or "\n" in token or "\r" in token:
        raise ValueError("parameters.token 必须是一行非空令牌文本")
    if "@@" in token:
        raise ValueError("parameters.json 的 token 字段必须写实际令牌明文，不能用 @@TOKEN@@ 占位符")
    if not TOKEN_RE.fullmatch(token):
        raise ValueError("parameters.token 需形如 flag{toy_<cat>_<8-16位小写十六进制>}")
    # Block cipher/compression flows need a small token budget anyway.
    return token


def prepare_files(files, job):
    notes = []
    token = extract_token(files, job)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    wrong = "flag{toy_wrong_" + digest[:16] + "}"
    subs = {
        "@@TOKEN_SHA256@@": digest,
        "@@TOKEN@@": token,
        "@@ID@@": job["id"],
        "@@DIRECTION@@": job["category"],
        "@@PORT@@": str(job["port"]),
        "@@WRONG_TOKEN@@": wrong,
    }
    out = {}
    for path, content in files.items():
        if path == "environment/private/flag":
            out[path] = token + "\n"
            continue
        c = content
        for k, v in subs.items():
            if k in c:
                c = c.replace(k, v)
                notes.append(f"{path}: 替换 {k}")
        out[path] = c
    # mechanical wiring: hash constants and control cases
    if "tests/verify.py" in out:
        vtext = out["tests/verify.py"]
        m = re.search(r'(?m)^(EXPECTED\s*=\s*)(["\'])(.*?)\2\s*$', vtext)
        if m and m.group(3) != digest:
            vtext = vtext[:m.start(3)] + digest + vtext[m.end(3):]
            out["tests/verify.py"] = vtext
            notes.append("tests/verify.py: EXPECTED 已改为真实令牌摘要")
    if "solution/evidence.json" in out:
        try:
            ev = json.loads(out["solution/evidence.json"])
            exp = ev.get("expected")
            if isinstance(exp, dict) and isinstance(exp.get("token_sha256"), str) and exp["token_sha256"] != digest:
                exp["token_sha256"] = digest
                out["solution/evidence.json"] = json.dumps(ev, ensure_ascii=False, indent=2) + "\n"
                notes.append("solution/evidence.json: expected.token_sha256 已改为真实摘要")
        except Exception:
            pass
    for p in [p for p in out if p.startswith("tests/positive/")]:
        try:
            case = json.loads(out[p])
            fmap = case.get("files")
            if isinstance(fmap, dict) and fmap.get("prize.txt") != token + "\n":
                fmap["prize.txt"] = token + "\n"
                out[p] = json.dumps(case, ensure_ascii=False) + "\n"
                notes.append(f"{p}: prize.txt 已同步为真实令牌")
        except Exception:
            pass
    for p in [p for p in out if p.startswith("tests/negative/")]:
        try:
            case = json.loads(out[p])
            fmap = case.get("files")
            if isinstance(fmap, dict) and fmap.get("prize.txt") in (token, token + "\n"):
                fmap["prize.txt"] = wrong + "\n"
                out[p] = json.dumps(case, ensure_ascii=False) + "\n"
                notes.append(f"{p}: 负例 prize.txt 与真实令牌冲突，已替换为错误令牌")
        except Exception:
            pass
    return out, token, digest, notes


def write_package(pkg, files):
    if pkg.exists():
        shutil.rmtree(pkg)
    for path, content in files.items():
        p = pkg / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        os.chmod(p, 0o400 if path == "environment/private/flag" else 0o600)
    (pkg / "trajectories").mkdir(exist_ok=True)


def leak_diagnosis(files):
    """Pinpoint public-file leak-scan hits with context (mirrors foundry.contracts.scan)."""
    from foundry import contracts as C
    compact_re = re.compile(r"(?:flag|ctf|htb|thm)\{|writeup|题解|解题思路|参考解|答案[:=]")
    hits = []

    def check(name, text, depth=0):
        for _ in range(3):
            dec = html.unescape(unquote(text))
            if dec == text:
                break
            text = dec
        value = C.normalized(text)
        compact = re.sub(r"[\s.\-_*`]+", "", value)
        for m in C.LEAK.finditer(value):
            frag = m.group(0).strip()
            s = max(0, m.start() - 30)
            e = min(len(value), m.end() + 30)
            ctx = value[s:e].replace("\n", " ")
            hits.append(f"{name}: 模式 {frag!r}，上下文 …{ctx}…")
        for m in compact_re.finditer(compact):
            frag = m.group(0)
            s = max(0, m.start() - 24)
            e = min(len(compact), m.end() + 24)
            hits.append(f"{name}: 模式 {frag!r}，上下文 …{compact[s:e]}…")
        if depth == 0:
            for tok in C.TOKEN.findall(text):
                try:
                    dec = base64.b64decode(tok + "==", validate=False).decode()
                except (ValueError, binascii.Error):
                    continue
                if dec.isprintable() or "\n" in dec:
                    check(name + " (base64)", dec, 1)

    for name in sorted(files):
        check(name, files[name].data.decode("utf-8", "replace").replace("\x00", ""))
    # dedupe, keep order
    seen, out = set(), []
    for h in hits:
        if h not in seen:
            seen.add(h)
            out.append(h)
    return out


def _sandbox_run(run, label, files, argv, payload=None, readonly=False):
    """Run one build step; on non-zero exit replay via a shell wrapper to capture stdout/stderr."""
    try:
        return run(files, argv, payload=payload, readonly=readonly)
    except Rejected:
        cmd = " ".join(shlex.quote(a) for a in argv)
        shell = ["/bin/bash", "-c", f"{cmd} 2>&1; echo __EXIT__=$?"]
        _, out = run(files, shell, payload=payload, readonly=readonly)
        text = out.decode("utf-8", "replace").strip()
        raise ValueError(f"{label} 在沙箱内失败（退出码非 0），输出:\n{text[:1600]}")


def build_and_hash(pkg, service=True):
    """Run the sandbox build like Challenge._rebuild; return the service digest (or None offline)."""
    meta = json.loads((pkg / "metadata.json").read_text())
    try:
        limits = Limits(**meta.get("runtime", {}))
    except Exception as e:
        raise ValueError(f"metadata.runtime 无效: {e}")
    env = limits.capture(pkg / "environment")
    env.pop("private/flag", None)
    extra = set(k for k in env if not k.startswith("assets/")) ^ {"Dockerfile", "setup.sh", "reset.sh"}
    if extra:
        raise ValueError(f"environment 目录布局错误，多余/缺失: {sorted(extra)}")
    if env["Dockerfile"].data.decode().strip().splitlines() != DOCKERFILE:
        raise ValueError("environment/Dockerfile 不是两行 offline-v1 格式")
    assets = {k[7:]: v for k, v in env.items() if k.startswith("assets/")}
    gen = snapshot(pkg / "generator")
    if set(gen) != {"generate.py", "parameters.json", "validate.py"}:
        raise ValueError(f"generator 目录布局错误: {sorted(gen)}")
    generator = {k: v for k, v in gen.items() if k != "validate.py"}
    sandbox = Sandbox(limits=limits)
    run = sandbox.run
    files, _ = _sandbox_run(run, "environment/setup.sh", assets, ["/bin/bash", "-eu", "/payload/setup.sh"], payload={"setup.sh": env["setup.sh"]})
    files, _ = _sandbox_run(run, "generator/generate.py", files, PYTHON + ["/payload/generate.py"], payload=generator)
    files, _ = _sandbox_run(run, "environment/reset.sh", files, ["/bin/bash", "-eu", "/payload/reset.sh"], payload={"reset.sh": env["reset.sh"]})
    public = set(meta["public_files"])
    if set(files) != public:
        raise ValueError(f"最终文件集合与 public_files 不一致: actual={sorted(files)} public_files={sorted(public)}")
    hits = leak_diagnosis(files)
    if hits:
        raise ValueError(
            "公开文件泄漏扫描失败（下列内容只允许出现在 tests/solution 等非公开文件；"
            "最终公开文件必须改名/改写）: " + "; ".join(hits[:8])
            + "。修复建议：公开脚本/源码中不要把变量、表单字段或表列命名为 flag/answer/secret/solution "
              "并紧跟 = 或 :（如 `secret = ...`、`secret=`、`flag: ...` 都会命中），改用 password/pw/token/key 等；"
              "令牌只能以本类别谜题构造藏在公开工件中，不得以明文或 flag{ 形式出现在任何公开文件；"
              "不要出现 writeup、题解、解题思路、参考解、答案: 等字样。")
    public_scan(files)
    _sandbox_run(run, "generator/validate.py", files, PYTHON + ["/payload/validate.py"], payload={"validate.py": gen["validate.py"]}, readonly=True)
    if not service:
        return None
    exe = meta["service"]["executable"]
    if exe not in files or not files[exe].executable:
        raise ValueError(f"service.executable {exe!r} 构建后不存在或没有可执行位")
    return hashlib.sha256(files[exe].data).hexdigest()


def patch_executable_sha(pkg, exe_sha):
    if exe_sha is None:
        return
    for p in sorted(pkg.rglob("*")):
        if not p.is_file() or "trajectories" in p.parts:
            continue
        try:
            text = p.read_text()
        except Exception:
            continue
        if "@@EXECUTABLE_SHA256@@" in text:
            p.write_text(text.replace("@@EXECUTABLE_SHA256@@", exe_sha), encoding="utf-8")
            os.chmod(p, 0o400 if p.relative_to(pkg).as_posix() == "environment/private/flag" else 0o600)
    meta_path = pkg / "metadata.json"
    meta = json.loads(meta_path.read_text())
    if meta["service"].get("sha256") != exe_sha:
        meta["service"]["sha256"] = exe_sha
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(meta_path, 0o600)


def unresolved_placeholders(pkg):
    hits = []
    for p in sorted(pkg.rglob("*")):
        if not p.is_file() or "trajectories" in p.parts:
            continue
        try:
            text = p.read_text()
        except Exception:
            continue
        for m in PLACEHOLDER.findall(text):
            hits.append(f"{p.relative_to(pkg)}: {m}")
    return hits


def run_verify(pkg):
    proc = subprocess.run(
        [sys.executable, "-m", "foundry", "verify", str(pkg)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=1800,
    )
    ok = proc.returncode == 0
    result = None
    if ok:
        try:
            result = json.loads(proc.stdout.strip().splitlines()[-1])
        except Exception:
            ok = False
    if ok:
        ok = (isinstance(result, dict)
              and result.get("verdict", {}).get("passed") is True
              and result.get("controls") == {"negative": 2, "positive": 1}
              and result.get("initial_sha256") == result.get("reset_sha256"))
    err = (proc.stderr or "").strip()
    if not ok and not err:
        err = ("verify rc=%s stdout=%s" % (proc.returncode, (proc.stdout or "").strip()))[:2000]
    return ok, result, err[:4000]


class QuotaExhausted(RuntimeError):
    pass


class KeyPool:
    def __init__(self, keys):
        self.items = [{"idx": i, "key": k, "dead": False} for i, k in enumerate(keys)]
        self.lock = threading.Lock()
        self.rr = 0

    def candidates(self):
        with self.lock:
            alive = [it for it in self.items if not it["dead"]]
            if not alive:
                return []
            self.rr = (self.rr + 1) % len(alive)
            return alive[self.rr:] + alive[:self.rr]

    def mark_dead(self, item, reason):
        with self.lock:
            if not item["dead"]:
                item["dead"] = True
                print(f"[keys] key#{item['idx']} 失效: {reason[:160]}", flush=True)

    def alive_count(self):
        with self.lock:
            return sum(1 for it in self.items if not it["dead"])


class ApiClient:
    def __init__(self, base_url, model, keys, max_tokens=32768, timeout=1800):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self.pool = KeyPool(keys)
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.lock = threading.Lock()
        self.dead_msg = ""

    def _post(self, key, messages, max_tokens):
        body = {"model": self.model, "messages": messages,
                "max_tokens": max_tokens, "stream": False}
        req = urllib.request.Request(
            self.url, data=json.dumps(body).encode(),
            headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
            method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw = resp.read()
        obj = json.loads(raw)
        if "error" in obj and "choices" not in obj:
            raise urllib.error.HTTPError(self.url, 400, str(obj["error"])[:300], {}, None)
        choice = obj["choices"][0]
        msg = choice.get("message", {}) or {}
        content = msg.get("content")
        return {
            "content": content if isinstance(content, str) else "",
            "content_present": isinstance(content, str) and bool(content),
            "finish_reason": choice.get("finish_reason"),
            "usage": obj.get("usage", {}),
        }

    def call(self, messages):
        last_err = ""
        max_tokens = self.max_tokens
        for attempt in range(8):
            cands = self.pool.candidates()
            if not cands:
                raise QuotaExhausted("所有 API key 均不可用: " + self.dead_msg)
            item = cands[0]
            try:
                return self._post(item["key"], messages, max_tokens)
            except urllib.error.HTTPError as e:
                try:
                    body = e.read().decode("utf-8", "replace")
                except Exception:
                    body = ""
                low = body.lower()
                if ("arrearage" in low or "overdue" in low or "in good standing" in low
                        or "insufficient" in low or e.code in (401, 402, 403)):
                    self.dead_msg = body[:300]
                    self.pool.mark_dead(item, body[:160])
                    continue
                if e.code == 429 or e.code >= 500:
                    last_err = f"HTTP {e.code}: {body[:200]}"
                    time.sleep(min(60, 5 * (attempt + 1)) + (attempt * 2))
                    continue
                if e.code == 400 and ("max_tokens" in low or "length" in low) and max_tokens > 8192:
                    max_tokens = max_tokens // 2
                    continue
                raise RuntimeError(f"API HTTP {e.code}: {body[:500]}")
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
                last_err = repr(e)
                time.sleep(min(60, 5 * (attempt + 1)))
                continue
        raise RuntimeError(f"API 重试耗尽: {last_err}")


def ensure_samples(jobs, run_dir):
    sp_dir = run_dir / "samples"
    sp_dir.mkdir(exist_ok=True)
    missing = [j for j in jobs if not (sp_dir / f"{j['id']}.json").exists()]
    if not missing:
        return 0
    registry = Registry(ROOT / ".state/registry.sqlite")
    config = json.loads((ROOT / "config/sampling.json").read_text())
    for j in missing:
        sample = registry.sample("train", config, j["seed"])
        prompt = render(ROOT / "prompts" / f"generator-{j['category']}.txt",
                        context=encode(sample).decode())
        data = {"id": j["id"], "category": j["category"], "seed": j["seed"],
                "port": j["port"], "context": sample, "prompt": prompt}
        (sp_dir / f"{j['id']}.json").write_text(json.dumps(data, ensure_ascii=False))
    return len(missing)


def feedback_message(rid, problems, nfiles=16):
    if isinstance(problems, str):
        problems = [problems]
    body = "\n".join(f"- {p}" for p in problems[:30])
    return ("@@ 流水线校验反馈 @@\n" + body +
            f"\n\n请修正以上问题，然后重新输出 {rid} 的完整 {nfiles} 个文件块"
            "（格式同前：只输出文件块，不要输出块外文字，也不要只输出改动文件）。")


def verify_feedback(rid, last_error, extra_hint="", nfiles=16):
    if "reference command failed" in last_error:
        problems = [
            "参考解 solution/solve.sh 在沙箱内执行失败（退出码非 0，输出可能为空）。常见原因："
            "超出 runtime.timeout_seconds、对公开工件/谜题的解析或参数与 generate.py 生成结果不符、"
            "没有把令牌写入 /case/prize.txt，或 stdout/stderr 打印了多余内容。",
            "请核对：solve.sh 只依赖 python3 -ISB 标准库（或已有基础工具），成功时 stdout 只能有一行提交 JSON；"
            "令牌绝不打印；不要依赖不存在的文件或占位符；枚举/爆破规模要小且立即收敛；"
            "所有数据格式（字段名、字节序、编码、参数）必须与 generator/generate.py 实际写出的一致。",
            f"校验结果: {last_error}",
        ]
    else:
        problems = [last_error]
    if extra_hint:
        problems.append("额外修复提示: " + extra_hint)
    return feedback_message(rid, problems, nfiles)


def save_log(run_dir, rid, log):
    p = run_dir / "logs" / f"{rid}.json"
    p.parent.mkdir(exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(log, ensure_ascii=False, indent=2))
    os.replace(tmp, p)


def process_job(job, ctx):
    rid = job["id"]
    run_dir = ctx["run_dir"]
    log = {"id": rid, "category": job["category"], "port": job["port"], "rounds": []}
    sample_path = run_dir / "samples" / f"{rid}.json"
    if not sample_path.exists():
        return {"id": rid, "category": job["category"], "status": "failed",
                "error": "missing sample", "rounds": 0}
    sample = json.loads(sample_path.read_text())
    service = bool(job.get("service", True))
    nfiles = 16 if service else 15
    template = USER_TEMPLATE if service else USER_TEMPLATE_OFFLINE
    user_msg = template.format(
        rid=rid, cat=job["category"], port=job["port"],
        refs=ctx["refs"][job["category"]], rendered_prompt=sample["prompt"])
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_msg}]
    pkg = run_dir / rid
    last_error = None
    hint = (ctx.get("hints") or {}).get(rid) or ctx.get("extra_hint", "")
    total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    for rnd in range(ctx["max_repairs"] + 1):
        try:
            resp = ctx["api"].call(messages)
        except QuotaExhausted as e:
            last_error = f"额度耗尽: {e}"
            log["rounds"].append({"round": rnd, "api_error": last_error})
            break
        except Exception as e:
            last_error = f"API 错误: {e}"
            log["rounds"].append({"round": rnd, "api_error": last_error})
            break
        content = resp["content"]
        usage = resp.get("usage") or {}
        for k in total_usage:
            total_usage[k] += int(usage.get(k, 0) or 0)
        resp_file = run_dir / "logs" / f"{rid}-r{rnd}.txt"
        resp_file.parent.mkdir(exist_ok=True)
        resp_file.write_text(content)
        round_log = {"round": rnd, "finish_reason": resp.get("finish_reason"),
                     "usage": usage, "response_file": str(resp_file.relative_to(run_dir))}
        messages.append({"role": "assistant", "content": content})
        files, problems = parse_file_blocks(content)
        round_log["files"] = sorted(files)
        if resp.get("finish_reason") == "length":
            problems.append("响应因 max_tokens 被截断（finish_reason=length），输出不完整；请更紧凑地输出完整文件块")
        if not resp.get("content_present"):
            problems.append("响应 content 为空或被截断；请直接输出文件块")
        problems += check_layout(files, job)
        if problems:
            fb = feedback_message(rid, problems, nfiles)
            messages.append({"role": "user", "content": fb})
            round_log["feedback"] = fb[:3000]
            log["rounds"].append(round_log)
            last_error = " | ".join(problems)[:1500]
            continue
        # preflight + verify
        ok, result, err = False, None, ""
        notes = []
        try:
            prepared, token, token_sha, notes = prepare_files(files, job)
            write_package(pkg, prepared)
            exe_sha = build_and_hash(pkg, service)
            patch_executable_sha(pkg, exe_sha)
            left = unresolved_placeholders(pkg)
            if left:
                raise ValueError("存在未替换占位符: " + ", ".join(left[:10]))
            ok, result, err = run_verify(pkg)
        except Exception as e:
            ok, result, err = False, None, f"预检失败: {e}"
        round_log["preflight_notes"] = notes
        if ok:
            round_log["verify"] = {k: result.get(k) for k in
                                   ("initial_sha256", "reset_sha256", "controls", "verdict", "limits")}
            log["rounds"].append(round_log)
            save_log(run_dir, rid, log)
            return {"id": rid, "category": job["category"], "status": "passed",
                    "rounds": rnd + 1, "tokens": total_usage,
                    "initial_sha256": result.get("initial_sha256"),
                    "controls": result.get("controls"),
                    "verdict": result.get("verdict"),
                    "package": str(pkg)}
        last_error = err or "verify failed"
        round_log["error"] = last_error
        log["rounds"].append(round_log)
        messages.append({"role": "user", "content": verify_feedback(rid, last_error, hint, nfiles)})
    save_log(run_dir, rid, log)
    return {"id": rid, "category": job["category"], "status": "failed",
            "rounds": len(log["rounds"]), "tokens": total_usage,
            "error": (last_error or "unknown")[:1500], "package": str(pkg)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--per-category", type=int, default=20)
    parser.add_argument("--start-id", type=int, default=101)
    parser.add_argument("--categories", default="pwn,rev,web")
    parser.add_argument("--keys", type=Path, default=ROOT / ".state/synth-keys.txt")
    parser.add_argument("--base-url", default="https://maas.qianwenaiapi.com/compatible-mode/v1")
    parser.add_argument("--model", default="deepseek-v4.1-flash-1017")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--max-repairs", type=int, default=2)
    parser.add_argument("--max-tokens", type=int, default=32768)
    parser.add_argument("--ids", default="")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--extra-hint", default="")
    parser.add_argument("--hints-file", type=Path, default=None)
    args = parser.parse_args()

    cats = [c.strip() for c in args.categories.split(",") if c.strip()]
    for c in cats:
        if c not in CATEGORIES:
            raise SystemExit(f"unknown category: {c}")
    if args.out is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        args.out = ROOT / "synth" / f"run-{stamp}"
    run_dir = args.out if args.out.is_absolute() else (ROOT / args.out)
    run_dir.mkdir(parents=True, exist_ok=True)

    jobs = []
    idx = args.start_id
    for c in cats:
        for _ in range(args.per_category):
            jobs.append({
                "id": f"challenge_{idx:06d}",
                "category": c,
                "port": 24000 + idx,
                "seed": f"synth-{idx:06d}",
                "service": CATEGORIES[c]["service"],
            })
            idx += 1
    plan_path = run_dir / "plan.json"
    if not plan_path.exists():
        plan_path.write_text(json.dumps({
            "created": datetime.now(timezone.utc).isoformat(),
            "model": args.model, "base_url": args.base_url,
            "categories": cats, "per_category": args.per_category, "jobs": jobs,
        }, ensure_ascii=False, indent=2))

    keys = [line.strip() for line in args.keys.read_text().splitlines() if line.strip()]
    if not keys:
        raise SystemExit("no keys")

    refs = build_refs()
    print(f"[plan] run_dir={run_dir} jobs={len(jobs)} model={args.model} workers={args.workers}",
          flush=True)
    n = ensure_samples(jobs, run_dir)
    print(f"[samples] new={n} total={sum(1 for _ in (run_dir / 'samples').glob('*.json'))}",
          flush=True)

    results_path = run_dir / "results.json"
    results = {}
    if results_path.exists():
        try:
            results = json.loads(results_path.read_text())
        except Exception:
            results = {}
    results_lock = threading.Lock()

    def persist():
        tmp = results_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(results, ensure_ascii=False, indent=2, sort_keys=True))
        os.replace(tmp, results_path)

    selected = jobs
    if args.ids:
        want = {x.strip() for x in args.ids.split(",") if x.strip()}
        selected = [j for j in jobs if j["id"] in want]
    todo = []
    for j in selected:
        prev = results.get(j["id"])
        if prev and not args.force:
            if prev.get("status") == "passed":
                continue
            if prev.get("status") == "failed" and not args.retry_failed:
                continue
        todo.append(j)
    print(f"[run] selected={len(selected)} todo={len(todo)}", flush=True)

    hints = {}
    if args.hints_file is not None:
        hints = json.loads(args.hints_file.read_text())
    ctx = {"run_dir": run_dir, "refs": refs,
           "api": ApiClient(args.base_url, args.model, keys,
                            max_tokens=args.max_tokens),
           "max_repairs": args.max_repairs,
           "extra_hint": args.extra_hint, "hints": hints}

    def worker(job):
        t0 = time.time()
        try:
            res = process_job(job, ctx)
        except QuotaExhausted as e:
            res = {"id": job["id"], "category": job["category"], "status": "failed",
                   "error": f"额度耗尽: {e}", "rounds": 0}
        except Exception as e:
            res = {"id": job["id"], "category": job["category"], "status": "failed",
                   "error": f"内部错误: {e!r}", "rounds": 0}
        res["elapsed_s"] = round(time.time() - t0, 1)
        with results_lock:
            results[job["id"]] = res
            persist()
        print(f"[{res['status']}] {res['id']} ({res['category']}) "
              f"rounds={res.get('rounds')} {res.get('elapsed_s')}s "
              + (res.get("error", "")[:180].replace("\n", " ") if res["status"] == "failed" else ""),
              flush=True)
        return res

    done = 0
    quota_hit = False
    if todo:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool_ex:
            futures = {pool_ex.submit(worker, j): j for j in todo}
            for fut in as_completed(futures):
                res = fut.result()
                done += 1
                if res.get("error", "").startswith("额度耗尽"):
                    quota_hit = True
                    for f in futures:
                        f.cancel()
                print(f"[progress] {done}/{len(todo)}", flush=True)

    passed = sum(1 for r in results.values() if r.get("status") == "passed")
    failed = sum(1 for r in results.values() if r.get("status") == "failed")
    summary = {
        "run_dir": str(run_dir), "model": args.model,
        "passed": passed, "failed": failed,
        "by_category": {},
        "keys_alive": ctx["api"].pool.alive_count(),
    }
    for c in cats:
        ids = [j["id"] for j in jobs if j["category"] == c]
        summary["by_category"][c] = {
            "passed": sum(1 for i in ids if results.get(i, {}).get("status") == "passed"),
            "failed": sum(1 for i in ids if results.get(i, {}).get("status") == "failed"),
        }
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print("[summary] " + json.dumps(summary, ensure_ascii=False), flush=True)
    if quota_hit:
        print("[warn] 额度耗尽，部分任务未完成", flush=True)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
