#!/usr/bin/env python3
"""Exhaust finite production domains. Run from any directory with the backend interpreter."""

import asyncio
from collections import deque
from itertools import permutations, product
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tests.backend import support
from tests.formal.model_checker import check_exhaustive_domain as domain, check_state_machine, seeded_defect
from tests.backend.test_turn_alerts import item, NOW
from fastapi import HTTPException
import apns
import daemon
import devices
import followups
import native_files
import ota
import run_alerts
import runner
import server
import sessions
import turn_alerts
import uploads

SID = support.SESSION_ID
BOOL = (False, True)


def claim_result(store, code):
    try:
        store.claim(code, "Phone")
    except (devices.InvalidCode, devices.PairingLimit) as error:
        return type(error).__name__
    return "claimed"


def lockout(root):
    """Quotient by failure timestamps, deadline and current clock, with no pending code."""
    times = (0, 599, 600, 1199, 1200)

    def actions(state):
        now, failures, deadline, ok = state
        if not ok:
            return
        if now != times[-1]:
            yield "advance", (times[times.index(now) + 1], failures, deadline, True)
        store = devices.DeviceStore(root / "registry")
        store._failures = deque(failures)
        store._locked_until = deadline
        with patch.object(devices, "monotonic", lambda: now):
            pending = tuple(t for t in failures if t > now - 600) + (now,)
            if now < deadline:
                expected = ("PairingLimit", failures, deadline)
            elif len(pending) == 5:
                expected = ("PairingLimit", (), now + 600)
            else:
                expected = ("InvalidCode", pending, deadline)
            result = claim_result(store, "")
            post = tuple(store._failures), store._locked_until
            yield "fail", (now, *post, (result, *post) == expected)
            store._failures = deque(failures)
            store._locked_until = deadline
            store.start()
            yield (
                "primary-start",
                (
                    now,
                    tuple(store._failures),
                    store._locked_until,
                    not store._failures and store._locked_until == 0,
                ),
            )

    return check_state_machine("03", [(0, (), 0, True)], actions, lambda s: s[-1])


def revocation(root):
    """Project a single issued identity onto its durable presence and last auth decision."""

    def actions(state):
        alive, valid = state
        if not valid:
            return
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            store = devices.DeviceStore(Path(tmp) / "registry")
            credential = store.claim(store.start()["code"], "fixture")
            token, device = credential["deviceToken"], credential["deviceId"]
            key = devices.token_digest(token)
            if not alive:
                store.revoke(device)
            with patch.object(server, "device_store", store):
                yield "validate", (alive, asyncio.run(server._is_valid_token(token)) == alive)
                yield "revalidate", (alive, server._current_token(token) == alive)
                yield "reload", (alive, (devices.DeviceStore(store.path).device_id(key) is not None) == alive)
                store.revoke(device)
                yield "revoke", (False, store.device_id(key) is None)

    return check_state_machine("01", [(True, True)], actions, lambda s: s[1])


def codes(root, case):
    count, age = case
    with (
        tempfile.TemporaryDirectory(dir=root) as tmp,
        patch.object(devices, "monotonic", return_value=0) as clock,
    ):
        store = devices.DeviceStore(Path(tmp) / "codes")
        issued = []
        for _ in range(count):
            try:
                issued.append(store.start()["code"])
            except devices.PairingLimit:
                break
        clock.return_value = age
        outcomes = [(claim_result(store, code), claim_result(store, code)) for code in issued]
        return len(issued) == min(count, 3) and all(
            (first == "claimed") == (age < 600) and second != "claimed" for first, second in outcomes
        )


def fixture(name):
    """Reuse an existing controlled I/O schedule; propagate fixture errors as harness errors."""
    import unittest

    test = unittest.defaultTestLoader.loadTestsFromName("tests.backend." + name)
    result = unittest.TestResult()
    test.run(result)
    if result.errors:
        raise RuntimeError(result.errors[0][1])
    if result.skipped or result.testsRun != 1:
        raise RuntimeError(f"unexecuted fixture {name}")
    return result.wasSuccessful()


def bounded_schedules(key, *names):
    return domain(key, names, fixture)


