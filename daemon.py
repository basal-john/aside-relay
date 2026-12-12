"""Authenticated local daemon access through the installed, signed Aside CLI."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import time
from weakref import WeakSet

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

import config
from perf_cache import AsyncCache

ACCOUNT_ID = int(config.ASIDE_ACCOUNT.lstrip("u") or "0")
AUTH_CHALLENGE_PATH = "/auth/daemon/challenge"
AUTH_SESSION_PATH = "/auth/daemon/session"
_read_caches: WeakSet[AsyncCache] = WeakSet()


def register_read_cache(cache: AsyncCache) -> None:
    _read_caches.add(cache)


def invalidate_reads() -> None:
    for cache in list(_read_caches):
        cache.clear()


class DaemonClient:
    def __init__(self):
        self._token = ""
        self._expires = 0.0
        self._pools = {}

    async def _open_pool(self, loop):
        client = httpx.AsyncClient(
            timeout=45, limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )
        try:
            yield client, asyncio.Lock()
        finally:
            pool = self._pools.get(loop)
            if pool is not None and pool[1] is client:
                del self._pools[loop]
            await client.aclose()

    async def _pool(self):
        """Return the pool owned by this loop, closed by its async generator shutdown."""
        loop = asyncio.get_running_loop()
        pool = self._pools.get(loop)
        if pool is None:
            owner = self._open_pool(loop)
            client, lock = await anext(owner)
            pool = self._pools[loop] = (owner, client, lock)
        return pool

    async def aclose(self) -> None:
        """Close the current loop's pool explicitly."""
        pool = self._pools.pop(asyncio.get_running_loop(), None)
        if pool is not None:
            await pool[0].aclose()

    async def _authorize(self):
        _, _, lock = await self._pool()
        async with lock:
            if self._token and time.monotonic() < self._expires:
                return
            relay = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
            is_ready = asyncio.Event()
            challenge_id = None

            @relay.get(AUTH_CHALLENGE_PATH)
            async def challenge():
                nonlocal challenge_id
                async with httpx.AsyncClient(timeout=10) as client:
                    response = await client.get(config.DAEMON_URL + AUTH_CHALLENGE_PATH,
                                                params={"clientKind": "cli"})
                response.raise_for_status()
                value = response.json()
                challenge_id = value["challengeId"]
                return value

            @relay.post(AUTH_SESSION_PATH)
            async def authorize(request: Request):
                value = await request.json()
                if not isinstance(value, dict) or not challenge_id or value.get("challengeId") != challenge_id:
                    raise HTTPException(401)
                async with httpx.AsyncClient(timeout=10) as client:
                    response = await client.post(config.DAEMON_URL + AUTH_SESSION_PATH, json=value)
                if response.is_success:
                    credentials = response.json()
                    self._token = credentials["access_token"]
                    self._expires = time.monotonic() + credentials["expiresInSeconds"] - 10
                    is_ready.set()
                return JSONResponse(response.json(), status_code=response.status_code)

            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            sock.setblocking(False)
            server = uvicorn.Server(uvicorn.Config(relay, log_level="critical", access_log=False))
            task = asyncio.create_task(server.serve(sockets=[sock]))
            proc = None
            try:
                async with asyncio.timeout(20):
                    while not server.started:
                        if task.done():
                            await task
                            raise ConnectionError("Daemon authorization unavailable.")
                        await asyncio.sleep(.01)
                    proc = await asyncio.create_subprocess_exec(
                        config.ASIDE_BIN, "--host", "local", "session", "list",
                        *(["--account", config.ASIDE_ACCOUNT] if config.ASIDE_ACCOUNT else []),
                        env={**os.environ, "DAEMON_BASE_URL": f"http://127.0.0.1:{sock.getsockname()[1]}"},
                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    )
                    await is_ready.wait()
            finally:
                if proc and proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.terminate()
                if proc:
                    await proc.wait()
                server.should_exit = True
                await task
                sock.close()

    async def request(self, path: str, value: dict, *, mutation: bool = False):
        await self._authorize()
        _, client, _ = await self._pool()
        for attempt in range(2):
            request_token = self._token
            response = await client.request(
                "POST" if mutation else "GET", config.DAEMON_URL + path,
                headers={"Authorization": "AsideDaemonSessionToken " + request_token},
                **({"json": value} if mutation else {"params": {"input": json.dumps(value)}}),
            )
            if response.status_code != 401 or attempt:
                response.raise_for_status()
                return response.json()
            if self._token == request_token:
                self._token = ""
            await self._authorize()

    async def call(self, procedure: str, value: dict, *, mutation: bool = False):
        try:
            return (await self.request("/trpc/" + procedure, value, mutation=mutation))["result"]["data"]
        finally:
            if mutation:
                invalidate_reads()

    async def extension(self, method: str, params: dict, binding: dict):
        return await self.request("/extension-bridge/command", {
            "command": {"method": method, "params": params},
            "route": {"accountId": ACCOUNT_ID, **{key: binding[key] for key in
                     ("profileId", "browserMode", "windowId") if key in binding}},
        }, mutation=True)


