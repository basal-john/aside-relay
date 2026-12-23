"""aside-relay — Aside 를 폰에서 쓰기 위한 로컬 브리지.

  Android ──HTTPS/WSS──> Cloudflare Access ──> cloudflared ──> 여기(127.0.0.1:8799)
                                                                 ├ aside mcp  (브라우저/탭)
                                                                 ├ aside exec (에이전트 실행)
                                                                 ├ messages.jsonl tail (스트리밍)
                                                                 └ daemon :21420 (세션 목록)

설계 제약 (CF 때문에 반드시 지켜야 하는 것):
  · 모든 실행 API 는 즉시 반환한다. CF 엣지 HTTP 타임아웃이 100초라 블로킹하면 504.
  · WS 는 20초 하트비트. CF Free/Pro 는 100초 idle 이면 끊는다.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

try:
    from starlette.websockets import WebSocketDisconnected
except ImportError:
    WS_DISCONNECT_ERRORS = (WebSocketDisconnect,)
else:
    WS_DISCONNECT_ERRORS = (WebSocketDisconnect, WebSocketDisconnected)

import apns
import browser
import cfaccess
import config
import daemondb
import devices
import fonts
import followups
import home_proactive
import inspiration_pool
import home_snapshot
import user_profile
import uploads
import run_alerts
import runner
import turn_alerts
import sessions
import usage_routes
import web_push
import native_sessions
import native_files
import native_browser
import native_queue
import native_workspace
import ota
from daemon import ACCOUNT_ID, daemon, model_to_client, model_to_daemon
from mcp_client import ReplError, mcp

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
)
for logger_name in ("httpx", "httpcore"):
    logging.getLogger(logger_name).setLevel(logging.WARNING)


class _StripQuery(logging.Filter):
    """uvicorn 접근로그는 전체 경로를 찍는다. 쿼리스트링에 토큰이 실릴 수 있어 잘라낸다."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple):
            record.args = tuple(
                arg.split("?", 1)[0] + "?…" if isinstance(arg, str) and arg.startswith("/") and "?" in arg else arg
                for arg in args
            )
        return True


for logger_name in ("uvicorn.access", "uvicorn.error"):
    logging.getLogger(logger_name).addFilter(_StripQuery())
log = logging.getLogger(config.APP_NAME)


def _gzip_encoding(headers: Headers) -> bytes:
    """Translate the negotiated coding for Starlette's substring check."""
    weights = {}
    for field in headers.getlist("accept-encoding"):
        for item in field.split(","):
            coding, *parameters = item.lower().split(";")
            weight = 1.0
            for parameter in parameters:
                key, _, value = parameter.partition("=")
                if key.strip() != "q":
                    continue
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0.0
                break
            weights[coding.strip()] = weight
    weight = weights.get("gzip", weights.get("x-gzip", weights.get("*", 0)))
    return b"gzip" if 0 < weight <= 1 else b"identity"


