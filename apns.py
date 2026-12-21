"""Native iPhone alerts through Apple Push Notification service (token-based, HTTP/2).

The relay signs a short-lived ES256 provider token with the team's .p8 key and posts one
alert per registered device token. Key material is read from disk by path and never logged.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from collections import Counter, deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

import config

log = logging.getLogger("aside-relay.apns")

HOSTS = {"production": "https://api.push.apple.com", "development": "https://api.sandbox.push.apple.com"}
ENVIRONMENTS = {"production": "production", "development": "development", "sandbox": "development"}
MAX_PAYLOAD_BYTES = 4096
TOKEN_REFRESH_SEC = 50 * 60  # Apple rejects provider tokens older than one hour.
PUSH_TIMEOUT_SEC = 10
RETRY_BACKOFF_SEC = 1.0
CLI_DELIVERY_TIMEOUT_SEC = 17
TOKEN_LIMIT = 16
_DEVICE_TOKEN = re.compile(r"[0-9a-f]{64,200}")
_TOPIC = re.compile(r"[A-Za-z0-9.-]{1,155}")
_SESSION = re.compile(r"[A-Za-z0-9_-]{1,64}")
# Reasons that prove the stored token can never succeed for this app and environment.
_AUTHORIZATION = {"authorized", "provisional", "ephemeral", "denied", "notDetermined"}
_DEAD_TOKEN = {"BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic"}


class _RedactDeviceTokens(logging.Filter):
    """httpx logs every request URL, which for APNs contains the full device token."""

    _PATH = re.compile(r"(/3/device/)[0-9a-f]+?([0-9a-f]{8})\b")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(self._PATH.sub(r"\1…\2", str(arg)) if "/3/device/" in str(arg) else arg
                                for arg in record.args)
        return True


logging.getLogger("httpx").addFilter(_RedactDeviceTokens())


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def mask(token: str) -> str:
    """Show only enough of a device token to tell registrations apart in logs."""
    return f"…{token[-8:]}" if token else "?"


@dataclass(frozen=True)
class ApnsConfig:
    key_id: str
    team_id: str
    key_path: Path
    topic: str
    environment: str

    @classmethod
    def load(cls, env_file: Path | None = None) -> "ApnsConfig | None":
        """Read KEY=VALUE lines, letting real APNS_* environment variables win."""
        values: dict[str, str] = {}
        path = env_file if env_file is not None else config.APNS_ENV_FILE
        try:
            for line in path.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    values[key.strip()] = value.strip().strip('"').strip("'")
        except OSError:
            pass
        for key in ("APNS_KEY_ID", "APNS_TEAM_ID", "APNS_KEY_PATH", "APNS_TOPIC", "APNS_ENV"):
            if os.environ.get(key):
                values[key] = os.environ[key]
        key_id, team_id = values.get("APNS_KEY_ID", ""), values.get("APNS_TEAM_ID", "")
        topic = values.get("APNS_TOPIC", "")
        environment = ENVIRONMENTS.get(values.get("APNS_ENV", "production").lower())
        key_path = values.get("APNS_KEY_PATH") or (str(path.parent / f"AuthKey_{key_id}.p8") if key_id else "")
        if not (re.fullmatch(r"[A-Z0-9]{10}", key_id) and re.fullmatch(r"[A-Z0-9]{10}", team_id)
                and _TOPIC.fullmatch(topic) and environment and key_path):
            return None
        return cls(key_id, team_id, Path(key_path).expanduser(), topic, environment)


class TokenSigner:
    """Cache one ES256 provider token and renew it well before Apple's one-hour limit."""

    def __init__(self, key_pem: bytes, key_id: str, team_id: str, clock=time.time) -> None:
        key = serialization.load_pem_private_key(key_pem, password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
            raise ValueError("APNs key must be an EC P-256 private key.")
        self._key = key
        self.key_id = key_id
        self.team_id = team_id
        self._clock = clock
        self._token: str | None = None
        self._issued = 0.0

    def token(self) -> str:
        now = self._clock()
        if self._token is None or now - self._issued >= TOKEN_REFRESH_SEC:
            self._token = self.sign(int(now))
            self._issued = now
        return self._token

    def invalidate(self) -> None:
        self._token = None

    def sign(self, issued_at: int) -> str:
        header = _b64url(json.dumps({"alg": "ES256", "kid": self.key_id}, separators=(",", ":")).encode())
        claims = _b64url(json.dumps({"iss": self.team_id, "iat": issued_at}, separators=(",", ":")).encode())
        signing_input = f"{header}.{claims}".encode()
        r, s = decode_dss_signature(self._key.sign(signing_input, ec.ECDSA(hashes.SHA256())))
        # JWS ES256 uses the fixed-width R || S form, not DER.
        return f"{header}.{claims}.{_b64url(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def build_payload(title: str, body: str, *, session_id: str = "", run_id: str = "", event: str = "",
                  push_id: str = "") -> bytes:
    """Return a compact alert under Apple's 4 KB limit, shortening only the body."""
    message: dict = {"aps": {"alert": {"title": title[:120], "body": body}, "sound": "default"}}
    if session_id and _SESSION.fullmatch(session_id):
        message["aps"]["thread-id"] = session_id
        message["sessionId"] = session_id
        message["path"] = f"/c/{session_id}"
    for key, value in (("runId", run_id), ("event", event), ("pushId", push_id)):
        if value:
            message[key] = value[:80]

    def encode() -> bytes:
        return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode()

    data = encode()
    if len(data) > MAX_PAYLOAD_BYTES:
        low, high = 0, len(body)
        while low < high:
            middle = (low + high + 1) // 2
            message["aps"]["alert"]["body"] = body[:middle] + "…"
            if len(encode()) <= MAX_PAYLOAD_BYTES:
                low = middle
            else:
                high = middle - 1
        message["aps"]["alert"]["body"] = body[:low] + "…"
        data = encode()
    return data


