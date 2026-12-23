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

    async def test_models_endpoint_returns_removed_from_catalog_setting(self):
        current = {"provider": "openai-codex", "modelId": "gpt", "thinkingLevel": "high", "speed": "standard"}

        async def dispatch(procedure, value, *, mutation=False):
            if procedure == "models.listAvailable":
                return AVAILABLE
            if procedure == "settings.get" and value.get("key") == "defaultModel":
                return current
            if procedure == "settings.get" and value.get("key") == "asideModelCatalog":
                return {"added": [], "removed": ["gpt-6.1-sol", "", 123, "gemini-3.8-flash"]}
            raise AssertionError((procedure, value))

        self.native_call.side_effect = dispatch
        async with support.api_client() as client:
            response = await client.get("/api/models")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["removed"], ["gpt-6.1-sol", "gemini-3.8-flash"])

    async def test_models_endpoint_degrades_gracefully_when_catalog_setting_errors(self):
        current = {"provider": "openai-codex", "modelId": "gpt", "thinkingLevel": "high", "speed": "standard"}

        async def dispatch(procedure, value, *, mutation=False):
            if procedure == "models.listAvailable":
                return AVAILABLE
            if procedure == "settings.get" and value.get("key") == "defaultModel":
                return current
            if procedure == "settings.get" and value.get("key") == "asideModelCatalog":
                raise RuntimeError("setting unavailable")
            raise AssertionError((procedure, value))

        self.native_call.side_effect = dispatch
        async with support.api_client() as client:
            response = await client.get("/api/models")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["removed"], [])

    async def test_model_change_toggles_fast_mode_when_supported(self):
        available = [
            *AVAILABLE,
            {"id": "slow", "name": "Slow", "provider": "claude-code",
             "availableThinkingLevels": ["low", "high"], "supportsFastMode": False},
        ]
        current = {"provider": "openai-codex", "modelId": "gpt", "thinkingLevel": "high", "speed": "standard"}
        sent_models = []

        async def dispatch(procedure, value, *, mutation=False):
            if procedure == "models.listAvailable":
                return available
            if procedure == "sessions.get":
                return {"id": SESSION_ID, "model": current}
            if procedure == "sessions.update":
                sent_models.append(value["model"])
                return {"id": SESSION_ID, "model": value["model"]}
            raise AssertionError(procedure)

        self.native_call.side_effect = dispatch
        with patch.object(sessions, "session_dir", return_value=Path("/tmp")):
            async with support.api_client() as client:
                enabled = await client.put(f"/api/sessions/{SESSION_ID}/model", json={
                    "provider": "openai-codex", "modelId": "gpt", "thinkingLevel": "high", "fastMode": True})
                clamped = await client.put(f"/api/sessions/{SESSION_ID}/model", json={
                    "provider": "claude-code", "modelId": "slow", "thinkingLevel": "high", "fastMode": True})
                invalid = await client.put(f"/api/sessions/{SESSION_ID}/model", json={
                    "provider": "openai-codex", "modelId": "gpt", "thinkingLevel": "high", "fastMode": "yes"})
        self.assertEqual(enabled.status_code, 200)
        self.assertIs(enabled.json()["fastMode"], True)
        self.assertEqual(sent_models[0]["speed"], "fast")
        self.assertEqual(clamped.status_code, 200)
        self.assertIs(clamped.json()["fastMode"], False)
        self.assertEqual(sent_models[1]["speed"], "standard")
        self.assertEqual(invalid.status_code, 400)

    def test_routine_session_model_is_sent_with_speed(self):
        value = {"sessionConfig": {"model": {"provider": "p", "modelId": "m", "thinkingLevel": "high",
                                             "fastMode": False}, "permissionMode": "guard"}}
        native_workspace._daemon_session_model(value)
        self.assertEqual(value["sessionConfig"]["model"]["speed"], "standard")
        self.assertNotIn("fastMode", value["sessionConfig"]["model"])
        self.assertEqual(value["sessionConfig"]["permissionMode"], "guard")
