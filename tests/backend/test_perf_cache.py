"""Exercise read caching, pooled requests, and freshness through relay entry points."""
from tests.backend import support

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx

import config
import native_workspace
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


class RelayReadCacheTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(config, "ASIDE_USER_DIR", self.root))
        self.enterContext(patch.object(config, "SESSIONS_DIR", self.root / "sessions"))
        self.addCleanup(sessions.invalidate_index)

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

    async def _workspace_with_skill_fallback(self, procedure, value, *, mutation=False):
        if procedure == "projects.listSkillsForSettings":
            raise native_workspace.HTTPException(501)
        return {} if procedure == "settings.getAll" else []
