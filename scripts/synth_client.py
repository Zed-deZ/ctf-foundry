"""Shared minimal OpenAI-compatible client and ===FILE=== block parser.

Extracted verbatim from scripts/synth_batch.py so that synth_env.py and tests can
reuse the same retry, key-rotation and block-parsing behavior without touching
the legacy batch driver.
"""
import json
import re
import threading
import time
import urllib.error
import urllib.request


FILE_HEAD = re.compile(r"^===FILE\s+(\S+?)\s*===$")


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
