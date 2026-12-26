"""Offline accounting for completed records_ab pairs. Never invoke a model."""
import argparse
from collections import Counter
import csv
from decimal import Decimal
import io
import json
from pathlib import Path

from scripts.synth_env import _atomic_write, _atomic_write_json

ARMS = ("direct", "opencode")
NAMES = {"direct": "Direct API", "opencode": "OpenCode CLI"}
ROLES = {"author": "出题", "trial": "试解", "review": "评审", "final": "盲解"}
GATES = {"built": "工程验收", "accepted": "评审接受", "blind_pass": "独立盲解", "qualified": "三项全过"}


def read_lines(path):
    return [json.loads(s, parse_float=Decimal) for s in path.read_text().splitlines() if s.strip()]


def tally(receipts):
    tokens = Counter()
    bill = Counter()
    for event in receipts:
        usage = event["usage"]
        meta = usage["opencode"]
        t = meta["tokens"]
        if (meta["billing_source"] != "go" or t["output"] != usage["completion_tokens"]
                or t["input"] + t["cache_read"] + t.get("cache_write_5m", 0)
                + t.get("cache_write_1h", 0) != usage["prompt_tokens"]
                or t["reasoning"] < 0):
            raise ValueError("Invalid receipt")
        # The gateway can report one more reasoning token than total output.
        # Preserve both provider values, flag inconsistencies and never reprice them.
        bill["odd_details"] += int(t["reasoning"] > t["output"])
        tokens.update(t)
        bill.update(dict(list_usd=meta["list_cost"], allowance=meta["allowance"],
                         balance_usd=usage["cost"], network_s=event["elapsed_s"]))
    return dict(requests=len(receipts), list_usd=bill["list_usd"], allowance=bill["allowance"],
                balance_usd=bill["balance_usd"], network_s=bill["network_s"],
                uncached=tokens["input"], cached=tokens["cache_read"],
                output=tokens["output"], reasoning=tokens["reasoning"], odd_details=bill["odd_details"])


def job(folder, num, arm):
    result = json.loads((folder / "result.json").read_text(), parse_float=Decimal)
    if result["id"] != "challenge_" + num:
        raise ValueError("Wrong case directory")
    turns = read_lines(folder / "turns.jsonl")
    requests = read_lines(folder / "usage.jsonl")
    sessions = {e["session"]: e for e in turns if e["event"] == "session"}
    events = [e for e in requests if e["event"] == "receipt"]
    start = Counter(e["request"] for e in requests if e["event"] == "start")
    rec = Counter(e["request"] for e in events)
    done = Counter(e["request"] for e in turns if e["event"] == "turn")
    if (any(v != 1 for v in rec.values()) or rec - start or done - rec
            or any(e["role"] != sessions[e["session"]]["role"]
            or e["role"] not in ROLES for e in events)):
        raise ValueError("Duplicate receipt or invalid conversation")
    totals = tally(events)
    roles = {k: tally([e for e in events if e["role"] == k]) for k in ROLES}
    # Cross-check the outer driver's four token counters against the independent ledger.
    counters = [result.get(k, {}) for k in ("tokens", "trial_solver_tokens", "reviewer_tokens")]
    counters.append(result.get("blind", {}).get("tokens", {}))
    delivered = [tally([e for e in events if e["role"] == k and e["request"] in done]) for k in ROLES]
    match = all(c.get("completion_tokens", 0) == r["output"]
                and c.get("prompt_tokens", 0) == r["uncached"] + r["cached"]
                for c, r in zip(counters, delivered))
    built = result["status"] == "passed"
    decision = result.get("evolution", {}).get("selected_decision")
    blind = result.get("blind", {}).get("status", "not_run")
    return dict(case=num, arm=arm, initial=turns[0]["initial_sha256"], built=built,
                adapter_error="OpenCode CLI failed" in (result.get("error") or ""),
                decision=decision, blind=blind, accepted=built and decision == "accept",
                blind_pass=built and blind == "passed",
                qualified=built and decision == "accept" and blind == "passed",
                elapsed_s=result["elapsed_s"], steps=result["steps"], repairs=result["repairs"],
                missing_receipts=sum((start - rec).values()), undelivered=sum((rec - done).values()),
                reconciled=bool(events) and start == rec and match, roles=roles, **totals)


def per(value, count):
    return value / count if count else None


def aggregate(rows, overhead=()):
    n = len(rows)
    charged = [*rows, *overhead]
    sums = {k: sum(r[k] for r in charged) for k in (
        "list_usd", "allowance", "balance_usd", "elapsed_s", "requests", "network_s",
        "cached", "uncached", "output", "reasoning", "missing_receipts", "undelivered", "odd_details")}
    gates = {}
    for k in GATES:
        passed = sum(r[k] for r in rows)
        gates[k] = dict(passed=passed, rate=per(passed, n),
                        list_per_pass=per(sums["list_usd"], passed),
                        allowance_per_pass=per(sums["allowance"], passed),
                        worker_s_per_pass=per(sums["elapsed_s"], passed))
    return dict(jobs=n, attempts=len(charged), mean_s=per(sums["elapsed_s"], n), gates=gates,
                reconciled=all(r["reconciled"] for r in charged), **sums)


