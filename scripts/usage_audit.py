"""Best-effort OpenCode Go billing telemetry. Never persist prompts, outputs or keys."""
import json
import os
import sys
import time
import uuid
from decimal import Decimal, InvalidOperation

ROLES = {"author": "出题", "trial": "试解", "review": "评审", "final": "盲解"}


def money(value):
    """Preserve the provider's decimal value, including a genuine zero."""
    try:
        amount = Decimal(str(value))
        if amount.is_finite() and 0 <= amount < 10**12 and amount.as_tuple().exponent >= -24:
            return format(amount, "f")
    except (InvalidOperation, ValueError):
        pass
    return None


def receipt(usage):
    meta = usage.get("opencode") if isinstance(usage, dict) else None
    if not isinstance(meta, dict) or meta.get("billing_source") != "go":
        return {}
    result = {k: money(meta.get(k)) for k in ("allowance", "list_cost")}
    tokens = meta.get("tokens")
    if isinstance(tokens, dict):
        result["tokens"] = {k: tokens[k] for k in ("input", "output", "reasoning", "cache_read",
                            "cache_write_5m", "cache_write_1h") if type(tokens.get(k)) is int}
    return result


class JobMeter:
    """One instance per job, never shared between worker threads."""
    def __init__(self, client, folder, job):
        self.client = client
        self.job = job
        self.path = folder / "usage" / (job + ".jsonl")
        self.warned = False

    def _write(self, event, fields, **extra):
        try:
            row = dict(fields, event=event, at_ms=time.time_ns() // 1_000_000, **extra)
            line = (json.dumps(row, separators=(",", ":")) + "\n").encode()
            self.path.parent.mkdir(mode=0o700, exist_ok=True)
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
            fd = os.open(self.path, flags, 0o600)
            try:
                if os.write(fd, line) != len(line):
                    raise OSError("short audit write")
            finally:
                os.close(fd)
        except (OSError, ValueError, TypeError):
            # A telemetry failure must never enter ApiClient's network retry loop.
            if not self.warned:
                self.warned = True
                print(f"[{self.job}] billing audit write failed", file=sys.stderr, flush=True)

    def call(self, messages, role):
        turn = uuid.uuid4().hex
        attempt = 0

        def capture(slot, send):
            nonlocal attempt
            attempt += 1
            fields = dict(job=self.job, role=role, turn=turn, request=f"{turn}-{attempt}",
                          attempt=attempt, key_slot=slot)
            self._write("start", fields)
            start = time.monotonic()
            try:
                response = send()
            except Exception as exc:
                self._write("error", fields, error=type(exc).__name__, status=getattr(exc, "code", None),
                            elapsed_ms=round(1000 * (time.monotonic() - start)))
                raise
            bill = receipt(response.get("usage") if isinstance(response, dict) else None)
            self._write("receipt" if bill.get("allowance") is not None else "missing", fields,
                        elapsed_ms=round(1000 * (time.monotonic() - start)), **bill)
            return response

        return self.client.call(messages, audit=capture)


def for_job(client, folder, job):
    if getattr(client, "opencode", False):
        return JobMeter(client, folder, job)
    return client


def role_call(client, messages, role):
    if isinstance(client, JobMeter):
        return client.call(messages, role)
    return client.call(messages)