class ReadResponseGZip:
    """Compress selected finite JSON reads before cookie middleware wraps their bodies."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=1024)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] == "GET":
            path = scope["path"]
            if path in {"/api/native/sessions", "/api/native/workspace"} or re.fullmatch(
                r"/api/sessions/[^/]+/messages", path
            ):
                headers = Headers(scope=scope)
                encoding = _gzip_encoding(headers)
                scope.setdefault("state", {})
                gzip_scope = {**scope, "headers": [
                    *((name, value) for name, value in headers.raw if name != b"accept-encoding"),
                    (b"accept-encoding", encoding),
                ]}
                await self.gzip(gzip_scope, receive, send)
                return
        await self.app(scope, receive, send)


STARTED_AT = time.time()
_SUSPENSION_POLL_SEC = 2.0
app = FastAPI(title=config.APP_NAME, docs_url=None, redoc_url=None)
app.add_middleware(ReadResponseGZip)
_http: httpx.AsyncClient | None = None
_warm_task: asyncio.Task | None = None
push_notifications = web_push.WebPushStore(config.WEB_PUSH_DIR)
apns_sender = apns.create()


# ------------------------------------------------------------------ 인증
COOKIE = "ar_token"
device_store = devices.DeviceStore(config.DEVICES_FILE)


def _set_login_cookie(response: Response, token: str, *, secure: bool) -> None:
    """Issue or renew the same credential with a sliding six-month lifetime."""
    response.set_cookie(COOKIE, token, max_age=180 * 24 * 60 * 60,
                        httponly=True, samesite="lax", secure=secure, path="/")


@app.middleware("http")
async def renew_login_cookie(request: Request, call_next):
    """Apply renewal to the final response, including file and error responses."""
    response = await call_next(request)
    token = getattr(request.state, "renew_cookie", None)
    if (response.status_code == 401 and COOKIE in request.cookies) or (token and not _current_token(token)):
        response.delete_cookie(COOKIE, path="/", httponly=True, secure=request.url.scheme == "https", samesite="lax")
        response.headers["Cache-Control"] = "private, no-store"
    elif token:
        _set_login_cookie(response, token, secure=request.url.scheme == "https")
        policy = ", ".join(response.headers.getlist("Cache-Control"))
        response.headers["Cache-Control"] = (
            re.sub(r"(^|,\s*)public(?=\s*(?:,|$))", r"\1private", policy, flags=re.IGNORECASE)
            if policy else "private, no-store"
        )
    return response


def _master_token_matches(token: str) -> bool:
    return bool(config.BEARER) and secrets.compare_digest(token.encode(), config.BEARER.encode())


def _current_token(token: str) -> bool:
    return _master_token_matches(token) or device_store.device_id(devices.token_digest(token)) is not None


async def _is_valid_token(token: str) -> bool:
    return _master_token_matches(token) or await device_store.authenticate(devices.token_digest(token))


def _header_token(connection: Request | WebSocket) -> str | None:
    header = connection.headers.get("authorization", "")
    return header[7:].strip() if header.lower().startswith("bearer ") else None


async def require_auth(request: Request) -> str:
    """Return the credential used so exchanges and renewals preserve its identity."""
    header = _header_token(request)
    supplied = request.cookies.get(COOKIE, "") if header is None else header
    if config.BEARER and not await _is_valid_token(supplied):
        raise HTTPException(status_code=401, detail="unauthorized")
    if header is None:
        request.state.renew_cookie = supplied
    return supplied


Auth = Depends(require_auth)
app.add_api_route("/install", ota.install, methods=["GET"], dependencies=[Auth], include_in_schema=False)
app.include_router(ota.downloads)
app.include_router(native_sessions.router, dependencies=[Auth])
app.include_router(native_sessions.projects_router, dependencies=[Auth])
app.include_router(native_files.router, dependencies=[Auth])
app.include_router(native_browser.router, dependencies=[Auth])
app.include_router(native_workspace.router, dependencies=[Auth])
app.include_router(usage_routes.attach(require_auth))
app.include_router(home_snapshot.attach(
    require_auth,
    list_sessions_fn=lambda: sessions.list_sessions(None, limit=40),
    followup_queue=None,
))


@app.exception_handler(native_queue.NativeQueueError)
async def native_queue_error(_request: Request, _error: native_queue.NativeQueueError):
    return JSONResponse({"detail": "Could not update the Aside queue. Review your queued messages and try again."}, status_code=502)


@app.get("/api/sessions/{session_id}/details", dependencies=[Auth])
async def api_session_details(session_id: str):
    if sessions.session_dir(session_id) is None:
        raise HTTPException(404, "unknown session")
    try:
        return await _session_details(session_id)
    except Exception:
        log.exception("conversation details failed session=%s", session_id)
        raise HTTPException(502, "Could not load conversation options.")


async def _session_details(session_id: str) -> dict:
    session = await daemon.call("sessions.get", {"accountId": ACCOUNT_ID, "sessionId": session_id})
    previews = await daemon.call("sessions.listPreviewItems", {"accountId": ACCOUNT_ID,
        "sessionIds": [session_id], "limit": 1, "archived": "include"})
    preview = previews[0] if previews else {}
    return {"id": session_id, "title": session.get("title") or "Conversation",
            "status": session["status"], "isPinned": bool(preview.get("pinned"))}


@app.patch("/api/sessions/{session_id}", dependencies=[Auth])
async def api_update_session(session_id: str, payload: dict):
    if not payload or not set(payload).issubset({"title", "isPinned"}):
        raise HTTPException(400, "invalid conversation settings")
    title = payload.get("title")
    if "title" in payload and (not isinstance(title, str) or not title.strip() or len(title.strip()) > 120):
        raise HTTPException(400, "Use a conversation name between 1 and 120 characters.")
    if "isPinned" in payload and not isinstance(payload["isPinned"], bool):
        raise HTTPException(400, "invalid pin setting")
    async with runner.session_lock:
        if sessions.session_dir(session_id) is None:
            raise HTTPException(404, "unknown session")
        try:
            if title is not None:
                await daemon.call("sessions.update", {"accountId": ACCOUNT_ID, "sessionId": session_id,
                    "title": title.strip()}, mutation=True)
            if "isPinned" in payload:
                await daemon.call("sessions.update", {"accountId": ACCOUNT_ID, "sessionId": session_id,
                    "pinned": payload["isPinned"]}, mutation=True)
            return await _session_details(session_id)
        except Exception:
            log.exception("conversation update failed session=%s", session_id)
            raise HTTPException(502, "Could not update the conversation.")


@app.get("/api/models", dependencies=[Auth])
async def api_models(session_id: str | None = None):
    try:
        available = await daemon.call("models.listAvailable", {"accountId": ACCOUNT_ID})
        if session_id:
            if sessions.session_dir(session_id) is None:
                raise HTTPException(404, "unknown session")
            session = await daemon.call("sessions.get", {"accountId": ACCOUNT_ID, "sessionId": session_id})
            current = model_to_client(session["model"])
        else:
            current = model_to_client(await daemon.call("settings.get", {"accountId": ACCOUNT_ID, "key": "defaultModel"}))
        removed_ids: list[str] = []
        try:
            catalog = await daemon.call("settings.get", {"accountId": ACCOUNT_ID, "key": "asideModelCatalog"})
            if isinstance(catalog, dict) and isinstance(catalog.get("removed"), list):
                removed_ids = [str(item) for item in catalog["removed"] if isinstance(item, str) and item]
        except Exception:
            log.debug("asideModelCatalog lookup failed; defaulting removed to empty", exc_info=True)
        return {"items": [{"id": model["id"], "name": model["name"], "provider": model["provider"],
                           "thinkingLevels": model["availableThinkingLevels"],
                           "supportsFastMode": model["supportsFastMode"]} for model in available],
                "current": current,
                "removed": removed_ids}
    except HTTPException:
        raise
    except Exception:
        log.exception("model list failed")
        raise HTTPException(502, "Could not load models.")


@app.put("/api/sessions/{session_id}/model", dependencies=[Auth])
async def api_select_model(session_id: str, payload: dict):
    if not isinstance(payload.get("provider"), str) or not isinstance(payload.get("modelId"), str):
        raise HTTPException(400, "invalid model")
    fast_mode_payload = payload.get("fastMode")
    if fast_mode_payload is not None and not isinstance(fast_mode_payload, bool):
        raise HTTPException(400, "invalid fast mode")
    try:
        available = await daemon.call("models.listAvailable", {"accountId": ACCOUNT_ID})
        selected = next((model for model in available if model["id"] == payload["modelId"]
                         and model["provider"] == payload["provider"]), None)
        if selected is None:
            raise HTTPException(400, "This model is not available.")
        levels = selected["availableThinkingLevels"]
        thinking_level = payload.get("thinkingLevel")
        if thinking_level is not None and thinking_level not in levels:
            raise HTTPException(400, "This reasoning effort is not available for this model.")
        async with runner.session_lock:
            if sessions.session_dir(session_id) is None:
                raise HTTPException(404, "unknown session")
            session = await daemon.call("sessions.get", {"accountId": ACCOUNT_ID, "sessionId": session_id})
            current = model_to_client(session["model"])
            requested_fast = current["fastMode"] if fast_mode_payload is None else fast_mode_payload
            model = {"provider": selected["provider"], "modelId": selected["id"],
                     "thinkingLevel": thinking_level if thinking_level is not None
                         else current["thinkingLevel"] if current["thinkingLevel"] in levels
                         else "high" if "high" in levels else levels[0],
                     "fastMode": bool(requested_fast and selected["supportsFastMode"])}
            updated = await daemon.call("sessions.update", {"accountId": ACCOUNT_ID,
                "sessionId": session_id, "model": model_to_daemon(model)}, mutation=True)
        return model_to_client(updated["model"])
    except HTTPException:
        raise
    except Exception:
        log.exception("model change failed session=%s", session_id)
        raise HTTPException(502, "Could not change the model.")


@app.exception_handler(browser.TooBusy)
async def _too_busy_handler(_request: Request, _exc: browser.TooBusy):
    """캡처 큐가 꽉 참. 클라이언트는 파비콘으로 폴백한다."""
    return JSONResponse({"error": "busy"}, status_code=503,
                        headers={"Retry-After": "3"})


@app.exception_handler(browser.TabAsleep)
async def _tab_asleep_handler(_request: Request, exc: browser.TabAsleep):
    """잠든 탭은 깨울 방법이 없다(chrome.tabs.update 차단). 앱은 openTab 으로 유도한다."""
    return JSONResponse({
        "error": "tab_asleep",
        "detail": "Chrome discarded this tab to save memory, so it cannot be captured or read.",
        "action": "open_url",
        "url": exc.tab.get("url"),
        "tab": exc.tab,
    }, status_code=409)


@app.exception_handler(browser.TabNotClosable)
async def _tab_not_closable_handler(_request: Request, exc: browser.TabNotClosable):
    return JSONResponse({"error": "tab_not_closable", "targetId": str(exc)}, status_code=422)


@app.exception_handler(browser.TabNotFound)
async def _tab_missing_handler(_request: Request, exc: browser.TabNotFound):
    return JSONResponse({"error": "tab_not_found", "targetId": str(exc)}, status_code=404)


@app.exception_handler(ReplError)
async def _repl_error_handler(_request: Request, exc: ReplError):
    log.error("browser REPL failed: %s", exc)
    return JSONResponse({"error": "repl_error", "detail": runner.safe_run_error(exc)},
                        status_code=502)


# ------------------------------------------------------------------ 수명주기
@app.on_event("startup")
async def _startup() -> None:
    global _http, _warm_task
    _http = httpx.AsyncClient()
    followup_queue.start()
    if config.TURN_ALERTS:
        turn_watcher.start()
    _warm_task = asyncio.create_task(_warm_mcp())
    inspiration_pool.kick()
    log.info("%s up on %s:%s (auth=%s)", config.APP_NAME,
             config.HOST, config.PORT, "on" if config.BEARER else "OFF")


async def _warm_mcp() -> None:
    delay = 5
    last_error = None
    while not mcp.ready:
        try:
            await mcp.ensure()
        except Exception as exc:
            error = str(exc) or type(exc).__name__
            if error != last_error:
                log.warning("mcp warmup failed: %s", error)
                last_error = error
        if not mcp.ready:
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
    if last_error is not None:
        log.info("mcp warmup recovered")


@app.on_event("shutdown")
async def _shutdown() -> None:
    global _warm_task
    if _warm_task is not None:
        _warm_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _warm_task
        _warm_task = None
    await inspiration_pool.close()
    await followup_queue.close()
    await turn_watcher.stop()
    await mcp.close()
    await apns_sender.close()
    if _http:
        await _http.aclose()


# ------------------------------------------------------------------ 웹 UI
WEB_DIR = config.BASE_DIR / "web"
WEB_DIST_DIR = WEB_DIR / "dist"


@app.get("/")
async def web_index():
    """웹 화면. 인증은 앞단 CF Access 가 막고, 브리지 토큰은 이 셸이 로드된 뒤 물어본다.

    HTML 자체에는 데이터가 없다 — 세션/탭/미디어는 전부 토큰이 붙은 API 호출로만 나간다.
    """
    f = WEB_DIST_DIR / "index.html"
    if not f.exists():
        raise HTTPException(503, "Web UI is not built. Run `npm run build`.")
    return FileResponse(f, media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-cache"})


@app.get("/assets/{path:path}")
async def web_asset(path: str):
    root = (WEB_DIST_DIR / "assets").resolve()
    asset = (root / path).resolve()
    try:
        asset.relative_to(root)
    except ValueError:
        raise HTTPException(404, "not found")
    if not asset.is_file():
        raise HTTPException(404, "not found")
    return FileResponse(asset,
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/manifest.webmanifest")
async def web_manifest():
    return FileResponse(WEB_DIR / "manifest.webmanifest", media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"})


@app.get("/sw.js")
async def service_worker():
    return FileResponse(WEB_DIR / "sw.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


# The page that hosts ```visual blocks. It holds no data and needs no login: the parent
# posts the HTML to it. The header sandbox keeps it in an opaque origin even when it
# is opened directly, so the HTML it renders can never read relay cookies or storage.
VISUAL_FRAME_POLICY = ("sandbox allow-scripts; object-src 'none'; frame-src 'none'; "
                       "connect-src 'none'; base-uri 'none'; form-action 'none'")


@app.get("/visual-frame.html")
async def visual_frame():
    return FileResponse(WEB_DIR / "visual-frame.html", media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-cache", "Content-Security-Policy": VISUAL_FRAME_POLICY,
                                 "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})


@app.get("/api/profile", dependencies=[Auth])
async def client_profile():
    """The web app's slice of the private profile (names, vocabulary, prompts): never bundled."""
    return user_profile.web_profile()


@app.get("/api/push/config", dependencies=[Auth])
async def push_config():
    return {"publicKey": push_notifications.public_key()}


@app.put("/api/push/subscriptions", dependencies=[Auth])
async def push_subscribe(payload: dict):
    if not config.WEB_PUSH:
        raise HTTPException(410, "Web Push is off. Alerts go to the native iPhone app.")
    try:
        subscription_id = push_notifications.subscribe(web_push.validate_subscription(payload))
    except ValueError as error:
        raise HTTPException(400, str(error))
    return {"id": subscription_id}


@app.delete("/api/push/subscriptions/{subscription_id}", dependencies=[Auth])
async def push_unsubscribe(subscription_id: str):
    push_notifications.unsubscribe(subscription_id)
    return {"ok": True}


@app.post("/api/push/presence", dependencies=[Auth])
async def push_presence(payload: dict):
    subscription_id = payload.get("subscriptionId")
    client_id = payload.get("clientId")
    revision = payload.get("revision")
    is_focused = payload.get("isFocused")
    if (not isinstance(subscription_id, str) or not re.fullmatch(r"[a-f0-9]{64}", subscription_id)
            or not isinstance(client_id, str) or not re.fullmatch(r"[a-f0-9-]{36}", client_id)
            or not isinstance(revision, int) or isinstance(revision, bool) or revision < 0
            or not isinstance(is_focused, bool)):
        raise HTTPException(400, "Invalid notification presence.")
    push_notifications.presence(subscription_id, client_id, revision, is_focused)
    return {"ok": True}


def _credential_device(token: str) -> str | None:
    """Return the paired device behind a credential, or None for the owner's master token."""
    return None if _master_token_matches(token) else device_store.device_id(devices.token_digest(token))


@app.put("/api/push/apns")
async def apns_register(payload: dict, token: str = Auth):
    """Store this iPhone's APNs device token, replacing the phone's previous one."""
    try:
        record = apns.normalize_registration(payload)
    except ValueError as error:
        raise HTTPException(400, str(error))
    device_id = _credential_device(token)
    await asyncio.to_thread(apns_sender.store.register, record["token"], environment=record["environment"],
                            device_id=device_id, bundle_id=record["bundleId"],
                            authorization=record["authorization"])
    if record["bundleId"] and apns_sender.settings and record["bundleId"] != apns_sender.settings.topic:
        log.warning("APNs registration bundle %s differs from topic %s.", record["bundleId"],
                    apns_sender.settings.topic)
    log.info("APNs token registered (device=%s token=%s env=%s alerts=%s).", device_id or "owner",
             apns.mask(record["token"]), record["environment"], record["authorization"])
    return {"ok": True, "enabled": apns_sender.configured}


