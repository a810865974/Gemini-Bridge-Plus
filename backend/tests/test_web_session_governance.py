"""Web session isolation and Copilot ownership, with no live browser or filesystem."""
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from gemini_bridge.gembridge_ext.copilot_web import chat_pruner as prune, driver
from gemini_bridge.gembridge_ext.multi_engine import copilot_web_runner as runner
from gemini_bridge.gembridge_ext.multi_engine.session_router import decide_session_route

HOME = driver.COPILOT_HOME_URL
CHAT = HOME + "chat/conversation/abc-123"
OTHER = HOME + "chats/another_234"


class WebRoutingTests(TestCase):
    def test_auto_and_overrides(self):
        for engine in ("gemini_web", "gemini_web_2", "copilot_web"):
            for policy, changes, expected_action, reason in (
                ("auto", {}, "resume", ""),
                ("auto", {"taskId": ""}, "resume", ""),
                ("auto", {"taskId": "other"}, "resume", ""),
                ("auto", {"updatedTs": 199}, "resume", ""),
                ("auto", {"lastStatus": "failed"}, "resume", ""),
                ("auto", {"lastStatus": "error"}, "resume", ""),
                ("resume", {"lastStatus": "failed", "updatedTs": 1, "taskId": "other"}, "resume", ""),
                ("fresh_clean", {}, "fresh_clean", "policy_fresh_clean"),
            ):
                with self.subTest(engine=engine, policy=policy, changes=changes):
                    route = decide_session_route(
                        engine=engine, policy=policy, conv_id="cid", active_task_id="task",
                        prev_sess={"taskId": "task", "updatedTs": 201, **changes},
                        now_ts=2000, project_root=None,
                    )
                    self.assertEqual(route.action, expected_action)
                    self.assertEqual(route.effective_conv_id, "" if expected_action == "fresh_clean" else "cid")
                    if reason:
                        self.assertEqual(route.reasons, [reason])
                        self.assertEqual(route.handoff_block, "")


class CopilotTests(IsolatedAsyncioTestCase):
    async def test_runner_new_resume_and_force(self):
        answer = driver.CopilotWebResult(text="ok", tab_id="tab", url=CHAT)
        with (
            patch.object(runner, "ensure_chrome_running", return_value=False),
            patch.object(driver.CopilotWebDriver, "ask", return_value=answer) as ask,
            patch.object(runner, "_maintain_owned_chats") as maintain,
        ):
            for cid, force, fresh in (("", False, True), ("id", False, False), ("id", True, True)):
                result = await runner.run_copilot_web_consult(
                    prompt="review", conversation_id=cid, target_url=CHAT, force_new_chat=force,
                )
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["chatUrl"], CHAT)
                self.assertIs(ask.await_args.kwargs["new_chat"], fresh)
                self.assertEqual(ask.await_args.kwargs["target_url"], "" if fresh else CHAT)
                self.assertIs(maintain.call_args.kwargs["allow_register_new"], fresh)
                self.assertEqual(result["threadId"], answer.tab_id)

    async def test_only_cold_start_creates_background_tab(self):
        drv = driver.CopilotWebDriver(port=9333)
        existing = {"id": "existing", "url": OTHER}
        with (
            patch.object(driver, "list_copilot_tabs", side_effect=[[existing], []]),
            patch.object(driver, "create_tab", return_value={"id": "cold", "webSocketDebuggerUrl": "ws://mock"}) as create,
        ):
            self.assertIs(await drv._acquire_tab(), existing)
            create.assert_not_awaited()
            tab = await drv._acquire_tab(timeout=4.0)
            create.assert_awaited_once_with(HOME, 9333, background=True, timeout=4.0)
            self.assertTrue(tab["_created"])
            self.assertEqual(tab["wsUrl"], "ws://mock")
            cdp = AsyncMock()
            await drv._route_chat(cdp, tab, True, OTHER)
            cdp.send.assert_not_awaited()

    async def test_navigation_and_archive_baseline(self):
        for fresh, current, destination in ((True, OTHER, HOME), (False, CHAT, CHAT), (False, OTHER, CHAT)):
            with self.subTest(fresh=fresh, current=current):
                drv = driver.CopilotWebDriver()
                cdp = AsyncMock()
                cdp.send.return_value = {}
                tab = {"id": "tab", "url": current, "wsUrl": "ws://mock"}
                state = {"ready": True, "count": 0 if fresh else 1, "url": destination, "documentStart": 2}

                async def evaluate(expr, *, state=state, current=current, **kwargs):
                    if expr == "location.href":
                        return current
                    if expr == "performance.timeOrigin":
                        return 1
                    return state

                cdp.eval.side_effect = evaluate
                pdf = Path("mock-full.pdf")
                plan = SimpleNamespace(pdf_path=pdf if fresh else None, prompt_prefix="", hashes={})
                with (
                    patch.object(driver, "list_copilot_tabs", return_value=[tab]),
                    patch.object(driver, "CdpSession", return_value=cdp),
                    patch.object(driver, "_ARCHIVE_TRACKER") as tracker,
                    patch.object(Path, "unlink"),
                    patch.object(drv, "_upload_files", return_value={"ok": True}) as upload,
                    patch.object(drv, "_select_model"),
                    patch.object(drv, "_submit_prompt", return_value=True),
                    patch.object(drv, "_wait_response", return_value=("ok", "reply", "deep", CHAT, "")),
                ):
                    tracker.prepare.return_value = plan
                    result = await drv.ask("hello", new_chat=fresh, target_url=CHAT, attach_repo_root=Path("."))
                self.assertTrue(result.ok, result.error)
                self.assertEqual(result.url, CHAT)
                self.assertIs(tracker.prepare.call_args.kwargs["tab_created"], fresh)
                if fresh:
                    self.assertEqual(upload.await_args.args[1], [pdf])
                else:
                    upload.assert_not_awaited()
                    self.assertEqual(tracker.prepare.call_args.args[1], "tab:abc-123")
                if current == destination:
                    cdp.send.assert_not_awaited()
                else:
                    cdp.send.assert_awaited_once_with("Page.navigate", {"url": destination}, timeout=8.0)

    async def test_rejects_wrong_chat_before_upload(self):
        with self.assertRaises(driver.CdpError):
            driver.CopilotWebDriver._check_chat({"_target": CHAT, "_new_chat": False}, {"url": OTHER})
        with self.assertRaises(driver.CdpError):
            driver.CopilotWebDriver._check_chat({"_target": HOME, "_new_chat": True}, {"url": CHAT})


class OwnershipTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = Path("mock-state")
        self.files = {}
        self.enterContext(patch.object(Path, "mkdir"))
        self.enterContext(patch.object(prune, "read_json", side_effect=self.files.get))
        self.enterContext(patch.object(prune, "write_json", side_effect=self.files.__setitem__))

    def test_urls(self):
        self.assertEqual(prune.extract_copilot_chat_id(CHAT + "?x=1"), "abc-123")
        self.assertEqual(prune.extract_copilot_chat_id(OTHER + "/#test"), "another_234")
        for url in (HOME, CHAT + "/extra", "https://example.com/chats/manual",
                    "https://copilot.microsoft.com.evil.test/chats/abc", HOME + "chats/%2F"):
            self.assertIsNone(prune.extract_copilot_chat_id(url))

    async def test_only_owned_oldest_two_and_keep_five(self):
        for n in range(8):
            prune.record_owned_chat(self.directory, 9222, HOME + f"chats/owned{n}")
        self.assertIsNone(prune.record_owned_chat(self.directory, 9222, OTHER, create_if_missing=False))
        self.assertEqual(prune.get_prune_candidates(self.directory, 9333), [])
        self.assertIn(self.directory / "copilot_web_owned_chats_9222.json", self.files)
        self.assertEqual(prune.get_prune_candidates(self.directory, 9222), ["owned0", "owned1", "owned2"])
        cdp = AsyncMock()
        cdp.eval.return_value = True
        result = await prune.prune_old_owned_chats(cdp, self.directory, 9222)
        self.assertEqual(result["deleted"], ["owned0", "owned1"])
        for n, call in enumerate(cdp.eval.await_args_list):
            self.assertIn(f"/chats/owned{n}", call.args[0])
            self.assertNotIn(OTHER, call.args[0])
        self.assertEqual(cdp.eval.await_count, 2)
        await prune.prune_old_owned_chats(cdp, self.directory, 9222, exclude_chat_id="owned2")
        self.assertEqual(cdp.eval.await_count, 2)
        cdp.eval.side_effect = TimeoutError
        await prune.prune_old_owned_chats(cdp, self.directory, 9222)
        self.assertEqual(prune.get_prune_candidates(self.directory, 9222), ["owned2"])
        cdp.eval.side_effect = None
        await prune.prune_old_owned_chats(cdp, self.directory, 9222)
        self.assertEqual(len(prune.get_prune_candidates(self.directory, 9222, keep=0)), 5)

    async def test_already_gone_entries_do_not_block_copilot_pruning(self):
        for n in range(8):
            prune.record_owned_chat(self.directory, 9222, HOME + f"chats/owned{n}")
        cdp = AsyncMock()
        cdp.eval.side_effect = ["already_gone", True, True]
        result = await prune.prune_old_owned_chats(cdp, self.directory, 9222)
        self.assertEqual(result["deleted"], ["owned1", "owned2"])
        self.assertEqual(prune.get_prune_candidates(self.directory, 9222), [])
        self.assertIn("chatLinks().length > 0", prune._DELETE)