def normalize_registration(payload: dict) -> dict:
    """Validate a device's registration request."""
    token = payload.get("token")
    environment = ENVIRONMENTS.get(str(payload.get("environment") or "production").lower())
    bundle = payload.get("bundleId")
    authorization = payload.get("authorization")
    if not isinstance(token, str) or not _DEVICE_TOKEN.fullmatch(token.lower()) or len(token) % 2:
        raise ValueError("Invalid APNs device token.")
    if environment is None:
        raise ValueError("Invalid APNs environment.")
    if bundle is not None and (not isinstance(bundle, str) or not _TOPIC.fullmatch(bundle)):
        raise ValueError("Invalid bundle identifier.")
    if authorization is not None and authorization not in _AUTHORIZATION:
        raise ValueError("Invalid notification authorization.")
    return {"token": token.lower(), "environment": environment, "bundleId": bundle,
            "authorization": authorization}


class TokenStore:
    """Private JSON registry of APNs device tokens, keyed by token, linked to paired devices."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.records: dict[str, dict] = {}
        try:
            rows = json.loads(path.read_text())
            if isinstance(rows, dict):
                for token, row in rows.items():
                    if isinstance(row, dict) and isinstance(token, str) and _DEVICE_TOKEN.fullmatch(token):
                        self.records[token] = row
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            log.error("Could not read saved APNs device tokens.")

    def _save(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(self.records, stream)
            os.replace(tmp, self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def register(self, token: str, *, environment: str, device_id: str | None, bundle_id: str | None,
                 authorization: str | None = None) -> None:
        with self._lock:
            now = int(time.time() * 1000)
            records = dict(self.records)
            if device_id:
                # One live token per paired phone: iOS issues a new one after restore or reinstall.
                records = {key: row for key, row in records.items()
                           if row.get("deviceId") != device_id or key == token}
            previous = records.get(token, {})
            if token not in records and len(records) >= TOKEN_LIMIT:
                oldest = min(records, key=lambda key: records[key].get("updatedAt", 0))
                del records[oldest]
            records[token] = {"environment": environment, "deviceId": device_id, "bundleId": bundle_id,
                              "authorization": authorization, "createdAt": previous.get("createdAt", now), "updatedAt": now}
            self.records = records
            self._save()

    def remove(self, token: str) -> bool:
        with self._lock:
            if token not in self.records:
                return False
            self.records = {key: row for key, row in self.records.items() if key != token}
            self._save()
            return True

    def remove_device(self, device_id: str) -> int:
        with self._lock:
            kept = {key: row for key, row in self.records.items() if row.get("deviceId") != device_id}
            removed = len(self.records) - len(kept)
            if removed:
                self.records = kept
                self._save()
            return removed


@dataclass
class Result:
    token: str
    status: int | None
    apns_id: str | None = None
    reason: str | None = None
    push_id: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == 200

    def public(self) -> dict:
        return {"token": mask(self.token), "status": self.status, "apnsId": self.apns_id, "reason": self.reason,
                "pushId": self.push_id, "at": int(time.time() * 1000)}


class ApnsSender:
    """Deliver alerts to every registered device; a failure is reported, never raised."""

    def __init__(self, settings: ApnsConfig | None, store: TokenStore, *,
                 transport: httpx.AsyncBaseTransport | None = None, signer: TokenSigner | None = None) -> None:
        self.settings = settings
        self.store = store
        self._transport = transport
        self._signer = signer
        self._client: httpx.AsyncClient | None = None
        self._inflight: Counter[httpx.AsyncClient] = Counter()
        self._slots = asyncio.Semaphore(4)
        self.results: deque[dict] = deque(maxlen=20)
        self.receipts: deque[dict] = deque(maxlen=20)
        self.error: str | None = None
        if settings is not None and signer is None:
            try:
                self._signer = TokenSigner(settings.key_path.read_bytes(), settings.key_id, settings.team_id)
            except (OSError, ValueError) as error:
                self.error = type(error).__name__
                log.error("APNs disabled: key unreadable (%s).", type(error).__name__)

    @property
    def configured(self) -> bool:
        return self.settings is not None and self._signer is not None

    @property
    def active(self) -> bool:
        """Only claim delivery when a device has registered to receive it."""
        return self.configured and bool(self.store.records)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(http2=self._transport is None, transport=self._transport,
                                             timeout=httpx.Timeout(PUSH_TIMEOUT_SEC, connect=7.0))
        return self._client

    @asynccontextmanager
    async def _connection(self):
        """Detach failed pools immediately; the last borrower closes the retired pool."""
        client = self._http()
        self._inflight[client] += 1
        try:
            yield client
        except httpx.TransportError:
            if self._transport is None and self._client is client:
                self._client = None
            raise
        finally:
            self._inflight[client] -= 1
            if not self._inflight[client]:
                del self._inflight[client]
                if self._client is not client:
                    try:
                        await client.aclose()
                    except Exception as error:
                        log.warning("Closing retired APNs connection failed (%s).", type(error).__name__)

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None and client not in self._inflight:
            await client.aclose()

    async def send(self, title: str, body: str, *, session_id: str = "", run_id: str = "",
                   event: str = "") -> list[Result]:
        """Return one result per registered token; an empty list means nothing was attempted."""
        if not self.configured:
            return []
        push_id = str(uuid.uuid4())
        payload = build_payload(title, body, session_id=session_id, run_id=run_id, event=event, push_id=push_id)
        collapse = f"{run_id}:{event}".encode()[:64].decode(errors="ignore") if run_id else None
        results = await asyncio.gather(*(self._send_one(token, dict(row), payload, collapse, push_id)
                                         for token, row in list(self.store.records.items())))
        return list(results)

    async def _send_one(self, token: str, row: dict, payload: bytes, collapse: str | None,
                        push_id: str | None = None) -> Result:
        assert self.settings is not None and self._signer is not None
        host = HOSTS.get(row.get("environment"), HOSTS[self.settings.environment])
        topic = self.settings.topic
        result = Result(token, None)
        async with self._slots:
            transport_retried = token_refreshed = False
            while True:
                headers = {
                    "authorization": f"bearer {self._signer.token()}",
                    "apns-topic": topic, "apns-push-type": "alert", "apns-priority": "10",
                    "apns-expiration": str(int(time.time()) + 3600),
                }
                if collapse:
                    headers["apns-collapse-id"] = collapse
                try:
                    async with self._connection() as client:
                        response = await client.post(f"{host}/3/device/{token}", content=payload, headers=headers)
                except Exception as error:
                    # A read/write failure can follow delivery. Only replay those alerts
                    # when the caller supplied a collapse ID for APNs to coalesce.
                    transient = isinstance(error, (httpx.ConnectTimeout, httpx.ConnectError,
                                                   httpx.PoolTimeout, httpx.RemoteProtocolError))
                    if collapse and isinstance(error, (httpx.ReadError, httpx.WriteError)):
                        transient = True
                    if transient and not transport_retried:
                        transport_retried = True
                        await asyncio.sleep(RETRY_BACKOFF_SEC)
                        continue
                    result = Result(token, None, reason=type(error).__name__)
                    break
                reason = None
                if response.status_code != 200:
                    try:
                        reason = response.json().get("reason")
                    except ValueError:
                        reason = None
                result = Result(token, response.status_code, response.headers.get("apns-id"), reason)
                if response.status_code == 403 and reason == "ExpiredProviderToken" and not token_refreshed:
                    token_refreshed = True
                    self._signer.invalidate()
                    continue
                break
        result.push_id = push_id
        if result.ok:
            log.info("APNs accepted alert (status=200 apns-id=%s token=%s).", result.apns_id, mask(token))
        else:
            log.warning("APNs delivery failed (status=%s reason=%s token=%s).", result.status, result.reason,
                        mask(token))
            if result.reason in _DEAD_TOKEN or result.status == 410:
                await asyncio.to_thread(self.store.remove, token)
            if result.reason in ("InvalidProviderToken", "ExpiredProviderToken"):
                self._signer.invalidate()
        self.results.append(result.public())
        return result

    def receipt(self, payload: dict) -> dict:
        """Record the app's report that an alert reached the phone or was opened."""
        event = payload.get("event")
        push_id = payload.get("pushId")
        if event not in ("presented", "opened", "delivered") or (
                push_id is not None and (not isinstance(push_id, str) or len(push_id) > 80)):
            raise ValueError("Invalid receipt.")
        record = {"event": event, "pushId": push_id, "at": int(time.time() * 1000)}
        self.receipts.append(record)
        log.info("APNs receipt from device (event=%s pushId=%s).", event, push_id)
        return record

    def status(self) -> dict:
        settings = self.settings
        return {
            "configured": self.configured,
            "error": self.error,
            "topic": settings.topic if settings else None,
            "environment": settings.environment if settings else None,
            "tokens": [{"token": mask(token), "environment": row.get("environment"),
                        "deviceId": row.get("deviceId"), "authorization": row.get("authorization"),
                        "updatedAt": row.get("updatedAt")}
                       for token, row in self.store.records.items()],
            "results": list(self.results),
            "receipts": list(self.receipts),
        }