async def cross_watcher(case):
    order, failed = case
    alerts = run_alerts.RunAlerts(Mock(active=True))
    alerts._deliver_apns = AsyncMock(return_value="accepted")
    record = runner.Run(
        SID,
        "q",
        Mock(),
        -1,
        "unused",
        started_at=NOW,
        finished_at=NOW + 10,
        exit_code=int(failed),
        stream_complete=True,
        stream_snapshot={"done": True, "text": "finished"},
    )
    hub = server.Hub()
    hub.run_alerts = alerts
    row = item(SID, status="errored" if failed else "idle")
    watcher = turn_alerts.TurnWatcher(
        alerts, AsyncMock(return_value=[row]), server._relay_owns_turn, clock=lambda: NOW
    )
    watcher.observe([])
    with (
        patch.dict(runner._runs, {SID: record}, clear=True),
        patch.object(runner, "_orphans", []),
        patch.object(server.config, "JSONL_POLL_SEC", 0),
        patch.object(server, "push_ntfy", new=AsyncMock()),
        patch.object(server.config, "WEB_PUSH", False),
        patch.object(daemon.daemon, "call", new=AsyncMock(return_value={"status": "idle"})),
    ):
        for op in order:
            if op == "hub":
                await hub.watch_run(record)
            elif op == "poll":
                await watcher.poll()
            else:
                runner._runs[SID] = runner.Run(SID, "next", Mock(), -1, "next", started_at=NOW + 20)
        await asyncio.gather(*alerts._tasks)
    return alerts._deliver_apns.await_count <= 1


def stale(case):
    prior, current = case
    notify = Mock()
    watcher = turn_alerts.TurnWatcher(notify, None, lambda *_: False, clock=lambda: NOW)
    for turn in (prior, current):
        row = item(run_id=turn, finished=False)
        row["suspension"] = {"kind": "approval", "id": "same"}
        watcher.observe([row])
    return not notify.notify.called


async def retry(case):
    first, second, concurrent = case
    alerts = run_alerts.RunAlerts(Mock(active=True))
    alerts._deliver_apns = AsyncMock(side_effect=[first, second, "unexpected", "unexpected"])
    for _ in range(4):
        for _ in range(1 + concurrent):
            alerts.notify(SID, "run", "Done", "title", "body")
        await asyncio.gather(*alerts._tasks)
    return alerts._deliver_apns.await_count == (1 if first else 2)


async def replay_after_eviction(others):
    """Drive real receipt insertion and expiry; only the transport result is substituted."""
    alerts = run_alerts.RunAlerts(Mock(active=True))
    attempts = 0

    async def transport(_sid, run, *_args):
        nonlocal attempts
        if run == "original":
            attempts += 1
            return None
        return "accepted"

    alerts._deliver_apns = transport

    def notify(run):
        alerts.notify(SID, run, "Done", "title", "body")

    for _ in range(2):
        notify("original")
        await asyncio.gather(*alerts._tasks)
    for i in range(others):
        notify(str(i))
        if i % 128 == 127:
            await asyncio.gather(*alerts._tasks)
    await asyncio.gather(*alerts._tasks)
    notify("original")
    await asyncio.gather(*alerts._tasks)
    return attempts == 2


