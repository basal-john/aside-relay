"""Exercise read caching, pooled requests, and freshness through relay entry points."""
from tests.backend import support

import asyncio
import datetime
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

import config
import native_workspace
import runner
import sessions
from daemon import DaemonClient
from perf_cache import AsyncCache


class CacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_ttl_starts_after_load_and_lru_evicts_the_oldest_access(self):
        cache = AsyncCache(ttl=2, maxsize=2)
        load = AsyncMock(side_effect=range(5))
        with patch("perf_cache.monotonic", new=lambda: now):
            now = 10
            self.assertEqual(await cache.get("a", load), 0)
            self.assertEqual(await cache.get("b", load), 1)
            now = 11
            self.assertEqual(await cache.get("a", load), 0)
            self.assertEqual(await cache.get("c", load), 2)
            self.assertEqual(await cache.get("b", load), 3)
            now = 13
            self.assertEqual(await cache.get("b", load), 4)

    async def test_ten_waiters_share_a_load_even_if_first_waiter_is_cancelled(self):
        cache = AsyncCache(ttl=2, maxsize=4)
        started = asyncio.Event()
        release = asyncio.Event()

        async def upstream():
            started.set()
            await release.wait()
            return "shared result"

        load = AsyncMock(side_effect=upstream)
        waiters = [asyncio.create_task(cache.get("key", load)) for _ in range(10)]
        await started.wait()
        waiters[0].cancel()
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await waiters[0]
        self.assertEqual(await asyncio.gather(*waiters[1:]), ["shared result"] * 9)
        load.assert_awaited_once()

    async def test_invalidation_detaches_in_flight_value_and_preserves_sibling(self):
        cache = AsyncCache(ttl=30, maxsize=4)
        started = asyncio.Event()
        release = asyncio.Event()

        async def old():
            started.set()
            await release.wait()
            return "old"

        previous = asyncio.create_task(cache.get(("session", 1), old))
        await started.wait()
        load = AsyncMock(return_value="new")
        await cache.get(("project", 1), load)
        cache.invalidate_prefix(("session",))
        self.assertEqual(await cache.get(("session", 1), load), "new")
        release.set()
        self.assertEqual(await previous, "old")
        self.assertEqual(await cache.get(("session", 1), old), "new")
        cache.invalidate(("project", 1))
        self.assertEqual(await cache.get(("project", 1), load), "new")
        self.assertEqual(load.await_count, 3)

    async def test_failure_does_not_cache_an_exception(self):
        cache = AsyncCache(ttl=2, maxsize=4)
        load = AsyncMock(side_effect=[RuntimeError("upstream"), "retried"])
        with self.assertRaisesRegex(RuntimeError, "upstream"):
            await cache.get("key", load)
        self.assertEqual(await cache.get("key", load), "retried")


class EventLoopTests(unittest.TestCase):
    def test_pool_closes_at_loop_shutdown_and_reopens_on_fresh_loops(self):
        client = DaemonClient()
        client._token, client._expires = "test-token", float("inf")
        cache = AsyncCache(ttl=2, maxsize=4)
        clients = []
        real_async_client = httpx.AsyncClient

        def create_client(**kwargs):
            transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True}))
            pooled = real_async_client(transport=transport, **kwargs)
            clients.append(pooled)
            return pooled

        async def read(key):
            for _ in range(2):
                self.assertEqual(await client.request("/ping", {}), {"ok": True})
            return await cache.get(key, AsyncMock(return_value=key))

        with patch("daemon.httpx.AsyncClient", new=create_client):
            self.assertEqual(asyncio.run(read("first")), "first")
            self.assertTrue(clients[0].is_closed)
            self.assertEqual(asyncio.run(read("second")), "second")
            self.assertEqual(len(clients), 2)
            self.assertTrue(clients[1].is_closed)

    def test_concurrent_pool_open_and_close_share_one_client(self):
        created = []
        closed = []

        class YieldingClient(httpx.AsyncClient):
            def __init__(self, **options):
                super().__init__(**options)
                created.append(self)

            async def __aenter__(self):
                await asyncio.sleep(0)
                return await super().__aenter__()

            async def aclose(self):
                await asyncio.sleep(0)
                await super().aclose()
                closed.append(self)

        async def exercise():
            client = DaemonClient()
            first, second = await asyncio.gather(client._pool(), client._pool())
            self.assertIs(first, second)
            await asyncio.gather(client.aclose(), client.aclose())
            self.assertEqual(closed, [first[1]])
            next_pool = await client._pool()
            self.assertIsNot(first[1], next_pool[1])

        with patch("daemon.httpx.AsyncClient", YieldingClient):
            asyncio.run(exercise())
        self.assertEqual(created, closed)


class RelayReadCacheTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(config, "ASIDE_USER_DIR", self.root))
        self.enterContext(patch.object(config, "SESSIONS_DIR", self.root / "sessions"))
        self.addCleanup(sessions.invalidate_index)
        self.addCleanup(native_workspace._clear_disk_skills)

    async def test_runner_registers_a_new_resolved_conversation(self):
        session_id = support.SESSION_ID
        path = config.SESSIONS_DIR / f"created_{session_id}"
        proc = MagicMock(returncode=None)

        async def spawn(_args):
            path.mkdir(parents=True)
            return proc, -1

        with patch.object(runner, "list_session_ids", side_effect=[[], [session_id]]), \
                patch.object(runner, "_spawn", side_effect=spawn), \
                patch.object(runner, "_stream_log", return_value=str(self.root / "stream.log")), \
                patch.object(runner, "_drain", new_callable=AsyncMock), \
                patch.object(runner, "_tail_stream_log", new_callable=AsyncMock), \
                patch.object(runner, "_orphans", []), patch.object(runner, "_runs", {}), \
                patch("daemondb.persist"):
            run = await runner._start_run("Fixture prompt")
            self.assertIs(runner.get_run(session_id), run)
            self.assertEqual(sessions.session_dir(session_id), path)

    async def test_concurrent_list_pagination_and_mutation_invalidation(self):
        items = [{"id": f"session-{i}", "title": f"Title {i}"} for i in range(201)]
        items[-1]["pinned"] = True
        client = DaemonClient()

        async def request(path, value, *, mutation=False):
            await asyncio.sleep(0)
            if mutation:
                items[-1]["title"] = "Renamed"
                return {"result": {"data": {}}}
            page = items[value["cursor"]:value["cursor"] + value["limit"]]
            return {"result": {"data": [dict(item) for item in page]}}

        with patch.object(client, "request", new_callable=AsyncMock, side_effect=request) as rpc, \
                patch.object(sessions, "daemon", client):
            pages = await asyncio.gather(*(sessions.list_sessions(None, limit=1) for _ in range(10)))
            self.assertEqual(rpc.await_count, 2)
            self.assertTrue(all(page == pages[0] for page in pages))
            first = pages[0]
            self.assertEqual((first["total"], first["matched"]), (201, 201))
            self.assertEqual(first["items"][0]["id"], "session-200")
            second = await sessions.list_sessions(None, limit=1, cursor=first["nextCursor"])
            self.assertEqual(second["items"][0]["id"], "session-0")
            self.assertEqual(rpc.await_count, 2)
            await client.call("sessions.update", {}, mutation=True)
            changed = await sessions.list_sessions(None, limit=1)
            self.assertEqual(changed["items"][0]["title"], "Renamed")
            self.assertEqual(rpc.await_count, 5)

    async def test_transcript_tail_reuses_normalized_messages_and_detects_storage_write(self):
        wal = self.root / "bayside.sqlite-wal"

        def entry(text):
            return {"role": "assistant", "content": text}

        self.native_call.side_effect = None
        self.native_call.return_value = [entry("first"), entry("second")]
        full, _ = await sessions.load_messages(support.SESSION_ID)
        tail, _ = await sessions.load_messages(support.SESSION_ID, tail=1)
        self.assertEqual(tail, full[-1:])
        self.native_call.assert_awaited_once()

        wal.write_bytes(b"fixture commit")
        self.native_call.return_value = [entry("first"), entry("second"), entry("third")]
        tail, _ = await sessions.load_messages(support.SESSION_ID, tail=1)
        self.assertEqual(tail[0]["blocks"][0]["text"], "third")
        self.assertEqual(self.native_call.await_count, 2)

    async def test_transcript_cache_respects_a_replaced_loader(self):
        for text in ("before", "after"):
            with patch.object(sessions, "_daemon_transcript", new_callable=AsyncMock) as read:
                read.return_value = [{"role": "assistant", "content": text}]
                messages, _ = await sessions.load_messages(support.SESSION_ID)
                self.assertEqual(messages[0]["blocks"][0]["text"], text)
                read.assert_awaited_once()

    async def test_usage_route_coalesces_a_burst_and_keeps_sequential_reads_fresh(self):
        release = asyncio.Event()
        started = asyncio.Event()
        used = 10

        async def upstream(*_args):
            started.set()
            await release.wait()
            return {
                "providerId": "claude-code",
                "state": "active",
                "usage": {"windows": [{"id": "five_hour", "usedPercent": used, "resetsAt": 1794511799}]},
            }

        self.native_call.side_effect = upstream
        with patch("usage_routes._last_good", {}):
            async with support.api_client() as client:
                async def read():
                    response = await client.get("/api/usage", params={"provider": "claude-code"})
                    self.assertEqual(response.status_code, 200)
                    return response.json()["windows"][0]["usedPercent"]

                pending = asyncio.gather(*(read() for _ in range(10)))
                async with asyncio.timeout(2):
                    await started.wait()
                    release.set()
                    self.assertEqual(await pending, [10] * 10)
                self.native_call.assert_awaited_once()
                used = 26
                self.assertEqual(await read(), 26)
                self.assertEqual(self.native_call.await_count, 2)

    async def test_late_unauthorized_response_keeps_an_already_refreshed_token(self):
        client = DaemonClient()
        client._token = "old-token"
        both_started = asyncio.Event()
        retried = asyncio.Event()
        rejected = 0
        refreshes = 0

        async def send(request):
            nonlocal rejected
            if request.headers["Authorization"].endswith("old-token"):
                rejected += 1
                if rejected == 1:
                    await both_started.wait()
                else:
                    both_started.set()
                    await retried.wait()
                return httpx.Response(401)
            retried.set()
            return httpx.Response(200, json={"ok": True})

        async def authorize():
            nonlocal refreshes
            if not client._token:
                refreshes += 1
                client._token = "new-token"

        async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as http:
            with patch.object(client, "_authorize", side_effect=authorize), \
                    patch.object(client, "_pool", return_value=(None, http, None)):
                async with asyncio.timeout(2):
                    replies = await asyncio.gather(*(client.request("/ping", {}) for _ in range(2)))
        self.assertEqual(replies, [{"ok": True}, {"ok": True}])
        self.assertEqual(refreshes, 1)

    async def test_workspace_reads_refresh_after_native_mutation(self):
        projects = [{"id": "project-one", "name": "Before"}]

        async def dispatch(procedure, value, *, mutation=False):
            if mutation:
                projects[0]["name"] = value["name"]
                return projects[0]
            if procedure == "projects.list":
                return [dict(project) for project in projects]
            return {} if procedure == "settings.getAll" else []

        self.native_call.side_effect = dispatch
        self.assertEqual((await native_workspace.workspace())["sections"]["projects"], projects)
        self.assertEqual(await native_workspace.list_projects(), projects)
        calls = self.native_call.await_count
        await native_workspace.workspace()
        await native_workspace.list_projects()
        self.assertEqual(self.native_call.await_count, calls)
        await native_workspace.update_project("project-one", {"name": "After"})
        self.assertEqual((await native_workspace.workspace())["sections"]["projects"][0]["name"], "After")
        self.assertEqual((await native_workspace.list_projects())[0]["name"], "After")

    async def test_disk_skills_update_without_waiting_for_workspace_ttl(self):
        def write(path, name):
            path.write_text(f"---\nname: {name}\n---\nBody.\n", encoding="utf-8")

        self.native_call.side_effect = self._workspace_with_skill_fallback
        for group in ("user", "builtin", "builtin/site-specific"):
            with self.subTest(group=group):
                path = self.root / "skills" / group / "one" / "SKILL.md"
                path.parent.mkdir(parents=True)
                self.assertEqual(native_workspace._list_skills_from_disk(), [])
                write(path, "one")
                self.assertEqual((await native_workspace.workspace())["sections"]["skills"][0]["name"], "one")
                write(path, "two")
                self.assertEqual((await native_workspace.workspace())["sections"]["skills"][0]["name"], "two")
                path.unlink()
                self.assertEqual((await native_workspace.workspace())["sections"]["skills"], [])
                write(path, "three")
                self.assertEqual((await native_workspace.workspace())["sections"]["skills"][0]["name"], "three")
                renamed = path.parent.with_name("renamed")
                path.parent.rename(renamed)
                skills = (await native_workspace.workspace())["sections"]["skills"]
                self.assertEqual([skill["path"] for skill in skills], [f"{group}/renamed"])
                (renamed / path.name).unlink()
                renamed.rmdir()
                self.assertEqual((await native_workspace.workspace())["sections"]["skills"], [])

    async def test_disk_skills_track_symlink_targets_and_definitions_added_later(self):
        target = self.root / "external-skill"
        target.mkdir()
        skill = self.root / "skills" / "user" / "linked"
        skill.parent.mkdir(parents=True)
        skill.symlink_to(target, target_is_directory=True)
        self.assertEqual(native_workspace._list_skills_from_disk(), [])

        definition = target / "SKILL.md"
        definition.write_text("---\nname: original\n---\n", encoding="utf-8")
        self.assertEqual(native_workspace._list_skills_from_disk()[0]["name"], "original")

        replacement = target / "replacement.md"
        replacement.write_text("---\nname: replacement\n---\n", encoding="utf-8")
        replacement.replace(definition)
        self.assertEqual(native_workspace._list_skills_from_disk()[0]["name"], "replacement")

    @unittest.skipUnless(hasattr(native_workspace.select, "kqueue"), "macOS vnode watches required")
    async def test_disk_skill_watch_failure_keeps_mtime_checks_active(self):
        skill = self.root / "skills" / "user" / "local" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: original\n---\n", encoding="utf-8")
        with patch.object(native_workspace, "_SkillTreeWatch", side_effect=OSError) as watch:
            self.assertEqual(native_workspace._list_skills_from_disk()[0]["name"], "original")
            skill.write_text("---\nname: replaced\n---\n", encoding="utf-8")
            self.assertEqual(native_workspace._list_skills_from_disk()[0]["name"], "replaced")
            skill.unlink()
            self.assertEqual(native_workspace._list_skills_from_disk(), [])
            watch.assert_called_once()

    async def _workspace_with_skill_fallback(self, procedure, value, *, mutation=False):
        if procedure == "projects.listSkillsForSettings":
            raise native_workspace.HTTPException(501)
        return {} if procedure == "settings.getAll" else []


class SessionIndexRefreshTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sessions._index = []
        sessions._index_at = 0.0
        sessions._index_stamp = None
        sessions._index_refresh = None

    async def test_scan_started_before_invalidation_is_discarded_and_rerun(self):
        old_rows = [(1, "old", 1, None)]
        new_rows = [(2, "new", 1, None)]
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()
        results = iter([old_rows, new_rows])

        def scan():
            rows = next(results)
            if rows is old_rows:
                loop.call_soon_threadsafe(started.set)
                release.wait(5)
            return rows

        with patch("sessions._scan_index", side_effect=scan), patch("sessions._file_stamp", return_value=(1, 1)):
            waiter = asyncio.create_task(sessions._get_index_async())
            await started.wait()
            sessions.invalidate_index()
            release.set()
            self.assertEqual(await waiter, new_rows)
        self.assertEqual(sessions._index, new_rows)

    async def test_concurrent_callers_share_one_scan_off_the_loop(self):
        rows = [(1, "a", 1, None)]
        calls = []

        def scan():
            calls.append(1)
            time.sleep(0.2)
            return rows

        ticks = 0

        async def ticker():
            nonlocal ticks
            for _ in range(5):
                await asyncio.sleep(0.02)
                ticks += 1

        with patch("sessions._scan_index", side_effect=scan), patch("sessions._file_stamp", return_value=(1, 1)):
            results = await asyncio.gather(*(sessions._get_index_async() for _ in range(5)), ticker())
        self.assertEqual(len(calls), 1)
        self.assertEqual(ticks, 5)
        self.assertEqual(results[:5], [rows] * 5)


class DeadSessionFolderScanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(config, "SESSIONS_DIR", self.root))
        sessions._missing_transcripts.clear()
        self.today = datetime.date.today().isoformat()
        for name in ("2026-01-01_oldDead", f"{self.today}_newDead"):
            (self.root / name).mkdir()
        live = self.root / "2026-01-02_oldLive"
        live.mkdir()
        (live / "messages.jsonl").write_text('{"role": "user", "timestamp": 1.0}\n')
        self.clock = [time.time()]
        self.enterContext(patch.object(sessions.time, "time", lambda: self.clock[0]))

    def scan(self) -> tuple[list[str], list[str]]:
        probed = []
        real_lstat = os.lstat

        def lstat(path, *args, **kwargs):
            if str(path).endswith("messages.jsonl"):
                probed.append(Path(path).parent.name.split("_", 1)[1])
            return real_lstat(path, *args, **kwargs)

        with patch.object(sessions.os, "lstat", lstat):
            rows = sessions._scan_index()
        return [row[1] for row in rows], sorted(probed)

    def test_old_folder_without_transcript_is_skipped_until_its_recheck_is_due(self):
        rows, probed = self.scan()
        self.assertEqual(rows, ["oldLive"])
        self.assertEqual(probed, sorted(["oldDead", "newDead", "oldLive"]))

        self.clock[0] += 60
        rows, probed = self.scan()
        self.assertEqual(rows, ["oldLive"])
        self.assertEqual(probed, sorted(["newDead", "oldLive"]))

        self.clock[0] += sessions._MISSING_TRANSCRIPT_RECHECK_SEC
        _, probed = self.scan()
        self.assertIn("oldDead", probed)

    def test_recent_folder_that_gains_a_transcript_is_listed_on_the_next_scan(self):
        self.assertEqual(self.scan()[0], ["oldLive"])
        (self.root / f"{self.today}_newDead" / "messages.jsonl").write_text('{"role": "user", "timestamp": 2.0}\n')
        self.clock[0] += 1
        self.assertEqual(sorted(self.scan()[0]), ["newDead", "oldLive"])

    def test_removed_folder_is_forgotten(self):
        self.scan()
        (self.root / "2026-01-01_oldDead").rmdir()
        self.clock[0] += 1
        self.scan()
        self.assertNotIn("2026-01-01_oldDead", sessions._missing_transcripts)