daemon = DaemonClient()

FAST_SPEEDS = ("fast", "ultrafast")


def model_to_client(model: dict) -> dict:
    """Return a daemon model config with the boolean fastMode the web client reads."""
    speed = model.get("speed")
    fast = speed in FAST_SPEEDS if speed is not None else bool(model.get("fastMode"))
    return {**model, "fastMode": fast, "speed": speed if speed is not None else "fast" if fast else "standard"}


def model_to_daemon(model: dict) -> dict:
    """Return a model config in the Aside 2.0 daemon shape, which uses speed instead of fastMode."""
    speed = model.get("speed")
    if speed not in ("standard", *FAST_SPEEDS):
        speed = "fast" if model.get("fastMode") else "standard"
    return {**{key: value for key, value in model.items() if key != "fastMode"}, "speed": speed}


async def repair_browser_binding(session_id: str):
    session = await daemon.call("sessions.get", {"accountId": ACCOUNT_ID, "sessionId": session_id})
    binding = session.get("browserBinding")
    if not binding:
        resolver = await daemon.call("cli.replStart", {"accountId": ACCOUNT_ID}, mutation=True)
        try:
            value = await daemon.call("cli.replRun", {"accountId": ACCOUNT_ID, "id": resolver["id"],
                "code": "console.log(JSON.stringify(aside.sessions.current().id));"}, mutation=True)
            resolver_id = json.loads(next(block["text"] for block in value["content"] if block.get("type") == "text"))
            current = await daemon.call("sessions.get", {"accountId": ACCOUNT_ID, "sessionId": resolver_id})
            binding = current["browserBinding"]
        finally:
            await daemon.call("cli.replClose", {"accountId": ACCOUNT_ID, "id": resolver["id"]}, mutation=True)
    if binding.get("browserMode") != "default":
        return
    route = {key: binding[key] for key in ("profileId", "browserMode")}
    windows = await daemon.extension("Aside.callExtensionMV3Api", {"method": "chrome.windows.getAll", "args": [{}]}, route)
    if session.get("browserBinding") and any(window["id"] == binding.get("windowId") and not window.get("incognito") for window in windows):
        return
    current = await daemon.extension("Aside.resolveBindingWindow", {}, route)
    if current.get("status") != "ok":
        raise ConnectionError("No browser window is available for this conversation.")
    candidate = {**route, "windowId": current["windowId"]}
    if current.get("anchorTargetId"):
        candidate["anchorTargetId"] = current["anchorTargetId"]
    await daemon.call("sessions.update", {"accountId": ACCOUNT_ID, "sessionId": session_id,
                                          "browserBinding": candidate}, mutation=True)
