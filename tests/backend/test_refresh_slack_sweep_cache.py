"""Unit and integration tests for scripts/refresh_slack_sweep_cache.py."""
from __future__ import annotations

import datetime as dt
import fcntl
import io
import json
import os
import stat
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import AsyncMock, MagicMock, patch

from tests.backend import support

import config
import home_snapshot
from scripts import refresh_slack_sweep_cache as feeder


FIXED_NOW = dt.datetime(2026, 12, 15, 10, 0, 0, tzinfo=dt.timezone(dt.timedelta(hours=1)))
NOW_EPOCH = FIXED_NOW.timestamp()


def _ts(offset_seconds: float) -> str:
    """Return a Slack-style timestamp string offset from FIXED_NOW."""
    return f"{NOW_EPOCH + offset_seconds:.6f}"


class RefreshSlackSweepCacheTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.cache_file = self.root / "state" / "slack-sweep-cache.json"
        self.snapshot_file = self.root / "state" / "home-snapshot.json"
        self.dismissed_file = self.root / "state" / "home-dismissed.json"
        self.brief_file = self.root / "daily-brief" / "entries.jsonl"
        self.ledger_file = self.root / "slack-sweep" / "ledger.md"
        self.hex_reports_dir = self.root / "hex" / "action-reports"
        self.hex_meetings_dir = self.root / "hex" / "meetings"
        self.one_on_one_file = self.root / "t3-automations" / "one-on-one.jsonl"
        self.off_file = self.root / "orca-config" / "OFF"
        self.lock_state_dir = self.root / "orca-state"

        self.enterContext(patch.object(config, "SLACK_SWEEP_CACHE_FILE", self.cache_file))
        self.enterContext(patch.object(config, "HOME_SNAPSHOT_FILE", self.snapshot_file))
        self.enterContext(patch.object(config, "HOME_DISMISSED_FILE", self.dismissed_file))
        self.enterContext(patch.object(config, "BASAL_BRIEF_FILE", self.brief_file))
        self.enterContext(patch.object(config, "SLACK_SWEEP_LEDGER_FILE", self.ledger_file))
        self.enterContext(patch.object(config, "HEX_ACTION_REPORTS_DIR", self.hex_reports_dir))
        self.enterContext(patch.object(config, "HEX_MEETINGS_DIR", self.hex_meetings_dir))
        self.enterContext(patch.object(config, "ONE_ON_ONE_STATE_FILE", self.one_on_one_file))
        self.enterContext(patch.object(feeder, "_local_now", return_value=FIXED_NOW))
        self.enterContext(patch.object(home_snapshot, "_local_now", return_value=FIXED_NOW))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "ASIDE_RELAY_SLACK_OFF_FILE": str(self.off_file),
                    "ORCA_PRECHECK_STATE_DIR": str(self.lock_state_dir),
                    "ASIDE_RELAY_ASSUME_AWAKE": "0",
                    "ORCA_PRECHECK_ASSUME_AWAKE": "0",
                },
            )
        )

    # ------------------------------------------------------------------
    # Pure transformation tests: To-dos, DMs, Mentions, Dedup, Markup
    # ------------------------------------------------------------------
    def test_todos_due_and_action_and_error_and_pr_filtering(self):
        ts_due = _ts(-3600)
        ts_action = _ts(-1800)
        ts_pr = _ts(-900)
        ts_err = _ts(-600)

        raw = {
            "todos": [
                {
                    "item_type": "message",
                    "item_id": "C000TEST1",
                    "ts": ts_due,
                    "date_due": int(NOW_EPOCH + 7200),
                    "permalink": f"https://example.slack.com/archives/C000TEST1/p{ts_due.replace('.', '')}",
                    "channel": {"id": "C000TEST1", "kind": "channel", "name": "team-internal", "label": "#team-internal"},
                    "target": {
                        "ts": ts_due,
                        "user": "U111",
                        "authorName": "Nolan",
                        "resolvedText": "Confirm Q1 budget allocation with platform leads",
                        "rawText": "Confirm Q1 budget allocation with platform leads",
                    },
                },
                {
                    "item_type": "message",
                    "item_id": "D000TEST1",
                    "ts": ts_action,
                    "date_due": 0,
                    "permalink": f"https://example.slack.com/archives/D000TEST1/p{ts_action.replace('.', '')}",
                    "channel": {"id": "D000TEST1", "kind": "dm", "name": None, "label": "DM with Selma"},
                    "target": {
                        "ts": ts_action,
                        "user": "U222",
                        "authorName": "Selma",
                        "resolvedText": "Share handover checklist before Friday",
                        "rawText": "Share handover checklist before Friday",
                    },
                },
                {
                    "item_type": "message",
                    "item_id": "C000TEST1",
                    "ts": ts_pr,
                    "date_due": 0,
                    "permalink": f"https://example.slack.com/archives/C000TEST1/p{ts_pr.replace('.', '')}",
                    "channel": {"id": "C000TEST1", "kind": "channel", "name": "team-internal", "label": "#team-internal"},
                    "target": {
                        "ts": ts_pr,
                        "user": "U333",
                        "authorName": "Felix",
                        "resolvedText": "Please review core-lib#27069 PR comments",
                        "rawText": "Please review https://github.com/acme-org/core-lib/pull/27069",
                    },
                },
                {
                    "item_type": "message",
                    "item_id": "C000TEST1",
                    "ts": ts_err,
                    "error": "channel_not_found",
                },
            ],
            "dms": [],
            "mentions": [],
        }

        payload = feeder.build_slack_cache_payload(raw, now_dt=FIXED_NOW)
        self.assertEqual(payload["version"], 1)
        self.assertEqual(payload["source"], "bb-slack-sweep-feeder")
        self.assertEqual(payload["updatedAt"], FIXED_NOW.isoformat(timespec="seconds"))
        self.assertEqual(payload["counts"], {"todos": 2, "dms": 0, "mentions": 0, "actionItems": 2})

        items = payload["actionItems"]
        # `due` (priority 1) sorts ahead of `action` (priority 2)
        self.assertEqual([i["kind"] for i in items], ["due", "action"])
        self.assertEqual(items[0]["id"], f"slack-todo:C000TEST1:{ts_due}")
        self.assertEqual(items[0]["title"], "Nolan in #team-internal: Confirm Q1 budget allocation with platform leads")
        self.assertEqual(items[0]["scope"], "work")
        self.assertIn(items[0]["url"], items[0]["prefill"])
        self.assertIn("Nolan", items[0]["prefill"])

        self.assertEqual(items[1]["id"], f"slack-todo:D000TEST1:{ts_action}")
        self.assertEqual(items[1]["title"], "Selma DM: Share handover checklist before Friday")
        self.assertEqual(items[1]["scope"], "work")

    def test_dms_unanswered_threads_reactions_bots_acks_and_pr_noise(self):
        ts_open = _ts(-1200)
        ts_parent_basal = _ts(-2400)
        ts_thread_reply = _ts(-600)
        ts_basal_replied_thread = _ts(-300)
        ts_reacted = _ts(-1500)
        ts_ack_thanks = _ts(-1000)
        ts_ack_ok = _ts(-950)
        ts_ack_emoji = _ts(-900)
        ts_ack_question = _ts(-850)
        ts_pr_url = _ts(-800)
        ts_old = _ts(-(8 * 86400))

        raw = {
            "dms": [
                # 1. Unanswered top-level DM (plus ignored channel_join subtype)
                {
                    "channel_id": "D_OPEN",
                    "messages": [
                        {"ts": _ts(-1100), "user": "U222", "subtype": "channel_join", "text": "joined"},
                        {
                            "ts": ts_open,
                            "user": "U222",
                            "authorName": "Selma",
                            "text": "Can we move our 1:1 to Thursday?",
                            "reply_count": 0,
                            "reactions": [],
                        },
                    ],
                    "replies": [],
                },
                # 2. Thread reply under Alex's last top-level DM -> MUST be caught with thread_ts permalink
                {
                    "channel_id": "D_THREAD_OPEN",
                    "messages": [
                        {
                            "ts": ts_parent_basal,
                            "user": feeder.SELF_USER_ID,
                            "authorName": "Alex",
                            "text": "Did Morgan confirm the headcount?",
                            "reply_count": 1,
                        },
                    ],
                    "replies": [
                        {
                            "ts": ts_parent_basal,
                            "thread_ts": ts_parent_basal,
                            "user": feeder.SELF_USER_ID,
                            "authorName": "Alex",
                            "text": "Did Morgan confirm the headcount?",
                        },
                        {
                            "ts": ts_thread_reply,
                            "thread_ts": ts_parent_basal,
                            "user": "U111",
                            "authorName": "Nolan",
                            "text": "Not yet, he asked for your hiring rubric today.",
                            "reactions": [],
                        },
                    ],
                },
                # 3. Alex already replied in thread -> MUST be suppressed
                {
                    "channel_id": "D_THREAD_CLOSED",
                    "messages": [
                        {
                            "ts": _ts(-3600),
                            "user": "U333",
                            "authorName": "Mira",
                            "text": "Should we cancel testcing?",
                            "reply_count": 1,
                        },
                    ],
                    "replies": [
                        {
                            "ts": _ts(-3600),
                            "thread_ts": _ts(-3600),
                            "user": "U333",
                            "authorName": "Mira",
                            "text": "Should we cancel testcing?",
                        },
                        {
                            "ts": ts_basal_replied_thread,
                            "thread_ts": _ts(-3600),
                            "user": feeder.SELF_USER_ID,
                            "authorName": "Alex",
                            "text": "Yes, canceled it.",
                        },
                    ],
                },
                # 4. Alex reacted on DM -> MUST be suppressed
                {
                    "channel_id": "D_REACTED",
                    "messages": [
                        {
                            "ts": ts_reacted,
                            "user": "U444",
                            "authorName": "Arlo",
                            "text": "Updated the Jira board for sprint 24",
                            "reply_count": 0,
                            "reactions": [{"name": "white_check_mark", "users": [feeder.SELF_USER_ID]}],
                        },
                    ],
                    "replies": [],
                },
                # 5. Bot DM -> suppressed
                {
                    "channel_id": "D_BOT",
                    "messages": [
                        {
                            "ts": _ts(-700),
                            "user": "USLACKBOT",
                            "is_bot": True,
                            "authorName": "Slackbot",
                            "text": "Reminder: submit expenses",
                        },
                    ],
                    "replies": [],
                },
                # 6. Trivial closing acks -> suppressed
                {
                    "channel_id": "D_ACK_1",
                    "messages": [{"ts": ts_ack_thanks, "user": "U555", "authorName": "Felix", "text": "Thanks!"}],
                    "replies": [],
                },
                {
                    "channel_id": "D_ACK_2",
                    "messages": [{"ts": ts_ack_ok, "user": "U555", "authorName": "Felix", "text": "ok"}],
                    "replies": [],
                },
                {
                    "channel_id": "D_ACK_3",
                    "messages": [{"ts": ts_ack_emoji, "user": "U555", "authorName": "Felix", "text": "👍"}],
                    "replies": [],
                },
                # 7. Non-trivial ack with question -> KEPT
                {
                    "channel_id": "D_KEEP_QUESTION",
                    "messages": [
                        {
                            "ts": ts_ack_question,
                            "user": "U555",
                            "authorName": "Felix",
                            "text": "Thanks, can you check this?",
                        },
                    ],
                    "replies": [],
                },
                # 8. Pure GitHub PR URL post -> suppressed
                {
                    "channel_id": "D_PR_URL",
                    "messages": [
                        {
                            "ts": ts_pr_url,
                            "user": "U666",
                            "authorName": "Ezra",
                            "text": "https://github.com/acme-org/core-lib/pull/27100",
                            "rawText": "<https://github.com/acme-org/core-lib/pull/27100>",
                        },
                    ],
                    "replies": [],
                },
                # 9. Stale DM (>7 days) -> suppressed
                {
                    "channel_id": "D_OLD",
                    "messages": [
                        {
                            "ts": ts_old,
                            "user": "U777",
                            "authorName": "Morgan",
                            "text": "Old question from last week",
                        },
                    ],
                    "replies": [],
                },
            ],
        }

        payload = feeder.build_slack_cache_payload(raw, now_dt=FIXED_NOW)
        self.assertEqual(payload["counts"], {"todos": 0, "dms": 3, "mentions": 0, "actionItems": 3})

        by_id = {item["id"]: item for item in payload["actionItems"]}
        self.assertIn(f"slack-dm:D_THREAD_OPEN:{ts_thread_reply}", by_id)
        self.assertIn(f"slack-dm:D_KEEP_QUESTION:{ts_ack_question}", by_id)
        self.assertIn(f"slack-dm:D_OPEN:{ts_open}", by_id)

        thread_item = by_id[f"slack-dm:D_THREAD_OPEN:{ts_thread_reply}"]
        self.assertEqual(thread_item["kind"], "reply")
        self.assertIn(f"?thread_ts={ts_parent_basal}&cid=D_THREAD_OPEN", thread_item["url"])
        self.assertTrue(thread_item["prefill"].startswith("Draft a Slack reply to Nolan ("))

        question_item = by_id[f"slack-dm:D_KEEP_QUESTION:{ts_ack_question}"]
        self.assertEqual(question_item["title"], "Felix: Thanks, can you check this?")

    def test_mentions_suppression_markup_cleanup_and_cross_category_dedup(self):
        ts_dup_todo = _ts(-2000)
        ts_dup_dm = _ts(-1800)
        ts_open_mention = _ts(-1000)
        ts_replied_thread = _ts(-1500)
        ts_replied_channel = _ts(-1400)
        ts_reacted_mention = _ts(-1300)
        ts_pr_mention = _ts(-1200)
        ts_old_mention = _ts(-(4 * 86400))

        raw = {
            "userNames": {"U111": "Nolan", "U222": "Selma", "U888": "Morgan"},
            "todos": [
                {
                    "item_type": "message",
                    "item_id": "C_SHARED",
                    "ts": ts_dup_todo,
                    "date_due": 0,
                    "permalink": f"https://example.slack.com/archives/C_SHARED/p{ts_dup_todo.replace('.', '')}",
                    "channel": {"id": "C_SHARED", "kind": "channel", "name": "team-leadership"},
                    "target": {
                        "ts": ts_dup_todo,
                        "user": "U888",
                        "authorName": "Morgan",
                        "rawText": "Review <https://example.com/q1|Q1 Roadmap Docs> with <@U111|Nolan> &amp; <@U222>",
                        "resolvedText": "Review <https://example.com/q1|Q1 Roadmap Docs> with <@U111|Nolan> &amp; <@U222>",
                    },
                },
            ],
            "dms": [
                {
                    "channel_id": "D_SHARED",
                    "messages": [
                        {
                            "ts": ts_dup_dm,
                            "user": "U222",
                            "authorName": "Selma",
                            "text": "Need your feedback on team training plan",
                        },
                    ],
                    "replies": [],
                },
            ],
            "mentions": [
                # Duplicate of To-do -> To-do wins
                {
                    "channel_id": "C_SHARED",
                    "channel_name": "team-leadership",
                    "ts": ts_dup_todo,
                    "message": {
                        "ts": ts_dup_todo,
                        "user": "U888",
                        "authorName": "Morgan",
                        "text": "Review Q1 Roadmap Docs",
                    },
                    "replies": [],
                    "recentMessages": [],
                },
                # Duplicate of DM -> DM wins
                {
                    "channel_id": "D_SHARED",
                    "channel_name": "dm",
                    "ts": ts_dup_dm,
                    "message": {
                        "ts": ts_dup_dm,
                        "user": "U222",
                        "authorName": "Selma",
                        "text": "Need your feedback on team training plan",
                    },
                    "replies": [],
                    "recentMessages": [],
                },
                # Open unanswered mention with Slack markup
                {
                    "channel_id": "C000TEST1",
                    "channel_name": "team-internal",
                    "ts": ts_open_mention,
                    "message": {
                        "ts": ts_open_mention,
                        "user": "U888",
                        "authorName": "Morgan",
                        "rawText": "<!subteam^S0000TEST> please align on <https://example.com/doc|Testing Standard> in <#C000TEST1|team-internal>",
                        "text": "<!subteam^S0000TEST> please align on <https://example.com/doc|Testing Standard> in <#C000TEST1|team-internal>",
                        "reactions": [],
                    },
                    "replies": [],
                    "recentMessages": [],
                },
                # Thread mention NOT suppressed by unrelated top-level Alex message
                {
                    "channel_id": "C000TEST1",
                    "channel_name": "team-internal",
                    "ts": _ts(-1100),
                    "thread_ts": _ts(-1900),
                    "message": {
                        "ts": _ts(-1100),
                        "thread_ts": _ts(-1900),
                        "user": "U111",
                        "authorName": "Nolan",
                        "text": "@Alex can you sign off on the Q1 training budget?",
                        "reactions": [],
                    },
                    "replies": [
                        {"ts": _ts(-1900), "user": "U222", "text": "Training budget thread"},
                        {"ts": _ts(-1100), "thread_ts": _ts(-1900), "user": "U111", "text": "@Alex can you sign off on the Q1 training budget?"},
                    ],
                    "recentMessages": [
                        {"ts": _ts(-500), "user": feeder.SELF_USER_ID, "text": "Unrelated top-level announcement"},
                    ],
                },
                # Mention suppressed because Alex replied in thread
                {
                    "channel_id": "C_QE",
                    "channel_name": "team-internal",
                    "ts": ts_replied_thread,
                    "thread_ts": ts_replied_thread,
                    "message": {
                        "ts": ts_replied_thread,
                        "user": "U111",
                        "authorName": "Nolan",
                        "text": "@Alex can we postpone the retro?",
                    },
                    "replies": [
                        {"ts": ts_replied_thread, "user": "U111", "text": "@Alex can we postpone the retro?"},
                        {"ts": _ts(-1450), "user": feeder.SELF_USER_ID, "text": "Yes, moved to Monday."},
                    ],
                    "recentMessages": [],
                },
                # Top-level mention suppressed because Alex replied in channel timeline
                {
                    "channel_id": "C_QE",
                    "channel_name": "team-internal",
                    "ts": ts_replied_channel,
                    "message": {
                        "ts": ts_replied_channel,
                        "user": "U111",
                        "authorName": "Nolan",
                        "text": "@Alex are we joining the sync?",
                    },
                    "replies": [],
                    "recentMessages": [
                        {"ts": _ts(-1350), "user": feeder.SELF_USER_ID, "text": "Joining in 2 mins"},
                    ],
                },
                # Mention suppressed because Alex reacted
                {
                    "channel_id": "C_QE",
                    "channel_name": "team-internal",
                    "ts": ts_reacted_mention,
                    "message": {
                        "ts": ts_reacted_mention,
                        "user": "U222",
                        "authorName": "Selma",
                        "text": "@Alex FYI staging deploy is green",
                        "reactions": [{"name": "+1", "users": [feeder.SELF_USER_ID]}],
                    },
                    "replies": [],
                    "recentMessages": [],
                },
                # PR review announcement mention -> filtered
                {
                    "channel_id": "C_QE",
                    "channel_name": "team-internal",
                    "ts": ts_pr_mention,
                    "message": {
                        "ts": ts_pr_mention,
                        "user": "U111",
                        "authorName": "Nolan",
                        "rawText": "<!subteam^S0000TEST> ready for review: <https://github.com/acme-org/acme-app/pull/4321|PR #4321>",
                        "text": "@test-team ready for review: PR #4321",
                    },
                    "replies": [],
                    "recentMessages": [],
                },
                # Stale mention (>3 days) -> filtered
                {
                    "channel_id": "C_QE",
                    "channel_name": "team-internal",
                    "ts": ts_old_mention,
                    "message": {
                        "ts": ts_old_mention,
                        "user": "U888",
                        "authorName": "Morgan",
                        "text": "@Alex old ping",
                    },
                    "replies": [],
                    "recentMessages": [],
                },
            ],
        }

        payload = feeder.build_slack_cache_payload(raw, now_dt=FIXED_NOW)
        self.assertEqual(payload["counts"], {"todos": 1, "dms": 1, "mentions": 2, "actionItems": 4})

        ids = [item["id"] for item in payload["actionItems"]]
        # reply items newest-first (mentions at -1000, -1100; dm at -1800), then action (todo at -2000)
        self.assertEqual(
            ids,
            [
                f"slack-mention:C000TEST1:{ts_open_mention}",
                f"slack-mention:C000TEST1:{_ts(-1100)}",
                f"slack-dm:D_SHARED:{ts_dup_dm}",
                f"slack-todo:C_SHARED:{ts_dup_todo}",
            ],
        )

        mention_item = payload["actionItems"][0]
        self.assertEqual(
            mention_item["title"],
            "Morgan in #team-internal: @test-team please align on Testing Standard in #team-internal",
        )
        self.assertIn("Review Slack mention from Morgan in #team-internal (", mention_item["prefill"])

        todo_item = payload["actionItems"][3]
        self.assertEqual(
            todo_item["title"],
            "Morgan in #team-leadership: Review Q1 Roadmap Docs with @Nolan & @Selma",
        )

    def test_is_trivial_ack_cases(self):
        for ack in ("Thanks!", "ok", "👍", ":thumbsup:", "Got it, thanks!", "Sounds good", "will do", "noted", "all good"):
            self.assertTrue(feeder.is_trivial_ack(ack), f"expected trivial ack: {ack!r}")
        for keep in ("Thanks, can you check this?", "ok?", "Need your approval today", "Call me asap"):
            self.assertFalse(feeder.is_trivial_ack(keep), f"expected actionable message: {keep!r}")

    def test_cap_max_action_items(self):
        dms = [
            {
                "channel_id": f"D{idx:04d}",
                "messages": [
                    {
                        "ts": _ts(-100 - idx),
                        "user": f"U{idx:04d}",
                        "authorName": f"User{idx}",
                        "text": f"Follow up on leadership topic #{idx}",
                    }
                ],
                "replies": [],
            }
            for idx in range(30)
        ]
        payload = feeder.build_slack_cache_payload({"dms": dms}, now_dt=FIXED_NOW)
        self.assertEqual(len(payload["actionItems"]), feeder.MAX_ACTION_ITEMS)
        self.assertEqual(payload["counts"]["actionItems"], feeder.MAX_ACTION_ITEMS)
        self.assertEqual(payload["counts"]["dms"], feeder.MAX_ACTION_ITEMS)

    # ------------------------------------------------------------------
    # Ego Lite subprocess runner & JS safety invariants
    # ------------------------------------------------------------------
    def test_rendered_js_enforces_read_only_and_cleanup(self):
        js = feeder.render_ego_script(120)
        self.assertIn("Aside Relay: Slack cache", js)
        self.assertIn("task.finish({ keep: [] })", js)
        self.assertIn("READ_ONLY_METHODS", js)
        self.assertNotIn("saved.update", js)
        self.assertNotIn("saved.markCompleted", js)
        self.assertNotIn("chat.postMessage", js)
        self.assertNotIn("reactions.add", js)
        # DM conversations.history must omit `oldest`
        self.assertIn("conversations.history', { channel: ch, limit: 20 }", js)

    def test_fetch_raw_slack_state_success_and_always_runs_close_idle(self):
        sample_raw = {"workspace": feeder.TEAM_ID, "todos": [], "dms": [], "mentions": []}
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[0] == feeder.EGO_BIN:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=f"noise\n{feeder.MARKER}{json.dumps(sample_raw)}\n",
                    stderr="",
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with patch("scripts.refresh_slack_sweep_cache.subprocess.run", side_effect=fake_run):
            result = feeder.fetch_raw_slack_state(
                soft_timeout=60,
                lock_path=self.lock_state_dir / "ego-slack.lock",
            )

        self.assertEqual(result, sample_raw)
        self.assertEqual(calls[0], [feeder.EGO_BIN, "nodejs"])
        self.assertEqual(calls[1], [feeder.EGO_CLOSE_BIN, "--close-space", feeder.SLACK_SPACE])

    def test_fetch_raw_slack_state_needs_login_raises_and_closes_space(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[0] == feeder.EGO_BIN:
                return subprocess.CompletedProcess(
                    cmd,
                    1,
                    stdout="",
                    stderr="Error: Slack web is not signed in to T0000TEST (needs-login) token=xoxc-SECRET",
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with patch("scripts.refresh_slack_sweep_cache.subprocess.run", side_effect=fake_run):
            with self.assertRaises(feeder.SlackFetchError) as ctx:
                feeder.fetch_raw_slack_state(lock_path=self.lock_state_dir / "ego-slack.lock")

        self.assertIn("needs login", str(ctx.exception).lower())
        self.assertNotIn("xoxc-SECRET", str(ctx.exception))
        self.assertEqual(calls[-1], [feeder.EGO_CLOSE_BIN, "--close-space", feeder.SLACK_SPACE])

    def test_fetch_raw_slack_state_timeout_and_invalid_json_and_api_error(self):
        # 1. Timeout still runs ego-close-idle
        calls = []

        def fake_timeout(cmd, **kwargs):
            calls.append(cmd)
            if cmd[0] == feeder.EGO_BIN:
                raise subprocess.TimeoutExpired(cmd, 150)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with patch("scripts.refresh_slack_sweep_cache.subprocess.run", side_effect=fake_timeout):
            with self.assertRaises(feeder.SlackFetchError):
                feeder.fetch_raw_slack_state(lock_path=self.lock_state_dir / "ego-slack.lock")
        self.assertEqual(calls[-1], [feeder.EGO_CLOSE_BIN, "--close-space", feeder.SLACK_SPACE])

        # 2. Invalid JSON raises SlackFetchError
        def fake_bad_json(cmd, **kwargs):
            if cmd[0] == feeder.EGO_BIN:
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{feeder.MARKER}{{bad json\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with patch("scripts.refresh_slack_sweep_cache.subprocess.run", side_effect=fake_bad_json):
            with self.assertRaises(feeder.SlackFetchError):
                feeder.fetch_raw_slack_state(lock_path=self.lock_state_dir / "ego-slack.lock")

        # 3. Slack API error in stderr raises SlackFetchError even if marker printed
        def fake_api_err(cmd, **kwargs):
            if cmd[0] == feeder.EGO_BIN:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout=f"{feeder.MARKER}{{}}\n",
                    stderr="Slack saved.list failed: invalid_auth",
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with patch("scripts.refresh_slack_sweep_cache.subprocess.run", side_effect=fake_api_err):
            with self.assertRaises(feeder.SlackFetchError):
                feeder.fetch_raw_slack_state(lock_path=self.lock_state_dir / "ego-slack.lock")

    # ------------------------------------------------------------------
    # Guards: OFF-switch, dark wake, mutex contention, failure preservation
    # ------------------------------------------------------------------
    def test_off_switch_skips_cleanly_and_preserves_cache(self):
        self.off_file.parent.mkdir(parents=True, exist_ok=True)
        self.off_file.write_text("paused\n", encoding="utf-8")
        sentinel = {"version": 1, "actionItems": [{"id": "keep-me"}]}
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.cache_file.write_text(json.dumps(sentinel), encoding="utf-8")

        fetch_mock = MagicMock()
        out = io.StringIO()
        with patch.object(feeder, "fetch_raw_slack_state", fetch_mock), redirect_stdout(out):
            rc = feeder.main(["--output", str(self.cache_file), "--no-snapshot"])

        self.assertEqual(rc, 0)
        self.assertIn("OFF switch", out.getvalue())
        fetch_mock.assert_not_called()
        self.assertEqual(json.loads(self.cache_file.read_text(encoding="utf-8")), sentinel)

    def test_dark_wake_skips_cleanly_and_preserves_cache(self):
        sentinel = {"version": 1, "actionItems": [{"id": "keep-dark-wake"}]}
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.cache_file.write_text(json.dumps(sentinel), encoding="utf-8")

        pmset_dark = subprocess.CompletedProcess(
            ["/usr/bin/pmset", "-g", "systemstate"],
            0,
            stdout="System State:\n  Capabilities: Disk Network\n",
            stderr="",
        )
        fetch_mock = MagicMock()
        out = io.StringIO()
        with (
            patch("scripts.refresh_slack_sweep_cache.subprocess.run", return_value=pmset_dark),
            patch.object(feeder, "fetch_raw_slack_state", fetch_mock),
            redirect_stdout(out),
        ):
            rc = feeder.main(["--output", str(self.cache_file), "--no-snapshot"])

        self.assertEqual(rc, 0)
        self.assertIn("dark wake", out.getvalue().lower())
        fetch_mock.assert_not_called()
        self.assertEqual(json.loads(self.cache_file.read_text(encoding="utf-8")), sentinel)

    def test_lock_contention_skips_cleanly_and_preserves_cache(self):
        sentinel = {"version": 1, "actionItems": [{"id": "keep-locked"}]}
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.cache_file.write_text(json.dumps(sentinel), encoding="utf-8")

        self.lock_state_dir.mkdir(parents=True, exist_ok=True)
        lock_file = self.lock_state_dir / "ego-slack.lock"
        with lock_file.open("a", encoding="utf-8") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                out = io.StringIO()
                with (
                    patch.dict(os.environ, {"ASIDE_RELAY_ASSUME_AWAKE": "1"}),
                    patch("scripts.refresh_slack_sweep_cache.subprocess.run") as subproc_mock,
                    redirect_stdout(out),
                ):
                    rc = feeder.main(["--output", str(self.cache_file), "--no-snapshot"])
            finally:
                fcntl.flock(held, fcntl.LOCK_UN)

        self.assertEqual(rc, 0)
        self.assertIn("ego-slack.lock", out.getvalue())
        subproc_mock.assert_not_called()
        self.assertEqual(json.loads(self.cache_file.read_text(encoding="utf-8")), sentinel)

    def test_ego_failure_exits_nonzero_and_preserves_existing_cache(self):
        sentinel = {"version": 1, "actionItems": [{"id": "existing-cache-intact"}]}
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.cache_file.write_text(json.dumps(sentinel), encoding="utf-8")

        err = io.StringIO()
        with (
            patch.dict(os.environ, {"ASIDE_RELAY_ASSUME_AWAKE": "1"}),
            patch.object(
                feeder,
                "fetch_raw_slack_state",
                side_effect=feeder.SlackFetchError("Ego Lite Slack session needs login"),
            ),
            redirect_stderr(err),
        ):
            rc = feeder.main(["--output", str(self.cache_file), "--no-snapshot"])

        self.assertNotEqual(rc, 0)
        self.assertIn("needs login", err.getvalue().lower())
        self.assertEqual(json.loads(self.cache_file.read_text(encoding="utf-8")), sentinel)

    # ------------------------------------------------------------------
    # Atomic 0o600 write & end-to-end integration with home_snapshot
    # ------------------------------------------------------------------
    async def test_atomic_0600_write_and_home_snapshot_integration(self):
        ts_dm = _ts(-900)
        ts_todo = _ts(-1800)
        ts_pr = _ts(-600)

        raw = {
            "todos": [
                {
                    "item_type": "message",
                    "item_id": "C000TEST1",
                    "ts": ts_todo,
                    "date_due": int(NOW_EPOCH + 3600),
                    "permalink": f"https://example.slack.com/archives/C000TEST1/p{ts_todo.replace('.', '')}",
                    "channel": {"id": "C000TEST1", "kind": "channel", "name": "team-internal"},
                    "target": {
                        "ts": ts_todo,
                        "user": "U111",
                        "authorName": "Nolan",
                        "resolvedText": "Finalize ABC team shift-left charter",
                        "rawText": "Finalize ABC team shift-left charter",
                    },
                },
            ],
            "dms": [
                {
                    "channel_id": "D000TEST1",
                    "messages": [
                        {
                            "ts": ts_dm,
                            "user": "U222",
                            "authorName": "Selma",
                            "text": "Can we align on Q1 testing standards?",
                        },
                    ],
                    "replies": [],
                },
                {
                    "channel_id": "D_PR_NOISE",
                    "messages": [
                        {
                            "ts": ts_pr,
                            "user": "U333",
                            "authorName": "Felix",
                            "text": "Please re-review core-lib#27069 PR",
                            "rawText": "Please re-review https://github.com/acme-org/core-lib/pull/27069",
                        },
                    ],
                    "replies": [],
                },
            ],
            "mentions": [],
        }

        # Run feeder CLI end-to-end with mocked Ego fetch & --no-snapshot/--no-vet first to verify 0o600 atomic write
        out = io.StringIO()
        with (
            patch.dict(os.environ, {"ORCA_PRECHECK_ASSUME_AWAKE": "1"}),
            patch.object(feeder, "fetch_raw_slack_state", return_value=raw),
            redirect_stdout(out),
        ):
            rc = feeder.main(["--output", str(self.cache_file), "--no-snapshot", "--no-vet"])

        self.assertEqual(rc, 0)
        self.assertTrue(self.cache_file.is_file())
        mode = stat.S_IMODE(self.cache_file.stat().st_mode)
        self.assertEqual(mode, 0o600)

        # Now run home_snapshot.collect_snapshot reading the generated cache
        empty_reminders = {
            "ok": True,
            "workCommitments": [],
            "personal": [],
            "oneOnOneReminders": {},
            "count": 0,
        }
        with patch.object(home_snapshot, "collect_reminders", new=AsyncMock(return_value=empty_reminders)):
            snap = await home_snapshot.collect_snapshot(
                now_dt=FIXED_NOW,
                slack_cache_path=self.cache_file,
                slack_ledger_path=self.ledger_file,
                brief_path=self.brief_file,
                hex_reports_dir=self.hex_reports_dir,
                hex_meetings_dir=self.hex_meetings_dir,
                one_on_one_state_path=self.one_on_one_file,
            )

        work = snap["scopes"]["work"]
        self.assertTrue(work["slackMeta"]["cached"])
        self.assertTrue(work["slackMeta"]["lastSweep"])

        actions = work["slackActions"]
        self.assertEqual(len(actions), 2)
        self.assertEqual([a["kind"] for a in actions], ["reply", "due"])
        for action in actions:
            self.assertTrue(action["url"].startswith("https://example.slack.com/archives/"))
            self.assertTrue(action["prefill"])
            self.assertIsInstance(action["ts"], float)
            self.assertFalse(home_snapshot.is_pr_review_item(action["title"], action["url"]))
        self.assertNotIn("27069", json.dumps(actions))

    def test_main_runs_vetting_before_snapshot_refresh(self):
        raw = {"todos": [], "dms": [], "mentions": []}
        events = []

        def fake_vet(*, cache_output, vetting_output, force_vet=False):
            events.append(("vet", cache_output.is_file(), force_vet))
            return {"ok": True, "skipped": False, "items": {}}

        async def fake_save(output_path):
            events.append(("snapshot", output_path))
            return {"ok": True}

        def fake_proactive(*, output, snapshot_path, force):
            events.append(("proactive", snapshot_path, force))
            return True

        out = io.StringIO()
        with (
            patch.object(feeder, "fetch_raw_slack_state", return_value=raw),
            patch.object(feeder, "_run_vetting_pass", side_effect=fake_vet),
            patch.object(home_snapshot, "collect_and_save", side_effect=fake_save),
            patch.object(feeder.home_proactive, "run_offline_pass", side_effect=fake_proactive),
            redirect_stdout(out),
        ):
            rc = feeder.main([
                "--force",
                "--force-vet",
                "--output", str(self.cache_file),
                "--snapshot-output", str(self.snapshot_file),
            ])
            enabled_events = events.copy()
            events.clear()
            opted_out = feeder.main([
                "--force", "--force-vet", "--no-vet",
                "--output", str(self.cache_file),
                "--snapshot-output", str(self.snapshot_file),
            ])

        self.assertEqual(rc, 0)
        self.assertEqual(
            enabled_events,
            [
                ("vet", True, True),
                ("snapshot", self.snapshot_file),
                ("proactive", self.snapshot_file, True),
            ],
        )
        self.assertEqual(opted_out, 0)
        self.assertEqual(events, [("snapshot", self.snapshot_file)])

    def test_skip_slack_runs_vetting_and_snapshot_without_ego_lite(self):
        events = []
        fetch_mock = MagicMock()

        def fake_vet(*, cache_output, vetting_output, force_vet=False):
            events.append(("vet", force_vet))
            return {"ok": True, "skipped": True, "reason": "unchanged"}

        async def fake_save(output_path):
            events.append(("snapshot", output_path))
            return {"ok": True}

        def fake_proactive(*, output, snapshot_path, force):
            events.append(("proactive", snapshot_path, force))
            return True

        out = io.StringIO()
        with (
            patch.object(feeder, "fetch_raw_slack_state", fetch_mock),
            patch.object(feeder, "_run_vetting_pass", side_effect=fake_vet),
            patch.object(home_snapshot, "collect_and_save", side_effect=fake_save),
            patch.object(feeder.home_proactive, "run_offline_pass", side_effect=fake_proactive),
            redirect_stdout(out),
        ):
            rc = feeder.main([
                "--skip-slack",
                "--output", str(self.cache_file),
                "--snapshot-output", str(self.snapshot_file),
            ])

        self.assertEqual(rc, 0)
        fetch_mock.assert_not_called()
        self.assertEqual(events, [
            ("vet", False), ("snapshot", self.snapshot_file), ("proactive", self.snapshot_file, False),
        ])

    def test_recent_activity_sent_and_channel_messages_bounded_and_sanitized(self):
        raw = {
            "todos": [],
            "dms": [],
            "mentions": [],
            "recentActivity": {
                "sentMessages": [
                    {
                        "channel": "#team-internal",
                        "channel_id": "C000TEST1",
                        "ts": _ts(-3600),
                        "text": "Sent update with secret token=xoxc-9876543210-leak " + ("x" * 250),
                        "permalink": "https://example.slack.com/archives/C000TEST1/p1",
                    },
                    {
                        "channel": "#team-internal",
                        "channel_id": "C000TEST1",
                        "ts": _ts(-(15 * 86400)),
                        "text": "Older than 14 days",
                    },
                ],
                "recentChannelMessages": [
                    {
                        "channel": "#team-internal",
                        "author": "Nolan",
                        "ts": _ts(-1800),
                        "text": "Staging deploy is green " + ("y" * 220),
                    },
                    {
                        "channel": "#team-internal",
                        "author": "Selma",
                        "ts": _ts(-(8 * 86400)),
                        "text": "Older than 7 days",
                    },
                ],
            },
        }
        payload = feeder.build_slack_cache_payload(raw, now_dt=FIXED_NOW)
        activity = payload["recentActivity"]
        self.assertEqual(len(activity["sentMessages"]), 1)
        sent = activity["sentMessages"][0]
        self.assertEqual(sent["channel"], "#team-internal")
        self.assertEqual(sent["date"], FIXED_NOW.date().isoformat())
        self.assertLessEqual(len(sent["text"]), 220)
        self.assertNotIn("xoxc-9876543210-leak", sent["text"])
        self.assertIn("[REDACTED]", sent["text"])

        self.assertEqual(len(activity["recentChannelMessages"]), 1)
        chan = activity["recentChannelMessages"][0]
        self.assertEqual(chan["author"], "Nolan")
        self.assertLessEqual(len(chan["text"]), 200)

        js = feeder.render_ego_script(120)
        self.assertIn("query: 'from:me'", js)
        for ch_id in feeder.QE_ACTIVITY_CHANNELS:
            self.assertIn(ch_id, js)

    def test_dry_run_does_not_write_cache_or_refresh_snapshot(self):
        raw = {"todos": [], "dms": [], "mentions": []}
        collect_mock = AsyncMock()
        out = io.StringIO()
        with (
            patch.object(feeder, "fetch_raw_slack_state", return_value=raw),
            patch.object(home_snapshot, "collect_and_save", collect_mock),
            redirect_stdout(out),
        ):
            rc = feeder.main([
                "--force",
                "--dry-run",
                "--stdout",
                "--output", str(self.cache_file),
                "--snapshot-output", str(self.snapshot_file),
            ])

        self.assertEqual(rc, 0)
        self.assertFalse(self.cache_file.exists())
        collect_mock.assert_not_called()
        printed = json.loads(out.getvalue())
        self.assertEqual(printed["version"], 1)
        self.assertEqual(printed["source"], "bb-slack-sweep-feeder")

    def test_full_slack_text_up_to_400_chars_and_thread_context_for_mentions_and_dms(self):
        ts_parent = _ts(-3600)
        ts_reply = _ts(-900)
        long_mention_body = (
            "Hi <@U0000TEST|Alex Example>, Weekly Sync done list: "
            "1) Finished all defect triage reviews for sprint 24 and moved ABC-4873 to Done. "
            "2) Updated the regression dashboard metrics across storefront and checkout. "
            "3) Confirmed vacation handover coverage with Felix and Selma — no blockers or asks."
        )
        self.assertGreater(len(long_mention_body), 160)
        self.assertLess(len(long_mention_body), 400)

        dm_parent_ts = _ts(-2400)
        dm_reply_ts = _ts(-600)
        long_dm_reply = (
            "Following up on our earlier note about the staging release: "
            "all automated suites are green now, XYZ-11761 is verified, and I already synced with Morgan on the timeline."
        )

        raw = {
            "todos": [],
            "dms": [
                {
                    "channel_id": "D_CTX",
                    "messages": [
                        {
                            "ts": dm_parent_ts,
                            "user": feeder.SELF_USER_ID,
                            "authorName": "Alex",
                            "text": "Any update on staging release and XYZ-11761?",
                            "reply_count": 1,
                        },
                    ],
                    "replies": [
                        {
                            "ts": dm_parent_ts,
                            "thread_ts": dm_parent_ts,
                            "user": feeder.SELF_USER_ID,
                            "authorName": "Alex",
                            "text": "Any update on staging release and XYZ-11761?",
                        },
                        {
                            "ts": dm_reply_ts,
                            "thread_ts": dm_parent_ts,
                            "user": "U111",
                            "authorName": "Nolan",
                            "text": long_dm_reply,
                        },
                    ],
                },
            ],
            "mentions": [
                {
                    "channel_id": "C000TEST1",
                    "channel_name": "team-test-team-internal",
                    "ts": ts_reply,
                    "thread_ts": ts_parent,
                    "message": {
                        "ts": ts_reply,
                        "thread_ts": ts_parent,
                        "user": "U111",
                        "authorName": "Nolan Brook",
                        "text": long_mention_body,
                    },
                    "replies": [
                        {
                            "ts": ts_parent,
                            "thread_ts": ts_parent,
                            "user": "U999",
                            "authorName": "Weekly Sync Reminder",
                            "text": "Monday Weekly Sync checklist: please reply with your completed tasks.",
                        },
                        {
                            "ts": ts_reply,
                            "thread_ts": ts_parent,
                            "user": "U111",
                            "authorName": "Nolan Brook",
                            "text": long_mention_body,
                        },
                    ],
                    "recentMessages": [],
                },
            ],
        }

        payload = feeder.build_slack_cache_payload(raw, now_dt=FIXED_NOW)
        items_by_id = {it["id"]: it for it in payload["actionItems"]}

        mention = items_by_id[f"slack-mention:C000TEST1:{ts_reply}"]
        self.assertLessEqual(len(mention["title"]), 110)
        self.assertGreater(len(mention["text"]), 160)
        self.assertLessEqual(len(mention["text"]), 400)
        self.assertIn("no blockers or asks", mention["text"])
        self.assertIn("Monday Weekly Sync checklist", mention["threadContext"])

        dm = items_by_id[f"slack-dm:D_CTX:{dm_reply_ts}"]
        self.assertIn("already synced with Morgan", dm["text"])
        self.assertIn("Any update on staging release", dm["threadContext"])

    def test_collect_jira_keys_and_batched_fetch_and_graceful_fallback(self):
        self.ledger_file.parent.mkdir(parents=True, exist_ok=True)
        self.ledger_file.write_text(
            "## Waiting On\n- Mira: ABC-4873 KT with Felix; also check TOO-901.\n",
            encoding="utf-8",
        )
        self.hex_reports_dir.mkdir(parents=True, exist_ok=True)
        (self.hex_reports_dir / "2026-12-14 0900 Daily.md").write_text(
            "- SYS-42 infrastructure check and ABC-4873 duplicate.\n",
            encoding="utf-8",
        )
        # Old report (>14 days) should be ignored
        (self.hex_reports_dir / "2026-11-01 0900 Old.md").write_text(
            "- ABC-9999 should not be collected.\n",
            encoding="utf-8",
        )
        slack_payload = {
            "actionItems": [
                {"title": "Nolan: XYZ-11761 verified in staging", "text": "XYZ-11761 and ABC-4873"},
            ],
            "recentActivity": {"sentMessages": [], "recentChannelMessages": []},
        }

        keys = feeder.collect_jira_keys(
            slack_payload,
            ledger_path=self.ledger_file,
            hex_reports_dir=self.hex_reports_dir,
            now_dt=FIXED_NOW,
        )
        self.assertEqual(keys, ["XYZ-11761", "ABC-4873", "TOO-901", "SYS-42"])

        # Cap at 30 unique keys
        many_text = " ".join(f"ABC-{i}" for i in range(1, 50))
        capped_keys = feeder.collect_jira_keys(
            {"actionItems": [{"text": many_text}], "recentActivity": {}},
            ledger_path=self.root / "missing-ledger.md",
            hex_reports_dir=self.root / "missing-reports",
            now_dt=FIXED_NOW,
        )
        self.assertEqual(len(capped_keys), 30)

        # Single batched `aside repl --account u0 --file -` fetch
        jira_resp = {
            "ok": True,
            "issues": {
                "ABC-4873": {
                    "status": "Closed",
                    "resolution": "Done",
                    "updated": "2026-12-14",
                    "summary": "Mira KT with Felix",
                    "parentStatus": "Closed",
                },
            },
        }
        mock_proc = subprocess.CompletedProcess(
            ["/Users/alex/.local/bin/aside", "repl", "--account", "u0", "--file", "-"],
            0,
            stdout=f"some log\n{feeder.JIRA_MARKER}{json.dumps(jira_resp)}\n",
            stderr="",
        )
        with patch("scripts.refresh_slack_sweep_cache.subprocess.run", return_value=mock_proc) as run_mock:
            statuses = feeder.fetch_jira_statuses(
                ["ABC-4873", "XYZ-11761"],
                aside_bin="/Users/alex/.local/bin/aside",
                account="u0",
            )

        run_mock.assert_called_once()
        cmd = run_mock.call_args.args[0]
        self.assertEqual(cmd, ["/Users/alex/.local/bin/aside", "repl", "--account", "u0", "--file", "-"])
        js_input = run_mock.call_args.kwargs["input"]
        self.assertIn("https://example.atlassian.net/rest/api/3/search/jql", js_input)
        self.assertIn("method: 'GET'", js_input)
        self.assertNotIn("method: 'POST'", js_input)
        self.assertIn("encodeURIComponent(jql)", js_input)
        self.assertIn("encodeURIComponent('status,resolution,updated,summary,parent,comment')", js_input)
        self.assertIn("ABC-4873", js_input)
        self.assertIn("XYZ-11761", js_input)
        self.assertEqual(statuses["ABC-4873"]["status"], "Closed")
        self.assertEqual(statuses["ABC-4873"]["resolution"], "Done")
        self.assertEqual(statuses["ABC-4873"]["parentStatus"], "Closed")

        # Graceful fallbacks: non-zero exit, non-200 HTTP, timeout -> empty dict, never raises
        fail_proc = subprocess.CompletedProcess(["aside"], 1, stdout="", stderr="offline")
        with patch("scripts.refresh_slack_sweep_cache.subprocess.run", return_value=fail_proc):
            self.assertEqual(feeder.fetch_jira_statuses(["ABC-4873"]), {})

        http_err_proc = subprocess.CompletedProcess(
            ["aside"],
            0,
            stdout=f"{feeder.JIRA_MARKER}{json.dumps({'ok': False, 'status': 401, 'issues': {}})}\n",
            stderr="",
        )
        with patch("scripts.refresh_slack_sweep_cache.subprocess.run", return_value=http_err_proc):
            self.assertEqual(feeder.fetch_jira_statuses(["ABC-4873"]), {})

        with patch(
            "scripts.refresh_slack_sweep_cache.subprocess.run",
            side_effect=subprocess.TimeoutExpired(["aside"], 30),
        ):
            self.assertEqual(feeder.fetch_jira_statuses(["ABC-4873"]), {})

    def test_main_persists_jira_statuses_into_cache_and_survives_jira_failure(self):
        self.ledger_file.parent.mkdir(parents=True, exist_ok=True)
        self.ledger_file.write_text("## Waiting On\n- Mira: ABC-4873 KT\n", encoding="utf-8")
        raw = {"todos": [], "dms": [], "mentions": []}
        jira_map = {
            "ABC-4873": {
                "status": "Closed",
                "resolution": "Done",
                "updated": "2026-12-14",
                "summary": "Mira KT",
            },
        }
        out = io.StringIO()
        with (
            patch.object(feeder, "fetch_raw_slack_state", return_value=raw),
            patch.object(feeder, "fetch_jira_statuses", return_value=jira_map),
            redirect_stdout(out),
        ):
            rc = feeder.main([
                "--force",
                "--no-vet",
                "--no-snapshot",
                "--output", str(self.cache_file),
            ])

        self.assertEqual(rc, 0)
        written = json.loads(self.cache_file.read_text(encoding="utf-8"))
        self.assertEqual(written["jiraStatuses"], jira_map)
        self.assertEqual(stat.S_IMODE(self.cache_file.stat().st_mode), 0o600)
