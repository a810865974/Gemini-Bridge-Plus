import asyncio
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import httpx

from gemini_bridge.control_store import Problem, Store
from gemini_bridge.files import add_file_tools
from gemini_bridge.i18n import save_ui_lang_pref
from gemini_bridge.native_host import dispatch
from gemini_bridge.owner_auth import OwnerAuth, secret_connection_id
from gemini_bridge.permission_engine import Permissions, ProtectedMCP
from gemini_bridge.permission_scope import Scope
from gemini_bridge.plugins import PluginContext
from gemini_bridge.project_registry import Projects
from gemini_bridge.service import build_app


class ChatTicketTests(unittest.TestCase):
    def setUp(self):
        if os.name == "nt":
            env_dir = tempfile.TemporaryDirectory()
            self.addCleanup(env_dir.cleanup)
            env_root = Path(env_dir.name)
            for sub in ("home", "local", "roaming"):
                (env_root / sub).mkdir(exist_ok=True)
            self.enterContext(patch.object(Path, "home", return_value=env_root / "home"))
            self.enterContext(patch.dict(os.environ, {
                "LOCALAPPDATA": str(env_root / "local"),
                "APPDATA": str(env_root / "roaming"),
            }))

    def test_dashboard_includes_requested_chat_outside_recent_sessions(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            store = Store(directory / "control.sqlite3")
            store.sync_links("local", {"link": "Gemini"})
            old_path = "/app/older-chat"
            token = store.chat_ticket("local", "link", old_path)["sessionToken"]
            store.set_chat_project("local", "link", old_path, "beta")
            for i in range(50):
                store.chat_ticket("local", "link", f"/app/recent-{i}")

            with patch("gemini_bridge.native_host.health", return_value=("local", {})):
                request = {"v": 1, "op": "dashboard.get"}
                recent = dispatch(request, directory)["data"]["chatSessions"]
                scoped = dispatch({**request, "chatPath": old_path}, directory)["data"]["chatSessions"]
                newest = dispatch({**request, "chatPath": "/app/recent-49"}, directory)["data"]["chatSessions"]
            self.assertEqual(len(recent), 50)
            self.assertEqual(newest, recent)
            self.assertEqual(scoped[:-1], recent)
            self.assertEqual(scoped[-1], {
                "cid": "link", "path": old_path, "mode": "inherit", "project": "beta", "revision": 2,
            })
            self.assertNotIn(token, json.dumps(scoped))

    def test_binding_is_per_connection_and_idempotent(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "store.db")
            store.sync_links("local", {"link": "Gemini", "other": "CLI"})
            draft = "draft:" + str(uuid.uuid4())
            def issue(path, candidate=None):
                return store.chat_ticket("local", "link", path, candidate)["sessionToken"]

            token = issue(draft)
            self.assertRegex(token, r"^GB-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}$")
            self.assertEqual(issue(draft), token)
            self.assertEqual(issue("/app/A", token), token)
            self.assertEqual(issue("/app/A"), token)
            self.assertNotEqual(issue("/app/B"), token)
            with self.assertRaises(Problem):
                issue("/app/B", token)
            with self.assertRaises(Problem):
                issue("/app/C", token)
            with self.assertRaises(PermissionError):
                store.check_chat_ticket("other", token)
            store.check_chat_ticket("other", None)

    def test_sibling_gemini_oauth_links_share_ticket_on_same_origin(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "store.db")
            store.sync_links("origin-a", {
                "link-a1": "Gemini · 11111111",
                "link-a2": "Gemini · 22222222",
                "cli-1": "CLI",
            })
            token = store.chat_ticket("origin-a", "link-a1", "/app/chat-1")["sessionToken"]
            exact = store.check_chat_ticket("link-a1", token)
            self.assertEqual(exact["path"], "/app/chat-1")
            sibling = store.check_chat_ticket("link-a2", token)
            self.assertEqual(sibling["path"], "/app/chat-1")
            self.assertEqual(sibling["token"], token)
            with self.assertRaises(PermissionError):
                store.check_chat_ticket("link-a2", "GB-0000-0000-0000")
            with self.assertRaises(PermissionError):
                store.check_chat_ticket("cli-1", token)
            store.sync_links("origin-b", {"link-b1": "Gemini · 33333333"})
            with self.assertRaises(PermissionError):
                store.check_chat_ticket("link-b1", token)

    def test_skip_session_ticket_setting_falls_back_to_local_permissions(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            store = Store(state / "store.db")
            store.sync_links("origin-a", {"link-a1": "Gemini · 11111111"})
            token = store.chat_ticket("origin-a", "link-a1", "/app/chat-1")["sessionToken"]
            with self.assertRaises(PermissionError):
                store.check_chat_ticket("link-a1", None)
            with self.assertRaises(PermissionError):
                store.check_chat_ticket("link-a1", "GB-0000-0000-0000")

            (state / "desktop_prefs.json").write_text(json.dumps({"skipSessionTicket": True}), encoding="utf-8")
            self.assertIsNone(store.check_chat_ticket("link-a1", None))
            self.assertIsNone(store.check_chat_ticket("link-a1", "GB-0000-0000-0000"))
            resolved = store.check_chat_ticket("link-a1", token)
            self.assertIsNotNone(resolved)
            self.assertEqual(resolved["path"], "/app/chat-1")

    def test_missing_ticket_precedes_effects_and_note_delivery(self):
        with tempfile.TemporaryDirectory() as folder:
            state, project = Path(folder) / "state", Path(folder) / "demo"
            state.mkdir()
            save_ui_lang_pref(state, "zh-CN")
            project.mkdir()
            (state / "projects.json").write_text(json.dumps({"default": "demo", "projects": {
                "demo": {"root": str(project), "tasks": {}, "instructions": []}}}))
            origin, secret = "https://tickets.example", "test-connection"
            cid = secret_connection_id(secret)
            app = build_app(state, 48765, origin, nonce="fixture", plugins=[],
                            auth_mode="secret-url", secret_token=secret)

            def native(op, **fields):
                with patch("gemini_bridge.native_host.health", return_value=(origin, {})):
                    reply = dispatch({"v": 1, "op": op, **fields}, state)
                self.assertTrue(reply["ok"], reply)
                return reply["data"]

            async def exercise():
                async with app.router.lifespan_context(app), httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url=origin,
                    headers={"Accept": "application/json, text/event-stream"},
                ) as client:
                    async def request(method, **params):
                        reply = await client.post("/mcp/" + secret, json={
                            "jsonrpc": "2.0", "id": 1, "method": method, "params": params})
                        return reply.json()["result"]

                    tools = (await request("tools/list"))["tools"]
                    self.assertTrue(all("session_id" in tool["inputSchema"]["properties"] for tool in tools))
                    native("policy.save", projectId="demo", revision=0, policy=dict(
                        connectionId=cid, read="allow", write="allow", delete="deny", command="ask",
                        push="deny", power="deny", tasks={}, plugins={}))
                    token = native("session.ticket", cid=cid, path="/app/A")["sessionToken"]
                    native("notes.enqueue", text="补充", cid=cid, sessionPath="/app/A")
                    args = {"path": "out.txt", "content": "ok"}
                    for extra in ({}, {"session_id": "invalid"}, {"session_token": "invalid"}):
                        result = await request("tools/call", name="write_file", arguments={**args, **extra})
                        self.assertTrue(result["isError"])
                        self.assertIn("填入凭证", result["content"][0]["text"])
                        self.assertFalse((project / "out.txt").exists())
                        self.assertEqual(native("dashboard.get")["ownerNotes"][0]["status"], "queued")
                    # 新参数 session_id 可正常通过
                    result = await request("tools/call", name="write_file", arguments={**args, "session_id": token})
                    self.assertFalse(result["isError"], result)
                    self.assertEqual((project / "out.txt").read_text(), "ok")
                    # 旧参数 session_token 不再兼容，会被拒绝
                    result_legacy = await request("tools/call", name="write_file", arguments={"path": "out2.txt", "content": "legacy", "session_token": token})
                    self.assertTrue(result_legacy["isError"], result_legacy)
                    self.assertFalse((project / "out2.txt").exists())
            asyncio.run(exercise())

    def test_session_modes_isolate_concurrent_chats_and_respect_project_deny(self):
        with tempfile.TemporaryDirectory() as folder:
            state, project = Path(folder) / "state", Path(folder) / "demo"
            state.mkdir()
            save_ui_lang_pref(state, "zh-CN")
            project.mkdir()
            (project / "readme.txt").write_text("hello")
            (state / "projects.json").write_text(json.dumps({"default": "demo", "projects": {
                "demo": {"root": str(project), "tasks": {}, "instructions": []}}}))
            origin, secret = "https://modes.example", "session-modes-test"
            cid = secret_connection_id(secret)
            app = build_app(state, 48766, origin, nonce="fixture", plugins=[],
                            auth_mode="secret-url", secret_token=secret)

            def native(op, **fields):
                with patch("gemini_bridge.native_host.health", return_value=(origin, {})):
                    reply = dispatch({"v": 1, "op": op, **fields}, state)
                self.assertTrue(reply["ok"], reply)
                return reply["data"]

            async def exercise():
                async with app.router.lifespan_context(app), httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url=origin,
                    headers={"Accept": "application/json, text/event-stream"},
                ) as client:
                    async def call_tool(name, **arguments):
                        reply = await client.post("/mcp/" + secret, json={
                            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": name, "arguments": arguments}})
                        return reply.json()["result"]

                    native("policy.save", projectId="demo", revision=0, policy=dict(
                        connectionId=cid, read="allow", write="allow", delete="deny", command="ask",
                        push="deny", power="deny", tasks={}, plugins={}))
                    token_a = native("session.ticket", cid=cid, path="/app/A")["sessionToken"]
                    token_b = native("session.ticket", cid=cid, path="/app/B")["sessionToken"]

                    # A 设为仅只读，B 保持继承默认（可写）
                    updated_a = native("session.mode", cid=cid, path="/app/A", mode="readonly")
                    self.assertEqual(updated_a["mode"], "readonly")
                    self.assertEqual(updated_a["revision"], 2)

                    dash = native("dashboard.get")
                    self.assertTrue(dash["capabilities"].get("sessionModes"))
                    sessions_by_path = {s["path"]: s for s in dash["chatSessions"]}
                    self.assertEqual(sessions_by_path["/app/A"]["mode"], "readonly")
                    self.assertEqual(sessions_by_path["/app/B"]["mode"], "inherit")
                    self.assertNotIn("token", sessions_by_path["/app/A"])
                    self.assertNotIn("sessionToken", sessions_by_path["/app/A"])

                    # 并发验证：A 读成功、A 写被拒；B 读成功、B 写成功
                    read_a, write_a, read_b, write_b = await asyncio.gather(
                        call_tool("read_file", path="readme.txt", session_id=token_a),
                        call_tool("write_file", path="a.txt", content="from-a", session_id=token_a),
                        call_tool("read_file", path="readme.txt", session_id=token_b),
                        call_tool("write_file", path="b.txt", content="from-b", session_id=token_b),
                    )
                    self.assertFalse(read_a["isError"], read_a)
                    result_a = json.loads(read_a["content"][0]["text"])
                    self.assertNotIn("file_cards", result_a)
                    self.assertEqual(set(result_a["file_card_reply"].keys()), {"block"})
                    opening, version, payload, closing = result_a["file_card_reply"]["block"].splitlines()
                    self.assertEqual((opening, version, closing), ("```text", "GB_FILES_V1", "```"))
                    (card_a,) = json.loads(payload)["files"]
                    self.assertEqual(card_a["label"], "readme.txt")
                    target_a = await asyncio.to_thread(
                        native, "fileCards.resolve", fileRef=card_a["fileRef"], chatPath="/app/A")
                    self.assertEqual(target_a, {"path": str(project / "readme.txt"), "kind": "file"})
                    self.assertTrue(write_a["isError"])
                    self.assertIn("仅只读", write_a["content"][0]["text"])
                    self.assertFalse((project / "a.txt").exists())
                    self.assertFalse(read_b["isError"], read_b)
                    self.assertFalse(write_b["isError"], write_b)
                    self.assertEqual((project / "b.txt").read_text(), "from-b")

                    # A 设为 disabled：A 连读也被拒，B 仍可读
                    native("session.mode", cid=cid, path="/app/A", mode="disabled")
                    dis_a = await call_tool("read_file", path="readme.txt", session_id=token_a)
                    ok_b = await call_tool("read_file", path="readme.txt", session_id=token_b)
                    self.assertTrue(dis_a["isError"])
                    self.assertIn("暂停", dis_a["content"][0]["text"])
                    self.assertFalse(ok_b["isError"], ok_b)

                    # A 设为 ask：写操作降级为 pending 审批，A 切回 readonly 时仅 A 的待审批变 stale，不影响 B
                    native("session.mode", cid=cid, path="/app/A", mode="ask")
                    native("session.mode", cid=cid, path="/app/B", mode="ask")
                    pend_a = await call_tool("write_file", path="a_ask.txt", content="1", session_id=token_a)
                    pend_b = await call_tool("write_file", path="b_ask.txt", content="2", session_id=token_b)
                    aid_a = pend_a["structuredContent"]["id"]
                    aid_b = pend_b["structuredContent"]["id"]
                    self.assertEqual(pend_a["structuredContent"]["status"], "pending")
                    self.assertEqual(pend_b["structuredContent"]["status"], "pending")
                    cards = {card["id"]: card for card in native("approvals.list")["items"]}
                    self.assertEqual(cards[aid_b]["allowOptions"], [])
                    with self.assertRaisesRegex(Problem, "只支持单次"):
                        Store(state / "control.sqlite3").decide(aid_b, "allow_all", instance=origin)

                    native("session.mode", cid=cid, path="/app/A", mode="readonly")
                    st_a = await call_tool("approval_status", id=aid_a, session_id=token_a)
                    st_b = await call_tool("approval_status", id=aid_b, session_id=token_b)
                    self.assertEqual(st_a["structuredContent"]["status"], "stale")
                    self.assertEqual(st_b["structuredContent"]["status"], "pending")
                    self.assertFalse((project / "a_ask.txt").exists())
                    self.assertFalse((project / "b_ask.txt").exists())
                    native("approvals.decide", id=aid_b, decision="allow_once")
                    async with asyncio.timeout(5):
                        while not (project / "b_ask.txt").exists():
                            await asyncio.sleep(0.05)
                    self.assertEqual((project / "b_ask.txt").read_text(), "2")

                    # 项目明确禁止优先：项目 write="deny" 时，即使 B 是 inherit 也拒绝写入
                    native("session.mode", cid=cid, path="/app/B", mode="inherit")
                    native("policy.save", projectId="demo", revision=1, policy=dict(
                        connectionId=cid, read="allow", write="deny", delete="deny", command="ask",
                        push="deny", power="deny", tasks={}, plugins={}))
                    denied_b = await call_tool("write_file", path="b_denied.txt", content="no", session_id=token_b)
                    self.assertTrue(denied_b["isError"])
                    self.assertFalse((project / "b_denied.txt").exists())
            asyncio.run(exercise())

    def test_session_project_isolates_concurrent_chats_and_approvals(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state = root / "state"
            alpha = root / "alpha"
            beta = root / "beta"
            state.mkdir()
            alpha.mkdir()
            beta.mkdir()
            (alpha / "readme.txt").write_text("alpha-content\n", encoding="utf-8")
            (alpha / "only_alpha.txt").write_text("a", encoding="utf-8")
            (beta / "readme.txt").write_text("beta-content\n", encoding="utf-8")
            (beta / "only_beta.txt").write_text("b", encoding="utf-8")
            save_ui_lang_pref(state, "zh-CN")
            (state / "projects.json").write_text(json.dumps({
                "default": "alpha",
                "projects": {
                    "alpha": {"root": str(alpha), "tasks": {}, "instructions": []},
                    "beta": {"root": str(beta), "tasks": {}, "instructions": []},
                },
            }))
            origin, secret = "https://session-projects.example", "session-projects-test"
            cid = secret_connection_id(secret)
            app = build_app(state, 48767, origin, nonce="fixture", plugins=[],
                            auth_mode="secret-url", secret_token=secret)

            def native_raw(op, **fields):
                with patch("gemini_bridge.native_host.health", return_value=(origin, {})):
                    return dispatch({"v": 1, "op": op, **fields}, state)

            def native(op, **fields):
                reply = native_raw(op, **fields)
                self.assertTrue(reply["ok"], reply)
                return reply["data"]

            async def exercise():
                async with app.router.lifespan_context(app), httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url=origin,
                    headers={"Accept": "application/json, text/event-stream"},
                ) as client:
                    async def call_tool(name, **arguments):
                        reply = await client.post("/mcp/" + secret, json={
                            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": name, "arguments": arguments}})
                        return reply.json()["result"]

                    for proj in ("alpha", "beta"):
                        native("policy.save", projectId=proj, revision=0, policy=dict(
                            connectionId=cid, read="allow", write="ask", delete="deny", command="ask",
                            push="deny", power="deny", tasks={}, plugins={}))

                    token_a = native("session.ticket", cid=cid, path="/app/tab-a")["sessionToken"]
                    token_b = native("session.ticket", cid=cid, path="/app/tab-b")["sessionToken"]

                    # Error validation: unknown project or unregistered chat path
                    bad_proj = native_raw("session.project", cid=cid, path="/app/tab-b", project="missing")
                    self.assertFalse(bad_proj["ok"])
                    self.assertEqual(bad_proj["error"]["code"], "not_found")
                    bad_chat = native_raw("session.project", cid=cid, path="/app/no-ticket", project="beta")
                    self.assertFalse(bad_chat["ok"])
                    self.assertEqual(bad_chat["error"]["code"], "not_found")

                    # Bind tab-b to beta; tab-a remains unbound (inherits global default alpha)
                    bound_b = native("session.project", cid=cid, path="/app/tab-b", project="beta")
                    self.assertEqual(bound_b["project"], "beta")
                    self.assertEqual(bound_b["revision"], 2)

                    dash = native("dashboard.get")
                    self.assertTrue(dash["capabilities"].get("sessionProjects"))
                    sessions_by_path = {s["path"]: s for s in dash["chatSessions"]}
                    self.assertIsNone(sessions_by_path["/app/tab-a"]["project"])
                    self.assertEqual(sessions_by_path["/app/tab-b"]["project"], "beta")

                    # Concurrent calls across both tabs resolve independently
                    scope_a, scope_b, scope_b_explicit, lines_a, lines_b, file_a, file_b, dir_b = await asyncio.gather(
                        call_tool("file_access_scope", session_id=token_a),
                        call_tool("file_access_scope", session_id=token_b),
                        call_tool("file_access_scope", project="alpha", session_id=token_b),
                        call_tool("read_lines", path="readme.txt", session_id=token_a),
                        call_tool("read_lines", path="readme.txt", session_id=token_b),
                        call_tool("read_file", path="readme.txt", session_id=token_a),
                        call_tool("read_file", path="readme.txt", session_id=token_b),
                        call_tool("list_directory", path=".", session_id=token_b),
                    )
                    for res in (scope_a, scope_b, scope_b_explicit, lines_a, lines_b, file_a, file_b, dir_b):
                        self.assertFalse(res["isError"], res)

                    sa = json.loads(scope_a["content"][0]["text"])
                    sb = json.loads(scope_b["content"][0]["text"])
                    sbe = json.loads(scope_b_explicit["content"][0]["text"])
                    self.assertEqual(sa["project"], "alpha")
                    self.assertEqual(Path(sa["file_tools_relative_to"]), alpha.resolve())
                    self.assertEqual(sb["project"], "beta")
                    self.assertEqual(Path(sb["file_tools_relative_to"]), beta.resolve())
                    self.assertEqual(sbe["project"], "alpha")

                    self.assertIn("alpha-content", lines_a["content"][0]["text"])
                    self.assertIn("beta-content", lines_b["content"][0]["text"])
                    self.assertIn("alpha-content", file_a["content"][0]["text"])
                    self.assertIn("beta-content", file_b["content"][0]["text"])
                    self.assertIn("only_beta.txt", dir_b["content"][0]["text"])
                    self.assertNotIn("only_alpha.txt", dir_b["content"][0]["text"])

                    # Relative-path write approval on tab-b targets beta and executes into beta
                    pend_b = await call_tool("write_file", path="from_b.txt", content="ok-b", session_id=token_b)
                    aid_b = pend_b["structuredContent"]["id"]
                    self.assertEqual(pend_b["structuredContent"]["status"], "pending")
                    cards = {c["id"]: c for c in native("approvals.list")["items"]}
                    self.assertEqual(cards[aid_b]["projectId"], "beta")
                    native("approvals.decide", id=aid_b, decision="allow_once")
                    async with asyncio.timeout(5):
                        while not (beta / "from_b.txt").exists():
                            await asyncio.sleep(0.05)
                    self.assertEqual((beta / "from_b.txt").read_text(encoding="utf-8"), "ok-b")
                    self.assertFalse((alpha / "from_b.txt").exists())

                    # Switching tab-b's workspace marks only tab-b's pending approval stale (not tab-a's)
                    pend_a = await call_tool("write_file", path="from_a.txt", content="ok-a", session_id=token_a)
                    pend_b2 = await call_tool("write_file", path="stale_b.txt", content="nope", session_id=token_b)
                    aid_a = pend_a["structuredContent"]["id"]
                    aid_b2 = pend_b2["structuredContent"]["id"]
                    native("session.project", cid=cid, path="/app/tab-b", project="alpha")
                    st_a = await call_tool("approval_status", id=aid_a, session_id=token_a)
                    st_b2 = await call_tool("approval_status", id=aid_b2, session_id=token_b)
                    self.assertEqual(st_a["structuredContent"]["status"], "pending")
                    self.assertEqual(st_b2["structuredContent"]["status"], "stale")
                    native("approvals.decide", id=aid_a, decision="cancel")

                    # Clear binding back to inherit global default (None), then re-bind to beta & remove beta
                    cleared = native("session.project", cid=cid, path="/app/tab-b", project=None)
                    self.assertIsNone(cleared["project"])
                    native("session.project", cid=cid, path="/app/tab-b", project="beta")
                    await asyncio.to_thread(native, "projects.remove", projectId="beta")
                    dash_after_rm = native("dashboard.get")
                    sess_after_rm = {s["path"]: s for s in dash_after_rm["chatSessions"]}
                    self.assertIsNone(sess_after_rm["/app/tab-b"]["project"])
                    fallback_b = await call_tool("file_access_scope", session_id=token_b)
                    self.assertFalse(fallback_b["isError"], fallback_b)
                    self.assertEqual(json.loads(fallback_b["content"][0]["text"])["project"], "alpha")

                    # Rebinding across tunnel restart preserves bound project
                    store = Store(state / "control.sqlite3")
                    store.sync_links("https://old-proj.example", {"link-old": "Gemini · 11111111"})
                    t_rebind = store.chat_ticket("https://old-proj.example", "link-old", "/app/keep")["sessionToken"]
                    store.set_chat_project("https://old-proj.example", "link-old", "/app/keep", "alpha")
                    store.sync_links("https://new-proj.example", {"link-new": "Gemini · 22222222"})
                    rebound = store.chat_ticket("https://new-proj.example", "link-new", "/app/keep", t_rebind)
                    self.assertEqual(rebound["sessionToken"], t_rebind)
                    self.assertEqual(rebound["project"], "alpha")

            asyncio.run(exercise())

    def test_owner_auth_revoke_token_isolates_sibling_links_and_enables_wal(self):
        from mcp.shared.auth import OAuthClientInformationFull

        with tempfile.TemporaryDirectory() as folder:
            auth = OwnerAuth(Path(folder) / "owner.sqlite3", "https://oauth.example", "fixture")
            with auth.tx() as db:
                mode = db.execute("PRAGMA journal_mode").fetchone()[0]
                self.assertEqual(mode.lower(), "wal")
                t1 = auth.issue(db, "client-1")
                t2 = auth.issue(db, "client-1")
                auth.put(db, "pending", "pending-key", "client-1", 600, '["client-1",{},false]')
                auth.put(db, "code", "code-key", "client-1", 180, '{"code":"code-key"}')

            client = OAuthClientInformationFull(
                client_id="client-1",
                redirect_uris=["https://oauth-redirect.googleusercontent.com/r/demo"],
            )

            async def exercise():
                conns_before = auth.connections()
                self.assertEqual(len(conns_before), 2)

                # 1. Revoking link-1's access token removes ONLY that access token; refresh & link-2 remain valid.
                at1 = await auth.load_access_token(t1.access_token)
                self.assertIsNotNone(at1)
                await auth.revoke_token(at1)
                self.assertIsNone(await auth.load_access_token(t1.access_token))
                self.assertIsNotNone(await auth.load_refresh_token(client, t1.refresh_token))
                self.assertIsNotNone(await auth.load_access_token(t2.access_token))
                self.assertIsNotNone(await auth.load_refresh_token(client, t2.refresh_token))

                # Re-issue a fresh access token on link-1, then revoke link-1's refresh token.
                refreshed = await auth.exchange_refresh_token(
                    client, await auth.load_refresh_token(client, t1.refresh_token), []
                )
                self.assertIsNotNone(await auth.load_access_token(refreshed.access_token))
                rt1 = await auth.load_refresh_token(client, t1.refresh_token)
                await auth.revoke_token(rt1)

                # Link-1 refresh + access are gone; link-2 refresh + access + pending + code stay intact.
                self.assertIsNone(await auth.load_refresh_token(client, t1.refresh_token))
                self.assertIsNone(await auth.load_access_token(refreshed.access_token))
                self.assertIsNotNone(await auth.load_refresh_token(client, t2.refresh_token))
                self.assertIsNotNone(await auth.load_access_token(t2.access_token))
                self.assertEqual(len(auth.connections()), 1)
                with auth.tx() as db:
                    self.assertIsNotNone(auth.get(db, "pending", "pending-key"))
                    self.assertIsNotNone(auth.get(db, "code", "code-key"))

            asyncio.run(exercise())

    def test_dashboard_get_chat_path_includes_older_and_rebound_sessions(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state"
            state.mkdir()
            origin = "https://chatpath.example"
            store = Store(state / "control.sqlite3", note_instance=origin)
            links = {"link-1": "Gemini · 11111111"}
            store.sync_links(origin, links)
            store.register_catalog(origin, {"projects": {"alpha": {"root": str(state), "tasks": {}}}, "default": "alpha"}, links)

            for i in range(55):
                store.chat_ticket(origin, "link-1", f"/app/chat-{i}")
            store.set_chat_mode(origin, "link-1", "/app/chat-0", "readonly")
            store.set_chat_project(origin, "link-1", "/app/chat-0", "alpha")

            default_list = store.list_chat_sessions(origin)
            self.assertEqual(len(default_list), 50)
            self.assertNotIn("/app/chat-0", {s["path"] for s in default_list})

            targeted = store.list_chat_sessions(origin, chat_path="/app/chat-0")
            by_path = {s["path"]: s for s in targeted}
            self.assertIn("/app/chat-0", by_path)
            self.assertEqual(by_path["/app/chat-0"]["mode"], "readonly")
            self.assertEqual(by_path["/app/chat-0"]["project"], "alpha")

            with patch("gemini_bridge.native_host.health", return_value=(origin, {})):
                reply = dispatch({"v": 1, "op": "dashboard.get", "chatPath": "/app/chat-0"}, state)
                self.assertTrue(reply["ok"], reply)
                dash_paths = {s["path"] for s in reply["data"]["chatSessions"]}
                self.assertIn("/app/chat-0", dash_paths)

                bad = dispatch({"v": 1, "op": "dashboard.get", "chatPath": 123}, state)
                self.assertFalse(bad["ok"])
                self.assertEqual(bad["error"]["code"], "invalid_request")

    def test_chat_ticket_rebind_migrates_notes_and_replies_and_preserves_active_sibling(self):
        with tempfile.TemporaryDirectory() as folder:
            origin = "https://rebind-notes.example"
            store = Store(Path(folder) / "control.sqlite3", note_instance=origin)
            store.sync_links(origin, {
                "link-a1": "Gemini · 11111111",
                "link-a2": "Gemini · 22222222",
            })

            # 1. Active sibling on same instance must NOT steal cid or orphan notes/replies.
            token_active = store.chat_ticket(origin, "link-a1", "/app/active-chat")["sessionToken"]
            store.enqueue_note("stay-with-a1", cid="link-a1", session_path="/app/active-chat")
            reply_active = store.issue_reply("link-a1", token_active, "codex")
            res = store.chat_ticket(origin, "link-a2", "/app/active-chat", draft_token=token_active)
            self.assertEqual(res["sessionToken"], token_active)
            self.assertEqual(store.check_chat_ticket("link-a2", token_active)["cid"], "link-a1")
            delivered_reply = store.receive_reply(reply_active, "reply-active", sender="codex")
            self.assertEqual(delivered_reply["scope"], "session")
            self.assertEqual(delivered_reply["sessionPath"], "/app/active-chat")
            claimed = store.claim_pending_notes("link-a1", "read_file", token_active)
            self.assertEqual([n["text"] for n in claimed], ["stay-with-a1", "reply-active"])

            # 2. Disconnected prior link: rebinding via draft_token AND no-draft migrates notes & reply_bindings.
            token_d = store.chat_ticket(origin, "link-a1", "/app/migrate-draft")["sessionToken"]
            token_s = store.chat_ticket(origin, "link-a1", "/app/migrate-stale")["sessionToken"]
            store.enqueue_note("note-d", cid="link-a1", session_path="/app/migrate-draft")
            store.enqueue_note("note-s", cid="link-a1", session_path="/app/migrate-stale")
            rid_d = store.issue_reply("link-a1", token_d, "codex")
            rid_s = store.issue_reply("link-a1", token_s, "codex")

            # Disconnect link-a1, leaving only link-a2 active on the same instance.
            store.sync_links(origin, {"link-a2": "Gemini · 22222222"})
            rebound_d = store.chat_ticket(origin, "link-a2", "/app/migrate-draft", draft_token=token_d)
            rebound_s = store.chat_ticket(origin, "link-a2", "/app/migrate-stale")
            self.assertEqual(rebound_d["sessionToken"], token_d)
            self.assertEqual(rebound_s["sessionToken"], token_s)

            rep_d = store.receive_reply(rid_d, "reply-d", sender="codex")
            rep_s = store.receive_reply(rid_s, "reply-s", sender="codex")
            self.assertEqual((rep_d["scope"], rep_d["sessionPath"]), ("session", "/app/migrate-draft"))
            self.assertEqual((rep_s["scope"], rep_s["sessionPath"]), ("session", "/app/migrate-stale"))
            self.assertEqual(
                [n["text"] for n in store.claim_pending_notes("link-a2", "read_file", token_d)],
                ["note-d", "reply-d"],
            )
            self.assertEqual(
                [n["text"] for n in store.claim_pending_notes("link-a2", "read_file", token_s)],
                ["note-s", "reply-s"],
            )

    def test_sibling_cross_link_stateful_approvals_handles_and_transfer_tickets(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state, project = root / "state", root / "demo"
            state.mkdir()
            project.mkdir()
            sample = project / "data.txt"
            sample.write_text("hello", encoding="utf-8")
            save_ui_lang_pref(state, "en")
            config = state / "projects.json"
            config.write_text(json.dumps({"default": "demo", "projects": {
                "demo": {"root": str(project), "tasks": {}, "instructions": []}}}))
            origin = "https://cross-sibling.example"
            active_links = {
                "link-a1": "Gemini · 11111111",
                "link-a2": "Gemini · 22222222",
                "cli-1": "CLI",
            }

            class SiblingAuth(OwnerAuth):
                def connections(self):
                    return dict(active_links)

            auth = SiblingAuth(state / "owner.sqlite3", origin, "fixture")
            projects = Projects(config, root, state)
            mcp = ProtectedMCP("Cross sibling fixture")
            add_file_tools(mcp, root, state, origin, auth.create_upload_ticket, auth.create_download_ticket,
                           projects=projects)
            plugins = PluginContext(mcp, projects, state, auth)
            permissions = Permissions(mcp, projects, auth, state / "control.sqlite3", plugins, approval_wait=0)
            permissions.sync_links()
            store = permissions.store

            for cid_name in ("link-a1", "link-a2"):
                store.save(
                    "demo",
                    dict(connectionId=cid_name, read="allow", write="ask", delete="deny",
                         push="deny", power="deny", tasks={}, plugins={}),
                    0,
                    projects.config["projects"],
                    set(),
                )
            token1 = store.chat_ticket(origin, "link-a1", "/app/chat-1")["sessionToken"]
            token2 = store.chat_ticket(origin, "link-a2", "/app/chat-2")["sessionToken"]

            async def exercise():
                # 1. link-a1 creates approval A1 -> sibling link-a2 checks status (pending -> succeeded with result).
                ask1 = await permissions.call(
                    "link-a1", "write_file", {"path": "out1.txt", "content": "from-a1", "session_id": token1}
                )
                aid1 = ask1.structuredContent["id"]
                st_pending = await permissions.call("link-a2", "approval_status", {"id": aid1, "session_id": token1})
                st_pending_data = st_pending if isinstance(st_pending, dict) else st_pending.structuredContent
                self.assertEqual(st_pending_data["status"], "pending")

                # Different chat token T2 on link-a2 MUST NOT see A1.
                with self.assertRaises(Problem):
                    await permissions.call("link-a2", "approval_status", {"id": aid1, "session_id": token2})

                store.decide(aid1, "allow_once", instance=origin)
                with store.read_tx() as db:
                    approved = db.execute("SELECT * FROM approvals WHERE id=?", (aid1,)).fetchone()
                await permissions.run_approved(approved)
                # Even after finish() sets snapshot=NULL, sibling link-a2 with token1 retrieves result!
                st_done = await permissions.call("link-a2", "approval_status", {"id": aid1, "session_id": token1})
                st_done_data = st_done if isinstance(st_done, dict) else st_done.structuredContent
                self.assertEqual(st_done_data["status"], "succeeded")
                self.assertIn("result", st_done_data)

                # 2. link-a1 creates approval A2 -> sibling link-a2 cancels it with token1 (but T2 cannot).
                ask2 = await permissions.call(
                    "link-a1", "write_file", {"path": "out2.txt", "content": "cancel-me", "session_id": token1}
                )
                aid2 = ask2.structuredContent["id"]
                with self.assertRaises(Problem):
                    await permissions.call("link-a2", "cancel_approval", {"id": aid2, "session_id": token2})
                cancelled = await permissions.call("link-a2", "cancel_approval", {"id": aid2, "session_id": token1})
                cancel_data = cancelled if isinstance(cancelled, dict) else cancelled.structuredContent
                self.assertEqual(cancel_data["status"], "cancelled")

                # 3. Cross-sibling handle resolution for verified session token only.
                sess1 = store.check_chat_ticket("link-a1", token1)
                sess2 = store.check_chat_ticket("link-a2", token2)
                scope = Scope("demo", ("task:build",), [str(project)], "run_task build")
                permissions.remember_handle("job-1", "task", "link-a1", scope, session=sess1)
                row = permissions.resolver.handle("link-a2", "task", "job-1", session=sess1)
                self.assertEqual(row["id"], "job-1")
                with self.assertRaises(PermissionError):
                    permissions.resolver.handle("link-a2", "task", "job-1", session=sess2)
                with self.assertRaises(PermissionError):
                    permissions.resolver.handle("cli-1", "task", "job-1", session=sess1)
                # Stale-instance current_links rows must not allow cross-sibling handle access once revoked on active instance.
                with store.tx() as db:
                    db.execute("INSERT OR REPLACE INTO current_links VALUES (?,?)", ("https://stale-origin.example", "link-a1"))
                    db.execute("INSERT OR REPLACE INTO current_links VALUES (?,?)", ("https://stale-origin.example", "link-a2"))
                    db.execute("DELETE FROM current_links WHERE instance=? AND cid=?", (origin, "link-a1"))
                with self.assertRaises(PermissionError):
                    permissions.resolver.handle("link-a2", "task", "job-1", session=sess1)
                with store.tx() as db:
                    db.execute("DELETE FROM current_links WHERE instance=?", ("https://stale-origin.example",))
                    db.execute("INSERT OR REPLACE INTO current_links VALUES (?,?)", (origin, "link-a1"))

                # 4. Transfer tickets are bound to chat session state and invalidated when disabled/changed.
                dl_res = await permissions.call(
                    "link-a1", "create_download_url", {"path": "data.txt", "session_id": token1}
                )
                dl_data = dl_res.structuredContent or json.loads(dl_res.content[0].text)
                ticket_id = dl_data["download_url"].rsplit("/", 1)[-1]
                info = auth.consume_download_ticket(ticket_id)
                self.assertIn("session", info["binding"])
                permissions.verify_ticket(info)

                # Switching chat to readonly invalidates old ticket (revision bump), while a new readonly download works.
                store.set_chat_mode(origin, "link-a1", "/app/chat-1", "readonly")
                with self.assertRaises(PermissionError):
                    permissions.verify_ticket(info)

                dl_ro = await permissions.call(
                    "link-a1", "create_download_url", {"path": "data.txt", "session_id": token1}
                )
                dl_ro_data = dl_ro.structuredContent or json.loads(dl_ro.content[0].text)
                info_ro = auth.consume_download_ticket(dl_ro_data["download_url"].rsplit("/", 1)[-1])
                permissions.verify_ticket(info_ro)

                # Disabling chat invalidates the readonly download ticket immediately.
                store.set_chat_mode(origin, "link-a1", "/app/chat-1", "disabled")
                with self.assertRaises(PermissionError):
                    permissions.verify_ticket(info_ro)

            asyncio.run(exercise())

    def test_legacy_uuidv4_ticket_migrates_to_short_ticket_on_claim(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "store.db")
            store.sync_links("local", {"link": "Gemini"})
            legacy_tok = str(uuid.uuid4())
            with store.tx() as db:
                db.execute(
                    "INSERT INTO chat_sessions(cid,chat_path,token,mode,project,revision) VALUES (?,?,?,?,?,?)",
                    ("link", "/app/legacy-chat", legacy_tok, "readonly", "projA", 3),
                )
                db.execute(
                    "INSERT INTO owner_notes(id,cid,text,mode,status,created_at,sender,instance,session_token,scope) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    ("n1", "link", "hi", "readonly", "pending", 1.0, "owner", "local", legacy_tok, "session"),
                )
                db.execute(
                    "INSERT INTO reply_bindings(reply_id,instance,cid,session_token,agent_from,expires) "
                    "VALUES (?,?,?,?,?,?)",
                    ("r1", "local", "link", legacy_tok, "codex", 9999999999.0),
                )
                db.execute(
                    "INSERT INTO handles(id,kind,cid,project,permission,target,session_token) VALUES (?,?,?,?,?,?,?)",
                    ("h1", "task", "link", "projA", "read", "t1", legacy_tok),
                )
            # lookup_only=True must stay strictly read-only and not mutate the DB.
            looked_up = store.chat_ticket("local", "link", "/app/legacy-chat", lookup_only=True)
            self.assertEqual(looked_up["sessionToken"], legacy_tok)
            with store.tx() as db:
                self.assertEqual(db.execute("SELECT token FROM chat_sessions WHERE cid='link' AND chat_path='/app/legacy-chat'").fetchone()[0], legacy_tok)
                self.assertEqual(db.execute("SELECT session_token FROM owner_notes WHERE id='n1'").fetchone()[0], legacy_tok)

            claimed = store.chat_ticket("local", "link", "/app/legacy-chat")
            new_tok = claimed["sessionToken"]
            self.assertRegex(new_tok, r"^GB-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}$")
            self.assertEqual(claimed["mode"], "readonly")
            self.assertEqual(claimed["project"], "projA")
            self.assertEqual(claimed["revision"], 3)
            self.assertEqual(store.chat_ticket("local", "link", "/app/legacy-chat")["sessionToken"], new_tok)
            with store.tx() as db:
                self.assertEqual(db.execute("SELECT session_token FROM owner_notes WHERE id='n1'").fetchone()[0], new_tok)
                self.assertEqual(db.execute("SELECT session_token FROM reply_bindings WHERE reply_id='r1'").fetchone()[0], new_tok)
                self.assertEqual(db.execute("SELECT session_token FROM handles WHERE id='h1'").fetchone()[0], new_tok)
