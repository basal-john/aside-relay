"""One-time pairing codes and the relay's private device registry."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import tempfile
import threading
import uuid
from collections import deque
from pathlib import Path
from time import monotonic, time

ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
PAIR_SECONDS = 600


class PairingLimit(Exception):
    """The owner must wait for a code slot or for the claim lockout to end."""


class InvalidCode(Exception):
    """The supplied code cannot be redeemed."""


class InvalidDeviceName(Exception):
    """A device name must be nonempty and suitable for display as JSON text."""


def token_digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _now_ms() -> int:
    return int(time() * 1000)


class DeviceStore:
    """Serialize registry updates and pairing state within the relay process."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._codes: dict[str, float] = {}
        self._failures: deque[float] = deque()
        self._locked_until = 0.0
        self._unreadable = False
        self._records = self._read()

    def _read(self) -> dict[str, dict]:
        """Load a single snapshot, rejecting the entire registry if any row is invalid."""
        try:
            rows = json.loads(self.path.read_text())
            if not isinstance(rows, list):
                raise ValueError
            records = {}
            ids = set()
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError
                digest = row["tokenHash"]
                if (not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
                        or not isinstance(row["id"], str) or not isinstance(row["name"], str)
                        or type(row["createdAt"]) is not int or type(row["lastSeenAt"]) is not int
                        or row["id"] in ids or digest in records):
                    raise ValueError
                records[digest] = row
                ids.add(row["id"])
            return records
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, RecursionError):
            logging.getLogger(__name__).warning("Device registry unreadable. Device authentication is disabled.")
            self._unreadable = True
            return {}

    def _write(self, records: dict[str, dict]) -> None:
        """Publish the new authentication index only after the private file is replaced."""
        if self._unreadable:
            raise OSError("Device registry unavailable")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(list(records.values()), stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
            self._records = records
        finally:
            Path(tmp).unlink(missing_ok=True)

    def start(self) -> dict:
        """Issue one code without evicting any outstanding valid code."""
        with self._lock:
            now = monotonic()
            self._failures.clear()
            self._locked_until = 0.0
            self._codes = {key: expiry for key, expiry in self._codes.items() if expiry > now}
            if len(self._codes) >= 3:
                raise PairingLimit
            while True:
                raw = "".join(secrets.choice(ALPHABET) for _ in range(8))
                code = f"{raw[:4]}-{raw[4:]}"
                key = token_digest(code)
                if key not in self._codes:
                    break
            self._codes[key] = now + PAIR_SECONDS
            return {"code": code, "expiresAt": _now_ms() + PAIR_SECONDS * 1000}

    def claim(self, code: str, name: str) -> dict:
        """Consume the matching code only after its new device is durably registered."""
        with self._lock:
            now = monotonic()
            if now < self._locked_until:
                raise PairingLimit
            candidate = token_digest(code if len(code) == 9 and code.isascii() else "")
            match = None
            for key, expiry in self._codes.items():
                if secrets.compare_digest(key, candidate) and expiry > now:
                    match = key
            if match is None:
                while self._failures and self._failures[0] <= now - PAIR_SECONDS:
                    self._failures.popleft()
                self._failures.append(now)
                if len(self._failures) >= 5:
                    self._locked_until = now + PAIR_SECONDS
                    self._failures.clear()
                    raise PairingLimit
                raise InvalidCode
            if not name or len(name) > 128 or not name.isprintable():
                raise InvalidDeviceName
            token = secrets.token_urlsafe(32)
            device_id = str(uuid.uuid4())
            timestamp = _now_ms()
            digest = token_digest(token)
            record = {"id": device_id, "name": name, "createdAt": timestamp,
                      "lastSeenAt": timestamp, "tokenHash": digest}
            self._write({**self._records, digest: record})
            del self._codes[match]
            return {"deviceId": device_id, "deviceToken": token}

    def device_id(self, digest: str) -> str | None:
        """Resolve a credential from the most recently committed snapshot."""
        record = self._records.get(digest)
        return record["id"] if record is not None else None

    async def authenticate(self, digest: str) -> bool:
        """Only dispatch a writer when the cached device is due for a last-seen update."""
        record = self._records.get(digest)
        if record is None:
            return False
        if _now_ms() - record["lastSeenAt"] >= 60_000:
            return await asyncio.to_thread(self._touch, digest)
        return True

    def _touch(self, digest: str) -> bool:
        with self._lock:
            record = self._records.get(digest)
            if record is None:
                return False
            now = _now_ms()
            if now - record["lastSeenAt"] >= 60_000:
                self._write({**self._records, digest: {**record, "lastSeenAt": now}})
            return True

    def list_devices(self) -> list[dict]:
        """Return only fields that paired clients may see."""
        return [{key: row[key] for key in ("id", "name", "createdAt", "lastSeenAt")}
                for row in self._records.values()]

    def revoke(self, device_id: str) -> str | None:
        """Remove one credential and return its digest for closing active sockets."""
        with self._lock:
            for digest, row in self._records.items():
                if row["id"] == device_id:
                    remaining = self._records.copy()
                    del remaining[digest]
                    self._write(remaining)
                    return digest
            return None
