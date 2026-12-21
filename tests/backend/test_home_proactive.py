import datetime as dt
import json
import stat
from unittest.mock import AsyncMock, patch

from tests.backend import support

import httpx

import compass
import config
import home_proactive
import home_snapshot
import home_vetting
import work_away


NOW = dt.datetime(2026, 12, 21, 10, tzinfo=dt.timezone.utc)


def card(title, modality="read"):
    return {
        "title": title, "detail": "Explore one short example.", "modality": modality,
        "domain": "Life & Focus", "fit": 3, "fitLabel": "Strong fit",
        "reason": "Build on a recent theme.", "prompt": "Help me explore the idea.",
        "nextModality": "watch", "privateField": "fixture only",
    }


class HomeProactiveTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.output = self.root / "home-proactive.json"
        self.attempts = self.root / "home-proactive.json.attempts.json"
        self.snapshot = self.root / "home-snapshot.json"
        self.aside = self.root / "aside"
        self.enterContext(patch.multiple(
            config, HOME_PROACTIVE_FILE=self.output, HOME_SNAPSHOT_FILE=self.snapshot,
            ASIDE_USER_DIR=self.aside, VET_ENABLED=True, VET_PROJECT="fixture-project", VET_FALLBACK_MODEL="",
        ))
        self.enterContext(patch.object(home_vetting, "_fetch_vertex_token", return_value="fixture-token"))
        self.posts = self.enterContext(patch.object(home_vetting.httpx, "post", side_effect=self.vertex))
        self.conversations = {
            "w": [{"role": "user", "content": "Review the testing standard for a work-only theme."}],
            "p": [{"role": "user", "content": [
                {"type": "text", "text": "Family garden, personal-only theme, /Users/fixture/private."},
                {"type": "image", "data": "unused payload"},
                {"type": "text", "text": (
                    'password=fixture-password api_key="fixture-api-value" Bearer fixture-bearer-value '
                    'https://fixture.test/path fixture@example.com'
                )},
            ]}],
            "mixed": [{"role": "user", "content": "Sprint planning and family confidential mixed theme."}],
            "mixed-link": [{"role": "user", "content": "Family linked topic https://app.notion.com/fixture"}],
        }
        self.native_call.side_effect = self.daemon
        self.requests = []
        self.modality = "read"
        self.title_suffix = "examples"
        self.bad_field = False

    def daemon(self, method, params):
        if method == "sessions.listPreviewItems":
            self.assertEqual(params["limit"], 24)
            for key in ("archived", "ephemeral", "routines", "coders"):
                self.assertEqual(params[key], "exclude")
            return [
                {"id": "w", "scope": "work", "updatedAt": NOW.isoformat()},
                {"id": "p", "scope": "personal", "updatedAt": NOW.isoformat()},
                {"id": "mixed", "updatedAt": NOW.isoformat()},
                {"id": "mixed-link", "scope": "personal", "updatedAt": NOW.isoformat()},
                {"id": "archive", "archived": True, "updatedAt": NOW.isoformat()},
                {"id": "routine", "routineId": "fixture-routine", "updatedAt": NOW.isoformat()},
                {"id": "coder", "coderId": "fixture-coder", "updatedAt": NOW.isoformat()},
            ]
        self.assertEqual(method, "sessions.messages")
        return self.conversations[params["sessionId"]]

    def vertex(self, url, **kwargs):
        body = kwargs["json"]
        evidence = json.loads(body["contents"][0]["parts"][0]["text"])
        self.requests.append(evidence)
        scopes = {key: {"inspiration": card(f"{key} {self.title_suffix}", self.modality)} for key in evidence}
        if "personal" in scopes:
            scopes["personal"]["todayLine"] = {
                "text": "Small steps count.", "author": "Original", "source": "https://fixture.test/source",
                "bridge": "Choose something that suits the day. api_key=fixture-output-credential",
                "prompt": "How can I make a small start?",
            }
        if self.bad_field:
            next(iter(scopes.values()))["inspiration"]["fit"] = True
        raw = "```json\n" + json.dumps(scopes) + "\n```"
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"thought": True, "text": "ignored reasoning"}, {"text": raw},
        ]}}]}, request=httpx.Request("POST", url))

    def write_snapshot(self, now=NOW):
        snapshot = home_snapshot._empty_snapshot(now, stale=False)
        snapshot["generatedAt"] = now.isoformat()
        snapshot["generatedAtEpoch"] = now.timestamp()
        snapshot["scopes"]["personal"]["compass"] = {
            "mode": "busy", "modeLabel": "Busy day", "oneMove": {"text": "Take a walk https://fixture.test/path"},
            "private": "do not forward",
        }
        self.snapshot.write_text(json.dumps(snapshot), encoding="utf-8")

    async def test_batch_is_scoped_redacted_hash_gated_and_rotates_next_day(self):
        self.write_snapshot()
        episode = self.aside / "memory" / "episodic" / "2026-12-21.md"
        episode.parent.mkdir(parents=True)
        episode.write_text(
            "## Family garden\nPersonal episode.\n## Sprint planning\nWork episode.\n"
            "## Family matters\nSprint planning private cross-scope episode.\n", encoding="utf-8",
        )
        with patch.object(compass, "compass_for_personal") as builder:
            first = await home_proactive.generate_home_proactive(now_dt=NOW)
            same = await home_proactive.generate_home_proactive(now_dt=NOW)
        builder.assert_not_called()
        self.assertEqual(first["scopes"], ["work", "personal"])
        self.assertEqual(same["skipped"], "current daily cards")
        self.posts.assert_called_once()
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        work, personal = (json.dumps(self.requests[0][scope]) for scope in ("work", "personal"))
        self.assertIn("work-only theme", work)
        self.assertIn("Work episode", work)
        self.assertNotIn("personal-only theme", work)
        self.assertNotIn("Personal episode", work)
        self.assertIn("personal-only theme", personal)
        self.assertIn("Personal episode", personal)
        self.assertIn("Take a walk [redacted]", personal)
        for forbidden in ("Work episode", "mixed theme", "cross-scope", "linked topic", "do not forward"):
            self.assertNotIn(forbidden, personal)
        self.assertNotIn("mixed theme", work)
        self.assertNotIn("linked topic", work)
        prompt = json.dumps(self.posts.call_args.kwargs["json"])
        saved = self.output.read_text(encoding="utf-8")
        for forbidden in (
            "fixture-password", "fixture-api-value", "fixture-bearer-value", "fixture-output-credential",
            "fixture@example.com", "fixture.test", "/Users/", "unused payload",
        ):
            self.assertNotIn(forbidden, prompt)
            self.assertNotIn(forbidden, saved)
        self.assertIn("Choose something that suits the day. [REDACTED]", saved)

        prior = self.output.read_bytes()
        attempts = self.attempts.read_bytes()
        self.native_call.reset_mock()
        self.conversations["p"] = [{"role": "user", "content": "Family reading project."}]
        changed = await home_proactive.generate_home_proactive(now_dt=NOW)
        self.assertEqual(changed["skipped"], "current daily cards")
        self.native_call.assert_not_called()
        self.posts.assert_called_once()
        self.assertEqual(self.output.read_bytes(), prior)
        self.assertEqual(self.attempts.read_bytes(), attempts)

        next_day = NOW + dt.timedelta(days=1)
        repeat = await home_proactive.generate_home_proactive(now_dt=next_day)
        self.assertFalse(repeat["ok"])
        self.assertEqual(self.output.read_bytes(), prior)
        self.modality, self.title_suffix = "watch", "new perspective"
        skipped = await home_proactive.generate_home_proactive(now_dt=next_day)
        self.assertEqual(skipped["skipped"], "same day and inputs")
        self.assertEqual(self.posts.call_count, 2)
        refreshed = await home_proactive.generate_home_proactive(now_dt=next_day, force=True)
        self.assertEqual(refreshed["scopes"], ["work", "personal"])
        self.assertEqual(self.requests[-1]["work"]["rotation"][0]["modality"], "read")

        self.title_suffix = "forced perspective"
        forced = await home_proactive.generate_home_proactive(now_dt=next_day, force=True)
        self.assertEqual(forced["scopes"], ["work", "personal"])
        self.assertEqual(self.posts.call_count, 4)
        cards = home_proactive.read_proactive_sync(self.output, now_dt=next_day)
        self.assertEqual(cards["work"]["inspiration"]["title"], "work forced perspective")

    async def test_current_complete_scope_skips_while_invalid_scope_regenerates(self):
        now = NOW.astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30)))
        self.write_snapshot(now)
        stamp = dt.datetime(2026, 12, 20, 21, tzinfo=dt.timezone.utc).isoformat()
        work = {"inspiration": {**card("Cached work"), "generatedAt": stamp}}
        personal = {
            "inspiration": {**card("Cached personal"), "generatedAt": stamp},
            "todayLine": {
                "text": "Small steps count.", "author": "Original",
                "bridge": "Choose one small step.", "prompt": "How can I start?",
            },
        }
        invalid_work = {"inspiration": {**work["inspiration"], "generatedAt": "invalid"}}
        incomplete_personal = {"inspiration": personal["inspiration"]}
        for due_scope, retained_scope, scopes in (
            ("work", "personal", {"work": invalid_work, "personal": personal}),
            ("personal", "work", {"work": work, "personal": incomplete_personal}),
        ):
            with self.subTest(due=due_scope):
                self.output.write_text(json.dumps({"version": 1, "scopes": scopes}), encoding="utf-8")
                result = await home_proactive.generate_home_proactive(now_dt=now)
                self.assertEqual(result["scopes"], [due_scope])
                self.assertEqual(set(self.requests[-1]), {due_scope})
                saved = json.loads(self.output.read_text(encoding="utf-8"))["scopes"]
                self.assertEqual(saved[retained_scope], scopes[retained_scope])
        self.assertEqual(self.posts.call_count, 2)

    async def test_newer_work_sessions_leave_room_for_an_older_personal_session(self):
        self.write_snapshot()
        work_previews = [
            {"id": f"w-{i}", "scope": "work", "updatedAt": (NOW - dt.timedelta(minutes=i)).isoformat()}
            for i in range(12)
        ]
        personal_preview = {"id": "p", "scope": "personal", "updatedAt": (NOW - dt.timedelta(hours=1)).isoformat()}
        self.conversations.update({item["id"]: self.conversations["w"] for item in work_previews})

        def crowded_daemon(method, params):
            if method == "sessions.listPreviewItems":
                self.assertEqual(params["limit"], 24)
                return [*work_previews, personal_preview]
            return self.daemon(method, params)

        self.native_call.side_effect = crowded_daemon
        result = await home_proactive.generate_home_proactive(now_dt=NOW)
        self.assertEqual(result["scopes"], ["work", "personal"])
        self.posts.assert_called_once()
        self.assertEqual(len(self.requests[0]["work"]["conversations"]), 4)
        self.assertIn("personal-only theme", self.requests[0]["personal"]["conversations"][0][0]["text"])
        message_reads = [params["sessionId"] for (method, params), _ in self.native_call.await_args_list
                         if method == "sessions.messages"]
        self.assertCountEqual(message_reads, [f"w-{i}" for i in range(10)] + ["p"])

    async def test_vertex_schema_rotates_each_scope_independently(self):
        self.write_snapshot()

        def assert_modalities(expected):
            schema = self.posts.call_args.kwargs["json"]["generationConfig"]["responseSchema"]
            for scope, allowed in expected.items():
                with self.subTest(scope=scope):
                    inspiration = schema["properties"][scope]["properties"]["inspiration"]["properties"]
                    self.assertEqual(inspiration["modality"]["enum"], allowed)
                    self.assertEqual(inspiration["nextModality"]["enum"], ["read", "watch", "do"])

        initial = await home_proactive.generate_home_proactive(now_dt=NOW, dry_run=True)
        self.assertTrue(initial["ok"])
        all_modalities = ["read", "watch", "do"]
        assert_modalities({"work": all_modalities, "personal": all_modalities})

        def history(days_ago, modality):
            return {"day": (NOW.date() - dt.timedelta(days=days_ago)).isoformat(),
                    "title": "Earlier recommendation", "domain": "Life & Focus", "modality": modality}

        self.output.write_text(json.dumps({"version": 1, "scopes": {
            "work": {"history": [history(2, "read"), history(1, "watch")]},
            "personal": {"history": [history(1, "do")]},
        }}), encoding="utf-8")
        rotated = await home_proactive.generate_home_proactive(now_dt=NOW, dry_run=True)
        self.assertTrue(rotated["ok"])
        assert_modalities({"work": ["read", "do"], "personal": ["read", "watch"]})

    async def test_invalid_first_batch_spends_its_scope_hashes_until_forced_or_changed(self):
        self.write_snapshot()
        self.bad_field = True

        def vertex_with_missing_json(url, **kwargs):
            attempts = json.loads(self.attempts.read_text(encoding="utf-8"))["scopes"]
            self.assertEqual(stat.S_IMODE(self.attempts.stat().st_mode), 0o600)
            for scope in ("work", "personal"):
                self.assertEqual(attempts[scope]["day"], NOW.date().isoformat())
                self.assertEqual(len(attempts[scope]["inputHashes"]), 1)
            self.assertFalse(self.output.exists())
            return httpx.Response(200, json={"candidates": []}, request=httpx.Request("POST", url))

        self.posts.side_effect = vertex_with_missing_json
        failed = await home_proactive.generate_home_proactive(now_dt=NOW)
        self.assertFalse(failed["ok"])
        same = await home_proactive.generate_home_proactive(now_dt=NOW)
        self.assertEqual(same["skipped"], "same day and inputs")
        self.posts.assert_called_once()

        original = self.conversations["p"]
        self.conversations["p"] = [{"role": "user", "content": "Family reading project."}]
        self.posts.side_effect = self.vertex
        failed_change = await home_proactive.generate_home_proactive(now_dt=NOW)
        self.assertFalse(failed_change["ok"])
        self.assertEqual(set(self.requests[-1]), {"personal"})
        self.conversations["p"] = original
        reverted = await home_proactive.generate_home_proactive(now_dt=NOW)
        self.assertEqual(reverted["skipped"], "same day and inputs")
        self.assertEqual(self.posts.call_count, 2)
        self.assertFalse(self.output.exists())

        self.bad_field = False
        forced = await home_proactive.generate_home_proactive(now_dt=NOW, force=True)
        self.assertEqual(forced["scopes"], ["work", "personal"])
        self.assertEqual(self.posts.call_count, 3)
        self.assertIsNotNone(home_proactive.read_proactive_sync(self.output, now_dt=NOW)["personal"]["todayLine"])

    async def test_enable_gate_dry_run_and_corrupt_snapshot(self):
        self.snapshot.write_bytes(b"\xffnot-json")
        with patch.object(config, "VET_ENABLED", False):
            disabled = await home_proactive.generate_home_proactive(now_dt=NOW, force=True)
        self.assertEqual(disabled["skipped"], "vetting disabled")
        self.assertFalse(self.output.exists())
        self.posts.assert_not_called()
        self.native_call.assert_not_called()

        fallback = {"mode": "travel", "modeLabel": "Travel", "oneMove": {"text": "Take a break"}}
        with patch.object(compass, "compass_for_personal", return_value=fallback) as builder:
            first = await home_proactive.generate_home_proactive(now_dt=NOW, dry_run=True)
        builder.assert_called_once_with({}, NOW)
        self.assertEqual(first["scopes"], ["work", "personal"])
        self.assertEqual(self.requests[0]["personal"]["compass"]["mode"], "travel")
        self.assertFalse(self.output.exists())
        self.assertFalse(self.attempts.exists())
        self.assertFalse(self.output.with_suffix(".json.lock").exists())

        await home_proactive.generate_home_proactive(now_dt=NOW)
        valid = self.output.read_bytes()
        self.bad_field = True
        invalid = await home_proactive.generate_home_proactive(now_dt=NOW, force=True)
        self.assertFalse(invalid["ok"])
        self.assertEqual(self.output.read_bytes(), valid)

    async def test_absent_daemon_uses_local_evidence(self):
        self.write_snapshot()
        episode = self.aside / "memory" / "episodic" / "2026-12-21.md"
        episode.parent.mkdir(parents=True)
        episode.write_text("## Family garden\nA local episode.\n", encoding="utf-8")
        self.native_call.side_effect = httpx.ConnectError("fixture daemon unavailable")

        result = await home_proactive.generate_home_proactive(now_dt=NOW)

        self.assertEqual(result["scopes"], ["work", "personal"])
        self.posts.assert_called_once()
        personal = self.requests[0]["personal"]
        self.assertEqual(personal["conversations"], [])
        self.assertEqual(personal["episodes"], [{"heading": "Family garden", "snippet": "A local episode."}])
        self.assertEqual(personal["compass"]["oneMove"], "Take a walk [redacted]")
        self.assertIsNotNone(home_proactive.read_proactive_sync(self.output, now_dt=NOW)["personal"]["inspiration"])

    async def test_away_generation_and_get_project_only_public_fields(self):
        self.write_snapshot()
        await home_proactive.generate_home_proactive(now_dt=NOW)
        with patch.object(work_away, "work_away", return_value={"state": "away"}):
            self.native_call.reset_mock()
            away = await home_proactive.generate_home_proactive(now_dt=NOW, force=True)
        self.assertEqual(away["scopes"], ["personal"])
        messages = [call.args[1]["sessionId"] for call in self.native_call.call_args_list if call.args[0] == "sessions.messages"]
        self.assertNotIn("w", messages)

        home_snapshot.store.reset_memory()
        self.addCleanup(home_snapshot.store.reset_memory)
        self.enterContext(patch.object(home_snapshot.store, "_path_override", self.snapshot))
        self.enterContext(patch.object(home_snapshot.store, "_dismissed_path_override", self.root / "dismissed.json"))
        reminders = self.enterContext(patch.object(
            home_snapshot, "collect_reminders", new_callable=AsyncMock,
            side_effect=AssertionError("A fresh snapshot must serve from disk."),
        ))
        count = self.posts.call_count
        with patch.object(home_snapshot, "_local_now", return_value=NOW):
            async with support.api_client() as client:
                response = await client.get("/api/home-snapshot", params={"scope": "personal"})
                self.assertEqual(response.status_code, 200)
                payload = response.json()
                self.assertEqual(payload["inspiration"], payload["scopes"]["personal"]["inspiration"])
                self.assertEqual(payload["inspiration"]["generatedAt"], NOW.isoformat())
                self.assertEqual(payload["todayLine"]["author"], "Original")
                self.assertNotIn("source", payload["todayLine"])
                self.assertNotIn("privateField", payload["inspiration"])
                self.assertNotIn("inputHashes", payload["scopes"]["personal"])
                with patch.object(work_away, "work_away", return_value={"state": "away"}):
                    work = await client.get("/api/home-snapshot", params={"scope": "work"})
                self.assertIsNone(work.json()["inspiration"])
                self.output.write_bytes(b"\xffnot-json")
                malformed = await client.get("/api/home-snapshot", params={"scope": "personal"})
                self.assertEqual(malformed.status_code, 200)
                self.assertIsNone(malformed.json()["inspiration"])
                self.assertIsNone(malformed.json()["todayLine"])
                self.output.unlink()
                missing = await client.get("/api/home-snapshot", params={"scope": "personal"})
                self.assertEqual(missing.status_code, 200)
                for field in ("inspiration", "todayLine"):
                    self.assertIsNone(missing.json()[field])
                    self.assertIsNone(missing.json()["scopes"]["personal"][field])
        self.assertEqual(self.posts.call_count, count)
        reminders.assert_not_awaited()

    async def test_get_expires_each_scope_at_local_midnight(self):
        timezone = dt.timezone(dt.timedelta(hours=5, minutes=30))
        before_midnight = dt.datetime(2026, 12, 21, 23, 59, tzinfo=timezone)
        midnight = before_midnight + dt.timedelta(minutes=1)
        utc_stamp = before_midnight.astimezone(dt.timezone.utc)
        self.write_snapshot(before_midnight)
        result = await home_proactive.generate_home_proactive(now_dt=utc_stamp)
        self.assertEqual(result["scopes"], ["work", "personal"])
        cache, attempts = self.output.read_bytes(), self.attempts.read_bytes()

        home_snapshot.store.reset_memory()
        self.addCleanup(home_snapshot.store.reset_memory)
        self.enterContext(patch.object(home_snapshot.store, "_path_override", self.snapshot))
        self.enterContext(patch.object(home_snapshot.store, "_dismissed_path_override", self.root / "dismissed.json"))
        self.enterContext(patch.object(home_snapshot.store, "_run_refresh", new_callable=AsyncMock))
        clock = self.enterContext(patch.object(home_snapshot, "_local_now", return_value=before_midnight))
        async with support.api_client() as client:
            current = await client.get("/api/home-snapshot")
            self.assertEqual(current.status_code, 200)
            scopes = current.json()["scopes"]
            for scope in ("work", "personal"):
                self.assertEqual(scopes[scope]["inspiration"]["generatedAt"], utc_stamp.isoformat())
            self.assertEqual(scopes["personal"]["todayLine"]["text"], "Small steps count.")

            clock.return_value = midnight
            expired = await client.get("/api/home-snapshot")
            self.assertEqual(expired.status_code, 200)
            scopes = expired.json()["scopes"]
            self.assertIsNone(scopes["work"]["inspiration"])
            self.assertIsNone(scopes["personal"]["inspiration"])
            self.assertIsNone(scopes["personal"]["todayLine"])
            personal = await client.get("/api/home-snapshot", params={"scope": "personal"})
            self.assertEqual(personal.status_code, 200)
            self.assertIsNone(personal.json()["inspiration"])
            self.assertIsNone(personal.json()["todayLine"])
            self.posts.assert_called_once()
            self.assertEqual(self.output.read_bytes(), cache)
            self.assertEqual(self.attempts.read_bytes(), attempts)

            self.modality, self.title_suffix = "watch", "new perspective"
            with patch.object(work_away, "work_away", return_value={"state": "away"}):
                refreshed = await home_proactive.generate_home_proactive(now_dt=midnight)
            self.assertEqual(refreshed.get("scopes"), ["personal"], refreshed)
            mixed = await client.get("/api/home-snapshot")
            self.assertEqual(mixed.status_code, 200)
            scopes = mixed.json()["scopes"]
            self.assertIsNone(scopes["work"]["inspiration"])
            self.assertEqual(scopes["personal"]["inspiration"]["generatedAt"], midnight.isoformat())
            self.assertEqual(scopes["personal"]["todayLine"]["text"], "Small steps count.")
            self.assertEqual(self.posts.call_count, 2)
            await home_snapshot.store._refresh_task

    async def test_missing_or_corrupt_home_snapshot_get_uses_no_model(self):
        home_snapshot.store.reset_memory()
        self.addCleanup(home_snapshot.store.reset_memory)
        self.enterContext(patch.object(home_snapshot.store, "_path_override", self.snapshot))
        self.enterContext(patch.object(home_snapshot.store, "_dismissed_path_override", self.root / "dismissed.json"))
        refresh = self.enterContext(patch.object(home_snapshot.store, "_run_refresh", new_callable=AsyncMock))
        async with support.api_client() as client:
            for snapshot_bytes in (None, b"\xffnot-json"):
                with self.subTest(snapshot_bytes=snapshot_bytes):
                    if snapshot_bytes is not None:
                        self.snapshot.write_bytes(snapshot_bytes)
                    response = await client.get("/api/home-snapshot", params={"scope": "personal"})
                    self.assertEqual(response.status_code, 200)
                    payload = response.json()
                    self.assertTrue(payload["stale"])
                    self.assertIsNone(payload["inspiration"])
                    self.assertIsNone(payload["todayLine"])
                    await home_snapshot.store._refresh_task
        self.assertEqual(refresh.await_count, 2)
        self.posts.assert_not_called()
