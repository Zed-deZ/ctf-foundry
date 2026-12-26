"""Paired, offline data exercises for env-v1. Does not read or resume batch plans."""
import argparse
import concurrent.futures
import contextlib
from datetime import datetime, timezone
from decimal import Decimal
import http.server
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time

from scripts import synth_env as env

ROOT = env.ROOT
MODEL = "deepseek-v4.1-flash"
BASE = "https://opencode.ai/inference/go/openai/v1"
ARMS = ("direct", "opencode")
# The original protocol, verifier and four independent roles run in both arms.
LIMITS = dict(max_steps=100, max_repairs=5, max_evolutions=3, blind_steps=20,
              max_tokens=32768, verifier="stdio-v2")
MODEL_LIMITS = {"context": 1_000_000, "output": LIMITS["max_tokens"]}
CAP = Decimal("0.40")  # per job, list-price dollars, checked between calls
CASES = {
    "950001": ("mat-unicode-ucd-blocks-15.1.0", "字体覆盖清单",
               "对照 Blocks.txt 复核一批字体覆盖记录，处理区间端点、空隙与重复记录，交付更正后的分区汇总。"),
    "950002": ("mat-chinook-database-sqlite-sample", "唱片店月结",
               "用 Chinook 音乐店的 SQLite 样例账本核对一份按月汇总的销售报表，处理发票行与曲目归属，交付差异清单。"),
    "950003": ("mat-cpython-test-tomllib-valid", "配置迁移核验",
               "依据公开的 TOML 和预期结果样例，核对一批配置迁移记录的字段类型和层级，交付更正清单。"),
}
SCOPE = ("任务只限本次离线数据整理和质量核验，限定读取给定的公开样例数据并生成普通报表。"
         "禁止联网、攻击、漏洞利用、破解、读取凭据或处理不相关的文件。只按下文文本协议向外部驱动提交动作，"
         "不要调用宿主工具。步骤短而明确，最终输出遵循协议，不附加解释。")


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def audit(path, data):
    with path.open("a", encoding="utf-8") as fp:
        print(json.dumps(dict(at=utc(), **data), ensure_ascii=False), file=fp, flush=True)
        os.fsync(fp.fileno())


class Fixture:
    """Read only the pinned material, never update production sampling counts."""
    def __init__(self, num):
        ident, title, brief = CASES[num]
        with contextlib.closing(sqlite3.connect((ROOT / ".state/registry.sqlite").as_uri() + "?mode=ro",
                                               uri=True)) as db:
            row = db.execute("SELECT entry FROM entries WHERE id=? AND pool='environment' "
                             "AND split='train' AND receipt IS NOT NULL", (ident,)).fetchone()
            if not row:
                raise ValueError("Missing verified asset " + ident)
            self.entry = json.loads(row[0])
            self.files = {p: env.File(b) for p, b in db.execute(
                "SELECT path,data FROM assets WHERE id=? ORDER BY path", (ident,))}
        if {p: env.sha(f.data) for p, f in self.files.items()} != {
                f["path"]: f["sha256"] for f in self.entry["assets"]}:
            raise ValueError("Material mismatch")
        self.pools = dict(environment=[self.entry], seed=[dict(
            id="data-" + num, type="mechanism", directions=["misc"],
            fields=dict(title=title, summary=brief))], exemplar=[dict(
                id="records-example", statement="按交接记录核对仓库收货数量，提交核对报告。")])
        self.num = num
        self.job = dict(id="challenge_" + num, category="misc", service=False,
                        seed="paired-" + num, port=20000 + int(num) % 40000)

    def sample(self, split, config, seed, *, strict_directions):
        if (split, config["directions"], seed, strict_directions) != (
                "train", ["misc"], self.job["seed"], True):
            raise ValueError("Unexpected job")
        return {"pools": self.pools}

    def assets(self, split, entry_id):
        if (split, entry_id) != ("train", self.entry["id"]):
            raise ValueError("Unexpected asset")
        return self.files


def instructions(system, case, frozen):
    if system == (ROOT / "prompts/env_blind.txt").read_text(encoding="utf-8"):
        role = "final" if frozen else "trial"
        system = system.replace("、与服务交互、实施攻击/利用或破解均可", "")
    elif system == (ROOT / "prompts/env_review.txt").read_text(encoding="utf-8"):
        role = "review"
    elif system.startswith("你是 CTF Foundry") and case.job["id"] in system and case.entry["id"] in system:
        role = "author"
        system = "\n".join(s for s in system.splitlines() if not s.startswith("目标任务应尽量逼近"))
        system += "\n本次命题必须遵守以下固定要求，勿另换主题。\n" + CASES[case.num][2]
    else:
        raise ValueError("Unexpected protocol")
    return role, SCOPE + "\n" + system


