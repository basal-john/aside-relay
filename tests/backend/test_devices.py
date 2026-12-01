"""Per-device pairing, credential boundaries, and owner CLI behavior."""
import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import stat
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import TestCase
from unittest.mock import AsyncMock, Mock, patch

from tests.backend import support
from anyio.from_thread import start_blocking_portal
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
        self.clock.return_value += 599
        self.assertEqual(self.claim("wrong").status_code, 429)
        self.clock.return_value += 1
        self.assertEqual(self.claim("wrong").status_code, 401)

    def test_master_start_clears_both_lockout_and_pending_failures(self):
        phone = self.enroll()
        for _ in range(4):
            self.assertEqual(self.claim("wrong").status_code, 401)
        self.start()
        for _ in range(4):
            self.assertEqual(self.claim("wrong").status_code, 401)
        self.assertEqual(self.claim("wrong").status_code, 429)
        for headers in (cookie(support.TEST_TOKEN), bearer(phone["deviceToken"])):
            self.assertEqual(self.client.post("/api/pair/start", headers=headers).status_code, 401)
            self.assertEqual(self.claim("wrong").status_code, 429)
        self.assertEqual(self.claim(self.start()).status_code, 200)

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

    def test_device_can_revoke_only_itself_and_master_can_revoke_others(self):
        phone, tablet = self.enroll(), self.enroll()
        for header in (bearer(phone["deviceToken"]), cookie(phone["deviceToken"])):
            response = self.client.delete("/api/devices/" + tablet["deviceId"], headers=header)
            self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get("/api/devices", headers=bearer(tablet["deviceToken"])).status_code, 200)
        self.assertEqual(self.client.delete("/api/devices/" + phone["deviceId"],
                                            headers=bearer(phone["deviceToken"])).status_code, 204)
        self.assertEqual(self.client.delete("/api/devices/" + tablet["deviceId"],
                                            headers=cookie(support.TEST_TOKEN)).status_code, 204)

    def test_invalid_cookie_falls_through_to_access_and_is_deleted_on_401(self):
        stale = cookie("stale")
        response = self.client.get("/api/web-token", headers=stale)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(SimpleCookie(response.headers["set-cookie"])["ar_token"]["max-age"], "0")
        with patch("server.cfaccess.verify", new=AsyncMock(return_value="owner@example.test")) as verify:
            assertion = {"cf-access-jwt-assertion": "trusted"}
            response = self.client.get("/api/web-token", headers={**stale, **assertion})
            self.assertEqual(response.json(), {"token": support.TEST_TOKEN, "via": "cf-access",
                                              "email": "owner@example.test"})
            self.assertEqual(SimpleCookie(response.headers["set-cookie"])["ar_token"].value, support.TEST_TOKEN)
            response = self.client.get("/api/web-token", headers={**bearer("bad"), **assertion})
            self.assertEqual(response.status_code, 401)
            verify.assert_awaited_once()
        phone = self.enroll()
        response = self.client.delete("/api/devices/" + phone["deviceId"], headers=cookie(phone["deviceToken"]))
        self.assertEqual(response.status_code, 204)
        self.assertEqual(SimpleCookie(response.headers["set-cookie"])["ar_token"]["max-age"], "0")

    def test_registry_auth_and_lists_are_cached_and_writes_run_off_the_event_loop(self):
        original_write = self.store._write
        def write(records):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return original_write(records)
            self.fail("Registry written on the request event loop")
        with patch.object(self.store, "_write", side_effect=write) as writes, \
                patch.object(Path, "read_text", side_effect=AssertionError("Registry re-read")):
            phone = self.enroll()
            for seconds in (0, 60, 1):
                self.wall.return_value += seconds
                response = self.client.get("/api/devices", headers=bearer(phone["deviceToken"]))
                self.assertEqual(response.json()["devices"][0]["id"], phone["deviceId"])
            self.assertEqual(self.client.delete("/api/devices/" + phone["deviceId"], headers=self.master).status_code, 204)
            self.assertEqual(writes.call_count, 3)

    def test_unreadable_registry_fails_closed_and_warns_once(self):
        phone = self.enroll()
        for content in ("invalid json", "{}", '[{"id": 1}]'):
            self.path.write_text(content)
            with self.assertLogs("devices", level="WARNING") as logs:
                with patch.object(server, "device_store", devices.DeviceStore(self.path)):
                    for _ in range(2):
                        response = self.client.get("/api/devices", headers=bearer(phone["deviceToken"]))
                        self.assertEqual(response.status_code, 401)
                    self.assertEqual(self.client.get("/api/devices", headers=self.master).json(), {"devices": []})
                    self.assertEqual(self.claim(self.start()).status_code, 503)
            self.assertEqual(len(logs.records), 1)
            self.assertEqual(self.path.read_text(), content)
        with patch.object(Path, "read_text", side_effect=PermissionError), self.assertLogs("devices", level="WARNING"):
            self.assertEqual(devices.DeviceStore(self.path).list_devices(), [])

    def test_loopback_bootstrap_with_access_disabled_requires_existing_credential(self):
        with patch("cfaccess.CERTS_URL", ""):
            for headers, status in (({}, 401), ({"cf-access-jwt-assertion": "invalid"}, 403),
                                    (self.master, 200)):
                self.client.cookies.clear()
                response = self.client.get("/api/web-token", headers=headers)
                self.assertEqual(response.status_code, status)
                if status != 200:
                    self.assertNotIn(support.TEST_TOKEN, response.text)

    def test_idle_socket_revalidates_registry_before_heartbeat(self):
        phone = self.enroll()
        with patch.object(server.config, "WS_HEARTBEAT_SEC", 0.01):
            with self.client.websocket_connect("/ws", headers=bearer(phone["deviceToken"])) as ws:
                self.assertEqual(ws.receive_json()["op"], "hello")
                self.assertEqual(ws.receive_json()["op"], "ping")
                self.store.revoke(phone["deviceId"])
                with self.assertRaises(WebSocketDisconnect) as closed:
                    for _ in range(5):
                        ws.receive_json()
                self.assertEqual(closed.exception.code, 4401)

    def test_revocation_closes_idle_sockets_and_rejects_future_requests(self):
        first = self.enroll()
        other = self.enroll()
        token = first["deviceToken"]
        url = "/api/devices/" + first["deviceId"]
        self.client.portal = self.enterContext(start_blocking_portal())
        with self.client.websocket_connect("/ws", headers=bearer(token)) as active:
            self.assertEqual(active.receive_json()["op"], "hello")
            with self.client.websocket_connect("wss://testserver/ws", headers=cookie(token)) as ws:
                self.assertEqual(ws.receive_json()["op"], "hello")
                renewed = dict(ws.extra_headers)[b"set-cookie"].decode()
                self.assertEqual(SimpleCookie(renewed)["ar_token"].value, token)
                with self.client.websocket_connect("/ws", headers=bearer(other["deviceToken"])) as unaffected:
                    self.assertEqual(unaffected.receive_json()["op"], "hello")
                    self.assertEqual(self.client.delete(url, headers=self.master).status_code, 204)
                    unaffected.send_json({"op": "ping"})
                    self.assertEqual(unaffected.receive_json()["op"], "pong")
                with self.assertRaises(WebSocketDisconnect) as closed:
                    ws.receive_json()
                self.assertEqual(closed.exception.code, 4401)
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
        self.enterContext(patch.object(pair.config, "PORT", 9876))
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
            connect.assert_called_with("127.0.0.1", 9876, timeout=10)
            connection.request.assert_called_with("POST", "/api/pair/start", headers=bearer(support.TEST_TOKEN))
            self.assertNotIn(support.TEST_TOKEN, out.getvalue() + err.getvalue())
            if expected == 0:
                self.assertEqual(out.getvalue().splitlines(), ["ABCD-2345", "asiderelay://pair?code=ABCD-2345"])
            else:
                self.assertEqual(out.getvalue(), "")

    def test_direct_script_uses_configured_port_and_token_file(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        token_file = Path(directory) / "custom-token"
        token_file.write_text("test-only-alternate")
        received = []

        class OwnerRelay(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append((self.path, self.headers.get("Authorization")))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"code":"ABCD-2345"}')

            def log_message(self, *args):
                pass

        relay = HTTPServer(("127.0.0.1", 0), OwnerRelay)
        self.addCleanup(relay.server_close)
        worker = threading.Thread(target=relay.serve_forever)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(relay.shutdown)
        env = {**os.environ, "HOME": directory, "ASIDE_RELAY_PORT": str(relay.server_port),
               "ASIDE_RELAY_TOKEN_FILE": str(token_file), "ASIDE_RELAY_TOKEN": ""}
        result = subprocess.run([sys.executable, "-I", pair.__file__], env=env, cwd=directory,
                                text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertIn("asiderelay://pair?code=ABCD-2345", result.stdout)
        self.assertNotIn(token_file.read_text(), result.stdout + result.stderr)
        self.assertEqual(received, [("/api/pair/start", "Bearer test-only-alternate")])
