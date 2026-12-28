"""Read-only OpenCode Go synthesis dashboard. No credentials or inference requests."""
import argparse
import json
import os
import re
import tempfile
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

if __package__:
    from .progress_costs import cost_note, job_costs
else:
    from progress_costs import cost_note, job_costs

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = Path(__file__).with_suffix(".html")
OUTPUT = ROOT.parent / "reports" / "opencode-go"
INTERVAL = 10
BEIJING = timezone(timedelta(hours=8))
KEY_IDS = ("2", "3", "4")
END = {"passed", "failed", "skipped_no_environment"}
BLIND = {"passed", "rejected", "budget", "error", "skipped", "quota_exhausted"}
LAUNCH = re.compile(r"^\[([0-9T:Z-]+)\] launch: (.+)$", re.MULTILINE)
CHILD = re.compile(r"child pid=(\d+) started")
CHALLENGE = re.compile(r"challenge_(\d{1,10})$")


def option(line, flag):
    m = re.search(r"(?:^|\s)--" + flag + r"(?:=|\s+)(\S+)", line)
    return m[1] if m else ""


def stamp(path):
    try:
        return int(path.stat().st_mtime)
    except FileNotFoundError:
        return None


def active(pid, folder):
    """Check executable arguments as well as PID to avoid false positives after PID reuse."""
    if not pid:
        return False
    try:
        cmd = Path("/proc", pid, "cmdline").read_bytes().decode(errors="replace").split("\0")
        if not any(Path(a).name == "synth_env.py" for a in cmd):
            return False
        out = option(" ".join(cmd), "out")
        return bool(out) and (ROOT / out).resolve() == folder.resolve()
    except OSError:
        return False


def discover(source):
    known = {}
    for log in source.glob("*.supervisor.log"):
        if log.is_symlink():
            continue
        folder = log.with_name(log.name[:-len(".supervisor.log")])
        if not folder.is_dir() or folder.is_symlink():
            continue
        data = log.read_text(encoding="utf-8", errors="replace")
        starts = list(LAUNCH.finditer(data))
        if not starts:
            continue
        match = starts[-1]
        args = match[2]
        tag = re.fullmatch(r"opencode-key(\d+)\.key", Path(option(args, "keys")).name)
        if not tag or tag[1] not in KEY_IDS or urlsplit(option(args, "base-url")).hostname != "opencode.ai":
            continue
        key = tag[1]
        launched = int(datetime.fromisoformat(match[1].replace("Z", "+00:00")).timestamp())
        if key in known and launched <= known[key]["start"]:
            continue
        tail = data[match.end():]
        pid = CHILD.search(tail)
        alive = "child_exited rc=" not in tail and active(pid[1] if pid else None, folder)
        workers = option(args, "workers")
        known[key] = dict(folder=folder, start=launched, alive=alive,
                          workers=int(workers) if workers.isdigit() else None)
    return known


def read_batch(key, folder, start, alive, workers, pages=None):
    plan = json.loads((folder / "plan.json").read_bytes())
    path = folder / "results.json"
    results = json.loads(path.read_bytes()) if path.exists() else {}
    rows = []
    for job in plan["jobs"]:
        rid, group = job["id"], job["category"]
        m = CHALLENGE.fullmatch(rid)
        if not m or not re.fullmatch(r"[a-zA-Z0-9_-]{1,24}", group):
            raise ValueError("Invalid plan")
        result = results.get(rid) or {}
        state = result.get("status")
        sampled = stamp(folder / "samples" / (rid + ".json"))
        blind = (result.get("blind") or {}).get("status")
        stage, ended, elapsed = None, None, None
        if state in END:
            if state == "skipped_no_environment":
                state = "skipped"
            ended = stamp(folder / "logs" / (rid + ".json"))
            if isinstance(result.get("elapsed_s"), (int, float)):
                elapsed = round(result["elapsed_s"])
        elif sampled is None:
            state = "pending"
        elif alive and sampled >= start:
            state = "active"
            versions = folder / "versions" / rid
            stage = "sampled"
            if (folder / rid / "metadata.json").is_file():
                stage = "frozen"
            elif versions.is_dir() and any(v.is_dir() for v in versions.glob("v[0-9]*")):
                stage = "candidate"
        else:
            state = "interrupted"
        error = result.get("error") or ""
        missing_tmp = (state == "failed" and isinstance(error, str) and
                       "No such file or directory: '/tmp/qoder-remote-worker-" in error)
        cost, detail = job_costs(folder, rid)
        if pages is not None and detail:
            pages[f"/requests/{key}/{m[1]}.json"] = ("application/json", detail)
        rows.append(dict(id=m[1], group=group.upper(), state=state, stage=stage, cost=cost,
                         issue="missing_tmp" if missing_tmp else None,
                         sampled=sampled, elapsed=elapsed, ended=ended,
                         blind=blind if blind in BLIND else None))
    return dict(key=key, start=start, workers=workers, alive=alive, rows=rows)