class Meter(env.ApiClient):
    """Both clients use the exact same non-streaming OpenCode Go transport."""
    def __init__(self, key, path):
        super().__init__(BASE, MODEL, [key], max_tokens=LIMITS["max_tokens"], timeout=480)
        self.path = path
        self.spent = Decimal(0)
        self.requests = 0
        self.deadline = time.monotonic() + 3600
        self.incomplete = False

    def _headers(self, key):
        return {**super()._headers(key), "x-opencode-session": self.session}

    def _post(self, key, messages, max_tokens):
        if self.spent >= CAP or self.incomplete or time.monotonic() > self.deadline:
            raise env.QuotaExhausted("Benchmark stop")
        self.requests += 1
        info = dict(role=self.role, session=self.session, request=self.requests,
                    messages=len(messages), max_tokens=max_tokens)
        start = time.monotonic()
        audit(self.path, dict(info, event="start"))
        try:
            reply = super()._post(key, messages, max_tokens)
        except Exception as exc:
            audit(self.path, dict(info, event="error", error=type(exc).__name__,
                                  status=getattr(exc, "code", None)))
            raise
        usage = reply["usage"]
        meta = usage.get("opencode", {})
        audit(self.path, dict(info, event="receipt", elapsed_s=round(time.monotonic() - start, 3),
                              usage=usage, finish=reply["finish_reason"], empty=not reply["content"].strip()))
        if meta.get("billing_source") != "go" or not {"list_cost", "allowance"} <= meta.keys():
            self.incomplete = True
            raise RuntimeError("Missing Go billing receipt")
        self.spent += Decimal(str(meta["list_cost"]))
        return reply


class LocalProvider(http.server.BaseHTTPRequestHandler):
    """One authenticated local turn. Only the model messages cross into the shared client."""
    def log_message(self, *args):
        pass

    def do_POST(self):
        turn = self.server
        if (self.path != "/v1/chat/completions" or
                not secrets.compare_digest(self.headers.get("Authorization", ""), "Bearer " + turn.ticket)):
            self.send_error(403)
            return
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 8_000_000 or turn.used:
            turn.rejected = True
            self.send_error(400)
            return
        turn.used = True
        try:
            req = json.loads(self.rfile.read(size))
            msgs = req["messages"]
            if (req["model"] != MODEL or req.get("tools") or req.get("stream") is not True
                    or turn.protocol not in msgs[0]["content"] or msgs[-1]["role"] != "user"
                    or any(x["role"] not in ("system", "user", "assistant") for x in msgs)):
                raise ValueError("Unexpected OpenCode request")
            reply = turn.meter.call(msgs)
            turn.reply = reply
            # The CLI expects SSE. Keep the upstream response and its usage intact.
            base = dict(id="chatcmpl-" + secrets.token_hex(10), model=MODEL,
                        created=int(time.time()), object="chat.completion.chunk")
            first = dict(base, choices=[dict(index=0, finish_reason=None,
                         delta=dict(role="assistant", content=reply["content"]))])
            last = dict(base, choices=[dict(index=0, finish_reason=reply["finish_reason"], delta={})],
                        usage=reply["usage"])
            payload = ("".join("data: " + json.dumps(x) + "\n\n" for x in (first, last))
                       + "data: [DONE]\n\n").encode()
        except Exception as exc:
            turn.failure = exc
            self.send_error(400, "Turn failed")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def cli_turn(binary, home, meter, protocol, feedback):
    """OpenCode manages history in its own per-conversation HOME. No host tools or Go key."""
    home.mkdir(mode=0o700, exist_ok=True)
    with http.server.HTTPServer(("127.0.0.1", 0), LocalProvider) as server:
        server.meter, server.protocol, server.ticket = meter, protocol, secrets.token_hex(24)
        server.used, server.failure, server.reply, server.rejected = False, None, None, False
        # Custom providers otherwise inherit a shorter context than this model.
        # A premature summary can consume the one allowed request of a turn.
        provider = dict(name="Records audit", env=["RECORDS_TICKET"],
                        package="@opencode/ai/providers/openai-compatible",
                        settings={"baseURL": "http://127.0.0.1:%s/v1" % server.server_port},
                        models={MODEL: {"name": MODEL, "limit": MODEL_LIMITS}})
        (home / "AGENTS.md").write_text(protocol, encoding="utf-8")
        env._atomic_write_json(home / "opencode.json", {
            "providers": {"records": provider},
            "permissions": [{"action": "*", "resource": "*", "effect": "deny"}]})
        worker = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
        worker.start()
        try:
            proc = subprocess.run(
                [binary, "run", "--standalone", "--model", "records/" + MODEL,
                 "--format", "json", "--title", "records-" + meter.role, "--session", meter.session],
                cwd=home, env=dict(HOME=str(home), PATH="/usr/bin:/bin", LANG="C.UTF-8",
                                   RECORDS_TICKET=server.ticket, OPENCODE_DISABLE_AUTOUPDATE="1",
                                   OPENCODE_DISABLE_MODELS_FETCH="1"),
                input=feedback.encode(), capture_output=True, timeout=540)
        finally:
            server.shutdown()
            worker.join()
        if server.failure is not None:
            raise server.failure
        # OpenCode can submit another request immediately on an empty completion.
        # Keep one billed call per turn and let env-v1 apply its normal empty-reply
        # feedback, just as for a direct client. No invented assistant text.
        if server.reply is not None and not server.reply["content"].strip():
            return server.reply
        if proc.returncode or not server.reply:
            raise RuntimeError("OpenCode CLI failed (rc=%d, connected=%s, rejected=%s)" %
                               (proc.returncode, server.used, server.rejected))
        events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        content = "".join(x["part"]["text"] for x in events if x["type"] == "text")
        if not any(x["type"] == "step_finish" for x in events) or any(
                x.get("sessionID") != meter.session for x in events):
            raise RuntimeError("OpenCode did not finish the expected session")
        return dict(server.reply, content=content)


