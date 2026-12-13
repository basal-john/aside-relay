"""Properties of the historical bridge regressions, with all I/O isolated."""
from tests.backend import support, test_ota

import asyncio
import base64
import hashlib
import io
import inspect
import json
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
import zipfile
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import HTTPException
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

import apns
import browser
import cfaccess
import config
import daemon
import daemondb
import devices
import followups
import fonts
import mcp_client
import native_browser
import native_files
import native_sessions
import native_workspace
import ota
import run_alerts
import runner
import server
import sessions
import turn_alerts
import uploads
import web_push
from tests.backend.test_queue_regressions import ControlledNativeQueue, message
from tests.backend.test_transport_media_regressions import FakeStdin, ftyp
from tests.backend.test_turn_alerts import NOW, item
from tests.backend.test_web_push import subscription
from tests.property.pbt import (
    PropertyFailure, bools, floats, forall, forall_async, ints, lists, paths, sampled_from,
    session_ids, text, urls,
)

BASE = "334c2d66a4fbf4f25aa8f8c3f1d3ef1fd9dd306c"
ROOT = Path(__file__).resolve().parents[2]
NON_CONVENTIONAL_FIXES = set("""
    334c2d6 c6e6c41 8fe3736 fa5fa55 19ac6ed 0ec5827 97ca998 b83dede e4eae0f
    9fd4616 a45d2e7 aa5587d 84611e0 9f3bbf9 b41720d cc6d606 0e15c83 cc4917b
    b19056d 3b1c5ab c8be5fe 2fef70c c354e5d e723e33 a734a5f 7d58b7b 23657dd
    f3333ad 6e05f47 304e27b 33dcaa4 d16ad79 054063b f99fb1d b6c2629 4efee1c
""".split())
WORD = text(1, 16, "abc012é한")
ASCII = text(1, 16, "abc012")
EXTERNAL_APNS = "ab" * 32