@app.delete("/api/push/apns/{device_token}", dependencies=[Auth])
async def apns_unregister(device_token: str):
    await asyncio.to_thread(apns_sender.store.remove, device_token.lower())
    return Response(status_code=204)


@app.post("/api/push/apns/receipt", dependencies=[Auth])
async def apns_receipt(payload: dict):
    """The app reports alerts it presented or opened, which proves end-to-end delivery."""
    try:
        apns_sender.receipt(payload)
    except ValueError as error:
        raise HTTPException(400, str(error))
    return {"ok": True}


@app.get("/api/push/apns", dependencies=[Auth])
async def apns_status():
    return JSONResponse(apns_sender.status(), headers={"Cache-Control": "no-store"})


@app.post("/api/push/apns/test")
async def apns_test(request: Request):
    """Owner-only test alert to every registered iPhone."""
    if not _master_token_matches(_header_token(request) or ""):
        raise HTTPException(401, "unauthorized")
    results = await apns_sender.send("Aside Relay", "Test notification from your Mac.",
                                     run_id=f"test-{uuid.uuid4().hex[:8]}", event="Test")
    return {"configured": apns_sender.configured, "results": [result.public() for result in results]}


@app.post("/api/pair/start")
async def start_pairing(request: Request):
    """Allow only an explicitly presented master bearer to issue a code."""
    if not _master_token_matches(_header_token(request) or ""):
        raise HTTPException(401, "unauthorized")
    try:
        result = await asyncio.to_thread(device_store.start)
    except devices.PairingLimit:
        raise HTTPException(429, "Three pairing codes are already open.")
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.post("/api/pair/claim")
async def claim_pairing(payload: dict):
    """Exchange a single-use code for the only plaintext copy of a device token."""
    code = payload.get("code")
    name = payload.get("name")
    try:
        result = await asyncio.to_thread(device_store.claim, code if isinstance(code, str) else "",
                                         name.strip() if isinstance(name, str) else "")
    except devices.PairingLimit:
        raise HTTPException(429, "Pairing is temporarily locked.")
    except devices.InvalidCode:
        raise HTTPException(401, "Invalid or expired pairing code.")
    except OSError:
        raise HTTPException(503, "Device registry unavailable.")
    except devices.InvalidDeviceName:
        raise HTTPException(400, "Provide a device name of 1 to 128 characters.")
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.get("/api/devices", dependencies=[Auth])
async def list_devices():
    """List paired devices without credential material."""
    return JSONResponse({"devices": device_store.list_devices()}, headers={"Cache-Control": "no-store"})


@app.delete("/api/devices/{device_id}")
async def revoke_device(device_id: str, token: str = Auth):
    """Allow owners to revoke any device and paired devices to revoke themselves."""
    if not _master_token_matches(token) and device_store.device_id(devices.token_digest(token)) != device_id:
        raise HTTPException(403, "Devices can revoke only themselves.")
    digest = await asyncio.to_thread(device_store.revoke, device_id)
    if digest is None:
        raise HTTPException(404, "Unknown device.")
    await asyncio.to_thread(apns_sender.store.remove_device, device_id)
    await asyncio.gather(*(hub.close_revoked(ws) for ws, key in list(hub.socket_digests.items()) if key == digest))
    return Response(status_code=204)


@app.get("/api/web-token")
async def web_token(request: Request):
    """Bootstrap from an existing credential or a verified Cloudflare Access identity."""
    if _header_token(request) is not None or _current_token(request.cookies.get(COOKIE, "")):
        token = await require_auth(request)
        return _token_response(request, token, "bearer", None)

    assertion = request.headers.get("cf-access-jwt-assertion")
    if not assertion:
        raise HTTPException(401, "no Access assertion")
    try:
        email = await cfaccess.verify(
            _http, assertion, aud=config.ACCESS_AUD,
            allowed_emails=config.ACCESS_EMAILS, allowed_cns=config.ACCESS_SERVICE_CNS,
        )
    except (httpx.HTTPError, OSError, ValueError) as error:
        log.warning("Access verification unavailable: %s", error)
        raise HTTPException(503, "Access verification unavailable") from error
    if not email:
        raise HTTPException(403, "Access assertion rejected")
    log.info("web-token issued to %s", email)
    return _token_response(request, config.BEARER, "cf-access", email)


@app.post("/api/auth")
async def api_auth(request: Request, token: str = Auth):
    """검증된 수동 bearer token 을 브라우저의 HttpOnly WebSocket 쿠키로 옮긴다."""
    return _token_response(request, token, "bearer", None)


def _token_response(request: Request, token: str, via: str, email: str | None) -> JSONResponse:
    body = {"token": token, "via": via}
    if email:
        body["email"] = email
    r = JSONResponse(body, headers={"Cache-Control": "no-store"})
    request.state.renew_cookie = token
    return r


@app.get("/favicon.ico")
async def favicon():
    return FileResponse(WEB_DIR / "icons" / "favicon.ico",
                        headers={"Cache-Control": "public, max-age=86400"})


@app.get("/vendor/{name}")
async def vendor(name: str):
    """자체 호스팅 서드파티 자산(highlight.js). 런타임에 외부를 안 본다."""
    p = WEB_DIR / "vendor" / name
    if "/" in name or ".." in name or not p.exists():
        raise HTTPException(404, "not found")
    return FileResponse(p, media_type="image/svg+xml" if p.suffix == ".svg" else "application/javascript",
                        headers={"Cache-Control": "public, max-age=604800"})


@app.get("/icons/{name}")
async def icon(name: str):
    p = WEB_DIR / "icons" / name
    if "/" in name or ".." in name or not p.exists():
        raise HTTPException(404, "not found")
    return FileResponse(p, headers={"Cache-Control": "public, max-age=86400"})


# ------------------------------------------------------------------ 폰트
@app.get("/api/font/css/{font_id}")
async def font_css(font_id: str):
    """폰트 CSS. 폰트 파일 URL 은 브리지 경유로 치환되어 나간다 → 브라우저는 서드파티를 안 본다."""
    if font_id not in fonts.FAMILIES:
        raise HTTPException(404, "unknown font")
    try:
        text = await fonts.css(_http, font_id)
    except Exception as exc:
        log.warning("font css failed: %s", exc)
        raise HTTPException(502, "font fetch failed")
    return Response(text, media_type="text/css",
                    headers={"Cache-Control": "public, max-age=604800"})


@app.get("/api/font/file/{fid}")
async def font_file(fid: str):
    got = await fonts.file(_http, fid)
    if not got:
        raise HTTPException(404, "not found")
    data, ctype = got
    return Response(data, media_type=ctype,
                    headers={"Cache-Control": "public, max-age=31536000, immutable", "Access-Control-Allow-Origin": "*"})


# ------------------------------------------------------------------ 상태
HEALTH_DAEMON_TIMEOUT = 3.0


def _aside_app_running() -> bool:
    try:
        out = subprocess.run(["pgrep", "-f", "/Applications/Aside.app/Contents/MacOS/Aside"],
                             capture_output=True, timeout=3)
        return out.returncode == 0
    except Exception:
        return False


async def _daemon_health() -> dict:
    """Probe the Aside daemon with a hard deadline so /api/health stays inside the watchdog's 7 s window."""
    try:
        r = await asyncio.wait_for(_http.get(f"{config.DAEMON_URL}/health", timeout=HEALTH_DAEMON_TIMEOUT),
                                   HEALTH_DAEMON_TIMEOUT)
        return r.json()
    except Exception as exc:
        return {"error": str(exc) or type(exc).__name__}


def _runtime_ok() -> bool:
    executable = getattr(sys, "base_executable", None) or getattr(sys, "_base_executable", None)
    return (Path(sys.base_prefix).is_dir() and Path(os.__file__).is_file()
            and (not executable or Path(executable).is_file()))


@app.get("/api/health")
async def health():
    daemon, aside_app, inspiration = await asyncio.gather(
        _daemon_health(), asyncio.to_thread(_aside_app_running), asyncio.to_thread(inspiration_pool.health))
    return {
        "ok": True,
        "runtimeOk": _runtime_ok(),
        "uptime": round(time.time() - STARTED_AT, 1),
        "daemon": daemon,
        "asideApp": aside_app,
        "mcp": {
            "alive": mcp.alive,
            "ready": mcp.ready,
            "pwd": mcp.session_pwd,
            "restarts": mcp.restarts,
            "lastOk": mcp.last_ok,
        },
        "inspiration": inspiration,
        "runningSessions": runner.running_ids(),
    }


@app.post("/api/aside/launch", dependencies=[Auth])
async def launch_aside():
    """Aside.app 이 꺼져 있으면 브라우저 툴이 전부 실패한다. 폰에서 깨울 수 있게."""
    if await asyncio.to_thread(_aside_app_running):
        return {"ok": True, "already": True}
    subprocess.Popen(["open", "-g", "-a", "Aside"])
    for _ in range(20):
        await asyncio.sleep(0.5)
        if await asyncio.to_thread(_aside_app_running):
            return {"ok": True, "already": False}
    return JSONResponse({"ok": False, "error": "Could not launch Aside.app"}, status_code=503)


# ------------------------------------------------------------------ 세션
SESSION_RUNNING_MESSAGE = "Stop the run before deleting this conversation"


@app.get("/api/sessions", dependencies=[Auth])
async def api_sessions(
    limit: int = Query(30, ge=1, le=100),
    cursor: str | None = Query(None, description="Previous page's nextCursor, ordered by last message time and session ID"),
    q: str | None = Query(None, description="제목·미리보기 전체 검색 (로드된 페이지가 아니라 전 구간)"),
):
    return await sessions.list_sessions(_http, limit=limit, cursor=cursor, q=q)