def lease_machine(root):
    """Three reachable queue states at a fixed clock, with a successful local transport."""

    async def transition(state, action):
        phase, _valid = state
        deliver = AsyncMock(return_value=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            queue = followups.FollowupQueue(
                Path(tmp) / "queue", AsyncMock(return_value=False), deliver, AsyncMock()
            )
            await queue.enqueue(SID, {"id": "one", "prompt": "hello", "attachments": []})
            if phase == "held":
                await queue.edit(SID, "one", None, True)
            elif phase == "sent":
                await queue._drain_one(SID)
            deliver.reset_mock()
            expected = phase
            if action == "drain":
                await queue._drain_one(SID)
                if phase == "queued":
                    expected = "sent"
            else:
                try:
                    await queue.edit(SID, "one", None, action == "hold")
                except followups.ItemNotFound:
                    if phase != "sent":
                        raise
                else:
                    expected = "held" if action == "hold" else "queued"
            items = (await queue.get(SID))["items"]
            observed = ("held" if items[0]["isEditing"] else "queued") if items else "sent"
            should_deliver = phase == "queued" and action == "drain"
            return observed, observed == expected and deliver.await_count == int(should_deliver)

    with asyncio.Runner() as loop, patch.object(followups.time, "time", return_value=100):

        def actions(state):
            for action in ("hold", "release", "drain"):
                yield action, loop.run(transition(state, action))

        return check_state_machine("10", [("queued", True)], actions, lambda state: state[1])


async def queue_lease_scope(root, edited):
    delivered = []

    async def deliver(_session, item):
        delivered.append(item["id"])
        return True

    with tempfile.TemporaryDirectory(dir=root) as tmp:
        queue = followups.FollowupQueue(
            Path(tmp) / "queue", AsyncMock(return_value=False), deliver, AsyncMock()
        )
        for key in ("first", "second"):
            await queue.enqueue(SID, {"id": key, "prompt": key, "attachments": []})
        await queue.edit(SID, edited, None, True)
        await queue._drain_one(SID)
        return not delivered


async def local_replay(root, others):
    delivered = []

    async def deliver(_session, item):
        delivered.append(item["id"])
        return True

    with tempfile.TemporaryDirectory(dir=root) as tmp:
        queue = followups.FollowupQueue(
            Path(tmp) / "queue", AsyncMock(return_value=False), deliver, AsyncMock()
        )

        async def submit(key):
            await queue.enqueue(SID, {"id": key, "prompt": key, "attachments": []})
            await queue._drain_one(SID)

        await submit("original")
        for i in range(others):
            await submit(str(i))
        await submit("original")
        return delivered.count("original") == 1


async def abort_order(case):
    transport, result = case
    operations = []

    async def pause(sid):
        operations.append(("pause", sid))

    async def stop(sid):
        operations.append(("stop", sid))
        return result

    with (
        patch.object(server.followup_queue, "pause", pause),
        patch.object(runner, "abort", stop),
        patch.object(sessions, "session_dir", return_value=Path(".")),
    ):
        if transport == "HTTP":
            await server.api_abort(SID)
        else:
            await server._handle_ws(AsyncMock(), {"op": "abort", "sessionId": SID})
    return operations == [("pause", SID), ("stop", SID)]


def contained(root, path):
    try:
        file = native_files._inside(root, path)
    except HTTPException:
        file = None
    with (
        patch.object(sessions, "session_dir", return_value=root),
        patch.object(uploads.config, "UPLOAD_DIR", root),
    ):
        results = [file, uploads.path_of(path), sessions.session_file(SID, path)]
    return all(p is None or p.resolve().is_relative_to(root) for p in results)


def media(case):
    prefix, major, compat, size = case
    head = size.to_bytes(4, "big") + b"ftyp" if prefix == "ftyp" else b"RIFF" + bytes(4)
    raw = head + major.encode() + bytes(4) + compat.encode()
    result = uploads.sniff(raw)
    if prefix == "RIFF":
        return result == (("image/webp", "webp") if major == "WEBP" else None)
    brands = [major] + ([compat] if size == 20 else [])
    if set(brands) & {"avis", "avif"}:
        return result == ("image/avif", "avif")
    if set(brands) & set(x.decode() for x in uploads._HEIF_BRANDS):
        return result is None
    return result == ("video/mp4", "mp4")


async def disposition(root, ext):
    with patch.object(uploads.config, "UPLOAD_DIR", root):
        body = {
            "html": b"<!doctype html><title>Fixture</title>",
            "svg": b'<svg xmlns="http://www.w3.org/2000/svg"/>',
        }
        saved = uploads.save(body[ext], "sample." + ext)
        response = await server.api_upload_get(saved["id"])
    return response.headers.get("content-disposition", "").startswith("attachment")


def rotation(root, case):
    cut, header = case
    import hashlib

    with tempfile.TemporaryDirectory(dir=root) as tmp:
        current = Path(tmp) / "current"
        current.mkdir()
        path = current / "Aside.ipa"
        content = b"a" * 65536 + b"b" * 65536 + b"c"
        path.write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        (current / "build.json").write_text(
            json.dumps(
                {
                    "sha256": digest,
                    "version": "1",
                    "build": "1",
                    "bundleId": "test.app",
                    "title": "Test",
                    "builtAt": "today",
                    "profileExpires": "later",
                }
            )
        )
        with patch.object(ota.config, "OTA_DIR", current.parent):
            response = ota.package(digest[:32])
        collected = []

        async def send(message):
            if message["type"] == "http.response.body" and message.get("body"):
                collected.append(message["body"])
            if len(collected) == cut and current.exists() and not (current.parent / "previous").exists():
                current.rename(current.parent / "previous")
                current.mkdir()
                path.write_bytes(b"x" * len(content))

        asyncio.run(
            response({"type": "http", "asgi": {"spec_version": "2.4"}, "headers": header}, AsyncMock(), send)
        )
        return b"".join(collected) == content and response.stream.closed


def codec(case):
    speed, fast = case
    client = daemon.model_to_client({"speed": speed, "fastMode": fast})
    return daemon.model_to_client(daemon.model_to_daemon(client)) == client


async def ids(value):
    payload = json.loads(apns.build_payload("", "", session_id=value))
    parsed = bool(sessions.SESSION_ID_RE.fullmatch(value))
    proc = AsyncMock()
    proc.returncode = 0
    with (
        patch.object(asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc)) as spawn,
        patch.object(runner, "_communicate", new=AsyncMock(return_value=(b"", None))),
    ):
        await runner.stop_session(value)
    forwarded = spawn.await_args.args[-2:] == ("--", value)
    return parsed == ("sessionId" in payload) and forwarded


