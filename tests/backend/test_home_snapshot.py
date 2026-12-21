"""Tests for zero-token non-coding leadership home snapshot collector and HTTP routes."""
import asyncio
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import stat
from unittest.mock import AsyncMock, MagicMock, patch

from tests.backend import support

import config
import home_snapshot
import home_vetting


FIXED_NOW = dt.datetime(2026, 12, 15, 9, 30, 0, tzinfo=dt.timezone(dt.timedelta(hours=1)))


class HomeSnapshotTests(support.IsolatedBackendTest):
    async def test_advance_requires_auth_scope_and_bounded_card_identity(self):
        url = "/api/home-snapshot/inspiration/advance"
        with patch("home_proactive.advance_inspiration") as advance:
            async with support.api_client() as client:
                for body in ({}, {"id": ""}, {"title": " "}, {"id": "x" * 65}, {"title": "x" * 91}, {"id": 1}):
                    response = await client.post(url, params={"scope": "personal"}, json=body)
                    self.assertEqual(response.status_code, 400)
                for params in ({}, {"scope": "invalid"}):
                    response = await client.post(url, params=params, json={"id": "fixture"})
                    self.assertIn(response.status_code, (400, 422))
                del client.headers["Authorization"]
                response = await client.post(url, params={"scope": "work"}, json={"id": "fixture"})
                self.assertIn(response.status_code, (401, 403))
            advance.assert_not_called()

    def setUp(self):
        super().setUp()
        self.snapshot_file = self.root / "state" / "home-snapshot.json"
        self.dismissed_file = self.root / "state" / "home-dismissed.json"
        self.vetting_file = self.root / "state" / "home-vetting.json"
        self.brief_file = self.root / "alex-brief" / "entries.jsonl"
        self.slack_file = self.root / "state" / "slack-sweep-cache.json"
        self.ledger_file = self.root / "slack-sweep" / "ledger.md"
        self.hex_reports_dir = self.root / "hex" / "action-reports"
        self.hex_meetings_dir = self.root / "hex" / "meetings"
        self.one_on_one_file = self.root / "t3-automations" / "one-on-one.jsonl"
        self.reminders_app = self.root / "apps" / "DueHandoffReminders.app"
        self.personal_cache_file = self.root / "state" / "personal-cache.json"
        self.personal_calendar_db = self.root / "calendar" / "Calendar.sqlitedb"
        self.personal_projects_dir = self.root / "icloud" / "Projects"
        self.state_db_file = self.root / "aside" / "state.db"

        self.enterContext(patch.object(config, "HOME_SNAPSHOT_FILE", self.snapshot_file))
        self.enterContext(patch.object(config, "HOME_DISMISSED_FILE", self.dismissed_file))
        self.enterContext(patch.object(config, "HOME_VETTING_FILE", self.vetting_file))
        self.enterContext(patch.object(config, "BASAL_BRIEF_FILE", self.brief_file))
        self.enterContext(patch.object(config, "SLACK_SWEEP_CACHE_FILE", self.slack_file))
        self.enterContext(patch.object(config, "SLACK_SWEEP_LEDGER_FILE", self.ledger_file))
        self.enterContext(patch.object(config, "HEX_ACTION_REPORTS_DIR", self.hex_reports_dir))
        self.enterContext(patch.object(config, "HEX_MEETINGS_DIR", self.hex_meetings_dir))
        self.enterContext(patch.object(config, "ONE_ON_ONE_STATE_FILE", self.one_on_one_file))
        self.enterContext(patch.object(config, "REMINDERS_APP", self.reminders_app))
        self.enterContext(patch.object(config, "PERSONAL_CACHE_PATH", self.personal_cache_file))
        self.enterContext(patch.object(config, "PERSONAL_CALENDAR_DB", self.personal_calendar_db))
        self.enterContext(patch.object(config, "PERSONAL_PROJECTS_DIR", self.personal_projects_dir))
        self.enterContext(patch.object(config, "ASIDE_STATE_DB", self.state_db_file))
        self._real_complete_apple_reminder = home_snapshot.complete_apple_reminder
        self.enterContext(patch.object(home_snapshot, "complete_apple_reminder", AsyncMock(return_value=False)))
        self.enterContext(patch.object(home_snapshot, "_local_now", return_value=FIXED_NOW))
        self.enterContext(patch.object(home_snapshot.store, "_path_override", None))
        home_snapshot.store.reset_memory()
        home_snapshot.store._refresh_task = None
        self.addCleanup(self._cleanup_store)

    def _cleanup_store(self):
        task = home_snapshot.store._refresh_task
        if task is not None and not task.done():
            task.cancel()
        home_snapshot.store._refresh_task = None
        home_snapshot.store.reset_memory()

    def _write_brief(self, rows):
        self.brief_file.parent.mkdir(parents=True, exist_ok=True)
        self.brief_file.write_text(
            "\n".join(json.dumps(r) for r in rows) + "\n",
            encoding="utf-8",
        )

    def _write_ledger(self, text: str):
        self.ledger_file.parent.mkdir(parents=True, exist_ok=True)
        self.ledger_file.write_text(text, encoding="utf-8")

    def _write_hex_report(self, filename: str, text: str):
        self.hex_reports_dir.mkdir(parents=True, exist_ok=True)
        (self.hex_reports_dir / filename).write_text(text, encoding="utf-8")

    def _write_hex_meeting(self, filename: str, text: str):
        self.hex_meetings_dir.mkdir(parents=True, exist_ok=True)
        (self.hex_meetings_dir / filename).write_text(text, encoding="utf-8")

    async def test_collects_all_five_leadership_pillars_and_strips_all_pr_review_noise(self):
        self._write_ledger(
            "# Slack sweep ledger\n"
            "Last sweep: 2026-12-14 08:15 CET (Aside: triage).\n\n"
            "## Waiting on someone\n"
            "- Sel DM (D000TEST1): said 10 Dec she'd get to ABC-4567 \"today\"; Jira still Review. Nudged W50, re-check Mon 14 Dec.\n"
            "- Sel: review of core-lib#27035 (ABC-5135), Alex asked 10 Dec; PR open REVIEW_REQUIRED.\n"
            "- Arlo: year-end review checkmark (C000TEST1 thread 1796208715.000100), promised 10 Dec; only \"seen\" so far.\n"
            "- Felix: acme-app#4275 (ABC-5063) approved, still open; asked 9 Dec.\n\n"
            "## Unverified\n"
            "- Nolan 26 Nov: check with shop-backend owners about ABC app reading the repo.\n\n"
            "## Nudged in 2026-W50 (do not repeat this week)\n"
            "- Arlo (C000TEST1 thread), Sel (DM, ABC-4567).\n\n"
            "## Away\n"
            "- Emil: vacation 2026-12-07 to 2027-01-15.\n\n"
            "## To-dos and voice drift\n"
            "- Slack To-dos: 0 open at 2026-12-14 08:15.\n"
        )

        self._write_hex_report(
            "2026-12-10 1142 1on1-Nolan-Alex.md",
            "1on1-Nolan/Alex, Thu 10 Dec 2026.\n"
            "A2 Update Miro board. DONE: applied 10 Dec.\n"
            "```json\n"
            + json.dumps({
                "meeting": "2026-12-10 1142 1on1-Nolan-Alex",
                "title": "1on1-Nolan/Alex",
                "date": "2026-12-10",
                "items": [
                    {
                        "id": "A1",
                        "group": "you",
                        "owner": "Alex",
                        "action": "confirm platform team contact for Nolan",
                        "due": "2026-12-16",
                        "evidence": {"quote": "I will confirm by Wednesday"},
                        "execution": {"state": "proposed"},
                    },
                    {
                        "id": "A2",
                        "group": "you",
                        "owner": "Alex",
                        "action": "update Miro board",
                        "due": "not stated",
                        "execution": {"state": "proposed"},
                    },
                    {
                        "id": "A3",
                        "group": "you",
                        "owner": "Alex",
                        "action": "review core-lib#27069 PR comments",
                        "due": "2026-12-15",
                        "execution": {"state": "proposed"},
                    },
                    {
                        "id": "A6",
                        "group": "others",
                        "owner": "Nolan Brook",
                        "action": "send orchestrator scope doc to Alex",
                        "due": "2026-12-14",
                        "move": "leave",
                        "execution": {"state": "proposed"},
                    },
                    {
                        "id": "A7",
                        "group": "others",
                        "owner": "Nolan Brook",
                        "action": "handled in update",
                        "due": "2026-12-14",
                        "move": "leave",
                        "execution": {"state": "proposed"},
                    },
                ],
            })
            + "\n```\n\n## Update 14:00 (Aside)\n- A7 DONE: closed in DM.\n",
        )

        # Unprocessed Daily transcript (PR-only next step -> surfaces transcript check item!)
        self._write_hex_meeting(
            "2026-12-14 0900 Daily.md",
            "# Daily\n\n## Summary\n\nYou canceled today's Testcing. Mira and Nolan agreed on a review handoff for Dominic's PR.\n\n"
            "### Next Steps\n"
            "- (You) Re-review those two PRs when tagged. [decided @12:50]\n\n"
            "## Transcript\n\n**You** · 01:00\nGood morning everyone.\n",
        )
        # Unprocessed huddle with real commitment timeline + transcript promise
        self._write_hex_meeting(
            "2026-12-11 0908 Slack huddle call.md",
            "# Huddle\n\n### Next Steps\n"
            "- (You) DM Felix the handover before leaving Friday. [decided @39:25]\n\n"
            "## Transcript\n\n**You** · 05:00\nI will send the updated roadmap to Morgan tomorrow.\n",
        )

        self.one_on_one_file.parent.mkdir(parents=True, exist_ok=True)
        self.one_on_one_file.write_text(
            json.dumps({"start": "2026-12-01T14:18:00+00:00", "finish": "2026-12-01T14:24:00+00:00", "code": 0}) + "\n",
            encoding="utf-8",
        )

        self._write_brief([
            {
                "id": "w1",
                "ts": "2026-12-15T09:05:00+01:00",
                "agent": "Aside",
                "done": "Replied in Morgan's INC-100 thread about staging DB.",
                "link": "https://example.slack.com/archives/C1/p1",
                "people": ["Morgan"],
            },
            {
                "id": "w-pr-noise",
                "ts": "2026-12-15T09:10:00+01:00",
                "agent": "bb · Claude",
                "done": "Posted 5 inline review comments on Nolan's core-lib PR #27069.",
                "link": "https://github.com/acme-org/core-lib/pull/27069",
                "people": ["Nolan"],
            },
            {
                "id": "p1",
                "ts": "2026-12-15T08:45:00+01:00",
                "agent": "Aside",
                "done": "Sent Robin the approved reply and comparison PDF.",
                "link": "https://mail.google.com/mail/u/1/#all/abc",
                "people": ["Robin"],
            },
        ])

        self.slack_file.parent.mkdir(parents=True, exist_ok=True)
        self.slack_file.write_text(json.dumps({
            "updatedAt": "2026-12-15T09:20:00+01:00",
            "waitingOn": [
                {
                    "id": "fu-cache-1",
                    "person": "Morgan",
                    "summary": "Confirm January 1:1 cadence",
                    "timing": "Asked 14 Dec",
                    "urgency": "high",
                },
                {
                    "id": "fu-cache-pr",
                    "person": "Felix",
                    "summary": "TRA#4170 PR open REVIEW_REQUIRED",
                },
            ],
            "commitments": [
                {
                    "id": "com-slack-1",
                    "title": "Share ABC Q1 plan in #team-alpha",
                    "due": "2026-12-15",
                    "source": "Slack",
                }
            ],
            "actionItems": [
                {
                    "id": "sl-1",
                    "scope": "work",
                    "source": "Slack",
                    "title": "Reply to Morgan on INC-100 staging DB",
                    "age": "14m",
                    "kind": "reply",
                    "prefill": "Draft reply to Morgan on INC-100 staging DB",
                },
                {
                    "id": "sl-pr",
                    "scope": "work",
                    "source": "Slack",
                    "title": "Review core-lib#27069",
                    "age": "5m",
                    "kind": "reply",
                },
            ],
        }), encoding="utf-8")

        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [{
                "id": "rem:w1",
                "title": "Nolan 1:1: ABC-4636 is now in Harness Next",
                "source": "1:1 Nolan",
                "timeline": "Due 17 Dec",
                "timelineKind": "soon",
                "quote": None,
                "prefill": "Review work reminder: Nolan 1:1: ABC-4636 is now in Harness Next",
                "sessionId": None,
                "ts": FIXED_NOW.timestamp() + 86400 * 2,
            }],
            "oneOnOneReminders": {"Nolan": ["Nolan 1:1: ABC-4636 is now in Harness Next"]},
            "personal": [{
                "id": "due:r1",
                "source": "Due",
                "title": "Lanka trip: Pre-schedule Jan bills",
                "age": "18:00",
                "kind": "due",
                "prefill": "Review reminder: Lanka trip: Pre-schedule Jan bills",
                "url": None,
                "sessionId": None,
                "ts": FIXED_NOW.timestamp() + 3600,
            }],
            "count": 2,
        })
        sessions_mock = AsyncMock(return_value={
            "items": [
                {
                    "id": "sess-work-1",
                    "title": "Draft handover note for Abc Team",
                    "status": "suspended",
                    "suspensionKind": "approval",
                    "unread": True,
                    "archived": False,
                    "mtime": FIXED_NOW.timestamp() - 120,
                },
                {
                    "id": "sess-pr-noise",
                    "title": "Run pr-review-sweep on core-lib#27069",
                    "status": "waiting",
                    "unread": True,
                    "archived": False,
                    "mtime": FIXED_NOW.timestamp() - 60,
                },
            ],
        })

        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            async with support.api_client() as client:
                with patch.object(home_snapshot.store, "_list_sessions_fn", sessions_mock):
                    refreshed = await client.post("/api/home-snapshot/refresh?scope=work")
                    self.assertEqual(refreshed.status_code, 200)
                    body = refreshed.json()
                raw_json = json.dumps(body)

                # Hard guarantee: ZERO PR review details anywhere in snapshot output
                self.assertNotIn("githubPrs", body["sources"])
                self.assertNotIn("pr", body["counts"])
                for forbidden in ("core-lib#", "acme-app#", "TRA#", "REVIEW_REQUIRED", "pr-review-sweep", "27069"):
                    self.assertNotIn(forbidden, raw_json)

                # Pillar 1: Follow-ups (ledger + cache + non-1:1 Hex others, excluding PR, 1:1 archives & DONE overrides)
                fu_people = [f["person"] for f in body["followups"]]
                self.assertIn("Morgan", fu_people)
                self.assertIn("Selma", fu_people)
                self.assertIn("Arlo", fu_people)
                self.assertIn("Nolan", fu_people)
                self.assertFalse(any("handled in update" in f["summary"] for f in body["followups"]))
                # 1on1-* action-report archive items must NOT pollute daily Follow-ups
                self.assertFalse(any("send orchestrator scope doc" in f["summary"].lower() for f in body["followups"]))
                self.assertFalse(any(f["id"].startswith("hex-oth:") and "1on1" in f["id"].lower() for f in body["followups"]))
                anil_fu = next(f for f in body["followups"] if f["person"] == "Arlo")
                self.assertTrue(anil_fu["nudged"])
                self.assertEqual(anil_fu["nudgedLabel"], "Nudged W50")
                self.assertIn("checkmark", anil_fu["summary"])

                # Pillar 2: Commitments & Timelines (Hex you, unprocessed meetings, reminders, Slack, Chat)
                com_titles = [c["title"] for c in body["commitments"]]
                self.assertTrue(any("Share ABC Q1 plan" in t for t in com_titles))
                self.assertTrue(any("Confirm platform team contact" in t for t in com_titles))
                self.assertTrue(any("DM Felix the handover" in t for t in com_titles))
                self.assertFalse(any("not extracted yet" in t for t in com_titles))
                self.assertFalse(any(c["id"].endswith(":unprocessed") for c in body["commitments"]))
                self.assertTrue(any("Draft handover note for Abc Team" in t for t in com_titles))
                self.assertFalse(any("update Miro board" in t for t in com_titles))

                # Pillar 3: Slack actions
                self.assertEqual(len(body["slackActions"]), 1)
                self.assertEqual(body["slackActions"][0]["title"], "Reply to Morgan on INC-100 staging DB")
                self.assertEqual(body["slackMeta"]["lastSweep"], "15 Dec 09:20")

                # Pillar 4: 1:1 Prep (with Emil marked away)
                emil = next(o for o in body["oneOnOnes"] if o["person"] == "Emil")
                self.assertEqual(emil["away"], "Away until 15 Jan")
                nolan = next(o for o in body["oneOnOnes"] if o["person"] == "Nolan")
                self.assertGreaterEqual(nolan["openItems"], 2)
                self.assertEqual(nolan["prefill"], "/one-on-one-prep Nolan")
                self.assertEqual(body["oneOnOneLastRun"], "2026-12-01T14:24:00+00:00")

                # Today's log (done / dailySummary) is no longer emitted in Work or Personal snapshots
                self.assertNotIn("done", body)
                self.assertNotIn("dailySummary", body)
                self.assertNotIn("brief", body["counts"])
                self.assertNotIn("done", body["counts"])

                # Atomic 0o600 cache file written
                self.assertTrue(self.snapshot_file.is_file())
                self.assertEqual(stat.S_IMODE(self.snapshot_file.stat().st_mode), 0o600)

                # Personal scope stays completely separate from Work, with no log fields
                personal = await client.get("/api/home-snapshot?scope=personal")
                self.assertEqual(personal.status_code, 200)
                pbody = personal.json()
                self.assertEqual([t["source"] for t in pbody["needsMe"]], ["Due"])
                self.assertEqual(pbody["overdue"], [])
                self.assertNotIn("done", pbody)
                self.assertNotIn("work", pbody["scopes"])

    async def test_invalid_scope_rejected_with_400(self):
        async with support.api_client() as client:
            for method, path in (("GET", "/api/home-snapshot?scope=invalid"),
                                 ("POST", "/api/home-snapshot/refresh?scope=other"),
                                 ("POST", "/api/home-snapshot/dismiss?scope=invalid"),
                                 ("DELETE", "/api/home-snapshot/dismiss?scope=invalid")):
                response = await client.request(method, path, json={"id": "x"})
                self.assertEqual(response.status_code, 400)

    async def test_get_returns_immediately_on_missing_or_stale_cache_and_refreshes_in_background(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_collect(**_kwargs):
            started.set()
            await release.wait()
            snap = home_snapshot._empty_snapshot(FIXED_NOW, stale=False, refreshing=False)
            snap["generatedAt"] = FIXED_NOW.isoformat(timespec="seconds")
            snap["generatedAtEpoch"] = FIXED_NOW.timestamp()
            return snap

        with patch.object(home_snapshot, "collect_snapshot", side_effect=slow_collect) as collector:
            async with support.api_client() as client:
                first = await asyncio.wait_for(client.get("/api/home-snapshot?scope=work"), timeout=1.0)
                self.assertEqual(first.status_code, 200)
                data = first.json()
                self.assertTrue(data["stale"])
                self.assertTrue(data["refreshing"])
                self.assertEqual(data["followups"], [])

                await asyncio.wait_for(started.wait(), timeout=1.0)
                second = await asyncio.wait_for(client.get("/api/home-snapshot?scope=work"), timeout=1.0)
                self.assertEqual(second.status_code, 200)
                self.assertTrue(second.json()["refreshing"])
                self.assertEqual(collector.call_count, 1)

                release.set()
                await asyncio.wait_for(home_snapshot.store._refresh_task, timeout=2.0)

                fresh = await client.get("/api/home-snapshot?scope=work")
                self.assertEqual(fresh.status_code, 200)
                self.assertFalse(fresh.json()["stale"])
                self.assertFalse(fresh.json()["refreshing"])

    async def test_graceful_degradation_when_sources_fail_or_time_out(self):
        self._write_brief([
            {
                "id": "ok1",
                "ts": "2026-12-15T09:00:00+01:00",
                "agent": "Aside",
                "done": "Aligned Q1 roadmap with Morgan.",
                "people": ["Morgan"],
            },
        ])
        self.slack_file.parent.mkdir(parents=True, exist_ok=True)
        self.slack_file.write_text("{broken json", encoding="utf-8")

        async def exploding_reports(*_args, **_kwargs):
            raise RuntimeError("hex boom")

        async def hanging_reminders(*_args, **_kwargs):
            await asyncio.sleep(10)
            return {"ok": True, "workCommitments": [], "oneOnOneReminders": {}, "personal": [], "count": 0}

        with patch.object(home_snapshot, "collect_hex_reports", side_effect=exploding_reports), \
                patch.object(home_snapshot, "collect_reminders", side_effect=hanging_reminders), \
                patch.object(config, "HOME_SNAPSHOT_SOURCE_TIMEOUT", 0.05):
            snap = await home_snapshot.collect_snapshot(now_dt=FIXED_NOW, timeout=0.05)

        self.assertTrue(snap["sources"]["basalBrief"]["ok"])
        self.assertEqual(snap["sources"]["basalBrief"]["count"], 1)
        self.assertFalse(snap["sources"]["hexReports"]["ok"])
        self.assertFalse(snap["sources"]["reminders"]["ok"])
        self.assertEqual(snap["sources"]["reminders"]["reason"], "timeout")
        self.assertFalse(snap["sources"]["slackCache"]["ok"])
        self.assertNotIn("done", snap["scopes"]["work"])
        self.assertNotIn("dailySummary", snap["scopes"]["work"])
        self.assertNotIn("done", snap["scopes"]["personal"])
        self.assertEqual(snap["scopes"]["work"]["followups"], [])

    async def test_reminders_split_work_commitments_1on1s_and_personal_due(self):
        async def fake_cmd(cmd, _timeout):
            if "overdue" in cmd:
                return [{
                    "id": "ov1",
                    "title": "ABC-5061: check Sel and Mira updated their Backlog tickets",
                    "listName": "Reminders",
                    "notes": "HANDOFF:\nagent: aside\naction: nudge",
                    "dueDate": "2026-12-14T09:00:00+01:00",
                    "isCompleted": False,
                }], None
            if "today" in cmd:
                return [
                    {
                        "id": "t1",
                        "title": "Pill",
                        "listName": "Reminders",
                        "dueDate": "2026-12-15T22:00:00Z",
                        "dueDateIsAllDay": False,
                        "isCompleted": False,
                    },
                    {
                        "id": "t2",
                        "title": "Done task",
                        "listName": "Reminders",
                        "isCompleted": True,
                    },
                ], None
            # week
            return [
                {
                    "id": "w1",
                    "title": "Lanka trip: Set work out-of-office & finish team handover",
                    "listName": "Reminders",
                    "notes": "Wrap up Abc Team handover before Thursday evening.",
                    "dueDate": "2026-12-16T09:00:00Z",
                    "isCompleted": False,
                },
                {
                    "id": "w2",
                    "title": "Nolan 1:1: ABC-4636 is now in Harness Next",
                    "listName": "Reminders",
                    "dueDate": "2026-12-17T10:00:00Z",
                    "isCompleted": False,
                },
                {
                    "id": "w-personal",
                    "title": "Call home",
                    "listName": "Relationships",
                    "dueDate": "2026-12-17T16:00:00Z",
                    "isCompleted": False,
                },
            ], None

        with patch.object(home_snapshot, "_resolve_binary", side_effect=lambda c: c[0]), \
                patch.object(home_snapshot, "_run_json_cmd", side_effect=fake_cmd):
            rem = await home_snapshot.collect_reminders(FIXED_NOW)

        self.assertTrue(rem["ok"])
        work_titles = [c["title"] for c in rem["workCommitments"]]
        # 1:1 agenda reminder ("Nolan 1:1: ...") stays in oneOnOneReminders, NOT workCommitments
        self.assertEqual(len(work_titles), 2)
        self.assertEqual(rem["workCommitments"][0]["timeline"], "Overdue · 14 Dec")
        self.assertIn("Lanka trip: Set work out-of-office & finish team handover", work_titles)
        self.assertFalse(any("Nolan 1:1:" in t for t in work_titles))
        self.assertIn("Nolan", rem["oneOnOneReminders"])
        # Daily routine "Pill" folds into personalRoutines; 72h upcoming "Call home" moves to personalComingUp
        self.assertEqual([p["title"] for p in rem["personal"]], [])
        self.assertEqual([p["title"] for p in rem["personalRoutines"]], ["Pill"])
        self.assertEqual([p["title"] for p in rem["personalComingUp"]], ["Call home"])

    async def test_personal_splits_overdue_by_calendar_day_and_local_time_with_zero_done_today(self):
        # FIXED_NOW is 2026-12-15 09:30 +01:00
        async def fake_cmd(cmd, _timeout):
            if "overdue" in cmd:
                return [{
                    "id": "ov-day",
                    "title": "Pay internet bill",
                    "listName": "Reminders",
                    "dueDate": "2026-12-14T18:00:00+01:00",
                    "dueDateIsAllDay": False,
                    "isCompleted": False,
                }], None
            if "today" in cmd:
                return [
                    {
                        "id": "ov-time",
                        "title": "Rug return label",
                        "listName": "Reminders",
                        "dueDate": "2026-12-15T09:00:00+01:00",  # 30m earlier today -> Overdue!
                        "dueDateIsAllDay": False,
                        "isCompleted": False,
                    },
                    {
                        "id": "later-today",
                        "title": "Pack Lankan SIM",
                        "listName": "Reminders",
                        "dueDate": "2026-12-15T18:00:00+01:00",
                        "dueDateIsAllDay": False,
                        "isCompleted": False,
                    },
                    {
                        "id": "allday-today",
                        "title": "Check pharmacy hours",
                        "listName": "Reminders",
                        "dueDate": "2026-12-15T00:00:00+01:00",
                        "dueDateIsAllDay": True,
                        "isCompleted": False,
                    },
                ], None
            return [], None

        # Even if yesterday or today personal brief entries exist, Personal has ZERO Done today
        self._write_brief([
            {
                "id": "p-yest",
                "ts": "2026-12-14T20:00:00+01:00",
                "agent": "Aside",
                "done": "Booked airport taxi with Jordan.",
                "people": ["Jordan"],
            },
            {
                "id": "p-today",
                "ts": "2026-12-15T08:00:00+01:00",
                "agent": "Aside",
                "done": "Confirmed packing list.",
                "people": ["Nithya"],
            },
        ])

        with patch.object(home_snapshot, "_resolve_binary", side_effect=lambda c: c[0]), \
                patch.object(home_snapshot, "_run_json_cmd", side_effect=fake_cmd):
            snap = await home_snapshot.collect_snapshot(now_dt=FIXED_NOW)

        personal = snap["scopes"]["personal"]
        self.assertEqual(personal.get("done", []), [])
        self.assertNotIn("recentBrief", personal)
        self.assertEqual(
            [(item["title"], item["age"]) for item in personal["overdue"]],
            [
                ("Pay internet bill", "Overdue · 14 Dec"),
                ("Rug return label", "Overdue · 09:00"),
            ],
        )
        self.assertEqual(
            [(item["title"], item["age"]) for item in personal["needsMe"]],
            [
                ("Check pharmacy hours", "Today"),
                ("Pack Lankan SIM", "18:00"),
            ],
        )
        self.assertEqual(personal["counts"]["overdue"], 2)
        self.assertEqual(personal["counts"]["needsMe"], 2)

    async def test_work_snapshot_omits_todays_log_and_daily_summary(self):
        self._write_brief([
            {
                "id": "b-today",
                "ts": "2026-12-15T09:05:00+01:00",
                "agent": "Aside",
                "done": "Today work item with Morgan.",
                "people": ["Morgan"],
            },
        ])
        self._write_hex_meeting(
            "2026-12-15 Daily.md",
            "---\ndate: 2026-12-15\n---\n\n# Daily\n\n## Summary\n\nAligned Lanka trip handover.\n",
        )
        reminders_mock = AsyncMock(return_value={
            "ok": True, "workCommitments": [], "oneOnOneReminders": {}, "personal": [], "count": 0,
        })
        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            snap_today = await home_snapshot.collect_snapshot(now_dt=FIXED_NOW)

        work = snap_today["scopes"]["work"]
        self.assertNotIn("done", work)
        self.assertNotIn("recentBrief", work)
        self.assertNotIn("dailySummary", work)
        # alex-brief still collects 14-day entries for completion cross-checking
        self.assertTrue(snap_today["sources"]["basalBrief"]["ok"])
        self.assertEqual(snap_today["sources"]["basalBrief"]["count"], 1)

    async def test_commitments_prioritize_due_today_recent_overdue_and_upcoming_over_stale_daily_remarks(self):
        self._write_hex_report(
            "2026-12-08 0930 Daily.md",
            "```json\n"
            + json.dumps({
                "meeting": "2026-12-08 0930 Daily",
                "title": "Daily",
                "date": "2026-12-08",
                "items": [
                    {
                        "id": "A1",
                        "group": "you",
                        "owner": "Alex",
                        "action": "Short chat with mira after the daily to check status",
                        "due": "2026-12-08",
                        "execution": {"state": "proposed"},
                    },
                    {
                        "id": "A2",
                        "group": "you",
                        "owner": "Alex",
                        "action": "Discuss organizational changes with Arlo in today's one-on-one",
                        "due": "2026-12-08",
                        "execution": {"state": "proposed"},
                    },
                    {
                        "id": "A3",
                        "group": "you",
                        "owner": "Alex",
                        "action": "Review ABC metrics sheet with Felix",
                        "due": "2026-12-08",
                        "execution": {"state": "proposed"},
                    },
                ],
            })
            + "\n```\n",
        )
        self._write_hex_report(
            "2026-12-14 0930 Daily.md",
            "```json\n"
            + json.dumps({
                "meeting": "2026-12-14 0930 Daily",
                "title": "Daily",
                "date": "2026-12-14",
                "items": [
                    {
                        "id": "B1",
                        "group": "you",
                        "owner": "Alex",
                        "action": "Send Lanka trip handover to Felix",
                        "due": "2026-12-16",
                        "execution": {"state": "proposed"},
                    },
                    {
                        "id": "B2",
                        "group": "you",
                        "owner": "Alex",
                        "action": "Follow up with Morgan on Q1 roadmap",
                        "due": "2026-12-18",
                        "execution": {"state": "proposed"},
                    },
                    {
                        "id": "B3",
                        "group": "you",
                        "owner": "Alex",
                        "action": "Confirm ABC staging freeze window",
                        "due": "2026-12-14",
                        "execution": {"state": "proposed"},
                    },
                    {
                        "id": "B4",
                        "group": "you",
                        "owner": "Alex",
                        "action": "Share Q1 headcount note with Arlo",
                        "due": "2026-12-15",
                        "execution": {"state": "proposed"},
                    },
                ],
            })
            + "\n```\n",
        )
        reminders_mock = AsyncMock(return_value={
            "ok": True, "workCommitments": [], "oneOnOneReminders": {}, "personal": [], "count": 0,
        })
        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            snap = await home_snapshot.collect_snapshot(now_dt=FIXED_NOW)

        commitments = snap["scopes"]["work"]["commitments"]
        titles = [c["title"] for c in commitments]
        # Generic same-day daily remarks > 5 days old are aged out completely
        self.assertFalse(any("after the daily" in t for t in titles))
        self.assertFalse(any("today's one-on-one" in t for t in titles))
        # Exact priority order: Due today -> Recent overdue (<=3d) -> Due <=48h -> Due this week -> Stale overdue
        self.assertEqual(titles, [
            "Share Q1 headcount note with Arlo",
            "Confirm ABC staging freeze window",
            "Send Lanka trip handover to Felix",
            "Follow up with Morgan on Q1 roadmap",
            "Review ABC metrics sheet with Felix",
        ])
        # Every overdue badge carries an exact date (never bare "Overdue")
        overdue_badges = [c["timeline"] for c in commitments if c["timelineKind"] == "overdue"]
        self.assertEqual(overdue_badges, ["Overdue · 14 Dec", "Overdue · 8 Dec"])

    async def test_one_on_one_open_counts_use_only_latest_report_and_deduplicate(self):
        # Historical November + earlier December reports for Nolan MUST NOT inflate the count
        self._write_hex_report(
            "2026-11-24 1100 1on1-Nolan-Alex.md",
            "```json\n"
            + json.dumps({
                "meeting": "2026-11-24 1100 1on1-Nolan-Alex",
                "title": "1on1-Nolan/Alex",
                "date": "2026-11-24",
                "items": [
                    {"id": "N1", "group": "you", "owner": "Alex", "action": "Old November item 1", "execution": {"state": "proposed"}},
                    {"id": "N2", "group": "you", "owner": "Alex", "action": "Old November item 2", "execution": {"state": "proposed"}},
                    {"id": "N3", "group": "you", "owner": "Alex", "action": "Old November item 3", "execution": {"state": "proposed"}},
                ],
            })
            + "\n```\n",
        )
        self._write_hex_report(
            "2026-12-03 1100 1on1-Nolan-Alex.md",
            "```json\n"
            + json.dumps({
                "meeting": "2026-12-03 1100 1on1-Nolan-Alex",
                "title": "1on1-Nolan/Alex",
                "date": "2026-12-03",
                "items": [
                    {"id": "D1", "group": "you", "owner": "Alex", "action": "Old early Dec item 1", "execution": {"state": "proposed"}},
                    {"id": "D2", "group": "you", "owner": "Alex", "action": "Old early Dec item 2", "execution": {"state": "proposed"}},
                ],
            })
            + "\n```\n",
        )
        self._write_hex_report(
            "2026-12-10 1100 1on1-Nolan-Alex.md",
            "```json\n"
            + json.dumps({
                "meeting": "2026-12-10 1100 1on1-Nolan-Alex",
                "title": "1on1-Nolan/Alex",
                "date": "2026-12-10",
                "items": [
                    {"id": "L1", "group": "you", "owner": "Alex", "action": "Check Harness Next rollout status", "execution": {"state": "proposed"}},
                    {"id": "L2", "group": "others", "owner": "Nolan", "action": "Share flaky test summary before Friday", "execution": {"state": "proposed"}},
                ],
            })
            + "\n```\n",
        )
        self._write_ledger(
            "# Slack sweep ledger\n\n"
            "## Waiting on someone\n"
            "- Nolan DM: Share flaky test summary before Friday.\n"
            "- Nolan: Confirm January holiday coverage.\n"
            "- Emil: Check old backlog item.\n\n"
            "## Away\n"
            "- Emil: vacation 2026-12-07 to 2027-01-15.\n"
        )
        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [],
            "oneOnOneReminders": {
                "Nolan": [
                    "Nolan 1:1: Check Harness Next rollout status",  # duplicates latest report
                    "Nolan 1:1: Discuss Q1 guild goals",           # distinct new item
                ],
            },
            "personal": [],
            "count": 0,
        })
        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            snap = await home_snapshot.collect_snapshot(now_dt=FIXED_NOW)

        work = snap["scopes"]["work"]
        nolan = next(o for o in work["oneOnOnes"] if o["person"] == "Nolan")
        # 2 from latest report (2026-12-10) + 1 distinct ledger waiting + 1 distinct 1:1 reminder = 4 (NOT 9!)
        self.assertEqual(nolan["openItems"], 4)
        self.assertEqual(nolan["lastDate"], "10 Dec")

        # Away colleague Emil deprioritized to the tail and excluded from active follow-up counts
        self.assertEqual(work["oneOnOnes"][-1]["person"], "Emil")
        self.assertEqual(work["oneOnOnes"][-1]["away"], "Away until 15 Jan")
        self.assertEqual(work["counts"]["followups"], 2)  # Only Nolan's 2 ledger items, not Emil's

    async def test_dismiss_and_undo_endpoints_persist_and_filter_snapshot(self):
        self._write_ledger(
            "# Slack sweep ledger\n\n"
            "## Waiting on someone\n"
            "- Sel DM: Confirm checkout test plan.\n"
            "- Mira: Send release checklist.\n"
        )
        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [],
            "oneOnOneReminders": {},
            "personal": [{
                "id": "due:p1",
                "source": "Due",
                "title": "Buy SIM card",
                "age": "Overdue · 14 Dec",
                "kind": "due",
                "overdue": True,
                "prefill": "Review reminder: Buy SIM card",
                "url": None,
                "sessionId": None,
                "ts": FIXED_NOW.timestamp() - 86400,
            }],
            "count": 1,
        })

        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            async with support.api_client() as client:
                with patch.object(home_snapshot.store, "_list_sessions_fn", AsyncMock(return_value={"items": []})):
                    refreshed = await client.post("/api/home-snapshot/refresh?scope=work")
                    self.assertEqual(refreshed.status_code, 200)
                    initial_fus = refreshed.json()["followups"]
                    self.assertEqual(len(initial_fus), 2)
                    dismiss_id = initial_fus[0]["id"]

                    # Invalid payload returns 400
                    bad = await client.post("/api/home-snapshot/dismiss?scope=work", json={"id": ""})
                    self.assertEqual(bad.status_code, 400)

                    # POST dismiss hides item immediately and persists with 0o600
                    dismissed = await client.post("/api/home-snapshot/dismiss?scope=work", json={"id": dismiss_id})
                    self.assertEqual(dismissed.status_code, 200)
                    self.assertTrue(self.dismissed_file.is_file())
                    self.assertEqual(stat.S_IMODE(self.dismissed_file.stat().st_mode), 0o600)
                    self.assertNotIn(dismiss_id, [f["id"] for f in dismissed.json()["followups"]])
                    self.assertEqual(dismissed.json()["counts"]["followups"], 1)

                    # GET and POST /refresh keep dismissed item hidden
                    fetched = await client.get("/api/home-snapshot?scope=work")
                    self.assertNotIn(dismiss_id, [f["id"] for f in fetched.json()["followups"]])
                    after_refresh = await client.post("/api/home-snapshot/refresh?scope=work")
                    self.assertNotIn(dismiss_id, [f["id"] for f in after_refresh.json()["followups"]])

                    # DELETE with id restores it cleanly (Undo)
                    restored = await client.request("DELETE", "/api/home-snapshot/dismiss?scope=work", json={"id": dismiss_id})
                    self.assertEqual(restored.status_code, 200)
                    self.assertIn(dismiss_id, [f["id"] for f in restored.json()["followups"]])
                    self.assertEqual(restored.json()["counts"]["followups"], 2)

                    # Dismiss a personal overdue item and clear with {"all": true}
                    p_dismiss = await client.post("/api/home-snapshot/dismiss?scope=personal", json={"id": "due:p1"})
                    self.assertEqual(p_dismiss.status_code, 200)
                    self.assertEqual(p_dismiss.json()["overdue"], [])

                    cleared = await client.request("DELETE", "/api/home-snapshot/dismiss?scope=personal", json={"all": True})
                    self.assertEqual(cleared.status_code, 200)
                    self.assertEqual([i["id"] for i in cleared.json()["overdue"]], ["due:p1"])

    async def test_brief_log_suppresses_completed_meeting_commitments_but_preserves_future_reminders(self):
        # Unprocessed meetings containing items Alex ALREADY completed in alex-brief
        self._write_hex_meeting(
            "2026-12-11 1102 Slack huddle call — 11-02 AM.md",
            "# Huddle\n\n### Next Steps\n"
            "- (You) Approve the Hrtool request once Mira submits it. [decided @04:10]\n",
        )
        self._write_hex_meeting(
            "2026-12-11 0908 Slack huddle call — 9-08 AM.md",
            "# Huddle\n\n### Next Steps\n"
            "- (You) DM Felix the handover before leaving Friday. [decided @12:00]\n",
        )
        self._write_hex_meeting(
            "2026-12-10 1109 Shobi X Arlo.md",
            "# Shobi X Arlo\n\n### Next Steps\n"
            "- (You) Tell Nolan that Arlo Kent Gale is prioritizing your backlog before vacation. [decided @05:00]\n"
            "- (You) Speak with Sel about the missing ticket details. [decided @08:00]\n",
        )
        # Afternoon meeting (14:59) that should NOT be suppressed by an earlier morning brief (10:37)
        self._write_hex_meeting(
            "2026-12-10 1459 Alex - Morgan.md",
            "# Alex - Morgan\n\n### Next Steps\n"
            "- (You) Continue the Toolster migration to GitHub Actions with Tony [decided @10:00]\n",
        )
        self._write_brief([
            {
                "id": "b-morning-toni",
                "ts": "2026-12-10T10:37:00+01:00",
                "agent": "Aside",
                "done": "Sent Toni thanks for approving TRA #4156, asked him to tell Toolster the workflow is live.",
                "people": ["Toni"],
            },
            {
                "id": "b-sel-tickets",
                "ts": "2026-12-14T09:00:00+01:00",
                "agent": "Aside",
                "done": "Sent DMs to Sel and Mira asking them to update their ABC Backlog tickets to the Notion ticket layout (ABC-5061).",
                "people": ["Sel", "Mira"],
            },
            {
                "id": "b-hrtool-felix",
                "ts": "2026-12-15T09:28:00+01:00",
                "agent": "Aside",
                "done": "Sent pre-vacation Slack DMs to Emil, Arlo, and Mira; scheduled Felix's DM for Thu 17 Dec 08:00 CET; reassigned ABC-5202 from Emil to Nolan; confirmed Mira's 18 Dec Hrtool vacation is already Accepted.",
                "people": ["Emil", "Arlo", "Mira", "Felix", "Nolan"],
            },
            {
                "id": "b-nolan-backlog",
                "ts": "2026-12-15T09:46:00+01:00",
                "agent": "bb · Claude",
                "done": "Sent Slack DM to Nolan Brook telling him Arlo is prioritizing your ABC backlog before your vacation.",
                "people": ["Nolan", "Arlo"],
            },
        ])

        future_reminders = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [
                {
                    "id": "rem:ooo",
                    "title": "Lanka trip: Set work out-of-office & finish team handover",
                    "source": "Reminder",
                    "timeline": "Due 16 Dec",
                    "timelineKind": "soon",
                    "quote": None,
                    "prefill": "Review reminder: Lanka trip OOO",
                    "sessionId": None,
                    "ts": dt.datetime(2026, 12, 16, 9, 0, tzinfo=FIXED_NOW.tzinfo).timestamp(),
                    "_dueDate": dt.date(2026, 12, 16),
                },
                {
                    "id": "rem:qe5061",
                    "title": "ABC-5061: check Sel and Mira updated their Backlog tickets, nudge whoever hasn't",
                    "source": "Reminder",
                    "timeline": "Due 16 Dec",
                    "timelineKind": "soon",
                    "quote": None,
                    "prefill": "Review reminder: ABC-5061",
                    "sessionId": None,
                    "ts": dt.datetime(2026, 12, 16, 9, 0, tzinfo=FIXED_NOW.tzinfo).timestamp(),
                    "_dueDate": dt.date(2026, 12, 16),
                },
            ],
            "oneOnOneReminders": {},
            "personal": [],
            "count": 2,
        })

        with patch.object(home_snapshot, "collect_reminders", future_reminders):
            snap = await home_snapshot.collect_snapshot(now_dt=FIXED_NOW)

        titles = [c["title"] for c in snap["scopes"]["work"]["commitments"]]
        # All 4 completed meeting/huddle items are suppressed
        self.assertFalse(any("Hrtool" in t for t in titles))
        self.assertFalse(any("DM Felix" in t for t in titles))
        self.assertFalse(any("prioritizing your backlog" in t for t in titles))
        self.assertFalse(any("missing ticket details" in t for t in titles))
        # Afternoon meeting after morning brief + both future-dated reminders STAY!
        # The afternoon meeting item is not suppressed by the morning brief; it is an undated
        # 10 Dec transcript item, so on 15 Dec the freshness pass retires it (rule c) instead.
        self.assertFalse(any("Toolster migration" in t for t in titles))
        aged = {e["title"]: e["rule"] for e in snap["freshness"]["expired"]}
        self.assertEqual(aged.get("Continue the Toolster migration to GitHub Actions with Tony"), "meeting-aged")
        self.assertIn("Lanka trip: Set work out-of-office & finish team handover", titles)
        self.assertIn("ABC-5061: check Sel and Mira updated their Backlog tickets, nudge whoever hasn't", titles)

    async def test_followup_24h_nudge_cooldown_and_ledger_closed_suppression(self):
        self._write_ledger(
            "# Slack sweep ledger\n"
            "Last sweep: 2026-12-11 07:45 CET.\n\n"
            "## Waiting on someone\n"
            "- Arlo: year-end review checkmark (C000TEST1 thread 1796208715.000100), promised 10 Dec; only \"seen\" so far.\n"
            "- Sel DM: said 10 Dec she'd get to ABC-4567 \"today\"; Jira still Review.\n"
            "- Nolan: XYZ-11761 a11y, said he'd raise it in 3 amigos this week; Backlog, no comments.\n"
            "- Mira: ABC-5015 follow-up on old ticket.\n\n"
            "## Closed this sweep\n"
            "- Mira ABC-5015 Closed.\n"
        )
        self._write_brief([
            {
                "id": "b-arlo-nudge",
                "ts": "2026-12-15T09:20:00+01:00",  # 10 min ago -> within 24h cooldown!
                "agent": "Aside",
                "done": "Sent a follow-up Slack DM to Arlo linking the 2 Dec year-end review post and asking him to add a checkmark once done.",
                "people": ["Arlo"],
            },
            {
                "id": "b-sel-old-nudge",
                "ts": "2026-12-13T08:00:00+01:00",  # >24h ago -> cooldown expired, must STAY!
                "agent": "Aside",
                "done": "Sent DM to Sel nudging on ABC-4567.",
                "people": ["Sel"],
            },
            {
                "id": "b-nolan-pr-comment",
                "ts": "2026-12-14T12:00:00+01:00",  # Within 24h, but pure PR review comment -> must NOT suppress XYZ-11761!
                "agent": "bb · Claude",
                "done": "Re-reviewed core-lib PR 27109 and posted 2 inline comments asking Nolan to run a11y specs.",
                "people": ["Nolan"],
            },
        ])
        reminders_mock = AsyncMock(return_value={
            "ok": True, "workCommitments": [], "oneOnOneReminders": {}, "personal": [], "count": 0,
        })
        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            snap = await home_snapshot.collect_snapshot(now_dt=FIXED_NOW)

        fus = snap["scopes"]["work"]["followups"]
        people_summaries = [(f["person"], f["summary"]) for f in fus]
        # Arlo nudged within 24h -> suppressed; Mira ABC-5015 in Closed this sweep -> suppressed
        self.assertFalse(any(p == "Arlo" for p, _ in people_summaries))
        self.assertFalse(any("ABC-5015" in s for _, s in people_summaries))
        # Selma (>24h ago) and Nolan (XYZ-11761 unaffected by PR review) -> STAY
        self.assertTrue(any(p == "Selma" and "ABC-4567" in s for p, s in people_summaries))
        self.assertTrue(any(p == "Nolan" and "XYZ-11761" in s for p, s in people_summaries))

    async def test_one_on_one_archive_and_agenda_reminders_excluded_from_daily_lists(self):
        self._write_hex_report(
            "2026-12-03_11-29-37_1on1-nolan-alex.md",
            "```json\n"
            + json.dumps({
                "meeting": "2026-12-03_11-29-37_1on1-nolan-alex",
                "title": "1on1-Nolan/Alex",
                "date": "2026-12-03",
                "items": [
                    {"id": "A10", "group": "others", "owner": "Nolan", "action": "Test Ticket Quality Agent", "due": "2026-12-09", "execution": {"state": "proposed"}},
                ],
            })
            + "\n```\n",
        )
        self._write_hex_report(
            "2026-12-07_11-42-31_1-on-1-selma-alex.md",
            "```json\n"
            + json.dumps({
                "meeting": "2026-12-07_11-42-31_1-on-1-selma-alex",
                "title": "1 on 1 Selma - Alex",
                "date": "2026-12-07",
                "items": [
                    {"id": "A3", "group": "others", "owner": "Selma", "action": "Share brainstorm with Nolan", "due": "2026-12-08", "execution": {"state": "proposed"}},
                ],
            })
            + "\n```\n",
        )

        async def fake_cmd(cmd, _timeout):
            if "week" in cmd:
                return [
                    {
                        "id": "r-1on1-1",
                        "title": "Nolan 1:1: ABC-4636 is now in Harness Next",
                        "listName": "Reminders",
                        "dueDate": "2026-12-17T09:00:00+01:00",
                        "isCompleted": False,
                    },
                    {
                        "id": "r-1on1-2",
                        "title": "1:1 Mira: review probation checkpoints",
                        "listName": "Reminders",
                        "dueDate": "2026-12-18T09:00:00+01:00",
                        "isCompleted": False,
                    },
                    {
                        "id": "r-real",
                        "title": "Lanka trip: Set work out-of-office & finish team handover",
                        "listName": "Reminders",
                        "dueDate": "2026-12-16T09:00:00+01:00",
                        "isCompleted": False,
                    },
                ], None
            return [], None

        with patch.object(home_snapshot, "_resolve_binary", side_effect=lambda c: c[0]), \
                patch.object(home_snapshot, "_run_json_cmd", side_effect=fake_cmd):
            snap = await home_snapshot.collect_snapshot(now_dt=FIXED_NOW)

        work = snap["scopes"]["work"]
        self.assertEqual(work["followups"], [])
        self.assertEqual([c["title"] for c in work["commitments"]], [
            "Lanka trip: Set work out-of-office & finish team handover",
        ])

    async def test_strict_within_and_cross_section_deduplication(self):
        self._write_ledger(
            "# Slack sweep ledger\n"
            "Last sweep: 2026-12-15 08:30 CET.\n\n"
            "## Waiting on someone\n"
            "- Sel DM (D000TEST1): said 10 Dec she'd get to ABC-4567 \"today\"; Jira still Review.\n"
            "- Mira: ABC-4873 KT with Felix Thu/Fri this week.\n"
            "- Arlo: review thread (C000TEST1 thread 1796208715.000100) Q1 budget sign-off.\n"
        )
        self.slack_file.parent.mkdir(parents=True, exist_ok=True)
        self.slack_file.write_text(json.dumps({
            "updatedAt": "2026-12-15T09:20:00+01:00",
            "actionItems": [
                {
                    "id": "sl-sel",
                    "scope": "work",
                    "title": "Selma waiting on ABC-4567 update",
                    "url": "https://example.slack.com/archives/D000TEST1/p1796889600000001",
                    "kind": "reply",
                },
                {
                    "id": "sl-sel-dup",
                    "scope": "work",
                    "title": "Sel ABC-4567 update needed",
                    "url": "https://example.slack.com/archives/D000TEST1/p1796889600000001",
                    "kind": "reply",
                },
                {
                    "id": "sl-arlo-thread",
                    "scope": "work",
                    "title": "Reply to Arlo on Q1 budget sign-off thread 1796208715.000100",
                    "kind": "reply",
                },
            ],
            "commitments": [
                {
                    "id": "com-mira-dup",
                    "title": "Mira ABC-4873 KT with Felix",
                    "due": "2026-12-16",
                    "source": "Slack",
                },
                {
                    "id": "com-distinct",
                    "title": "Selma ABC-5061 backlog layout check",
                    "due": "2026-12-16",
                    "source": "Slack",
                },
            ],
        }), encoding="utf-8")

        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [],
            "oneOnOneReminders": {},
            "personal": [
                {
                    "id": "due:leo-1",
                    "source": "Due",
                    "title": "[Leo] Deutsch test (Klassenarbeit), 16.12",
                    "age": "Overdue · 09:00",
                    "kind": "due",
                    "overdue": True,
                    "prefill": "Review reminder",
                    "url": None,
                    "sessionId": None,
                    "ts": FIXED_NOW.timestamp() - 1800,
                },
                {
                    "id": "due:leo-2",
                    "source": "Due",
                    "title": "[Leo] Deutsch test tomorrow: revise and pack bag",
                    "age": "19:00",
                    "kind": "due",
                    "overdue": False,
                    "prefill": "Review reminder",
                    "url": None,
                    "sessionId": None,
                    "ts": FIXED_NOW.timestamp() + 3600,
                },
                {
                    "id": "due:pill",
                    "source": "Due",
                    "title": "Pill",
                    "age": "23:00",
                    "kind": "due",
                    "overdue": False,
                    "prefill": "Review reminder",
                    "url": None,
                    "sessionId": None,
                    "ts": FIXED_NOW.timestamp() + 7200,
                },
            ],
            "count": 3,
        })
        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            snap = await home_snapshot.collect_snapshot(now_dt=FIXED_NOW)

        work = snap["scopes"]["work"]
        # Within Slack actions: duplicate URL collapsed -> 2 unique Slack actions (Selma ABC-4567 + Arlo thread)
        self.assertEqual(len(work["slackActions"]), 2)
        # Cross-section Slack > Follow-ups: Selma ABC-4567 and Arlo thread suppressed from Follow-ups; Mira ABC-4873 stays!
        self.assertEqual([f["person"] for f in work["followups"]], ["Mira"])
        # Cross-section Follow-ups > Commitments: Mira ABC-4873 suppressed from Commitments; distinct ABC-5061 stays!
        self.assertEqual([c["id"] for c in work["commitments"]], ["com-distinct"])

        # Personal Overdue > Needs me: duplicate Leo Deutsch test collapsed into Overdue only; Pill stays in Needs me!
        personal = snap["scopes"]["personal"]
        self.assertEqual([i["id"] for i in personal["overdue"]], ["due:leo-1"])
        self.assertEqual([i["id"] for i in personal["needsMe"]], ["due:pill"])

    async def test_applies_home_vetting_across_work_and_personal_with_conservative_guards(self):
        self.slack_file.parent.mkdir(parents=True, exist_ok=True)
        self.slack_file.write_text(json.dumps({
            "updatedAt": "2026-12-15T09:20:00+01:00",
            "waitingOn": [
                {"id": "fu-handled", "person": "Selma", "summary": "Confirm ABC-4567 rollout", "source": "Slack", "timing": "3d"},
                {"id": "fu-low-conf", "person": "Nolan", "summary": "Confirm staging runner ownership", "source": "Daily", "timing": "2d"},
                {"id": "fu-fp-mismatch", "person": "Mira", "summary": "Share updated ABC metrics deck", "source": "Slack", "timing": "1d"},
            ],
            "commitments": [
                {"id": "com-handled", "title": "Send Q1 hiring summary to Morgan", "source": "Slack", "due": "2026-12-14"},
            ],
            "actionItems": [
                {
                    "id": "slack-dm:D1:100.0",
                    "kind": "reply",
                    "title": "Felix: Did you approve the vacation handover?",
                    "url": "https://example.slack.com/archives/D1/p1000",
                    "ts": "2026-12-15T08:00:00+01:00",
                    "scope": "work",
                },
                {
                    "id": "slack-dm:D2:200.0",
                    "kind": "reply",
                    "title": "Arlo: Need sign-off on test environment budget",
                    "url": "https://example.slack.com/archives/D2/p2000",
                    "ts": "2026-12-15T08:30:00+01:00",
                    "scope": "work",
                },
            ],
        }), encoding="utf-8")

        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [
                {
                    "id": "rem:future-work",
                    "title": "Finalize Q1 ABC roadmap",
                    "source": "Reminder",
                    "timeline": "Due 18 Dec",
                    "timelineKind": "soon",
                    "quote": None,
                    "prefill": "Review reminder",
                    "sessionId": None,
                    "ts": FIXED_NOW.timestamp() + 3 * 86400,
                },
            ],
            "oneOnOneReminders": {},
            "personal": [
                {
                    "id": "due:past-concert",
                    "source": "Due",
                    "title": "Leo school concert",
                    "age": "Overdue · 10 Dec",
                    "kind": "due",
                    "overdue": True,
                    "prefill": "Review reminder",
                    "url": None,
                    "sessionId": None,
                    "ts": FIXED_NOW.timestamp() - 5 * 86400,
                },
                {
                    "id": "due:evening-pill",
                    "source": "Due",
                    "title": "Take evening pill",
                    "age": "19:00",
                    "kind": "due",
                    "overdue": False,
                    "prefill": "Review reminder",
                    "url": None,
                    "sessionId": None,
                    "ts": FIXED_NOW.timestamp() + 9 * 3600,
                },
                {
                    "id": "due:today-handled",
                    "source": "Due",
                    "title": "Pay INSURE24 invoice",
                    "age": "Today",
                    "kind": "due",
                    "overdue": False,
                    "prefill": "Review reminder",
                    "url": None,
                    "sessionId": None,
                    "ts": FIXED_NOW.timestamp() + 3600,
                },
            ],
            "count": 4,
        })

        # 1. Collect unvetted snapshot first to build matching fingerprints
        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            unvetted = await home_snapshot.collect_home_snapshot(now_dt=FIXED_NOW, apply_vetting=False)

        cands = {c["id"]: c for c in home_vetting.extract_candidates(unvetted)}
        self.vetting_file.parent.mkdir(parents=True, exist_ok=True)
        self.vetting_file.write_text(json.dumps({
            "version": 1,
            "promptVersion": 1,
            "model": "gemini-3.8-flash",
            "vettedAt": FIXED_NOW.isoformat(timespec="seconds"),
            "vettedAtEpoch": FIXED_NOW.timestamp(),
            "inputHash": "test-hash",
            "items": {
                # Work followup: high-confidence handled -> SUPPRESS
                "fu-handled": {
                    "fingerprint": cands["fu-handled"]["fingerprint"],
                    "decision": "handled",
                    "confidence": "high",
                    "reason": "Sent follow-up in Slack",
                    "evidence": "slackSentMessages 2026-12-15",
                },
                # Work followup: low confidence -> KEEP
                "fu-low-conf": {
                    "fingerprint": cands["fu-low-conf"]["fingerprint"],
                    "decision": "stale",
                    "confidence": "low",
                    "reason": "Uncertain",
                    "evidence": "none",
                },
                # Work followup: fingerprint mismatch -> KEEP
                "fu-fp-mismatch": {
                    "fingerprint": "deadbeef00000000",
                    "decision": "handled",
                    "confidence": "high",
                    "reason": "Old version handled",
                    "evidence": "alex-brief 2026-12-14",
                },
                # Work commitment: medium + concrete evidence -> SUPPRESS
                "com-handled": {
                    "fingerprint": cands["com-handled"]["fingerprint"],
                    "decision": "handled",
                    "confidence": "medium",
                    "reason": "Discussed in 1:1 with Morgan",
                    "evidence": "hexMeetings 2026-12-14",
                },
                # Work future reminder: "stale" MUST NOT suppress active future rem: -> KEEP
                "rem:future-work": {
                    "fingerprint": cands["rem:future-work"]["fingerprint"],
                    "decision": "stale",
                    "confidence": "high",
                    "reason": "Routine",
                    "evidence": "Daily 2026-12-13",
                },
                # Work slackAction: high-confidence handled -> SUPPRESS
                "slack-dm:D1:100.0": {
                    "fingerprint": cands["slack-dm:D1:100.0"]["fingerprint"],
                    "decision": "handled",
                    "confidence": "high",
                    "reason": "Approved in sent Slack message",
                    "evidence": "slackSentMessages 2026-12-15",
                },
                # Personal overdue past-event: high-confidence stale -> SUPPRESS
                "due:past-concert": {
                    "fingerprint": cands["due:past-concert"]["fingerprint"],
                    "decision": "stale",
                    "confidence": "high",
                    "reason": "Event date 10 Dec already passed",
                    "evidence": "event date 2026-12-10",
                },
                # Personal today timed reminder: "stale" MUST NOT suppress active today due: -> KEEP
                "due:evening-pill": {
                    "fingerprint": cands["due:evening-pill"]["fingerprint"],
                    "decision": "stale",
                    "confidence": "high",
                    "reason": "Routine reminder",
                    "evidence": "episodic 2026-12-14",
                },
                # Personal today reminder: high-confidence handled + concrete evidence -> SUPPRESS
                "due:today-handled": {
                    "fingerprint": cands["due:today-handled"]["fingerprint"],
                    "decision": "handled",
                    "confidence": "high",
                    "reason": "Completed in Apple Reminders",
                    "evidence": "completedReminders 2026-12-15",
                },
            },
        }), encoding="utf-8")

        # 2. Collect vetted snapshot (0 tokens, pure disk read)
        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            vetted = await home_snapshot.collect_home_snapshot(now_dt=FIXED_NOW, apply_vetting=True)

        work = vetted["scopes"]["work"]
        personal = vetted["scopes"]["personal"]

        # Work assertions
        self.assertEqual([f["id"] for f in work["followups"]], ["fu-fp-mismatch", "fu-low-conf"])
        self.assertEqual([c["id"] for c in work["commitments"]], ["rem:future-work"])
        self.assertEqual([s["id"] for s in work["slackActions"]], ["slack-dm:D2:200.0"])
        self.assertEqual(work["counts"]["followups"], 2)
        self.assertEqual(work["counts"]["commitments"], 1)
        self.assertEqual(work["counts"]["slack"], 1)
        self.assertEqual(work["counts"]["open"], 4)

        # Personal assertions
        self.assertEqual(personal["overdue"], [])
        self.assertEqual([i["id"] for i in personal["needsMe"]], ["due:evening-pill"])
        self.assertEqual([i["id"] for i in personal["todo"]], ["due:evening-pill"])
        self.assertEqual(personal["counts"]["overdue"], 0)
        self.assertEqual(personal["counts"]["needsMe"], 1)
        self.assertEqual(personal["counts"]["open"], 1)

        # Vetting audit metadata
        vmeta = vetted["vetting"]
        self.assertTrue(vmeta["ok"])
        self.assertEqual(vmeta["model"], "gemini-3.8-flash")
        self.assertEqual(vmeta["suppressedWork"], 3)
        self.assertEqual(vmeta["suppressedPersonal"], 2)
        self.assertEqual(len(vmeta["suppressed"]), 5)

    async def test_collect_reminders_falls_back_to_due_handoff_app_on_access_denied(self):
        self.reminders_app.mkdir(parents=True, exist_ok=True)
        captured_cmds: list[list[str]] = []
        created_out_paths: list[str] = []

        sample_rows = [
            {
                "id": "ek-work-ov",
                "list": "Reminders",
                "title": "ABC-5061: check Sel and Mira updated their Backlog tickets",
                "notes": "HANDOFF:\nagent: aside\naction: nudge",
                "due_iso": "2026-12-14T09:00:00+01:00",
                "due_date": "2026-12-14",
                "has_time": True,
                "is_recurring": False,
                "priority": 0,
                "is_overdue": True,
                "is_due_today": False,
                "url": None,
            },
            {
                "id": "ek-work-upcoming",
                "list": "Work",
                "title": "Lanka trip: Set work out-of-office & finish team handover",
                "notes": "Wrap up Abc Team handover",
                "due_iso": None,
                "due_date": "2026-12-16",
                "has_time": False,
                "is_recurring": False,
                "priority": 0,
                "is_overdue": False,
                "is_due_today": False,
                "url": None,
            },
            {
                "id": "ek-1on1",
                "list": "Work",
                "title": "Nolan 1:1: ABC-4636 is now in Harness Next",
                "notes": "",
                "due_iso": "2026-12-17T10:00:00+01:00",
                "due_date": "2026-12-17",
                "has_time": True,
                "is_recurring": False,
                "priority": 0,
                "is_overdue": False,
                "is_due_today": False,
                "url": None,
            },
            {
                "id": "ek-pers-ov",
                "list": "Reminders",
                "title": "Pay internet bill",
                "notes": "",
                "due_iso": "2026-12-14T18:00:00+01:00",
                "due_date": "2026-12-14",
                "has_time": True,
                "is_recurring": False,
                "priority": 0,
                "is_overdue": True,
                "is_due_today": False,
                "url": None,
            },
            {
                "id": "ek-pers-today",
                "list": "Reminders",
                "title": "Take evening pill",
                "notes": "",
                "due_iso": "2026-12-15T19:00:00+01:00",
                "due_date": "2026-12-15",
                "has_time": True,
                "is_recurring": True,
                "priority": 0,
                "is_overdue": False,
                "is_due_today": True,
                "url": None,
            },
            {
                "id": "ek-pers-today-allday",
                "list": "Reminders",
                "title": "Order birthday cake",
                "notes": "",
                "due_iso": None,
                "due_date": "2026-12-15",
                "has_time": False,
                "is_recurring": False,
                "priority": 0,
                "is_overdue": False,
                "is_due_today": True,
                "url": None,
            },
            {
                "id": "ek-pers-future",
                "list": "Relationships",
                "title": "Call home",
                "notes": "",
                "due_iso": "2026-12-18T16:00:00+01:00",
                "due_date": "2026-12-18",
                "has_time": True,
                "is_recurring": False,
                "priority": 0,
                "is_overdue": False,
                "is_due_today": False,
                "url": None,
            },
        ]

        class _FakeProc:
            def __init__(self, rc: int, stderr: bytes = b""):
                self.returncode = rc
                self._stderr = stderr

            async def communicate(self):
                return b"", self._stderr

            def kill(self):
                pass

            async def wait(self):
                return self.returncode

        async def fake_subproc(*cmd, **_kwargs):
            captured_cmds.append(list(cmd))
            if cmd[0] == "/usr/bin/open":
                out_idx = cmd.index("--out") + 1
                out_path = cmd[out_idx]
                created_out_paths.append(out_path)
                with open(out_path, "w", encoding="utf-8") as fh:
                    json.dump(sample_rows, fh)
                return _FakeProc(0)
            return _FakeProc(1, b"Reminders access denied\n")

        with patch.object(home_snapshot, "_resolve_binary", side_effect=lambda c: c[0]), \
                patch.object(home_snapshot.asyncio, "create_subprocess_exec", side_effect=fake_subproc):
            rem = await home_snapshot.collect_reminders(FIXED_NOW)

        self.assertTrue(rem["ok"])
        open_cmds = [c for c in captured_cmds if c and c[0] == "/usr/bin/open"]
        self.assertEqual(len(open_cmds), 1)
        open_cmd = open_cmds[0]
        self.assertEqual(open_cmd[:6], ["/usr/bin/open", "-g", "-W", "-n", "-a", str(self.reminders_app)])
        self.assertEqual(open_cmd[6:8], ["--args", "--out"])
        self.assertEqual(open_cmd[9:], ["list", "--days", "30", "--all-lists", "--all-due"])
        # Temp output file must be cleaned up in finally
        self.assertEqual(len(created_out_paths), 1)
        self.assertFalse(Path(created_out_paths[0]).exists())

        # Work commitments parsed identically to remindctl
        by_id = {c["id"]: c for c in rem["workCommitments"]}
        self.assertEqual(set(by_id.keys()), {"rem:ek-work-ov", "rem:ek-work-upcoming"})
        self.assertEqual(by_id["rem:ek-work-ov"]["timeline"], "Overdue · 14 Dec")
        self.assertEqual(by_id["rem:ek-work-ov"]["timelineKind"], "overdue")
        self.assertEqual(by_id["rem:ek-work-upcoming"]["timeline"], "Due 16 Dec")
        self.assertEqual(by_id["rem:ek-work-upcoming"]["timelineKind"], "soon")
        # 1:1 agenda reminder routed to oneOnOneReminders, excluded from workCommitments
        self.assertIn("Nolan", rem["oneOnOneReminders"])

        # Personal overdue + today (including all-day today without false overdue), excluding future week
        pers_by_id = {p["id"]: p for p in rem["personal"]}
        self.assertEqual(set(pers_by_id.keys()), {"due:ek-pers-ov", "due:ek-pers-today", "due:ek-pers-today-allday"})
        self.assertTrue(pers_by_id["due:ek-pers-ov"]["overdue"])
        self.assertEqual(pers_by_id["due:ek-pers-ov"]["age"], "Overdue · 14 Dec")
        self.assertFalse(pers_by_id["due:ek-pers-today"]["overdue"])
        self.assertEqual(pers_by_id["due:ek-pers-today"]["age"], "19:00")
        self.assertFalse(pers_by_id["due:ek-pers-today-allday"]["overdue"])
        self.assertEqual(pers_by_id["due:ek-pers-today-allday"]["age"], "Today")

    async def test_collect_reminders_returns_not_ok_when_both_remindctl_and_fallback_fail(self):
        with patch.object(home_snapshot, "_resolve_binary", return_value=None):
            rem = await home_snapshot.collect_reminders(FIXED_NOW)

        self.assertFalse(rem["ok"])
        self.assertEqual(rem["workCommitments"], [])
        self.assertEqual(rem["personal"], [])
        self.assertIn("missing", rem["reason"])

    async def test_slack_action_vetting_suppression_survives_relative_age_tick(self):
        # Slack action vetted at age="17m" must STILL be suppressed 60s later when age="18m"
        msg_ts = FIXED_NOW.timestamp() - 17 * 60
        self.slack_file.parent.mkdir(parents=True, exist_ok=True)
        self.slack_file.write_text(json.dumps({
            "updatedAt": FIXED_NOW.isoformat(),
            "actionItems": [
                {
                    "id": "slack-dm:D99:100.0",
                    "scope": "work",
                    "title": "Nolan: Good morning! Will do today",
                    "kind": "reply",
                    "url": "https://example.slack.com/archives/D99/p1000",
                    "ts": msg_ts,
                },
            ],
        }), encoding="utf-8")
        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [],
            "oneOnOneReminders": {},
            "personal": [],
            "count": 0,
        })

        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            snap_t0 = await home_snapshot.collect_home_snapshot(now_dt=FIXED_NOW, apply_vetting=False)

        self.assertEqual(snap_t0["scopes"]["work"]["slackActions"][0]["age"], "17m")
        cand = home_vetting.extract_candidates(snap_t0)[0]
        self.vetting_file.parent.mkdir(parents=True, exist_ok=True)
        self.vetting_file.write_text(json.dumps({
            "version": home_vetting.VETTING_VERSION,
            "promptVersion": home_vetting.VETTING_PROMPT_VERSION,
            "model": "gemini-4-neon",
            "vettedAt": FIXED_NOW.isoformat(timespec="seconds"),
            "vettedAtEpoch": FIXED_NOW.timestamp(),
            "items": {
                cand["id"]: {
                    "fingerprint": cand["fingerprint"],
                    "decision": "handled",
                    "confidence": "high",
                    "reason": "Pure acknowledgement with no question or new ask",
                    "evidence": "Slack DM text",
                },
            },
        }), encoding="utf-8")

        # 60 seconds later: age ticks from "17m" -> "18m"
        later = FIXED_NOW + dt.timedelta(seconds=60)
        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            snap_t1_unvetted = await home_snapshot.collect_home_snapshot(now_dt=later, apply_vetting=False)
            snap_t1_vetted = await home_snapshot.collect_home_snapshot(now_dt=later, apply_vetting=True)

        self.assertEqual(snap_t1_unvetted["scopes"]["work"]["slackActions"][0]["age"], "18m")
        self.assertEqual(snap_t1_vetted["scopes"]["work"]["slackActions"], [])
        self.assertEqual(snap_t1_vetted["vetting"]["suppressedWork"], 1)

    async def test_deterministic_content_hash_ids_unaffected_by_line_shifts(self):
        self.ledger_file.parent.mkdir(parents=True, exist_ok=True)
        self.hex_meetings_dir.mkdir(parents=True, exist_ok=True)

        # Layout 1: Selma is bullet 0, one to-do, one next step
        self.ledger_file.write_text(
            "## Waiting on others\n"
            "- Sel DM: Share probation rubric draft with Alex — promised 18 Dec.\n"
            "## Unverified\n"
            "- Nolan: Confirm staging deployment checklist.\n"
            "## Open To-Dos\n"
            "- Finalize Q1 ABC roadmap deck.\n",
            encoding="utf-8",
        )
        meet_file = self.hex_meetings_dir / "2026-12-14 1000 Lead Check-In.md"
        meet_file.write_text(
            "# Lead Check-In\n\n### Next Steps\n"
            "- (You) Send Q1 ABC hiring priorities to Morgan before Friday [decided]\n",
            encoding="utf-8",
        )

        ledger1 = await home_snapshot.collect_slack_ledger(FIXED_NOW)
        meet1 = await home_snapshot.collect_hex_meetings(FIXED_NOW, set())

        sol_id_1 = next(f["id"] for f in ledger1["followups"] if f["person"] == "Selma")
        nik_id_1 = next(f["id"] for f in ledger1["followups"] if f["person"] == "Nolan")
        todo_id_1 = ledger1["slackActions"][0]["id"]
        ns_id_1 = meet1["commitments"][0]["id"]

        # Verify deterministic 10-char hex hash format (no positional indices)
        self.assertRegex(sol_id_1, r"^ledger:wait:selma:[0-9a-f]{10}$")
        self.assertRegex(nik_id_1, r"^ledger:unv:nolan:[0-9a-f]{10}$")
        self.assertRegex(todo_id_1, r"^ledger-todo:[0-9a-f]{10}$")
        self.assertRegex(ns_id_1, r"^hex-meet:2026-12-14 1000 Lead Check-In:ns:[0-9a-f]{10}$")

        # Layout 2: Insert new bullets ABOVE every single original item
        self.ledger_file.write_text(
            "## Waiting on others\n"
            "- Felix DM: Confirm regression suite schedule — promised 17 Dec.\n"
            "- Sel DM: Share probation rubric draft with Alex — promised 18 Dec.\n"
            "## Unverified\n"
            "- Mira: Check onboarding access.\n"
            "- Nolan: Confirm staging deployment checklist.\n"
            "## Open To-Dos\n"
            "- Review vacation calendar.\n"
            "- Finalize Q1 ABC roadmap deck.\n",
            encoding="utf-8",
        )
        meet_file.write_text(
            "# Lead Check-In\n\n### Next Steps\n"
            "- (You) Review holiday coverage before Thursday [decided]\n"
            "- (You) Send Q1 ABC hiring priorities to Morgan before Friday [decided]\n",
            encoding="utf-8",
        )

        ledger2 = await home_snapshot.collect_slack_ledger(FIXED_NOW)
        meet2 = await home_snapshot.collect_hex_meetings(FIXED_NOW, set())

        sol_id_2 = next(f["id"] for f in ledger2["followups"] if f["person"] == "Selma")
        nik_id_2 = next(f["id"] for f in ledger2["followups"] if f["person"] == "Nolan")
        todo_id_2 = next(a["id"] for a in ledger2["slackActions"] if "roadmap" in a["title"].lower())
        ns_id_2 = next(c["id"] for c in meet2["commitments"] if "hiring priorities" in c["title"].lower())

        self.assertEqual(sol_id_1, sol_id_2)
        self.assertEqual(nik_id_1, nik_id_2)
        self.assertEqual(todo_id_1, todo_id_2)
        self.assertEqual(ns_id_1, ns_id_2)

    async def test_permanent_dismiss_persists_fingerprint_survives_id_shift_and_preserves_legacy(self):
        self.ledger_file.parent.mkdir(parents=True, exist_ok=True)
        self.ledger_file.write_text(
            "## Waiting on others\n"
            "- Sel DM: Share probation rubric draft with Alex — promised 18 Dec.\n"
            "- Sel DM: Confirm vacation handover list — promised 19 Dec.\n"
            "- Nolan: Confirm staging deployment checklist — promised 18 Dec.\n",
            encoding="utf-8",
        )
        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [],
            "oneOnOneReminders": {},
            "personal": [],
            "count": 0,
        })

        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            async with support.api_client() as client:
                with patch.object(home_snapshot.store, "_list_sessions_fn", AsyncMock(return_value={"items": []})):
                    initial = await client.post("/api/home-snapshot/refresh?scope=work")
                    self.assertEqual(initial.status_code, 200)
                    fus = initial.json()["followups"]
                    self.assertEqual(len(fus), 3)
                    rubric_item = next(f for f in fus if "probation rubric" in f["summary"].lower())
                    handover_item = next(f for f in fus if "vacation handover" in f["summary"].lower())

                    # Dismiss rubric_item via API -> persists id + fingerprint + title + person with 0o600
                    resp = await client.post("/api/home-snapshot/dismiss?scope=work", json={"id": rubric_item["id"]})
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(stat.S_IMODE(self.dismissed_file.stat().st_mode), 0o600)
                    stored = json.loads(self.dismissed_file.read_text(encoding="utf-8"))["items"]
                    rec = stored[rubric_item["id"]]
                    expected_fp = home_vetting.item_fingerprint("work", "followups", rubric_item)
                    self.assertEqual(rec["fingerprint"], expected_fp)
                    self.assertEqual(rec["title"], rubric_item["summary"])
                    self.assertEqual(rec["person"], "Selma")
                    self.assertIn("dismissedAt", rec)

                    # Shift lines in ledger.md AND simulate a legacy ID key in home-dismissed.json
                    # (same fingerprint, old positional ID key!) -> item MUST STAY permanently dismissed!
                    self.ledger_file.write_text(
                        "## Waiting on others\n"
                        "- Felix DM: Brand new item above Selma — promised 17 Dec.\n"
                        "- Sel DM: Confirm vacation handover list — promised 19 Dec.\n"
                        "- Sel DM: Share probation rubric draft with Alex — promised 18 Dec.\n"
                        "- Nolan: Confirm staging deployment checklist — promised 18 Dec.\n",
                        encoding="utf-8",
                    )
                    self.dismissed_file.write_text(json.dumps({
                        "version": 1,
                        "items": {
                            "ledger:wait:0:selma": {
                                "dismissedAt": "2026-12-15T11:45:33+01:00",
                                "dismissedAtEpoch": 1797331533.0,
                                "fingerprint": expected_fp,
                                "title": rubric_item["summary"],
                            },
                        },
                    }), encoding="utf-8")

                    refreshed = await client.post("/api/home-snapshot/refresh?scope=work")
                    self.assertEqual(refreshed.status_code, 200)
                    visible_ids = [f["id"] for f in refreshed.json()["followups"]]
                    self.assertNotIn(rubric_item["id"], visible_ids)
                    # Unrelated item for the SAME person (Selma) MUST remain visible!
                    self.assertIn(handover_item["id"], visible_ids)

                    # Legacy entry WITHOUT fingerprint:
                    # 1) Bare legacy id without title must NOT falsely suppress unrelated Selma items
                    # 2) Legacy id with title matches only matching (title, person)
                    self.dismissed_file.write_text(json.dumps({
                        "version": 1,
                        "items": {
                            "ledger:wait:0:selma": {
                                "dismissedAt": "2026-12-15T11:45:33+01:00",
                                "title": rubric_item["summary"],
                            },
                            "ledger:wait:9:nolan": {
                                "dismissedAt": "2026-12-15T11:45:33+01:00",
                            },
                        },
                    }), encoding="utf-8")
                    fetched = await client.get("/api/home-snapshot?scope=work")
                    self.assertEqual(fetched.status_code, 200)
                    fetched_fus = fetched.json()["followups"]
                    self.assertNotIn(rubric_item["id"], [f["id"] for f in fetched_fus])
                    self.assertIn(handover_item["id"], [f["id"] for f in fetched_fus])
                    # Bare legacy id for Nolan (no fingerprint/title, id doesn't match new hash id) must NOT suppress unrelated item
                    self.assertTrue(any(f["person"] == "Nolan" for f in fetched_fus))

                    # Undo by current id removes matching fingerprint entry cleanly
                    self.dismissed_file.write_text(json.dumps({
                        "version": 1,
                        "items": {
                            "ledger:wait:0:selma": {
                                "dismissedAt": "2026-12-15T11:45:33+01:00",
                                "fingerprint": expected_fp,
                            },
                        },
                    }), encoding="utf-8")
                    restored = await client.request("DELETE", "/api/home-snapshot/dismiss?scope=work", json={"id": rubric_item["id"]})
                    self.assertEqual(restored.status_code, 200)
                    self.assertIn(rubric_item["id"], [f["id"] for f in restored.json()["followups"]])

    async def test_slack_cache_preserves_full_text_and_thread_context_for_vetting(self):
        self.slack_file.parent.mkdir(parents=True, exist_ok=True)
        long_text = (
            "Hi @Alex Example, Weekly Sync checklist completed: all defect triage items closed in Jira, "
            "nightly suite green, vacation handover confirmed with Felix, no questions or blockers."
        )
        thread_ctx = "Slackbot: Monday Weekly Sync reminder — drop your completed items below."
        self.slack_file.write_text(json.dumps({
            "updatedAt": FIXED_NOW.isoformat(),
            "actionItems": [
                {
                    "id": "slack-mention:C1:100.0",
                    "scope": "work",
                    "title": "Nolan in #abc-internal: Hi @Alex Example, Weekly Sync checklist completed…",
                    "text": long_text,
                    "threadContext": thread_ctx,
                    "kind": "reply",
                    "url": "https://example.slack.com/archives/C1/p1000",
                    "ts": FIXED_NOW.timestamp() - 600,
                },
            ],
        }), encoding="utf-8")
        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [],
            "oneOnOneReminders": {},
            "personal": [],
            "count": 0,
        })
        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            snap = await home_snapshot.collect_home_snapshot(now_dt=FIXED_NOW, apply_vetting=False)

        action = snap["scopes"]["work"]["slackActions"][0]
        self.assertEqual(action["text"], long_text)
        self.assertEqual(action["threadContext"], thread_ctx)
        cand = home_vetting.extract_candidates(snap)[0]
        self.assertEqual(cand["text"], long_text)
        self.assertEqual(cand["threadContext"], thread_ctx)

    async def test_legacy_dismissed_entries_without_fingerprint_stay_suppressed_and_auto_migrate(self):
        self.ledger_file.parent.mkdir(parents=True, exist_ok=True)
        self.ledger_file.write_text(
            "## Waiting on others\n"
            "- Sel DM: Share probation rubric draft with Alex — promised 18 Dec.\n"
            "- Nolan: Confirm staging deployment checklist — promised 18 Dec.\n",
            encoding="utf-8",
        )
        self.hex_meetings_dir.mkdir(parents=True, exist_ok=True)
        (self.hex_meetings_dir / "2026-12-09 1014 Lead Check-In Q4.md").write_text(
            "# Lead Check-In Q4\n\n### Next Steps\n"
            "- (You) Send Q4 ABC summary to Morgan before Friday [decided]\n",
            encoding="utf-8",
        )
        # Pre-upgrade home-dismissed.json with bare legacy positional keys (no fingerprint, no title)
        self.dismissed_file.parent.mkdir(parents=True, exist_ok=True)
        self.dismissed_file.write_text(json.dumps({
            "version": 1,
            "items": {
                "ledger:wait:0:selma": {
                    "dismissedAt": "2026-12-15T11:45:33+01:00",
                    "dismissedAtEpoch": 1797331533.297,
                },
                "hex-meet:2026-12-09 1014 Lead Check-In Q4:ns:0": {
                    "dismissedAt": "2026-12-15T11:45:49+01:00",
                    "dismissedAtEpoch": 1797331549.386,
                },
            },
        }), encoding="utf-8")

        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [],
            "oneOnOneReminders": {},
            "personal": [],
            "count": 0,
        })

        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            # 1) Direct collect + _apply_dismissed (e.g. vetting pre-filter) suppresses both via _legacyId
            raw_snap = await home_snapshot.collect_home_snapshot(now_dt=FIXED_NOW, apply_vetting=False)
            raw_dismissed = home_snapshot._read_dismissed_sync(self.dismissed_file)
            filtered_direct = home_snapshot._apply_dismissed(raw_snap, raw_dismissed)
            self.assertEqual([f["person"] for f in filtered_direct["scopes"]["work"]["followups"]], ["Nolan"])
            self.assertEqual(filtered_direct["scopes"]["work"]["commitments"], [])

            # 2) Full refresh via API suppresses both, auto-migrates home-dismissed.json to hash IDs + fingerprints,
            #    and strips _legacyId from both HTTP JSON and persisted home-snapshot.json
            async with support.api_client() as client:
                with patch.object(home_snapshot.store, "_list_sessions_fn", AsyncMock(return_value={"items": []})):
                    refreshed = await client.post("/api/home-snapshot/refresh?scope=work")
                    self.assertEqual(refreshed.status_code, 200)
                    body = refreshed.json()
                    self.assertEqual([f["person"] for f in body["followups"]], ["Nolan"])
                    self.assertEqual(body["commitments"], [])
                    # Ensure _legacyId never leaks to HTTP responses or disk snapshot
                    self.assertNotIn("_legacyId", json.dumps(body))
                    self.assertNotIn("_legacyId", self.snapshot_file.read_text(encoding="utf-8"))

                    # Verify home-dismissed.json was auto-migrated with 0o600 permissions
                    self.assertEqual(stat.S_IMODE(self.dismissed_file.stat().st_mode), 0o600)
                    migrated = json.loads(self.dismissed_file.read_text(encoding="utf-8"))["items"]
                    self.assertNotIn("ledger:wait:0:selma", migrated)
                    self.assertNotIn("hex-meet:2026-12-09 1014 Lead Check-In Q4:ns:0", migrated)
                    sol_keys = [k for k in migrated if k.startswith("ledger:wait:selma:")]
                    hex_keys = [k for k in migrated if k.startswith("hex-meet:2026-12-09 1014 Lead Check-In Q4:ns:")]
                    self.assertEqual(len(sol_keys), 1)
                    self.assertEqual(len(hex_keys), 1)
                    self.assertTrue(migrated[sol_keys[0]].get("fingerprint"))
                    self.assertTrue(migrated[hex_keys[0]].get("fingerprint"))

                    # 3) After shifting lines in ledger.md AND putting a NEW Selma item at line 0:
                    #    the migrated old item stays suppressed, while the NEW Selma item at line 0 is visible!
                    self.ledger_file.write_text(
                        "## Waiting on others\n"
                        "- Sel DM: Brand new Q1 regression plan — promised 20 Dec.\n"
                        "- Sel DM: Share probation rubric draft with Alex — promised 18 Dec.\n"
                        "- Nolan: Confirm staging deployment checklist — promised 18 Dec.\n",
                        encoding="utf-8",
                    )
                    after_shift = await client.post("/api/home-snapshot/refresh?scope=work")
                    self.assertEqual(after_shift.status_code, 200)
                    visible_summaries = [f["summary"].lower() for f in after_shift.json()["followups"]]
                    self.assertTrue(any("regression plan" in s for s in visible_summaries))
                    self.assertFalse(any("probation rubric" in s for s in visible_summaries))

    async def test_vet_before_capping_includes_slot_13_plus_and_caps_display_after_dismissal(self):
        people = ["Selma", "Nolan", "Mira", "Felix", "Arlo"]
        waiting_rows = [
            {
                "id": f"fu-{i:02d}",
                "person": people[(i - 1) % len(people)],
                "summary": f"Confirm milestone ABC-{6000 + i} rollout step {i}",
                "source": "Slack",
                "timing": f"{i}d",
                "ts": FIXED_NOW.timestamp() - i * 3600,
            }
            for i in range(1, 16)
        ]
        commitment_topics = [
            "Audit checkout latency budget",
            "Finalize hiring rubric updates",
            "Approve staging runner scaling",
            "Publish defect triage metrics",
            "Review observability dashboard alerts",
            "Coordinate release freeze calendar",
            "Align platform contract tests",
            "Prepare board quality summary",
            "Verify synthetic monitoring coverage",
            "Schedule onboarding mentor pairing",
            "Inspect flaky browser suite",
            "Confirm mobile device farm renewal",
            "Draft probation expectations guide",
            "Update incident escalation tree",
            "Validate data anonymization script",
        ]
        commitment_rows = [
            {
                "id": f"com-{i:02d}",
                "title": f"{commitment_topics[i - 1]} (ABC-{7000 + i})",
                "source": "Slack",
                "due": "2026-12-16",
            }
            for i in range(1, 16)
        ]
        self.slack_file.parent.mkdir(parents=True, exist_ok=True)
        self.slack_file.write_text(json.dumps({
            "updatedAt": "2026-12-15T09:20:00+01:00",
            "waitingOn": waiting_rows,
            "commitments": commitment_rows,
        }), encoding="utf-8")

        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [],
            "oneOnOneReminders": {},
            "personal": [],
            "count": 0,
        })

        # 1. Unvetted collection MUST retain item #13+ so vetting sees every candidate
        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            unvetted = await home_snapshot.collect_home_snapshot(now_dt=FIXED_NOW, apply_vetting=False)

        self.assertEqual(len(unvetted["scopes"]["work"]["followups"]), 15)
        self.assertEqual(len(unvetted["scopes"]["work"]["commitments"]), 15)
        cands = {c["id"]: c for c in home_vetting.extract_candidates(unvetted)}
        self.assertIn("fu-13", cands)
        self.assertIn("fu-15", cands)
        self.assertIn("com-13", cands)

        # 2. Vet items #1-#13 as handled and #14-#15 as keep -> item #13 MUST be suppressed
        #    (never popping up unvetted after #1-#12 clear!)
        verdicts: dict[str, dict[str, object]] = {}
        for i in range(1, 16):
            fu_id = f"fu-{i:02d}"
            com_id = f"com-{i:02d}"
            is_handled = i <= 13
            verdicts[fu_id] = {
                "fingerprint": cands[fu_id]["fingerprint"],
                "decision": "handled" if is_handled else "keep",
                "confidence": "high",
                "reason": "Jira ticket closed" if is_handled else "Still open",
                "evidence": "Jira ABC-6013: Closed (2026-12-10)" if is_handled else "none",
            }
            verdicts[com_id] = {
                "fingerprint": cands[com_id]["fingerprint"],
                "decision": "handled" if is_handled else "keep",
                "confidence": "high",
                "reason": "Completed in brief" if is_handled else "Still open",
                "evidence": "alex-brief 2026-12-14" if is_handled else "none",
            }

        self.vetting_file.parent.mkdir(parents=True, exist_ok=True)
        self.vetting_file.write_text(json.dumps({
            "version": 1,
            "promptVersion": home_vetting.VETTING_PROMPT_VERSION,
            "model": "gemini-4-neon",
            "vettedAt": FIXED_NOW.isoformat(timespec="seconds"),
            "vettedAtEpoch": FIXED_NOW.timestamp(),
            "inputHash": "test-hash-cap-before-vet",
            "items": verdicts,
        }), encoding="utf-8")

        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            vetted = await home_snapshot.collect_home_snapshot(now_dt=FIXED_NOW, apply_vetting=True)

        self.assertEqual([f["id"] for f in vetted["scopes"]["work"]["followups"]], ["fu-14", "fu-15"])
        self.assertEqual([c["id"] for c in vetted["scopes"]["work"]["commitments"]], ["com-14", "com-15"])

        # 3. When >12 items pass vetting (all keep), disk snapshot keeps buffered vetted items (<=24),
        #    format_response caps display at 12, and dismissing item #1 refills from vetted item #13
        for item_id, entry in verdicts.items():
            entry["decision"] = "keep"
            entry["evidence"] = "none"
        self.vetting_file.write_text(json.dumps({
            "version": 1,
            "promptVersion": home_vetting.VETTING_PROMPT_VERSION,
            "model": "gemini-4-neon",
            "vettedAt": FIXED_NOW.isoformat(timespec="seconds"),
            "vettedAtEpoch": FIXED_NOW.timestamp(),
            "inputHash": "test-hash-all-keep",
            "items": verdicts,
        }), encoding="utf-8")

        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            vetted_keep = await home_snapshot.collect_home_snapshot(now_dt=FIXED_NOW, apply_vetting=True)

        self.assertEqual(len(vetted_keep["scopes"]["work"]["followups"]), 15)
        served = home_snapshot.format_response(vetted_keep, "work", stale=False, refreshing=False)
        self.assertEqual(len(served["followups"]), 12)
        self.assertEqual(served["counts"]["followups"], 12)
        self.assertEqual(len(served["commitments"]), 12)
        self.assertEqual(served["counts"]["commitments"], 12)

        first_id = served["followups"][0]["id"]
        after_dismiss = home_snapshot._apply_dismissed(vetted_keep, {first_id: {"dismissedAt": "2026-12-15T09:30:00+01:00"}})
        served_after_dismiss = home_snapshot.format_response(after_dismiss, "work", stale=False, refreshing=False)
        self.assertEqual(len(served_after_dismiss["followups"]), 12)
        self.assertEqual(served_after_dismiss["counts"]["followups"], 12)
        self.assertNotIn(first_id, [f["id"] for f in served_after_dismiss["followups"]])
        self.assertIn("fu-13", [f["id"] for f in served_after_dismiss["followups"]])

    async def test_stale_daily_other_items_filtered_after_3_working_days_with_exceptions(self):
        # Verify working-day helper across weekends
        self.assertEqual(home_snapshot._working_days_between(dt.date(2026, 12, 15), dt.date(2026, 12, 15)), 0)
        self.assertEqual(home_snapshot._working_days_between(dt.date(2026, 12, 11), dt.date(2026, 12, 14)), 1)
        self.assertEqual(home_snapshot._working_days_between(dt.date(2026, 12, 10), dt.date(2026, 12, 15)), 3)
        self.assertEqual(home_snapshot._working_days_between(dt.date(2026, 12, 9), dt.date(2026, 12, 15)), 4)
        self.assertEqual(home_snapshot._working_days_between(dt.date(2026, 12, 2), dt.date(2026, 12, 15)), 9)

        # 1. Stale Daily (2 Dec on Tue 15 Dec = 9 working days old):
        #    routine colleague item A12 dropped; blocker/escalation items + Alex's hex-you kept
        self._write_hex_report(
            "2026-12-02_08-59-06_daily.md",
            "```json\n"
            + json.dumps({
                "meeting": "2026-12-02_08-59-06_daily",
                "title": "Daily: Team Quality Engineering",
                "date": "2026-12-02",
                "items": [
                    {
                        "id": "A12",
                        "group": "others",
                        "owner": "Selma",
                        "action": "Sync with Nolan and Emil",
                        "due": "2026-12-03",
                        "execution": {"state": "proposed"},
                    },
                    {
                        "id": "A13",
                        "group": "others",
                        "owner": "Nolan",
                        "action": "Blocked on staging runner credentials — waiting on Alex",
                        "due": "2026-12-03",
                        "execution": {"state": "proposed"},
                    },
                    {
                        "id": "A14",
                        "group": "others",
                        "owner": "Mira",
                        "action": "Investigate P1 checkout incident regression",
                        "due": "2026-12-03",
                        "execution": {"state": "proposed"},
                    },
                    {
                        "id": "A15",
                        "group": "you",
                        "owner": "Alex",
                        "action": "Approve ABC budget sheet with Morgan",
                        "due": "2026-12-05",
                        "execution": {"state": "proposed"},
                    },
                ],
            })
            + "\n```\n",
        )
        # 2. Boundary Daily: Wed 9 Dec -> Tue 15 Dec = 4 working days (>3 -> routine dropped, escalated kept)
        self._write_hex_report(
            "2026-12-09_09-00-00_daily.md",
            "```json\n"
            + json.dumps({
                "meeting": "2026-12-09_09-00-00_daily",
                "title": "Daily",
                "date": "2026-12-09",
                "items": [
                    {
                        "id": "B1",
                        "group": "others",
                        "owner": "Felix",
                        "action": "Routine sprint update on ABC-5011",
                        "due": "2026-12-10",
                        "execution": {"state": "proposed"},
                    },
                    {
                        "id": "B2",
                        "group": "others",
                        "owner": "Arlo",
                        "action": "Escalate urgent timeout on checkout pipeline",
                        "due": "2026-12-10",
                        "execution": {"state": "proposed"},
                    },
                ],
            })
            + "\n```\n",
        )
        # 3. Recent Daily: Thu 10 Dec -> Tue 15 Dec = 3 working days (<=3 -> routine kept)
        self._write_hex_report(
            "2026-12-10_09-00-00_daily.md",
            "```json\n"
            + json.dumps({
                "meeting": "2026-12-10_09-00-00_daily",
                "title": "Daily: Team Quality Engineering",
                "date": "2026-12-10",
                "items": [
                    {
                        "id": "C1",
                        "group": "others",
                        "owner": "Selma",
                        "action": "Share regression status on ABC-5020",
                        "due": "2026-12-11",
                        "execution": {"state": "proposed"},
                    },
                ],
            })
            + "\n```\n",
        )
        # 4. Non-Daily meetings from 2 Dec (9 working days old) MUST stay unaffected
        self._write_hex_report(
            "2026-12-02 1000 Weekly Sync.md",
            "```json\n"
            + json.dumps({
                "meeting": "2026-12-02 1000 Weekly Sync",
                "title": "Weekly Sync",
                "date": "2026-12-02",
                "items": [
                    {
                        "id": "W1",
                        "group": "others",
                        "owner": "Mira",
                        "action": "Prepare Q1 test strategy outline",
                        "due": "2026-12-16",
                        "execution": {"state": "proposed"},
                    },
                ],
            })
            + "\n```\n",
        )
        self._write_hex_report(
            "2026-12-02 1400 1on1-Nolan-Alex.md",
            "```json\n"
            + json.dumps({
                "meeting": "2026-12-02 1400 1on1-Nolan-Alex",
                "title": "1on1-Nolan/Alex",
                "date": "2026-12-02",
                "items": [
                    {
                        "id": "O1",
                        "group": "others",
                        "owner": "Nolan",
                        "action": "Draft career ladder feedback",
                        "due": "2026-12-16",
                        "execution": {"state": "proposed"},
                    },
                ],
            })
            + "\n```\n",
        )

        res = await home_snapshot.collect_hex_reports(FIXED_NOW, reports_dir=self.hex_reports_dir)
        followup_ids = {f["id"] for f in res["followups"]}
        commitment_ids = {c["id"] for c in res["commitments"]}

        # Stale routine Daily items dropped
        self.assertNotIn("hex-oth:2026-12-02_08-59-06_daily:A12", followup_ids)
        self.assertNotIn("hex-oth:2026-12-09_09-00-00_daily:B1", followup_ids)

        # Escalated/blocked old Daily items kept
        self.assertIn("hex-oth:2026-12-02_08-59-06_daily:A13", followup_ids)
        self.assertIn("hex-oth:2026-12-02_08-59-06_daily:A14", followup_ids)
        self.assertIn("hex-oth:2026-12-09_09-00-00_daily:B2", followup_ids)

        # Recent Daily (<= 3 working days) kept
        self.assertIn("hex-oth:2026-12-10_09-00-00_daily:C1", followup_ids)

        # Non-Daily meeting kept
        self.assertIn("hex-oth:2026-12-02 1000 Weekly Sync:W1", followup_ids)

        # Alex's own Daily commitment unaffected
        self.assertIn("hex-you:2026-12-02_08-59-06_daily:A15", commitment_ids)

        # 1:1 tracking unaffected
        self.assertIn("Nolan", res["oneOnOneMeta"])
        self.assertTrue(any("career ladder" in t.lower() for t in res["oneOnOneMeta"]["Nolan"]["topics"]))

    async def test_personal_routines_folding_same_day_dedup_coming_up_and_agent_prompts(self):
        async def fake_cmd(cmd, _timeout):
            if "overdue" in cmd:
                return [], None
            if "today" in cmd:
                return [
                    {
                        "id": "r-pill",
                        "title": "Pill",
                        "listName": "Reminders",
                        "dueDate": "2026-12-15T22:00:00+01:00",
                        "dueDateIsAllDay": False,
                        "recurrenceRule": {"frequency": "daily", "interval": 1},
                        "isCompleted": False,
                    },
                    {
                        "id": "r-nose",
                        "title": "Clean nose",
                        "listName": "Reminders",
                        "dueDate": "2026-12-15T21:00:00+01:00",
                        "dueDateIsAllDay": False,
                        "isCompleted": False,
                    },
                    {
                        "id": "r-de-1",
                        "title": "[Leo] Deutsch test (Klassenarbeit), 16.12",
                        "listName": "Family",
                        "notes": "Ref: companion-deutsch-2026-12-16",
                        "dueDate": "2026-12-15T18:00:00+01:00",
                        "dueDateIsAllDay": False,
                        "isCompleted": False,
                    },
                    {
                        "id": "r-de-2",
                        "title": "[Leo] Deutsch test tomorrow: revise and pack bag",
                        "listName": "Family",
                        "notes": "Ref: exam-eve-deutsch-2026-12-16",
                        "dueDate": "2026-12-15T18:00:00+01:00",
                        "dueDateIsAllDay": False,
                        "isCompleted": False,
                    },
                    {
                        "id": "r-hm",
                        "title": "Check H&M reply on Leo jeans",
                        "listName": "Reminders",
                        "dueDate": "2026-12-15T16:00:00+01:00",
                        "dueDateIsAllDay": False,
                        "isCompleted": False,
                    },
                ], None
            # week
            return [
                {
                    "id": "w-dm",
                    "title": "Return dm carpet cleaner",
                    "listName": "Reminders",
                    "dueDate": "2026-12-16T09:00:00+01:00",
                    "dueDateIsAllDay": False,
                    "isCompleted": False,
                },
                {
                    "id": "w-gf",
                    "title": "Gulf Air check-in opens (ABCXYZ)",
                    "listName": "Reminders",
                    "dueDate": "2026-12-17T10:25:00+01:00",
                    "dueDateIsAllDay": False,
                    "isCompleted": False,
                },
                {
                    "id": "w-allday",
                    "title": "Stage passports for Lanka flight",
                    "listName": "Reminders",
                    "dueDate": "2026-12-18T00:00:00+01:00",
                    "dueDateIsAllDay": True,
                    "isCompleted": False,
                },
                {
                    "id": "w-far",
                    "title": "Too far ahead (> 3d)",
                    "listName": "Reminders",
                    "dueDate": "2026-12-20T09:00:00+01:00",
                    "dueDateIsAllDay": False,
                    "isCompleted": False,
                },
                {
                    "id": "w-pill-tmrw",
                    "title": "Pill",
                    "listName": "Reminders",
                    "dueDate": "2026-12-16T22:00:00+01:00",
                    "dueDateIsAllDay": False,
                    "recurrenceRule": {"frequency": "daily", "interval": 1},
                    "isCompleted": False,
                },
            ], None

        with patch.object(home_snapshot, "_resolve_binary", side_effect=lambda c: c[0]), \
                patch.object(home_snapshot, "_run_json_cmd", side_effect=fake_cmd):
            rem = await home_snapshot.collect_reminders(FIXED_NOW)

        # Daily routines separated (tomorrow's Pill skipped)
        self.assertEqual([r["title"] for r in rem["personalRoutines"]], ["Pill", "Clean nose"])
        # Near-duplicate Deutsch reminders collapsed -> keeps actionable "revise and pack bag"
        today_titles = [r["title"] for r in rem["personal"]]
        self.assertIn("[Leo] Deutsch test tomorrow: revise and pack bag", today_titles)
        self.assertNotIn("[Leo] Deutsch test (Klassenarbeit), 16.12", today_titles)
        # Smart agentReady + tailored prompts
        hm_item = next(r for r in rem["personal"] if "H&M" in r["title"])
        self.assertTrue(hm_item["agentReady"])
        self.assertIn("alex@example.com", hm_item["prefill"])
        self.assertIn("alex.family@example.com", hm_item["prefill"])
        school_item = next(r for r in rem["personal"] if "Deutsch" in r["title"])
        self.assertIn("[Leo] School digest", school_item["prefill"])
        # Coming up (tomorrow through +3d) with clean badges, excluding > 3d and future routines
        self.assertEqual(
            [(r["title"], r["age"], r["agentReady"]) for r in rem["personalComingUp"]],
            [
                ("Return dm carpet cleaner", "Tomorrow · 09:00", False),
                ("Gulf Air check-in opens (ABCXYZ)", "Thu 17 Dec · 10:25", True),
                ("Stage passports for Lanka flight", "Fri 18 Dec", False),
            ],
        )

    async def test_personal_calendar_collector_reads_sqlite_and_filters_work_events(self):
        self.personal_calendar_db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.personal_calendar_db)
        conn.execute("CREATE TABLE Calendar (ROWID INTEGER PRIMARY KEY, title TEXT)")
        conn.execute(
            "CREATE TABLE CalendarItem ("
            "ROWID INTEGER PRIMARY KEY, UUID TEXT, summary TEXT, description TEXT, "
            "start_date REAL, start_tz TEXT, end_date REAL, all_day INTEGER, calendar_id INTEGER, "
            "hidden INTEGER DEFAULT 0, status INTEGER DEFAULT 0)"
        )
        conn.executemany(
            "INSERT INTO Calendar (ROWID, title) VALUES (?, ?)",
            [(1, "Alex Example"), (2, "Family"), (3, "alex.john@work.example")],
        )
        apple_off = home_snapshot._APPLE_EPOCH_OFFSET
        tz = FIXED_NOW.tzinfo
        events = [
            ("u1", "[Leo] Ethik test (Klassenarbeit), 15.12", "", dt.datetime(2026, 12, 15, 0, 0, tzinfo=dt.timezone.utc).timestamp() - apple_off, 1, 1),
            ("u2", "Tech Management Weekly", "", dt.datetime(2026, 12, 15, 14, 0, tzinfo=tz).timestamp() - apple_off, 0, 1),
            ("u3", "[Leo] Medienprävention (6. Klasse), 08:45", "", dt.datetime(2026, 12, 16, 8, 45, tzinfo=tz).timestamp() - apple_off, 0, 2),
            ("u4", "Flight to Doha (XY 101)", "", dt.datetime(2026, 12, 18, 10, 25, tzinfo=tz).timestamp() - apple_off, 0, 1),
            ("u5", "Work calendar event", "", dt.datetime(2026, 12, 16, 10, 0, tzinfo=tz).timestamp() - apple_off, 0, 3),
        ]
        for uid, summary, desc, start_s, all_day, cal_id in events:
            conn.execute(
                "INSERT INTO CalendarItem (UUID, summary, description, start_date, end_date, all_day, calendar_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uid, summary, desc, start_s, start_s + 3600, all_day, cal_id),
            )
        conn.commit()
        conn.close()

        cal = await home_snapshot.collect_personal_calendar(FIXED_NOW, db_path=self.personal_calendar_db)
        self.assertTrue(cal["ok"])
        self.assertEqual([e["title"] for e in cal["today"]], ["[Leo] Ethik test (Klassenarbeit), 15.12"])
        self.assertFalse(any("Tech Management Weekly" in e["title"] for e in cal["today"]))
        self.assertEqual(
            [(e["title"], e["age"]) for e in cal["comingUp"]],
            [
                ("[Leo] Medienprävention (6. Klasse), 08:45", "Tomorrow · 08:45"),
                ("Flight to Doha (XY 101)", "Fri 18 Dec · 10:25"),
            ],
        )

    async def test_personal_projects_collector_extracts_countdown_and_skips_work_plans(self):
        self.personal_projects_dir.mkdir(parents=True, exist_ok=True)
        work_plan = self.personal_projects_dir / "2027 Plan (Acme).md"
        work_plan.write_text("# 2027 Plan (Acme)\n- [ ] **Wed 16 Dec**: ABC roadmap\n", encoding="utf-8")
        trip_note = self.personal_projects_dir / "Lanka Trip Dec 2026.md"
        trip_note.write_text(
            "# Lanka trip, 18 Dec 2026 to 8 Jan 2027\n\n"
            "### Countdown\n"
            "- [ ] **Tue 15 Dec 18:00**: Pack Lankan SIM card\n"
            "- [ ] **Wed 16 Dec 10:00**: Work out-of-office & Abc Team handover\n"
            "- [ ] **Wed 16 Dec 18:00**: Pack & weigh cabin bags (6 kg max)\n"
            "- [ ] **Sat 9 Jan 09:40**: Emirates check-in\n"
            "- [x] Booked DB train\n",
            encoding="utf-8",
        )
        ts = FIXED_NOW.timestamp()
        os.utime(work_plan, (ts, ts))
        os.utime(trip_note, (ts, ts))

        proj = await home_snapshot.collect_personal_projects(FIXED_NOW, projects_dir=self.personal_projects_dir)
        self.assertTrue(proj["ok"])
        self.assertIsNotNone(proj["activeProject"])
        self.assertEqual(proj["activeProject"]["title"], "Lanka trip")
        self.assertEqual(proj["activeProject"]["badge"], "Lanka trip · 3d")
        self.assertEqual(proj["activeProject"]["openCount"], 4)
        self.assertEqual([i["title"] for i in proj["today"]], ["Pack Lankan SIM card"])
        self.assertEqual(
            [(i["title"], i["age"]) for i in proj["comingUp"]],
            [("Pack & weigh cabin bags (6 kg max)", "Tomorrow · 18:00")],
        )

    async def test_personal_decisions_collector_reads_state_db_latest_turn_only(self):
        self.state_db_file.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.state_db_file)
        conn.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_id TEXT, title TEXT, archived_at INTEGER)"
        )
        conn.execute(
            "CREATE TABLE session_turns (id INTEGER PRIMARY KEY, session_id TEXT, started_at REAL, finished_at REAL, final_assistant_message TEXT)"
        )
        now_s = FIXED_NOW.timestamp()
        # 1. Valid open personal decision
        conn.execute("INSERT INTO sessions VALUES ('s-taxi', NULL, 'Taxi booking for Springfield Bahnhof', NULL)")
        msg_taxi = json.dumps([{"role": "assistant", "content": [{"type": "text", "text": "Jordan picked option 2.\n\n**What I need from you:** Your OK to book the van with Taxi-Holl for 05:10."}]}])
        conn.execute("INSERT INTO session_turns VALUES (1, 's-taxi', ?, ?, ?)", (now_s - 600, now_s - 300, msg_taxi))
        # 2. Says "Nothing" -> excluded
        conn.execute("INSERT INTO sessions VALUES ('s-done', NULL, 'Check Gulf Air booking', NULL)")
        msg_done = json.dumps([{"role": "assistant", "content": [{"type": "text", "text": "All set.\n\n**What I need from you:** Nothing."}]}])
        conn.execute("INSERT INTO session_turns VALUES (2, 's-done', ?, ?, ?)", (now_s - 600, now_s - 200, msg_done))
        # 3. Superseded by a newer turn -> excluded
        conn.execute("INSERT INTO sessions VALUES ('s-sup', NULL, 'Amazon rug return', NULL)")
        msg_old = json.dumps([{"role": "assistant", "content": [{"type": "text", "text": "**What I need from you:** Confirm address."}]}])
        msg_new = json.dumps([{"role": "assistant", "content": [{"type": "text", "text": "Sent!\n\n**What I need from you:** Nothing"}]}])
        conn.execute("INSERT INTO session_turns VALUES (3, 's-sup', ?, ?, ?)", (now_s - 900, now_s - 800, msg_old))
        conn.execute("INSERT INTO session_turns VALUES (4, 's-sup', ?, ?, ?)", (now_s - 200, now_s - 100, msg_new))
        # 4. Work session -> excluded
        conn.execute("INSERT INTO sessions VALUES ('s-work', NULL, 'ABC-5061 Nolan handover', NULL)")
        msg_work = json.dumps([{"role": "assistant", "content": [{"type": "text", "text": "**What I need from you:** Approve ABC-5061 plan."}]}])
        conn.execute("INSERT INTO session_turns VALUES (5, 's-work', ?, ?, ?)", (now_s - 400, now_s - 150, msg_work))
        # 5. Subagent child session (parent_id NOT NULL) -> excluded
        conn.execute("INSERT INTO sessions VALUES ('s-child', 's-taxi', 'Subagent lookup', NULL)")
        conn.execute("INSERT INTO session_turns VALUES (6, 's-child', ?, ?, ?)", (now_s - 400, now_s - 150, msg_taxi))
        conn.commit()
        conn.close()

        res = await home_snapshot.collect_personal_decisions(FIXED_NOW, state_db_path=self.state_db_file)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["decisions"]), 1)
        dec = res["decisions"][0]
        self.assertEqual(dec["kind"], "decision")
        self.assertEqual(dec["source"], "Decision")
        self.assertEqual(dec["sessionId"], "s-taxi")
        self.assertIn("Taxi booking for Springfield Bahnhof", dec["title"])
        self.assertIn("book the van", dec["title"])

    async def test_complete_apple_reminder_uses_remindctl_then_osascript_fallback_and_returns_flag(self):
        # Test the real helper directly via subprocess mock (setUp patches it to a no-op for other tests)
        real_complete = self._real_complete_apple_reminder
        ok_proc = MagicMock()
        ok_proc.returncode = 0
        ok_proc.communicate = AsyncMock(return_value=(b"", b""))

        with patch.object(home_snapshot, "_resolve_binary", return_value="/opt/homebrew/bin/remindctl"), \
                patch.object(asyncio, "create_subprocess_exec", AsyncMock(return_value=ok_proc)) as exec_mock:
            done = await real_complete("due:0E5A7C11-1111-4000-8000-00000000A001")
        self.assertTrue(done)
        self.assertEqual(
            exec_mock.call_args[0],
            ("/opt/homebrew/bin/remindctl", "complete", "0E5A7C11-1111-4000-8000-00000000A001"),
        )

        # Fallback to osascript when remindctl fails (e.g. TCC denied under launchd)
        fail_proc = MagicMock()
        fail_proc.returncode = 1
        fail_proc.communicate = AsyncMock(return_value=(b"", b"access denied"))
        osa_ok = MagicMock()
        osa_ok.returncode = 0
        osa_ok.communicate = AsyncMock(return_value=(b"", b""))

        with patch.object(home_snapshot, "_resolve_binary", return_value="/opt/homebrew/bin/remindctl"), \
                patch.object(os.path, "isfile", return_value=True), \
                patch.object(asyncio, "create_subprocess_exec", AsyncMock(side_effect=[fail_proc, osa_ok])) as exec_mock2:
            done2 = await real_complete("rem:0E5A7C11-1111-4000-8000-00000000A001")
        self.assertTrue(done2)
        self.assertEqual(exec_mock2.call_count, 2)
        self.assertEqual(exec_mock2.call_args_list[1][0][0], "/usr/bin/osascript")
        self.assertEqual(exec_mock2.call_args_list[1][0][-1], "0E5A7C11-1111-4000-8000-00000000A001")

        # Non-reminder IDs return False without running any subprocess
        with patch.object(asyncio, "create_subprocess_exec", AsyncMock()) as exec_mock3:
            self.assertFalse(await real_complete("mail:abcdef1234"))
            exec_mock3.assert_not_called()

        # Verify POST /api/home-snapshot/dismiss returns reminderCompleted boolean and covers comingUp/mailWatch
        self.personal_cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.personal_cache_file.write_text(json.dumps({
            "version": 1,
            "deliveries": [
                {"id": "t1", "account": "alex.family@example.com", "timestamp": FIXED_NOW.timestamp(), "subject": "Out for delivery: CeraVe"}
            ],
            "returnsAndClaims": [
                {"id": "t2", "account": "alex@example.com", "timestamp": FIXED_NOW.timestamp() - 3600, "subject": "Reklamation: H&M Jeans"}
            ],
        }), encoding="utf-8")

        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [],
            "oneOnOneReminders": {},
            "personal": [],
            "personalComingUp": [{
                "id": "due:0E5A7C11-1111-4000-8000-00000000A001",
                "source": "Due",
                "title": "Return dm carpet cleaner",
                "age": "Tomorrow · 09:00",
                "kind": "due",
                "overdue": False,
                "agentReady": True,
                "prefill": "Check Gmail",
                "ts": FIXED_NOW.timestamp() + 86400,
            }],
            "personalRoutines": [{
                "id": "due:11111111-2222-3333-4444-555555555555",
                "source": "Routine",
                "title": "Pill",
                "age": "22:00",
                "kind": "routine",
                "overdue": False,
                "prefill": "Mark handled",
                "ts": FIXED_NOW.timestamp() + 3600,
            }],
            "count": 2,
        })

        with patch.object(home_snapshot, "collect_reminders", reminders_mock), \
                patch.object(home_snapshot, "complete_apple_reminder", AsyncMock(return_value=True)) as comp_mock:
            async with support.api_client() as client:
                with patch.object(home_snapshot.store, "_list_sessions_fn", AsyncMock(return_value={"items": []})):
                    ref = await client.post("/api/home-snapshot/refresh?scope=personal")
                    self.assertEqual(ref.status_code, 200)
                    body = ref.json()
                    self.assertEqual(len(body["comingUp"]), 1)
                    self.assertEqual(len(body["routines"]), 1)
                    self.assertEqual(len(body["mailWatch"]), 1)
                    self.assertEqual(body["counts"]["comingUp"], 1)
                    self.assertEqual(body["counts"]["routines"], 1)
                    self.assertEqual(body["counts"]["mailWatch"], 1)

                    d_rem = await client.post(
                        "/api/home-snapshot/dismiss?scope=personal",
                        json={"id": "due:0E5A7C11-1111-4000-8000-00000000A001"},
                    )
                    self.assertEqual(d_rem.status_code, 200)
                    self.assertTrue(d_rem.json()["reminderCompleted"])
                    self.assertEqual(d_rem.json()["comingUp"], [])
                    comp_mock.assert_awaited_once_with("due:0E5A7C11-1111-4000-8000-00000000A001")

                    mail_id = body["mailWatch"][0]["id"]
                    d_mail = await client.post(
                        "/api/home-snapshot/dismiss?scope=personal",
                        json={"id": mail_id},
                    )
                    self.assertEqual(d_mail.status_code, 200)
                    self.assertFalse(d_mail.json()["reminderCompleted"])
                    self.assertEqual(d_mail.json()["mailWatch"], [])

    async def test_personal_calendar_falls_back_to_cached_events_and_preserves_deliveries_on_tcc_denied_sweep(self):
        # Populate personal-cache.json with both active deliveries and cached calendarEvents
        self.personal_cache_file.parent.mkdir(parents=True, exist_ok=True)
        cached_events = [
            {
                "uuid": "u-med",
                "calendar": "Family",
                "summary": "[Leo] Medienprävention (6. Klasse), 08:45",
                "description": "",
                "date": "2026-12-16",
                "startAt": "2026-12-16T08:45:00+01:00",
                "startTimestamp": dt.datetime(2026, 12, 16, 8, 45, tzinfo=FIXED_NOW.tzinfo).timestamp(),
                "allDay": False,
            },
            {
                "uuid": "u-train",
                "calendar": "Alex Example",
                "summary": "Train to Central Airport",
                "description": "",
                "date": "2026-12-18",
                "startAt": "2026-12-18T05:59:00+01:00",
                "startTimestamp": dt.datetime(2026, 12, 18, 5, 59, tzinfo=FIXED_NOW.tzinfo).timestamp(),
                "allDay": False,
            },
            {
                "uuid": "u-xy101",
                "calendar": "Alex Example",
                "summary": "Flight to Doha (XY 101)",
                "description": "",
                "date": "2026-12-18",
                "startAt": "2026-12-18T10:25:00+01:00",
                "startTimestamp": dt.datetime(2026, 12, 18, 10, 25, tzinfo=FIXED_NOW.tzinfo).timestamp(),
                "allDay": False,
            },
            {
                "uuid": "u-xy202",
                "calendar": "Alex Example",
                "summary": "Flight to Kandy (XY 202)",
                "description": "",
                "date": "2026-12-18",
                "startAt": "2026-12-18T19:05:00+01:00",
                "startTimestamp": dt.datetime(2026, 12, 18, 19, 5, tzinfo=FIXED_NOW.tzinfo).timestamp(),
                "allDay": False,
            },
        ]
        self.personal_cache_file.write_text(json.dumps({
            "version": 1,
            "updatedAt": FIXED_NOW.isoformat(timespec="seconds"),
            "deliveries": [
                {
                    "id": "thread-f:cerave",
                    "account": "alex.family@example.com",
                    "timestamp": FIXED_NOW.timestamp() - 1800,
                    "subject": "Out for delivery: ‘CeraVe SA Smoothing...’",
                }
            ],
            "calendarEvents": cached_events,
        }), encoding="utf-8")

        # 1. Simulate launchd TCC OperationalError when reading Calendar.sqlitedb directly
        self.personal_calendar_db.parent.mkdir(parents=True, exist_ok=True)
        self.personal_calendar_db.write_text("not-readable", encoding="utf-8")
        with patch.object(
            home_snapshot,
            "read_personal_calendar_events_sync",
            return_value=(None, "sqlite:OperationalError"),
        ):
            cal = await home_snapshot.collect_personal_calendar(
                FIXED_NOW,
                db_path=self.personal_calendar_db,
                cache_path=self.personal_cache_file,
            )
        self.assertTrue(cal["ok"])
        self.assertEqual(cal.get("source"), "cache")
        self.assertEqual(
            [(e["title"], e["age"]) for e in cal["comingUp"]],
            [
                ("[Leo] Medienprävention (6. Klasse), 08:45", "Tomorrow · 08:45"),
                ("Train to Central Airport", "Fri 18 Dec · 05:59"),
                ("Flight to Doha (XY 101)", "Fri 18 Dec · 10:25"),
                ("Flight to Kandy (XY 202)", "Fri 18 Dec · 19:05"),
            ],
        )

        # 2. Full snapshot refresh under TCC denial preserves BOTH cached calendar events AND active deliveries
        empty_rem = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [],
            "oneOnOneReminders": {},
            "personal": [],
            "personalComingUp": [],
            "personalRoutines": [],
            "count": 0,
        })
        with patch.object(home_snapshot, "collect_reminders", empty_rem), \
                patch.object(home_snapshot, "_local_now", return_value=FIXED_NOW), \
                patch.object(
                    home_snapshot,
                    "read_personal_calendar_events_sync",
                    return_value=(None, "sqlite:OperationalError"),
                ):
            async with support.api_client() as client:
                with patch.object(home_snapshot.store, "_list_sessions_fn", AsyncMock(return_value={"items": []})):
                    ref = await client.post("/api/home-snapshot/refresh?scope=personal")
                    self.assertEqual(ref.status_code, 200)
                    body = ref.json()
                    self.assertEqual(
                        [item["title"] for item in body["needsMe"]],
                        ["Out for delivery: ‘CeraVe SA Smoothing...’"],
                    )
                    self.assertEqual(len(body["comingUp"]), 4)
                    self.assertIn("Flight to Doha (XY 101)", [item["title"] for item in body["comingUp"]])
                    self.assertIn("Flight to Kandy (XY 202)", [item["title"] for item in body["comingUp"]])

    async def test_classify_scope_keeps_hrtool_claim_hours_and_inbox_triage_out_of_personal(self):
        for work_text in (
            "Hrtool shout-outs for colleagues",
            "Send shout-out to teammate",
            "Shoutout for QA launch",
            "Claim hours",
            "Inbox triage, 10 min",
        ):
            self.assertEqual(
                home_snapshot.classify_scope(text=work_text, default="personal"),
                "work",
                f"Expected work scope for: {work_text}",
            )

        # Verify Hrtool decision is excluded from personal decisions
        self.state_db_file.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.state_db_file)
        conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_id TEXT, title TEXT, archived_at INTEGER)")
        conn.execute(
            "CREATE TABLE session_turns (id INTEGER PRIMARY KEY, session_id TEXT, started_at REAL, finished_at REAL, final_assistant_message TEXT)"
        )
        now_s = FIXED_NOW.timestamp()
        conn.execute("INSERT INTO sessions VALUES ('s-hrtool', NULL, 'Hrtool shout-outs for colleagues', NULL)")
        msg_hrtool = json.dumps([{"role": "assistant", "content": [{"type": "text", "text": "**What I need from you:** Reply schedule all."}]}])
        conn.execute("INSERT INTO session_turns VALUES (1, 's-hrtool', ?, ?, ?)", (now_s - 500, now_s - 200, msg_hrtool))
        conn.commit()
        conn.close()

        dec_res = await home_snapshot.collect_personal_decisions(FIXED_NOW, state_db_path=self.state_db_file)
        self.assertEqual(dec_res["decisions"], [])

        # Verify Claim hours & Inbox triage reminders route to workCommitments, never personalComingUp
        async def fake_cmd(cmd, _timeout):
            if cmd[2] == "week":
                return [
                    {
                        "id": "w-claim",
                        "title": "Claim hours",
                        "listName": "Reminders",
                        "dueDate": "2026-12-17T18:00:00+01:00",
                        "dueDateIsAllDay": False,
                        "isCompleted": False,
                    },
                    {
                        "id": "w-triage",
                        "title": "Inbox triage, 10 min",
                        "listName": "Reminders",
                        "dueDate": "2026-12-18T09:40:00+01:00",
                        "dueDateIsAllDay": False,
                        "isCompleted": False,
                    },
                    {
                        "id": "p-call",
                        "title": "Call home",
                        "listName": "Reminders",
                        "dueDate": "2026-12-17T17:00:00+01:00",
                        "dueDateIsAllDay": False,
                        "isCompleted": False,
                    },
                ], None
            return [], None

        with patch.object(home_snapshot, "_resolve_binary", side_effect=lambda c: c[0]), \
                patch.object(home_snapshot, "_run_json_cmd", side_effect=fake_cmd):
            rem = await home_snapshot.collect_reminders(FIXED_NOW)
        self.assertEqual([r["title"] for r in rem["personalComingUp"]], ["Call home"])
        work_titles = {r["title"] for r in rem["workCommitments"]}
        self.assertIn("Claim hours", work_titles)
        self.assertIn("Inbox triage, 10 min", work_titles)

    def test_personal_agent_ready_excludes_physical_errands_and_marks_online_tasks(self):
        physical_errands = [
            "Return dm carpet cleaner",
            "Return dm carpet cleaner to Käppelestraße 5a, cleaned, at least 2 h before closing (releases 200 € Apple Pay)",
            "Lanka trip: Pack & weigh bags (6 kg Gulf Air cabin limit)",
            "Drop off Dreame repair at DHL",
            "Lanka trip: Home shutdown before 05:59 train",
            "Shut down heating and water before trip",
            "Return parcel to Postfiliale",
            "Clean nose",
            "Pill",
            "Lanka trip: Jordan pack physical Lankan SIM card or Lankan iPhone",
        ]
        for title in physical_errands:
            self.assertFalse(
                home_snapshot._is_personal_agent_ready(title),
                f"Physical errand must NOT be agentReady: {title}",
            )
            agent_ready, _ = home_snapshot._personal_prompt_meta(title, source="Due")
            self.assertFalse(agent_ready, f"_personal_prompt_meta must NOT mark agentReady: {title}")

        online_agent_tasks = [
            "Check H&M reply on Leo's torn jeans (Bon 6496)",
            "Check Amex 1003 for €186.96 Amazon refund (ARRMA, order 302-7944227-1226738)",
            "Paco Home rug return label (order 302-6471166-5001118)",
            "Lanka trip: Gulf Air online check-in opens (ABCXYZ)",
            "Renew ELSTER certificate",
            "Signco registration expires today",
            "BANKCO home loan documents - VTP Flamante flat",
            "Lanka trip: Pre-schedule Jan bills & check German banking TAN/2FA",
        ]
        for title in online_agent_tasks:
            self.assertTrue(
                home_snapshot._is_personal_agent_ready(title),
                f"Online/email/check-in task MUST be agentReady: {title}",
            )
            agent_ready, _ = home_snapshot._personal_prompt_meta(title, source="Due")
            self.assertTrue(agent_ready, f"_personal_prompt_meta MUST mark agentReady: {title}")

    async def test_v61_pr_review_leak_work_later_horizon_slack_shortcodes_and_fallback_hygiene(self):
        # 1. Close #test-team-pr-reviews and PR-ask leaks even without #123 numbers
        for noisy in (
            "Posted in #test-team-pr-reviews: please check",
            "Could you review this PR before lunch?",
            "Can someone review my PR when free?",
            "Please review our PR for checkout",
            "Needs code owners review from ABC",
            "Quick PR review request",
        ):
            self.assertTrue(
                home_snapshot.is_pr_review_item(noisy),
                f"Expected PR review noise to be blocked: {noisy}",
            )
        self.assertFalse(home_snapshot.is_pr_review_item("Reply to Morgan on Q1 staffing plan"))

        # 2. Deterministic fallback displayTitle / displayMeta scrubbing + Slack shortcode cleaning
        self.assertEqual(
            home_snapshot._clean_display_title("Deine Bestellung ist abholbereit"),
            "dm order ready for pickup",
        )
        self.assertEqual(
            home_snapshot._clean_display_title("[Leo] Medienprävention (6. Klasse), 08:45"),
            "Leo Medienprävention (6. Klasse)",
        )
        self.assertEqual(
            home_snapshot._clean_display_title(
                "Lanka trip: Pack cabin bags (see trip.md)",
                active_project_title="Lanka trip",
            ),
            "Pack cabin bags",
        )
        self.assertNotIn(
            ":thankyou",
            home_snapshot._clean_slack_shortcodes("Reacted :thankyou to Felix's update :white_check_mark:"),
        )
        self.assertEqual(
            home_snapshot._clean_slack_shortcodes("Reacted :thankyou to Felix's update"),
            "Thanked in Slack for Felix's update",
        )
        # Conflicting event time (18:00 in title vs 19:00 alarm) prefers real event time 18:00
        self.assertEqual(
            home_snapshot._clean_display_meta({"title": "Parent evening at 18:00", "age": "19:00", "kind": "due"}),
            "18:00",
        )

        # 3. End-to-end snapshot: #test-team-pr-reviews dropped, >7d Work items moved to work.later,
        # Slack shortcodes scrubbed in display titles, Personal later + routines separated, and briefingLine populated
        self.slack_file.parent.mkdir(parents=True, exist_ok=True)
        self.slack_file.write_text(json.dumps({
            "updatedAt": "2026-12-15T09:20:00+01:00",
            "waitingOn": [
                {
                    "id": "fu-near",
                    "person": "Nolan",
                    "summary": "Check staging flake before Thu",
                    "timing": "Since 12 Dec",
                },
                {
                    "id": "fu-far",
                    "person": "Mira",
                    "summary": "Draft Q1 automation goals by end of February",
                    "timing": "end of February",
                },
            ],
            "commitments": [
                {
                    "id": "cm-near",
                    "title": "Finish ABC handover note",
                    "due": "2026-12-17",
                    "source": "Reminder",
                },
                {
                    "id": "cm-far-mar",
                    "title": "Mira probation review check-in",
                    "due": "2027-03-24",
                    "source": "Reminder",
                },
                {
                    "id": "cm-far-jan",
                    "title": "Schedule January retro with team",
                    "due": "Jan 2027",
                    "source": "Meeting",
                },
            ],
            "actionItems": [
                {
                    "id": "sl-pr-chan",
                    "scope": "work",
                    "channel": "#test-team-pr-reviews",
                    "title": "Could you review this PR?",
                    "age": "10m",
                    "kind": "reply",
                },
                {
                    "id": "sl-real",
                    "scope": "work",
                    "channel": "#team-alpha",
                    "title": "Confirm OOO backup with Morgan",
                    "age": "12m",
                    "kind": "reply",
                },
            ],
        }), encoding="utf-8")

        self._write_brief([
            {
                "id": "brief-emoji",
                "ts": "2026-12-15T09:05:00+01:00",
                "agent": "Aside",
                "done": "Reacted :thankyou to Selma's weekly sync note",
                "people": ["Selma"],
            },
        ])

        self.personal_cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.personal_cache_file.write_text(json.dumps({
            "version": 1,
            "travelAndAdmin": [
                {
                    "id": "mail-elster",
                    "account": "alex.family@example.com",
                    "timestamp": FIXED_NOW.timestamp() - 86400,
                    "subject": "Mein ELSTER Zertifikat renewal",
                },
            ],
        }), encoding="utf-8")

        reminders_mock = AsyncMock(return_value={
            "ok": True,
            "workCommitments": [],
            "oneOnOneReminders": {},
            "personal": [],
            "personalComingUp": [],
            "personalRoutines": [
                {
                    "id": "due:pill",
                    "source": "Routine",
                    "title": "Pill",
                    "age": "22:00",
                    "kind": "routine",
                    "overdue": False,
                    "prefill": "Mark Pill done",
                    "ts": FIXED_NOW.timestamp() + 3600,
                },
            ],
            "count": 1,
        })

        with patch.object(home_snapshot, "collect_reminders", reminders_mock):
            snap = await home_snapshot.collect_home_snapshot(now_dt=FIXED_NOW, apply_vetting=True)

        work = snap["scopes"]["work"]
        personal = snap["scopes"]["personal"]

        # PR channel/text leak completely blocked
        self.assertEqual([s["id"] for s in work["slackActions"]], ["sl-real"])
        # Work >7d items separated into work.later
        self.assertEqual([f["id"] for f in work["followups"]], ["fu-near"])
        self.assertEqual([c["id"] for c in work["commitments"]], ["cm-near"])
        self.assertEqual({i["id"] for i in work["later"]}, {"fu-far", "cm-far-mar", "cm-far-jan"})
        self.assertEqual(work["counts"]["later"], 3)
        # Slack shortcode scrubber still cleans display titles while work.done/dailySummary are omitted
        self.assertEqual(
            home_snapshot._clean_slack_shortcodes("Reacted :thankyou to Selma's weekly sync note"),
            "Thanked in Slack for Selma's weekly sync note",
        )
        self.assertNotIn("done", work)
        self.assertNotIn("dailySummary", work)
        # Personal later & routines cleanly separated
        self.assertEqual(len(personal["routines"]), 1)
        self.assertEqual(len(personal["later"]), 1)
        self.assertEqual(personal["counts"]["later"], 1)
        # Deterministic fallback briefingLine populated for both scopes
        self.assertTrue(work["briefingLine"])
        self.assertTrue(personal["briefingLine"])
        self.assertNotIn("—", work["briefingLine"])
        self.assertNotIn("—", personal["briefingLine"])



