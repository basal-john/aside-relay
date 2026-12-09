"""Parsing of `aside session list` output across CLI versions."""
from unittest.mock import AsyncMock, MagicMock, patch

from tests.backend import support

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
