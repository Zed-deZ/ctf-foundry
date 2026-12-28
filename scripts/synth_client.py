"""Shared minimal OpenAI-compatible client and ===FILE=== block parser.

Extracted verbatim from scripts/synth_batch.py so that synth_env.py and tests can
reuse the same retry, key-rotation and block-parsing behavior without touching
the legacy batch driver.
"""
import io
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit


FILE_HEAD = re.compile(r"^===FILE\s+(\S+?)\s*===$")

# opencode gateway: all requests of the batch share one fixed session id so the
# gateway routes them to the same backend and prompt-prefix cache hits stay high.
OPENCODE_SESSION_ID = "ctf-foundry-env-v1-20261225"
USER_AGENT = "ctf-foundry-synth/1.0"
QUOTA_TTL = 15.0          # seconds between proactive /usage refreshes
QUOTA_POLL = 30.0         # sleep granularity while a quota window is exhausted
QUOTA_MARGIN = 20.0       # extra seconds after resetsAt before retrying
QUOTA_MAX_INLINE_WAIT = 7 * 24 * 3600.0  # monthly waits raise instead of sleeping weeks
QUOTA_HINTS = ("rate limit", "rate-limit", "rate_limit", "usage limit",
               "usage_limit", "quota", "too many requests", "limit reached",
               "limit exceeded", "rate_limited")


