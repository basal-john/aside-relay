"""Aside 2.0 stores model speed as a string, while the web client reads a boolean fastMode."""
from tests.backend import support

from pathlib import Path
from unittest.mock import patch

import daemon
import native_workspace
import sessions


SESSION_ID = support.SESSION_ID
AVAILABLE = [{"id": "gpt", "name": "GPT", "provider": "openai-codex",
              "availableThinkingLevels": ["low", "high"], "supportsFastMode": True}]


class ModelSpeedTranslationTests(support.IsolatedBackendTest):
    def test_daemon_speed_becomes_client_fast_mode(self):
        for speed, fast in (("standard", False), ("fast", True), ("ultrafast", True)):
            model = {"provider": "p", "modelId": "m", "thinkingLevel": "high", "speed": speed}
            self.assertEqual(daemon.model_to_client(model)["fastMode"], fast)
            self.assertEqual(daemon.model_to_client(model)["speed"], speed)

    def test_legacy_fast_mode_still_reads(self):
        model = {"provider": "p", "modelId": "m", "thinkingLevel": "high", "fastMode": True}
        self.assertEqual(daemon.model_to_client(model)["fastMode"], True)
        self.assertEqual(daemon.model_to_client(model)["speed"], "fast")

    def test_client_config_becomes_daemon_speed(self):
        base = {"provider": "p", "modelId": "m", "thinkingLevel": "high"}
        self.assertEqual(daemon.model_to_daemon({**base, "fastMode": True}), {**base, "speed": "fast"})
        self.assertEqual(daemon.model_to_daemon({**base, "fastMode": False}), {**base, "speed": "standard"})
        self.assertEqual(daemon.model_to_daemon({**base, "speed": "ultrafast"}), {**base, "speed": "ultrafast"})

    async def test_models_endpoint_returns_fast_mode_for_aside2_session(self):
        current = {"provider": "openai-codex", "modelId": "gpt", "thinkingLevel": "high", "speed": "fast"}

        async def dispatch(procedure, value, *, mutation=False):
            if procedure == "models.listAvailable":
                return AVAILABLE
            if procedure == "sessions.get":
                return {"id": SESSION_ID, "model": current}
            raise AssertionError(procedure)

        self.native_call.side_effect = dispatch
        with patch.object(sessions, "session_dir", return_value=Path("/tmp")):
            async with support.api_client() as client:
                response = await client.get(f"/api/models?session_id={SESSION_ID}")
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.json()["current"]["fastMode"], True)

    async def test_model_change_sends_speed_and_returns_fast_mode(self):
        current = {"provider": "openai-codex", "modelId": "gpt", "thinkingLevel": "high", "speed": "standard"}
        sent = {}

        async def dispatch(procedure, value, *, mutation=False):
            if procedure == "models.listAvailable":
                return AVAILABLE
            if procedure == "sessions.get":
                return {"id": SESSION_ID, "model": current}
            if procedure == "sessions.update":
                sent.update(value["model"])
                return {"id": SESSION_ID, "model": value["model"]}
            raise AssertionError(procedure)

        self.native_call.side_effect = dispatch
        with patch.object(sessions, "session_dir", return_value=Path("/tmp")):
            async with support.api_client() as client:
                response = await client.put(f"/api/sessions/{SESSION_ID}/model", json={
                    "provider": "openai-codex", "modelId": "gpt", "thinkingLevel": "low"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(sent, {"provider": "openai-codex", "modelId": "gpt", "thinkingLevel": "low", "speed": "standard"})
        self.assertIs(response.json()["fastMode"], False)

    def test_routine_session_model_is_sent_with_speed(self):
        value = {"sessionConfig": {"model": {"provider": "p", "modelId": "m", "thinkingLevel": "high",
                                             "fastMode": False}, "permissionMode": "guard"}}
        native_workspace._daemon_session_model(value)
        self.assertEqual(value["sessionConfig"]["model"]["speed"], "standard")
        self.assertNotIn("fastMode", value["sessionConfig"]["model"])
        self.assertEqual(value["sessionConfig"]["permissionMode"], "guard")