def snapshot(source, previous=None, pages=None):
    earlier = {b["key"]: b for b in (previous or {}).get("batches", [])}
    now = int(time.time())
    errors = []
    batches = []
    try:
        found = discover(source)
    except (OSError, ValueError):
        found = {}
    for key in KEY_IDS:
        try:
            batch = read_batch(key, **found[key], pages=pages)
            batch["asOf"] = now
        except (KeyError, ValueError, TypeError, OSError, AttributeError):
            errors.append(key)
            if key not in earlier:
                continue
            batch = earlier[key]
        batches.append(batch)
    return dict(at=now, batches=batches, errors=errors)


def atomic(path, body):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp.write(body)
    try:
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def progress_note(data):
    """A workspace preview that needs neither a forwarded port nor scripts."""
    def timestamp(t):
        return datetime.fromtimestamp(t, BEIJING).strftime("%Y-%m-%d %H:%M:%S")

    def counts(rows):
        n = Counter(row["state"] for row in rows)
        n["done"] = n["passed"] + n["failed"] + n["skipped"]
        n["blind"] = sum(row["blind"] == "passed" for row in rows)
        return n

    batches = data["batches"]
    rows = [row for b in batches for row in b["rows"]]
    n = counts(rows)
    lines = ["# 合成进度 · OpenCode Go", "",
             f"北京时间 {timestamp(data['at'])} · 每 {INTERVAL} 秒写入一次。时间未变化时请重新打开文件。", ""]
    for key in data["errors"]:
        last = next((b["asOf"] for b in batches if b["key"] == key), None)
        lines += [f"> Key {key} 暂时无法读取，" + (f"沿用 {timestamp(last)} 的数据。" if last else "未计入总数。"), ""]
    if not rows:
        return ("\n".join(lines) + "暂无可用数据。\n").encode()
    lines += [f"**已结束 {n['done']} / {len(rows)}（{n['done'] / len(rows):.2%}）**"
              f"　进行中 {n['active']}　待开始 {n['pending']}　通过 {n['passed']}　失败 {n['failed']}", "",
              "| 批次 | 状态 | 已结束 / 总数 | 进行中 | 待开始 | 通过 | 失败 | 跳过 | 中断 | 盲解通过 |",
              "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for batch in batches:
        k, items = batch["key"], batch["rows"]
        c = counts(items)
        status = ("数据延迟" if k in data["errors"] else "已完成" if c["done"] == len(items)
                  else "运行中" if batch["alive"] else "已停止")
        groups = " / ".join(sorted({r["group"] for r in items}))
        lines.append(f"| Key {k} · {groups} | {status} | {c['done']} / {len(items)} | {c['active']} |"
                     f" {c['pending']} | {c['passed']} | {c['failed']} | {c['skipped']} | {c['interrupted']} | {c['blind']} |")
    lines += ["", "已结束包含通过、失败和跳过的题目。盲解结果单独统计。", ""]
    for b in batches:
        failures = sum(r.get("issue") == "missing_tmp" for r in b["rows"])
        if failures:
            lines += [f"> Key {b['key']} 有 {failures} 题因临时目录缺失而失败。", ""]
    lines += cost_note(rows)
    return "\n".join(lines).encode()


class Publisher:
    def __init__(self, source, out):
        self.source, self.out = source, out
        self.out.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.last = None
        self.pages = {}

    def update(self):
        pages = {}
        data = snapshot(self.source, self.last, pages)
        payload = json.dumps(data, ensure_ascii=True, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c").encode()
        html = TEMPLATE.read_bytes().replace(b"/*__PROGRESS__*/null", payload, 1)
        # The embedded copy opens on its own. file:// can refresh from a sibling
        # script without disabling browser security or requiring an exposed port.
        atomic(self.out / "snapshot.js", b"window.receiveProgress(" + payload + b");\n")
        atomic(self.out / "progress.json", payload)
        atomic(self.out / "progress.md", progress_note(data))
        atomic(self.out / "index.html", html)
        pages["/"] = ("text/html", html)
        pages["/progress.json"] = ("application/json", payload)
        self.pages = pages
        self.last = data

    def publish(self, stop):
        while not stop.wait(INTERVAL):
            try:
                self.update()
            except (OSError, ValueError):
                print("Update missed, keeping the last snapshot", flush=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        host = self.headers.get("Host", "").split(":")[0].lower()
        if host not in ("127.0.0.1", "localhost"):
            self.send_error(403)
            return
        path = self.path.split("?", 1)[0]
        item = self.server.publisher.pages.get("/" if path == "/index.html" else path)
        if not item:
            self.send_error(404)
            return
        content_type, body = item
        self.send_response(200)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                         "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; img-src data:")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--once", action="store_true", help="export a single snapshot without starting the server")
    args = parser.parse_args()
    pub = Publisher(ROOT / "synth", OUTPUT)
    if args.once:
        pub.update()
        return
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.publisher = pub
        pub.update()
        stop = threading.Event()
        thread = threading.Thread(target=pub.publish, args=(stop,), daemon=True)
        thread.start()
        print("Dashboard ready at http://127.0.0.1:%s/" % server.server_port, flush=True)
        try:
            server.serve_forever()
        finally:
            stop.set()
            thread.join()


if __name__ == "__main__":
    main()
