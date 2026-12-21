"""Native APNs alerts: provider token signing, payload limits, token registry and run alerts."""
import asyncio
import base64
import json
import time
from unittest.mock import AsyncMock, Mock, patch

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from tests.backend import support

import apns
import run_alerts
import runner
import server

TOKEN = "a1" * 32
OTHER = "b2" * 32


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _key():
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    return key, pem


class SignerTests(support.IsolatedBackendTest):
    def test_jwt_is_es256_with_raw_signature_that_verifies(self):
        key, pem = _key()
        token = apns.TokenSigner(pem, "ABCDEFGHIJ", "TEAMID1234").sign(1_765_000_000)
        header, claims, signature = token.split(".")
        self.assertEqual(json.loads(_unb64(header)), {"alg": "ES256", "kid": "ABCDEFGHIJ"})
        self.assertEqual(json.loads(_unb64(claims)), {"iss": "TEAMID1234", "iat": 1_765_000_000})
        raw = _unb64(signature)
        self.assertEqual(len(raw), 64)
        der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        key.public_key().verify(der, f"{header}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))

    def test_token_is_cached_then_renewed_before_one_hour(self):
        _key_, pem = _key()
        now = [1000.0]
        signer = apns.TokenSigner(pem, "ABCDEFGHIJ", "TEAMID1234", clock=lambda: now[0])
        first = signer.token()
        now[0] += 49 * 60
        self.assertEqual(signer.token(), first)
        now[0] += 2 * 60
        renewed = signer.token()
        self.assertNotEqual(renewed, first)
        self.assertEqual(json.loads(_unb64(renewed.split(".")[1]))["iat"], int(now[0]))
        signer.invalidate()
        self.assertNotEqual(signer.token(), renewed)

    def test_rejects_non_p256_keys(self):
        other = ec.generate_private_key(ec.SECP384R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        with self.assertRaises(ValueError):
            apns.TokenSigner(other, "ABCDEFGHIJ", "TEAMID1234")


class ConfigTests(support.IsolatedBackendTest):
    def test_loads_env_file_and_derives_key_path(self):
        env = self.root / "apns.env"
        env.write_text("APNS_KEY_ID=ABCDEFGHIJ\nAPNS_TEAM_ID=TEAMID1234\nAPNS_TOPIC=com.example.app\nAPNS_ENV=sandbox\n")
        settings = apns.ApnsConfig.load(env)
        self.assertEqual((settings.key_id, settings.team_id, settings.topic, settings.environment),
                         ("ABCDEFGHIJ", "TEAMID1234", "com.example.app", "development"))
        self.assertEqual(settings.key_path, self.root / "AuthKey_ABCDEFGHIJ.p8")

    def test_missing_or_invalid_settings_disable_apns(self):
        self.assertIsNone(apns.ApnsConfig.load(self.root / "missing.env"))
        env = self.root / "apns.env"
        env.write_text("APNS_KEY_ID=short\nAPNS_TEAM_ID=TEAMID1234\nAPNS_TOPIC=com.example.app\n")
        self.assertIsNone(apns.ApnsConfig.load(env))
        sender = apns.ApnsSender(None, apns.TokenStore(self.root / "tokens.json"))
        self.assertFalse(sender.configured)


class PayloadTests(support.IsolatedBackendTest):
    def test_alert_carries_conversation_route_and_sound(self):
        data = json.loads(apns.build_payload("Done: Travel", "All clear", session_id="S_1-a", run_id="r1",
                                             event="Done", push_id="p1"))
        self.assertEqual(data["aps"], {"alert": {"title": "Done: Travel", "body": "All clear"},
                                       "sound": "default", "thread-id": "S_1-a"})
        self.assertEqual((data["sessionId"], data["path"], data["runId"], data["event"], data["pushId"]),
                         ("S_1-a", "/c/S_1-a", "r1", "Done", "p1"))

    def test_unsafe_session_ids_are_not_routed(self):
        data = json.loads(apns.build_payload("t", "b", session_id="../etc"))
        self.assertNotIn("path", data)
        self.assertNotIn("thread-id", data["aps"])

    def test_long_body_is_shortened_under_four_kilobytes(self):
        data = apns.build_payload("t", "ü" * 5000, session_id="s")
        self.assertLessEqual(len(data), apns.MAX_PAYLOAD_BYTES)
        self.assertTrue(json.loads(data)["aps"]["alert"]["body"].endswith("…"))

    def test_registration_validation(self):
        self.assertEqual(apns.normalize_registration({"token": TOKEN.upper(), "environment": "sandbox"}),
                         {"token": TOKEN, "environment": "development", "bundleId": None, "authorization": None})
        for bad in ({"token": "xyz"}, {"token": TOKEN[:-1]}, {"token": TOKEN, "environment": "beta"},
                    {"token": TOKEN, "bundleId": "bad id"}, {"token": TOKEN, "authorization": "maybe"}):
            with self.assertRaises(ValueError):
                apns.normalize_registration(bad)


class SenderTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        _key_, pem = _key()
        self.settings = apns.ApnsConfig("ABCDEFGHIJ", "TEAMID1234", self.root / "k.p8", "com.example.app",
                                        "production")
        self.store = apns.TokenStore(self.root / "tokens.json")
        self.enterContext(patch.object(apns, "RETRY_BACKOFF_SEC", 0))
        self.requests = []
        self.replies = []

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            reply = self.replies.pop(0) if self.replies else httpx.Response(200, headers={"apns-id": "ID-1"})
            if isinstance(reply, Exception):
                raise reply
            return reply

        self.sender = apns.ApnsSender(self.settings, self.store, transport=httpx.MockTransport(handler),
                                      signer=apns.TokenSigner(pem, "ABCDEFGHIJ", "TEAMID1234"))

    async def asyncTearDown(self):
        await self.sender.close()

    async def test_posts_alert_with_required_headers(self):
        self.store.register(TOKEN, environment="production", device_id="dev-1", bundle_id="com.example.app")
        results = await self.sender.send("Done: Travel", "All clear", session_id="s1", run_id="run-1",
                                         event="Done")
        self.assertEqual([(r.status, r.apns_id) for r in results], [(200, "ID-1")])
        request = self.requests[0]
        self.assertEqual(str(request.url), f"https://api.push.apple.com/3/device/{TOKEN}")
        self.assertEqual(request.headers["apns-topic"], "com.example.app")
        self.assertEqual(request.headers["apns-push-type"], "alert")
        self.assertEqual(request.headers["apns-priority"], "10")
        self.assertEqual(request.headers["apns-collapse-id"], "run-1:Done")
        self.assertTrue(request.headers["authorization"].startswith("bearer ey"))
        self.assertEqual(json.loads(request.content)["path"], "/c/s1")

    async def test_httpx_request_log_hides_device_token(self):
        self.store.register(TOKEN, environment="production", device_id="a", bundle_id=None)
        with self.assertLogs("httpx", level="INFO") as captured:
            import logging
            logging.getLogger("httpx").setLevel(logging.INFO)
            await self.sender.send("t", "b")
        logging.getLogger("httpx").setLevel(logging.WARNING)
        text = "\n".join(captured.output)
        self.assertNotIn(TOKEN, text)
        self.assertIn("/3/device/…" + TOKEN[-8:], text)

    async def test_sandbox_tokens_use_sandbox_host(self):
        self.store.register(TOKEN, environment="development", device_id=None, bundle_id=None)
        await self.sender.send("t", "b")
        self.assertEqual(self.requests[0].url.host, "api.sandbox.push.apple.com")

    async def test_dead_tokens_are_removed_and_reported(self):
        self.store.register(TOKEN, environment="production", device_id="a", bundle_id=None)
        self.store.register(OTHER, environment="production", device_id="b", bundle_id=None)
        self.replies = [httpx.Response(400, json={"reason": "BadDeviceToken"}),
                        httpx.Response(410, json={"reason": "Unregistered"})]
        results = await self.sender.send("t", "b")
        self.assertEqual(sorted(r.reason for r in results), ["BadDeviceToken", "Unregistered"])
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.store.records, {})
        self.assertFalse(self.sender.active)

    async def test_expired_provider_token_is_retried_once_with_a_fresh_token(self):
        self.store.register(TOKEN, environment="production", device_id="a", bundle_id=None)
        self.replies = [httpx.Response(403, json={"reason": "ExpiredProviderToken"})]
        results = await self.sender.send("t", "b")
        self.assertEqual(results[0].status, 200)
        self.assertEqual(len(self.requests), 2)
        self.assertNotEqual(self.requests[0].headers["authorization"], self.requests[1].headers["authorization"])

    async def test_invalid_provider_token_keeps_device_and_reports_reason(self):
        self.store.register(TOKEN, environment="production", device_id="a", bundle_id=None)
        self.replies = [httpx.Response(403, json={"reason": "InvalidProviderToken"})]
        results = await self.sender.send("t", "b")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual((results[0].status, results[0].reason), (403, "InvalidProviderToken"))
        self.assertIn(TOKEN, self.store.records)
        self.assertEqual(self.sender.status()["results"][-1]["reason"], "InvalidProviderToken")

    async def test_network_errors_are_reported_not_raised(self):
        def broken(_request):
            raise httpx.ConnectError("down")
        sender = apns.ApnsSender(self.settings, self.store, transport=httpx.MockTransport(broken),
                                 signer=self.sender._signer)
        self.store.register(TOKEN, environment="production", device_id="a", bundle_id=None)
        results = await sender.send("t", "b")
        await sender.close()
        self.assertEqual((results[0].status, results[0].reason), (None, "ConnectError"))

    async def test_transient_retry_and_ambiguous_delivery_policy(self):
        self.store.register(TOKEN, environment="production", device_id="a", bundle_id=None)
        for error, run_id, should_retry in (
            (httpx.ConnectTimeout, "", True), (httpx.ConnectError, "", True),
            (httpx.RemoteProtocolError, "", True), (httpx.PoolTimeout, "", True),
            (httpx.WriteError, "", False), (httpx.ReadError, "", False),
            (httpx.WriteError, "run", True), (httpx.ReadError, "run", True),
        ):
            with self.subTest(error=error.__name__, run_id=run_id):
                self.requests.clear()
                self.replies = [error("transient")]
                result, = await self.sender.send("t", "b", run_id=run_id)
                self.assertEqual(len(self.requests), 2 if should_retry else 1)
                self.assertEqual(result.ok, should_retry)
                if should_retry:
                    self.assertEqual(self.requests[0].content, self.requests[1].content)
                self.assertIn(TOKEN, self.store.records)

    async def test_repeated_transport_or_provider_failure_stops(self):
        self.store.register(TOKEN, environment="production", device_id="a", bundle_id=None)
        for reply, reason in ((httpx.ConnectTimeout("down"), "ConnectTimeout"),
                              (httpx.Response(403, json={"reason": "ExpiredProviderToken"}), "ExpiredProviderToken")):
            with self.subTest(reason=reason):
                self.requests.clear()
                self.replies = [reply, reply]
                result, = await self.sender.send("t", "b")
                self.assertEqual(len(self.requests), 2)
                self.assertEqual(result.reason, reason)
                self.assertEqual(self.sender.results[-1]["reason"], reason)
                self.assertIn(TOKEN, self.store.records)

    async def test_transport_and_expired_token_have_independent_retry_limits(self):
        self.store.register(TOKEN, environment="production", device_id="a", bundle_id=None)
        expired = httpx.Response(403, json={"reason": "ExpiredProviderToken"})
        transient = httpx.ConnectError("offline")
        for replies in ([expired, transient], [transient, expired]):
            with self.subTest(replies=replies):
                self.requests.clear()
                self.replies = list(replies)
                result, = await self.sender.send("t", "b")
                self.assertTrue(result.ok)
                self.assertEqual(len(self.requests), 3)

    async def test_rotated_client_stays_open_for_inflight_sibling(self):
        for token in (TOKEN, OTHER):
            self.store.register(token, environment="production", device_id=None, bundle_id=None)
        self.sender._transport = None
        sibling_started = asyncio.Event()
        retried = asyncio.Event()
        original = AsyncMock()
        original.aclose.side_effect = httpx.CloseError("closed by peer")
        replacement = AsyncMock()

        async def original_post(url, **kwargs):
            if url.endswith(TOKEN):
                await sibling_started.wait()
                raise httpx.ConnectError("offline")
            sibling_started.set()
            await retried.wait()
            original.aclose.assert_not_awaited()
            return httpx.Response(200)

        async def replacement_post(url, **kwargs):
            self.assertTrue(url.endswith(TOKEN))
            retried.set()
            return httpx.Response(200)

        original.post.side_effect = original_post
        replacement.post.side_effect = replacement_post
        with patch.object(httpx, "AsyncClient", side_effect=[original, replacement]) as clients:
            results = await asyncio.wait_for(self.sender.send("t", "b"), 2)
        self.assertTrue(all(r.ok for r in results))
        self.assertEqual(clients.call_count, 2)
        self.assertEqual(clients.call_args.kwargs["timeout"].connect, 7.0)
        original.aclose.assert_awaited_once()
        replacement.aclose.assert_not_awaited()
        self.assertIs(self.sender._client, replacement)

    async def test_watchdog_cli_deadline_closes_sender_and_returns_failure(self):
        sender = Mock(configured=True, close=AsyncMock())
        async def stalled(*args, **kwargs):
            await asyncio.Event().wait()
        sender.send = stalled
        with patch.object(apns, "create", return_value=sender), patch.object(apns, "CLI_DELIVERY_TIMEOUT_SEC", 0.01):
            self.assertEqual(await apns._cli("t", "b", ""), 1)
        sender.close.assert_awaited_once()

    def test_store_keeps_one_token_per_device_and_persists_privately(self):
        self.store.register(TOKEN, environment="production", device_id="dev", bundle_id=None)
        self.store.register(OTHER, environment="production", device_id="dev", bundle_id=None)
        self.assertEqual(list(self.store.records), [OTHER])
        reloaded = apns.TokenStore(self.root / "tokens.json")
        self.assertEqual(list(reloaded.records), [OTHER])
        self.assertEqual((self.root / "tokens.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.store.remove_device("dev"), 1)
        self.assertEqual(self.store.records, {})


class RunAlertTransportTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.spawn = self.enterContext(patch("asyncio.create_subprocess_exec", new_callable=AsyncMock))
        self.apns = Mock(active=True, send=AsyncMock())

    async def notify(self, alerts):
        alerts.notify("S1", "run-1", "Done", "Travel", "All clear")
        await asyncio.gather(*alerts._tasks)

    async def test_accepted_apns_alert(self):
        self.apns.send.return_value = [apns.Result(TOKEN, 200, "ID-9")]
        await self.notify(run_alerts.RunAlerts(self.apns))
        self.apns.send.assert_awaited_once_with("Done: Travel", "All clear", session_id="S1", run_id="run-1",
                                                event="Done")
        self.spawn.assert_not_awaited()

    async def test_failed_apns_alert_is_logged_without_another_transport(self):
        self.apns.send.return_value = [apns.Result(TOKEN, 403, None, "InvalidProviderToken")]
        with self.assertLogs("aside-relay.run-alerts", "WARNING") as logs:
            await self.notify(run_alerts.RunAlerts(self.apns))
        self.assertIn("403:InvalidProviderToken", logs.output[0])
        self.spawn.assert_not_awaited()

    async def test_apns_exception_is_logged_without_another_transport(self):
        self.apns.send.side_effect = RuntimeError("boom")
        with self.assertLogs("aside-relay.run-alerts", "WARNING") as logs:
            await self.notify(run_alerts.RunAlerts(self.apns))
        self.assertIn("RuntimeError", logs.output[0])
        self.spawn.assert_not_awaited()

    async def test_alerts_need_a_registered_device(self):
        self.assertTrue(run_alerts.RunAlerts(self.apns).enabled)
        self.assertFalse(run_alerts.RunAlerts(Mock(active=False)).enabled)
        self.assertFalse(run_alerts.RunAlerts(None).enabled)


class ApiTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.store = apns.TokenStore(self.root / "tokens.json")
        self.enterContext(patch.object(server.apns_sender, "store", self.store))

    async def test_register_receipt_status_and_revoke(self):
        async with support.api_client() as client:
            start = await client.post("/api/pair/start")
            claim = (await client.post("/api/pair/claim", json={"code": start.json()["code"], "name": "Phone"})).json()
            phone = {"Authorization": f"Bearer {claim['deviceToken']}"}
            bad = await client.put("/api/push/apns", json={"token": "nope"}, headers=phone)
            self.assertEqual(bad.status_code, 400)
            ok = await client.put("/api/push/apns", json={"token": TOKEN, "environment": "production",
                                                           "bundleId": "com.mnmhome.app",
                                                           "authorization": "provisional"}, headers=phone)
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(self.store.records[TOKEN]["deviceId"], claim["deviceId"])
            receipt = await client.post("/api/push/apns/receipt", json={"event": "presented", "pushId": "p"},
                                        headers=phone)
            self.assertEqual(receipt.status_code, 200)
            status = (await client.get("/api/push/apns", headers=phone)).json()
            self.assertEqual(status["tokens"][0]["token"], "…" + TOKEN[-8:])
            self.assertEqual(status["tokens"][0]["authorization"], "provisional")
            self.assertNotIn(TOKEN, json.dumps(status))
            test = await client.post("/api/push/apns/test", headers=phone)
            self.assertEqual(test.status_code, 401)
            revoked = await client.delete(f"/api/devices/{claim['deviceId']}")
            self.assertEqual(revoked.status_code, 204)
            self.assertEqual(self.store.records, {})

    async def test_unauthenticated_registration_is_rejected(self):
        async with support.api_client() as client:
            response = await client.put("/api/push/apns", json={"token": TOKEN},
                                        headers={"Authorization": "Bearer wrong"})
        self.assertEqual(response.status_code, 401)
