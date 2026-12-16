"""The private personal profile: loading, neutral fallback, and the web app's slice."""
import json
import os
from pathlib import Path
from unittest.mock import patch

from tests.backend import support

import user_profile

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/profile.test.json"


class ProfileTests(support.IsolatedBackendTest):
    def tearDown(self):
        user_profile.reload()

    def test_the_suite_reads_only_the_invented_fixture(self):
        self.assertEqual(user_profile.path(), FIXTURE)
        self.assertEqual(user_profile.user_name(), "Alex")
        self.assertIn("alex", user_profile.self_names())
        self.assertEqual(user_profile.personal_emails_phrase(), "alex@example.com and alex.family@example.com")
        self.assertEqual(user_profile.family_names(), ["Jordan", "Leo", "Robin", "Remy"])

    def test_missing_or_broken_profile_falls_back_to_neutral_values(self):
        broken = self.root / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        for target in (self.root / "missing.json", broken):
            with self.subTest(target=target.name), patch.dict(os.environ, {user_profile.PROFILE_ENV: str(target)}):
                user_profile.reload()
                self.assertEqual(user_profile.load(), {})
                self.assertEqual(user_profile.user_name(), "the user")
                self.assertEqual(user_profile.personal_emails_phrase(), "my personal email")
                self.assertEqual(user_profile.strings("slack", "activityChannels"), [])
                self.assertEqual(user_profile.term_alternation([]), user_profile.NEVER)
                self.assertEqual(user_profile.web_profile(), {})

    def test_term_alternation_escapes_literals(self):
        import re

        pattern = re.compile(rf"\b(?:{user_profile.term_alternation(['h&m', 'acme app', 'a.b'])})\b", re.IGNORECASE)
        self.assertTrue(pattern.search("Return the H&M parcel"))
        self.assertTrue(pattern.search("Acme  App crash"))
        self.assertFalse(pattern.search("axb"))

    async def test_profile_route_serves_only_the_web_slice_and_requires_auth(self):
        expected = json.loads(FIXTURE.read_text(encoding="utf-8"))["web"]
        async with support.api_client() as client:
            response = await client.get("/api/profile")
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["scopeTerms"], expected["scopeTerms"])
            self.assertEqual(body["childName"], "Leo")
            self.assertNotIn("slack", body)
            self.assertNotIn("personalEmails", body)
            client.headers.clear()
            self.assertEqual((await client.get("/api/profile")).status_code, 401)