def _parse_reset_ts(value):
    if not isinstance(value, str) or not value:
        return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _utc_text(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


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
        base = base_url.rstrip("/")
        self.url = base + "/chat/completions"
        self.model = model
        self.pool = KeyPool(keys)
        self.max_tokens = max_tokens
        # Opt-in reasoning effort (e.g. low/high/xhigh) for OpenAI-compatible
        # gateways such as magpie; unset keeps the request body unchanged.
        self.reasoning_effort = (os.environ.get("SYNTH_REASONING_EFFORT") or "").strip() or None
        # Opt-in Anthropic Messages options for GLM on z.ai. GLM-5.3 always
        # thinks and ignores thinking.budget_tokens, so reasoning depth must be
        # set with output_config.effort; streaming avoids long buffered waits.
        self.anthropic_effort = (os.environ.get("SYNTH_ANTHROPIC_EFFORT") or "").strip() or None
        self.anthropic_stream = (os.environ.get("SYNTH_ANTHROPIC_STREAM") or "").strip().lower() in ("1", "true", "yes", "on")
        self.timeout = timeout
        self.lock = threading.Lock()
        self.dead_msg = ""
        parts = urlsplit(base)
        host = (parts.hostname or "").lower()
        self.opencode = host == "opencode.ai" or host.endswith(".opencode.ai")
        # Opt-in Anthropic Messages protocol for endpoints whose base URL ends
        # with /anthropic (e.g. https://api.z.ai/api/anthropic). Default
        # OpenAI-compatible behavior is unchanged when the path doesn't match.
        self.anthropic = False
        path = parts.path.rstrip("/")
        if path.endswith("/anthropic") or path.endswith("/anthropic/v1"):
            self.anthropic = True
            self.url = base + ("/messages" if path.endswith("/v1") else "/v1/messages")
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
        self._quota_lock = threading.Lock()
        self._quota_fetch_lock = threading.Lock()
        self._quota_block_until = 0.0
        self._quota_checked_at = 0.0

    def _headers(self, key):
        if self.anthropic:
            return {"x-api-key": key,
                    "anthropic-version": "2023-06-01",
                    "Content-Type": "application/json",
                    "User-Agent": USER_AGENT}
        headers = {"Authorization": "Bearer " + key,
                   "Content-Type": "application/json",
                   "User-Agent": USER_AGENT}
        if self.opencode:
            headers["x-opencode-session"] = OPENCODE_SESSION_ID
        return headers

    @staticmethod
    def _anthropic_messages(messages):
        """Convert OpenAI-style chat messages to Anthropic system + messages."""
        system_parts = []
        converted = []
        for message in messages:
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            content = message.get("content")
            if not isinstance(content, str):
                content = "" if content is None else json.dumps(content, ensure_ascii=False)
            if role == "system":
                if content:
                    system_parts.append(content)
                continue
            if role not in ("user", "assistant"):
                role = "user"
            if converted and converted[-1]["role"] == role:
                converted[-1]["content"] = converted[-1]["content"] + "\n\n" + content
            else:
                converted.append({"role": role, "content": content})
        if converted and converted[0]["role"] != "user":
            converted.insert(0, {"role": "user", "content": "."})
        return "\n\n".join(system_parts), converted

    def _post_anthropic(self, key, messages, max_tokens):
        system_text, converted = self._anthropic_messages(messages)
        body = {"model": self.model, "max_tokens": max_tokens, "messages": converted}
        if system_text:
            body["system"] = system_text
        if self.anthropic_effort:
            body["thinking"] = {"type": "enabled"}
            body["output_config"] = {"effort": self.anthropic_effort}
        if self.anthropic_stream:
            body["stream"] = True
            return self._post_anthropic_stream(key, body)
        req = urllib.request.Request(
            self.url, data=json.dumps(body).encode(),
            headers=self._headers(key), method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw = resp.read()
        obj = json.loads(raw)
        if obj.get("type") == "error" or ("error" in obj and "content" not in obj):
            detail = json.dumps(obj["error"], ensure_ascii=False).encode()
            raise urllib.error.HTTPError(self.url, 400, str(obj["error"])[:300],
                                         {}, io.BytesIO(detail))
        blocks = obj.get("content")
        blocks = blocks if isinstance(blocks, list) else []
        content = "".join(block.get("text", "") for block in blocks
                          if isinstance(block, dict) and block.get("type") == "text"
                          and isinstance(block.get("text"), str))
        stop = obj.get("stop_reason")
        finish_reason = {"end_turn": "stop", "stop_sequence": "stop",
                         "max_tokens": "length", "tool_use": "tool_calls",
                         "refusal": "content_filter"}.get(stop, stop)
        raw_usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
        return self._anthropic_result(content, finish_reason, raw_usage)

    @staticmethod
    def _anthropic_result(content, finish_reason, raw_usage):
        raw_usage = raw_usage if isinstance(raw_usage, dict) else {}
        prompt_tokens = 0
        for field in ("input_tokens", "cache_read_input_tokens",
                      "cache_creation_input_tokens"):
            value = raw_usage.get(field)
            if isinstance(value, int) and not isinstance(value, bool):
                prompt_tokens += value
        completion = raw_usage.get("output_tokens")
        completion_tokens = completion if isinstance(completion, int) and not isinstance(completion, bool) else 0
        return {
            "content": content,
            "content_present": bool(content),
            "finish_reason": finish_reason,
            "usage": {"prompt_tokens": prompt_tokens,
                      "completion_tokens": completion_tokens,
                      "total_tokens": prompt_tokens + completion_tokens},
        }

    def _post_anthropic_stream(self, key, body):
        headers = self._headers(key)
        headers["Accept"] = "text/event-stream"
        req = urllib.request.Request(
            self.url, data=json.dumps(body).encode(),
            headers=headers, method="POST")
        content_parts = []
        usage_acc = {}
        stop = None
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    event = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                kind = event.get("type")
                if kind == "error":
                    err = event.get("error", event)
                    detail = json.dumps(err, ensure_ascii=False).encode()
                    err_type = str(err.get("type") if isinstance(err, dict) else "").lower()
                    err_text = detail.decode("utf-8", "replace").lower()
                    code = 400
                    if "rate_limit" in err_type or "rate limit" in err_text or "1302" in err_text:
                        code = 429
                    elif "overloaded" in err_type or "overloaded" in err_text:
                        code = 529
                    raise urllib.error.HTTPError(self.url, code, str(err)[:300],
                                                 {}, io.BytesIO(detail))
                if kind == "message_start":
                    message = event.get("message")
                    if isinstance(message, dict) and isinstance(message.get("usage"), dict):
                        usage_acc.update(message["usage"])
                elif kind == "content_block_delta":
                    delta = event.get("delta")
                    if isinstance(delta, dict) and delta.get("type") == "text_delta":
                        text = delta.get("text")
                        if isinstance(text, str):
                            content_parts.append(text)
                elif kind == "message_delta":
                    delta = event.get("delta")
                    if isinstance(delta, dict) and delta.get("stop_reason") is not None:
                        stop = delta.get("stop_reason")
                    usage = event.get("usage")
                    if isinstance(usage, dict):
                        usage_acc.update(usage)
        finish_reason = {"end_turn": "stop", "stop_sequence": "stop",
                         "max_tokens": "length", "tool_use": "tool_calls",
                         "refusal": "content_filter"}.get(stop, stop)
        return self._anthropic_result("".join(content_parts), finish_reason, usage_acc)

    def _post(self, key, messages, max_tokens):
        if self.anthropic:
            return self._post_anthropic(key, messages, max_tokens)
        body = {"model": self.model, "messages": messages,
                "max_tokens": max_tokens, "stream": False}
        if self.reasoning_effort:
            body["reasoning_effort"] = self.reasoning_effort
        req = urllib.request.Request(
            self.url, data=json.dumps(body).encode(),
            headers=self._headers(key), method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw = resp.read()
        obj = json.loads(raw)
        if "error" in obj and "choices" not in obj:
            detail = json.dumps(obj["error"], ensure_ascii=False).encode()
            raise urllib.error.HTTPError(self.url, 400, str(obj["error"])[:300],
                                         {}, io.BytesIO(detail))
        choice = obj["choices"][0]
        msg = choice.get("message", {}) or {}
        content = msg.get("content")
        return {
            "content": content if isinstance(content, str) else "",
            "content_present": isinstance(content, str) and bool(content),
            "finish_reason": choice.get("finish_reason"),
            "usage": obj.get("usage", {}),
        }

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

    def _apply_quota_state(self, usage):
        blocking = self._quota_blocking(usage)
        if not blocking:
            with self._quota_lock:
                self._quota_block_until = 0.0
            return False
        now = time.time()
        reset_ts = max(item[3] for item in blocking)
        wait = reset_ts - now
        desc = ", ".join(f"{name}={status}@{percent:g}%"
                         for name, status, percent, _ in blocking)
        if wait > QUOTA_MAX_INLINE_WAIT:
            raise QuotaExhausted(
                f"opencode 配额恢复时间 {_utc_text(reset_ts)} 超过自动等待上限"
                f"（{desc}），请人工处理")
        wake = reset_ts + QUOTA_MARGIN
        with self._quota_lock:
            self._quota_block_until = wake
        print(f"[quota] 限额触发（{desc}），暂停请求至 {_utc_text(wake)}"
              f"（约 {max(0.0, wait) / 60:.1f} 分钟）", flush=True)
        return True

    def _quota_gate(self, key, force=False):
        """Wait while an opencode quota window is exhausted. Returns True if it waited."""
        if not self.usage_url:
            return False
        waited = False
        while True:
            now = time.time()
            with self._quota_lock:
                block_until = self._quota_block_until
                checked_at = self._quota_checked_at
            if block_until > now:
                waited = True
                time.sleep(min(QUOTA_POLL, block_until - now))
                continue
            if not force and now - checked_at < QUOTA_TTL:
                return waited
            with self._quota_fetch_lock:
                now = time.time()
                with self._quota_lock:
                    if not force and now - self._quota_checked_at < QUOTA_TTL:
                        return waited
                    if self._quota_block_until > now:
                        continue
                usage = self._fetch_usage(key)
                with self._quota_lock:
                    self._quota_checked_at = time.time()
                if not usage:
                    return waited
                if not self._apply_quota_state(usage):
                    return waited

    def call(self, messages, *, audit=None):
        last_err = ""
        max_tokens = self.max_tokens
        attempts = 0
        while attempts < 8:
            cands = self.pool.candidates()
            if not cands:
                raise QuotaExhausted("所有 API key 均不可用: " + self.dead_msg)
            item = cands[0]
            if self.usage_url:
                self._quota_gate(item["key"])
            try:
                if audit is not None:
                    return audit(item["idx"], lambda: self._post(item["key"], messages, max_tokens))
                return self._post(item["key"], messages, max_tokens)
            except urllib.error.HTTPError as e:
                try:
                    body = e.read().decode("utf-8", "replace")
                except Exception:
                    body = ""
                low = body.lower()
                if self.usage_url and (
                        e.code == 429 or e.code in (402, 403)
                        or any(k in low for k in QUOTA_HINTS)):
                    if self._quota_gate(item["key"], force=True):
                        continue
                if ("arrearage" in low or "overdue" in low or "in good standing" in low
                        or "insufficient" in low or e.code in (401, 402, 403)):
                    self.dead_msg = body[:300]
                    self.pool.mark_dead(item, body[:160])
                    continue
                if e.code == 429 or e.code >= 500:
                    last_err = f"HTTP {e.code}: {body[:200]}"
                    attempts += 1
                    time.sleep(min(60, 5 * attempts) + (attempts * 2))
                    continue
                if e.code == 400 and ("max_tokens" in low or "length" in low) and max_tokens > 8192:
                    max_tokens = max_tokens // 2
                    attempts += 1
                    continue
                raise RuntimeError(f"API HTTP {e.code}: {body[:500]}")
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
                last_err = repr(e)
                attempts += 1
                time.sleep(min(60, 5 * attempts))
                continue
        raise RuntimeError(f"API 重试耗尽: {last_err}")
