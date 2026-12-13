"""Regression tests for bridge readiness and runtime health."""
import asyncio
import sys
import time
from unittest.mock import AsyncMock, Mock, call, patch

from tests.backend import support

import mcp_client
import server


class HealthAndMCPTests(support.IsolatedBackendTest):
    async def test_failed_probe_is_reaped_and_next_ensure_starts_a_ready_process(self):
        client = mcp_client.MCPClient()
        self.addAsyncCleanup(client.close)
        fixture = self.root / "aside"
        fixture.write_text(f"#!{sys.executable}\n" + """import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if "id" in msg:
        result = {"content": [{"type": "text", "text": "/session"}]}
        print(json.dumps({"id": msg["id"], "result": result}), flush=True)
""")
        fixture.chmod(0o700)
        with patch.object(mcp_client.config, "ASIDE_BIN", str(fixture)):
            async def fail_probe(*args, **kwargs):
                self.assertTrue(client.alive)
                self.assertFalse(client.ready)
                raise mcp_client.ReplError("probe failed")

            with patch.object(client, "_raw_repl", side_effect=fail_probe):
                with self.assertRaisesRegex(mcp_client.ReplError, "probe failed"):
                    await client._spawn()
            self.assertIsNone(client._proc)
            self.assertFalse(client.alive)
            self.assertFalse(client.ready)
            self.assertIsNone(client.session_pwd)
            probe_started = asyncio.Event()
            resume_probe = asyncio.Event()
            raw_repl = client._raw_repl

            async def delayed_probe(*args, **kwargs):
                probe_started.set()
                await resume_probe.wait()
                return await raw_repl(*args, **kwargs)

            with patch.object(client, "_raw_repl", side_effect=delayed_probe) as probe:
                first = asyncio.create_task(client.ensure())
                await asyncio.wait_for(probe_started.wait(), 2)
                second = asyncio.create_task(client.ensure())
                await asyncio.sleep(0)
                waiting = not second.done()
                resume_probe.set()
                await asyncio.gather(first, second)
                self.assertTrue(waiting)
                probe.assert_awaited_once()
            self.assertTrue(client.ready)
            self.assertEqual(client.session_pwd, "/session")
            client._proc.kill()
            await asyncio.wait_for(client._reader_task, 2)
            self.assertFalse(client.ready)
            self.assertIsNone(client.session_pwd)

    async def test_warmup_caps_backoff_and_logs_each_error_change_then_recovery(self):
        client = Mock(ready=False)
        errors = iter(["offline", "offline", "starting", "starting", "starting"])

        async def ensure():
            error = next(errors, None)
            if error:
                raise RuntimeError(error)
            client.ready = True

        client.ensure = ensure
        with patch.object(server, "mcp", client), patch.object(asyncio, "sleep", new_callable=AsyncMock) as sleep:
            with self.assertLogs(server.log, level="INFO") as logs:
                await server._warm_mcp()
        self.assertEqual(sleep.await_args_list, [call(n) for n in (5, 10, 20, 30, 30)])
        self.assertEqual([r.getMessage() for r in logs.records], [
            "mcp warmup failed: offline", "mcp warmup failed: starting", "mcp warmup recovered",
        ])

    async def test_shutdown_awaits_warmup_cancellation_before_closing_mcp(self):
        started = asyncio.Event()
        client = Mock(ready=False, close=AsyncMock())

        async def ensure():
            started.set()
            await asyncio.Future()

        client.ensure = ensure
        with (patch.object(server, "mcp", client), patch.object(server, "followup_queue"),
              patch.object(server, "turn_watcher"), patch.object(server, "apns_sender"),
              patch.object(server, "_http", None), patch.object(server, "_warm_task", None)):
            server.followup_queue.close = AsyncMock()
            server.turn_watcher.stop = AsyncMock()
            server.apns_sender.close = AsyncMock()
            await server._startup()
            task = server._warm_task
            await asyncio.wait_for(started.wait(), 2)
            client.close.side_effect = lambda: self.assertTrue(task.cancelled())
            await server._shutdown()
            client.close.assert_awaited_once()
            self.assertIsNone(server._warm_task)

    async def test_health_answers_inside_watchdog_window_without_blocking_the_loop(self):
        def slow_pgrep(*args, **kwargs):
            time.sleep(0.5)
            return Mock(returncode=0)

        async def hung_daemon(*args, **kwargs):
            await asyncio.sleep(30)

        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        client = Mock(alive=True, ready=True, session_pwd=None, restarts=0, last_ok=1)
        with patch.object(server, "mcp", client), patch.object(server.subprocess, "run", slow_pgrep), \
                patch.object(server, "HEALTH_DAEMON_TIMEOUT", 0.3), \
                patch.object(server, "_http", Mock(get=hung_daemon)):
            ticking = asyncio.create_task(ticker())
            started = time.perf_counter()
            health = await server.health()
            elapsed = time.perf_counter() - started
            ticking.cancel()
        self.assertIs(health["asideApp"], True)
        self.assertIn("error", health["daemon"])
        self.assertLess(elapsed, 1.5)
        self.assertGreater(ticks, 20)

    async def test_health_reports_runtime_files_and_mcp_readiness(self):
        missing = str(self.root / "deleted")
        client = Mock(alive=True, ready=False, session_pwd=None, restarts=0, last_ok=0)
        with patch.object(server, "mcp", client), patch.object(server, "_aside_app_running", return_value=True):
            async with support.api_client() as api:
                health = (await api.get("/api/health")).json()
                self.assertIs(health["ok"], True)
                self.assertIs(health["runtimeOk"], True)
                self.assertIs(health["mcp"]["ready"], False)
                client.ready = True
                self.enterContext(patch.object(sys, "base_executable", None, create=True))
                for module, name in [(sys, "base_prefix"), (server.os, "__file__"),
                                     (sys, "base_executable"), (sys, "_base_executable")]:
                    with self.subTest(name=name), patch.object(module, name, missing, create=True):
                        health = (await api.get("/api/health")).json()
                        self.assertIs(health["ok"], True)
                        self.assertIs(health["runtimeOk"], False)
                        self.assertIs(health["mcp"]["ready"], True)