async def transcript(root, case, numeric=False):
    rows, cut = case
    lines = [
        json.dumps(
            {"role": "assistant", "content": str(i)} if role == "V" else {"role": "user-message-metadata"}
        ).encode()
        + b"\n"
        for i, role in enumerate(rows)
    ]
    path = root / "messages.jsonl"
    with patch.object(sessions, "session_dir", return_value=root):
        path.write_bytes(b"".join(lines[:cut]))
        with patch.object(server, "_is_running", AsyncMock(return_value=False)):
            rest = await server.api_messages(SID, tail=400)
        snapshot, offset, seq = rest["messages"], rest["offset"], rest["nextSeq"]
        path.write_bytes(b"".join(lines))
        live = sessions.tail_messages(SID, offset, seq)
        try:
            seen = [m["seq"] for m in snapshot]
            for _ in range(rows[cut:].count("V")):
                seen.append((await asyncio.wait_for(anext(live), 0.2))["seq"])
        finally:
            await live.aclose()
        return seen == (list(range(len(seen))) if numeric else [i for i, r in enumerate(rows) if r == "V"])


def payload(case):
    symbol, length, title_len = case
    return (
        len(
            apns.build_payload(
                symbol * title_len,
                symbol * length,
                session_id="s" * 64,
                run_id=symbol * 80,
                push_id=symbol * 80,
                event=symbol * 80,
            )
        )
        <= 4096
    )


def watchdog():
    cases = list(product(BOOL, (0, 10000, 20000, 20001, 60000), (0, 40000, 50000, 50001, 60000)))
    js = """
import {isSocketSilent} from './web/src/socketWatchdog.ts';
const cases = JSON.parse(process.argv[1]);
console.log(JSON.stringify(cases.map(([visible,tick,age]) =>
  isSocketSilent({visible, now:60000,lastMessageAt:60000-age,lastTickAt:60000-tick}))));
"""
    answers = json.loads(
        subprocess.check_output(["node", "--input-type=module", "-e", js, json.dumps(cases)], cwd=ROOT)
    )
    results = dict(zip(cases, answers, strict=True))
    return [
        domain("21", cases, lambda c: results[c] == (c[0] and c[1] <= 20000 and c[2] > 50000)),
        domain("21b", [c for c in cases if c[0] and c[1] <= 20000 and c[2] >= 40000], lambda c: results[c]),
    ]


