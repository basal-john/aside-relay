"""Freshness rules for the Work "Needs you" list (rules a-d), with fixtures from the live
Work home of 16 Dec 2026 17:48 CET, when seven outdated items showed."""
import datetime as dt
import json
from unittest.mock import AsyncMock, patch

from tests.backend import support
from tests.backend import test_home_snapshot as base

import config
import home_freshness
import home_snapshot
import home_vetting

CET = dt.timezone(dt.timedelta(hours=1))
NOW_16 = dt.datetime(2026, 12, 16, 17, 48, 0, tzinfo=CET)
NOW_17 = dt.datetime(2026, 12, 17, 9, 15, 0, tzinfo=CET)

# The live ledger: last written 11 Dec, five days before the stale Home list.
LEDGER = (
    "# Slack sweep ledger\n"
    "Last sweep: 2026-12-11 07:45 CET (Aside: triage + direct-report-followups 14d). Leads only: check live before acting.\n\n"
    "## Waiting on someone\n"
    "- Sel DM (D000TEST1): said 10 Dec she'd get to ABC-4567 \"today\"; Jira still Review, last updated 26 Nov. Nudged W50, re-check Mon 14 Dec.\n"
    "- Arlo: year-end review checkmark (C000TEST1 thread 1796208715.000100), promised 10 Dec; only \"seen\" so far. Also 1:1 follow-up details promised EOD 10 Dec.\n"
    "- Nolan: XYZ-11761 a11y, said he'd raise it in 3 amigos this week; Backlog, no comments. Re-check Mon. Seth says a11y is parked org-wide (Sel 8 Dec), may be superseded.\n\n"
    "## Nudged in 2026-W50 (do not repeat this week)\n"
    "- Arlo (C000TEST1 thread), Felix (DM), Sel (DM, ABC-4567).\n"
)

ANIL_RECOMMIT = (
    "Yes, Alex, I'm on it and will complete it this week. I'll add a checkmark once it's done."
)
ANIL_UNRELATED = (
    "Alex, 3 of Mira's tickets on the board are done shared from daily s, but I'll make sure "
    "she completes the rest of the backlog daily more tomorrow."
)


def _slack_ts(when: dt.datetime) -> str:
    return f"{when.timestamp():.6f}"


def _inbound(author: str, when: dt.datetime, text: str, channel: str = "D000TEST2", thread_ts=None):
    return {
        "author": author,
        "channel_id": channel,
        "channel": "DM" if channel.startswith("D") else channel,
        "ts": _slack_ts(when),
        "date": when.date().isoformat(),
        "threadTs": thread_ts,
        "text": text,
    }