@app.delete("/api/sessions/{session_id}", dependencies=[Auth])
async def api_delete_session(session_id: str):
    async with runner.session_lock:
        _require_session(session_id)
        run = runner.get_run(session_id)
        if run and run.running:
            raise HTTPException(409, SESSION_RUNNING_MESSAGE)
        try:
            recents = await sessions.live_sessions()
        except (OSError, TimeoutError, RuntimeError):
            raise HTTPException(503, "Could not check the current Aside run status. Try again shortly.")
        if any(s.get("id") == session_id and s.get("status") == "running" for s in recents):
            raise HTTPException(409, SESSION_RUNNING_MESSAGE)
        try:
            is_deleted = await runner.delete_session(session_id)
        except TimeoutError:
            raise HTTPException(504, "The delete request timed out. Refresh the list to check the result.")
        except OSError:
            raise HTTPException(503, "Could not run the Aside CLI")
        if not is_deleted:
            raise HTTPException(502, "Aside could not delete the conversation. Refresh the list and try again.")
    await hub.forget_session(session_id)
    await followup_queue.clear(session_id)
    return {"deleted": True, "sessionId": session_id}


@app.get("/api/sessions/{session_id}/messages", dependencies=[Auth])
async def api_messages(session_id: str, tail: int = Query(400, ge=1, le=5000)):
    msgs, offset = await sessions.load_messages(session_id, tail=tail)
    return {
        "sessionId": session_id,
        "messages": msgs,
        "offset": offset,
        "nextSeq": (msgs[-1]["seq"] + 1) if msgs else 0,
        "running": await _is_running(session_id),
    }


async def _is_running(session_id: str) -> bool:
    """브리지가 아는 실행 + 데몬이 보는 상태를 함께 본다."""
    run = runner.get_run(session_id)
    if run and run.running:
        return True
    return (await sessions.session_status(_http, session_id)) == "running"


@app.get("/api/sessions/{session_id}/status", dependencies=[Auth])
async def api_status(session_id: str):
    """가벼운 실행 여부 확인. run.done 을 놓쳤을 때 클라이언트가 스피너를 끄는 용도."""
    return {"sessionId": session_id, "running": await _is_running(session_id)}


def _with_attachments(payload: dict) -> str:
    """첨부가 있으면 프롬프트 앞에 경로 블록을 붙인다.

    `aside exec` 은 텍스트 프롬프트만 받는다 → 이미지는 "여기 있으니 읽어봐"로 전달하는 수밖에 없다.
    """
    prompt = payload.get("prompt", "")
    if not isinstance(prompt, str):
        raise HTTPException(400, "invalid prompt")
    for name in ("model", "effort", "speed", "provider", "permission", "host"):
        value = payload.get(name)
        if value is not None and not isinstance(value, str):
            raise HTTPException(400, "invalid run options")
    if payload.get("mode", "default") not in ("default", "incognito"):
        raise HTTPException(400, "invalid conversation mode")
    project_id = payload.get("projectId")
    if project_id is not None and (not isinstance(project_id, str) or not project_id.strip()):
        raise HTTPException(400, "invalid project")
    prompt = prompt.strip()
    clean = [{"name": attachment["name"], "path": str(config.UPLOAD_DIR / attachment["id"])}
             for attachment in _validated_attachments(payload)]
    return (uploads.prompt_prefix(clean) + prompt) if clean else prompt


@app.post("/api/runs", dependencies=[Auth])
async def api_run(payload: dict):
    """새 실행. 절대 블로킹하지 않는다 — 세션 id 만 확정해서 즉시 반환."""
    prompt = _with_attachments(payload)
    if not prompt:
        raise HTTPException(400, "prompt required")
    try:
        run = await _start_run(prompt, payload)
    except Exception as exc:
        log.exception("conversation start failed")
        raise HTTPException(502, runner.safe_run_error(exc))
    if not run.session_id:
        raise HTTPException(502, runner.safe_run_error(run.error))
    hub.monitor_run(run)
    return JSONResponse({"sessionId": run.session_id, "runId": run.stream_id,
                         "running": run.running}, status_code=202)


async def _start_run(prompt: str, payload: dict) -> runner.Run:
    """Start a chat. An inspiration card it carries is used from here on, unless the start fails."""
    card = home_proactive.run_card(payload)
    if card is None:
        return await _launch_run(prompt, payload)
    claim = await _record_card(home_proactive.claim_card, card)
    try:
        run = await _launch_run(prompt, payload)
    except Exception:  # A cancelled start may still have created the chat, so its card stays used.
        await _record_card(home_proactive.release_card, card, claim)
        raise
    if run.session_id:
        await _record_card(home_proactive.confirm_card, card)
    else:
        await _record_card(home_proactive.release_card, card, claim)
    return run


async def _record_card(record, *args):
    """A card that cannot be saved must never stop or fail the chat."""
    try:
        return await asyncio.to_thread(record, *args)
    except Exception:
        log.exception("inspiration card could not be saved")
        return None


async def _launch_run(prompt: str, payload: dict) -> runner.Run:
    return await runner.start_run(
        prompt,
        model=payload.get("model"),
        effort=payload.get("effort"),
        speed=payload.get("speed"),
        provider=payload.get("provider"),
        permission=payload.get("permission"),
        host=payload.get("host"),
        incognito=payload.get("mode") == "incognito",
        project_id=payload.get("projectId"),
    )


@app.post("/api/sessions/{session_id}/messages", dependencies=[Auth])
async def api_continue(session_id: str, payload: dict):
    prompt = _with_attachments(payload)
    if not prompt:
        raise HTTPException(400, "prompt required")
    if not sessions.SESSION_ID_RE.fullmatch(session_id) or (
        sessions.session_dir(session_id) is None and not await asyncio.to_thread(daemondb.has_row, session_id)
    ):
        raise HTTPException(404, "unknown session")
    existing = runner.get_run(session_id)
    if existing and existing.running:
        raise HTTPException(409, runner.RUN_ALREADY_RUNNING_MESSAGE)
    # `aside session resume` takes no model/effort/speed options — the session
    # keeps the settings it was created with.
    try:
        run = await runner.continue_run(session_id, prompt)
    except (FileNotFoundError, FileExistsError) as exc:
        log.exception("conversation continue failed session=%s", session_id)
        if str(exc) == runner.SESSION_NOT_FOUND_MESSAGE:
            raise HTTPException(404, runner.SESSION_NOT_FOUND_MESSAGE)
        if str(exc) == runner.RUN_ALREADY_RUNNING_MESSAGE:
            raise HTTPException(409, runner.RUN_ALREADY_RUNNING_MESSAGE)
        raise HTTPException(502, runner.safe_run_error(exc))
    except Exception as exc:
        log.exception("conversation continue failed session=%s", session_id)
        raise HTTPException(502, runner.safe_run_error(exc))
    hub.monitor_run(run)
    return JSONResponse({"sessionId": session_id, "runId": run.stream_id,
                         "running": run.running}, status_code=202)


@app.post("/api/sessions/{session_id}/abort", dependencies=[Auth])
async def api_abort(session_id: str):
    if not sessions.SESSION_ID_RE.fullmatch(session_id):
        raise HTTPException(404, runner.SESSION_NOT_FOUND_MESSAGE)
    await followup_queue.pause(session_id)
    return {"aborted": await runner.abort(session_id)}


@app.get("/api/sessions/{session_id}/followups", dependencies=[Auth])
async def api_followups(session_id: str):
    _require_session(session_id)
    return await followup_queue.get(session_id)


@app.post("/api/sessions/{session_id}/followups", dependencies=[Auth])
async def api_followup_create(session_id: str, payload: dict):
    _require_session(session_id)
    item_id = _followup_id(payload.get("id"))
    item = _followup_content(payload)
    item["id"] = item_id
    delivery = payload.get("delivery", "queue")
    if delivery not in {"queue", "steer"}:
        raise HTTPException(400, "Invalid follow-up behavior.")
    state = await followup_queue.enqueue(session_id, item)
    if delivery == "steer" and any(queued["id"] == item_id for queued in state["items"]):
        return await followup_queue.steer(session_id, item_id, _deliver_steer)
    return state


@app.post("/api/sessions/{session_id}/followups/resume", dependencies=[Auth])
async def api_followup_resume(session_id: str):
    _require_session(session_id)
    if await sessions.session_status(_http, session_id) == "interrupted" and await native_followups.list(session_id):
        run = await runner.resume_queue(session_id)
        hub.monitor_run(run)
        await hub.broadcast(session_id, {"op": "run.started", "sessionId": session_id, "runId": run.stream_id})
    return await followup_queue.resume(session_id)


@app.patch("/api/sessions/{session_id}/followups/{item_id}", dependencies=[Auth])
async def api_followup_edit(session_id: str, item_id: str, payload: dict):
    _require_session(session_id)
    item_id = _followup_id(item_id)
    is_editing = payload.get("isEditing", False)
    if not isinstance(is_editing, bool):
        raise HTTPException(400, "isEditing must be a boolean")
    has_content = "prompt" in payload or "attachments" in payload
    if not has_content and "isEditing" not in payload:
        raise HTTPException(400, "message update required")
    update = None
    if has_content:
        update = {}
        if "prompt" in payload:
            if not isinstance(payload["prompt"], str):
                raise HTTPException(400, "invalid prompt")
            update["prompt"] = payload["prompt"].strip()
        if "attachments" in payload:
            update["attachments"] = _validated_attachments(payload)
    with _translate_queue_errors():
        try:
            return await followup_queue.edit(session_id, item_id, update, is_editing)
        except followups.EmptyItem:
            raise HTTPException(400, "prompt required")


@app.delete("/api/sessions/{session_id}/followups/{item_id}", dependencies=[Auth])
async def api_followup_delete(session_id: str, item_id: str):
    _require_session(session_id)
    item_id = _followup_id(item_id)
    with _translate_queue_errors():
        return await followup_queue.delete(session_id, item_id)