async def sync_order(root, case):
    from tests.backend.test_followups import NativeQueueStub

    operation, order = case
    native = NativeQueueStub()
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        queue = followups.FollowupQueue(
            Path(tmp) / "queue", AsyncMock(return_value=True), AsyncMock(), AsyncMock(), native
        )
        await queue.enqueue(SID, {"id": "one", "prompt": "before", "attachments": []})

        async def change():
            if operation == "edit":
                await queue.edit(SID, "one", {"prompt": "after"}, False)
            else:
                await queue.steer(SID, "one", AsyncMock())

        if order == "during":
            started, release = asyncio.Event(), asyncio.Event()
            read = native.list

            async def block(sid):
                snapshot = await read(sid)
                started.set()
                await release.wait()
                return snapshot

            with patch.object(native, "list", block):
                sync = asyncio.create_task(queue._sync_native(SID))
                await asyncio.wait_for(started.wait(), 1)
                mutation = asyncio.create_task(change())
                await asyncio.sleep(0)
                release.set()
                await asyncio.wait_for(asyncio.gather(sync, mutation), 1)
        elif order == "after-capture":
            from contextlib import asynccontextmanager

            captured, resume = asyncio.Event(), asyncio.Event()
            native_lock = queue._native_lock

            @asynccontextmanager
            async def scheduled_lock(sid):
                async with native_lock(sid):
                    yield
                if asyncio.current_task() is sync:
                    captured.set()
                    await resume.wait()

            with patch.object(queue, "_native_lock", scheduled_lock):
                sync = asyncio.create_task(queue._sync_native(SID))
                try:
                    await asyncio.wait_for(captured.wait(), 1)
                    await asyncio.wait_for(change(), 1)
                finally:
                    resume.set()
                    await asyncio.wait_for(sync, 1)
        elif order == "before":
            await change()
            await queue._sync_native(SID)
        else:
            await queue._sync_native(SID)
            await change()
        items = queue._state(SID)["items"]
        if operation == "consume":
            return not items
        return len(items) == 1 and (
            items[0]["prompt"],
            items[0]["nativePrompt"],
            items[0]["native"]["message"]["content"],
        ) == ("after", "after", [{"type": "text", "text": "after"}])


async def subscriber(root, case):
    """Schedule an append around a second subscription and its first live broadcast."""
    from tests.backend.test_completion_regressions import FakeSocket, wait_for_payloads

    order, role = case
    path = root / "messages.jsonl"
    path.write_bytes(b"")
    hub = server.Hub()
    first, reconnect = FakeSocket(), FakeSocket()
    row = json.dumps({"role": role, "content": "one"}).encode() + b"\n"
    fence = json.dumps({"role": "assistant", "content": "end"}).encode() + b"\n"
    with (
        patch.object(sessions, "session_dir", return_value=root),
        patch.object(server, "_is_running", new=AsyncMock(return_value=False)),
        patch.object(server.config, "JSONL_POLL_SEC", 0.001),
    ):
        snapshot = await server.api_messages(SID, tail=400)
        await hub.subscribe(first, SID, snapshot["nextSeq"], snapshot["offset"])
        original = hub.broadcast
        reached, release = asyncio.Event(), asyncio.Event()

        async def broadcast(sid, payload):
            reached.set()
            await release.wait()
            await original(sid, payload)

        try:
            with patch.object(hub, "broadcast", broadcast):
                if order == "subscribe-first":
                    await hub.subscribe(reconnect, SID, 0, 0)
                path.write_bytes(row + fence)
                await asyncio.wait_for(reached.wait(), 1)
                expected = 1 + (role == "assistant")
                if order == "broadcast-first":
                    release.set()
                    await wait_for_payloads(first, expected)
                if order != "subscribe-first":
                    await hub.subscribe(reconnect, SID, 0, 0)
                release.set()
                await wait_for_payloads(first, expected)
                # Broadcast iterates a set; drain its lock before inspecting the final socket.
                async with hub._subscription_locks[SID]:
                    pass
                return [p["message"]["seq"] for p in reconnect.payloads] == ([0, 1] if expected == 2 else [1])
        finally:
            task = hub._tasks[SID]
            hub.unsubscribe(first)
            hub.unsubscribe(reconnect)
            await asyncio.gather(task, return_exceptions=True)


