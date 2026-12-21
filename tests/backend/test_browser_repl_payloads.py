"""Exercise the browser REPL snippets against a local tab and filesystem fixture."""
import asyncio
import json
import shutil
import subprocess
import unittest
from unittest.mock import AsyncMock, patch

from tests.backend import support
import browser


class BrowserPayloadTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(browser.mcp, "session_pwd", str(self.root)))
        self.enterContext(patch.object(browser.daemon, "call", AsyncMock(return_value={
            "browserBinding": {"windowId": 1},
        })))
        self.enterContext(patch.object(browser, "_require_awake", AsyncMock()))
        self.enterContext(patch.object(browser, "_tabs_cache", None))
        self.enterContext(patch.object(browser, "_page_titles", {}))

    async def read(self, kind):
        if kind == "tabs":
            return await browser.list_tabs(force=True, session_id="s", show_all=True)
        return await browser.tab_text("t")

    @unittest.skipUnless(shutil.which("node"), "Node required to execute the REPL snippets")
    async def test_real_js_filters_favicons_and_spills_large_results(self):
        preamble = """
          const fs = await import('node:fs/promises');
          const icons = ['http://x', 'https://x', 'data:image/png,x',
              'data:image/png,'.padEnd(2048, 'a'), 'data:image/png,'.padEnd(2049, 'a'),
              'data:image/png,'.padEnd(100000, 'a'), 'https://x'.padEnd(2049, 'a'), 'data:text/html,x', 'file:///x', null];
          const listBrowserTabs = () => icons.map((faviconUrl, i) => ({
              id: i, targetId: 't'+i, url: 'https://x', title: 'a'.repeat(size), faviconUrl, windowId: 1}));
          const chrome = {tabs: {query: () => []}};
          const attachBrowserTab = () => ({url: () => 'https://x', title: () => 'T'});
          const snapshot = () => ({tree: 'x'.repeat(size)});
        """
        for kind in ("tabs", "text"):
            # The page fixture has a fixed JSON envelope around its content.
            envelope = len('{"url":"https://x","title":"T","mode":"snapshot","content":""}')
            sizes = (80, 15000) if kind == "tabs" else (12000 - envelope, 12001 - envelope)
            for size in sizes:
                with self.subTest(kind=kind, size=size):
                    async def repl(code, **kwargs):
                        script = f"const pwd={json.dumps(str(self.root))}, size={size};" + preamble + code
                        raw = subprocess.check_output(["node", "--input-type=module", "-e", script], text=True)
                        reply = json.loads(raw)
                        self.assertEqual(isinstance(reply, dict) and "__relayArtifactPath" in reply, size == sizes[-1])
                        return reply
                    with patch.object(browser.mcp, "repl_json", repl):
                        result = await self.read(kind)
                    if kind == "text":
                        self.assertEqual(result["content"], "x" * size)
                    else:
                        self.assertEqual([tab["favicon"] for tab in result], [
                            "http://x", "https://x", "data:image/png,x", "data:image/png,".ljust(2048, "a"),
                            None, None, None, None, None, None,
                        ])
                    self.assertFalse(list((self.root / "artifacts").glob("*")))

    async def test_malformed_artifact_is_unlinked_for_both_calls(self):
        directory = self.root / "artifacts"
        directory.mkdir()
        for kind in ("tabs", "text"):
            with self.subTest(kind=kind), patch.object(browser.uuid, "uuid4") as uid:
                uid.return_value.hex = "fixture"
                path = directory / ".relay-fixture.json"
                path.write_text("[truncated")
                with patch.object(browser.mcp, "session_pwd", None), patch.object(
                    browser.mcp, "repl_json", AsyncMock(return_value={"__relayArtifactPath": str(path)})
                ), self.assertRaises(json.JSONDecodeError):
                    await self.read(kind)
                self.assertFalse(path.exists())

    async def test_lost_reply_cleans_hidden_spill_in_original_session(self):
        directory = self.root / "artifacts"
        directory.mkdir()
        for error in (TimeoutError(), asyncio.CancelledError()):
            with self.subTest(error=type(error).__name__), patch.object(browser.uuid, "uuid4") as uid:
                uid.return_value.hex = "fixture"
                path = directory / ".relay-fixture.json"
                async def lose_reply(_code, _title, _timeout):
                    path.write_text("[]")
                    browser.mcp.session_pwd = None
                    raise error
                async def cold_start():
                    browser.mcp.session_pwd = str(self.root)
                with patch.object(browser.mcp, "session_pwd", None), patch.object(
                    browser.mcp, "ensure", cold_start
                ), patch.object(browser.mcp, "_raw_repl", lose_reply), patch.object(
                    browser.mcp, "_spawn", AsyncMock()
                ), self.assertRaises(type(error)):
                    await self.read("tabs")
                self.assertFalse(path.exists())

    async def test_rejects_foreign_paths_and_symlinks_without_removing_target(self):
        directory = self.root / "artifacts"
        directory.mkdir()
        foreign = self.root / "other" / "artifacts" / ".relay-fixture.json"
        foreign.parent.mkdir(parents=True)
        foreign.write_text("[]")
        link = directory / foreign.name
        link.symlink_to(foreign)
        with patch.object(browser.uuid, "uuid4") as uid:
            uid.return_value.hex = "fixture"
            for path in (foreign, link, foreign.relative_to(self.root)):
                with patch.object(browser.mcp, "repl_json", AsyncMock(return_value={"__relayArtifactPath": str(path)})):
                    with self.assertRaisesRegex(ValueError, "artifact path"):
                        await self.read("tabs")
                self.assertEqual(foreign.read_text(), "[]")
