"""Compare the base commit and current code on a loopback fixture or the live Aside daemon."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
BASE = "334c2d66a4fbf4f25aa8f8c3f1d3ef1fd9dd306c"
SESSION_COUNT = 1926
ENTRY_COUNT = 3000
SKILL_COUNT = 222
SESSION_ID = "BENCH_SESSION_0000"


def load_base(ref: str, name: str) -> ModuleType:
    source = subprocess.check_output(["git", "show", f"{ref}:{name}.py"], cwd=ROOT)
    module = ModuleType(f"baseline_{name}")
    exec(compile(source, f"{ref}:{name}.py", "exec"), module.__dict__)
    return module


def fixture_entries() -> list[dict]:
    return [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "timestamp": 1_767_225_600_000 + i,
            "content": [{"type": "text", "text": f"{i}. A typical prose paragraph. " * 16}],
        }
        for i in range(ENTRY_COUNT)
    ]


@contextmanager
def loopback(root: Path):
    previews = []
    sessions_root = root / "sessions"
    sessions_root.mkdir()
    for i in range(SESSION_COUNT):
        session_id = f"BENCH_SESSION_{i:04d}"
        previews.append({"id": session_id, "title": f"Conversation {i}", "status": "idle",
                         "updatedAt": "2026-01-01T00:00:00Z", "pinned": i % 500 == 0})
        (sessions_root / f"20260101_{session_id}").mkdir()
    for i in range(SKILL_COUNT):
        directory = ("user", "builtin", "builtin/site-specific")[i % 3]
        skill = root / "skills" / directory / f"skill-{i:03d}" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(
            f"---\nname: skill-{i:03d}\ndescription: Fixture skill {i}\n---\n" + "Sample body.\n" * 800,
            encoding="utf-8",
        )

    def encode(data):
        return json.dumps({"result": {"data": data}}).encode()

    messages = encode(fixture_entries())
    paths = {
        "/trpc/sessions.messages": messages,
        "/trpc/settings.getAll": encode({"mcp": {}, "permission": {}, "memory": {}}),
        "/trpc/models.listSettingsInventory": encode({}),
        "/trpc/accounts.get": encode({"name": "Fixture"}),
        "/trpc/contextAwareness.historyStatus": encode(None),
    }

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True

        def do_GET(self):
            route = urlsplit(self.path)
            status = 200
            if route.path == "/trpc/sessions.listPreviewItems":
                query = json.loads(parse_qs(route.query)["input"][0])
                start = query["cursor"]
                body = encode(previews[start:start + query["limit"]])
            elif route.path == "/trpc/projects.listSkillsForSettings":
                status = 404
                body = b'{"error":{"message":"No procedure found on path projects.listSkillsForSettings"}}'
            else:
                body = paths.get(route.path, b'{"result":{"data":[]}}')
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    class Server(ThreadingHTTPServer):
        request_queue_size = 64

    with Server(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def percentiles(samples: list[float]) -> tuple[float, float]:
    ordered = sorted(samples)
    return statistics.median(ordered), ordered[math.ceil(0.95 * len(ordered)) - 1]


async def measure(operation, count, before=None):
    timings = []
    for _ in range(count):
        if before is not None:
            before()
        start = time.perf_counter_ns()
        await operation()
        timings.append((time.perf_counter_ns() - start) / 1e6)
    return percentiles(timings)


def row(name, baseline, current):
    print(f"{name:<34} {baseline[0]:>10.4f} {baseline[1]:>10.4f} "
          f"{current[0]:>10.4f} {current[1]:>10.4f} "
          f"{baseline[0] / current[0]:>9.2f}x {baseline[1] / current[1]:>9.2f}x")


def count_calls(client):
    counts = Counter()
    original = client.call

    async def call(procedure, value, *, mutation=False):
        counts[procedure] += 1
        return await original(procedure, value, mutation=mutation)

    client.call = call
    return counts


async def compare(args, pooled, legacy, fixture_url):
    import daemon
    import native_workspace
    import sessions

    old_sessions = load_base(args.base, "sessions")
    old_workspace = load_base(args.base, "native_workspace")
    old_sessions.daemon = old_workspace.daemon = legacy
    before_calls, after_calls = count_calls(legacy), count_calls(pooled)
    reset = daemon.invalidate_reads
    n = args.samples

    before_page = await old_sessions.list_sessions(None)
    after_page = await sessions.list_sessions(None)
    if not args.live and before_page != after_page:
        raise RuntimeError("The session listing differs from the baseline on the fixed fixture.")
    if not before_page["items"]:
        raise RuntimeError("The daemon has no sessions to benchmark.")
    sid = args.session_id or before_page["items"][0]["id"]
    old_skills = old_workspace._list_skills_from_disk()
    new_skills = native_workspace._list_skills_from_disk()
    entries = await old_sessions._daemon_transcript(sid)
    if not entries:
        raise RuntimeError("No transcript entries. Pass --session-id for an idle session with messages.")
    if not args.live and (len(old_skills) != SKILL_COUNT or old_skills != new_skills
                          or len(entries) != ENTRY_COUNT or before_page["total"] != SESSION_COUNT):
        raise RuntimeError("Fixture counts or skill results differ from the benchmark inputs.")
    if not args.live and (await old_sessions.load_messages(sid) != await sessions.load_messages(sid)
                          or await old_workspace.workspace() != await native_workspace.workspace()):
        raise RuntimeError("The transcript or workspace differs from the baseline on the fixed fixture.")
    print(f"{'Live daemon' if args.live else 'Loopback fixture'} | base={args.base} | samples={n}")
    print(f"Sessions={before_page['total']} transcript entries={len(entries)} disk skills={len(old_skills)}")
    print(f"{'Operation':<34} {'Base p50':>10} {'Base p95':>10} "
          f"{'New p50':>10} {'New p95':>10} {'p50 ratio':>10} {'p95 ratio':>10}")
    print("All latency columns are ms. Cold clears read caches and retains open connections/OS caches.")

    async def compare_read(name, before, after, *, burst=False, clear=reset):
        baseline = await measure(before, n)
        cold = await measure(after, n, clear)
        warm = await measure(after, n)
        row(f"{name} cold", baseline, cold)
        row(f"{name} warm", baseline, warm)
        if burst:
            async def fan_out(operation):
                return await asyncio.gather(*(operation() for _ in range(10)))

            before_calls.clear()
            old = await measure(lambda: fan_out(before), n)
            after_calls.clear()
            new = await measure(lambda: fan_out(after), n, clear)
            row(f"{name} burst x10 cold", old, new)
            print(f"  Daemon calls per burst: {sum(before_calls.values()) / n:g} -> "
                  f"{sum(after_calls.values()) / n:g}")

    await compare_read("Session list", lambda: old_sessions.list_sessions(None),
                       lambda: sessions.list_sessions(None), burst=True)
    for tail in (None, 50):
        await compare_read("Transcript" if tail is None else "Transcript tail=50",
                           lambda: old_sessions.load_messages(sid, tail=tail),
                           lambda: sessions.load_messages(sid, tail=tail))

    async def sync(operation, *values):
        return operation(*values)

    row("Normalize entries direct",
        await measure(lambda: sync(old_sessions._normalize_entries, entries), n),
        await measure(lambda: sync(sessions._normalize_entries, entries), n))
    async def parse_skills():
        return native_workspace._list_skills_from_disk()

    baseline = await measure(lambda: sync(old_workspace._list_skills_from_disk), n)
    cold = await measure(parse_skills, n, native_workspace._clear_disk_skills)
    row("Disk skills cold", baseline, cold)
    row("Disk skills warm", baseline, await measure(parse_skills, n))
    def clear_workspace():
        reset()
        native_workspace._clear_disk_skills()

    await compare_read("Workspace", old_workspace.workspace, native_workspace.workspace,
                       burst=True, clear=clear_workspace)

    import config
    from unittest.mock import patch

    with patch.object(config, "DAEMON_URL", fixture_url):
        loop_old = type(legacy)()
        loop_new = type(pooled)()
        for client in (loop_old, loop_new):
            client._token, client._expires = "benchmark", float("inf")
        try:
            await loop_new.request("/ping", {})
            row("HTTP loopback client",
                await measure(lambda: loop_old.request("/ping", {}), n),
                await measure(lambda: loop_new.request("/ping", {}), n))
        finally:
            await loop_new.aclose()


async def run(args, fixture_url):
    import config
    from daemon import daemon

    legacy = load_base(args.base, "daemon").daemon
    if not args.live:
        config.DAEMON_URL = fixture_url
        for client in (daemon, legacy):
            client._token, client._expires = "benchmark", float("inf")
    try:
        await compare(args, daemon, legacy, fixture_url)
    finally:
        await daemon.aclose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=BASE, help="Git ref containing the unoptimized implementation")
    parser.add_argument("--samples", type=int, default=15)
    parser.add_argument("--live", action="store_true", help="Use the local signed-in daemon for read benchmarks")
    parser.add_argument("--session-id", help="Live session to sample, defaults to the first listed session")
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")

    sys.path.insert(0, str(ROOT))
    logging.getLogger("httpx").setLevel(logging.WARNING)
    with tempfile.TemporaryDirectory(prefix="aside-relay-bench-") as directory:
        root = Path(directory)
        os.environ["ASIDE_RELAY_TOKEN"] = "unused-benchmark-relay-token"
        if not args.live:
            os.environ["HOME"] = str(root)
            os.environ["ASIDE_USER_DIR"] = str(root)
        with loopback(root) as fixture_url:
            asyncio.run(run(args, fixture_url))


if __name__ == "__main__":
    main()