async def credentials(root, case):
    from tests.backend.test_devices import bearer, cookie

    role, transport, target = case
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        store = devices.DeviceStore(Path(tmp) / "devices")
        owner = store.claim(store.start()["code"], "first")
        other = store.claim(store.start()["code"], "second")
        token = support.TEST_TOKEN if role == "primary" else owner["deviceToken"]
        headers = (bearer if transport == "header" else cookie)(token)
        with patch.object(server, "device_store", store):
            async with support.api_client() as client:
                client.headers.clear()
                if target == "code":
                    response = await client.post("/api/pair/start", headers=headers)
                    return response.status_code == (
                        200 if role == "primary" and transport == "header" else 401
                    )
                device = owner if target == "self" else other
                response = await client.delete("/api/devices/" + device["deviceId"], headers=headers)
                allowed = role == "primary" or target == "self"
                return (
                    response.status_code == (204 if allowed else 403)
                    and (store.device_id(devices.token_digest(device["deviceToken"])) is None) == allowed
                )


async def cookie_policy(root, case):
    route, header, valid_cookie = case
    from http.cookies import SimpleCookie

    path = root / "image.png"
    path.write_bytes(b"fixture")
    with (
        patch.object(sessions, "media_path", return_value=path),
        patch.object(uploads, "path_of", return_value=path),
        patch.object(uploads, "metadata", return_value={"mime": "image/png"}),
    ):
        async with support.api_client() as client:
            client.headers.clear()
            headers = {"cookie": "ar_token=" + (support.TEST_TOKEN if valid_cookie else "invalid")}
            if header:
                headers["authorization"] = "Bearer " + (
                    support.TEST_TOKEN if header == "valid" else "invalid"
                )
            response = await client.get("/api/" + route + "/image", headers=headers)
    accepted = header == "valid" if header else valid_cookie
    cookie = SimpleCookie(response.headers.get("set-cookie", ""))
    if not accepted:
        return (
            response.status_code == 401
            and server.COOKIE in cookie
            and cookie[server.COOKIE]["max-age"] == "0"
        )
    visibility = "public" if header and route == "media" else "private"
    expected = visibility + ", max-age=31536000, immutable"
    return (
        response.status_code == 200
        and response.headers["cache-control"] == expected
        and (not cookie if header else cookie[server.COOKIE].value == support.TEST_TOKEN)
    )


def filtered(case):
    turn, finished, aborted = case
    notify = Mock()
    watcher = turn_alerts.TurnWatcher(notify, None, lambda *_: False, clock=lambda: NOW)
    watcher.observe([])
    watcher.observe(
        [item(run_id=turn, finished=finished, abort={"kind": "aborted-by-user"} if aborted else None)]
    )
    return notify.notify.call_count == int(bool(turn and finished and not aborted))


def frame_publication(root, case):
    """Schedule a finite-response reader at each observable writer boundary."""
    import browser
    from unittest.mock import patch

    phase, fail = case
    old, new = b"old-frame", b"new-frame-longer"
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        dest, src = Path(tmp) / "dest", Path(tmp) / "src"
        dest.write_bytes(old)
        src.write_bytes(new)
        observed = []

        def read():
            async def response():
                with patch.object(browser, "screenshot", new=AsyncMock(return_value=(dest, {}))):
                    shot = await server.api_tab_shot("fixture", q=62)
                    return shot.body, int(shot.headers["content-length"])

            with asyncio.Runner() as loop:
                return loop.run(response())

        def inspect(when):
            if phase == when:
                import concurrent.futures

                with concurrent.futures.ThreadPoolExecutor(1) as pool:
                    observed.append(pool.submit(read).result())

        factory = tempfile.NamedTemporaryFile

        def temporary(**kw):
            stream = factory(**kw)
            write = stream.write

            def write_in_parts(data):
                split = len(data) // 2
                write(data[:split])
                stream.flush()
                inspect("partial")
                return split + write(data[split:])

            stream.write = write_in_parts
            return stream

        replace = Path.replace

        def publish(path, target):
            inspect("before-replace")
            if fail:
                raise OSError("injected replace failure")
            return replace(path, target)

        info = {"url": "https://example.test", "title": "fixture", "path": str(src), "bytes": len(new)}
        inspect("before-write")
        with (
            patch.object(browser.mcp, "repl_json", new=AsyncMock(return_value=info)),
            patch.object(tempfile, "NamedTemporaryFile", temporary),
            patch.object(Path, "replace", publish),
        ):
            try:
                asyncio.run(browser._capture("fixture", dest, False, 62, {}))
            except OSError:
                if not fail:
                    raise
            finally:
                browser._page_titles.pop("fixture", None)
        inspect("after")
        expected = new if phase == "after" and not fail else old
        return observed == [(expected, len(expected))] and dest.read_bytes() == (old if fail else new)


