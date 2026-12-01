"""One-time pairing codes and the relay's private device registry."""
from __future__ import annotations

import hashlib
import json
import os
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


def _digest(value: str) -> str:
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

    def _read(self) -> list[dict]:
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return []

    def _write(self, records: list[dict]) -> None:
        """Atomically replace the registry with a private file, including on first use."""
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(records, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def start(self) -> dict:
        """Issue one code without evicting any outstanding valid code."""
        with self._lock:
            now = monotonic()
            self._codes = {key: expiry for key, expiry in self._codes.items() if expiry > now}
            if len(self._codes) >= 3:
                raise PairingLimit
            while True:
                raw = "".join(secrets.choice(ALPHABET) for _ in range(8))
                code = f"{raw[:4]}-{raw[4:]}"
                key = _digest(code)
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
            candidate = _digest(code if len(code) == 9 and code.isascii() else "")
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
            records = self._read()
            token = secrets.token_urlsafe(32)
            device_id = str(uuid.uuid4())
            timestamp = _now_ms()
            records.append({"id": device_id, "name": name, "createdAt": timestamp,
                            "lastSeenAt": timestamp, "tokenHash": _digest(token)})
            self._write(records)
            del self._codes[match]
            return {"deviceId": device_id, "deviceToken": token}

    def authenticate(self, token: str) -> bool:
        """Check the current registry and persist activity at most once per minute."""
        if len(token) != 43:
            return False
        digest = _digest(token)
        with self._lock:
            records = self._read()
            for device in records:
                if secrets.compare_digest(device["tokenHash"], digest):
                    now = _now_ms()
                    if now - device["lastSeenAt"] >= 60_000:
                        device["lastSeenAt"] = now
                        self._write(records)
                    return True
            return False

    def list_devices(self) -> list[dict]:
        """Return only fields that paired clients may see."""
        with self._lock:
            return [{key: row[key] for key in ("id", "name", "createdAt", "lastSeenAt")}
                    for row in self._read()]

    def revoke(self, device_id: str) -> bool:
        """Remove the credential permanently, returning whether it existed."""
        with self._lock:
            records = self._read()
            remaining = [row for row in records if row["id"] != device_id]
            if len(remaining) == len(records):
                return False
            self._write(remaining)
            return True