@app.post("/api/sessions/{session_id}/followups/{item_id}/steer", dependencies=[Auth])
async def api_followup_steer(session_id: str, item_id: str):
    _require_session(session_id)
    item_id = _followup_id(item_id)
    with _translate_queue_errors():
        return await followup_queue.steer(session_id, item_id, _deliver_steer)


@contextlib.contextmanager
def _translate_queue_errors():
    try:
        yield
    except followups.ItemNotFound:
        raise HTTPException(404, "Queued message not found")
    except followups.ItemSending:
        raise HTTPException(409, "This queued message is already being sent")


def _require_session(session_id: str) -> None:
    if (not isinstance(session_id, str) or not sessions.SESSION_ID_RE.fullmatch(session_id)
            or sessions.session_dir(session_id) is None):
        raise HTTPException(404, runner.SESSION_NOT_FOUND_MESSAGE)


def _followup_id(value: object) -> str:
    if not isinstance(value, str):
        raise HTTPException(400, "valid message id required")
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        raise HTTPException(400, "valid message id required")
    if str(parsed) != value.lower():
        raise HTTPException(400, "valid message id required")
    return str(parsed)


def _followup_content(payload: dict) -> dict:
    prompt = payload.get("prompt")
    if not isinstance(prompt, str):
        prompt = ""
    prompt = prompt.strip()
    attachments = _validated_attachments(payload)
    if not prompt and not attachments:
        raise HTTPException(400, "prompt required")
    return {"prompt": prompt, "attachments": attachments}


def _validated_attachments(payload: dict) -> list[dict]:
    raw = payload.get("attachments", [])
    if not isinstance(raw, list):
        raise HTTPException(400, "invalid attachments")
    if len(raw) > 12:
        raise HTTPException(400, "Use no more than 12 attachments.")
    attachments = []
    for value in raw:
        if not isinstance(value, dict) or not isinstance(value.get("id"), str):
            raise HTTPException(400, "invalid attachment")
        attachment = uploads.metadata(value["id"], value.get("name"))
        if attachment is None:
            raise HTTPException(400, "attachment not found or unsupported")
        attachments.append(attachment)
    return attachments


