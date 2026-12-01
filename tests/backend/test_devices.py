"""Per-device pairing, credential boundaries, and owner CLI behavior."""
import base64
import hashlib
import io
import json
import logging
import stat
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from http.cookies import SimpleCookie
from pathlib import Path
from unittest import TestCase
from unittest.mock import AsyncMock, Mock, patch

from tests.backend import support
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import devices
import server
from scripts import pair


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def cookie(token):
    return {"Cookie": f"ar_token={token}"}


class PairingTests(TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "devices.json"
        self.store = devices.DeviceStore(self.path)
        self.enterContext(patch.object(server, "device_store", self.store))
        self.client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 3456))
        self.addCleanup(self.client.close)
        self.master = bearer(support.TEST_TOKEN)
        self.clock = self.enterContext(patch("devices.monotonic", return_value=1000))
        self.wall = self.enterContext(patch("devices.time", return_value=1_800_000_000))

    def start(self):
        response = self.client.post("/api/pair/start", headers=self.master)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(set(response.json()), {"code", "expiresAt"})
        self.assertEqual(response.json()["expiresAt"], (self.wall.return_value + 600) * 1000)
        code = response.json()["code"]
        self.assertRegex(code, r"^[2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4}$")
        return code

    def claim(self, code, name="Phone"):
        return self.client.post("/api/pair/claim", json={"code": code, "name": name})

    def enroll(self):
        response = self.claim(self.start())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(set(response.json()), {"deviceToken", "deviceId"})
        return response.json()

    def test_only_master_bearer_can_issue_codes_even_on_real_loopback(self):
        device = self.enroll()["deviceToken"]
        for headers in ({}, cookie(support.TEST_TOKEN), bearer(device), cookie(device),
                        {**cookie(support.TEST_TOKEN), **bearer(device)}):
            self.assertEqual(self.client.post("/api/pair/start", headers=headers).status_code, 401)
        self.assertEqual(self.client.get("/api/web-token").status_code, 401)
        with patch("server.cfaccess.verify", new=AsyncMock(return_value="owner@example.test")):
            response = self.client.get("/api/web-token", headers={"cf-access-jwt-assertion": "verified"})
            self.assertEqual(response.json()["token"], support.TEST_TOKEN)

    def test_once_only_claim_persists_only_digest_and_lists_only_metadata(self):
        code = self.start()
        self.assertFalse(self.path.exists())
        claimed = self.claim(code).json()
        token = claimed["deviceToken"]
        self.assertEqual(len(base64.urlsafe_b64decode(token + "=")), 32)
        self.assertEqual(self.claim(code).status_code, 401)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        digest = hashlib.sha256(token.encode()).hexdigest()
        metadata = {"id": claimed["deviceId"], "name": "Phone", "createdAt": 1_800_000_000_000,
                    "lastSeenAt": 1_800_000_000_000}
        self.assertEqual(json.loads(self.path.read_text()), [{**metadata, "tokenHash": digest}])
        with patch.object(server, "device_store", devices.DeviceStore(self.path)):
            for auth in (self.master, bearer(token), cookie(token)):
                response = self.client.get("/api/devices", headers=auth)
                self.assertEqual(response.json(), {"devices": [metadata]})

    def test_expiry_open_code_limit_and_restart(self):
        codes = [self.start() for _ in range(3)]
        self.assertEqual(self.client.post("/api/pair/start", headers=self.master).status_code, 429)
        self.clock.return_value += 599
        self.assertEqual(self.claim(codes[0]).status_code, 200)
        fresh = self.start()
        self.clock.return_value += 1
        self.assertEqual(self.claim(codes[1]).status_code, 401)
        self.assertEqual(self.claim(fresh).status_code, 200)
        unused = self.start()
        with patch.object(server, "device_store", devices.DeviceStore(self.path)):
            self.assertEqual(self.claim(unused).status_code, 401)

    def test_lockout_is_global_and_expires_ten_minutes_after_fifth_failure(self):
        for _ in range(4):
            self.assertEqual(self.claim("wrong").status_code, 401)
        self.clock.return_value += 590
        other = TestClient(server.app, client=("other-client", 1234))
        self.addCleanup(other.close)
        fifth = other.post("/api/pair/claim", json={"code": "wrong", "name": "Tablet"})
        self.assertEqual(fifth.status_code, 429)
        self.clock.return_value += 1
        valid = self.start()
        self.clock.return_value += 598
        self.assertEqual(self.claim(valid).status_code, 429)
        self.clock.return_value += 1
        self.assertEqual(self.claim(valid).status_code, 200)

    def test_failures_outside_window_do_not_count(self):
        for _ in range(4):
            self.assertEqual(self.claim("wrong").status_code, 401)
        self.clock.return_value += 600
        self.assertEqual(self.claim("wrong").status_code, 401)
        self.enroll()

    def test_parallel_claims_and_failed_save(self):
        code = self.start()
        with patch.object(self.store, "_write", side_effect=OSError):
            with self.assertRaises(OSError):
                self.store.claim(code, "Phone")
        self.assertEqual(self.claim(code, " ").status_code, 400)
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(self.claim, [code, code]))
        self.assertEqual(sorted(r.status_code for r in responses), [200, 401])
        self.assertEqual(len(self.store.list_devices()), 1)

    def test_access_logs_omit_query_credentials_on_http_and_websocket(self):
        for logger, message, args, expected in (
            ("uvicorn.access", '%s - "%s %s HTTP/%s" %d',
             ("local", "POST", "/api/pair/claim?code=private", "1.1", 401),
             'local - "POST /api/pair/claim?… HTTP/1.1" 401'),
            ("uvicorn.error", '%s - "WebSocket %s" [accepted]',
             ("local", "/ws?token=private"), 'local - "WebSocket /ws?…" [accepted]'),
        ):
            with self.assertLogs(logger) as captured:
                logging.getLogger(logger).info(message, *args)
            self.assertEqual(captured.records[0].getMessage(), expected)

    def test_device_exchange_and_sliding_cookies_keep_exact_credential(self):
        token = self.enroll()["deviceToken"]
        for path, method in (("/api/auth", self.client.post), ("/api/web-token", self.client.get)):
            for header in (bearer(token), cookie(token)):
                response = method(path, headers=header)
                self.assertEqual(response.json()["token"], token)
                self.assertEqual(SimpleCookie(response.headers["set-cookie"])["ar_token"].value, token)
        response = self.client.get("/api/devices", headers=cookie(token))
        renewed = SimpleCookie(response.headers["set-cookie"])["ar_token"]
        self.assertEqual(renewed.value, token)
        self.assertEqual(renewed["max-age"], "15552000")
        self.assertEqual(self.client.get("/api/devices", headers={
            **cookie(support.TEST_TOKEN), **bearer("invalid")}).status_code, 401)

    def test_last_seen_changes_at_most_once_a_minute(self):
        token = self.enroll()["deviceToken"]
        initial = self.store.list_devices()[0]["lastSeenAt"]
        with patch.object(self.store, "_write", wraps=self.store._write) as writes:
            for delta, expected in ((59, initial), (60, initial + 60000), (61, initial + 60000)):
                self.wall.return_value = initial / 1000 + delta
                response = self.client.get("/api/devices", headers=bearer(token))
                self.assertEqual(response.json()["devices"][0]["lastSeenAt"], expected)
            writes.assert_called_once()

    def test_revocation_rejects_http_socket_and_next_open_socket_request(self):
        first = self.enroll()
        other = self.enroll()
        token = first["deviceToken"]
        url = "/api/devices/" + first["deviceId"]
        with self.client.websocket_connect("/ws", headers=bearer(token)) as active:
            self.assertEqual(active.receive_json()["op"], "hello")
            with self.client.websocket_connect("wss://testserver/ws", headers=cookie(token)) as ws:
                self.assertEqual(ws.receive_json()["op"], "hello")
                renewed = dict(ws.extra_headers)[b"set-cookie"].decode()
                self.assertEqual(SimpleCookie(renewed)["ar_token"].value, token)
            self.assertEqual(self.client.delete(url, headers=bearer(other["deviceToken"])).status_code, 204)
            active.send_json({"op": "ping"})
            with self.assertRaises(WebSocketDisconnect) as closed:
                active.receive_json()
            self.assertEqual(closed.exception.code, 4401)
        for header in (bearer(token), cookie(token)):
            self.assertEqual(self.client.get("/api/devices", headers=header).status_code, 401)
            with self.assertRaises(WebSocketDisconnect) as closed:
                with self.client.websocket_connect("/ws", headers=header):
                    self.fail("Revoked socket accepted")
            self.assertEqual(closed.exception.code, 4401)
        self.assertEqual(self.client.delete(url, headers=self.master).status_code, 404)
        self.assertEqual(self.client.delete("/api/devices/" + other["deviceId"], headers=self.master).status_code, 204)
        self.assertEqual(self.client.get("/api/devices", headers=self.master).json(), {"devices": []})


