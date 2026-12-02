"""Exercise the browser and cookieless installer against isolated OTA builds."""
import hashlib
import json
import os
import plistlib
import re
from html import unescape
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
from starlette.requests import ClientDisconnect
from tests.backend import support

import config
import ota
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
        self.enterContext(patch.object(config, "PUBLIC_ORIGIN", "https://relay.example:8443"))
        headers = {"Host": "internal.example", "X-Forwarded-Host": "other.example", "X-Forwarded-Proto": "http"}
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

    async def test_configured_origin_is_independent_of_host_headers(self):
        """Use the same configured origin even when the proxy header is absent."""
        slug = self.publish("current", b"package")
        self.enterContext(patch.object(config, "PUBLIC_ORIGIN", "https://configured.example"))
        async with support.api_client() as client:
            client.headers.clear()
            for headers in ({}, {"Host": "other.example", "X-Forwarded-Host": "forwarded.example"}):
                response = await client.get(f"/ota/{slug}/manifest.plist", headers=headers)
                item = plistlib.loads(response.content)["items"][0]
                self.assertEqual(item["assets"][0]["url"], f"https://configured.example/ota/{slug}/Aside.ipa")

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

    async def test_unchanged_ipa_reuses_digest_and_changed_file_is_rechecked(self):
        """Count real hashes across warm requests, a timestamp change and an inode replacement."""
        slug = self.publish("current", b"first")
        path = self.root / "current/Aside.ipa"
        url = f"/ota/{slug}/Aside.ipa"
        async with support.api_client() as client:
            with patch.object(hashlib, "file_digest", wraps=hashlib.file_digest) as digest:
                self.assertEqual((await client.get(url)).content, b"first")
                self.assertEqual((await client.get(url)).content, b"first")
                self.assertEqual(digest.call_count, 1)
                stat = path.stat()
                path.write_bytes(b"other")
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
                self.assertEqual((await client.get(url)).status_code, 404)
                self.assertEqual(digest.call_count, 2)
                replacement = path.with_suffix(".new")
                replacement.write_bytes(b"first")
                os.utime(replacement, ns=(stat.st_atime_ns, path.stat().st_mtime_ns))
                replacement.replace(path)
                self.assertEqual((await client.get(url)).content, b"first")
                self.assertEqual(digest.call_count, 3)

    async def test_disconnect_closes_verified_file_before_and_during_stream(self):
        """Retain the actual handle and check it immediately after an ASGI send fails."""
        slug = self.publish("current", bytes(200_000))
        path = (self.root / "current/Aside.ipa").resolve()
        original_open = Path.open
        for fail_at in ("http.response.start", "http.response.body"):
            with self.subTest(fail_at=fail_at), original_open(path, "rb") as stream:
                def track_open(file, *args, **kwargs):
                    """Give the handler an observable handle for the package only."""
                    if file == path:
                        return stream
                    return original_open(file, *args, **kwargs)

                async def disconnect(message):
                    """Simulate a closed connection while writing headers or a chunk."""
                    if message["type"] == fail_at:
                        raise OSError("client disconnected")

                with patch.object(Path, "open", track_open):
                    response = ota.package(slug)
                    with self.assertRaises(ClientDisconnect):
                        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, AsyncMock(), disconnect)
                self.assertTrue(stream.closed)

    async def test_rotation_during_slot_scan_displays_one_install_link(self):
        """Move current to previous between slot reads and retain the current action."""
        self.publish("current", b"moving build")
        builds = ota._builds

        def rotate_between_slots():
            """Publish a replacement just as the scanner moves on to previous."""
            for slot, data, path in builds():
                yield slot, data, path
                if slot == "current":
                    (self.root / "current").rename(self.root / "previous")
                    self.publish("current", b"new build")

        async with support.api_client() as client:
            with patch.object(ota, "_builds", side_effect=rotate_between_slots) as scan:
                response = await client.get("/install")
                scan.assert_called_once_with()
            self.assertEqual(response.text.count("itms-services:"), 1)
            self.assertIn(">Install</a>", response.text)
            self.assertNotIn("Install previous build", response.text)