def create() -> ApnsSender:
    return ApnsSender(ApnsConfig.load(), TokenStore(config.APNS_TOKENS_FILE))


async def _cli(title: str, body: str, session_id: str, event: str = "Test", run_id: str = "cli-test") -> int:
    """Send without the bridge process, so the watchdog can alert while the bridge is down."""
    sender = create()
    if not sender.configured:
        print(f"APNs not configured ({sender.error or 'missing settings'}).")
        return 2
    try:
        results = await asyncio.wait_for(
            sender.send(title, body, session_id=session_id, run_id=run_id, event=event),
            timeout=CLI_DELIVERY_TIMEOUT_SEC,
        )
    except asyncio.TimeoutError:
        print("APNs delivery timed out.")
        return 1
    finally:
        await sender.close()
    if not results:
        print("No registered device tokens.")
        return 3
    for result in results:
        print(json.dumps(result.public()))
    return 0 if all(result.ok for result in results) else 1


if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="Send a test alert to every registered iPhone.")
    parser.add_argument("--title", default="Aside Relay")
    parser.add_argument("--body", default="Test notification from your Mac.")
    parser.add_argument("--session", default="")
    parser.add_argument("--event", default="Test")
    parser.add_argument("--run-id", default="cli-test", help="Alerts with the same run id and event replace each other.")
    arguments = parser.parse_args()
    sys.exit(asyncio.run(_cli(arguments.title, arguments.body, arguments.session, arguments.event, arguments.run_id)))