class PairCliTests(TestCase):
    def test_direct_local_request_fallback_and_private_error_output(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        home = Path(directory)
        (home / ".aside-relay").mkdir()
        (home / ".aside-relay/token").write_text(support.TEST_TOKEN)
        self.enterContext(patch.object(pair.Path, "home", return_value=home))
        self.enterContext(patch.dict("sys.modules", {"qrcode": None}))
        connect = self.enterContext(patch.object(pair.http.client, "HTTPConnection"))
        connection = connect.return_value
        for status, body, expected in ((200, b'{"code":"ABCD-2345"}', 0),
                                       (200, support.TEST_TOKEN.encode(), 1), (307, b"", 1)):
            response = Mock(status=status)
            response.read.return_value = body
            connection.getresponse.return_value = response
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(pair.main(), expected)
            connect.assert_called_with("127.0.0.1", 8799, timeout=10)
            connection.request.assert_called_with("POST", "/api/pair/start", headers=bearer(support.TEST_TOKEN))
            self.assertNotIn(support.TEST_TOKEN, out.getvalue() + err.getvalue())
            if expected == 0:
                self.assertEqual(out.getvalue().splitlines(), ["ABCD-2345", "asiderelay://pair?code=ABCD-2345"])
            else:
                self.assertEqual(out.getvalue(), "")