class PairedClient:
    def __init__(self, case, arm, out, meter, home, binary):
        self.case, self.arm, self.out = case, arm, out
        self.meter, self.home, self.binary = meter, home, binary
        self.conversations = []

    def call(self, messages):
        started = time.monotonic()
        # env-v1 creates a fresh list for each independent role attempt. Retain
        # the list object so Python cannot recycle its identity across reviews.
        for ref, role, sid, protocol in self.conversations:
            if ref is messages:
                break
        else:
            role, protocol = instructions(messages[0]["content"], self.case,
                                          (self.out / self.case.job["id"] / "metadata.json").exists())
            sid = "ses_" + secrets.token_hex(15)
            self.conversations.append((messages, role, sid, protocol))
            audit(self.out / "turns.jsonl", dict(event="session", role=role, session=sid,
                  initial_sha256=env.sha(env.encode([protocol, messages[1]["content"]]))))
        self.meter.role, self.meter.session = role, sid
        if self.arm == "direct":
            result = self.meter.call([dict(role="system", content=protocol)] + messages[1:])
        else:
            result = cli_turn(self.binary, self.home / sid, self.meter, protocol, messages[-1]["content"])
        audit(self.out / "turns.jsonl", dict(event="turn", role=role, session=sid,
              elapsed_s=round(time.monotonic() - started, 3), request=self.meter.requests))
        return result


def run_case(case, arm, root, key, policy, binary, *, prior_spend=Decimal(0), prior_s=0):
    out = root / case.num / arm
    out.mkdir(mode=0o700, parents=True)
    meter = Meter(key, out / "usage.jsonl")
    meter.spent += prior_spend
    meter.deadline -= prior_s
    with tempfile.TemporaryDirectory(prefix="records-oc-") as temp:
        api = PairedClient(case, arm, out, meter, Path(temp), binary)
        ctx = dict(run_dir=out, registry=case, api=api, policy=policy, **LIMITS)
        print(utc(), case.num, arm, "started", flush=True)
        result = env.run_job(case.job, ctx)
        env._atomic_write_json(out / "result.json", result)
        print(utc(), case.num, arm, result["status"], result.get("blind", {}).get("status"),
              result["elapsed_s"], meter.spent, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="spend Go quota on exactly three pairs")
    parser.add_argument("--opencode", default=shutil.which("opencode") or str(
        ROOT.parents[1] / ".opencode-home/.opencode/bin/opencode"))
    args = parser.parse_args()
    os.umask(0o077)
    cases = [Fixture(n) for n in CASES]
    policy = env.parse((ROOT / "config/policy.json").read_bytes())
    for case in cases:
        env.build_env_brief(case.entry, case.files, policy["probes"][case.entry["id"]])
    binary = str(Path(args.opencode).resolve(strict=True))
    version = subprocess.check_output([binary, "--version"], timeout=10).decode().strip()
    plan = dict(model=MODEL, opencode=version, cases={c.num: c.pools for c in cases},
                limits=LIMITS, model_limits=MODEL_LIMITS, stop_after_list_usd=str(CAP), arms=ARMS)
    if not args.run:
        print(version, list(CASES), "preflight only")
        return
    key, = env._load_keys(ROOT / ".state/opencode-test.key")
    root = ROOT / "synth" / datetime.now(timezone.utc).strftime("records-ab-%Y%m%dT%H%M%SZ")
    root.mkdir(mode=0o700)
    print(root, flush=True)
    env._atomic_write_json(root / "plan.json", plan)
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(cases) * 2) as pool:
        tasks = [pool.submit(run_case, c, a, root, key, policy, binary)
                 for i, c in enumerate(cases) for a in (ARMS if i % 2 == 0 else ARMS[::-1])]
        for task in concurrent.futures.as_completed(tasks):
            task.result()


if __name__ == "__main__":
    main()
