"""OpenAI-compatible streaming client for the ARTEX-style SFT sampler.

Streams chat completions, captures reasoning_content / content / tool_calls /
usage from SSE, and records raw_request + raw_response per call (ARTEX raw-first
convention). Key rotation and opencode quota handling mirror synth_client.py,
but every call is streaming because we need the model's thinking trace.
"""
import json
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit

USER_AGENT = "ctf-foundry-sft/1.0"
OPENCODE_SESSION_ID = "ctf-foundry-sft-20261228"
QUOTA_HINTS = ("rate limit", "rate-limit", "rate_limit", "usage limit",
               "usage_limit", "quota", "too many requests", "limit reached",
               "limit exceeded", "rate_limited")
QUOTA_MAX_INLINE_WAIT = 900.0  # longer quota windows surface as QuotaExhausted for resume


class SftApiError(RuntimeError):
    def __init__(self, message, *, status=None, retryable=False, quota=False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.quota = quota


class QuotaExhausted(SftApiError):
    def __init__(self, message):
        super().__init__(message, status=429, retryable=False, quota=True)


def _parse_reset_ts(value):
    if not isinstance(value, str) or not value:
        return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _utc_text(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def load_keys(paths):
    """Read API keys from files (one per line, '#' comments ignored). Never log values."""
    keys = []
    for path in paths:
        text = open(path, "r", encoding="utf-8").read()
        for line in text.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                keys.append(line)
    seen, out = set(), []
    for key in keys:
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def parse_sse_assistant(raw_response):
    """Rebuild the final assistant message from an SSE stream.

    Returns (message, finish_reason, usage, request_ids, models).
    message has role/content always; reasoning_content/tool_calls when present.
    """
    content, reasoning, tcs = [], [], {}
    finish = None
    usage = None
    ids, models = [], []
    for line in (raw_response or "").split("\n"):
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            d = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if not isinstance(d, dict):
            continue
        if "error" in d and not d.get("choices"):
            err = d.get("error")
            raise SftApiError("stream error: " + json.dumps(err, ensure_ascii=False)[:300])
        if d.get("model"):
            model = str(d["model"])
            if model not in models:
                models.append(model)
        if d.get("id") and d["id"] not in ids:
            ids.append(d["id"])
        if isinstance(d.get("usage"), dict):
            usage = d["usage"]
        choices = d.get("choices") or []
        if not choices:
            continue
        ch = choices[0] or {}
        delta = ch.get("delta") or {}
        if delta.get("reasoning_content"):
            reasoning.append(delta["reasoning_content"])
        elif delta.get("reasoning"):
            reasoning.append(delta["reasoning"])
        if delta.get("content"):
            content.append(delta["content"])
        for tc in delta.get("tool_calls") or []:
            idx = tc.get("index", 0)
            slot = tcs.setdefault(idx, {"id": "", "type": "function",
                                        "function": {"name": "", "arguments": ""}})
            if tc.get("id"):
                slot["id"] = tc["id"]
            fn = tc.get("function") or {}
            if fn.get("name"):
                slot["function"]["name"] += fn["name"]
            if fn.get("arguments"):
                slot["function"]["arguments"] += fn["arguments"]
        if ch.get("finish_reason"):
            finish = ch["finish_reason"]
    msg = {"role": "assistant", "content": "".join(content)}
    if reasoning:
        msg["reasoning_content"] = "".join(reasoning)
    if tcs:
        for i, slot in tcs.items():
            if not slot["id"]:
                slot["id"] = "call_%d" % i
        msg["tool_calls"] = [tcs[i] for i in sorted(tcs)]
    return msg, finish, usage or {}, ids, models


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
                print("[keys] key#%d disabled: %s" % (item["idx"], reason[:120]), flush=True)

    def alive_count(self):
        with self.lock:
            return sum(1 for it in self.items if not it["dead"])


class StreamClient:
    """Streaming chat completions with key rotation and quota gating."""

    def __init__(self, base_url, model, keys, *, max_tokens=32768, timeout=180,
                 stream_timeout=1800, strip_reasoning_history=False,
                 session_header=OPENCODE_SESSION_ID, request_extra=None):
        if not keys:
            raise ValueError("no API keys configured")
        self.base = base_url.rstrip("/")
        self.url = self.base + "/chat/completions"
        self.model = model
        self.pool = KeyPool(keys)
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.stream_timeout = stream_timeout
        self.strip_reasoning_history = strip_reasoning_history
        self.session_header = session_header
        self.request_extra = dict(request_extra or {})
        parts = urlsplit(self.base)
        host = (parts.hostname or "").lower()
        self.opencode = host == "opencode.ai" or host.endswith(".opencode.ai")
        self.usage_url = None
        if self.opencode:
            path = parts.path.rstrip("/")
            if path.endswith("/openai/v1"):
                path = path[:-len("/openai/v1")] + "/v1/usage"
            elif path.endswith("/openai"):
                path = path[:-len("/openai")] + "/v1/usage"
            else:
                path = path + "/usage"
            self.usage_url = urlunsplit((parts.scheme, parts.netloc, path, "", ""))
        self._lock = threading.Lock()
        self._blocked = {}  # key index -> wake timestamp
        self._dead_msg = ""

    def _wire_messages(self, messages):
        if not self.strip_reasoning_history:
            return messages
        out = []
        for m in messages:
            if isinstance(m, dict) and m.get("role") == "assistant" and "reasoning_content" in m:
                m = {k: v for k, v in m.items() if k != "reasoning_content"}
            out.append(m)
        return out

    def _headers(self, key):
        headers = {"Authorization": "Bearer " + key,
                   "Content-Type": "application/json",
                   "Accept": "text/event-stream",
                   "User-Agent": USER_AGENT}
        if self.opencode:
            headers["x-opencode-session"] = self.session_header
        return headers

    def _fetch_usage(self, key):
        if not self.usage_url:
            return None
        req = urllib.request.Request(
            self.usage_url,
            headers={"Authorization": "Bearer " + key,
                     "User-Agent": USER_AGENT,
                     "Accept": "application/json"},
            method="GET")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                obj = json.loads(resp.read())
        except Exception:
            return None
        usage = obj.get("usage") if isinstance(obj, dict) else None
        return usage if isinstance(usage, dict) else None

    @staticmethod
    def _quota_blocking(usage):
        now = time.time()
        blocking = []
        for name in ("rolling", "weekly", "monthly"):
            window = usage.get(name) if isinstance(usage, dict) else None
            if not isinstance(window, dict):
                continue
            status = str(window.get("status") or "ok").strip().lower()
            try:
                percent = float(window.get("percent") or 0)
            except (TypeError, ValueError):
                percent = 0.0
            if status != "ok" or percent >= 100.0:
                reset_ts = _parse_reset_ts(window.get("resetsAt"))
                if reset_ts <= now:
                    reset_ts = now + 60.0
                blocking.append((name, status, percent, reset_ts))
        return blocking

    def _note_quota(self, item):
        """Check /usage for a key and record its wake time. Returns wake ts or None."""
        usage = self._fetch_usage(item["key"])
        if not usage:
            return None
        blocking = self._quota_blocking(usage)
        if not blocking:
            with self._lock:
                self._blocked.pop(item["idx"], None)
            return None
        wake = max(b[3] for b in blocking) + 20.0
        desc = ", ".join("%s=%s@%g%%" % (n, s, p) for n, s, p, _ in blocking)
        with self._lock:
            self._blocked[item["idx"]] = wake
        print("[quota] key#%d limited (%s), window resets %s"
              % (item["idx"], desc, _utc_text(wake)), flush=True)
        return wake

    def _pick_key(self):
        while True:
            cands = self.pool.candidates()
            if not cands:
                raise QuotaExhausted("all API keys unavailable: " + self._dead_msg)
            now = time.time()
            open_items = [it for it in cands if self._blocked.get(it["idx"], 0.0) <= now]
            if open_items:
                return open_items[0]
            wake = min(self._blocked[it["idx"]] for it in cands if it["idx"] in self._blocked)
            wait = wake - now
            if wait > QUOTA_MAX_INLINE_WAIT:
                raise QuotaExhausted("opencode quota exhausted until %s" % _utc_text(wake))
            print("[quota] waiting %.0fs for quota reset" % max(0.0, wait), flush=True)
            time.sleep(max(0.0, min(wait, 30.0)))

    def call(self, messages, tools, *, role, session_id, record_id):
        """Run one streamed completion. Returns (record_dict, assistant_msg, finish)."""
        wire = self._wire_messages(messages)
        body = {"model": self.model, "messages": wire, "stream": True,
                "stream_options": {"include_usage": True},
                "max_tokens": self.max_tokens}
        body.update(self.request_extra)
        if tools:
            body["tools"] = tools
        raw_body = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        last_err = None
        max_attempts = 8
        for attempt in range(max_attempts):
            item = self._pick_key()
            req = urllib.request.Request(self.url, data=raw_body.encode("utf-8"),
                                         headers=self._headers(item["key"]), method="POST")
            tic = time.monotonic()
            try:
                chunks = []
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    deadline = time.monotonic() + self.stream_timeout
                    while True:
                        if time.monotonic() > deadline:
                            raise TimeoutError("stream deadline exceeded")
                        line = resp.readline()
                        if not line:
                            break
                        chunks.append(line)
                raw = b"".join(chunks).decode("utf-8", "replace")
                msg, finish, usage, ids, _models = parse_sse_assistant(raw)
            except urllib.error.HTTPError as e:
                try:
                    err_body = e.read().decode("utf-8", "replace")
                except Exception:
                    err_body = ""
                low = err_body.lower()
                if e.code == 429 or (e.code in (402, 403) and any(k in low for k in QUOTA_HINTS)):
                    if self.usage_url:
                        wake = self._note_quota(item)
                        if wake is not None:
                            continue
                    last_err = "HTTP %d: %s" % (e.code, err_body[:200])
                    time.sleep(min(60, 5 * (attempt + 1)))
                    continue
                if (e.code in (401, 402, 403) or "arrearage" in low or "overdue" in low
                        or "in good standing" in low or "insufficient" in low):
                    self._dead_msg = err_body[:200]
                    self.pool.mark_dead(item, err_body[:120])
                    continue
                if e.code == 429 or e.code >= 500:
                    last_err = "HTTP %d: %s" % (e.code, err_body[:200])
                    time.sleep(min(60, 5 * (attempt + 1)))
                    continue
                raise SftApiError("HTTP %d: %s" % (e.code, err_body[:300]), status=e.code)
            except (urllib.error.URLError, TimeoutError, OSError, ConnectionError) as e:
                last_err = repr(e)
                time.sleep(min(30, 3 * (attempt + 1)))
                continue
            except SftApiError as e:
                last_err = str(e)
                if e.quota:
                    continue
                time.sleep(min(30, 3 * (attempt + 1)))
                continue
            if not raw.strip():
                last_err = "empty SSE stream"
                time.sleep(min(30, 3 * (attempt + 1)))
                continue
            if finish is None and not msg.get("tool_calls") and not msg.get("content"):
                last_err = "incomplete SSE stream"
                time.sleep(min(30, 3 * (attempt + 1)))
                continue
            record = {
                "id": record_id,
                "model": self.model,
                "worker": role,
                "session_id": session_id,
                "raw_request": raw_body,
                "raw_response": raw,
                "status": "ok",
                "usage": usage,
                "request_ids": ids,
                "latency_ms": round(1000 * (time.monotonic() - tic)),
                "finish": finish,
                "tools_used": [c["function"]["name"] for c in msg.get("tool_calls") or []],
            }
            return record, msg, finish
        raise SftApiError("API retries exhausted: " + str(last_err))