class HomeFreshnessTests(support.IsolatedBackendTest):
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
        self.enterContext(patch.object(home_snapshot, "_local_now", return_value=NOW_16))
        self.enterContext(patch.object(home_snapshot.store, "_path_override", None))
        home_snapshot.store.reset_memory()
        home_snapshot.store._refresh_task = None
        self.addCleanup(self._cleanup_store)

    _cleanup_store = base.HomeSnapshotTests._cleanup_store
    _write_ledger = base.HomeSnapshotTests._write_ledger
    _write_hex_report = base.HomeSnapshotTests._write_hex_report
    _write_hex_meeting = base.HomeSnapshotTests._write_hex_meeting

    def _write_cache(self, *, inbound=None, jira=None):
        self.slack_file.parent.mkdir(parents=True, exist_ok=True)
        self.slack_file.write_text(json.dumps({
            "version": 1,
            "updatedAt": "2026-12-16T17:45:18+01:00",
            "actionItems": [],
            "recentActivity": {
                "sentMessages": [],
                "recentChannelMessages": [],
                "inboundMessages": inbound or [],
            },
            "jiraStatuses": jira or {},
        }), encoding="utf-8")

    async def _snapshot(self, now: dt.datetime, *, apply_vetting: bool = False):
        with patch.object(home_snapshot, "_local_now", return_value=now):
            return await home_snapshot.collect_snapshot(now_dt=now, apply_vetting=apply_vetting)

    @staticmethod
    def _expired(snap) -> dict[str, dict]:
        return {row["id"]: row for row in snap["freshness"]["expired"]}

    @staticmethod
    def _followups(snap) -> dict[str, dict]:
        return {row["id"]: row for row in snap["scopes"]["work"]["followups"]}

    # ------------------------------------------------------------------ rule a
    async def test_a_counterparty_reply_after_the_ledger_retires_the_lead(self):
        self._write_ledger(LEDGER)
        self._write_cache(
            inbound=[
                _inbound("Arlo", dt.datetime(2026, 12, 16, 8, 36, tzinfo=CET), ANIL_RECOMMIT),
                _inbound("Arlo", dt.datetime(2026, 12, 16, 16, 33, tzinfo=CET), ANIL_UNRELATED),
            ],
            jira={
                "ABC-4567": {"status": "Closed", "resolution": "Done", "updated": "2026-12-14"},
                "XYZ-11761": {
                    "status": "Backlog", "resolution": "", "updated": "2026-12-16",
                    "lastComment": {"author": "Nolan Brook", "created": "2026-12-16T16:21", "text": "3 Amigos outcome"},
                },
            },
        )
        snap = await self._snapshot(NOW_16)
        expired = self._expired(snap)
        followups = self._followups(snap)

        arlo = next(k for k in expired if k.startswith("ledger:wait:arlo:"))
        self.assertEqual(expired[arlo]["rule"], "counterparty-replied")
        self.assertIn("16 Dec 08:36", expired[arlo]["reason"])
        self.assertIn("checkmark", expired[arlo]["reason"])

        nolan = next(k for k in expired if k.startswith("ledger:wait:nolan:"))
        self.assertEqual(expired[nolan]["rule"], "counterparty-replied")
        self.assertIn("XYZ-11761", expired[nolan]["reason"])

        sel = next(k for k in expired if k.startswith("ledger:wait:selma:"))
        self.assertEqual(expired[sel]["rule"], "source-closed")

        self.assertFalse(any(k.startswith("ledger:wait:") for k in followups))
        # Expired leads also leave the compat `todo` projection and never reach the vetting prompt.
        todo_ids = {row["id"] for row in snap["scopes"]["work"]["todo"]}
        self.assertFalse(todo_ids & set(expired))
        candidate_ids = {c["id"] for c in home_vetting.extract_candidates(snap)}
        self.assertFalse(candidate_ids & set(expired))

    async def test_a_unrelated_or_older_messages_do_not_retire_the_lead(self):
        self._write_ledger(LEDGER)
        self._write_cache(
            inbound=[
                # Same person, newer, different topic.
                _inbound("Arlo", dt.datetime(2026, 12, 16, 16, 33, tzinfo=CET), ANIL_UNRELATED),
                # Same topic but before the ledger was written.
                _inbound("Arlo", dt.datetime(2026, 12, 10, 9, 0, tzinfo=CET), ANIL_RECOMMIT),
                # Same topic, newer, but from someone else.
                _inbound("Mira", dt.datetime(2026, 12, 16, 9, 0, tzinfo=CET), "Where is the checkmark list?"),
            ],
            # XYZ-11761 moved after the ledger, but nobody commented: keep it with an honest label.
            jira={"XYZ-11761": {"status": "Backlog", "resolution": "", "updated": "2026-12-16"}},
        )
        snap = await self._snapshot(NOW_16)
        followups = self._followups(snap)
        arlo = next(k for k in followups if k.startswith("ledger:wait:arlo:"))
        self.assertEqual(followups[arlo]["timing"], "Promised 10 Dec")
        nolan = next(k for k in followups if k.startswith("ledger:wait:nolan:"))
        self.assertEqual(followups[nolan]["timing"], "XYZ-11761 moved 16 Dec")
        self.assertIn(nolan, {r["id"] for r in snap["freshness"]["relabelled"]})

    async def test_a_a_reply_inside_the_referenced_thread_counts_without_topic_words(self):
        self._write_ledger(LEDGER)
        self._write_cache(inbound=[
            _inbound("Arlo", dt.datetime(2026, 12, 15, 10, 0, tzinfo=CET), "Ok, will do",
                     channel="C000TEST1", thread_ts="1796208715.000100"),
        ])
        snap = await self._snapshot(NOW_16)
        arlo = next(k for k in self._expired(snap) if k.startswith("ledger:wait:arlo:"))
        self.assertIn("the thread", self._expired(snap)[arlo]["reason"])

    # ------------------------------------------------------------------ rule b
    async def test_b_past_relative_labels_are_resolved_and_never_shown(self):
        self._write_ledger(LEDGER)
        self._write_cache()
        raw = await self._snapshot(NOW_16)
        followups = self._followups(raw)
        nolan = next(k for k in followups if k.startswith("ledger:wait:nolan:"))
        sel = next(k for k in followups if k.startswith("ledger:wait:selma:"))
        # "Re-check Mon" was written Thu 11 Dec, so it meant Mon 14 Dec, which has passed.
        self.assertEqual(followups[nolan]["timing"], "Re-check since 14 Dec")
        self.assertEqual(followups[sel]["timing"], "Re-check since 14 Dec")

        # Even when the LLM editorial pass (run today) wrote "Re-check Mon", it is not served.
        fp = home_vetting.item_fingerprint("work", "followups", followups[nolan])
        self.vetting_file.parent.mkdir(parents=True, exist_ok=True)
        self.vetting_file.write_text(json.dumps({
            "version": 1,
            "vettedAt": "2026-12-16T17:45:19+01:00",
            "items": {nolan: {
                "id": nolan, "fingerprint": fp, "decision": "keep", "confidence": "high",
                "displayTitle": "Check XYZ-11761 a11y with Nolan", "displayMeta": "Re-check Mon",
            }},
        }), encoding="utf-8")
        vetted = await self._snapshot(NOW_16, apply_vetting=True)
        row = self._followups(vetted)[nolan]
        self.assertEqual(row["displayTitle"], "Check XYZ-11761 a11y with Nolan")
        self.assertEqual(row["displayMeta"], "Re-check since 14 Dec")
        self.assertFalse(home_freshness.has_relative_day_label(row["displayMeta"]))

    def test_b_relative_label_helpers(self):
        swept = dt.date(2026, 12, 11)  # Thursday
        self.assertEqual(home_freshness.resolve_recheck_timing("Re-check Mon", swept, dt.date(2026, 12, 12)), "Re-check Mon 14 Dec")
        self.assertEqual(home_freshness.resolve_recheck_timing("Re-check Mon", swept, dt.date(2026, 12, 14)), "Re-check today")
        self.assertEqual(home_freshness.resolve_recheck_timing("Re-check Mon", swept, dt.date(2026, 12, 16)), "Re-check since 14 Dec")
        self.assertEqual(home_freshness.resolve_recheck_timing("Promised 10 Dec", swept, dt.date(2026, 12, 16)), "Promised 10 Dec")
        today = dt.date(2026, 12, 16)
        self.assertTrue(home_freshness.meta_is_stale("Re-check Mon", written_on=today, today=today))
        self.assertTrue(home_freshness.meta_is_stale("Tomorrow", written_on=dt.date(2026, 12, 15), today=today))
        self.assertTrue(home_freshness.meta_is_stale("Due 15 Dec", written_on=today, today=today))
        self.assertFalse(home_freshness.meta_is_stale("Due 17 Dec", written_on=today, today=today))
        self.assertFalse(home_freshness.meta_is_stale("Promised 10 Dec", written_on=today, today=today))
        self.assertFalse(home_freshness.meta_is_stale("Nudged W50", written_on=today, today=today))
        # "by Friday" said on Wed 9 Dec meant Fri 11 Dec; it must not roll forward to next Friday.
        label, kind, _ = home_snapshot._classify_timeline("by Friday", today, ref_date=dt.date(2026, 12, 9))
        self.assertEqual((label, kind), ("Overdue · 11 Dec", "overdue"))
        label, kind, _ = home_snapshot._classify_timeline("by Friday", today, ref_date=today)
        self.assertEqual((label, kind), ("Due Fri 18 Dec", "soon"))

    # ------------------------------------------------------------------ rule c
    def _write_dailies(self):
        self._write_hex_meeting(
            "2026-12-15 0900 Daily.md",
            "# Daily\n\n### Next Steps\n- (You) Complete pending work and vacation handovers [decided @09:12]\n",
        )
        self._write_hex_meeting(
            "2026-12-16 0900 Daily.md",
            "# Daily\n\n### Next Steps\n"
            "- (You) Extract and review the shadow-mode votes and hand the work over to Tony after vacation [decided @09:08]\n",
        )

    async def test_c_meeting_items_age_out_after_their_working_day(self):
        self._write_dailies()
        self._write_cache()
        snap = await self._snapshot(NOW_16)
        titles = [c["title"] for c in snap["scopes"]["work"]["commitments"]]
        self.assertIn("Extract and review the shadow-mode votes and hand the work over to Tony after vacation", titles)
        self.assertNotIn("Complete pending work and vacation handovers", titles)
        aged = {row["title"]: row["rule"] for row in snap["freshness"]["expired"]}
        self.assertEqual(aged["Complete pending work and vacation handovers"], "meeting-aged")

        # The next morning, yesterday's Daily item ages out too.
        snap17 = await self._snapshot(NOW_17)
        titles17 = [c["title"] for c in snap17["scopes"]["work"]["commitments"]]
        self.assertFalse(any("shadow-mode votes" in t for t in titles17))

    async def test_c_a_meeting_today_that_repeats_the_item_keeps_it(self):
        self._write_dailies()
        self._write_hex_meeting(
            "2026-12-16 1400 Handover sync.md",
            "# Handover sync\n\n### Next Steps\n- (You) Finish the pending vacation handovers for the team [decided @14:20]\n",
        )
        self._write_cache()
        snap = await self._snapshot(NOW_16)
        aged = {row["title"] for row in snap["freshness"]["expired"]}
        self.assertNotIn("Complete pending work and vacation handovers", aged)

    async def test_c_hex_no_nudge_commitment_is_not_listed(self):
        self._write_hex_report(
            "2026-12-16 1133 1on1 - Arlo X Alex.md",
            "```json\n" + json.dumps({
                "meeting": "2026-12-16 1133 1on1 - Arlo X Alex",
                "title": "1on1 : Arlo X Alex",
                "date": "2026-12-16",
                "items": [
                    {
                        "id": "A2", "group": "you", "owner": "Alex",
                        "action": "Give Arlo the exact review queue numbers", "due": "not stated",
                        "status": "Not given in the call; Arlo agreed to review the queue as bandwidth allows",
                        "move": "no_nudge", "move_detail": "Arlo already took the queue at 10:36",
                        "execution": {"state": "proposed"},
                    },
                    {
                        "id": "A3", "group": "you", "owner": "Alex",
                        "action": "Share the ABC backlog priorities with Arlo", "due": "2026-12-17",
                        "move": "slack", "execution": {"state": "proposed"},
                    },
                ],
            }) + "\n```\n",
        )
        self._write_cache()
        snap = await self._snapshot(NOW_16)
        titles = [c["title"] for c in snap["scopes"]["work"]["commitments"]]
        self.assertNotIn("Give Arlo the exact review queue numbers", titles)
        self.assertIn("Share the ABC backlog priorities with Arlo", titles)

    # ------------------------------------------------------------------ rule d
    async def test_d_only_chats_waiting_on_the_user_count(self):
        async def list_sessions():
            return {"items": [
                {"id": "s-retro", "title": "Aside Retro skill review", "status": "idle", "unread": True, "mtime": NOW_16.timestamp() - 600},
                {"id": "s-run", "title": "ABC nightly triage", "status": "running", "unread": True, "mtime": NOW_16.timestamp() - 60},
                {"id": "s-wait", "title": "Approve the ABC backlog cleanup", "status": "waiting", "suspensionKind": "approval", "mtime": NOW_16.timestamp() - 30},
            ]}

        res = await home_snapshot.collect_aside_pending(NOW_16, list_sessions_fn=list_sessions)
        ids = [row["id"] for row in res["workCommitments"]]
        self.assertEqual(ids, ["aside:s-wait"])
        self.assertEqual(res["workCommitments"][0]["timeline"], "Needs reply")


