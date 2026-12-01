"""Exercise the browser and cookieless installer against isolated OTA builds."""
import hashlib
import json
import plistlib
import re
from html import unescape
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
from tests.backend import support

import config
import server


class OtaTests(support.IsolatedBackendTest):
    def setUp(self):
        """Keep release slots isolated from the owner's published builds."""
        super().setUp()
        self.enterContext(patch.object(config, "OTA_DIR", self.root))

    def publish(self, slot, content):
        """Write a matched package and metadata pair as the build worker would."""
        directory = self.root / slot
        directory.mkdir()
        (directory / "Aside.ipa").write_bytes(content)
        data = {"bundleId": "com.mnmhome.app", "version": "1.0", "title": "Aside & Co.",
                "build": "202612011930", "builtAt": "2026-12-01T19:30:00Z",
                "profileExpires": "2027-06-01", "sha256": hashlib.sha256(content).hexdigest(),
                "private": "publisher only"}
        (directory / "build.json").write_text(json.dumps(data))
        return data["sha256"][:32]

    async def test_install_requires_cookie_or_bearer_and_handles_no_build(self):
        """Exercise authentication before disclosing even the empty state."""
        async with support.api_client() as client:
            response = await client.get("/install")
            self.assertEqual(response.status_code, 200)
            self.assertIn("No build yet", response.text)
            self.assertNotIn("itms-services:", response.text)
            client.headers.clear()
            for headers in ({}, {"Authorization": "Bearer invalid"}):
                self.assertEqual((await client.get("/install", headers=headers)).status_code, 401)
            client.cookies.set(server.COOKIE, support.TEST_TOKEN)
            response = await client.get("/install")
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(support.TEST_TOKEN, response.text)

    async def test_follow_both_install_links_without_browser_credentials(self):
        """Follow real HTML links through the proxy to the plist and matching IPA."""
        packages = {"Install": b"current IPA", "Install previous build": b"prior IPA"}
        current = self.publish("current", packages["Install"])
        previous = self.publish("previous", packages["Install previous build"])
        headers = {"X-Forwarded-Host": "relay.example:8443", "X-Forwarded-Proto": "https"}
        async with support.api_client() as client:
            response = await client.get("/install", headers=headers)
            self.assertEqual(response.status_code, 200)
            for value in ("1.0", "202612011930", "2026-12-01T19:30:00Z", "2027-06-01"):
                self.assertIn(f"<dd>{value}</dd>", response.text)
            self.assertNotIn(support.TEST_TOKEN, response.text)
            links = {label: urlsplit(unescape(href)) for href, label in
                     re.findall(r'<a [^>]*href="([^"]+)">([^<]+)</a>', response.text)}
            self.assertEqual(set(links), set(packages))
            client.headers.clear()
            client.cookies.clear()
            for label, slug in (("Install", current), ("Install previous build", previous)):
                with self.subTest(label=label):
                    base = f"https://relay.example:8443/ota/{slug}"
                    self.assertEqual(links[label].scheme, "itms-services")
                    query = parse_qs(links[label].query)
                    self.assertEqual(query, {"action": ["download-manifest"], "url": [base + "/manifest.plist"]})
                    response = await client.get(query["url"][0], headers=headers)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.headers["cache-control"], "no-store")
                    self.assertEqual(response.headers["content-type"], "application/xml")
                    manifest = plistlib.loads(response.content)
                    self.assertEqual(manifest, {"items": [{
                        "assets": [{"kind": "software-package", "url": base + "/Aside.ipa"}],
                        "metadata": {"kind": "software", "bundle-identifier": "com.mnmhome.app",
                                     "bundle-version": "1.0", "title": "Aside & Co."},
                    }]})
                    ipa = await client.get(manifest["items"][0]["assets"][0]["url"])
                    self.assertEqual(ipa.headers["content-type"], "application/octet-stream")
                    self.assertEqual(ipa.content, packages[label])

    async def test_manifest_uses_public_host_on_an_internal_http_connection(self):
        """Check manifest origin selection independently of the browser request."""
        slug = self.publish("current", b"package")
        async with support.api_client() as client:
            client.headers.clear()
            for headers, host in (({}, "isolated-tests.local"), ({"X-Forwarded-Host": "relay.example"}, "relay.example")):
                response = await client.get(f"/ota/{slug}/manifest.plist", headers=headers)
                item = plistlib.loads(response.content)["items"][0]
                self.assertEqual(item["assets"][0]["url"], f"https://{host}/ota/{slug}/Aside.ipa")

    async def test_invalid_capabilities_and_private_files_return_404(self):
        """Reject unknown hashes, wrong case, traversal and unpublished files."""
        slug = self.publish("current", b"valid package")
        async with support.api_client() as client:
            client.headers.clear()
            for invalid in ("0" * 32, slug.upper(), slug[:-1], slug + "0", "g" * 32, "current", "%2e%2e"):
                for name in ("manifest.plist", "Aside.ipa"):
                    with self.subTest(invalid=invalid, name=name):
                        response = await client.get(f"/ota/{invalid}/{name}")
                        self.assertEqual(response.status_code, 404)
                        self.assertEqual(response.content, b"")
            for path in ("/ota/", f"/ota/{slug}/", f"/ota/{slug}/build.json",
                         f"/ota/{slug}/%2e%2e%2fcurrent%2fbuild.json"):
                with self.subTest(path=path):
                    self.assertEqual((await client.get(path)).status_code, 404)

    async def test_stream_survives_rotation_and_retires_old_links(self):
        """Rotate after the first body frame and check the remaining frames and next request."""
        payload = bytes(range(256)) * 2048
        slug = self.publish("current", payload)
        chunks = []

        async def app(scope, receive, send):
            """Observe real ASGI frames while a new build is published."""
            async def rotate_on_first_chunk(message):
                """Move the active slot after its first bytes leave the app."""
                if message["type"] == "http.response.body" and message.get("body"):
                    if not chunks:
                        (self.root / "current").rename(self.root / "previous")
                        self.publish("current", b"replacement")
                    chunks.append(len(message["body"]))
                await send(message)

            await server.app(scope, receive, rotate_on_first_chunk)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://relay.example") as client:
            path = f"/ota/{slug}/Aside.ipa"
            response = await client.get(path)
            self.assertEqual(response.content, payload)
            self.assertEqual(sum(chunks), len(payload))
            self.assertGreater(len(chunks), 1)
            self.assertEqual((await client.get(path)).content, payload)
            (self.root / "previous").rename(self.root / "retired")
            self.assertEqual((await client.get(path)).status_code, 404)

    async def test_incomplete_or_mismatched_release(self):
        """Avoid wrong bytes during publication and omit incomplete builds from the page."""
        slug = self.publish("current", b"original")
        ipa = self.root / "current/Aside.ipa"
        ipa.write_bytes(b"partial replacement")
        async with support.api_client() as client:
            self.assertEqual((await client.get(f"/ota/{slug}/Aside.ipa")).status_code, 404)
            ipa.unlink()
            self.assertIn("No build yet", (await client.get("/install")).text)
            self.assertEqual((await client.get(f"/ota/{slug}/manifest.plist")).status_code, 404)