def frontend():
    cases = [(day, hour) for day in range(7) for hour in range(24)]
    script = """
import {scheduledSet} from './web/src/homeState.ts';
import {splitTail} from './web/src/quietChat.ts';
import {loadHaptics} from './web/src/haptics.ts';
const hours=JSON.parse(process.argv[1]).map(([d,h])=>scheduledSet(new Date(2026,0,4+d,h)));
const prefs=[null,'on','off','other'].map(x=>loadHaptics({getItem:()=>x}));
const tails=[];
for (let mask=0;mask<8;mask++) for(let size=0;size<=3;size++){
  const steps=[0,1,2].map(i=>({i,status:mask & (1<<i)?'running':'done'}));
  const {earlier,tail}=splitTail(steps,size);
  tails.push([earlier,tail].map(items=>items.map(s=>s.i)));
}
console.log(JSON.stringify({hours,prefs,tails}));
"""
    data = json.loads(
        subprocess.check_output(["node", "--input-type=module", "-e", script, json.dumps(cases)], cwd=ROOT)
    )

    def partition(case):
        mask, size = case
        priority = sorted(range(3), key=lambda i: (bool(mask & (1 << i)), i), reverse=True)[:size]
        return data["tails"][4 * mask + size] == [
            [i for i in range(3) if i not in priority],
            sorted(priority),
        ]

    hours = dict(zip(cases, data["hours"], strict=True))
    return [
        domain(
            "23", cases, lambda c: hours[c] == ("Work" if 1 <= c[0] <= 5 and 8 <= c[1] < 17 else "Personal")
        ),
        domain("24", product(range(8), range(4)), partition),
        domain("25", range(4), lambda i: data["prefs"][i] == (i != 2)),
    ]


