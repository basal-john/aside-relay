"""Isolate backend tests from the signed-in Aside account and external services."""
import logging
import os
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

_storage = tempfile.TemporaryDirectory(prefix="aside-relay-backend-tests-")
logging.getLogger("httpx").setLevel(logging.WARNING)
TEST_ROOT = Path(_storage.name)
TEST_TOKEN = "isolated-backend-test-token"
SESSION_ID = "TEST_SESSION-00000001"

os.environ.update({
    # Invented names, accounts and IDs only: the suite never reads the real personal profile.
    "ASIDE_RELAY_PROFILE_FILE": str(Path(__file__).resolve().parents[1] / "fixtures/profile.test.json"),
    "ASIDE_RELAY_TOKEN": TEST_TOKEN,
    "ASIDE_RELAY_DEVICES_FILE": str(TEST_ROOT / "devices.json"),
    "ASIDE_RELAY_TOKEN_FILE": str(TEST_ROOT / "token"),
    "ASIDE_USER_DIR": str(TEST_ROOT / "aside"),
    "ASIDE_BIN": str(TEST_ROOT / "unavailable-aside"),
    "ASIDE_DAEMON_URL": "http://127.0.0.1:1",
    "ASIDE_RELAY_FOLLOWUPS_FILE": str(TEST_ROOT / "followups.json"),
    "ASIDE_RELAY_BASAL_BRIEF_FILE": str(TEST_ROOT / "basal-brief/entries.jsonl"),
    "ASIDE_RELAY_HOME_SNAPSHOT_FILE": str(TEST_ROOT / "state/home-snapshot.json"),
    "ASIDE_RELAY_HOME_DISMISSED_FILE": str(TEST_ROOT / "state/home-dismissed.json"),
    "ASIDE_RELAY_HOME_VETTING_FILE": str(TEST_ROOT / "state/home-vetting.json"),
    "ASIDE_RELAY_HOME_PROACTIVE_FILE": str(TEST_ROOT / "state/home-proactive.json"),
    "ASIDE_RELAY_VERTEX_TOKEN_BIN": str(TEST_ROOT / "unavailable-vertex-token"),
    "ASIDE_RELAY_SLACK_SWEEP_FILE": str(TEST_ROOT / "state/slack-sweep-cache.json"),
    "ASIDE_RELAY_SLACK_LEDGER_FILE": str(TEST_ROOT / "state/slack-sweep/ledger.md"),
    "ASIDE_RELAY_HEX_REPORTS_DIR": str(TEST_ROOT / "hex/action-reports"),
    "ASIDE_RELAY_HEX_MEETINGS_DIR": str(TEST_ROOT / "hex/meetings"),
    "ASIDE_RELAY_ONE_ON_ONE_FILE": str(TEST_ROOT / "t3-automations/one-on-one.jsonl"),
    "ASIDE_RELAY_COMPASS_JOURNAL_FILE": str(TEST_ROOT / "compass/Journal.md"),
    "ASIDE_RELAY_HOME_AS_OF_FILE": str(TEST_ROOT / "home-as-of.json"),
    # Work away mode depends on the real date; tests that need it turn it on (test_work_away).
    "ASIDE_RELAY_WORK_AWAY": "0",
    "ASIDE_RELAY_WEB_PUSH_DIR": str(TEST_ROOT / "push"),
    "ASIDE_RELAY_WEB_PUSH": "1",
    "ASIDE_RELAY_TURN_ALERTS": "0",
    "ASIDE_RELAY_NTFY": "",
    "ASIDE_RELAY_ACCESS_TEAM": "",
    "ASIDE_RELAY_ACCESS_AUD": "",
    "ASIDE_RELAY_ACCESS_EMAILS": "",
    "ASIDE_RELAY_CF_SERVICE_TOKEN_FILE": str(TEST_ROOT / "missing-service-token"),
    "ASIDE_RELAY_ACCESS_CNS": "",
    "ASIDE_RELAY_APNS_ENV": str(TEST_ROOT / "missing-apns.env"),
    "ASIDE_RELAY_APNS_TOKENS_FILE": str(TEST_ROOT / "apns-tokens.json"),
})
for _key in ("APNS_KEY_ID", "APNS_TEAM_ID", "APNS_KEY_PATH", "APNS_TOPIC", "APNS_ENV"):
    os.environ.pop(_key, None)


class IsolatedBackendTest(IsolatedAsyncioTestCase):
    def setUp(self):
        self.storage = tempfile.TemporaryDirectory(prefix="case-", dir=TEST_ROOT)
        self.root = Path(self.storage.name)
        self.addCleanup(self.storage.cleanup)
        self.native_call = self.enterContext(patch(
            "daemon.daemon.call", new_callable=AsyncMock,
            side_effect=AssertionError("A native call must be explicitly stubbed."),
        ))
        self.extension_call = self.enterContext(patch(
            "daemon.daemon.extension", new_callable=AsyncMock,
            side_effect=AssertionError("An extension call must be explicitly stubbed."),
        ))


def api_client():
    import httpx
    import server

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app),
        base_url="http://isolated-tests.local",
        headers={"Authorization": f"Bearer {TEST_TOKEN}"},
    )
