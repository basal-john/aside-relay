"""Parsing of `aside session list` output across CLI versions and session activity timestamps."""
import json
import os
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from tests.backend import support

import config
import sessions


def _proc(stdout: str, returncode: int = 0):
    proc = MagicMock()
    proc.communicate = AsyncMock(return_value=(stdout.encode(), b""))
    proc.returncode = returncode
    return proc


class SessionListTests(support.IsolatedBackendTest):
    async def _parse(self, stdout: str):
        with patch("sessions.asyncio.create_subprocess_exec", new=AsyncMock(return_value=_proc(stdout))):
            return await sessions.live_sessions()

    async def test_tab_separated_output_with_header(self):
        items = await self._parse(
            "ID\tSTATUS\tTYPE\tTITLE\tUPDATED\n"
            "6xXtyDhePebbMRdI\trunning\tpersistent\tInstagram reel ideas\t2026-11-17T10:22:00.000Z\n"
            "x5ZSr5oVrC3bEsCe\tidle\tephemeral\t\t2026-09-28T06:51:45.000Z\n"
            "routine-oX6ifBxCKBXYubMY\tidle\tpersistent\tWeekly digest\t2026-10-10T08:52:01.000Z\n"
        )

        self.assertEqual([i["id"] for i in items],
                         ["6xXtyDhePebbMRdI", "x5ZSr5oVrC3bEsCe", "routine-oX6ifBxCKBXYubMY"])
        self.assertEqual(items[0]["status"], "running")
        self.assertEqual(items[0]["title"], "Instagram reel ideas")
        self.assertTrue(items[1]["ephemeral"])
        self.assertEqual(items[1]["updatedAt"], "2026-09-28T06:51:45.000Z")

    async def test_aside_2_session_ids(self):
        items = await self._parse(
            "ID\tSTATUS\tTYPE\tTITLE\tUPDATED\n"
            "TrzfuUdKB4q77Iwj\tidle\tpersistent\tFirst\t2026-12-09T07:14:52.000Z\n"
            "AKu00BJIX_9_ftzNgnmKf\trunning\tpersistent\tSecond\t2026-12-08T17:44:48.000Z\n"
        )
        self.assertEqual(items[1], {
            "id": "AKu00BJIX_9_ftzNgnmKf", "status": "running", "ephemeral": False,
            "title": "Second", "updatedAt": "2026-12-08T17:44:48.000Z",
        })

    async def test_reordered_columns_and_extra_fields(self):
        items = await self._parse(
            "PROJECT\tUPDATED\tTITLE\tID\tTYPE\tSTATUS\tOWNER\r\n"
            "work\t2026-12-09\tFuture\ttitle\tAKu00BJIX-9_ftzNgnmKf\tephemeral\tidle\t\r\n"
        )
        self.assertEqual(items, [{
            "id": "AKu00BJIX-9_ftzNgnmKf", "status": "idle", "ephemeral": True,
            "title": "Future\ttitle", "updatedAt": "2026-12-09",
        }])

    async def test_four_column_tsv_with_and_without_header(self):
        row = "AKu00BJIX_9_ftzNgnmKf\tidle\t\t2026-12-08"
        for header in ("ID\tSTATUS\tTITLE\tUPDATED\n", ""):
            with self.subTest(header=header):
                self.assertEqual(await self._parse(header + row), [{
                    "id": "AKu00BJIX_9_ftzNgnmKf", "status": "idle", "ephemeral": False,
                    "title": "", "updatedAt": "2026-12-08",
                }])

    async def test_legacy_tsv_preserves_tab_in_title(self):
        row = "AKu00BJIX_9_ftzNgnmKf\tidle\tephemeral\tOne\tTwo\t2026-12-08"
        for header in ("ID\tSTATUS\tTYPE\tTITLE\tUPDATED\n", ""):
            with self.subTest(header=header):
                self.assertEqual((await self._parse(header + row))[0]["title"], "One\tTwo")

    async def test_headerless_four_column_title_can_contain_tabs(self):
        items = await self._parse("AKu00BJIX_9_ftzNgnmKf\tidle\tPart one\tPart two\t2026-12-08")
        self.assertEqual(items[0]["title"], "Part one\tPart two")
        self.assertFalse(items[0]["ephemeral"])

    async def test_recognized_empty_results(self):
        for output in ("No sessions.\n", "ID\tSTATUS\tTITLE\tUPDATED\n"):
            with self.subTest(output=output):
                self.assertEqual(await self._parse(output), [])

    async def test_invalid_headers_and_rows(self):
        header = "ID\tSTATUS\tTITLE\tUPDATED\n"
        for output in (
            "", "ID\tSTATUS\tTITLE", header.replace("TITLE", "STATUS\tTITLE"),
            "PROJECT_COLUMN\tSTATUS\tTITLE\tUPDATED",
            "CONVERSATION\tSTATE\tTITLE\tMODIFIED",
            "CONVERSATION_ID\tSTATE\tTITLE\tMODIFIED",
            header + "AKu00BJIX_9_ftzNgnmKf\tidle\tmissing updated",
            header + "AKu00BJIX/9_ftzNgnmKf\tidle\tBad ID\t2026-12-08",
            header + "AKu00BJIX_9_ftzNgnmKf\t\tMissing status\t2026-12-08",
            header + "AKu00BJIX_9_ftzNgnmKf\tidle\tValid\t2026-12-08\ngarbage",
        ):
            with self.subTest(output=output), self.assertRaisesRegex(RuntimeError, "Unrecognized Aside session list"):
                await self._parse(output)

    async def test_legacy_two_space_output(self):
        items = await self._parse("6xXtyDhePebbMRdI  idle  persistent  Old title  2026-11-17T10:22:00.000Z\n")

        self.assertEqual(items[0]["id"], "6xXtyDhePebbMRdI")
        self.assertEqual(items[0]["title"], "Old title")

    async def test_unknown_output_still_fails_loudly(self):
        with self.assertRaises(RuntimeError):
            await self._parse("something unexpected\n")


class SessionActivityTimestampTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(config, "SESSIONS_DIR", self.root / "sessions"))
        self.addCleanup(sessions.invalidate_index)

    def test_epoch_ns_handles_utc_offsets_fractional_seconds_and_dst(self):
        winter = sessions._epoch_ns("2026-12-15T09:13:05.000Z")
        summer = sessions._epoch_ns("2026-07-15T09:13:05.000Z")
        offset = sessions._epoch_ns("2026-12-15T10:13:05+01:00")
        negative_offset = sessions._epoch_ns("2026-12-15T04:13:05-05:00")
        expected_winter = int(datetime(2026, 12, 15, 9, 13, 5, tzinfo=timezone.utc).timestamp() * 1e9)
        expected_summer = int(datetime(2026, 7, 15, 9, 13, 5, tzinfo=timezone.utc).timestamp() * 1e9)

        self.assertEqual(winter, expected_winter)
        self.assertEqual(summer, expected_summer)
        self.assertEqual(offset, expected_winter)
        self.assertEqual(negative_offset, expected_winter)
        self.assertEqual(sessions._epoch_ns(""), 0)
        self.assertEqual(sessions._epoch_ns("not-a-date"), 0)

    async def test_list_sessions_uses_real_conversation_activity_not_bumped_updated_at(self):
        # Repro: older Bayside chats whose updatedAt was bumped today by closed-tab notices
        # must keep their latestRun date and sort below genuine Today conversations.
        previews = [
            {
                "id": "RUNNINGCHAT00001",
                "title": "Currently running chat",
                "status": "running",
                "createdAt": "2026-12-15T09:43:08.000Z",
                "updatedAt": "2026-12-15T09:59:38.000Z",
                "latestRun": {"startedAt": "2026-12-15T09:55:07.000Z", "finishedAt": None},
            },
            {
                "id": "OLDCHATNEWMSG002",
                "title": "Older chat with new turn today",
                "status": "idle",
                "createdAt": "2026-12-11T07:49:28.000Z",
                "updatedAt": "2026-12-15T09:04:17.000Z",
                "latestRun": {"startedAt": "2026-12-15T09:04:12.000Z", "finishedAt": "2026-12-15T09:04:17.000Z"},
            },
            {
                "id": "NEWEMPTYCHAT0003",
                "title": "Brand new empty chat",
                "status": "idle",
                "createdAt": "2026-12-15T08:30:00.000Z",
                "updatedAt": "2026-12-15T08:30:00.000Z",
                "latestRun": None,
            },
            {
                "id": "GbrJC6DAIFuzghK5",
                "title": "Whether to keep or sell the flat",
                "status": "idle",
                "createdAt": "2026-12-14T09:26:07.000Z",
                "updatedAt": "2026-12-15T09:13:05.000Z",
                "latestRun": {"startedAt": "2026-12-14T12:28:13.000Z", "finishedAt": "2026-12-14T12:28:56.000Z"},
            },
            {
                "id": "OZlNIQLCFw0jaCwA",
                "title": "Finding translator skill from X post",
                "status": "idle",
                "createdAt": "2026-12-14T12:39:20.000Z",
                "updatedAt": "2026-12-15T09:13:05.000Z",
                "latestRun": {"startedAt": "2026-12-14T13:10:47.000Z", "finishedAt": "2026-12-14T13:21:54.000Z"},
            },
            {
                "id": "ABORTEDCHAT00004",
                "title": "Stopped yesterday",
                "status": "interrupted",
                "createdAt": "2026-12-14T10:00:00.000Z",
                "updatedAt": "2026-12-15T09:20:00.000Z",
                "latestRun": {"startedAt": "2026-12-14T10:01:00.000Z", "abortedAt": "2026-12-14T10:05:00.000Z"},
            },
            {
                "id": "OLDEMPTYCHAT0005",
                "title": "Old untouched empty chat renamed today",
                "status": "idle",
                "createdAt": "2026-11-04T10:35:43.000Z",
                "updatedAt": "2026-12-15T09:50:00.000Z",
                "latestRun": None,
            },
        ]
        self.native_call.side_effect = None
        self.native_call.return_value = previews

        result = await sessions.list_sessions(None, limit=20)
        items = result["items"]
        self.assertEqual(
            [item["id"] for item in items],
            [
                "RUNNINGCHAT00001",
                "OLDCHATNEWMSG002",
                "NEWEMPTYCHAT0003",
                "OZlNIQLCFw0jaCwA",
                "GbrJC6DAIFuzghK5",
                "ABORTEDCHAT00004",
                "OLDEMPTYCHAT0005",
            ],
        )
        by_id = {item["id"]: item for item in items}
        self.assertEqual(by_id["RUNNINGCHAT00001"]["updatedAt"], "2026-12-15T09:59:38Z")
        self.assertEqual(by_id["OLDCHATNEWMSG002"]["updatedAt"], "2026-12-15T09:04:17Z")
        self.assertEqual(by_id["NEWEMPTYCHAT0003"]["updatedAt"], "2026-12-15T08:30:00Z")
        self.assertEqual(by_id["OZlNIQLCFw0jaCwA"]["updatedAt"], "2026-12-14T13:21:54Z")
        self.assertEqual(by_id["GbrJC6DAIFuzghK5"]["updatedAt"], "2026-12-14T12:28:56Z")
        self.assertEqual(by_id["ABORTEDCHAT00004"]["updatedAt"], "2026-12-14T10:05:00Z")
        self.assertEqual(by_id["OLDEMPTYCHAT0005"]["updatedAt"], "2026-11-04T10:35:43Z")

    async def test_disk_indexed_sessions_ignore_touched_mtime_and_respect_newer_bayside_runs(self):
        sessions_root = config.SESSIONS_DIR
        sessions_root.mkdir(parents=True, exist_ok=True)

        # 1) Legacy messages.jsonl with yesterday's real message ts, file mtime touched today,
        #    and daemon updatedAt also bumped today.
        touched_dir = sessions_root / "2026-12-14_LEGACYTOUCH00001"
        touched_dir.mkdir()
        yesterday_ms = int(datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        today_s = datetime(2026, 12, 15, 9, 30, 0, tzinfo=timezone.utc).timestamp()
        touched_log = touched_dir / "messages.jsonl"
        touched_log.write_text(
            json.dumps({"role": "user", "content": "hi", "timestamp": yesterday_ms}) + "\n",
            encoding="utf-8",
        )
        os.utime(touched_log, (today_s, today_s))

        # 2) Legacy messages.jsonl resumed today in Bayside (newer latestRun).
        resumed_dir = sessions_root / "2026-11-01_LEGACYRESUMED002"
        resumed_dir.mkdir()
        nov_ms = int(datetime(2026, 11, 1, 10, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        (resumed_dir / "messages.jsonl").write_text(
            json.dumps({"role": "assistant", "content": "old", "timestamp": nov_ms}) + "\n",
            encoding="utf-8",
        )

        # 3) Legacy messages.jsonl without message timestamps (file mtime touched today)
        #    but daemon latestRun proves it finished yesterday.
        notimestamp_dir = sessions_root / "2026-12-14_LEGACYNOTS000003"
        notimestamp_dir.mkdir()
        notimestamp_log = notimestamp_dir / "messages.jsonl"
        notimestamp_log.write_text(json.dumps({"role": "user", "content": "no ts"}) + "\n", encoding="utf-8")
        os.utime(notimestamp_log, (today_s, today_s))

        self.native_call.side_effect = None
        self.native_call.return_value = [
            {
                "id": "LEGACYTOUCH00001",
                "title": "Touched legacy",
                "status": "idle",
                "createdAt": "2026-12-14T11:55:00.000Z",
                "updatedAt": "2026-12-15T09:30:00.000Z",
                "latestRun": {"startedAt": "2026-12-14T11:55:00.000Z", "finishedAt": "2026-12-14T12:00:00.000Z"},
            },
            {
                "id": "LEGACYRESUMED002",
                "title": "Resumed legacy",
                "status": "idle",
                "createdAt": "2026-11-01T09:55:00.000Z",
                "updatedAt": "2026-12-15T09:10:00.000Z",
                "latestRun": {"startedAt": "2026-12-15T09:05:00.000Z", "finishedAt": "2026-12-15T09:10:00.000Z"},
            },
            {
                "id": "LEGACYNOTS000003",
                "title": "No timestamp legacy",
                "status": "idle",
                "createdAt": "2026-12-14T08:00:00.000Z",
                "updatedAt": "2026-12-15T09:30:00.000Z",
                "latestRun": {"startedAt": "2026-12-14T08:00:00.000Z", "finishedAt": "2026-12-14T08:05:00.000Z"},
            },
        ]

        result = await sessions.list_sessions(None, limit=10)
        self.assertEqual(
            [(item["id"], item["updatedAt"]) for item in result["items"]],
            [
                ("LEGACYRESUMED002", "2026-12-15T09:10:00Z"),
                ("LEGACYTOUCH00001", "2026-12-14T12:00:00Z"),
                ("LEGACYNOTS000003", "2026-12-14T08:05:00Z"),
            ],
        )

    async def test_native_session_previews_normalizes_updated_at_and_mtime_from_latest_run(self):
        self.native_call.side_effect = None
        self.native_call.return_value = [
            {
                "id": "GbrJC6DAIFuzghK5",
                "title": "Whether to keep or sell the flat",
                "status": "idle",
                "createdAt": "2026-12-14T09:26:07.000Z",
                "updatedAt": "2026-12-15T09:13:05.000Z",
                "latestRun": {"startedAt": "2026-12-14T12:28:13.000Z", "finishedAt": "2026-12-14T12:28:56.000Z"},
            },
            {
                "id": "RUNNINGCHAT00001",
                "title": "Live run",
                "status": "running",
                "createdAt": "2026-12-15T09:00:00.000Z",
                "updatedAt": "2026-12-15T09:59:38.000Z",
                "latestRun": {"startedAt": "2026-12-15T09:55:07.000Z", "finishedAt": None},
            },
        ]
        result = await sessions.native_session_previews(limit=10, project_ids=["an-ordinary-tuesday"])
        items = result["items"]
        self.assertEqual(items[0]["updatedAt"], "2026-12-14T12:28:56Z")
        self.assertEqual(
            items[0]["mtime"],
            datetime(2026, 12, 14, 12, 28, 56, tzinfo=timezone.utc).timestamp(),
        )
        self.assertEqual(items[1]["updatedAt"], "2026-12-15T09:59:38Z")
        self.assertEqual(
            items[1]["mtime"],
            datetime(2026, 12, 15, 9, 59, 38, tzinfo=timezone.utc).timestamp(),
        )
