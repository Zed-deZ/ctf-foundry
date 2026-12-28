"""Billing projection for the dashboard. Only allowlisted data leaves the reader."""
import json
from decimal import Decimal
from functools import lru_cache

if __package__:
    from .usage_audit import ROLES, money, receipt
else:
    from usage_audit import ROLES, money, receipt


def signature(path):
    try:
        stat = path.stat()
        return stat.st_ino, stat.st_size, stat.st_mtime_ns
    except FileNotFoundError:
        return None


def _requests(path, job):
    """Match by physical request, including interrupted calls and duplicate lines."""
    calls = {}
    invalid = 0
    with path.open("rb") as stream:
        for line in stream:
            try:
                row = json.loads(line, parse_float=Decimal)
                role, request, event = row["role"], row["request"], row["event"]
                if (row["job"] != job or role not in ROLES or not isinstance(request, str)
                        or event not in ("start", "receipt", "missing", "error")):
                    raise ValueError
                call = calls.setdefault(request, dict(role=role, state="open", amount=None))
                if role != call["role"]:
                    raise ValueError
                if event == "start":
                    if type(row.get("at_ms")) is int and 0 <= row["at_ms"] < 10**13:
                        call["at"] = row["at_ms"] // 1000
                    if type(row.get("attempt")) is int:
                        call["attempt"] = row["attempt"]
                    continue
                amount = money(row.get("allowance")) if event == "receipt" else None
                if call["state"] == "receipt":
                    if amount != call["amount"]:
                        invalid += 1
                    continue
                call.update(state="missing" if event == "receipt" and amount is None else event,
                            amount=amount)
                if type(row.get("elapsed_ms")) is int:
                    call["ms"] = row["elapsed_ms"]
            except (KeyError, ValueError, TypeError):
                invalid += 1
    return list(calls.values()), invalid


def _history(path):
    log = json.loads(path.read_bytes(), parse_float=Decimal)
    rows = []
    for step in log.get("steps", []):
        if not isinstance(step, dict) or "usage" not in step:
            continue
        amount = receipt(step["usage"]).get("allowance")
        rows.append(dict(role="author", amount=amount, state="receipt" if amount is not None else "missing"))
    return rows


@lru_cache(maxsize=1024)
def _project(folder, job, ledger_stamp, log_stamp):
    calls, invalid = [], 0
    if ledger_stamp:
        calls, invalid = _requests(folder / "usage" / (job + ".jsonl"), job)
    # The finished job log repeats author receipts. A legacy job may also have
    # a newer, separately audited final evaluation and no audited author calls.
    history = []
    if log_stamp and not any(r["role"] == "author" for r in calls):
        history = _history(folder / "logs" / (job + ".json"))
        calls = history + calls
    if not calls and not invalid:
        return None, None
    roles = {}
    total = Decimal(0)
    for role in ROLES:
        subset = [r for r in calls if r["role"] == role]
        if not subset:
            continue
        amounts = [Decimal(r["amount"]) for r in subset if r["amount"] is not None]
        subtotal = sum(amounts, Decimal(0))
        total += subtotal
        roles[role] = dict(amount=format(subtotal, "f") if amounts else None,
                           requests=len(subset), receipts=len(amounts))
    count = sum(r["receipts"] for r in roles.values())
    summary = dict(amount=format(total, "f") if count else None, roles=roles, legacy=bool(history),
                   requests=len(calls), receipts=count, invalid=invalid)
    return summary, json.dumps(calls, separators=(",", ":")).encode()


def job_costs(folder, job):
    try:
        ledger = signature(folder / "usage" / (job + ".jsonl"))
        log = signature(folder / "logs" / (job + ".json"))
        if not ledger and not log:
            return None, None
        return _project(folder, job, ledger, log)
    except (OSError, TypeError, ValueError, AttributeError):
        return dict(amount=None, roles={}, legacy=False, requests=0, receipts=0, invalid=1), None


def cost_note(rows):
    costs = [r["cost"] for r in rows if r.get("cost")]
    if not costs:
        return []
    lines = ["## 已确认额度", "", "| 角色 | 回执数 | 额度消耗 |", "| --- | ---: | ---: |"]
    for role, label in [*ROLES.items(), (None, "合计")]:
        bills = [c if role is None else c["roles"].get(role, {}) for c in costs]
        count = sum(b.get("receipts", 0) for b in bills)
        amount = sum(Decimal(b["amount"]) for b in bills if b.get("amount") is not None)
        price = f"${amount:.8f}" if count else "—"
        lines.append(f"| {label} | {count or '—'} | {price} |")
    missing = sum(c["requests"] - c["receipts"] for c in costs)
    bad = sum(c["invalid"] for c in costs)
    lines += ["", "只累加 Go 回执的 allowance。未记录的费用未知，不能按零计算。"]
    if any(c["legacy"] for c in costs):
        lines.append("旧日志仅保留出题回执，合计不含缺失角色的费用。")
    if missing or bad:
        lines.append(f"有 {missing} 次请求未确认，{bad} 条记录异常。")
    return lines + [""]