# ------------------------------------------------------------------ 미디어
@app.get("/api/media/{media_id}", dependencies=[Auth])
async def api_media(media_id: str):
    p = sessions.media_path(media_id)
    if not p:
        raise HTTPException(404, "not found")
    return FileResponse(p, headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/api/sessions/{session_id}/file/{rel:path}", dependencies=[Auth])
async def api_session_file(session_id: str, rel: str):
    """에이전트가 답변에 박아 넣은 로컬 파일(스크린샷·긴 툴출력)을 폰에 내준다."""
    p = sessions.session_file(session_id, rel)
    if not p:
        raise HTTPException(404, "not found")
    return FileResponse(p, headers={"Cache-Control": "private", "X-Content-Type-Options": "nosniff",
                                   "Content-Security-Policy": "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"})


# ------------------------------------------------------------------ 첨부
@app.post("/api/upload", dependencies=[Auth])
async def api_upload(request: Request):
    """이미지 원본 바이트를 그대로 받는다(멀티파트 파싱 의존성 없이).

    파일명은 X-Filename 헤더로 받는다. 저장 위치는 Aside 유저 루트 안이어야
    에이전트의 repl 이 읽을 수 있다 (uploads.py 주석 참조).
    """
    chunks = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > config.UPLOAD_MAX_BYTES:
            log.warning("upload rejected: over %d bytes", config.UPLOAD_MAX_BYTES)
            raise HTTPException(413, "File is too large.")
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw:
        raise HTTPException(400, "empty body")
    if len(raw) > config.UPLOAD_MAX_BYTES:
        raise HTTPException(413, f"too large ({len(raw)}B)")
    name = request.headers.get("x-filename") or ""
    try:
        from urllib.parse import unquote
        name = unquote(name)
    except Exception:
        pass
    try:
        return uploads.save(raw, name)
    except ValueError as exc:
        log.warning("upload rejected: %s (%d bytes, starts %s)", exc, len(raw), raw[:12].hex())
        raise HTTPException(415, str(exc))


@app.get("/api/upload/{fid}", dependencies=[Auth])
async def api_upload_get(fid: str):
    attachment = uploads.metadata(fid)
    p = uploads.path_of(fid)
    if not p or not attachment:
        raise HTTPException(404, "not found")
    is_active_content = attachment["mime"] in {"text/html", "image/svg+xml", "text/javascript", "application/javascript"}
    return FileResponse(p, media_type=attachment["mime"], filename=attachment["name"] if is_active_content else None,
                        headers={"Cache-Control": "private, max-age=31536000, immutable",
                                 "X-Content-Type-Options": "nosniff",
                                 "Content-Security-Policy": "sandbox; default-src 'none'"} if is_active_content else
                        {"Cache-Control": "private, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"})


# ------------------------------------------------------------------ 탭
@app.get("/api/tabs", dependencies=[Auth])
async def api_tabs(refresh: bool = False, session: str | None = None, all: bool = False):
    if session and sessions.session_dir(session) is None:
        raise HTTPException(404, "Conversation not found.")
    tabs = await browser.list_tabs(force=refresh, session_id=session, show_all=all)
    return {"count": len(tabs), "tabs": _public_tabs(tabs)}


def _public_tabs(tabs: list[dict]) -> list[dict]:
    fields = ("targetId", "title", "url", "favicon", "active", "loaded", "lastAccessed")
    return [{key: tab[key] for key in fields if key in tab} for tab in tabs]


@app.get("/api/tabs/{target_id}/shot", dependencies=[Auth])
async def api_tab_shot(target_id: str, full: bool = False, q: int = Query(62, ge=20, le=95),
                       fresh: bool = False, session: str | None = None, all: bool = False):
    if session:
        await browser.find_tab(target_id, session_id=session, show_all=all)
    path, _meta = await browser.screenshot(target_id, full=full, quality=q,
                                           max_age=0 if fresh else None, session_id=session, show_all=all)
    frame = await asyncio.to_thread(path.read_bytes)
    return Response(content=frame, media_type="image/jpeg",
                    headers={"Cache-Control": "no-cache"})


@app.get("/api/tabs/{target_id}/text", dependencies=[Auth])
async def api_tab_text(target_id: str, interactive: bool = False, session: str | None = None, all: bool = False):
    return await browser.tab_text(target_id, interactive=interactive, session_id=session, show_all=all)


@app.post("/api/tabs", dependencies=[Auth])
async def api_open_tab(payload: dict, session: str | None = None):
    url = payload.get("url")
    if not browser.is_web_url(url):
        raise HTTPException(400, "Use a full http:// or https:// address.")
    return await browser.open_tab(url.strip(), session_id=session)


@app.post("/api/tabs/{target_id}/focus", dependencies=[Auth])
async def api_focus(target_id: str, session: str | None = None, all: bool = False):
    return await browser.focus_tab(target_id, session_id=session, show_all=all)


@app.delete("/api/tabs/{target_id}", dependencies=[Auth])
async def api_close_tab(target_id: str, session: str | None = None, all: bool = False):
    return await browser.close_tab(target_id, session_id=session, show_all=all)


@app.post("/api/repl", dependencies=[Auth])
async def api_repl(payload: dict):
    """탈출구. 본인 전용이니까 남겨둔다."""
    code = payload.get("code")
    if not isinstance(code, str) or not code.strip():
        raise HTTPException(400, "code required")
    title = payload.get("title") or "Manual REPL"
    wrap = payload.get("wrap", True)
    if not isinstance(title, str) or not isinstance(wrap, bool):
        raise HTTPException(400, "invalid REPL options")
    out = await mcp.repl(code, title=title, wrap=wrap)
    return {"output": out}


# ------------------------------------------------------------------ WebSocket
@dataclass
class _TranscriptDelivery:
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    assistants: deque[tuple[int, object, object]] = field(default_factory=lambda: deque(maxlen=64))


class Hub:
    """세션별 tail 태스크를 소켓들이 공유한다."""

    def __init__(self) -> None:
        self.run_alerts = run_alerts.RunAlerts(apns_sender)
        self.clients: set[WebSocket] = set()
        self.socket_digests: dict[WebSocket, str] = {}
        self._subs: dict[str, set[WebSocket]] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._deliveries: dict[str, _TranscriptDelivery] = {}
        self._subscription_locks: dict[str, asyncio.Lock] = {}
        self._transcript_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._last_seq: dict[str, dict[WebSocket, int]] = {}
        self._stream_tasks: dict[str, tuple[runner.Run, asyncio.Task]] = {}
        self._committed_assistants: dict[str, list[tuple[object, object]]] = {}

    async def close_revoked(self, ws: WebSocket) -> None:
        """Stop all outbound subscriptions before closing a revoked connection."""
        if self.socket_digests.pop(ws, None) is not None:
            self.clients.discard(ws)
            self.unsubscribe(ws)
            with contextlib.suppress(WebSocketDisconnect, RuntimeError, OSError):
                await ws.close(code=4401)

    async def subscribe(self, ws: WebSocket, session_id: str, from_seq: int, from_offset: int) -> None:
        """Replay a snapshot in order with live broadcasts and daemon transcript rewinds."""
        is_dead = False
        lock = self._subscription_locks.setdefault(session_id, asyncio.Lock())
        transcript_lock = self._transcript_locks.setdefault(session_id, asyncio.Lock())
        async with transcript_lock, lock:
            subs = self._subs.setdefault(session_id, set())
            subs.add(ws)
            watermarks = self._last_seq.setdefault(session_id, {})
            watermarks[ws] = from_seq - 1
            task = self._tasks.get(session_id)
            if task and not task.done():
                messages, offset = await sessions.load_messages(session_id)
                try:
                    for message in messages:
                        if ws not in subs:
                            break
                        if message["seq"] <= watermarks[ws]:
                            continue
                        await asyncio.wait_for(ws.send_text(json.dumps({
                            "op": "msg", "sessionId": session_id, "message": message,
                        }, ensure_ascii=False)), timeout=config.WS_SEND_TIMEOUT_SEC)
                        if ws in subs:
                            watermarks[ws] = message["seq"]
                except Exception:
                    is_dead = True
                if subs and task.done():
                    next_seq = messages[-1]["seq"] + 1 if messages else 0
                    self._start_pump(session_id, offset, next_seq)
            else:
                self._start_pump(session_id, from_offset, from_seq)
            if is_dead:
                self.unsubscribe(ws, session_id)

    def unsubscribe(self, ws: WebSocket, session_id: str | None = None) -> None:
        """Remove subscriptions immediately, including while a socket send is pending."""
        targets = [session_id] if session_id else list(self._subs)
        for sid in targets:
            subs = self._subs.get(sid)
            if not subs:
                continue
            subs.discard(ws)
            watermarks = self._last_seq.get(sid)
            if watermarks is not None:
                watermarks.pop(ws, None)
            if not subs:
                task = self._tasks.pop(sid, None)
                if task:
                    task.cancel()
                delivery = self._deliveries.pop(sid, None)
                if delivery is not None:
                    delivery.changed.set()
                self._subs.pop(sid, None)
                self._last_seq.pop(sid, None)

    async def broadcast(self, session_id: str, payload: dict) -> None:
        message = payload.get("message") if payload.get("op") == "msg" else None
        seq = message.get("seq") if isinstance(message, dict) else None
        has_seq = type(seq) is int
        raw = json.dumps(payload, ensure_ascii=False)
        lock = self._subscription_locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            subs = self._subs.get(session_id)
            if not subs:
                return
            watermarks = self._last_seq.get(session_id, {})
            targets = [
                ws for ws in list(subs)
                if ws in subs and not (has_seq and watermarks.get(ws, -1) >= seq)
            ]
            if not targets:
                return

            async def _deliver(ws: WebSocket) -> WebSocket | None:
                try:
                    await asyncio.wait_for(ws.send_text(raw), timeout=config.WS_SEND_TIMEOUT_SEC)
                except Exception:
                    return ws
                if has_seq and ws in subs:
                    watermarks[ws] = seq
                return None

            if len(targets) == 1:
                failed = await _deliver(targets[0])
                dead = [failed] if failed is not None else []
            else:
                results = await asyncio.gather(*(_deliver(ws) for ws in targets))
                dead = [ws for ws in results if ws is not None]
            for ws in dead:
                self.unsubscribe(ws)

    async def forget_session(self, session_id: str) -> None:
        for ws in list(self.clients):
            await _send(ws, {"op": "session.deleted", "sessionId": session_id})
        for ws in list(self._subs.get(session_id, ())):
            self.unsubscribe(ws, session_id)
        self._last_seq.pop(session_id, None)
        self._committed_assistants.pop(session_id, None)
        stream = self._stream_tasks.pop(session_id, None)
        if stream is not None:
            stream[1].cancel()

    def _start_pump(self, session_id: str, offset: int, seq: int) -> None:
        delivery = _TranscriptDelivery()
        self._deliveries[session_id] = delivery
        self._tasks[session_id] = asyncio.create_task(self._pump(session_id, offset, seq, delivery))

    async def _pump(self, session_id: str, offset: int, seq: int, delivery: _TranscriptDelivery) -> None:
        async def rewind(next_seq: int) -> None:
            async with self._subscription_locks[session_id]:
                watermarks = self._last_seq.get(session_id, {})
                for ws, delivered in watermarks.items():
                    watermarks[ws] = min(delivered, next_seq - 1)
                while delivery.assistants and delivery.assistants[-1][0] >= next_seq:
                    delivery.assistants.pop()

        try:
            async for msg in sessions.tail_messages(
                session_id, offset, seq,
                daemon_poll_lock=self._transcript_locks.setdefault(session_id, asyncio.Lock()),
                on_daemon_rewind=rewind,
                daemon_wake=delivery.wake,
            ):
                if msg.get("role") in ("user", "assistant"):
                    sessions.note_session_activity()
                if msg.get("role") == "assistant":
                    committed = self._committed_assistants.setdefault(session_id, [])
                    committed.append((msg.get("ts"), msg.get("responseId")))
                    del committed[:-64]
                await self.broadcast(session_id, {"op": "msg", "sessionId": session_id,
                                                  "message": msg})
                if msg.get("role") == "assistant" and msg.get("stopReason") not in ("toolUse", "aborted", "error"):
                    delivery.assistants.append((msg["seq"], msg.get("ts"), msg.get("responseId")))
                    delivery.changed.set()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("pump failed for %s", session_id)
        finally:
            delivery.changed.set()

    def _stream_is_committed(self, session_id: str, snapshot: dict) -> bool:
        if not snapshot.get("done"):
            return False
        message_ts = snapshot.get("messageTs")
        response_id = snapshot.get("responseId")
        return any(
            response_id == committed_response_id
            if response_id is not None and committed_response_id is not None
            else message_ts is not None and message_ts == committed_ts
            for committed_ts, committed_response_id in self._committed_assistants.get(session_id, ())
        )

    @staticmethod
    def _stream_payload(session_id: str, snapshot: dict) -> dict:
        payload = {"op": "msg.delta", "sessionId": session_id, **snapshot}
        text = payload.get("text")
        if isinstance(text, str):
            payload["text"] = sessions.rewrite_local_paths(text)
        return payload

    async def send_stream_snapshot(self, ws: WebSocket, session_id: str) -> None:
        run = runner.get_run(session_id)
        if run is None or not run.running:
            return
        stream = self._stream_tasks.get(session_id)
        if stream is None or stream[0] is not run or stream[1].done():
            while not run.stream_queue.empty():
                try:
                    run.stream_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
        snapshot = run.stream_snapshot
        if snapshot and not self._stream_is_committed(session_id, snapshot):
            await _send(ws, self._stream_payload(session_id, snapshot))

    def ensure_stream(self, run: "runner.Run") -> None:
        sid = run.session_id
        if not sid:
            return
        stream = self._stream_tasks.get(sid)
        if stream is not None:
            previous_run, task = stream
            if previous_run is run and not task.done():
                return
            task.cancel()
        self._stream_tasks[sid] = (run, asyncio.create_task(self.watch_stream(run)))

    async def watch_stream(self, run: "runner.Run") -> None:
        sid = run.session_id
        if not sid:
            return
        try:
            async for snapshot in runner.stream_events(run):
                if not self._stream_is_committed(sid, snapshot):
                    await self.broadcast(sid, self._stream_payload(sid, snapshot))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("stream pump failed for %s", sid)

    def monitor_run(self, run: runner.Run) -> None:
        self.ensure_stream(run)
        asyncio.create_task(self.watch_run(run))

    async def _wait_for_final_message(self, session_id: str, run: runner.Run) -> None:
        """Release completion after the transcript pump sends this run's final assistant message."""
        grace = config.JSONL_POLL_SEC * 3
        delivery = self._deliveries.get(session_id)
        if delivery is None or run.is_aborted or run.error or run.exit_code:
            await asyncio.sleep(grace)
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + grace
        try:
            async with asyncio.timeout_at(deadline):
                await run.stream_finished.wait()
                snapshot = run.stream_snapshot
                if run.stream_has_final_message and snapshot and snapshot.get("runId") == run.stream_id:
                    response_id = snapshot.get("responseId")
                    timestamp = snapshot.get("messageTs")
                    requested_read = False
                    while self._deliveries.get(session_id) is delivery:
                        delivery.changed.clear()
                        for seq, ts, rid in reversed(delivery.assistants):
                            if seq < run.canonical_start_seq:
                                continue
                            if response_id and rid:
                                same_message = response_id == rid
                            else:
                                same_message = (type(timestamp) in (int, float) and timestamp == ts
                                                and timestamp >= int(run.started_at * 1000))
                            if same_message:
                                return
                        if not requested_read:
                            delivery.wake.set()
                            requested_read = True
                        await delivery.changed.wait()
                await asyncio.sleep(max(0, deadline - loop.time()))
        except TimeoutError:
            pass

    async def watch_run(self, run: "runner.Run") -> None:
        """Broadcast completion after the CLI exits and the final transcript message has had time to arrive."""
        sid = run.session_id
        if not sid:
            return
        tracker = run_alerts.SuspensionTracker()
        monitor = (asyncio.create_task(self._watch_suspension(sid, run, tracker))
                   if self.run_alerts.enabled and run.running else None)
        try:
            while run.running:
                await asyncio.sleep(0.4)
        finally:
            if monitor:
                monitor.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await monitor
        await self._wait_for_final_message(sid, run)
        sessions.invalidate_index()   # 목록 캐시(TTL 4s)를 기다리지 않고 즉시 반영
        payload = {
            "op": "run.done", "sessionId": sid, "runId": run.stream_id,
            "exitCode": run.exit_code, "aborted": run.is_aborted,
        }
        if run.error or run.exit_code:
            payload["message"] = runner.safe_run_error(run.error or run.output)
        notifications = [push_ntfy(sid, run)]
        if not run.is_aborted:
            notifications.append(self._push_answer(sid, run, tracker))
        await asyncio.gather(self.broadcast(sid, payload), *notifications)
        log.info("run.done broadcast session=%s", sid)

    async def _watch_suspension(self, session_id: str, run: "runner.Run",
                                tracker: run_alerts.SuspensionTracker) -> None:
        """Observe native suspensions even when the phone is closed and the CLI is still alive."""
        while run.running and not run.is_aborted:
            try:
                session = await daemon.call("sessions.get", {"accountId": ACCOUNT_ID, "sessionId": session_id})
                event_id = tracker.observe(session)
                if event_id and run.running and not run.is_aborted:
                    self.run_alerts.notify(session_id, run.stream_id, "Needs you",
                                          session.get("title") or "Conversation", "Your input is needed.",
                                          event_id=event_id)
            except Exception as exc:
                log.debug("Suspension lookup unavailable (%s)", type(exc).__name__)
            await asyncio.sleep(_SUSPENSION_POLL_SEC)

    async def _push_answer(self, session_id: str, run: "runner.Run",
                           tracker: run_alerts.SuspensionTracker) -> None:
        try:
            deadline = time.monotonic() + 2
            while not run.stream_complete and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
            snapshot = run.stream_snapshot
            text = sessions.rewrite_local_paths(snapshot["text"]) if snapshot and snapshot.get("done") is True else ""
            if not text:
                messages, _offset = await sessions.load_messages(session_id)
                text = next(("\n".join(block["text"] for block in message["blocks"] if block["type"] == "text")
                             for message in reversed(messages)
                             if message["role"] == "assistant" and message["seq"] >= run.canonical_start_seq
                             and type(message.get("ts")) in (int, float)
                             and message["ts"] <= run.finished_at * 1000), "")
            if not run.is_aborted:
                title = "New response"
                session = {}
                try:
                    session = await daemon.call("sessions.get", {"accountId": ACCOUNT_ID, "sessionId": session_id})
                    title = session.get("title") or title
                except Exception:
                    log.warning("notification title unavailable session=%s", session_id, exc_info=True)
                if self.run_alerts.enabled and not run.is_aborted:
                    try:
                        self._notify_run_completion(session_id, run, tracker, session, title, text)
                    except Exception:
                        log.warning("Could not prepare run completion alert.", exc_info=True)
                if config.WEB_PUSH:
                    await push_notifications.complete(session_id, run.stream_id, text=text,
                                                      title=title,
                                                      has_error=bool(run.error or run.exit_code))
        except Exception:
            log.exception("Could not prepare response notification.")

    def _notify_run_completion(self, session_id: str, run: "runner.Run", tracker: run_alerts.SuspensionTracker,
                              session: dict, title: str, text: str) -> None:
        """Correlate the last daemon observation and completed answer with this run."""
        current = runner.get_run(session_id)
        event_id = tracker.observe(session) if current is None or current.stream_id == run.stream_id else None
        if event_id:
            self.run_alerts.notify(session_id, run.stream_id, "Needs you", title,
                                  "Your input is needed.", event_id=event_id)
        if run.error or run.exit_code:
            if not event_id:
                self.run_alerts.notify(session_id, run.stream_id, "Failed", title,
                                      run.error or runner.safe_run_error(run.output))
        elif run_alerts.has_draft(text or run.output):
            self.run_alerts.notify(session_id, run.stream_id, "Needs you", title,
                                  "A draft is ready for approval.", event_id="draft")
        elif not event_id:
            self.run_alerts.notify(session_id, run.stream_id, "Done", title, text or "Finished")


async def push_ntfy(session_id: str, run: "runner.Run") -> None:
    """실행 완료 푸시. 실패해도 조용히 넘어간다 — 알림 때문에 본 기능이 막히면 안 된다.

    ntfy 는 헤더로도 받지만 HTTP 헤더는 latin-1 이라 한글 제목이 깨지거나 예외가 난다.
    루트 엔드포인트에 JSON 을 던지는 형식이 UTF-8 을 제대로 처리한다.
    """
    if not config.NTFY_ENABLED or not _http:
        return
    title = config.APP_NAME
    try:
        for s in (await sessions.list_sessions(_http, limit=20))["items"]:
            if s["id"] == session_id:
                title = s["title"] or title
                break
    except Exception:
        pass
    if run.error or run.exit_code:
        tail = runner.safe_run_error(run.error or run.output)
    else:
        body = [ln for ln in (run.output or "").strip().splitlines() if ln.strip()]
        tail = "\n".join(body[-6:])[:600] or "Complete"
    try:
        await _http.post(
            config.NTFY_URL,
            json={
                "topic": config.NTFY_TOPIC,
                "title": title[:120],
                "message": tail,
                "tags": ["white_check_mark"] if run.exit_code == 0 else ["x"],
            },
            timeout=10,
        )
    except Exception:
        log.warning("ntfy push failed", exc_info=True)


hub = Hub()


def _relay_owns_turn(session_id: str, started_at: float | None) -> bool | None:
    """True when a relay run (alerted by Hub.watch_run) covers this daemon turn; None while unknown."""
    if any(run.running for run in runner._orphans):
        return None
    now = time.time()
    intervals = runner.run_intervals(session_id)
    if started_at is None:
        return any(finished is None or now - finished < 60 for _, finished in intervals)
    slack = turn_alerts.OWNERSHIP_SLACK_SEC
    return any(started - slack <= started_at <= (finished if finished is not None else now) + slack
               for started, finished in intervals)


async def _list_turn_items(value: dict) -> list:
    return await daemon.call("sessions.listPreviewItems", {"accountId": ACCOUNT_ID, **value})


turn_watcher = turn_alerts.TurnWatcher(hub.run_alerts, _list_turn_items, _relay_owns_turn,
                                       poll_sec=config.TURN_POLL_SEC)


async def _queue_changed(session_id: str, state: dict) -> None:
    await hub.broadcast(session_id, {"op": "queue.changed", "sessionId": session_id, **state})


async def _queue_is_running(session_id: str) -> bool:
    run = runner.get_run(session_id)
    if run and run.running:
        return True
    status = await sessions.session_status(_http, session_id)
    if status is None:
        raise RuntimeError("Aside session status is unavailable")
    return status == "running"


async def _start_followup(session_id: str, item: dict, *, allow_paused: bool = False) -> bool:
    prompt = _with_attachments(item)
    if not prompt:
        return False
    next_seq, expected_text = await _ensure_acceptance_marker(session_id, item, prompt)
    if await _has_user_message(session_id, next_seq, expected_text):
        return True
    async with followup_queue.launch(session_id, allow_paused=allow_paused):
        await asyncio.to_thread(daemondb.ensure_alive, session_id)
        try:
            run = await runner.continue_run(session_id, prompt)
        except FileExistsError as exc:
            if str(exc) == runner.RUN_ALREADY_RUNNING_MESSAGE:
                raise followups.RetryLater
            raise
        hub.monitor_run(run)
        await hub.broadcast(session_id, {
            "op": "run.started", "sessionId": session_id, "runId": run.stream_id,
        })
    return await _wait_for_user_message(session_id, next_seq, expected_text, run)


async def _ensure_acceptance_marker(session_id: str, item: dict,
                                    prompt: str) -> tuple[int, str]:
    expected_text = sessions.rewrite_local_paths(prompt).strip()
    next_seq = item.get("acceptanceSeq")
    if isinstance(next_seq, int):
        return next_seq, expected_text
    messages, _offset = await sessions.load_messages(session_id)
    next_seq = messages[-1]["seq"] + 1 if messages else 0
    item_id = item.get("id")
    if isinstance(item_id, str):
        await followup_queue.set_acceptance(session_id, item_id, next_seq, expected_text)
        item["acceptanceSeq"] = next_seq
        item["acceptanceText"] = expected_text
    return next_seq, expected_text


async def _has_user_message(session_id: str, next_seq: int, expected_text: str) -> bool:
    messages, _offset = await sessions.load_messages(session_id)
    return any(
        message.get("role") == "user" and message.get("seq", -1) >= next_seq
        and "".join(block.get("text", "") for block in message.get("blocks", [])
                    if block.get("type") == "text").strip() == expected_text
        for message in messages
    )


async def _wait_for_user_message(session_id: str, next_seq: int, expected_text: str,
                                 run: "runner.Run") -> bool:
    while True:
        try:
            if await _has_user_message(session_id, next_seq, expected_text):
                return True
        except OSError:
            pass
        if not run.running:
            break
        await asyncio.sleep(0.1)
    await asyncio.sleep(config.JSONL_POLL_SEC * 3)
    try:
        if await _has_user_message(session_id, next_seq, expected_text):
            return True
    except OSError:
        pass
    return False


async def _deliver_steer(session_id: str, item: dict) -> bool:
    prompt = _with_attachments(item)
    if not prompt:
        return False
    await _ensure_acceptance_marker(session_id, item, prompt)
    if await _queue_is_running(session_id):
        if await runner.steer(session_id, prompt):
            return True
        if await _queue_is_running(session_id):
            return False
    try:
        return await _start_followup(session_id, item, allow_paused=True)
    except followups.RetryLater:
        return await runner.steer(session_id, prompt)


native_followups = native_queue.NativeQueue(_with_attachments)
followup_queue = followups.FollowupQueue(
    config.FOLLOWUPS_FILE,
    _queue_is_running,
    _start_followup,
    _queue_changed,
    native_followups,
)
home_snapshot.store._followup_queue = followup_queue

_RUN_REQUEST_TTL_SEC = 10 * 60
_RUN_REQUEST_MAX = 256
_run_requests: dict[str, dict] = {}


def _prune_run_requests() -> None:
    cutoff = time.monotonic() - _RUN_REQUEST_TTL_SEC
    expired = [request_id for request_id, item in _run_requests.items()
               if item["status"] != "pending" and item["updatedAt"] < cutoff]
    for request_id in expired:
        _run_requests.pop(request_id, None)


def _begin_run_request(request_id: str) -> tuple[dict | None, bool]:
    _prune_run_requests()
    existing = _run_requests.get(request_id)
    if existing:
        return existing, False
    if len(_run_requests) >= _RUN_REQUEST_MAX:
        completed = sorted(
            ((item["updatedAt"], rid) for rid, item in _run_requests.items()
             if item["status"] != "pending"),
        )
        while len(_run_requests) >= _RUN_REQUEST_MAX and completed:
            _run_requests.pop(completed.pop(0)[1], None)
    if len(_run_requests) >= _RUN_REQUEST_MAX:
        return None, False
    item = {"status": "pending", "updatedAt": time.monotonic()}
    _run_requests[request_id] = item
    return item, True


def _finish_run_request(request_id: str, status: str, *, session_id: str | None = None,
                        run_id: str | None = None,
                        message: str | None = None) -> None:
    item = {"status": status, "updatedAt": time.monotonic()}
    if session_id:
        item["sessionId"] = session_id
    if run_id:
        item["runId"] = run_id
    if message:
        item["message"] = message
    _run_requests[request_id] = item


def _public_run_request(item: dict) -> dict:
    return {key: item[key] for key in ("status", "sessionId", "runId", "message") if key in item}


async def _send_run_request(ws: WebSocket, request_id: str, item: dict) -> None:
    status = item["status"]
    if status == "started":
        await _send(ws, {"op": "run.started", "requestId": request_id,
                         "sessionId": item["sessionId"], "runId": item["runId"]})
    elif status == "error":
        await _send(ws, {"op": "error", "requestId": request_id,
                         "message": item["message"]})
    else:
        await _send(ws, {"op": "run.pending", "requestId": request_id})


async def _claim_run_request(ws: WebSocket, request_id) -> tuple[str | None, bool]:
    if request_id is None:
        return None, True
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request_id):
        await _send(ws, {"op": "error", "requestId": request_id,
                         "message": "Invalid requestId"})
        return None, False
    item, is_new = _begin_run_request(request_id)
    if item is None:
        await _send(ws, {"op": "error", "requestId": request_id,
                         "message": "Too many run requests are pending. Try again shortly."})
        return None, False
    if not is_new:
        await _send_run_request(ws, request_id, item)
        return request_id, False
    return request_id, True