class MissingProfileTests(support.IsolatedBackendTest):
    """Without a personal profile the snapshot still builds: personal rules match nothing, copy stays neutral."""

    def test_snapshot_builds_without_a_profile(self):
        import subprocess
        import sys

        script = (
            "import asyncio, datetime as dt, json, os\n"
            "from tests.backend import support\n"
            "os.environ['ASIDE_RELAY_PROFILE_FILE'] = os.path.join(str(support.TEST_ROOT), 'no-such-profile.json')\n"
            "import home_snapshot, home_freshness\n"
            "now = dt.datetime(2026, 12, 15, 9, 0, tzinfo=dt.timezone.utc)\n"
            "snap = asyncio.run(home_snapshot.collect_snapshot(now_dt=now, apply_vetting=False, timeout=2))\n"
            "resp = home_snapshot.format_response(snap, None, stale=False, refreshing=False)\n"
            "print(json.dumps({\n"
            "  'roster': list(home_snapshot._LEADERSHIP_ROSTER),\n"
            "  'self': sorted(home_freshness.SELF_NAMES),\n"
            "  'scope': home_snapshot.classify_scope(text='ABC-123 sprint planning', default='personal'),\n"
            "  'oneOnOne': resp['scopes']['work'].get('oneOnOne'),\n"
            "  'mail': home_snapshot._personal_prompt_meta('Check refund status')[1],\n"
            "  'school': home_snapshot._personal_prompt_meta('Deutsch test tomorrow')[1],\n"
            "  'calendars': list(home_snapshot.PERSONAL_CALENDAR_TITLES),\n"
            "}))\n"
        )
        root = Path(__file__).resolve().parents[2]
        proc = subprocess.run([sys.executable, "-c", script], cwd=root, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(out["roster"], [])
        self.assertEqual(out["self"], [])
        # No ticket prefixes configured: a key alone proves nothing, but generic work words still do.
        self.assertEqual(out["scope"], "work")
        self.assertEqual(out["oneOnOne"], "")
        self.assertIn("my personal email", out["mail"])
        self.assertEqual(out["school"], "Check the school digest and study plan for: Deutsch test tomorrow")
        self.assertEqual(out["calendars"], ["Family", "Home", "Calendar", "Birthdays"])
