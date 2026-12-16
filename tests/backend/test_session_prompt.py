"""lastPrompt holds the user's own words, never text Aside or another agent injected into the run."""
import json
from pathlib import Path

from tests.backend import support

import sessions

FIXTURE = json.loads((Path(__file__).parents[1] / "fixtures" / "injected-prompts.json").read_text("utf-8"))


class SessionPromptTests(support.IsolatedBackendTest):
    def test_real_runs_yield_only_the_users_words(self):
        for chat in FIXTURE["chats"]:
            with self.subTest(chat["title"]):
                prompt = sessions._first_user_text({"userMessage": chat["userMessage"]})
                self.assertEqual(prompt, chat["expectedPrompt"])
                # The old reader took the first text block, which was the injected notice.
                self.assertEqual(sessions._texts(chat["userMessage"])[0], chat["oldLastPrompt"])

    def test_inline_wrappers_are_stripped(self):
        for case in FIXTURE["inlineWrappers"]:
            with self.subTest(case["expected"]):
                self.assertEqual(sessions.strip_injected(case["text"]), case["expected"])

    def test_legacy_shapes_still_read(self):
        self.assertEqual(sessions._first_user_text({"userMessage": "plain prompt"}), "plain prompt")
        self.assertEqual(sessions._first_user_text({"userMessage": {"content": [{"type": "text", "text": "block prompt"}]}}), "block prompt")
        self.assertEqual(sessions._first_user_text({"userMessage": None}), "")
        self.assertEqual(sessions._first_user_text(None), "")

    async def test_list_and_native_previews_expose_the_clean_prompt(self):
        previews = [
            {
                "id": f"PROMPTCHAT{index:06d}",
                "title": chat["title"],
                "status": "idle",
                "createdAt": "2026-12-16T08:00:00.000Z",
                "updatedAt": "2026-12-16T08:00:00.000Z",
                "latestRun": {
                    "startedAt": f"2026-12-16T09:{index:02d}:00.000Z",
                    "finishedAt": f"2026-12-16T09:{index:02d}:30.000Z",
                    "userMessage": chat["userMessage"],
                },
            }
            for index, chat in enumerate(FIXTURE["chats"])
        ]
        self.native_call.side_effect = None
        self.native_call.return_value = previews
        expected = {chat["title"]: chat["expectedPrompt"] for chat in FIXTURE["chats"]}

        listed = await sessions.list_sessions(None, limit=20)
        self.assertEqual({item["title"]: item["lastPrompt"] for item in listed["items"]}, expected)

        native = await sessions.native_session_previews(limit=20)
        self.assertEqual({item["title"]: item["lastPrompt"] for item in native["items"]}, expected)