@app.get("/api/run-requests/{request_id}", dependencies=[Auth])
async def api_run_request(request_id: str):
    _prune_run_requests()
    item = _run_requests.get(request_id)
    if not item:
        raise HTTPException(404, "Unknown or expired run request")
    return _public_run_request(item)


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    headers = []
    if config.BEARER:
        header = _header_token(ws)
        has_bearer = header is not None
        supplied = header if has_bearer else ws.cookies.get(COOKIE, "")
        origin = ws.headers.get("origin")
        host = ws.headers.get("host", "")
        is_origin_allowed = True
        if not has_bearer and origin:
            try:
                is_origin_allowed = urlsplit(origin).netloc.lower() == host.lower()
            except ValueError:
                is_origin_allowed = False
        if not is_origin_allowed or not await _is_valid_token(supplied):
            await ws.close(code=4401)
            return
        if not has_bearer:
            renewal = Response()
            _set_login_cookie(renewal, supplied, secure=ws.url.scheme == "wss")
            headers.append((b"set-cookie", renewal.headers["set-cookie"].encode("latin-1")))
    await ws.accept(headers=headers)
    if config.BEARER:
        hub.socket_digests[ws] = devices.token_digest(supplied)
        if not _current_token(supplied):
            await hub.close_revoked(ws)
            return
    hub.clients.add(ws)
    hb = asyncio.create_task(_heartbeat(ws))
    try:
        await ws.send_text(json.dumps({"op": "hello", "running": runner.running_ids()}))
        while True:
            raw = await ws.receive_text()
            if config.BEARER and not _current_token(supplied):
                await hub.close_revoked(ws)
                return
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                await _send(ws, {"op": "error", "message": "Invalid message"})
                continue
            try:
                await _handle_ws(ws, msg)
            except HTTPException as error:
                request_id = msg.get("requestId")
                pending = _run_requests.get(request_id) if isinstance(request_id, str) else None
                if msg.get("op") in ("run", "continue") and pending and pending["status"] == "pending":
                    _finish_run_request(request_id, "error", message=str(error.detail))
                await _send(ws, {"op": "error", "requestId": request_id, "message": error.detail})
    except WS_DISCONNECT_ERRORS:
        pass
    except Exception:
        log.exception("ws error")
    finally:
        hb.cancel()
        hub.socket_digests.pop(ws, None)
        hub.clients.discard(ws)
        hub.unsubscribe(ws)
        with contextlib.suppress(Exception):
            await ws.close()