def verify():
    def async_domain(key, inputs, predicate):
        with asyncio.Runner() as loop:
            return domain(key, inputs, lambda value: loop.run(predicate(value)))

    pair = "test_devices.PairingTests.test_"
    queues = "test_followups.FollowupQueueTests.test_"
    with tempfile.TemporaryDirectory(dir=support.TEST_ROOT) as tmp:
        root = Path(tmp)
        tree = (root / "files").resolve()
        tree.mkdir()
        (tree / "a").write_text("a")
        (tree / "up").symlink_to(root)
        (tree / "dir").mkdir()
        (tree / "dir" / "up").symlink_to(root)
        (root / "a").write_text("outside")
        (tree / "linked-file").symlink_to(root / "a")
        parts = ("", ".", "..", "a", ".hidden", "up", "dir", "linked-file")
        paths = sorted(
            {
                prefix + "/".join(seq)
                for n in range(4)
                for seq in product(parts, repeat=n)
                for prefix in ("", "/")
            },
            key=lambda p: (len(p), p),
        )
        streams = [(rows, cut) for n in range(4) for rows in product("FV", repeat=n) for cut in range(n + 1)]
        speeds = (None, "standard", "fast", "ultrafast", "unknown")
        brands = ("WEBP", "WAVE", "mp42", "avif", "avis", *(x.decode() for x in uploads._HEIF_BRANDS))
        reports = [
            revocation(root),
            bounded_schedules(
                "01b",
                pair + "idle_socket_revalidates_registry_before_heartbeat",
                pair + "revocation_closes_idle_sockets_and_rejects_future_requests",
            ),
            async_domain(
                "02",
                product(("primary", "paired"), ("cookie", "header"), ("code", "self", "other")),
                lambda c: credentials(root, c),
            ),
            lockout(root),
            domain("04", product(range(5), (0, 599, 600, 601)), lambda c: codes(root, c)),
            async_domain(
                "05",
                product(("media", "upload"), (None, "valid", "invalid"), BOOL),
                lambda c: cookie_policy(root, c),
            ),
            async_domain("06", product(permutations(("hub", "poll", "next")), BOOL), cross_watcher),
            domain("07", product((0, 1), BOOL, BOOL), filtered),
            bounded_schedules(
                "07b",
                "test_turn_alerts.TurnWatcherTests.test_provisional_turn_and_idle_without_finish_stay_quiet",
                "test_turn_alerts.TurnWatcherTests.test_failed_draft_and_user_stop",
                "test_turn_alerts.TurnWatcherTests.test_poll_uses_the_phone_chat_filter",
                "test_run_alerts.RunAlertTests.test_no_registered_iphone_and_owner_abort_stay_quiet",
            ),
            domain("08", product((1, 2), repeat=2), stale),
            async_domain("09", product((None, "accepted"), (None, "accepted"), BOOL), retry),
            async_domain("09b", (0, 4095, 4096), replay_after_eviction),
            lease_machine(root),
            async_domain("10b", ("first", "second"), lambda c: queue_lease_scope(root, c)),
            async_domain(
                "11",
                product(("edit", "consume"), ("before", "during", "after-capture", "after")),
                lambda c: sync_order(root, c),
            ),
            bounded_schedules(
                "12",
                queues + "stopped_run_delivers_one_local_message_exactly_once",
                queues + "native_steer_rejection_is_observable_and_retains_message",
                queues + "native_restore_failure_retains_local_message_and_pauses",
                "test_native_queue.NativeQueueTests.test_delivery_failure_restores_and_exposes_rejection",
            ),
            async_domain("12b", (0, 255, 256), lambda c: local_replay(root, c)),
            async_domain("13", product(("HTTP", "WS"), BOOL), abort_order),
            domain("14", paths, lambda p: contained(tree, p)),
            domain("15", product(("ftyp", "RIFF"), brands, brands, (0, 12, 16, 19, 20, 21)), media),
            async_domain("15b", ("html", "svg"), lambda ext: disposition(tree, ext)),
            domain(
                "16",
                product(("before-write", "partial", "before-replace", "after"), BOOL),
                lambda c: frame_publication(root, c),
            ),
            domain("17", product(range(4), ([], [(b"range", b"bytes=2-9")])), lambda c: rotation(root, c)),
            domain("18", product(speeds, (None, True, False)), codec),
            async_domain(
                "19",
                (
                    "",
                    "a",
                    "-",
                    "_",
                    "..",
                    "/",
                    "\n",
                    "a-b_C012",
                    "-12345678901",
                    "a" * 11,
                    "a" * 12,
                    "b" * 64,
                    "a" * 65,
                ),
                ids,
            ),
            async_domain("20", streams, lambda c: transcript(root, c, True)),
            async_domain("20b", streams, lambda c: transcript(root, c)),
            async_domain(
                "20c",
                product(
                    ("subscribe-first", "broadcast-first", "subscribe-during"),
                    ("assistant", "user-message-metadata"),
                ),
                lambda c: subscriber(root, c),
            ),
            *watchdog(),
            domain(
                "22",
                product(
                    ("a", "é", "界", "🙂", "e\u0301", "\x01"), (0, 1, 1024, 4096, 4097), (0, 120, 121, 4097)
                ),
                payload,
            ),
        ]
        reports.extend(frontend())
    return {"invariants": reports, "seed": seeded_defect()}


if __name__ == "__main__":
    print(json.dumps(verify(), ensure_ascii=True, default=bytes.decode))
