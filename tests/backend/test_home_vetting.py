"""Offline unit tests for grounded Vertex AI home vetting (Work + Personal)."""
from __future__ import annotations

import datetime as dt
import io
import json
import stat
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from tests.backend import support

import config
import home_snapshot
import home_vetting
from scripts import vet_home_snapshot as vet_cli


FIXED_NOW = dt.datetime(2026, 12, 15, 10, 0, 0, tzinfo=dt.timezone(dt.timedelta(hours=1)))


def _sample_snapshot() -> dict:
    return {
        "version": home_snapshot.SNAPSHOT_VERSION,
        "generatedAt": FIXED_NOW.isoformat(timespec="seconds"),
        "generatedAtEpoch": FIXED_NOW.timestamp(),
        "date": FIXED_NOW.date().isoformat(),
        "dateLabel": "Tuesday, Dec 15",
        "stale": False,
        "refreshing": False,
        "sources": {},
        "scopes": {
            "work": {
                "followups": [
                    {
                        "id": "fu-1",
                        "person": "Selma",
                        "summary": "Check ABC-4567 status",
                        "source": "Slack",
                        "timing": "3d",
                        "nudged": False,
                    },
                    {
                        "id": "fu-daily-stale",
                        "person": "Nolan",
                        "summary": "Routine sprint update on test runner",
                        "source": "Daily",
                        "timing": "5d",
                        "nudged": False,
                    },
                ],
                "commitments": [
                    {
                        "id": "rem:future-1",
                        "title": "Share ABC Q1 plan with Morgan",
                        "source": "Reminder",
                        "timeline": "Due 18 Dec",
                        "timelineKind": "soon",
                    },
                    {
                        "id": "hex-you:handled-1",
                        "title": "Send handover doc to Felix",
                        "source": "Huddle",
                        "timeline": "Due 14 Dec",
                        "timelineKind": "overdue",
                    },
                ],
                "slackActions": [
                    {
                        "id": "slack-dm:D1:100.0",
                        "source": "Slack",
                        "title": "Morgan: Confirm staging outage timeline",
                        "age": "2h",
                        "kind": "reply",
                        "url": "https://example.slack.com/archives/D1/p1000",
                    },
                ],
                "oneOnOnes": [],
                "done": [],
                "counts": {},
            },
            "personal": {
                "overdue": [
                    {
                        "id": "due:past-event",
                        "source": "Due",
                        "title": "Leo school concert",
                        "age": "Overdue · 10 Dec",
                        "kind": "due",
                        "overdue": True,
                    },
                ],
                "needsMe": [
                    {
                        "id": "due:pill-today",
                        "source": "Due",
                        "title": "Take evening pill",
                        "age": "19:00",
                        "kind": "due",
                        "overdue": False,
                    },
                ],
                "todo": [
                    {
                        "id": "due:past-event",
                        "source": "Due",
                        "title": "Leo school concert",
                        "age": "Overdue · 10 Dec",
                        "kind": "due",
                        "overdue": True,
                    },
                    {
                        "id": "due:pill-today",
                        "source": "Due",
                        "title": "Take evening pill",
                        "age": "19:00",
                        "kind": "due",
                        "overdue": False,
                    },
                ],
                "counts": {},
            },
        },
    }


def _vertex_ok_response(verdicts: list[dict], *, include_thought: bool = True, fenced: bool = False) -> httpx.Response:
    parts = []
    if include_thought:
        parts.append({"thought": True, "text": "Internal reasoning that must be ignored"})
    raw_json = json.dumps({"verdicts": verdicts})
    text = f"```json\n{raw_json}\n```" if fenced else raw_json
    parts.append({"text": text})
    return httpx.Response(
        200,
        json={"candidates": [{"content": {"parts": parts}}]},
        request=httpx.Request("POST", "https://aiplatform.googleapis.com/v1/mock"),
    )


class HomeVettingTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.vetting_file = self.root / "state" / "home-vetting.json"
        self.snapshot_file = self.root / "state" / "home-snapshot.json"
        self.brief_file = self.root / "daily-brief" / "entries.jsonl"
        self.slack_cache_file = self.root / "state" / "slack-sweep-cache.json"
        self.ledger_file = self.root / "slack-sweep" / "ledger.md"
        self.hex_meetings_dir = self.root / "hex" / "meetings"
        self.hex_reports_dir = self.root / "hex" / "action-reports"
        self.episodic_dir = self.root / "aside" / "memory" / "episodic"
        self.sessions_dir = self.root / "aside" / "sessions"
        self.personal_cache_file = self.root / "state" / "personal-cache.json"
        self.personal_calendar_db = self.root / "calendar" / "Calendar.sqlitedb"
        self.personal_projects_dir = self.root / "icloud" / "Projects"
        self.state_db_file = self.root / "aside" / "state.db"

        self.enterContext(patch.object(config, "HOME_VETTING_FILE", self.vetting_file))
        self.enterContext(patch.object(config, "VET_PROJECT", "test-vertex-project"))
        self.enterContext(patch.object(config, "HOME_SNAPSHOT_FILE", self.snapshot_file))
        self.enterContext(patch.object(config, "BASAL_BRIEF_FILE", self.brief_file))
        self.enterContext(patch.object(config, "SLACK_SWEEP_CACHE_FILE", self.slack_cache_file))
        self.enterContext(patch.object(config, "SLACK_SWEEP_LEDGER_FILE", self.ledger_file))
        self.enterContext(patch.object(config, "HEX_MEETINGS_DIR", self.hex_meetings_dir))
        self.enterContext(patch.object(config, "HEX_ACTION_REPORTS_DIR", self.hex_reports_dir))
        self.enterContext(patch.object(config, "ASIDE_USER_DIR", self.root / "aside"))
        self.enterContext(patch.object(config, "SESSIONS_DIR", self.sessions_dir))
        self.enterContext(patch.object(config, "PERSONAL_CACHE_PATH", self.personal_cache_file))
        self.enterContext(patch.object(config, "PERSONAL_CALENDAR_DB", self.personal_calendar_db))
        self.enterContext(patch.object(config, "PERSONAL_PROJECTS_DIR", self.personal_projects_dir))
        self.enterContext(patch.object(config, "ASIDE_STATE_DB", self.state_db_file))
        self.enterContext(patch.object(config, "VET_ENABLED", True))
        self.enterContext(patch.object(home_vetting, "_local_now", return_value=FIXED_NOW))

    # ------------------------------------------------------------------
    # Evidence gathering & secret redaction
    # ------------------------------------------------------------------
    def test_gather_evidence_collects_all_seven_sources_and_redacts_secrets(self):
        self.brief_file.parent.mkdir(parents=True, exist_ok=True)
        self.brief_file.write_text(
            "\n".join([
                json.dumps({
                    "ts": "2026-12-14T16:00:00+01:00",
                    "done": "Sent handover doc to Felix with token=xoxc-1234567890-secret",
                    "know": "Felix confirmed receipt",
                    "people": ["Felix"],
                }),
                json.dumps({
                    "ts": "2026-11-01T10:00:00+01:00",
                    "done": "Old brief entry outside 14d window",
                }),
            ]) + "\n",
            encoding="utf-8",
        )

        self.slack_cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.slack_cache_file.write_text(
            json.dumps({
                "recentActivity": {
                    "sentMessages": [
                        {
                            "channel": "#team-internal",
                            "ts": "1765700000.000100",
                            "date": "2026-12-14",
                            "text": "Aligned with Felix using Bearer supersecrettoken123456",
                            "permalink": "https://example.slack.com/archives/C1/p1",
                        },
                        {
                            "channel": "#old",
                            "ts": "1700000000.000100",
                            "date": "2026-11-10",
                            "text": "Stale sent message",
                        },
                    ],
                    "recentChannelMessages": [
                        {
                            "channel": "#team-internal",
                            "author": "Nolan",
                            "date": "2026-12-15",
                            "text": "All ABC staging tests are green",
                        },
                    ],
                },
            }),
            encoding="utf-8",
        )

        self.ledger_file.parent.mkdir(parents=True, exist_ok=True)
        self.ledger_file.write_text(
            "# Ledger\npassword=my_super_secret\n- Selma: ABC-4567 moved to Done.\n",
            encoding="utf-8",
        )

        self.hex_meetings_dir.mkdir(parents=True, exist_ok=True)
        (self.hex_meetings_dir / "2026-12-14 0900 Daily.md").write_text(
            "# Daily\n\n## Summary\n\nConfirmed ABC handover is complete.\n\n### Next Steps\n- Ship Q1 plan.\n",
            encoding="utf-8",
        )

        self.hex_reports_dir.mkdir(parents=True, exist_ok=True)
        (self.hex_reports_dir / "2026-12-12 1100 1on1-Felix.md").write_text(
            "# 1on1 Felix\n\n## Update\n- A1 DONE: handover doc delivered.\n",
            encoding="utf-8",
        )

        self.episodic_dir.mkdir(parents=True, exist_ok=True)
        (self.episodic_dir / "2026-12-14.md").write_text(
            "## 2026-12-14 18:00 | Completed personal rug return\nDropped package at DHL.\nConfirmed refund receipt.\nExtra third line ignored.\n",
            encoding="utf-8",
        )

        session_dir = self.sessions_dir / "2026-12-14_SES001"
        session_dir.mkdir(parents=True, exist_ok=True)
        (session_dir / "messages.jsonl").write_text(
            json.dumps({"role": "user", "content": "Help me draft the handover doc for Felix"}) + "\n",
            encoding="utf-8",
        )

        completed_reminders_json = json.dumps([
            {
                "title": "Pay Insure24 invoice",
                "listName": "Personal",
                "isCompleted": True,
                "completionDate": "2026-12-14T11:00:00+01:00",
            },
            {
                "title": "Very old completed reminder",
                "listName": "Personal",
                "isCompleted": True,
                "completionDate": "2026-11-01T11:00:00+01:00",
            },
        ])
        mock_proc = subprocess.CompletedProcess(
            ["/opt/homebrew/bin/remindctl", "show", "completed", "--json"],
            0,
            stdout=completed_reminders_json,
            stderr="",
        )

        with patch("home_vetting.subprocess.run", return_value=mock_proc):
            evidence = home_vetting.gather_vetting_evidence(
                FIXED_NOW,
                remindctl_bin="/opt/homebrew/bin/remindctl",
            )

        self.assertEqual(len(evidence["basalBrief"]), 1)
        self.assertEqual(len(evidence["slackSentMessages"]), 1)
        self.assertEqual(len(evidence["slackChannelMessages"]), 1)
        self.assertIn("ABC-4567 moved to Done", evidence["slackLedger"])
        self.assertEqual(len(evidence["hexMeetings"]), 1)
        self.assertEqual(len(evidence["hexActionReports"]), 1)
        self.assertEqual(len(evidence["completedReminders"]), 1)
        self.assertEqual(evidence["completedReminders"][0]["title"], "Pay Insure24 invoice")
        self.assertEqual(len(evidence["episodicMemory"]), 1)
        self.assertIn("Completed personal rug return", evidence["episodicMemory"][0]["heading"])
        self.assertEqual(len(evidence["asideSessions"]), 1)
        self.assertIn("handover doc for Felix", evidence["asideSessions"][0]["title"])

        serialized = json.dumps(evidence)
        self.assertNotIn("xoxc-1234567890-secret", serialized)
        self.assertNotIn("supersecrettoken123456", serialized)
        self.assertNotIn("my_super_secret", serialized)
        self.assertIn("[REDACTED]", serialized)
        self.assertLessEqual(len(serialized), home_vetting.DEFAULT_MAX_EVIDENCE_CHARS)

    # ------------------------------------------------------------------
    # Hash-gating: unchanged skips Vertex call; changed triggers call
    # ------------------------------------------------------------------
    async def test_hash_gate_skips_vertex_when_unchanged_and_calls_when_changed(self):
        snap = _sample_snapshot()
        candidates = home_vetting.extract_candidates(snap)
        verdicts = [
            {
                "id": c["id"],
                "decision": "handled" if c["id"] == "hex-you:handled-1" else "keep",
                "confidence": "high",
                "reason": "Confirmed in daily-brief" if c["id"] == "hex-you:handled-1" else "Still open",
                "evidence": "daily-brief 2026-12-14" if c["id"] == "hex-you:handled-1" else "none",
            }
            for c in candidates
        ]

        post_mock = MagicMock(return_value=_vertex_ok_response(verdicts, include_thought=True, fenced=True))
        token_proc = subprocess.CompletedProcess(["vertex-token"], 0, stdout="ya29.fake-test-token\n", stderr="")

        with (
            patch("home_vetting.subprocess.run", return_value=token_proc),
            patch("home_vetting.httpx.post", post_mock),
        ):
            # 1st run: cache miss -> calls Vertex AI once and writes 0o600 file
            first = await home_vetting.vet_home_snapshot(
                now_dt=FIXED_NOW,
                snapshot=snap,
                vetting_path=self.vetting_file,
                include_completed_reminders=False,
            )
            self.assertTrue(first["ok"])
            self.assertFalse(first["skipped"])
            self.assertEqual(post_mock.call_count, 1)
            self.assertTrue(self.vetting_file.is_file())
            self.assertEqual(stat.S_IMODE(self.vetting_file.stat().st_mode), 0o600)
            # Token must never be written to home-vetting.json
            self.assertNotIn("ya29.fake-test-token", self.vetting_file.read_text(encoding="utf-8"))

            # Verify gemini-4-neon defaults, thinkingLevel=low, maxOutputTokens=16384, responseSchema, and timeout>=90
            self.assertEqual(config.VET_MODEL, "gemini-4-neon")
            self.assertEqual(config.VET_FALLBACK_MODEL, "gemini-4-hydrogen")
            self.assertGreaterEqual(config.VET_TIMEOUT_SEC, 90.0)
            self.assertIn("/models/gemini-4-neon:generateContent", post_mock.call_args.args[0])
            self.assertGreaterEqual(post_mock.call_args.kwargs["timeout"], 90.0)

            sent_body = post_mock.call_args.kwargs["json"]
            gen_cfg = sent_body["generationConfig"]
            self.assertEqual(gen_cfg["thinkingConfig"], {"thinkingLevel": "low"})
            self.assertEqual(gen_cfg["maxOutputTokens"], 16384)
            self.assertEqual(gen_cfg["responseMimeType"], "application/json")
            schema = gen_cfg["responseSchema"]
            self.assertEqual(schema["type"], "OBJECT")
            self.assertIn("verdicts", schema["required"])
            item_props = schema["properties"]["verdicts"]["items"]["properties"]
            self.assertEqual(item_props["decision"]["enum"], ["keep", "handled", "stale"])
            self.assertEqual(item_props["confidence"]["enum"], ["high", "medium", "low"])
            self.assertIn("TEMPORAL NUANCE RULE", sent_body["systemInstruction"]["parts"][0]["text"])

            # 2nd run with identical snapshot & evidence within TTL -> 0 Vertex calls!
            second = await home_vetting.vet_home_snapshot(
                now_dt=FIXED_NOW + dt.timedelta(minutes=15),
                snapshot=snap,
                vetting_path=self.vetting_file,
                include_completed_reminders=False,
            )
            self.assertTrue(second["ok"])
            self.assertTrue(second["skipped"])
            self.assertEqual(second["reason"], "unchanged")
            self.assertEqual(post_mock.call_count, 1)

            refreshed_at = FIXED_NOW + dt.timedelta(minutes=16)
            home_vetting.write_vetting_atomic(self.vetting_file, {
                **first, "vettedAtEpoch": (refreshed_at + dt.timedelta(minutes=1)).timestamp(),
            })
            refreshed = await home_vetting.vet_home_snapshot(
                now_dt=refreshed_at,
                snapshot=snap,
                vetting_path=self.vetting_file,
                include_completed_reminders=False,
            )
            self.assertTrue(refreshed["ok"])
            self.assertFalse(refreshed["skipped"])
            self.assertEqual(refreshed["vettedAtEpoch"], refreshed_at.timestamp())
            self.assertEqual(post_mock.call_count, 2)

            self.brief_file.parent.mkdir(parents=True, exist_ok=True)
            self.brief_file.write_text(
                json.dumps({"ts": "2026-12-15T09:55:00+01:00", "done": "Replied to Morgan on staging outage"}) + "\n",
                encoding="utf-8",
            )
            third = await home_vetting.vet_home_snapshot(
                now_dt=FIXED_NOW + dt.timedelta(minutes=20),
                snapshot=snap,
                vetting_path=self.vetting_file,
                include_completed_reminders=False,
            )
            self.assertTrue(third["ok"])
            self.assertFalse(third["skipped"])
            self.assertEqual(post_mock.call_count, 3)

    # ------------------------------------------------------------------
    # Fallback model retry & preservation of existing vetting on failure
    # ------------------------------------------------------------------
    async def test_vertex_fallback_model_on_primary_500_and_preserves_cache_on_total_failure(self):
        snap = _sample_snapshot()
        candidates = home_vetting.extract_candidates(snap)
        verdicts = [
            {
                "id": c["id"],
                "decision": "keep",
                "confidence": "high",
                "reason": "Open",
                "evidence": "none",
            }
            for c in candidates
        ]

        responses = [
            httpx.Response(500, text="internal error", request=httpx.Request("POST", "https://aiplatform.googleapis.com/v1/primary")),
            _vertex_ok_response(verdicts, include_thought=True),
        ]
        post_mock = MagicMock(side_effect=responses)
        token_proc = subprocess.CompletedProcess(["vertex-token"], 0, stdout="ya29.fake-token\n", stderr="")

        with (
            patch("home_vetting.subprocess.run", return_value=token_proc),
            patch("home_vetting.httpx.post", post_mock),
        ):
            res = await home_vetting.vet_home_snapshot(
                now_dt=FIXED_NOW,
                snapshot=snap,
                vetting_path=self.vetting_file,
                include_completed_reminders=False,
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["model"], "gemini-4-hydrogen")
        self.assertEqual(post_mock.call_count, 2)
        self.assertIn("/models/gemini-4-hydrogen:generateContent", post_mock.call_args_list[1].args[0])
        # Fallback gemini-4-hydrogen also uses thinkingLevel=low and maxOutputTokens=16384
        fallback_body = post_mock.call_args_list[1].kwargs["json"]
        self.assertEqual(fallback_body["generationConfig"]["thinkingConfig"], {"thinkingLevel": "low"})
        self.assertEqual(fallback_body["generationConfig"]["maxOutputTokens"], 16384)
        # gemini-2.5-* models continue to use thinkingBudget=1024
        self.assertEqual(
            home_vetting._generation_config("gemini-2.5-flash")["thinkingConfig"],
            {"thinkingBudget": 1024},
        )

        # Now simulate total failure (both models fail) -> existing home-vetting.json MUST stay intact!
        before_bytes = self.vetting_file.read_text(encoding="utf-8")
        fail_500 = httpx.Response(503, text="unavailable", request=httpx.Request("POST", "https://aiplatform.googleapis.com/v1/fail"))
        with (
            patch("home_vetting.subprocess.run", return_value=token_proc),
            patch("home_vetting.httpx.post", return_value=fail_500),
        ):
            failed = await home_vetting.vet_home_snapshot(
                now_dt=FIXED_NOW + dt.timedelta(hours=1),
                snapshot=snap,
                vetting_path=self.vetting_file,
                include_completed_reminders=False,
                force=True,
            )

        self.assertFalse(failed["ok"])
        self.assertTrue(failed["preservedExisting"])
        self.assertEqual(self.vetting_file.read_text(encoding="utf-8"), before_bytes)

    # ------------------------------------------------------------------
    # Conservative suppression rules (Work + Personal + reminder safety)
    # ------------------------------------------------------------------
    def test_should_suppress_item_conservative_guards(self):
        # 1. Work followup: high-confidence handled -> suppress
        fu = {"id": "fu-1", "person": "Selma", "summary": "Check ABC-4567", "source": "Slack", "timing": "3d"}
        fp_fu = home_vetting.item_fingerprint("work", "followups", fu)
        self.assertTrue(home_vetting.should_suppress_item(
            "work", "followups", fu,
            {"fingerprint": fp_fu, "decision": "handled", "confidence": "high", "evidence": "daily-brief 2026-12-14"},
        ))
        # Low confidence -> keep
        self.assertFalse(home_vetting.should_suppress_item(
            "work", "followups", fu,
            {"fingerprint": fp_fu, "decision": "handled", "confidence": "low", "evidence": "daily-brief 2026-12-14"},
        ))
        # Medium confidence WITHOUT concrete evidence -> keep
        self.assertFalse(home_vetting.should_suppress_item(
            "work", "followups", fu,
            {"fingerprint": fp_fu, "decision": "stale", "confidence": "medium", "evidence": "none"},
        ))
        # Medium confidence WITH concrete evidence -> suppress
        self.assertTrue(home_vetting.should_suppress_item(
            "work", "followups", fu,
            {"fingerprint": fp_fu, "decision": "stale", "confidence": "medium", "evidence": "Daily 2026-12-10"},
        ))
        # Fingerprint mismatch (item edited/updated) -> keep!
        self.assertFalse(home_vetting.should_suppress_item(
            "work", "followups", fu,
            {"fingerprint": "0000000000000000", "decision": "handled", "confidence": "high", "evidence": "daily-brief"},
        ))

        # 2. Future/today Work reminder (rem:) safety guard:
        #    MUST NOT be suppressed by "stale" or medium confidence or missing evidence
        rem_future = {
            "id": "rem:future-1",
            "title": "Share ABC Q1 plan",
            "source": "Reminder",
            "timeline": "Due 18 Dec",
            "timelineKind": "soon",
        }
        fp_rem = home_vetting.item_fingerprint("work", "commitments", rem_future)
        self.assertFalse(home_vetting.should_suppress_item(
            "work", "commitments", rem_future,
            {"fingerprint": fp_rem, "decision": "stale", "confidence": "high", "evidence": "Daily 2026-12-12"},
        ))
        self.assertFalse(home_vetting.should_suppress_item(
            "work", "commitments", rem_future,
            {"fingerprint": fp_rem, "decision": "handled", "confidence": "medium", "evidence": "daily-brief 2026-12-14"},
        ))
        self.assertFalse(home_vetting.should_suppress_item(
            "work", "commitments", rem_future,
            {"fingerprint": fp_rem, "decision": "handled", "confidence": "high", "evidence": "none"},
        ))
        # High-confidence "handled" WITH concrete evidence -> suppress
        self.assertTrue(home_vetting.should_suppress_item(
            "work", "commitments", rem_future,
            {"fingerprint": fp_rem, "decision": "handled", "confidence": "high", "evidence": "sent Slack DM 2026-12-15"},
        ))

        # 3. Today Personal reminder (due: not overdue) safety guard:
        due_today = {
            "id": "due:pill-today",
            "source": "Due",
            "title": "Take evening pill",
            "age": "19:00",
            "overdue": False,
        }
        fp_due_today = home_vetting.item_fingerprint("personal", "todo", due_today)
        self.assertFalse(home_vetting.should_suppress_item(
            "personal", "todo", due_today,
            {"fingerprint": fp_due_today, "decision": "stale", "confidence": "high", "evidence": "episodic 2026-12-14"},
        ))
        self.assertTrue(home_vetting.should_suppress_item(
            "personal", "todo", due_today,
            {"fingerprint": fp_due_today, "decision": "handled", "confidence": "high", "evidence": "completed reminder 2026-12-15"},
        ))

        # 4. Overdue past-event Personal reminder (due: overdue=True) CAN be suppressed by high-confidence "stale"
        due_overdue = {
            "id": "due:past-event",
            "source": "Due",
            "title": "Leo school concert",
            "age": "Overdue · 10 Dec",
            "overdue": True,
        }
        fp_due_over = home_vetting.item_fingerprint("personal", "overdue", due_overdue)
        self.assertTrue(home_vetting.should_suppress_item(
            "personal", "overdue", due_overdue,
            {"fingerprint": fp_due_over, "decision": "stale", "confidence": "high", "evidence": "event date 10 Dec passed"},
        ))

    # ------------------------------------------------------------------
    # Fingerprint stability across relative ages + prompt v3 Slack rule
    # ------------------------------------------------------------------
    def test_item_fingerprint_ignores_volatile_relative_ages_but_keeps_fixed_due_labels(self):
        # 1. Slack action with url: relative age changes ("17m" -> "18m" -> "2h" -> "just now" -> "5 mins ago") -> IDENTICAL
        slack_with_url_base = {
            "id": "slack-dm:D1:100.0",
            "source": "Slack",
            "title": "Nolan: Good morning! Will do today",
            "url": "https://example.slack.com/archives/D1/p1000",
            "ts": 1765788180.0,
        }
        fps_url = {
            home_vetting.item_fingerprint("work", "slackActions", {**slack_with_url_base, "age": age})
            for age in ("17m", "18m", "2h", "1d", "just now", "now", "5 mins ago", "2 hrs ago")
        }
        self.assertEqual(len(fps_url), 1)

        # 2. Slack action without url (falls back to integer epoch ts): relative age changes -> IDENTICAL
        slack_no_url_base = {
            "id": "slack-dm:D2:200.0",
            "source": "Slack",
            "title": "Mira: Got it, thanks",
            "url": None,
            "ts": 1765788180.4,
        }
        fp_ts_17m = home_vetting.item_fingerprint("work", "slackActions", {**slack_no_url_base, "age": "17m"})
        fp_ts_18m = home_vetting.item_fingerprint("work", "slackActions", {**slack_no_url_base, "age": "18m"})
        fp_ts_2h = home_vetting.item_fingerprint("work", "slackActions", {**slack_no_url_base, "age": "2h"})
        self.assertEqual(fp_ts_17m, fp_ts_18m)
        self.assertEqual(fp_ts_17m, fp_ts_2h)
        # Different Slack message ts (different message with same text) produces a different fingerprint
        fp_ts_other = home_vetting.item_fingerprint(
            "work", "slackActions", {**slack_no_url_base, "ts": 1765799999.0, "age": "17m"},
        )
        self.assertNotEqual(fp_ts_17m, fp_ts_other)

        # 3. Followup with relative timing ("3d" -> "4d") -> IDENTICAL
        fu_base = {"id": "fu-1", "person": "Selma", "summary": "Check ABC-4567", "source": "Slack"}
        self.assertEqual(
            home_vetting.item_fingerprint("work", "followups", {**fu_base, "timing": "3d"}),
            home_vetting.item_fingerprint("work", "followups", {**fu_base, "timing": "4d"}),
        )

        # 4. Fixed reminder time ("18:00" -> "19:00") MUST change fingerprint
        pill_base = {"id": "due:pill", "source": "Due", "title": "Take evening pill"}
        self.assertNotEqual(
            home_vetting.item_fingerprint("personal", "todo", {**pill_base, "age": "18:00"}),
            home_vetting.item_fingerprint("personal", "todo", {**pill_base, "age": "19:00"}),
        )

        # 5. Fixed due date ("Due 16 Dec" -> "Due 17 Dec") and fixed labels MUST change fingerprint
        rem_base = {"id": "rem:q1", "source": "Reminder", "title": "Share ABC Q1 plan"}
        self.assertNotEqual(
            home_vetting.item_fingerprint("work", "commitments", {**rem_base, "timeline": "Due 16 Dec"}),
            home_vetting.item_fingerprint("work", "commitments", {**rem_base, "timeline": "Due 17 Dec"}),
        )
        self.assertNotEqual(
            home_vetting.item_fingerprint("work", "commitments", {**rem_base, "timeline": "Jan 2027"}),
            home_vetting.item_fingerprint("work", "commitments", {**rem_base, "timeline": "Feb 2027"}),
        )
        self.assertNotEqual(
            home_vetting.item_fingerprint("work", "followups", {**fu_base, "timing": "Waiting"}),
            home_vetting.item_fingerprint("work", "followups", {**fu_base, "timing": "Re-check Mon 14 Dec"}),
        )

    def test_system_prompt_includes_slack_acknowledgement_rule_and_version_bumped(self):
        self.assertGreaterEqual(home_vetting.VETTING_PROMPT_VERSION, 3)
        self.assertIn("slackActions", home_vetting._SYSTEM_PROMPT)
        self.assertIn("pure short acknowledgements or confirmations", home_vetting._SYSTEM_PROMPT)
        self.assertIn("Good morning! Will do today", home_vetting._SYSTEM_PROMPT)
        self.assertIn("Got it, thanks", home_vetting._SYSTEM_PROMPT)

    # ------------------------------------------------------------------
    # Standalone CLI `scripts/vet_home_snapshot.py`
    # ------------------------------------------------------------------
    def test_vet_cli_runs_vetting_and_refreshes_snapshot(self):
        vet_mock = AsyncMock(return_value={
            "ok": True,
            "skipped": False,
            "model": "gemini-3.8-flash",
            "items": {"fu-1": {"decision": "handled"}},
        })
        save_mock = AsyncMock(return_value={"ok": True})
        proactive_mock = MagicMock(return_value=True)
        out = io.StringIO()
        with (
            patch.object(home_vetting, "vet_home_snapshot", vet_mock),
            patch.object(home_snapshot, "collect_and_save", save_mock),
            patch.object(vet_cli.home_proactive, "run_offline_pass", proactive_mock),
            redirect_stdout(out),
        ):
            rc = vet_cli.main([
                "--output", str(self.vetting_file),
                "--snapshot-output", str(self.snapshot_file),
                "--force",
            ])

        self.assertEqual(rc, 0)
        vet_mock.assert_awaited_once()
        save_mock.assert_awaited_once_with(self.snapshot_file)
        proactive_mock.assert_called_once_with(
            output=config.HOME_PROACTIVE_FILE, snapshot_path=self.snapshot_file,
            force=True, dry_run=False, model=None,
        )
        self.assertIn("vetted 1 items", out.getvalue())

    def test_vet_cli_exits_nonzero_on_error_without_refreshing_snapshot(self):
        vet_mock = AsyncMock(return_value={"ok": False, "error": "Vertex AI HTTP 503"})
        save_mock = AsyncMock()
        err = io.StringIO()
        with (
            patch.object(home_vetting, "vet_home_snapshot", vet_mock),
            patch.object(home_snapshot, "collect_and_save", save_mock),
            redirect_stderr(err),
        ):
            rc = vet_cli.main(["--output", str(self.vetting_file), "--snapshot-output", str(self.snapshot_file)])

        self.assertNotEqual(rc, 0)
        save_mock.assert_not_called()
        self.assertIn("Vertex AI HTTP 503", err.getvalue())

    # ------------------------------------------------------------------
    # Dismissed items excluded BEFORE vetting (0 wasted Vertex tokens)
    # ------------------------------------------------------------------
    async def test_vet_home_snapshot_skips_dismissed_items_by_id_and_fingerprint(self):
        snap = _sample_snapshot()
        dismissed_file = self.root / "state" / "home-dismissed.json"
        dismissed_file.parent.mkdir(parents=True, exist_ok=True)
        # Dismiss fu-1 by exact id, and slack-dm:D1:100.0 by fingerprint under an old id key
        slack_item = snap["scopes"]["work"]["slackActions"][0]
        slack_fp = home_vetting.item_fingerprint("work", "slackActions", slack_item)
        dismissed_file.write_text(json.dumps({
            "version": 1,
            "items": {
                "fu-1": {"dismissedAt": "2026-12-15T09:00:00+01:00"},
                "legacy-slack-key": {
                    "dismissedAt": "2026-12-15T09:01:00+01:00",
                    "fingerprint": slack_fp,
                },
            },
        }), encoding="utf-8")

        remaining_ids = ["fu-daily-stale", "rem:future-1", "hex-you:handled-1", "due:past-event", "due:pill-today"]
        verdicts = [
            {"id": cid, "decision": "keep", "confidence": "high", "reason": "Open", "evidence": "none"}
            for cid in remaining_ids
        ]
        post_mock = MagicMock(return_value=_vertex_ok_response(verdicts))
        token_proc = subprocess.CompletedProcess(["vertex-token"], 0, stdout="ya29.fake-tok\n", stderr="")

        with (
            patch.object(config, "HOME_DISMISSED_FILE", dismissed_file),
            patch("home_vetting.subprocess.run", return_value=token_proc),
            patch("home_vetting.httpx.post", post_mock),
        ):
            res = await home_vetting.vet_home_snapshot(
                now_dt=FIXED_NOW,
                snapshot=snap,
                vetting_path=self.vetting_file,
                include_completed_reminders=False,
            )

        self.assertTrue(res["ok"])
        self.assertEqual(post_mock.call_count, 1)
        sent_user_text = post_mock.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        self.assertNotIn('"fu-1"', sent_user_text)
        self.assertNotIn('"slack-dm:D1:100.0"', sent_user_text)
        self.assertIn('"rem:future-1"', sent_user_text)

        # If ALL candidates are dismissed -> 0 Vertex calls!
        all_dismissed = {
            c["id"]: {"dismissedAt": "2026-12-15T09:05:00+01:00", "fingerprint": c["fingerprint"]}
            for c in home_vetting.extract_candidates(snap)
        }
        dismissed_file.write_text(json.dumps({"version": 1, "items": all_dismissed}), encoding="utf-8")
        post_mock.reset_mock()
        with (
            patch.object(config, "HOME_DISMISSED_FILE", dismissed_file),
            patch("home_vetting.subprocess.run", return_value=token_proc),
            patch("home_vetting.httpx.post", post_mock),
        ):
            empty_res = await home_vetting.vet_home_snapshot(
                now_dt=FIXED_NOW + dt.timedelta(minutes=5),
                snapshot=snap,
                vetting_path=self.vetting_file,
                include_completed_reminders=False,
                force=True,
            )
        self.assertTrue(empty_res["ok"])
        self.assertTrue(empty_res["skipped"])
        self.assertEqual(empty_res["reason"], "no_candidates")
        self.assertEqual(post_mock.call_count, 0)

    # ------------------------------------------------------------------
    # Full Hex meeting summaries (past metadata headers, up to 1200 chars, no Transcript)
    # ------------------------------------------------------------------
    def test_hex_meeting_excerpt_extracts_substantive_summary_past_headers_and_skips_transcript(self):
        md = (
            "---\n"
            "meeting_id: huddle-123\n"
            "date: 2026-12-11\n"
            "---\n"
            "# Slack huddle call — 11:02 AM\n\n"
            "- **Date:** Friday, December 11, 2026, 11:02 AM\n"
            "- **Duration:** 30:42\n"
            "- **App:** Slack huddle\n\n"
            "## Summary\n\n"
            "Mira Moss said she is gaining confidence and reviewing PRs faster. "
            "You agreed to plan TRA backlog work one week at a time and demonstrated how to use Orca.\n\n"
            "### Settling In and Review Feedback\n\n"
            "- Mira said the work is starting to feel more natural and testing tickets together helped.\n"
            "- Review overview was useful while learning and onboarding onto the ABC workflows.\n\n"
            "### Notion Board and Project Updates\n\n"
            "- Mira just finished the ABC-4873 KT call with Felix and they planned two follow-up architecture sessions.\n"
            "- Felix closed ABC-4873 after confirming the setup guide works cleanly.\n\n"
            "### Decisions Made\n\n"
            "- No further KT follow-up needed for ABC-4873.\n\n"
            "## Transcript\n\n"
            "- **You** [00:01]: SECRET_TRANSCRIPT_MARKER_MUST_NOT_APPEAR\n"
        )
        title, excerpt = home_vetting._extract_meeting_excerpt(md)
        self.assertEqual(title, "Slack huddle call — 11:02 AM")
        self.assertGreater(len(excerpt), 350)
        self.assertLessEqual(len(excerpt), home_vetting.HEX_MEETING_EXCERPT_CHARS)
        self.assertIn("finished the ABC-4873 KT call with Felix", excerpt)
        self.assertIn("No further KT follow-up needed for ABC-4873", excerpt)
        self.assertNotIn("SECRET_TRANSCRIPT_MARKER_MUST_NOT_APPEAR", excerpt)
        self.assertNotIn("Duration: 30:42", excerpt)

        # Fallback when meeting markdown has no explicit ## Summary heading
        plain_md = (
            "---\ntitle: Quick Sync\n---\n"
            "# Quick Sync\n"
            "- **Date:** 2026-12-14\n"
            "- **App:** Slack huddle\n\n"
            "Confirmed with Nolan that staging alert noise is fixed and no follow-up needed.\n"
        )
        p_title, p_excerpt = home_vetting._extract_meeting_excerpt(plain_md)
        self.assertEqual(p_title, "Quick Sync")
        self.assertIn("staging alert noise is fixed", p_excerpt)
        self.assertNotIn("App: Slack huddle", p_excerpt)

    # ------------------------------------------------------------------
    # Read-only SQLite state.db Aside chat outcomes + Jira statuses + Prompt v4
    # ------------------------------------------------------------------
    def test_gather_evidence_reads_sqlite_aside_chat_outcomes_and_jira_statuses(self):
        import sqlite3

        state_db = self.root / "aside" / "state.db"
        state_db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(state_db)
        conn.executescript(
            """
            CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT NOT NULL);
            CREATE TABLE session_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                user_message TEXT NOT NULL,
                final_assistant_message TEXT,
                finished_at INTEGER
            );
            """
        )
        recent_ts = int((FIXED_NOW - dt.timedelta(hours=2)).timestamp())
        old_ts = int((FIXED_NOW - dt.timedelta(days=10)).timestamp())
        conn.execute("INSERT INTO sessions VALUES (?, ?)", ("s1", "Mira ABC-4873 KT status check"))
        conn.execute("INSERT INTO sessions VALUES (?, ?)", ("s2", "Nolan Weekly Sync mention"))
        conn.execute("INSERT INTO sessions VALUES (?, ?)", ("s3", "Old session"))

        # Turn 1: real Aside JSON array format with system-message + user + assistant blocks
        user_json = json.dumps([
            {"role": "system-message", "content": "Other agents working in this Project now"},
            {"role": "user", "content": [{"type": "text", "text": "Check live Slack/Jira status for Mira: ABC-4873 KT with Felix"}]},
        ])
        asst_json = json.dumps([
            {"role": "assistant", "content": [{"type": "text", "text": "No follow-up is needed. Felix closed ABC-4873 on Friday 11 Dec with Bearer secret9876543210abcdef."}]},
        ])
        conn.execute(
            "INSERT INTO session_turns (session_id, user_message, final_assistant_message, finished_at) VALUES (?, ?, ?, ?)",
            ("s1", user_json, asst_json, recent_ts),
        )
        # Turn 2: plain string format
        conn.execute(
            "INSERT INTO session_turns (session_id, user_message, final_assistant_message, finished_at) VALUES (?, ?, ?, ?)",
            ("s2", "Review Slack mention from Nolan", "No reply needed. Added :thankyou: reaction.", recent_ts - 60),
        )
        # Turn 3: unfinished turn (final_assistant_message IS NULL) -> ignored
        conn.execute(
            "INSERT INTO session_turns (session_id, user_message, final_assistant_message, finished_at) VALUES (?, ?, ?, ?)",
            ("s2", "Still running", None, recent_ts),
        )
        # Turn 4: older than 7 days -> ignored
        conn.execute(
            "INSERT INTO session_turns (session_id, user_message, final_assistant_message, finished_at) VALUES (?, ?, ?, ?)",
            ("s3", "Old prompt", "Old answer", old_ts),
        )
        conn.commit()
        conn.close()

        # Persist jiraStatuses in slack-sweep-cache.json
        self.slack_cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.slack_cache_file.write_text(json.dumps({
            "jiraStatuses": {
                "ABC-4873": {
                    "status": "Closed",
                    "resolution": "Done",
                    "updated": "2026-12-14",
                    "summary": "Mira KT with Felix on test runner",
                    "parentStatus": "Closed",
                },
                "INVALID-KEY": {"status": "Open"},
            },
        }), encoding="utf-8")

        evidence = home_vetting.gather_vetting_evidence(
            FIXED_NOW,
            state_db_path=state_db,
            include_completed_reminders=False,
        )

        # Verify Aside chat outcomes
        outcomes = evidence["asideChatOutcomes"]
        self.assertEqual(len(outcomes), 2)
        self.assertEqual(outcomes[0]["sessionTitle"], "Mira ABC-4873 KT status check")
        self.assertIn("Check live Slack/Jira status for Mira", outcomes[0]["userMessage"])
        self.assertNotIn("Other agents working", outcomes[0]["userMessage"])
        self.assertIn("No follow-up is needed", outcomes[0]["assistantOutcome"])
        self.assertNotIn("secret9876543210abcdef", outcomes[0]["assistantOutcome"])
        self.assertIn("[REDACTED]", outcomes[0]["assistantOutcome"])
        self.assertEqual(outcomes[1]["sessionTitle"], "Nolan Weekly Sync mention")
        self.assertIn("Added :thankyou: reaction", outcomes[1]["assistantOutcome"])

        # Verify Jira statuses
        self.assertIn("ABC-4873", evidence["jiraStatuses"])
        self.assertNotIn("INVALID-KEY", evidence["jiraStatuses"])
        self.assertEqual(evidence["jiraStatuses"]["ABC-4873"]["status"], "Closed")
        self.assertEqual(evidence["jiraStatuses"]["ABC-4873"]["parentStatus"], "Closed")

        # Verify graceful fallback on missing or corrupt state.db
        missing_db = self.root / "aside" / "does-not-exist.db"
        self.assertEqual(home_vetting._read_aside_chat_outcomes(missing_db, FIXED_NOW - dt.timedelta(days=7)), [])
        corrupt_db = self.root / "aside" / "corrupt.db"
        corrupt_db.write_text("not a sqlite file", encoding="utf-8")
        self.assertEqual(home_vetting._read_aside_chat_outcomes(corrupt_db, FIXED_NOW - dt.timedelta(days=7)), [])

    def test_prompt_v4_rules_and_candidate_full_slack_text_and_thread_context(self):
        self.assertEqual(home_vetting.VETTING_PROMPT_VERSION, 8)
        self.assertIn("Routine FYI / status-report / done-list", home_vetting._SYSTEM_PROMPT)
        self.assertIn("@Alex Example", home_vetting._SYSTEM_PROMPT)
        self.assertIn("JIRA LIVE STATUS RULE", home_vetting._SYSTEM_PROMPT)
        self.assertIn("ASIDE CHAT OUTCOMES RULE", home_vetting._SYSTEM_PROMPT)
        self.assertIn("PERSONAL EMAIL COMPLETION", home_vetting._SYSTEM_PROMPT)
        self.assertIn("Bestätigung der Rückgabe", home_vetting._SYSTEM_PROMPT)
        self.assertIn("PASSIVE REFERENCE EMAIL RULE", home_vetting._SYSTEM_PROMPT)
        self.assertIn("EDITORIAL REWRITING RULES", home_vetting._SYSTEM_PROMPT)

        snap = _sample_snapshot()
        long_text = (
            "Weekly Sync done-list for @Alex Example: 1) All defect-triage tickets updated in Jira; "
            "2) Nightly failure report shared with platform leads; 3) Onboarding checklist completed "
            "for Mira with no blockers remaining and nothing pending your approval."
        )
        snap["scopes"]["work"]["slackActions"][0]["text"] = long_text
        snap["scopes"]["work"]["slackActions"][0]["threadContext"] = "Slackbot: Monday Weekly Sync reminder — post your done list here."
        cands = home_vetting.extract_candidates(snap)
        slack_cand = next(c for c in cands if c["id"] == "slack-dm:D1:100.0")
        self.assertEqual(slack_cand["text"], long_text)
        self.assertIn("Monday Weekly Sync reminder", slack_cand["threadContext"])

    async def test_vet_home_snapshot_vets_items_beyond_display_cap_12_and_caps_per_scope_fairly(self):
        people = ["Selma", "Nolan", "Mira", "Felix", "Arlo"]
        self.slack_cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.slack_cache_file.write_text(json.dumps({
            "updatedAt": "2026-12-15T09:20:00+01:00",
            "waitingOn": [
                {
                    "id": f"fu-{i:02d}",
                    "person": people[(i - 1) % len(people)],
                    "summary": f"Confirm milestone ABC-{8000 + i} rollout step {i}",
                    "source": "Slack",
                    "timing": f"{i}d",
                    "ts": FIXED_NOW.timestamp() - i * 3600,
                }
                for i in range(1, 16)
            ],
        }), encoding="utf-8")

        captured_ids: list[str] = []

        def fake_vertex(candidates, evidence, now_dt, **kwargs):
            captured_ids.extend(c["id"] for c in candidates)
            verdicts = []
            for c in candidates:
                idx = int(c["id"].split("-")[1])
                is_handled = idx <= 13
                verdicts.append({
                    "id": c["id"],
                    "decision": "handled" if is_handled else "keep",
                    "confidence": "high",
                    "reason": "Resolved in Jira" if is_handled else "Still open",
                    "evidence": f"Jira ABC-{8000 + idx}: Closed (2026-12-10)" if is_handled else "none",
                })
            return ("gemini-4-neon", verdicts)

        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [],
            "oneOnOneReminders": {},
            "personal": [],
            "count": 0,
        })

        dismissed_file = self.root / "state" / "home-dismissed.json"
        with patch.object(home_snapshot, "collect_reminders", reminders_mock), \
             patch.object(home_vetting, "call_vertex_vetting", side_effect=fake_vertex):
            result = await home_vetting.vet_home_snapshot(
                now_dt=FIXED_NOW,
                vetting_path=self.vetting_file,
                dismissed_path=dismissed_file,
                brief_path=self.brief_file,
                slack_cache_path=self.slack_cache_file,
                slack_ledger_path=self.ledger_file,
                hex_meetings_dir=self.hex_meetings_dir,
                hex_reports_dir=self.hex_reports_dir,
                episodic_dir=self.episodic_dir,
                sessions_dir=self.sessions_dir,
                include_completed_reminders=False,
            )

        self.assertTrue(result["ok"])
        self.assertEqual(len(captured_ids), 15)
        self.assertIn("fu-13", captured_ids)
        self.assertIn("fu-15", captured_ids)

        # Applying persisted vetting must suppress #1-#13 (including slot #13) and keep only #14-#15
        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            vetted_snap = await home_snapshot.collect_home_snapshot(
                now_dt=FIXED_NOW,
                brief_path=self.brief_file,
                slack_cache_path=self.slack_cache_file,
                slack_ledger_path=self.ledger_file,
                hex_reports_dir=self.hex_reports_dir,
                hex_meetings_dir=self.hex_meetings_dir,
                vetting_path=self.vetting_file,
                apply_vetting=True,
            )
        self.assertEqual([f["id"] for f in vetted_snap["scopes"]["work"]["followups"]], ["fu-14", "fu-15"])

        # Fair per-scope ceiling (40 per scope): large followups backlog must NOT starve commitments/slackActions
        big_snap = {
            "scopes": {
                "work": {
                    "followups": [{"id": f"wf-{i}", "person": "Nolan", "summary": f"Followup {i}", "source": "Slack", "timing": "1d"} for i in range(45)],
                    "commitments": [{"id": f"wc-{i}", "title": f"Commitment {i}", "source": "Slack", "timeline": "Due 16 Dec"} for i in range(10)],
                    "slackActions": [{"id": f"ws-{i}", "title": f"Slack {i}", "source": "Slack", "age": "1h"} for i in range(8)],
                },
                "personal": {
                    "overdue": [{"id": f"po-{i}", "title": f"Overdue {i}", "source": "Due", "age": "Overdue", "overdue": True} for i in range(5)],
                    "todo": [{"id": f"pt-{i}", "title": f"Personal {i}", "source": "Due", "age": "Today", "overdue": False} for i in range(45)],
                },
            }
        }
        capped = home_vetting.extract_candidates(big_snap)
        work_cands = [c for c in capped if c["scope"] == "work"]
        personal_cands = [c for c in capped if c["scope"] == "personal"]
        self.assertEqual(len(work_cands), home_vetting.MAX_CANDIDATES_PER_SCOPE)
        self.assertEqual(len(personal_cands), home_vetting.MAX_CANDIDATES_PER_SCOPE)
        self.assertEqual(sum(1 for c in work_cands if c["bucket"] == "commitments"), 10)
        self.assertEqual(sum(1 for c in work_cands if c["bucket"] == "slackActions"), 8)
        self.assertEqual(sum(1 for c in work_cands if c["bucket"] == "followups"), 22)
        self.assertEqual(sum(1 for c in personal_cands if c["bucket"] == "overdue"), 5)
        self.assertEqual(sum(1 for c in personal_cands if c["bucket"] == "todo"), 35)

    async def test_vetting_v5_personal_email_completion_clears_dm_carpet_cleaner(self):
        self.personal_cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.personal_cache_file.write_text(json.dumps({
            "version": 1,
            "completionSignals": [
                {
                    "id": "t-dm",
                    "account": "alex@example.com",
                    "date": "2026-12-15T11:30:00+01:00",
                    "subject": "Bestätigung der Rückgabe des Teppichreinigers",
                    "snippet": "Vielen Dank für die Rückgabe. Bearer secret1234567890",
                }
            ],
            "returnsAndClaims": [
                {
                    "id": "t-hm",
                    "account": "alex@example.com",
                    "date": "2026-12-14T10:00:00+01:00",
                    "subject": "Reklamation: H&M Jeans",
                    "snippet": "In Bearbeitung",
                }
            ],
            "notes": [
                {
                    "folder": "Notes",
                    "title": "Packing",
                    "modifiedAt": "2026-12-15T09:00:00Z",
                    "uncheckedItems": ["Pack travel adapter"],
                }
            ],
        }), encoding="utf-8")

        self.personal_projects_dir.mkdir(parents=True, exist_ok=True)
        trip_md = self.personal_projects_dir / "Lanka Trip Dec 2026.md"
        trip_md.write_text(
            "# Lanka trip, 18 Dec 2026 to 8 Jan 2027\n"
            "- [x] Booked outbound DB train Fri 18 Dec\n"
            "- [ ] Pack Lankan SIM\n",
            encoding="utf-8",
        )

        evidence = home_vetting.gather_vetting_evidence(
            FIXED_NOW,
            personal_cache_path=self.personal_cache_file,
            personal_projects_dir=self.personal_projects_dir,
            include_completed_reminders=False,
        )
        self.assertEqual(len(evidence["personalCompletionSignals"]), 1)
        self.assertIn("Bestätigung der Rückgabe", evidence["personalCompletionSignals"][0]["subject"])
        self.assertNotIn("secret1234567890", evidence["personalCompletionSignals"][0]["snippet"])
        self.assertTrue(any("Booked outbound DB train" in p["done"] for p in evidence["personalProjectsDone"]))

        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [],
            "oneOnOneReminders": {},
            "personal": [],
            "personalComingUp": [
                {
                    "id": "due:dm-carpet-uuid",
                    "source": "Due",
                    "title": "Return dm carpet cleaner",
                    "age": "Tomorrow · 09:00",
                    "kind": "due",
                    "overdue": False,
                    "agentReady": True,
                    "prefill": "Check Gmail",
                    "ts": FIXED_NOW.timestamp() + 86400,
                },
                {
                    "id": "due:sky-air-uuid",
                    "source": "Due",
                    "title": "Sky Air check-in opens (ABCXYZ)",
                    "age": "Thu 17 Dec · 10:25",
                    "kind": "due",
                    "overdue": False,
                    "agentReady": True,
                    "prefill": "Prepare check-in",
                    "ts": FIXED_NOW.timestamp() + 2 * 86400,
                },
            ],
            "personalRoutines": [],
            "count": 2,
        })

        seen_evidence_keys: set[str] = set()

        def fake_vertex(candidates, ev, now_dt, **kwargs):
            seen_evidence_keys.update(ev.keys())
            verdicts = []
            for c in candidates:
                if c["id"] == "due:dm-carpet-uuid":
                    verdicts.append({
                        "id": c["id"],
                        "decision": "handled",
                        "confidence": "high",
                        "reason": "dm carpet cleaner return already confirmed via Gmail",
                        "evidence": "Gmail: Bestätigung der Rückgabe des Teppichreinigers (2026-12-15)",
                    })
                else:
                    verdicts.append({
                        "id": c["id"],
                        "decision": "keep",
                        "confidence": "high",
                        "reason": "Upcoming flight check-in still open",
                        "evidence": "none",
                    })
            return ("gemini-4-neon", verdicts)

        with patch.object(home_snapshot, "collect_reminders", reminders_mock), \
                patch.object(home_vetting, "call_vertex_vetting", side_effect=fake_vertex):
            vet_res = await home_vetting.vet_home_snapshot(
                now_dt=FIXED_NOW,
                vetting_path=self.vetting_file,
                personal_cache_path=self.personal_cache_file,
                personal_projects_dir=self.personal_projects_dir,
                include_completed_reminders=False,
            )

        self.assertTrue(vet_res["ok"])
        self.assertIn("personalCompletionSignals", seen_evidence_keys)
        self.assertIn("personalProjectsDone", seen_evidence_keys)

        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            vetted_snap = await home_snapshot.collect_home_snapshot(
                now_dt=FIXED_NOW,
                personal_cache_path=self.personal_cache_file,
                personal_projects_dir=self.personal_projects_dir,
                vetting_path=self.vetting_file,
                apply_vetting=True,
            )
        coming_up_ids = [item["id"] for item in vetted_snap["scopes"]["personal"]["comingUp"]]
        self.assertNotIn("due:dm-carpet-uuid", coming_up_ids)
        self.assertIn("due:sky-air-uuid", coming_up_ids)
        self.assertEqual(vetted_snap["vetting"]["suppressedPersonal"], 1)

    def test_evidence_budget_prioritizes_compact_signals_over_verbose_logs_and_never_truncates_completions(self):
        self.assertEqual(home_vetting.DEFAULT_MAX_EVIDENCE_CHARS, 42000)

        # Build heavy verbose logs (> 35KB) alongside 7 personalCompletionSignals where
        # Bestätigung der Rückgabe des Teppichreinigers is NOT first.
        heavy_meetings = [
            {"date": f"2026-12-{15 - (i % 10):02d}", "title": f"Meeting {i}", "excerpt": "M" * 1200}
            for i in range(15)
        ]
        heavy_brief = [
            {"date": "2026-12-15", "done": f"Done entry {i} " + ("B" * 150), "know": "K" * 120}
            for i in range(40)
        ]
        heavy_episodic = [
            {"date": "2026-12-15", "heading": f"Section {i}", "snippet": "E" * 190}
            for i in range(35)
        ]
        completions = [
            {"account": "alex@example.com", "date": "2026-12-15", "subject": "Du hast eine Zahlung gesendet", "snippet": "€37.48"},
            {"account": "alex@example.com", "date": "2026-12-15", "subject": "Delivered: Cillit Bang Power Cleaner", "snippet": "Delivered"},
            {"account": "alex@example.com", "date": "2026-12-15", "subject": "Delivered: NAME IT Boys T-shirt", "snippet": "Delivered"},
            {"account": "alex@example.com", "date": "2026-12-15", "subject": "[Wichtig] Ihr Paket ist da!", "snippet": "Packstation"},
            {"account": "alex@example.com", "date": "2026-12-15", "subject": "Refund on order 302-7944227-1226738", "snippet": "€186.96"},
            {"account": "alex@example.com", "date": "2026-12-15", "subject": "Bestätigung der Rückgabe des Teppichreinigers", "snippet": "Vielen Dank für die Rückgabe in der Filiale Käppelestraße"},
            {"account": "alex@example.com", "date": "2026-12-14", "subject": "Delivered: PUREVA Dehumidifier Refill", "snippet": "Delivered"},
        ]
        jira_statuses = {f"ABC-{5000 + i}": {"status": "Closed", "updated": "2026-12-15"} for i in range(10)}
        personal_emails = [
            {"account": "alex@example.com", "date": "2026-12-15", "subject": f"Personal email {i}", "snippet": "Detail"}
            for i in range(6)
        ]
        personal_done = [{"project": "Lanka Trip Dec 2026", "done": f"Completed step {i}"} for i in range(5)]

        raw_evidence = {
            "basalBrief": heavy_brief,
            "hexMeetings": heavy_meetings,
            "episodicMemory": heavy_episodic,
            "slackLedger": "L" * 4000,
            "asideSessions": [{"date": "2026-12-15", "title": f"Session {i}"} for i in range(15)],
            "jiraStatuses": jira_statuses,
            "personalCompletionSignals": completions,
            "personalEmails": personal_emails,
            "personalProjectsDone": personal_done,
        }

        # Even under a tight 12,000-char budget, verbose logs absorb trimming while compact high-priority signals stay intact
        trimmed = home_vetting._trim_evidence_to_budget(raw_evidence, max_chars=12000)
        serialized = json.dumps(trimmed, ensure_ascii=False)
        self.assertLessEqual(len(serialized), 12000)

        # High-priority keys serialized BEFORE verbose logs
        keys = list(trimmed.keys())
        for priority_key in ("personalCompletionSignals", "jiraStatuses", "personalEmails", "personalProjectsDone"):
            for verbose_key in ("hexMeetings", "basalBrief", "episodicMemory"):
                self.assertLess(
                    keys.index(priority_key),
                    keys.index(verbose_key),
                    f"{priority_key} must appear before {verbose_key}",
                )

        # ALL 7 completion signals survive intact (including Bestätigung der Rückgabe des Teppichreinigers!)
        self.assertEqual(len(trimmed["personalCompletionSignals"]), 7)
        self.assertTrue(
            any("Bestätigung der Rückgabe des Teppichreinigers" in row["subject"] for row in trimmed["personalCompletionSignals"])
        )
        self.assertEqual(len(trimmed["jiraStatuses"]), 10)
        self.assertEqual(len(trimmed["personalEmails"]), 6)
        self.assertEqual(len(trimmed["personalProjectsDone"]), 5)

    async def test_vetting_v6_schema_editorial_rewrites_passive_email_suppression_and_fingerprint_stability(self):
        # 1. Verify v6 strict JSON responseSchema includes displayTitle, displayMeta, and briefings
        schema = home_vetting._VERTEX_RESPONSE_SCHEMA
        self.assertIn("briefings", schema["required"])
        self.assertEqual(schema["properties"]["briefings"]["required"], ["work", "personal"])
        verdict_props = schema["properties"]["verdicts"]["items"]["properties"]
        self.assertIn("displayTitle", verdict_props)
        self.assertIn("displayMeta", verdict_props)
        self.assertIn("displayTitle", schema["properties"]["verdicts"]["items"]["required"])
        self.assertIn("displayMeta", schema["properties"]["verdicts"]["items"]["required"])

        # 2. Verify Vertex v6 payload parsing persists displayTitle, displayMeta, briefings and strips em dashes
        self.personal_cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.personal_cache_file.write_text(json.dumps({
            "version": 1,
            "deliveries": [
                {
                    "id": "t-dm-pickup",
                    "account": "alex@example.com",
                    "timestamp": FIXED_NOW.timestamp() - 1200,
                    "subject": "Deine Bestellung ist abholbereit",
                    "snippet": "dm Filiale",
                },
            ],
            "travelAndAdmin": [
                {
                    "id": "t-baggage-ref",
                    "account": "alex@example.com",
                    "timestamp": FIXED_NOW.timestamp() - 3600,
                    "from": "Alex Example <alex@example.com>",
                    "subject": "Baggage allowance for the Lanka trip",
                    "snippet": "Reference note: 6 kg cabin, 23 kg checked",
                },
                {
                    "id": "t-hm-claim",
                    "account": "alex@example.com",
                    "timestamp": FIXED_NOW.timestamp() - 7200,
                    "from": "H&M <service@hm.com>",
                    "subject": "Reklamation / Gewährleistung: Gerissene Naht an Kinderjeans",
                    "snippet": "Bon 6496",
                },
            ],
        }), encoding="utf-8")

        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [],
            "oneOnOneReminders": {},
            "personal": [],
            "personalComingUp": [],
            "personalRoutines": [],
            "count": 0,
        })

        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            unvetted = await home_snapshot.collect_home_snapshot(
                now_dt=FIXED_NOW,
                personal_cache_path=self.personal_cache_file,
                apply_vetting=False,
            )

        cands = home_vetting.extract_candidates(unvetted)
        dm_cand = next(c for c in cands if "Deine Bestellung" in c["title"])
        baggage_cand = next(c for c in cands if "Baggage allowance" in c["title"])
        hm_cand = next(c for c in cands if "Reklamation" in c["title"])
        raw_dm_fp = dm_cand["fingerprint"]
        raw_hm_fp = hm_cand["fingerprint"]

        v6_response_json = {
            "verdicts": [
                {
                    "id": dm_cand["id"],
                    "decision": "keep",
                    "confidence": "high",
                    "reason": "Order is ready for store pickup",
                    "evidence": "none",
                    "displayTitle": "Pick up dm order — Filiale",
                    "displayMeta": "Ready",
                },
                {
                    "id": baggage_cand["id"],
                    "decision": "handled",
                    "confidence": "high",
                    "reason": "Passive self-sent reference note with no action required",
                    "evidence": "alex@example.com 2026-12-15 Baggage allowance for the Lanka trip",
                    "displayTitle": "",
                    "displayMeta": "",
                },
                {
                    "id": hm_cand["id"],
                    "decision": "keep",
                    "confidence": "high",
                    "reason": "Open store claim awaiting resolution",
                    "evidence": "none",
                    "displayTitle": "H&M torn jeans claim",
                    "displayMeta": "Claim",
                },
            ],
            "briefings": {
                "work": "Quiet morning with no open asks — enjoy!",
                "personal": "Three days to Lanka. Pick up the dm order today and keep an eye on the H&M claim.",
            },
        }
        mock_http = httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": json.dumps(v6_response_json)}]}}]},
            request=httpx.Request("POST", "https://aiplatform.googleapis.com/v1/mock"),
        )
        token_proc = subprocess.CompletedProcess(["vertex-token"], 0, stdout="ya29.v6-test-token\n", stderr="")

        with (
            patch.object(home_snapshot, "collect_reminders", reminders_mock),
            patch("home_vetting.subprocess.run", return_value=token_proc),
            patch("home_vetting.httpx.post", return_value=mock_http),
        ):
            vet_res = await home_vetting.vet_home_snapshot(
                now_dt=FIXED_NOW,
                vetting_path=self.vetting_file,
                personal_cache_path=self.personal_cache_file,
                include_completed_reminders=False,
            )

        self.assertTrue(vet_res["ok"])
        self.assertEqual(vet_res["promptVersion"], 8)
        self.assertNotIn("—", vet_res["briefings"]["work"])
        self.assertNotIn("!", vet_res["briefings"]["work"])
        self.assertEqual(
            vet_res["briefings"]["personal"],
            "Three days to Lanka. Pick up the dm order today and keep an eye on the H&M claim.",
        )
        self.assertEqual(vet_res["items"][dm_cand["id"]]["displayTitle"], "Pick up dm order, Filiale")
        self.assertEqual(vet_res["items"][dm_cand["id"]]["displayMeta"], "Ready")

        # 3. Apply vetting to snapshot: passive reference email suppressed, displayTitle/displayMeta applied,
        # and raw title + item_fingerprint remain 100% stable!
        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            vetted = await home_snapshot.collect_home_snapshot(
                now_dt=FIXED_NOW,
                personal_cache_path=self.personal_cache_file,
                vetting_path=self.vetting_file,
                apply_vetting=True,
            )

        personal = vetted["scopes"]["personal"]
        self.assertEqual(
            personal["briefingLine"],
            "Three days to Lanka. Pick up the dm order today and keep an eye on the H&M claim.",
        )
        # Passive reference email suppressed
        later_ids = [i["id"] for i in personal["later"]]
        self.assertNotIn(baggage_cand["id"], later_ids)
        self.assertIn(hm_cand["id"], later_ids)

        dm_item = next(i for i in personal["needsMe"] if i["id"] == dm_cand["id"])
        self.assertEqual(dm_item["displayTitle"], "Pick up dm order, Filiale")
        self.assertEqual(dm_item["displayMeta"], "Ready")
        # Fingerprint computed BEFORE displayTitle/displayMeta override matches raw item fingerprint!
        self.assertEqual(dm_item["fingerprint"], raw_dm_fp)
        self.assertEqual(home_vetting.item_fingerprint("personal", "todo", dm_item), raw_dm_fp)

        hm_item = next(i for i in personal["later"] if i["id"] == hm_cand["id"])
        self.assertEqual(hm_item["displayTitle"], "H&M torn jeans claim")
        self.assertEqual(hm_item["fingerprint"], raw_hm_fp)
        self.assertEqual(home_vetting.item_fingerprint("personal", "mailWatch", hm_item), raw_hm_fp)

    def test_mail_action_label_strips_trailing_hyphen_after_truncation(self):
        item = {"_mailCategory": "returnsAndClaims"}
        verdict = {
            "decision": "keep",
            "confidence": "high",
            "evidence": "Seller requests the order number.",
            "vettedOpen": True,
            "actionLabel": "Check order-status",
        }
        self.assertEqual(home_vetting.mail_action_label(item, verdict), "Check order")

    async def test_personal_claim_vetting_promotes_only_supported_action_in_get(self):
        self.personal_cache_file.parent.mkdir(parents=True)
        self.personal_cache_file.write_text(json.dumps({
            "version": 1,
            "returnsAndClaims": [
                {"id": "open", "subject": "Warranty claim for desk", "snippet": "Please send photos by Friday."},
                {"id": "resolved", "subject": "Return for monitor", "snippet": "Refund credited yesterday."},
                {"id": "uncertain", "subject": "Warranty claim for cabinet", "snippet": "We received your email."},
                {"id": "waiting", "subject": "Return for toaster", "snippet": "We will send the label."},
            ],
        }), encoding="utf-8")
        with patch.object(home_snapshot, "collect_reminders", new_callable=AsyncMock, return_value={"ok": True}):
            first = await home_snapshot.collect_home_snapshot(now_dt=FIXED_NOW, apply_vetting=False)
            following_day = FIXED_NOW + dt.timedelta(days=1)
            later = await home_snapshot.collect_home_snapshot(now_dt=following_day, apply_vetting=False)
        candidates = {item["title"]: item for item in home_vetting.extract_candidates(first)}
        open_claim = candidates["Warranty claim for desk"]
        resolved = candidates["Return for monitor"]
        uncertain = candidates["Warranty claim for cabinet"]
        waiting = candidates["Return for toaster"]
        self.assertEqual(open_claim["mailCategory"], "returnsAndClaims")
        self.assertEqual(open_claim["text"], "Please send photos by Friday.")
        self.assertEqual(
            {item["id"]: item["fingerprint"] for item in home_vetting.extract_candidates(later)},
            {item["id"]: item["fingerprint"] for item in candidates.values()},
        )
        verdicts = [
            {"id": open_claim["id"], "decision": "keep", "confidence": "high", "evidence": "Seller asks for photos by Friday.",
             "vettedOpen": True, "actionLabel": "Review claim status"},
            {"id": resolved["id"], "decision": "handled", "confidence": "high", "evidence": "Refund credited yesterday."},
            {"id": uncertain["id"], "decision": "stale", "confidence": "high", "evidence": "No concrete evidence"},
            {"id": waiting["id"], "decision": "keep", "confidence": "medium", "evidence": "Seller will send a label.",
             "vettedOpen": True, "actionLabel": "Draft"},
        ]
        with (
            patch.object(home_vetting, "_fetch_vertex_token", return_value="fixture-token"),
            patch.object(home_vetting.httpx, "post", return_value=_vertex_ok_response(verdicts)) as post,
        ):
            result = await home_vetting.vet_home_snapshot(
                snapshot=first, now_dt=FIXED_NOW, include_completed_reminders=False,
            )
        self.assertTrue(result["ok"])
        post.assert_called_once()
        verdict_props = home_vetting._VERTEX_RESPONSE_SCHEMA["properties"]["verdicts"]["items"]["properties"]
        self.assertEqual(verdict_props["vettedOpen"]["type"], "BOOLEAN")
        self.assertEqual(verdict_props["actionLabel"]["type"], "STRING")

        home_snapshot.store.reset_memory()
        self.addCleanup(home_snapshot.store.reset_memory)
        with (
            patch.object(home_snapshot.store, "_path_override", self.snapshot_file),
            patch.object(home_snapshot.store, "_dismissed_path_override", self.root / "dismissed.json"),
            patch.object(home_snapshot, "_local_now", return_value=FIXED_NOW),
            patch.object(home_snapshot, "collect_reminders", new_callable=AsyncMock, return_value={"ok": True}),
        ):
            await home_snapshot.collect_and_save(output_path=self.snapshot_file)
            async with support.api_client() as client:
                response = await client.get("/api/home-snapshot", params={"scope": "personal"})
        self.assertEqual(response.status_code, 200)
        personal = response.json()["scopes"]["personal"]
        self.assertEqual([item["id"] for item in personal["mailWatch"]], [open_claim["id"], uncertain["id"], waiting["id"]])
        self.assertEqual({item["id"] for item in personal["later"]}, {uncertain["id"], waiting["id"]})
        promoted = personal["mailWatch"][0]
        self.assertIs(promoted["vettedOpen"], True)
        self.assertEqual(promoted["actionLabel"], "Review claim")
        self.assertNotIn("_mailText", promoted)
        self.assertNotIn("_mailCategory", promoted)
        self.assertNotIn("vettedOpen", personal["mailWatch"][1])
        self.assertNotIn("vettedOpen", personal["mailWatch"][2])

        mail_cache = json.loads(self.personal_cache_file.read_text(encoding="utf-8"))
        mail_cache["returnsAndClaims"][0]["snippet"] = "The seller will send a replacement."
        self.personal_cache_file.write_text(json.dumps(mail_cache), encoding="utf-8")
        with patch.object(home_snapshot, "collect_reminders", new_callable=AsyncMock, return_value={"ok": True}):
            updated = await home_snapshot.collect_home_snapshot(now_dt=FIXED_NOW)
        updated_claim = next(item for item in updated["scopes"]["personal"]["mailWatch"] if item["id"] == open_claim["id"])
        self.assertEqual(home_vetting.item_fingerprint("personal", "mailWatch", updated_claim), open_claim["fingerprint"])
        self.assertNotIn("vettedOpen", updated_claim)