async def _heartbeat(ws: WebSocket) -> None:
    """CF Free/Pro 는 100초 무통신이면 WS 를 끊는다. 20초마다 살아있다고 알린다."""
    try:
        while True:
            await asyncio.sleep(config.WS_HEARTBEAT_SEC)
            if config.BEARER:
                digest = hub.socket_digests.get(ws)
                if digest is None:
                    return
                if digest != devices.token_digest(config.BEARER) and not await device_store.authenticate(digest):
                    await hub.close_revoked(ws)
                    return
            await ws.send_text(json.dumps({"op": "ping", "t": int(time.time())}))
    except (asyncio.CancelledError, Exception):
        return


async def _send(ws: WebSocket, payload: dict) -> None:
    with contextlib.suppress(Exception):
        await ws.send_text(json.dumps(payload, ensure_ascii=False))


async def _handle_ws(ws: WebSocket, msg: dict) -> None:
    op = msg.get("op")
    rid = msg.get("requestId")

    if op == "pong":
        return

    if op == "ping":
        await _send(ws, {"op": "pong"})
        return

    if op == "sub":
        sid = msg.get("sessionId")
        _require_session(sid)
        from_seq, from_offset = msg.get("fromSeq", 0), msg.get("fromOffset", 0)
        if any(type(value) is not int or value < 0 for value in (from_seq, from_offset)):
            raise HTTPException(400, "Invalid subscription position")
        await hub.subscribe(ws, sid, from_seq, from_offset)
        await _send(ws, {"op": "sub.ok", "sessionId": sid, "requestId": rid})
        await hub.send_stream_snapshot(ws, sid)
        run = runner.get_run(sid)
        if run and run.running:
            hub.ensure_stream(run)
        return

    if op == "unsub":
        sid = msg.get("sessionId")
        if sid is not None and not isinstance(sid, str):
            raise HTTPException(400, "Invalid sessionId")
        hub.unsubscribe(ws, sid)
        return

    if op == "run":
        run_request_id, should_execute = await _claim_run_request(ws, rid)
        if not should_execute:
            return
        prompt = _with_attachments(msg)
        if not prompt:
            message = "prompt required"
            if run_request_id:
                _finish_run_request(run_request_id, "error", message=message)
            await _send(ws, {"op": "error", "requestId": rid, "message": message})
            return
        try:
            run = await _start_run(prompt, msg)
        except Exception as exc:
            log.exception("websocket conversation start failed")
            message = runner.safe_run_error(exc)
            if run_request_id:
                _finish_run_request(run_request_id, "error", message=message)
            await _send(ws, {"op": "error", "requestId": rid, "message": message})
            return
        if not run.session_id:
            message = runner.safe_run_error(run.error)
            if run_request_id:
                _finish_run_request(run_request_id, "error", message=message)
            await _send(ws, {"op": "error", "requestId": rid,
                             "message": message})
            return
        if run_request_id:
            _finish_run_request(run_request_id, "started", session_id=run.session_id,
                                run_id=run.stream_id)
        await hub.subscribe(ws, run.session_id, 0, 0)
        await _send(ws, {"op": "run.started", "requestId": rid,
                         "sessionId": run.session_id, "runId": run.stream_id})
        hub.monitor_run(run)
        return

    if op == "continue":
        run_request_id, should_execute = await _claim_run_request(ws, rid)
        if not should_execute:
            return
        sid = msg.get("sessionId")
        _require_session(sid)
        prompt = _with_attachments(msg)
        if not sid or not prompt:
            message = "sessionId/prompt required"
            if run_request_id:
                _finish_run_request(run_request_id, "error", message=message)
            await _send(ws, {"op": "error", "requestId": rid, "message": message})
            return
        existing = runner.get_run(sid)
        if existing and existing.running:
            message = runner.RUN_ALREADY_RUNNING_MESSAGE
            if run_request_id:
                _finish_run_request(run_request_id, "error", message=message)
            await _send(ws, {"op": "error", "requestId": rid,
                             "message": message})
            return
        # 데몬이 퍼지한 세션이면(재시작으로 잊음) 레지스트리 행을 재삽입해 되살린다.
        try:
            await asyncio.to_thread(daemondb.ensure_alive, sid)
            _msgs, offset = await sessions.load_messages(sid)
            await hub.subscribe(ws, sid, _msgs[-1]["seq"] + 1 if _msgs else 0, offset)
            run = await runner.continue_run(sid, prompt)
        except Exception as exc:
            log.exception("websocket conversation continue failed session=%s", sid)
            message = runner.safe_run_error(exc)
            if run_request_id:
                _finish_run_request(run_request_id, "error", message=message)
            await _send(ws, {"op": "error", "requestId": rid, "message": message})
            return
        if run_request_id:
            _finish_run_request(run_request_id, "started", session_id=sid,
                                run_id=run.stream_id)
        await _send(ws, {"op": "run.started", "requestId": rid,
                         "sessionId": sid, "runId": run.stream_id})
        hub.monitor_run(run)
        return

    if op == "abort":
        sid = msg.get("sessionId")
        if sid is not None:
            _require_session(sid)
            await followup_queue.pause(sid)
        await _send(ws, {"op": "abort.ok", "requestId": rid,
                         "aborted": (await runner.abort(sid)) if sid else False})
        return

    if op == "tabs":
        try:
            tabs = await browser.list_tabs(force=bool(msg.get("refresh")))
        except Exception as exc:
            log.exception("websocket browser tab listing failed")
            await _send(ws, {"op": "error", "requestId": rid,
                             "message": runner.safe_run_error(exc)})
            return
        await _send(ws, {"op": "tabs", "requestId": rid, "count": len(tabs), "tabs": _public_tabs(tabs)})
        return

    await _send(ws, {"op": "error", "requestId": rid, "message": f"unknown op: {op}"})


# ------------------------------------------------------------------ SPA 셸
# 클라이언트 라우팅용. 반드시 "맨 마지막"에 등록해야 한다 — FastAPI 는 선언 순서로
# 매칭하므로, 위에 두면 /api/* 를 전부 삼킨다.
# 느슨한 catch-all 대신 화이트리스트를 쓴다. /api 오타가 200 HTML 로 돌아오면
# 디버깅이 괴로워진다 — 없는 주소는 정직하게 404 여야 한다.
_SPA_PATHS = re.compile(r"tabs|settings|workspace|files|c/[A-Za-z0-9_-]{1,64}")


@app.get("/{path:path}")
async def spa_shell(path: str):
    if not _SPA_PATHS.fullmatch(path):
        raise HTTPException(404, "not found")
    return await web_index()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="info",
                ws_ping_interval=None, ws_ping_timeout=None)
