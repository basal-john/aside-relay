"""Boundary tests for runner options and native session creation."""
import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tests.backend import support

import runner


SESSION_ID = support.SESSION_ID


class RunnerTests(support.IsolatedBackendTest):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("runner.log.warning"))

    async def test_normal_start_forwards_all_cli_options(self):
        expected = object()
        start = AsyncMock(return_value=expected)
        with patch("runner._start_run", new=start):
            result = await runner.start_run(
                "Hello", model="model", effort="high", speed="fast",
                provider="provider", permission="guard", host="remote",
            )

        self.assertIs(result, expected)
        start.assert_awaited_once_with(
            "Hello", model="model", effort="high", speed="fast",
            provider="provider", permission="guard", host="remote",
        )

    async def test_incognito_project_start_uses_native_creation_path(self):
        expected = object()
        start = AsyncMock(return_value=expected)
        with patch("runner._start_native_run", new=start):
            result = await runner.start_run(
                "Hello", model="provider/model", effort="high", speed="fast",
                permission="full-access", incognito=True, project_id="project-1",
            )

        self.assertIs(result, expected)
        start.assert_awaited_once_with(
            "Hello", model="provider/model", effort="high", speed="fast",
            provider=None, permission="full-access", host=None,
            incognito=True, project_id="project-1",
        )

    async def test_native_start_creates_exact_options_then_resumes(self):
        model = {"provider": "openai", "modelId": "gpt", "thinkingLevel": "high",
                 "fastMode": True}
        binding = {"accountId": 0, "profileId": "Profile 0"}
        expected = object()
        self.native_call.side_effect = None
        self.native_call.return_value = {"id": SESSION_ID}
        resume = AsyncMock(return_value=expected)
        with patch("runner._native_model", new=AsyncMock(return_value=model)), \
                patch("runner._native_permission", new=AsyncMock(return_value="guard")), \
                patch("runner._browser_binding_with_recovery",
                      new=AsyncMock(return_value=binding)), \
                patch("runner._resume_run", new=resume):
            result = await runner._start_native_run(
                "Hello", model=None, effort=None, speed=None, provider=None,
                permission=None, host="local", incognito=True, project_id="project-1",
            )

        self.assertIs(result, expected)
        procedure, payload = self.native_call.await_args.args
        self.assertEqual(procedure, "sessions.create")
        self.assertEqual(payload["projectId"], "project-1")
        self.assertTrue(payload["incognito"])
        self.assertEqual(payload["browserBinding"], binding)
        self.assertEqual(payload["model"], model)
        self.assertEqual(payload["permissionMode"], "guard")
        resume.assert_awaited_once_with(SESSION_ID, "Hello")

    async def test_native_start_failure_deletes_empty_created_session(self):
        self.native_call.side_effect = [{"id": SESSION_ID}, None]
        with patch("runner._native_model", new=AsyncMock(return_value={})), \
                patch("runner._native_permission", new=AsyncMock(return_value="guard")), \
                patch("runner._browser_binding_with_recovery", new=AsyncMock(return_value={})), \
                patch("runner._resume_run", new=AsyncMock(side_effect=RuntimeError("resume"))):
            with self.assertRaises(RuntimeError):
                await runner._start_native_run(
                    "Hello", model=None, effort=None, speed=None, provider=None,
                    permission=None, host=None, incognito=True, project_id=None,
                )

        self.assertEqual(self.native_call.await_args_list[-1].args[0], "sessions.delete")
        self.assertEqual(self.native_call.await_args_list[-1].args[1]["sessionId"], SESSION_ID)

    async def test_resume_treats_leading_dash_id_and_prompt_as_operands(self):
        sid = "-TEST_SESSION000001"
        spawn = AsyncMock(return_value=(object(), -1))
        self.enterContext(patch("daemondb.has_row", return_value=True))
        self.enterContext(patch("runner.repair_browser_binding", new_callable=AsyncMock))
        self.enterContext(patch("runner.sessions.load_messages", new=AsyncMock(return_value=([], 0))))
        self.enterContext(patch("runner._spawn", new=spawn))
        self.enterContext(patch("runner._drain", new_callable=AsyncMock))
        self.enterContext(patch("runner._tail_stream_log", new_callable=AsyncMock))
        self.enterContext(patch.dict(runner._runs))
        run = await runner.continue_run(sid, "Continue")
        self.addCleanup(runner._remove_stream_log, run.stream_log_path)
        self.assertEqual(spawn.await_args.args[0][-3:], ["--", sid, "Continue"])

    async def test_stop_steer_and_queue_preserve_leading_dash_session_ids(self):
        sid = "-TEST_SESSION000001"
        proc = AsyncMock(returncode=0)
        proc.communicate.return_value = (b"", None)
        spawn = self.enterContext(patch("runner.asyncio.create_subprocess_exec", return_value=proc))
        for operation, prompt in ((runner.stop_session, ()), (runner.steer, ("Steer",)), (runner.queue, ("Queue",))):
            with self.subTest(operation=operation.__name__):
                self.assertTrue(await operation(sid, *prompt))
                argv = spawn.await_args.args
                self.assertEqual(argv[argv.index(sid) - 1:], ("--", sid, *prompt))

    async def test_delete_confirms_without_a_terminal(self):
        sid = "-TEST_SESSION000001"
        directory = runner.config.SESSIONS_DIR / f"2026-12-05_{sid}"
        directory.mkdir(parents=True)
        proc = AsyncMock(returncode=0)
        spawn = AsyncMock(return_value=proc)
        with patch("runner.sessions.session_dir", return_value=directory), \
                patch("runner.asyncio.create_subprocess_exec", new=spawn), \
                patch("runner._communicate", new=AsyncMock(return_value=(b"Deleted", b""))):
            self.assertTrue(await runner.delete_session(sid))
        self.assertEqual(spawn.await_args.args[-2:], ("--", sid))
        self.assertIn("--yes", spawn.await_args.args)
        self.assertFalse(directory.exists())

    async def test_delete_succeeds_when_aside_already_removed_the_folder(self):
        directory = runner.config.SESSIONS_DIR / f"2026-12-05_{SESSION_ID}"
        directory.mkdir(parents=True)
        proc = AsyncMock(returncode=0)

        async def communicate(*_args, **_kwargs):
            directory.rmdir()
            return b"Deleted", b""

        with patch("runner.sessions.session_dir", return_value=directory), \
                patch("runner.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)), \
                patch("runner._communicate", new=communicate):
            self.assertTrue(await runner.delete_session(SESSION_ID))

    async def test_remote_native_start_is_rejected_before_native_calls(self):
        with self.assertRaisesRegex(ValueError, "local host"):
            await runner._start_native_run(
                "Hello", model=None, effort=None, speed=None, provider=None,
                permission=None, host="remote", incognito=True, project_id=None,
            )

        self.native_call.assert_not_awaited()

    async def test_model_selection_validates_provider_effort_and_fast_mode(self):
        self.native_call.side_effect = [
            {"provider": "openai", "modelId": "default", "thinkingLevel": "medium",
             "fastMode": False},
            [{"provider": "anthropic", "id": "claude",
              "availableThinkingLevels": ["low", "high"], "supportsFastMode": True}],
        ]

        result = await runner._native_model(
            model="anthropic/claude", effort="high", speed="fast", provider=None
        )

        self.assertEqual(result, {
            "provider": "anthropic", "modelId": "claude",
            "thinkingLevel": "high", "speed": "fast",
        })

    async def test_permission_mapping_uses_guard_for_ask_and_preserves_full_access(self):
        self.assertEqual(await runner._native_permission("ask"), "guard")
        self.assertEqual(await runner._native_permission("full-access"), "full-access")
        self.native_call.assert_not_awaited()

    async def test_browser_binding_reopens_once_then_retries(self):
        binding = {"accountId": 0, "profileId": "Profile 0"}
        resolve = AsyncMock(side_effect=[ConnectionError("disconnected"), binding])
        reopen = AsyncMock(return_value=True)
        with patch("runner._current_browser_binding", new=resolve), \
                patch("runner._reopen_browser_profile", new=reopen), \
                patch("runner._BROWSER_START_RETRY_DELAYS", (0,)), \
                patch("runner.asyncio.sleep", new=AsyncMock()):
            result = await runner._browser_binding_with_recovery()

        self.assertEqual(result, binding)
        reopen.assert_awaited_once()
        self.assertEqual(resolve.await_count, 2)

    async def test_browser_binding_exhaustion_returns_sanitized_error(self):
        with patch("runner._current_browser_binding",
                   new=AsyncMock(side_effect=RuntimeError("email/profile raw detail"))), \
                patch("runner._reopen_browser_profile", new=AsyncMock(return_value=True)), \
                patch("runner._BROWSER_START_RETRY_DELAYS", (0, 0)), \
                patch("runner.asyncio.sleep", new=AsyncMock()):
            with self.assertRaisesRegex(ConnectionError, runner.BROWSER_DISCONNECTED_MESSAGE):
                await runner._browser_binding_with_recovery()

    async def test_resume_queue_adds_no_prompt_argument(self):
        expected = object()
        resume = AsyncMock(return_value=expected)
        with patch("runner._resume_run", new=resume):
            result = await runner.resume_queue(SESSION_ID)

        self.assertIs(result, expected)
        resume.assert_awaited_once_with(SESSION_ID, None)


class StreamLogTests(support.IsolatedBackendTest):
    async def test_activity_is_published_before_text_and_retained_across_assistant_steps(self):
        path = runner._stream_log()
        run = runner.Run(SESSION_ID, "Test", None, -1, path)
        self.addCleanup(runner._remove_stream_log, path)

        def append(*events):
            with open(path, "a", encoding="utf-8") as dump:
                for event in events:
                    dump.write(json.dumps(event) + "\n")

        def message(kind, timestamp, response_id, **fields):
            return {"type": kind, "message": {
                "role": "assistant", "timestamp": timestamp, "responseId": response_id, **fields,
            }}

        def update(kind, **fields):
            return {"type": "message_update", "assistantMessageEvent": {"type": kind, **fields}}

        def tool(kind, tool_id, name, **fields):
            return {"type": "tool_execution_" + kind, "toolCallId": tool_id, "toolName": name, **fields}

        task = asyncio.create_task(runner._tail_stream_log(run))
        self.addAsyncCleanup(self._stop_tailer, task)
        append(
            message("message_start", 11, "first"),
            update("thinking_start", contentIndex=0),
            update("thinking_delta", contentIndex=0, delta="**Checking**"),
            update("thinking_end", contentIndex=0, content="**Checking**\nInspect the inputs."),
            update("thinking_end", contentIndex=0, content=""),
            update("toolcall_end", toolCall={"id": "edit", "name": "edit_file", "arguments": {
                "file_path": "src/chat.ts", "old_string": "old\n", "new_string": "new\nmore\n",
            }}),
            message("message_end", 11, "first", stopReason="toolUse"),
            tool("start", "edit", "edit_file", args={"file_path": "src/chat.ts", "private": "excluded"}),
            tool("end", "edit", "edit_file", result={"content": [{"text": "OK"}]}, isError=False),
            tool("start", "todos", "write_todos", args={"todos": [{"content": "Check result", "status": "in_progress"}]}),
            tool("end", "todos", "write_todos", isError=False),
            tool("start", "shell", "bash", args={"command": "x" * 10_000, "url": {"nested": "excluded"}}),
            tool("end", "shell", "bash", result={"content": [{"type": "text", "text": "\n\nFailure " + "x" * 400 + "\nTrace"}]}, isError=True),
        )
        activity = [await asyncio.wait_for(run.stream_queue.get(), 2) for _ in range(12)]
        self.assertEqual([item["revision"] for item in activity], list(range(1, 13)))
        self.assertTrue(all(item["text"] == "" and not item["done"] for item in activity))
        self.assertEqual(activity[1]["thinkingPhases"], [""])
        self.assertEqual(activity[2]["thinking"], "**Checking**")
        self.assertEqual(activity[3]["thinking"], "**Checking**\nInspect the inputs.")
        self.assertEqual(activity[4]["tools"][0]["status"], "running")
        self.assertEqual(activity[7]["tools"][0]["status"], "done")
        self.assertNotIn("errorText", activity[7]["tools"][0])
        self.assertEqual(activity[7]["tools"][0]["args"], {"file_path": "src/chat.ts"})
        self.assertEqual(activity[-1]["todos"], [{"content": "Check result", "status": "in_progress"}])
        edit, _, shell = activity[-1]["tools"]
        self.assertEqual((edit["diff"]["added"], edit["diff"]["removed"]), (2, 1))
        self.assertIn("-old\n+new\n+more", edit["diff"]["preview"])
        self.assertEqual(shell["args"], {"command": "x" * 500})
        self.assertEqual(shell["status"], "error")
        self.assertEqual(shell["errorText"], ("Failure " + "x" * 400)[:200])

        append(
            message("message_start", 22, "second"),
            update("text_delta", delta="Final"),
            message("message_end", 22, "second", content=[
                {"type": "thinking", "thinking": "**Reviewing**\nLooks good."},
                {"type": "toolCall", "id": "read", "name": "read_file", "arguments": {"path": "notes"}},
                {"type": "text", "text": "Final answer."},
            ]),
        )
        run.finished_at = 1
        await asyncio.wait_for(task, 2)
        next_step, text, final = [run.stream_queue.get_nowait() for _ in range(3)]
        self.assertEqual(next_step["runId"], activity[-1]["runId"])
        self.assertNotEqual(next_step["streamId"], activity[-1]["streamId"])
        self.assertEqual((next_step["messageTs"], next_step["responseId"]), (22, "second"))
        self.assertEqual(next_step["tools"], activity[-1]["tools"])
        self.assertEqual(next_step["text"], "")
        self.assertEqual(text["text"], "Final")
        self.assertEqual(final["text"], "Final answer.")
        self.assertTrue(final["done"])
        self.assertEqual(final["thinkingPhases"], ["**Checking**\nInspect the inputs.", "**Reviewing**\nLooks good."])
        self.assertNotIn("thinking", final)
        self.assertEqual([entry["id"] for entry in final["tools"]], ["edit", "todos", "shell", "read"])

    async def test_abort_without_message_end_still_settles_tool_only_snapshot(self):
        path = runner._stream_log()
        run = runner.Run(SESSION_ID, "Test", None, -1, path, finished_at=1, is_aborted=True)
        self.addCleanup(runner._remove_stream_log, path)
        Path(path).write_text(json.dumps({
            "type": "tool_execution_start", "toolCallId": "edit", "toolName": "edit_file",
            "args": {"path": "a", "old_string": "old", "new_string": "new\n" * 10000},
        }), encoding="utf-8")

        await runner._tail_stream_log(run)

        active, stopped = [run.stream_queue.get_nowait() for _ in range(2)]
        self.assertEqual((active["text"], active["done"]), ("", False))
        self.assertEqual(active["tools"][0]["diff"]["added"], 10000)
        self.assertLess(len(active["tools"][0]["diff"]["preview"]), 1100)
        self.assertEqual((stopped["stopReason"], stopped["done"]), ("aborted", True))

    async def test_message_end_recovers_missing_phases_and_a_stop_reported_as_error(self):
        run = runner.Run(SESSION_ID, "Test", None, -1, "")
        state = runner._StreamState(run)
        state.consume({"type": "message_start", "message": {"role": "assistant"}})
        state.consume({"type": "message_update", "assistantMessageEvent": {
            "type": "thinking_delta", "contentIndex": 2, "delta": "Second thought",
        }})
        state.consume({"type": "message_end", "message": {
            "role": "assistant", "stopReason": "error", "errorMessage": "The turn was stopped",
            "content": [
                {"type": "thinking", "thinking": "Missed first thought"},
                {"type": "text", "text": "Partial answer"},
                {"type": "thinking"},
            ],
        }})

        snapshot = run.stream_snapshot
        self.assertEqual(snapshot["thinkingPhases"], ["Missed first thought", "Second thought"])
        self.assertNotIn("thinking", snapshot)
        self.assertEqual((snapshot["stopReason"], snapshot["done"]), ("aborted", True))

    async def test_narration_does_not_settle_tool_use_or_hide_completion(self):
        run = runner.Run(SESSION_ID, "Test", None, -1, "")
        state = runner._StreamState(run)
        state.consume({"type": "message_end", "message": {
            "role": "assistant", "responseId": "narration", "stopReason": "toolUse",
            "content": [{"type": "text", "text": "I will open the file."}],
        }})
        state.consume({"type": "tool_execution_start", "toolCallId": "read", "toolName": "read_file"})
        state.consume({"type": "tool_execution_end", "toolCallId": "read", "toolName": "read_file"})

        snapshots = [run.stream_queue.get_nowait() for _ in range(3)]
        self.assertTrue(all(not frame["done"] and frame["responseId"] == "narration" for frame in snapshots))
        self.assertEqual([frame["tools"][0]["status"] for frame in snapshots[1:]], ["running", "done"])

    async def test_thinking_at_the_preview_limit_stops_publishing_identical_frames(self):
        run = runner.Run(SESSION_ID, "Test", None, -1, "")
        state = runner._StreamState(run)
        state.consume({"type": "message_start", "message": {"role": "assistant"}})
        for value in ("x" * (runner._THINKING_LIMIT + 1), "extra", ""):
            state.consume({"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": value}})

        self.assertEqual(run.stream_snapshot["revision"], 2)
        self.assertEqual(run.stream_snapshot["thinking"], "x" * runner._THINKING_LIMIT)

    async def _stop_tailer(self, task):
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
