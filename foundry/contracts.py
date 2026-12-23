"""Validation at the trust boundary. Never echo rejected content in an error."""
import base64
import binascii
import hashlib
import html
import json
import math
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
POOLS = ("environment", "seed", "exemplar")
SPLITS = ("dev", "train", "eval")


class Rejected(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Rejected(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode()


def _pairs(pairs):
    out = dict(pairs)
    require(len(out) == len(pairs), "duplicate JSON key")
    return out


def _number(value):
    result = float(value)
    require(math.isfinite(result), "non-finite number")
    return result


def parse(data, limit=1 << 20):
    require(len(data) <= limit, "JSON size limit")
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs,
                           parse_float=_number, parse_constant=_number)
        encode(value)  # reject lone surrogates
        return value
    except (ValueError, RecursionError) as e:
        raise Rejected("invalid or ambiguous JSON") from e


@lru_cache(None)
def validator(name):
    schema = parse((ROOT / "contracts" / f"{name}.schema.json").read_bytes())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def validate(name, value):
    error = next(validator(name).iter_errors(value), None)
    if error:
        where = ".".join(map(str, error.absolute_schema_path))
        raise Rejected(f"{name} schema rejected at {where}")
    return value


def normalized(s):
    return "".join(c for c in unicodedata.normalize("NFKC", s).casefold()
                   if unicodedata.category(c) not in {"Cf", "Mn", "Me"})


LEAK = re.compile(
    r"(?:flag|ctf|htb|thm|pico)\s*\{"
    r"|(?:\b(?:flag|answer|secret|solution)\b|答案|口令|密钥)\s*(?:=|:|is\b|是|为)"
    r"|\b(?:write[\s_-]*up|walk[\s_-]*through|official solution|solution guide|"
    r"reference solution|answer key|step.by.step solution|spoiler)\b"
    r"|(?:^|[\n/#.\s_-])(?:solutions?|answers?|solve|exploit)(?:\.(?:py|md|txt|sh)\b|/|\s*$)"
    r"|(?:the\s+)?(?:answer|flag)\s+(?:is|equals)\b|^[ \t]*(?:[#*]+[ \t]*)?(?:how to solve|solution steps)\b"
    r"|题解|解题(?:步骤|思路|过程|方法|脚本)|参考(?:解|答案)|标准答案|解法|正确答案|答案解析",
    re.MULTILINE)
TOKEN = re.compile(r"(?<![\w+/])[a-zA-Z0-9+/]{12,}={0,2}(?![\w+/])")


def scan(text, depth=0):
    require("\x00" not in text, "NUL in text")
    for _ in range(3):
        decoded = html.unescape(unquote(text))
        if decoded == text:
            break
        text = decoded
    value = normalized(text)
    compact = re.sub(r"[\s.\-_*`]+", "", value)
    require(not LEAK.search(value) and not re.search(
        r"(?:flag|ctf|htb|thm)\{|writeup|题解|解题思路|参考解|答案[:=]", compact),
        "possible flag or solution leak")
    if depth == 0:
        for token in TOKEN.findall(text):
            try:
                decoded = base64.b64decode(token + "==", validate=False).decode()
            except (ValueError, binascii.Error):
                continue
            if decoded.isprintable() or "\n" in decoded:
                scan(decoded, 1)


def scan_values(value):
    if isinstance(value, str):
        scan(value)
    elif isinstance(value, list):
        for item in value:
            scan_values(item)
    elif isinstance(value, dict):
        for item in value.values():
            scan_values(item)


def canonical_uri(uri):
    """Conservative identity, ignoring query, fragment, case and trailing slashes."""
    parts = urlsplit(uri)
    require(parts.scheme in ("https", "urn") and not re.search(r"[\s\\\x00-\x1f]", uri),
            "invalid source URI")
    if parts.scheme == "https":
        require(parts.hostname and "@" not in parts.netloc and parts.port in (None, 443),
                "bad source authority")
    else:
        require(not parts.netloc and ":" in parts.path, "invalid URN")
    path = normalized(unquote(parts.path))
    require(not any(p in (".", "..") for p in path.split("/")) and
            not re.search(r"[%\\\x00-\x1f]", path), "ambiguous URI")
    return parts.scheme + ":" + ("//" + parts.hostname.lower() if parts.hostname else "") + path.rstrip("/")


def entry_contract(entry):
    require(isinstance(entry, dict) and entry.get("pool") in POOLS, "unknown pool")
    validate(entry["pool"], entry)
    scan_values(entry)
    canonical_uri(entry["source"]["uri"])
    if entry["pool"] == "environment":
        version = entry["software"]["version"].casefold()
        require(not re.search(r"(^|[.+_-])(latest|stable|head|main|master|nightly|rolling|snapshot|x)($|[.+_-])",
                              version), "floating version")
    return entry