class SlackFeederFreshnessTests(support.IsolatedBackendTest):
    def test_inbound_messages_and_ledger_refs_feed_rule_a(self):
        import importlib.util
        from pathlib import Path

        spec = importlib.util.spec_from_file_location(
            "refresh_slack_sweep_cache",
            Path(__file__).resolve().parents[2] / "scripts" / "refresh_slack_sweep_cache.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        ledger = self.root / "ledger.md"
        ledger.write_text(LEDGER, encoding="utf-8")
        self.assertEqual(mod.ledger_slack_refs(ledger), [
            {"channel": "D000TEST1", "thread_ts": None},
            {"channel": "C000TEST1", "thread_ts": "1796208715.000100"},
        ])
        script = mod.render_ego_script(60, mod.ledger_slack_refs(ledger))
        self.assertIn('"thread_ts": "1796208715.000100"', script)
        self.assertNotIn("chat.post", script)

        recommit_ts = _slack_ts(dt.datetime(2026, 12, 16, 8, 36, tzinfo=CET))
        raw = {
            "selfUserId": "USELF",
            "userNames": {"UANIL": "Arlo"},
            "dms": [{
                "channel_id": "D000TEST2",
                "messages": [
                    {"ts": _slack_ts(dt.datetime(2026, 12, 16, 9, 0, tzinfo=CET)), "user": "USELF", "authorName": "Alex Example", "text": "Thanks"},
                ],
                "replies": [],
                "threads": [[
                    {"ts": recommit_ts, "thread_ts": "1797000000.000100", "user": "UANIL", "authorName": "Arlo", "text": ANIL_RECOMMIT},
                    {"ts": _slack_ts(dt.datetime(2026, 12, 16, 8, 40, tzinfo=CET)), "user": "UBOT", "bot_id": "B1", "is_bot": True, "authorName": "Jira", "text": "bot"},
                ]],
            }],
            "mentions": [],
            "ledgerRefs": [{"channel_id": "C000TEST1", "thread_ts": "1796208715.000100", "messages": []}],
        }
        payload = mod.build_slack_cache_payload(raw, now_dt=NOW_16)
        inbound = payload["recentActivity"]["inboundMessages"]
        self.assertEqual([(m["author"], m["ts"]) for m in inbound], [("Arlo", recommit_ts)])
        self.assertEqual(inbound[0]["threadTs"], "1797000000.000100")

        # The same messages reach the LLM verifier as evidence (inside the existing char budget).
        cache = self.root / "cache.json"
        cache.write_text(json.dumps(payload), encoding="utf-8")
        rows = home_vetting._read_slack_inbound_messages(cache, NOW_16)
        self.assertEqual(rows[0]["from"], "Arlo")
        self.assertIn("checkmark", rows[0]["text"])