def price(v):
    return "—" if v is None else f"${v:.5f}"


def duration(s):
    if s is None:
        return "—"
    m, sec = divmod(round(s), 60)
    return f"{m}m {sec:02d}s"


def markdown(plan, rows, arms, first, adjusted):
    md = ["# 三组离线数据题的配对合成结果", "",
          f"模型为 `{plan['model']}`，使用 {plan['opencode']}。"
          "两边使用相同的素材、命题要求、步数上限和验收流程，最终成品可能不同。", "",
          "合格要求工程验收通过、选中版本评审为 `accept`、最终独立盲解通过。"
          "每个通过率以该管线的三个输入为分母。单位合格成本和工时包含失败和技术补跑消耗。", ""]
    if not all(a["reconciled"] for a in arms.values()):
        md += ["**存在未对齐的请求或用量。以下金额仅为已收到的回执合计，不能认作完整成本。**", ""]
    md += ["| 管线 | 总标价 | 总额度 | 平均每组工时 | 合格 | 每道合格标价 | 每道合格额度 | 每道合格工时 |",
           "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for arm, a in arms.items():
        q = a["gates"]["qualified"]
        md.append(f"| {NAMES[arm]} | {price(a['list_usd'])} | {price(a['allowance'])} | "
                  f"{duration(a['mean_s'])} | {q['passed']}/{a['jobs']} | {price(q['list_per_pass'])} | "
                  f"{price(q['allowance_per_pass'])} | {duration(q['worker_s_per_pass'])} |")
    if first != arms:
        md += ["", "### 技术补跑对结果的影响", "",
               "OpenCode 有任务在适配器处中断。修正后只对技术中断的输入重试，"
               "先前的时间和全部回执保留在上表。补跑的模型执行环境与首轮并发条件可能不同。"
               "下表单列原始六次尝试。", "",
               "| 首轮管线 | 工程通过 | 合格 | 总标价 | 平均耗时 | 每道合格标价 |",
               "|---|---:|---:|---:|---:|---:|"]
        for arm, a in first.items():
            q = a["gates"]["qualified"]
            md.append(f"| {NAMES[arm]} | {a['gates']['built']['passed']}/{a['jobs']} | "
                      f"{q['passed']}/{a['jobs']} | {price(a['list_usd'])} | "
                      f"{duration(a['mean_s'])} | {price(q['list_per_pass'])} |")
        md += ["", "### 去掉技术故障开销", "",
               "每组选取最后一次运行，保留正常的修复、试解和盲解失败。这样可以单独看适配器故障的影响。", "",
               "| 管线 | 总标价 | 平均耗时 | 合格率 | 每道合格标价 | 每道合格额度 | 每道合格工时 |",
               "|---|---:|---:|---:|---:|---:|---:|"]
        for arm, a in adjusted.items():
            q = a["gates"]["qualified"]
            md.append(f"| {NAMES[arm]} | {price(a['list_usd'])} | {duration(a['mean_s'])} | "
                      f"{q['rate']:.1%} | {price(q['list_per_pass'])} | "
                      f"{price(q['allowance_per_pass'])} | {duration(q['worker_s_per_pass'])} |")
        if any(r["folder"].startswith("context-fix/") for r in rows):
            md += ["", "Unicode 首轮评审中断，修正空回复处理后补跑。随后 Unicode 补跑和 Chinook 首轮"
                   "均在长对话中断。单轮适配器会拒绝 CLI 自动发起的额外请求，本地回放能复现空回复重试"
                   "和长对话压缩请求。原 CLI 临时目录已清理，无法证明每次中断的确切触发条件。"
                   "第二次修正按模型容量配置上下文后，仅对这两个输入单独重测。两次重测并发为 2，"
                   "各自重新应用单任务预算。TOML 的盲解失败保留原结果。"]
    md += ["", "## 逐次结果", "",
           "| 命题要求 | 管线 | 标价 | 额度 | 耗时 | 工程 | 评审 | 盲解 | 请求数 | 修复 |",
           "|---|---|---:|---:|---:|---|---|---|---:|---:|"]
    for r in rows:
        n, arm = r["case"], r["arm"]
        title = plan["cases"][n]["seed"][0]["fields"]["title"]
        where = r["folder"]
        status = "适配器中断" if r["adapter_error"] else ("通过" if r["built"] else "未通过")
        label = NAMES[arm] + (" 长上下文重测" if where.startswith("context-fix/")
                             else " 补跑" if r["retry"] else "")
        md.append(f"| {title} | [{label}]({where}/result.json) | {price(r['list_usd'])} | "
                  f"{price(r['allowance'])} | {duration(r['elapsed_s'])} | {status} | "
                  f"{r['decision'] or '—'} | {r['blind']} | [{r['requests']}]({where}/usage.jsonl) | {r['repairs']} |")
    md += ["", "## 各阶段通过率与成本", "",
           "| 口径 | Direct 通过率 | OpenCode 通过率 | Direct 每道标价 | OpenCode 每道标价 |",
           "|---|---:|---:|---:|---:|"]
    for key, label in GATES.items():
        d, h = [arms[k]["gates"][key] for k in ARMS]
        md.append(f"| {label} | {d['rate']:.1%} | {h['rate']:.1%} | "
                  f"{price(d['list_per_pass'])} | {price(h['list_per_pass'])} |")
    md += ["", "## 按角色核账", "",
           "| 管线 | 角色 | 请求数 | 未缓存输入 | 缓存读取 | 输出（含推理） | 其中推理 | 标价 |",
           "|---|---|---:|---:|---:|---:|---:|---:|"]
    for arm in ARMS:
        for key, label in ROLES.items():
            t = Counter()
            for r in rows:
                if r["arm"] == arm:
                    t.update(r["roles"][key])
            md.append(f"| {NAMES[arm]} | {label} | {t['requests']} | {t['uncached']:,} | {t['cached']:,} | "
                      f"{t['output']:,} | {t['reasoning']:,} | {price(t['list_usd'])} |")
    md += ["", "## 读表说明", "",
           f"- 共 {sum(a['requests'] for a in arms.values())} 条计费回执。"
           f"缺少回执的请求有 {sum(a['missing_receipts'] for a in arms.values())} 条。"
           f"收到回执但未交给外层驱动的回复有 {sum(a['undelivered'] for a in arms.values())} 条，已计费。"
           f"推理计数高于输出的回执有 {sum(a['odd_details'] for a in arms.values())} 条，分类计数按原值记录，不另加费用。",
           "- 标价和额度分别逐条累加 Go 返回的 `list_cost` 和 `allowance`，两者不能相加。"
           f"回执中的余额扣款合计为 {price(sum(a['balance_usd'] for a in arms.values()))}。",
           "- 计时从每个任务启动到最终盲解结束或任务失败。工时为各任务耗时之和，包含 CLI 启动和沙箱时间。"
           "两边并行执行，合计工时会超过墙钟时间。",
           "- OpenCode 按角色隔离会话，每次反馈续用该会话。保留 CLI 自带系统提示与历史管理。"
           "模型通信经过相同的 Go 客户端，CLI 本地接收流格式的转发结果。"
           "两边工具操作都通过原有沙箱，未开放宿主机工具。",
           f"- 每次请求前核对已用标价，达到 ${plan['stop_after_list_usd']} 后停止发新请求。"
           "计费以实际回执为准。无通过时单位成本显示为破折号。",
           "- 样本仅覆盖三种数据整理任务。无法据此判断其他类别的长期表现。", ""]
    return "\n".join(md)


def report(root):
    plan = json.loads((root / "plan.json").read_text())
    if list(plan["cases"]) != ["950001", "950002", "950003"] or tuple(plan["arms"]) != ARMS:
        raise ValueError("Unexpected plan")
    rows, effective, overhead = [], [], []
    for num in plan["cases"]:
        pair = [job(root / num / a, num, a) for a in ARMS]
        samples = [(root / num / a / "samples" / ("challenge_" + num + ".json")).read_bytes() for a in ARMS]
        if pair[0]["initial"] != pair[1]["initial"] or samples[0] != samples[1]:
            raise ValueError("Inputs differ for " + num)
        for r in pair:
            folder = Path(num) / r["arm"]
            rows.append(dict(r, folder=str(folder), retry=False))
            for prefix in ("adapter-retry", "context-fix"):
                extra = Path(prefix) / folder
                if not (root / extra).exists():
                    continue
                retry = job(root / extra, num, r["arm"])
                if (not r["adapter_error"] or r["initial"] != retry["initial"]
                        or (root / extra / "samples" / ("challenge_" + num + ".json")).read_bytes() != samples[0]):
                    raise ValueError("Unpaired technical retry")
                rows.append(dict(retry, folder=str(extra), retry=True))
                overhead.append(r)
                r = retry
            effective.append(r)
    first = {a: aggregate([r for r in rows if r["arm"] == a and not r["retry"]]) for a in ARMS}
    adjusted = {a: aggregate([r for r in effective if r["arm"] == a]) for a in ARMS}
    arms = {a: aggregate([r for r in effective if r["arm"] == a],
                         [r for r in overhead if r["arm"] == a]) for a in ARMS}
    buf = io.StringIO()
    writer = csv.DictWriter(buf, [k for k in rows[0] if k not in ("roles", "initial")], extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    _atomic_write(root / "pairs.csv", buf.getvalue().encode("utf-8-sig"))
    _atomic_write_json(root / "comparison.json", json.loads(json.dumps(
        dict(arms=arms, first_attempts=first, excluding_adapter_failures=adjusted, jobs=rows), default=str)))
    _atomic_write(root / "comparison.md", markdown(plan, rows, arms, first, adjusted).encode())
    return arms


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    print(report(parser.parse_args().root))