class PropertyRegressionTests(support.IsolatedBackendTest):
    cases = 0

    def setUp(self):
        super().setUp()
        for component in (browser, cfaccess, daemondb, fonts, mcp_client, runner, turn_alerts, uploads, web_push):
            self.enterContext(patch.object(component.log, "level", logging.ERROR))

    @classmethod
    def tearDownClass(cls):
        print(f"Backend property cases: {cls.cases}", flush=True)

    def check(self, generators, prop):
        type(self).cases += forall(self._testMethodName, generators, prop)

    async def check_async(self, generators, prop):
        type(self).cases += await forall_async(self._testMethodName, generators, prop)

    def test_bug_catalog_covers_every_historical_fix_commit(self):
        catalog = json.loads((ROOT / "tests/property/bug_catalog.json").read_text())
        self.assertEqual(catalog["base"], BASE)
        git_log = subprocess.check_output(
            ["git", "log", "--no-merges", "--abbrev=7", "--format=%h|%s", BASE], cwd=ROOT, text=True,
        )
        history = dict(line.split("|", 1) for line in git_log.splitlines())
        self.assertEqual(catalog["commits_audited"], len(history))
        conventional = {sha for sha, subject in history.items() if re.match(r"^fix(?:\([^)]*\))?!?:", subject)}
        by_sha = {row["sha"]: row for row in catalog["fixes"]}
        self.assertEqual(len(by_sha), len(catalog["fixes"]), "duplicate historical fix")
        self.assertEqual(set(by_sha), conventional | NON_CONVENTIONAL_FIXES)
        frontend = (ROOT / "tests/unit/property-regressions.test.mjs").read_text()
        frontend_tests = re.findall(r"""^\s*property\(\s*['"]([^'"]+)['"]\s*,""", frontend, flags=re.MULTILINE)
        self.assertEqual(len(frontend_tests), len(set(frontend_tests)))
        properties = visual = gaps = partial = 0
        for sha, row in by_sha.items():
            with self.subTest(sha=sha):
                self.assertEqual(row["subject"], history[sha])
                self.assertTrue(row["bug_class"].strip())
                layer = row["layer"]
                name = row["property_test"]
                if example := row.get("existing_test"):
                    self.assertTrue(example.startswith("tests/"))
                    self.assertTrue((ROOT / example).is_file(), example)
                if layer == "ui-visual-only":
                    self.assertIsNone(name)
                    self.assertFalse(row.get("also_tests"))
                    self.assertTrue(row.get("existing_test"))
                    visual += 1
                    continue
                self.assertIn(layer, ("backend", "frontend"))
                if name is None:
                    self.assertTrue(row.get("coverage_gap"), "missing executable property")
                    gaps += 1
                else:
                    properties += 1
                    partial += bool(row.get("coverage_gap"))
                for reference in ([row] if name else []) + row.get("also_tests", []):
                    target = reference["property_test"]
                    if reference["layer"] == "backend":
                        method = getattr(type(self), target, None)
                        self.assertTrue(target.startswith("test_") and callable(method), target)
                        self.assertRegex(inspect.getsource(method), r"\bself\.check(?:_async)?\(", target)
                    else:
                        self.assertEqual(reference["layer"], "frontend")
                        self.assertIn(target, frontend_tests)
        print(f"Bug catalog: {len(history)} commits audited, {len(by_sha)} fixes mapped, "
              f"{properties} property-backed ({partial} partial), {visual} visual-only, {gaps} uncovered",
              flush=True)

    def test_seeded_failure_shrinks_to_one_small_operand(self):
        def replay():
            observed = []

            def assert_small(fails, depth):
                if depth:
                    return assert_small(fails, depth - 1)
                self.assertFalse(fails, "original assertion")

            def property_under_test(values):
                fails = any(value >= 17 for value in values)
                if fails:
                    observed.append(values.copy())
                initially_empty = not values
                depth = max(values, default=0) // 100
                values.clear()
                self.assertFalse(initially_empty, "different assertion")
                assert_small(fails, depth)

            with patch.dict(os.environ, {"PBT_SEED": "shrink-proof"}):
                with self.assertRaises(PropertyFailure) as result:
                    forall("seeded list shrink", [lists(ints(0, 1000), 0, 30)], property_under_test)
            self.assertGreater(len(observed[0]), 1)
            self.assertGreater(max(observed[0]), 100)
            self.assertEqual(result.exception.counterexample, ([17],))
            self.assertIn("PBT_SEED='shrink-proof'", str(result.exception))
            return observed[0], str(result.exception)

        self.assertEqual(replay(), replay())

    def test_session_tables_preserve_id_title_and_type(self):
        def property_under_test(sid, title, ephemeral, offset):
            updated = f"2026-04-{offset:02d}T12:34:56+00:00"
            kind = "ephemeral" if ephemeral else "persistent"
            row = {"ID": sid, "STATUS": "idle", "TYPE": kind, "TITLE": title, "UPDATED": updated}
            cols = list(row)[offset % 5:] + list(row)[:offset % 5]
            header = "\t".join(cols)
            reordered = "\t".join(title + "\tmore" if col == "TITLE" else row[col] for col in cols)
            expected = {"id": sid, "title": title, "status": "idle", "ephemeral": ephemeral, "updatedAt": updated}
            self.assertEqual(sessions._parse_session_list(header + "\r\n" + reordered + "\r\n"),
                             [{**expected, "title": title + "\tmore"}])
            self.assertEqual(sessions._parse_session_list("\t".join(row.values())), [expected])
            self.assertEqual(sessions._parse_session_list("  ".join(row.values())), [expected])
            with self.assertRaises(RuntimeError):
                sessions._parse_session_list("  ".join([sid + "!", *list(row.values())[1:]]))

        self.check([session_ids(), WORD, bools(), ints(1, 28)], property_under_test)

    async def test_cli_options_cannot_consume_session_or_prompt_operands(self):
        async def property_under_test(sid, prompt, account, succeeds):
            sid = "-" + sid[1:]
            prompt = "-" + prompt
            proc = SimpleNamespace(returncode=0 if succeeds else 2, communicate=AsyncMock(return_value=(b"", None)))
            account_args = ["--account", account] if account else []
            with patch.object(config, "ASIDE_ACCOUNT", account), patch.object(
                    asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)) as spawn:
                for command, args in ((runner.stop_session, [sid]), (runner.steer, [sid, prompt]),
                                      (runner.queue, [sid, prompt])):
                    self.assertIs(await command(*args), succeeds)
                    name = "stop" if command is runner.stop_session else command.__name__
                    self.assertEqual(spawn.await_args.args, (config.ASIDE_BIN, "session", name, *account_args, "--", *args))

        await self.check_async([session_ids(), text(alphabet="a-b \t\n한"), sampled_from(["", "work", "personal"]), bools()],
                               property_under_test)

    async def test_cli_list_failure_never_decodes_stdout_as_a_success(self):
        async def property_under_test(code, failure):
            proc = SimpleNamespace(returncode=code, communicate=AsyncMock(
                return_value=(b"No sessions.\n", failure.encode())))
            with patch.object(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)):
                with self.assertLogs(sessions.log, "WARNING") as capture:
                    with self.assertRaisesRegex(RuntimeError, "Aside session list failed"):
                        await sessions.live_sessions()
            self.assertIn(f"rc={code} err={failure}", capture.output[0])

        await self.check_async([ints(1, 255), WORD], property_under_test)

    async def test_cli_delete_preserves_failed_sessions_and_clears_successful_runs(self):
        sessions_root = self.root / "sessions"
        sessions_root.mkdir()

        async def property_under_test(sid, outcome):
            sid = "-" + sid[1:]
            directory = sessions_root / f"2026-12-05_{sid}"
            directory.mkdir(exist_ok=True)
            previous = runner.Run(sid, "Previous", Mock(), -1, "unused", started_at=10, finished_at=20)
            run = runner.Run(sid, "Current", Mock(), -1, "unused", started_at=30, finished_at=40)

            async def communicate():
                if outcome == "already-removed":
                    directory.rmdir()
                response = {
                    "success": b"Deleted", "already-removed": b"Deleted",
                    "missing": b"Session not found", "failure": b"Cannot delete",
                }
                return response[outcome], None

            proc = SimpleNamespace(returncode=int(outcome in {"missing", "failure"}), communicate=communicate)
            with (patch.object(config, "SESSIONS_DIR", sessions_root),
                  patch.object(sessions, "session_dir", return_value=directory),
                  patch.dict(runner._runs, {sid: previous}, clear=True),
                  patch.object(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)) as spawn):
                runner._runs[sid] = run
                self.assertIs(await runner.delete_session(sid), outcome != "failure")
                self.assertEqual(spawn.await_args.args[-2:], ("--", sid))
                self.assertIn("--yes", spawn.await_args.args)
                self.assertIs(runner._runs.get(sid), run if outcome == "failure" else None)
                self.assertEqual(runner.run_intervals(sid), ((10, 20), (30, 40)) if outcome == "failure" else ())
            self.assertEqual(directory.exists(), outcome == "failure")

        await self.check_async([session_ids(), sampled_from(["success", "already-removed", "missing", "failure"])],
                               property_under_test)

    async def test_mcp_warmup_backs_off_until_ready_and_reports_error_changes(self):
        async def property_under_test(failures):
            client = SimpleNamespace(ready=False)
            attempts = iter(failures)
            delays = []

            async def ensure():
                failure = next(attempts, None)
                if failure is not None:
                    raise RuntimeError(failure)
                client.ready = True

            async def sleep(delay):
                delays.append(delay)

            client.ensure = ensure
            with patch.object(server, "mcp", client), patch.object(server, "asyncio", SimpleNamespace(sleep=sleep)):
                with self.assertLogs(server.log, "INFO") as capture:
                    await server._warm_mcp()
            self.assertTrue(client.ready)
            self.assertEqual(delays, [5, 10, 20][:len(failures)] + [30] * max(0, len(failures) - 3))
            transitions = [current for index, current in enumerate(failures) if not index or current != failures[index - 1]]
            self.assertEqual([record.getMessage() for record in capture.records],
                             [f"mcp warmup failed: {error}" for error in transitions] + ["mcp warmup recovered"])

        await self.check_async([lists(sampled_from(["offline", "starting", "busy"]), 1, 12)], property_under_test)

    async def test_mcp_cancellation_releases_owner_and_uncertain_calls_are_not_repeated(self):
        async def property_under_test(value, error_kind, exited, elapsed):
            client = mcp_client.MCPClient()
            stdin = FakeStdin()
            client._proc = SimpleNamespace(stdin=stdin, returncode=None)
            pending = asyncio.create_task(client._request("tools/call", {"value": value}, timeout=30))
            try:
                await stdin.drain_started.wait()
                self.assertEqual(json.loads(stdin.writes[0])["params"], {"value": value})
                self.assertEqual(len(client._pending), 1)
            finally:
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
            self.assertEqual(client._pending, {})

            process = client._proc
            process.wait = AsyncMock(return_value=0)
            process.kill = Mock()
            process.returncode = 0 if exited else None
            idle = asyncio.Event()
            reader = asyncio.create_task(idle.wait())
            keepalive = asyncio.create_task(idle.wait())
            client._reader_task = reader
            client._keepalive_task = keepalive
            waiter = asyncio.get_running_loop().create_future()
            client._pending[42] = waiter
            try:
                await client.close()
                self.assertEqual(process.kill.call_count, int(not exited))
                process.wait.assert_awaited_once()
                self.assertTrue(reader.cancelled())
                self.assertTrue(keepalive.cancelled())
                self.assertEqual(client._pending, {})
                with self.assertRaisesRegex(ConnectionError, "restarted"):
                    await waiter
            finally:
                for task in (reader, keepalive, waiter):
                    task.cancel()
                await asyncio.gather(reader, keepalive, waiter, return_exceptions=True)

            loop = asyncio.get_running_loop()
            answered = loop.create_future()
            unanswered = loop.create_future()
            reply = json.dumps({"id": 1, "result": value}).encode() + b"\n"
            client._proc = SimpleNamespace(
                stdout=SimpleNamespace(readline=AsyncMock(side_effect=[reply, b""])),
                wait=AsyncMock(return_value=0),
            )
            client._pending.update({1: answered, 2: unanswered})
            try:
                await client._read_loop()
                self.assertEqual(await answered, value)
                self.assertTrue(unanswered.done())
                with self.assertRaisesRegex(ConnectionError, "stdout closed"):
                    await unanswered
                client._proc.wait.assert_awaited_once()
            finally:
                for future in (answered, unanswered):
                    future.cancel()
                await asyncio.gather(answered, unanswered, return_exceptions=True)

            interval = mcp_client.config.MCP_KEEPALIVE_SEC
            now = float(elapsed)
            client.last_ok = 0
            delays = []

            async def sleep(delay):
                nonlocal now
                delays.append(delay)
                if len(delays) == 2:
                    raise asyncio.CancelledError
                now += delay

            async def ping(*args, **kwargs):
                client.last_ok = now

            with (patch.object(mcp_client, "time", SimpleNamespace(time=lambda: now)),
                  patch.object(mcp_client, "asyncio", SimpleNamespace(sleep=sleep, CancelledError=asyncio.CancelledError)),
                  patch.object(client, "repl", AsyncMock(side_effect=ping)) as ping_call):
                with self.assertRaises(asyncio.CancelledError):
                    await client._keepalive_loop()
                ping_call.assert_awaited_once()
            self.assertEqual(delays, [max(0, interval - elapsed), interval])

            source = f"console.log({json.dumps(value)})"
            outcomes = iter([error_kind("unknown result"), value])
            calls = []

            async def request(method, params, timeout):
                calls.append((method, params))
                outcome = next(outcomes)
                if isinstance(outcome, Exception):
                    raise outcome
                return {"content": [{"type": "text", "text": outcome}]}

            with (patch.object(client, "_request", request), patch.object(client, "ensure", AsyncMock()),
                  patch.object(client, "_spawn", AsyncMock()) as reconnect):
                with self.assertRaises(error_kind):
                    await client.repl(source, wrap=False)
                self.assertEqual(len(calls), 1)
                reconnect.assert_awaited_once()
                self.assertEqual(await client.repl(source, wrap=False), value)
                self.assertEqual([params["arguments"]["code"] for _, params in calls], [source, source])

        await self.check_async([WORD, sampled_from([TimeoutError, BrokenPipeError, ConnectionError, RuntimeError]), bools(), ints(0, 300)],
                               property_under_test)

    async def test_access_signed_claims_require_expected_issuer_audience_and_principal(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        issuer = "https://access.example.test"
        audience = "relay-audience"
        timestamp = 100_000

        def encoded(data):
            return base64.urlsafe_b64encode(data).rstrip(b"=")

        def number(value):
            return encoded(value.to_bytes((value.bit_length() + 7) // 8, "big")).decode()

        public = key.public_key().public_numbers()
        jwks = {"keys": [{"kid": "relay", "kty": "RSA", "n": number(public.n), "e": number(public.e)}]}
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json=jwks))

        async def property_under_test(name, expires, not_before, principal, aud_as_list, invalid):
            claims = {"iss": issuer, "aud": [audience, "other"] if aud_as_list else audience,
                      "exp": timestamp + expires, "nbf": timestamp + not_before}
            email = f"{name}@example.test"
            if principal == "email":
                claims["email"] = email.upper()
            else:
                claims["common_name"] = " " + name + " "
            if invalid == "issuer":
                claims["iss"] = "https://other.example.test"
            elif invalid == "audience":
                claims["aud"] = "other"
            elif invalid == "type":
                claims["nbf"] = False
            header = {"alg": "RS256", "kid": "relay"}
            body = b".".join(encoded(json.dumps(part).encode()) for part in (header, claims))
            signature = key.sign(body, padding.PKCS1v15(), hashes.SHA256())
            expected = email if principal == "email" else f"svc:{name}"
            if invalid is not None or expires < -60 or not_before > 60:
                expected = None
            token = b".".join((body, encoded(signature))).decode()
            self.assertEqual(await cfaccess.verify(client, token, aud=audience, allowed_emails={email},
                                                  allowed_cns={name}), expected)

        with (patch.object(cfaccess, "ISSUER", issuer), patch.object(cfaccess, "CERTS_URL", issuer + "/keys"),
              patch.object(cfaccess, "_jwks", {}), patch.object(cfaccess, "_jwks_at", 0.0),
              patch.object(cfaccess, "time", SimpleNamespace(time=lambda: timestamp))):
            async with httpx.AsyncClient(transport=transport) as client:
                await self.check_async([ASCII, ints(-80, 120), ints(-120, 80), sampled_from(["email", "service"]),
                                        bools(), sampled_from([None, None, "issuer", "audience", "type"])],
                                       property_under_test)

    def test_model_speed_translation_preserves_provider_and_effort(self):
        def property_under_test(id_, effort, provider):
            for speed in ("standard", "fast", "ultrafast", None):
                for fast in (True, False, None):
                    source = {"provider": provider, "modelId": id_, "thinkingLevel": effort}
                    incoming = {**source, **({"speed": speed} if speed else {}),
                                **({"fastMode": fast} if fast is not None else {})}
                    expected = speed or ("fast" if fast else "standard")
                    daemon_model = daemon.model_to_daemon(incoming)
                    self.assertEqual(daemon_model, {**source, "speed": expected})
                    self.assertEqual(daemon.model_to_client(daemon_model), {
                        **source, "speed": expected, "fastMode": expected in ("fast", "ultrafast"),
                    })

        self.check([WORD, sampled_from(["low", "medium", "high", "xhigh"]), WORD], property_under_test)

    async def test_transcript_disk_and_daemon_agree_on_tails_and_sequences(self):
        transcript = self.root / "messages.jsonl"
        case_ids = count()

        async def property_under_test(words, tail, start):
            sid = f"{support.SESSION_ID}-{next(case_ids)}"
            entries = []
            for word in words:
                entries.extend([{"role": "user", "content": [{"type": "text", "text": word}]},
                                {"role": "internal", "content": word}, None])
            expected = [(index * 3, word) for index, word in enumerate(words)]

            def pairs(messages):
                return [(entry["seq"], entry["blocks"][0]["text"]) for entry in messages]

            self.native_call.side_effect = None
            self.native_call.return_value = entries
            with patch.object(sessions, "session_dir", return_value=self.root):
                messages, offset = await sessions.load_messages(sid, tail=tail)
                self.assertEqual((pairs(messages), offset), (expected[-tail:], 0))
                from_start = [(seq, word) for seq, word in expected if seq >= start]
                stream = sessions.tail_messages(sid, start_seq=start)
                try:
                    self.assertEqual(pairs([await anext(stream) for _ in from_start]), from_start)
                finally:
                    await stream.aclose()
                encoded = b"".join(json.dumps(entry).encode() + b"\n" for entry in entries)
                transcript.write_bytes(encoded + b'{"role":"assistant"')
                try:
                    messages, offset = await sessions.load_messages(sid, tail=tail)
                    self.assertEqual(pairs(messages), expected[-tail:])
                    self.assertGreater(offset, 0)
                    self.assertLess(offset, len(encoded))
                    with transcript.open("ab") as stream:
                        stream.write(b'\n' + json.dumps(entries[0]).encode() + b'\n')
                    catchup = sessions.tail_messages(sid, start_offset=offset,
                                                     start_seq=expected[-1][0] + 1)
                    try:
                        self.assertEqual(pairs([await anext(catchup)]), [(len(entries), words[0])])
                    finally:
                        await catchup.aclose()
                finally:
                    transcript.unlink()

        await self.check_async([lists(WORD, 2, 8), ints(1, 8), ints(0, 5)], property_under_test)

    async def test_subscription_replay_arrives_before_concurrent_live_messages(self):
        async def property_under_test(sid, from_seq, values):
            hub = server.Hub()
            replay_entered = asyncio.Event()
            allow_replay = asyncio.Event()
            live = asyncio.Event()
            idle = asyncio.Event()
            messages = [{"seq": seq, "role": "assistant", "blocks": [{"type": "text", "text": value}]}
                        for seq, value in enumerate(values)]
            next_message = {"seq": len(messages), "role": "assistant", "blocks": []}

            class Socket:
                def __init__(self, blocks_replay=False):
                    self.blocks_replay = blocks_replay
                    self.received = []

                async def send_text(self, payload):
                    seq = json.loads(payload)["message"]["seq"]
                    if self.blocks_replay and seq == from_seq:
                        replay_entered.set()
                        await allow_replay.wait()
                    self.received.append(seq)
                    if self.blocks_replay and seq == len(messages):
                        live.set()

            async def tail(*_, **_options):
                await idle.wait()
                yield next_message

            first, second = Socket(), Socket(True)
            replay = None
            try:
                with (patch.object(sessions, "load_messages", AsyncMock(return_value=(messages, len(messages)))),
                      patch.object(sessions, "tail_messages", tail)):
                    await hub.subscribe(first, sid, len(messages), len(messages))
                    pump = hub._tasks[sid]
                    replay = asyncio.create_task(hub.subscribe(second, sid, from_seq, from_seq))
                    entered = asyncio.create_task(replay_entered.wait())
                    try:
                        await asyncio.wait((entered, replay), timeout=1, return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        entered.cancel()
                        await asyncio.gather(entered, return_exceptions=True)
                    self.assertTrue(replay_entered.is_set())
                    idle.set()
                    for _ in range(4):
                        await asyncio.sleep(0)
                    self.assertEqual(second.received, [])
                    allow_replay.set()
                    await asyncio.wait_for(replay, 1)
                    await asyncio.wait_for(live.wait(), 1)
                    self.assertEqual(second.received, list(range(from_seq, len(messages) + 1)))
                    self.assertEqual(first.received, [len(messages)])
                    self.assertIs(hub._tasks[sid], pump)
            finally:
                active = hub._tasks.get(sid)
                hub.unsubscribe(first, sid)
                hub.unsubscribe(second, sid)
                for task in (replay, active):
                    if task is not None:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

        await self.check_async([session_ids(), ints(1, 3), lists(WORD, 4, 8)], property_under_test)

    async def test_stream_handoff_suppresses_only_matching_final_responses(self):
        async def property_under_test(sid, answer, timestamp):
            run = SimpleNamespace(session_id=sid, stream_id="run-" + sid, running=True,
                                  stream_snapshot={}, stream_queue=asyncio.Queue())
            state = runner._StreamState(run)
            hub = server.Hub()
            ws = SimpleNamespace(send_text=AsyncMock())
            message = {"role": "assistant", "timestamp": timestamp, "responseId": "response-" + sid,
                       "content": [{"type": "text", "text": answer}]}

            def finish(reason):
                state.consume({"type": "message_end", "message": {**message, "stopReason": reason}})

            async def snapshot():
                ws.send_text.reset_mock()
                await hub.send_stream_snapshot(ws, sid)
                if ws.send_text.await_args:
                    return json.loads(ws.send_text.await_args.args[0])
                return None

            with patch.object(runner, "get_run", return_value=run):
                hub._committed_assistants[sid] = [(timestamp + 1, message["responseId"])]
                finish("toolUse")
                waiting = await snapshot()
                self.assertEqual(waiting["op"], "msg.delta")
                self.assertEqual(waiting["text"], answer)
                self.assertFalse(waiting["done"])
                state.consume({"type": "tool_execution_start", "toolCallId": "tool-" + sid,
                               "toolName": "read", "args": {"path": "report"}})
                live = await snapshot()
                self.assertFalse(live["done"])
                self.assertGreater(live["revision"], waiting["revision"])
                self.assertEqual(live["tools"][0]["status"], "running")
                finish("stop")
                self.assertIsNone(await snapshot())
                hub._committed_assistants[sid] = [(timestamp, "other-response")]
                self.assertTrue((await snapshot())["done"])
                hub._committed_assistants[sid] = [(timestamp, None)]
                self.assertIsNone(await snapshot())

        await self.check_async([session_ids(), WORD, ints(1, 100000)], property_under_test)

    async def test_stream_flushes_final_record_without_requiring_newline(self):
        stream_path = self.root / "events.jsonl"

        async def property_under_test(call_id, path, words, aborted):
            run = runner.Run(support.SESSION_ID, "Test", None, -1, str(stream_path),
                             finished_at=1, is_aborted=aborted)
            final = {"type": "tool_execution_start", "toolCallId": call_id, "toolName": "edit_file",
                     "args": {"path": path, "old_string": "old", "new_string": "\n".join(words)}}
            stream_path.write_bytes(b'["ignored"]\n{garbage\n' + json.dumps(final).encode())
            with patch.object(runner, "_STREAM_POLL_SEC", 0):
                await runner._tail_stream_log(run)
            active = run.stream_queue.get_nowait()
            finished = run.stream_queue.get_nowait()
            self.assertEqual([tool["id"] for tool in active["tools"]], [call_id])
            self.assertEqual(finished["tools"][0]["diff"]["added"], len(words))
            self.assertTrue(finished["done"])
            self.assertTrue(run.stream_queue.empty())
            self.assertFalse(stream_path.exists())

        await self.check_async([ASCII, ASCII, lists(WORD, 2, 40), bools()], property_under_test)

    def test_daemon_sessions_are_persisted_restored_and_connections_closed(self):
        db = self.root / "state.db"
        transcript = self.root / "messages.jsonl"
        with sqlite3.connect(db) as connection:
            connection.execute("""CREATE TABLE sessions (id TEXT PRIMARY KEY, project_id, title, trigger,
                status, system_prompt, model, permission_mode, permission, context_window,
                queued_messages, steering_messages, cwd, tool_state, incognito, ephemeral,
                runtime_config, read_at, latest_compaction_message_offset, created_at, updated_at)""")
        connection.close()

        def property_under_test(sid, title, model):
            with daemondb._conn() as connection:
                connection.execute("DELETE FROM sessions")
                connection.execute("INSERT INTO sessions (id, model, ephemeral) VALUES ('template', ?, 1)", (model,))
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute("SELECT 1")
            daemondb.persist("template")
            self.assertFalse(daemondb.resurrect(sid))
            transcript.write_text(json.dumps({"role": "user", "content": [{"type": "text", "text": title}]}) + "\n")
            try:
                daemondb.ensure_alive(sid)
                daemondb.ensure_alive(sid)
                with daemondb._conn() as reopened:
                    self.assertEqual(reopened.execute("SELECT ephemeral FROM sessions WHERE id='template'").fetchone(), (0,))
                    restored = reopened.execute(
                        "SELECT title, model, status, ephemeral, tool_state FROM sessions WHERE id=?", (sid,)
                    ).fetchone()
                self.assertEqual(restored[:4], (title, model, "idle", 0))
                self.assertEqual(json.loads(restored[4])["skills"]["loaded"], [])
            finally:
                transcript.unlink()

        with patch.object(daemondb, "DB", db), patch.object(sessions, "session_dir", return_value=self.root):
            self.check([session_ids(), WORD, WORD], property_under_test)

    def test_run_alert_redaction_happens_before_clipping(self):
        def property_under_test(word, target, repeats, marker):
            safe = ("Ready " + word + " ") * repeats
            title, body = run_alerts.render(safe, safe, prefix="Done: ")
            self.assertEqual(title, "Done: " + safe.rstrip()[:74])
            self.assertEqual(body, safe.rstrip()[:180])
            self.assertEqual(run_alerts.render(safe + marker + target, safe + marker + target, prefix="Done: "),
                             ("Done: Conversation", "Open Aside Relay."))
            self.assertEqual(run_alerts.render("Finished", f"Ready ghp_{target}")[1], "Ready")

        self.check([WORD, ASCII, ints(45, 99), sampled_from([" token:", " https://", " bearer ", " ?key="])],
                   property_under_test)

    def test_draft_and_suspension_only_signal_actionable_transitions(self):
        def property_under_test(id_, body, width, token):
            fence = token * width
            data = json.dumps({"body": body})
            self.assertTrue(run_alerts.has_draft(f"{fence}gmail-draft\n{data}\n{fence}"))
            for language, payload, delimiter in (
                ("gmail-preview", data, fence), ("gmail-draft", "[]", fence),
                ("gmail-draft", data, fence[:-1]), ("x-post", data, fence),
            ):
                self.assertFalse(run_alerts.has_draft(f"{fence}{language}\n{payload}\n{delimiter}"))
            state = {"status": "waiting", "suspension": {"id": id_}}
            tracker = run_alerts.SuspensionTracker()
            self.assertIsNone(tracker.observe(state))
            self.assertIsNone(tracker.observe(state))
            self.assertIsNone(tracker.observe({"status": "running"}))
            self.assertEqual(tracker.observe(state), f"suspension:{id_}")
            self.assertEqual(tracker.observe(state), f"suspension:{id_}")

        self.check([session_ids(), text(), ints(3, 10), sampled_from(["`", "~"])], property_under_test)

    async def test_turn_alerts_skip_provisional_unfinished_owned_and_duplicate_turns(self):
        async def property_under_test(sid, number, value, duplicate_count):
            transport = Mock(active=True, send=AsyncMock(return_value=[apns.Result(EXTERNAL_APNS, 200, "ok")]))
            alerts = run_alerts.RunAlerts(transport)
            owned_id = sid + "owned"
            poll = AsyncMock(return_value=[])
            with patch.dict(runner._runs, clear=True), patch.object(runner, "_orphans", []):
                runner._runs[owned_id] = runner.Run(owned_id, "prompt", Mock(), -1, "unused", started_at=NOW + 5, finished_at=NOW + 20)
                watcher = turn_alerts.TurnWatcher(alerts, poll, server._relay_owns_turn, clock=lambda: NOW)
                await watcher.poll()
                query = poll.await_args.args[0]
                self.assertEqual({key: query[key] for key in ("parent", "archived", "ephemeral", "routines", "coders")},
                                 {"parent": "root", **dict.fromkeys(("archived", "ephemeral", "routines", "coders"), "exclude")})
                watcher.observe([item(sid, 0), item(sid, number, finished=False), item(owned_id, number)])
                transport.send.assert_not_awaited()
                finished = item(sid, number, text=value)
                for _ in range(duplicate_count):
                    watcher.observe([finished, item(owned_id, number)])
                    alerts.notify(sid, f"turn-{number}", "Done", "Travel", value)
                await asyncio.gather(*alerts._tasks)
                watcher.observe([finished])
                alerts.notify(sid, f"turn-{number}", "Done", "Travel", value)
                await asyncio.gather(*alerts._tasks)
                transport.send.assert_awaited_once_with("Done: Travel", value, session_id=sid,
                                                        run_id=f"turn-{number}", event="Done")

        await self.check_async([session_ids(), ints(1, 5000), WORD, ints(2, 20)], property_under_test)

    def test_apns_keeps_byte_budget_and_routes_only_valid_ids(self):
        def property_under_test(sid, repeated, n, suffix):
            body = repeated * n
            for candidate, valid in ((sid, True), (sid + suffix, False)):
                blob = apns.build_payload(repeated * 50, body, session_id=candidate, event="Done")
                self.assertLessEqual(len(blob), 4096)
                payload = json.loads(blob)
                self.assertEqual(payload.get("path"), f"/c/{sid}" if valid else None)
                self.assertEqual(payload["aps"].get("thread-id"), sid if valid else None)
                self.assertEqual(payload["aps"]["alert"]["title"], (repeated * 50)[:120])
                clipped = payload["aps"]["alert"]["body"]
                if clipped != body:
                    self.assertTrue(clipped.endswith("…"))
                    self.assertTrue(body.startswith(clipped[:-1]))
                    self.assertLess(4096 - len(blob), 7)

        self.check([session_ids(), text(1, 16, 'a-é한😀"\\\t'), ints(5, 800), sampled_from(["/", " ", "?", "#"])],
                   property_under_test)

    def test_http_client_logging_redacts_device_and_query_credentials(self):
        def property_under_test(value, label, n):
            token = hashlib.sha512(value.encode()).hexdigest()[:n]
            http = logging.getLogger("httpx")
            rec = http.makeRecord(http.name, logging.INFO, "", 0, "%s", (
                httpx.URL(f"https://api.push.apple.com/3/device/{token}"),), None)
            self.assertTrue(http.filter(rec))
            self.assertEqual(rec.getMessage(), f"https://api.push.apple.com/3/device/…{token[-8:]}")
            for name in ("uvicorn.access", "uvicorn.error"):
                logger = logging.getLogger(name)
                rec = logger.makeRecord(name, logging.WARNING, "", 0, "GET %s", (f"/{label}?token={token}",), None)
                self.assertTrue(logger.filter(rec))
                self.assertEqual(rec.getMessage(), f"GET /{label}?…")
            with self.assertLogs(level="INFO") as capture:
                for name in ("httpx", "httpcore.connection"):
                    logging.getLogger(name).info("poll %s", label)
                    logging.getLogger(name).warning("warning %s", label)
                server.log.info("relay %s", label)
            self.assertEqual(capture.output, [f"WARNING:httpx:warning {label}",
                                             f"WARNING:httpcore.connection:warning {label}",
                                             f"INFO:{server.log.name}:relay {label}"])

        self.check([WORD, ASCII, ints(64, 128)], property_under_test)

    async def test_pairing_lockout_expiry_and_self_only_revoke(self):
        file = self.root / "devices.json"

        async def property_under_test(clock, label, failure):
            file.unlink(missing_ok=True)
            now = [float(clock)]
            store = devices.DeviceStore(file)
            with patch.object(devices, "monotonic", lambda: now[0]), patch.object(server, "device_store", store), patch.object(
                    server.apns_sender.store, "remove_device", Mock()):
                first_code = store.start()["code"]
                second_code = store.start()["code"]
                first = store.claim(first_code, label)
                second = store.claim(second_code, "another " + label)
                with self.assertRaises(HTTPException) as result:
                    await server.revoke_device(second["deviceId"], token=first["deviceToken"])
                self.assertEqual(result.exception.status_code, 403)
                self.assertEqual((await server.revoke_device(first["deviceId"], token=first["deviceToken"])).status_code, 204)
                self.assertFalse(await server._is_valid_token(first["deviceToken"]))
                self.assertTrue(await server._is_valid_token(second["deviceToken"]))
                self.assertTrue(server._master_token_matches(support.TEST_TOKEN))
                self.assertFalse(server._master_token_matches(support.TEST_TOKEN + label))
                code = store.start()["code"]
                for _ in range(4):
                    with self.assertRaises(devices.InvalidCode):
                        store.claim("!" + failure, label)
                with self.assertRaises(devices.PairingLimit):
                    store.claim("!" + failure, label)
                with self.assertRaises(devices.PairingLimit):
                    store.claim(code, label)
                now[0] += devices.PAIR_SECONDS
                with self.assertRaises(devices.InvalidCode):
                    store.claim(code, label)
                replacement = store.claim(store.start()["code"], label)
                self.assertEqual(devices.DeviceStore(file).device_id(devices.token_digest(replacement["deviceToken"])),
                                 replacement["deviceId"])

        await self.check_async([ints(0, 5000), WORD, ASCII], property_under_test)

    async def test_paths_reject_traversal_and_root_or_file_symlinks(self):
        safe = self.root / "safe"
        safe.mkdir()
        (safe / "visible.txt").write_text("public")
        (self.root / "outside.txt").write_text("private")
        (safe / "link.txt").symlink_to(self.root / "outside.txt")
        (self.root / "alias").symlink_to(safe, target_is_directory=True)

        async def property_under_test(segment):
            with patch.object(config, "UPLOAD_DIR", safe), patch.object(config, "MEDIA_DIR", safe), patch.object(
                    sessions, "session_dir", return_value=safe):
                self.assertEqual(uploads.path_of("visible.txt"), safe.resolve() / "visible.txt")
                self.assertIsNone(uploads.path_of("link.txt"))
                self.assertIsNone(sessions.media_path("link.txt"))
                self.assertIsNone(sessions.session_file(support.SESSION_ID, "link.txt"))
                self.assertIsNone(sessions.session_file(support.SESSION_ID, f"../{segment}/outside.txt"))
                self.assertIsNone(uploads.path_of(f"../{segment}"))
                listing = await native_files.browse("uploads")
                self.assertEqual([item["path"] for item in listing["items"]], ["visible.txt"])
                with self.assertRaises(HTTPException):
                    await native_files.browse("uploads", f"../{segment}/outside.txt")
            with patch.object(config, "UPLOAD_DIR", self.root / "alias"):
                self.assertIsNone(uploads.path_of("visible.txt"))
                with self.assertRaises(HTTPException) as result:
                    await native_files.browse("uploads")
                self.assertEqual(result.exception.status_code, 404)

        await self.check_async([paths()], property_under_test)

    def test_media_sniffing_distinguishes_container_brands_from_filename(self):
        def property_under_test(label, noise, brand, office):
            self.assertEqual(uploads.sniff(ftyp(b"isom", b"avif", brand), label), ("image/avif", "avif"))
            self.assertIsNone(uploads.sniff(ftyp(b"isom", brand), label + ".avif"))
            self.assertIsNone(uploads.sniff(b"RIFF" + len(noise).to_bytes(4, "little") + b"WAVE" + noise, "audio.webp"))
            self.assertEqual(uploads.sniff(b"RIFF" + len(noise).to_bytes(4, "little") + b"WEBP" + noise),
                             ("image/webp", "webp"))
            for with_marker in (True, False):
                data = io.BytesIO()
                with zipfile.ZipFile(data, "w") as archive:
                    archive.writestr(f"{office[0]}/{label}.xml", noise)
                    if with_marker:
                        archive.writestr("[Content_Types].xml", noise)
                expected = office[1:] if with_marker else ("application/zip", "zip")
                self.assertEqual(uploads.sniff(data.getvalue(), label + ".zip"), expected)

        self.check([ASCII, text().map(str.encode), sampled_from([b"heic", b"mif1", b"hevx"]),
                    sampled_from([("word", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"),
                                  ("xl", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx")])],
                   property_under_test)

    async def test_font_proxy_never_calls_transport_for_unapproved_sources(self):
        requested = []

        def upstream(request):
            requested.append(str(request.url))
            return httpx.Response(200, content=b"font", headers={"Content-Type": "font/woff2"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            async def property_under_test(label, destination):
                target = f"https://fonts.gstatic.com/s/inter/{label}.woff2"
                with (
                    tempfile.TemporaryDirectory(dir=self.root) as cache,
                    patch.object(fonts, "CACHE", Path(cache)),
                    patch.object(fonts, "_INDEX_FILE", Path(cache) / "index.json"),
                    patch.dict(fonts._index, clear=True),
                ):
                    fid = fonts._register(target)
                    self.assertEqual(await fonts.file(client, fid), (b"font", "font/woff2"))
                    last_calls = len(requested)
                    fid = fonts._register(destination)
                    self.assertIsNone(await fonts.file(client, fid))
                    self.assertIsNone(await fonts.file(client, "unknown"))
                    self.assertEqual(len(requested), last_calls)

            await self.check_async([ASCII, urls()], property_under_test)
        self.assertTrue(requested)
        self.assertTrue(all(url.startswith("https://fonts.gstatic.com/s/inter/") for url in requested))

    async def test_browser_rejects_bad_destinations_and_scroll_geometry_before_dispatch(self):
        async def property_under_test(label, bad_url, x, y, delta, extra):
            url = f"https://example.test/{label}"
            with patch.object(browser, "control_tab", new=AsyncMock(return_value={"ok": True})) as control:
                self.assertEqual(await native_browser.control_browser_tab(label, {"action": "navigate", "url": url}),
                                 {"ok": True})
                self.assertEqual(control.await_args.kwargs["url"], url)
                self.assertEqual(await native_browser.control_browser_tab(
                    label, {"action": "scroll", "x": x, "y": y, "deltaX": delta}), {"ok": True})
                self.assertEqual(control.await_args.kwargs["x"], x)
                self.assertEqual(control.await_args.kwargs["delta_x"], delta)
                for payload in ({"action": "navigate", "url": bad_url},
                                {"action": "scroll", "x": 1 + extra, "y": y},
                                {"action": "scroll", "x": x, "y": True},
                                {"action": "scroll", "x": x, "y": y, "deltaY": 4000 + extra}):
                    with self.assertRaises(HTTPException) as result:
                        await native_browser.control_browser_tab(label, payload)
                    self.assertEqual(result.exception.status_code, 400)
                self.assertEqual(control.await_count, 2)

        await self.check_async([ASCII, sampled_from(["javascript:example", "file:///test", "//example.test", "https://["]),
                                floats(0, 1), floats(0, 1), ints(-4000, 4000), ints(1, 500)], property_under_test)

    async def test_preview_publication_and_response_never_mix_frames(self):
        destination = self.root / "preview.jpg"
        artifact = self.root / "capture.jpg"
        replace = Path.replace

        async def property_under_test(tab, old, new, width, fail):
            old_frame = b"\xff\xd8" + old.encode() + b"\xff\xd9"
            new_frame = b"\xff\xd8" + new.encode() * width + b"\xff\xd9"
            destination.write_bytes(old_frame)
            artifact.write_bytes(new_frame)

            def at_publish(temporary, target):
                self.assertEqual(target, destination)
                self.assertEqual(destination.read_bytes(), old_frame)
                self.assertEqual(temporary.read_bytes(), new_frame)
                if fail:
                    raise OSError("publication unavailable")
                return replace(temporary, target)

            info = {"path": str(artifact), "bytes": len(new_frame), "url": "https://example.test",
                    "title": tab, "heading": ""}
            with patch.object(browser.mcp, "repl_json", AsyncMock(return_value=info)), patch.object(
                    Path, "replace", autospec=True, side_effect=at_publish) as publish:
                try:
                    if fail:
                        with self.assertRaisesRegex(OSError, "publication unavailable"):
                            await browser._capture(tab, destination, False, 62, {})
                    else:
                        await browser._capture(tab, destination, False, 62, {})
                    publish.assert_called_once()
                finally:
                    browser._page_titles.pop(tab, None)
            current, alternate = (old_frame, new_frame) if fail else (new_frame, old_frame)
            self.assertEqual(destination.read_bytes(), current)
            self.assertFalse(artifact.exists())
            self.assertEqual(list(self.root.glob(".preview.jpg.*.tmp")), [])
            with patch.object(browser, "screenshot", AsyncMock(return_value=(destination, {}))):
                response = await server.api_tab_shot(tab, full=False, q=62, fresh=False, session=None, all=False)
            artifact.write_bytes(alternate)
            sent = []

            async def send(message):
                sent.append(message)
                if message["type"] == "http.response.start":
                    artifact.replace(destination)

            await response({"type": "http", "method": "GET", "headers": []}, AsyncMock(), send)
            self.assertEqual(int(dict(sent[0]["headers"])[b"content-length"]), len(current))
            self.assertEqual(b"".join(event.get("body", b"") for event in sent[1:]), current)
            self.assertEqual(destination.read_bytes(), alternate)

        await self.check_async([ASCII, WORD, WORD, ints(3, 300), bools()], property_under_test)

    async def test_queued_edits_survive_an_inflight_snapshot_and_failed_steer(self):
        path = self.root / "followups.json"

        async def property_under_test(sid, label, suffix, paused):
            path.unlink(missing_ok=True)
            native = ControlledNativeQueue()
            native.steer = AsyncMock(return_value=False)
            queue = followups.FollowupQueue(path, AsyncMock(return_value=True), AsyncMock(return_value=True),
                                            AsyncMock(), native)
            await queue.enqueue(sid, message("item", label))
            native.should_block_list = True
            sync = asyncio.create_task(queue._sync_native(sid))
            await native.list_started.wait()
            updated = label + suffix
            edit = asyncio.create_task(queue.edit(sid, "item", {"prompt": updated}, paused))
            await asyncio.sleep(0)
            native.list_release.set()
            await asyncio.gather(sync, edit)
            state = await queue.get(sid)
            self.assertEqual([(entry["id"], entry["prompt"]) for entry in state["items"]], [("item", updated)])
            self.assertIs(state["items"][0]["isEditing"], paused)
            result = await queue.steer(sid, "item", AsyncMock(return_value=False))
            self.assertEqual([(entry["id"], entry["prompt"]) for entry in result["items"]], [("item", updated)])
            self.assertFalse(result["items"][0]["isEditing"])
            native.steer.assert_awaited_once()

        await self.check_async([session_ids(), WORD, WORD, bools()], property_under_test)

    def test_ota_pins_origin_and_rehashes_replaced_and_rewritten_files(self):
        ipa = self.root / "sample.ipa"
        other = self.root / "replacement.ipa"

        def digest():
            with ipa.open("rb") as stream:
                return ota._digest(stream, os.fstat(stream.fileno()))

        def property_under_test(value, port, suffix):
            slug = hashlib.sha256(value.encode()).hexdigest()[:32]
            valid = f"https://installer.example:{port}"
            with patch.object(config, "PUBLIC_ORIGIN", valid):
                self.assertEqual(ota._base_url(slug), f"{valid}/ota/{slug}")
            with patch.object(config, "PUBLIC_ORIGIN", f"{valid}{suffix}"):
                with self.assertRaises(HTTPException) as result:
                    ota._base_url(slug)
                self.assertEqual(result.exception.status_code, 503)
            raw = value.encode()
            ipa.write_bytes(b"a" + raw)
            before = ipa.stat()
            self.assertEqual(digest(), hashlib.sha256(b"a" + raw).hexdigest())
            other.write_bytes(b"b" + raw)
            os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
            other.replace(ipa)
            self.assertEqual(digest(), hashlib.sha256(b"b" + raw).hexdigest())
            ipa.write_bytes(b"c" + raw)
            os.utime(ipa, ns=(before.st_atime_ns, before.st_mtime_ns + 100_000))
            self.assertEqual(digest(), hashlib.sha256(b"c" + raw).hexdigest())

        with patch.dict(ota._digests, clear=True):
            self.check([WORD, ints(1024, 65535), sampled_from(["/private", "?param", "#fragment", "@other.test"])],
                       property_under_test)

    async def test_web_push_payload_budget_and_subscription_destination(self):
        store = web_push.WebPushStore(self.root / "push")
        record = subscription()
        store.subscribe(web_push.validate_subscription(record))

        async def property_under_test(sid, word, count, host):
            target = f"https://{host}/{sid}"
            modified = {**record, "subscription": {**record["subscription"], "endpoint": target}}
            with self.assertRaisesRegex(ValueError, web_push.INVALID_SUBSCRIPTION):
                web_push.validate_subscription(modified)
            awaitable = store.complete(sid, sid, text=word * count, title=word, has_error=False)
            with patch.object(web_push, "webpush", return_value=SimpleNamespace(status_code=201)) as send:
                await awaitable
                send.assert_called_once()
            sent = send.call_args.kwargs
            self.assertEqual(sent["subscription_info"]["endpoint"], record["subscription"]["endpoint"])
            payload = sent["data"]
            self.assertLessEqual(len(payload.encode("utf-8")), 3993)
            notice = json.loads(payload)
            body = notice["notification"]["body"]
            if body != word * count:
                self.assertTrue(body.endswith("…"))
                self.assertTrue((word * count).startswith(body[:-1]))

        await self.check_async([session_ids(), WORD, ints(5, 1400),
                                sampled_from(["127.0.0.1", "web.push.apple.com.other.test", "web.push.apple.com:9999"])],
                               property_under_test)

    async def test_package_download_serves_one_complete_pinned_build_for_all_range_headers(self):
        body = b"sample pinned package content"
        slug = test_ota.OtaTests.publish(self, "current", body)

        async def property_under_test(start, stop, form):
            headers = {"Range": form.format(start=start, stop=stop)}
            response = await client.get(f"/ota/{slug}/Aside.ipa", headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("content-range", response.headers)
            self.assertEqual(response.content, body)

        with patch.object(config, "OTA_DIR", self.root):
            async with support.api_client() as client:
                await self.check_async([ints(0, len(body) * 2), ints(0, len(body) * 2),
                                        sampled_from(["bytes={start}-{stop}", "bytes={start}-", "bytes=-{stop}",
                                                      "bytes={start}-{stop},0-2", "broken"])], property_under_test)

    async def test_finished_turn_delivers_push_without_a_socket_subscriber(self):
        async def property_under_test(sid, title, body, outcome):
            run = SimpleNamespace(session_id=sid, stream_id="run-" + sid, running=False,
                                  is_aborted=outcome == "aborted", stream_complete=True,
                                  stream_snapshot={"text": body, "done": True}, output=body,
                                  exit_code=int(outcome == "error"), error=None)
            hub = server.Hub()
            push = AsyncMock()
            self.native_call.side_effect = None
            self.native_call.return_value = {"id": sid, "title": title}
            with (patch.object(config, "JSONL_POLL_SEC", 0), patch.object(config, "WEB_PUSH", True),
                  patch.object(server, "push_ntfy", AsyncMock()),
                  patch.object(server.log, "level", logging.ERROR),
                  patch.object(server.push_notifications, "complete", push)):
                await hub.watch_run(run)
            if outcome == "aborted":
                push.assert_not_awaited()
            else:
                push.assert_awaited_once_with(sid, run.stream_id, text=body, title=title,
                                              has_error=outcome == "error")

        await self.check_async([session_ids(), WORD, WORD, sampled_from(["success", "error", "aborted"])],
                               property_under_test)

    async def test_native_session_fanout_cancels_and_joins_every_pending_sibling(self):
        async def property_under_test(sid, brief, selected):
            procedures = ["children", "sessions.files.list", "sessions.listPreviewItems"]
            if not brief:
                procedures += ["sessions.listRuns", "sessions.messageRows"]
            failing = procedures[selected % len(procedures)]
            all_started = asyncio.Event()
            started = set()
            finalized = set()

            async def fanout(procedure):
                started.add(procedure)
                if len(started) == len(procedures):
                    all_started.set()
                try:
                    await all_started.wait()
                    if procedure == failing:
                        raise HTTPException(502, "generated native failure")
                    await asyncio.Future()
                finally:
                    finalized.add(procedure)

            async def call(procedure, value, **kwargs):
                if procedure == "sessions.get":
                    return {"id": sid}
                return await fanout(procedure)

            with (patch.object(native_sessions, "_call", call),
                  patch.object(sessions, "native_child_sessions", lambda _: fanout("children"))):
                with self.assertRaisesRegex(HTTPException, "generated native failure"):
                    await asyncio.wait_for(native_sessions.get_native_session(sid, brief=brief), 1)
            self.assertEqual(finalized, set(procedures))

        await self.check_async([session_ids(), bools(), ints(0, 4)], property_under_test)

    async def test_daemon_retry_reuses_a_credential_refreshed_during_a_request(self):
        async def property_under_test(value, mutation, refreshed_during_request):
            client = daemon.DaemonClient()
            requests = []
            authorizations = []
            client._token = "fixture-initial"

            async def authorize():
                if not client._token:
                    authorizations.append("refreshed")
                    client._token = "fixture-refreshed"

            async def respond(request):
                requests.append(request)
                if len(requests) == 1:
                    if refreshed_during_request:
                        client._token = "fixture-concurrent"
                    return httpx.Response(401)
                return httpx.Response(200, json={"result": value})

            transport = httpx.MockTransport(respond)
            async_client = httpx.AsyncClient
            with (patch.object(client, "_authorize", authorize),
                  patch.object(daemon.httpx, "AsyncClient", lambda **kwargs: async_client(transport=transport, **kwargs))):
                answer = await client.request("/fixture", {"value": value}, mutation=mutation)
            expected = "fixture-concurrent" if refreshed_during_request else "fixture-refreshed"
            self.assertEqual(answer, {"result": value})
            self.assertEqual(client._token, expected)
            self.assertEqual(authorizations, [] if refreshed_during_request else ["refreshed"])
            self.assertEqual([request.headers["Authorization"].split()[-1] for request in requests],
                             ["fixture-initial", expected])
            self.assertEqual([request.method for request in requests], ["POST" if mutation else "GET"] * 2)

        await self.check_async([WORD, bools(), bools()], property_under_test)

    async def test_failed_abort_preserves_run_state_even_when_the_process_exits(self):
        async def property_under_test(sid, stamp, exits):
            process = SimpleNamespace(pid=123, terminate=Mock())
            run = runner.Run(sid, "prompt", process, -1, "fixture.log")

            async def stop(_):
                if exits:
                    run.finished_at = stamp
                return False

            with (patch.object(runner, "_runs", {sid: run}), patch.object(runner, "stop_session", stop),
                  patch.object(runner.os, "getpgid") as getpgid):
                self.assertFalse(await runner.abort(sid))
                self.assertIs(runner.get_run(sid), run)
                self.assertFalse(run.is_aborted)
                self.assertIs(run.running, not exits)
                process.terminate.assert_not_called()
                getpgid.assert_not_called()

        await self.check_async([session_ids(), ints(1, 100000), bools()], property_under_test)

    def test_phone_photos_convert_before_storage_and_failed_conversion_leaves_no_upload(self):
        def property_under_test(brand, name, suffix, status, output):
            original = ftyp(brand, b"mif1") + suffix.encode()
            converted = b"\xff\xd8\xff\xe0" + suffix.encode()

            def sips(arguments, **kwargs):
                self.assertEqual(arguments[:9], ["/usr/bin/sips", "-s", "format", "jpeg", "-s",
                                                  "formatOptions", "85", "-Z", "1600"])
                self.assertEqual(Path(arguments[9]).read_bytes(), original)
                if output:
                    Path(arguments[-1]).write_bytes(converted)
                return SimpleNamespace(returncode=status, stderr=b"test converter message")

            with (
                tempfile.TemporaryDirectory(dir=self.root) as root,
                patch.object(config, "UPLOAD_DIR", Path(root)),
                patch.object(uploads.subprocess, "run", sips),
            ):
                if status or not output:
                    with self.assertRaisesRegex(ValueError, "Could not convert"):
                        uploads.save(original, name + ".heic")
                    self.assertEqual(list(Path(root).iterdir()), [])
                else:
                    saved = uploads.save(original, name + ".heic")
                    self.assertEqual(saved["name"], name + ".jpg")
                    self.assertEqual(saved["mime"], "image/jpeg")
                    self.assertEqual(saved["bytes"], len(converted))
                    self.assertEqual(uploads.path_of(saved["id"]).read_bytes(), converted)

        self.check([sampled_from([b"heic", b"heix", b"mif1"]), ASCII, WORD, ints(0, 1), bools()],
                   property_under_test)

    async def test_native_session_update_validates_all_fields_before_mutation(self):
        async def property_under_test(sid, title, pinned, invalid):
            self.native_call.reset_mock()
            self.native_call.side_effect = None
            self.native_call.return_value = {"id": sid}
            with self.assertRaises(HTTPException) as result:
                await native_sessions.update_native_session(sid, {"title": title, "pinned": pinned, **invalid})
            self.assertEqual(result.exception.status_code, 400)
            self.assertEqual([call.args[0] for call in self.native_call.await_args_list], ["sessions.get"])
            await native_sessions.update_native_session(sid, {"title": " " + title + " ", "pinned": pinned})
            self.assertEqual(self.native_call.await_args.args[0], "sessions.update")
            self.assertEqual(self.native_call.await_args.args[1]["title"], title)
            self.assertIs(self.native_call.await_args.args[1]["pinned"], pinned)

        await self.check_async([session_ids(), WORD, bools(), sampled_from([
            {"projectId": ""}, {"projectId": 10}, {"title": "  "}, {"pinned": "false"},
        ])], property_under_test)

    async def test_skills_fall_back_to_disk_when_native_procedure_is_missing(self):
        skill = self.root / "user" / "sample" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        request = httpx.Request("GET", "http://isolated-tests.local/trpc/skills")
        response = httpx.Response(404, text="No procedure", request=request)
        self.native_call.side_effect = httpx.HTTPStatusError("Unsupported", request=request, response=response)

        async def property_under_test(name, description, body):
            skill.write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}\n")
            with patch.object(native_workspace, "_skills_root", return_value=self.root):
                catalog = await native_workspace._list_skills_for_settings()
                self.assertEqual([(entry["name"], entry["description"]) for entry in catalog], [(name, description)])
                restored = await native_workspace._read_skill_definition(None, "user/sample/SKILL.md")
                self.assertIn(body, restored["content"])

        await self.check_async([ASCII, WORD, WORD], property_under_test)

    async def test_workspace_concurrent_writes_preserve_fields_and_reject_invalid_history_targets(self):
        async def property_under_test(enabled, retention, typed, tool, policy, boundary, malformed):
            state = {"memory": {}, "contextAwareness": {}, "permission": {"rules": {"default": "ask"}}}
            history = []

            async def rpc(procedure, value, *, mutation=False):
                if procedure == "settings.getAll":
                    snapshot = {key: item.copy() for key, item in state.items()}
                    await asyncio.sleep(0)
                    return snapshot
                if procedure == "settings.set":
                    self.assertTrue(mutation)
                    await asyncio.sleep(0)
                    state[value["key"]] = value["value"]
                    return {"ok": True}
                self.assertEqual(procedure, "contextAwareness.clear")
                self.assertTrue(mutation)
                history.append(value["target"])
                return {"ok": True}

            self.native_call.side_effect = rpc
            with patch.object(native_workspace, "PREFERENCE_WRITE_LOCK", asyncio.Lock()):
                await asyncio.gather(
                    native_workspace.update_memory_preferences({"enabled": enabled}),
                    native_workspace.update_memory_preferences({"episodicRetentionDays": retention}),
                    native_workspace.update_context_awareness({"captureTypedText": typed}),
                    native_workspace.update_context_awareness({"retentionDays": retention}),
                    native_workspace.update_tool_permission({"tool": "a-" + tool, "policy": policy}),
                    native_workspace.update_tool_permission({"tool": "b-" + tool, "policy": "ask"}),
                )
            self.assertEqual(state["memory"], {"enabled": enabled, "episodicRetentionDays": retention})
            self.assertEqual(state["contextAwareness"], {"captureTypedText": typed, "retentionDays": retention})
            rules = state["permission"]["rules"]
            self.assertEqual(rules["default"], "ask")
            self.assertEqual(
                {item["tool"]: group for group in ("ask", "allow", "deny") for item in rules[group]},
                {"a-" + tool: policy, "b-" + tool: "ask"},
            )
            target = {"kind": "timeRange", "from": boundary, "to": boundary + 1}
            for invalid in ({"kind": malformed}, {"kind": "timeRange", "from": boundary}):
                with self.assertRaises(HTTPException) as rejection:
                    await native_workspace.clear_context_history({"target": invalid})
                self.assertEqual(rejection.exception.status_code, 400)
            self.assertEqual(history, [])
            await native_workspace.clear_context_history({"target": target})
            self.assertEqual(history, [target])

        await self.check_async([
            bools(), ints(1, 100), bools(), ASCII, sampled_from(["allow", "ask", "deny"]),
            ints(0, 100_000), sampled_from([[], {}, 0, None, "unsupported"]),
        ], property_under_test)

    async def test_canceling_a_turn_before_spawn_cleans_its_unpublished_stream_log(self):
        async def property_under_test(id, prompt, resuming, cancel_during_spawn):
            entered = asyncio.Event()
            spawn_args = []

            async def list_session_ids():
                if not cancel_during_spawn:
                    entered.set()
                    await asyncio.Future()
                return []

            async def repair_binding(_session):
                if not cancel_during_spawn:
                    entered.set()
                    await asyncio.Future()

            async def spawn(args):
                spawn_args.append(args)
                entered.set()
                await asyncio.Future()

            directory = str(self.root)
            with (
                patch.object(runner.tempfile, "tempdir", directory),
                patch.object(runner, "list_session_ids", list_session_ids),
                patch.object(runner, "repair_browser_binding", repair_binding),
                patch.object(runner, "_spawn", spawn),
                patch.object(sessions, "load_messages", AsyncMock(return_value=([], 0))),
                patch.object(daemondb, "has_row", return_value=True),
            ):
                before = set(self.root.glob("aside-relay-stream-*.jsonl"))
                start = runner.continue_run(id, prompt) if resuming else runner.start_run(prompt)
                task = asyncio.create_task(start)
                try:
                    await asyncio.wait_for(entered.wait(), timeout=1)
                    if cancel_during_spawn:
                        self.assertEqual(len(spawn_args), 1)
                        self.assertTrue(Path(spawn_args[0][1]).is_file())
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                self.assertEqual(set(self.root.glob("aside-relay-stream-*.jsonl")), before)
                self.assertIsNone(runner.get_run(id))

        await self.check_async([session_ids(), WORD, bools(), bools()], property_under_test)

    async def test_browser_binding_recovers_only_default_public_windows_and_closes_resolver(self):
        async def property_under_test(id, current, other, state, available):
            current, other = current + 1, current + other + 2
            profile = "profile-" + id
            candidate = {"profileId": profile, "browserMode": "default", "windowId": other, "anchorTargetId": "tab-" + id}
            initial = {"profileId": profile, "browserMode": "incognito" if state == "incognito" else "default", "windowId": current}
            actions = []

            async def rpc(procedure, value, *, mutation=False):
                actions.append((procedure, value, mutation))
                if procedure == "sessions.get":
                    if value["sessionId"] == id:
                        return {} if state == "missing" else {"browserBinding": initial}
                    self.assertEqual(value["sessionId"], "resolver-session")
                    return {"browserBinding": initial}
                if procedure == "cli.replStart":
                    return {"id": "resolver"}
                if procedure == "cli.replRun":
                    return {"content": [{"type": "text", "text": '"resolver-session"'}]}
                return {}

            async def extension(procedure, _value, route):
                self.assertEqual(route, {"profileId": profile, "browserMode": "default"})
                if procedure == "Aside.callExtensionMV3Api":
                    return [{"id": current + 1 if state == "closed" else current, "incognito": state == "private"}]
                self.assertEqual(procedure, "Aside.resolveBindingWindow")
                return {"status": "ok", **candidate} if available else {"status": "missing"}

            self.native_call.side_effect = rpc
            self.extension_call.side_effect = extension
            needs_repair = state in ("missing", "private", "closed")
            if needs_repair and not available:
                with self.assertRaises(ConnectionError):
                    await daemon.repair_browser_binding(id)
            else:
                await daemon.repair_browser_binding(id)
            writes = [(value["sessionId"], value["browserBinding"], mutation) for action, value, mutation in actions if action == "sessions.update"]
            self.assertEqual(writes, [(id, candidate, True)] if needs_repair and available else [])
            self.assertEqual([value["id"] for action, value, _ in actions if action == "cli.replClose"],
                             ["resolver"] if state == "missing" else [])

        await self.check_async([
            session_ids(), ints(0, 128), ints(0, 128), sampled_from(["live", "missing", "private", "closed", "incognito"]), bools(),
        ], property_under_test)

    async def test_browser_lists_only_owned_live_tabs_and_scopes_the_cache(self):
        async def property_under_test(id, names, active_missing):
            ids = [f"{index}-{name}" for index, name in enumerate(names, 1)]
            target = dict(zip(("shared", "blank", "other", "active", "internal"), ids[2:], strict=True))
            tabs = [{"targetId": target[kind], "title": kind, "url": "https://example.test/" + kind,
                     "windowId": 2 if kind == "other" else 1, "index": index, "active": kind == "other"}
                    for index, kind in enumerate(["shared", "blank", "other", "active", "internal"])]
            tabs += [{"targetId": ids[index], "title": f"Chat {index}", "url": f"https://example.test/{index}",
                      "windowId": 1, "index": index + 10, "active": False} for index in range(2)]
            next(tab for tab in tabs if tab["targetId"] == target["internal"])["url"] = "chrome://settings/"
            active = target["active"] if active_missing else ids[0]
            owned = [{"targetId": ids[index], "ownership": "owned", "url": f"https://example.test/{index}",
                      "createdAt": f"2026-01-0{index + 1}"} for index in range(2)]
            owned += [{"targetId": target["shared"], "ownership": "shared", "url": "https://example.test/"},
                      {"targetId": target["blank"], "ownership": "owned", "url": "about:blank"}]

            async def rpc(procedure, value):
                self.assertEqual(value["sessionId"], id)
                if procedure == "sessions.get":
                    return {"browserBinding": {"windowId": 1}, "activeTabTargetId": active}
                self.assertEqual(procedure, "sessions.tabs.list")
                return owned

            async def repl(_code, **_kwargs):
                return [tab.copy() for tab in tabs]

            self.native_call.side_effect = rpc
            with patch.object(browser.mcp, "repl_json", repl), patch.object(browser, "_tabs_cache", None):
                visible = await browser.list_tabs(session_id=id)
                all_tabs = await browser.list_tabs(session_id=id, show_all=True)
                self.assertEqual(await browser.list_tabs(session_id=id), visible)
            self.assertEqual([tab["targetId"] for tab in visible], [ids[1], ids[0]] + ([active] if active_missing else []))
            self.assertEqual([tab["targetId"] for tab in visible if tab["active"]], [active])
            self.assertEqual([tab["targetId"] for tab in all_tabs if tab["targetId"] not in ids[:2]],
                             [target[kind] for kind in ("shared", "blank", "active")])

        await self.check_async([session_ids(), lists(ASCII, 7, 7), bools()], property_under_test)

    async def test_browser_close_reports_if_the_target_remains_open(self):
        async def property_under_test(session, target, window, remains_open, all_tabs):
            tab = {"targetId": target, "url": "https://example.test/" + target, "windowId": window}
            other = {**tab, "targetId": target + "-other"}
            extension = AsyncMock(return_value={"ok": True})

            async def list_tabs(*, force, session_id, show_all):
                self.assertEqual((session_id, show_all), (session, all_tabs))
                return [other, tab] if not force or remains_open else [other]

            with (patch.object(browser, "list_tabs", list_tabs),
                  patch.object(browser, "_close_locks", {}),
                  patch.object(browser.daemon, "call", AsyncMock(return_value={"browserBinding": {"windowId": window + 1}})),
                  patch.object(browser.daemon, "extension", extension),
                  patch.object(daemondb, "browser_targets", return_value=([], other["targetId"]))):
                async with support.api_client() as client:
                    response = await client.delete(f"/api/tabs/{target}", params={"session": session, "all": all_tabs})
            extension.assert_awaited_once_with("Aside.controlTab", {"action": "close", "targetId": target, "url": tab["url"]},
                                              {"windowId": window})
            self.assertEqual(
                (response.status_code, response.json()),
                (422, {"error": "tab_not_closable", "targetId": target}) if remains_open else (200, {"ok": True}),
            )

        await self.check_async([session_ids(), ASCII, ints(1, 200), bools(), bools()], property_under_test)
