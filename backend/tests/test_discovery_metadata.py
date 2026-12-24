import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcp.shared.memory import create_connected_server_and_client_session

from gemini_bridge.service import SERVER_INSTRUCTIONS, build_app, server_instructions
from gemini_bridge.permission_engine import ProtectedMCP


class DiscoveryMetadataTests(unittest.TestCase):
    def test_server_instructions_and_tool_descriptions(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            project = tmp_path / "demo"
            project.mkdir()
            state = tmp_path / "state"
            state.mkdir()
            (state / "projects.json").write_text(
                json.dumps({"default": "demo", "projects": {"demo": {"root": str(project), "instructions": [], "tasks": {}}}}),
                encoding="utf-8",
            )

            # Capture the ProtectedMCP instance built by build_app
            created = []
            original_init = ProtectedMCP.__init__

            def spy_init(self, *args, **kwargs):
                created.append(self)
                return original_init(self, *args, **kwargs)

            ProtectedMCP.__init__ = spy_init
            try:
                build_app(state, 48765, "https://example.invalid", nonce="test-nonce")
            finally:
                ProtectedMCP.__init__ = original_init

            self.assertEqual(len(created), 1)
            mcp = created[0]
            self.assertEqual(mcp.instructions, SERVER_INSTRUCTIONS)
            self.assertEqual(mcp._mcp_server.instructions, SERVER_INSTRUCTIONS)

            for keyword in ("local code", "本地代码", "本机项目目录", "file_access_scope", "cloud sandbox", "inline backticks", "file manager"):
                self.assertIn(keyword, mcp.instructions)
            self.assertEqual("window_screenshot" in mcp.instructions, sys.platform == "win32")

            async def verify_protocol():
                async with create_connected_server_and_client_session(mcp._mcp_server) as session:
                    init = await session.initialize()
                    self.assertEqual(init.instructions, SERVER_INSTRUCTIONS)
                    self.assertIn("GB_FILES_V1", init.instructions)
                    self.assertIn("Copy each fileRef verbatim", init.instructions)
                    self.assertIn(
                        "仅在执行用户当前任务需要时调用本机工具。不要为了等待用户插话、维持会话或监视状态而建立长时间等待，"
                        "也不要周期性轮询工具。任务完成后停止调用；用户提出新需求时再继续工作。"
                        "用户插话先保存在本机，等下一次正常调用工具时随结果返回。",
                        init.instructions,
                    )
                    return {tool.name: tool for tool in (await session.list_tools()).tools}

            tools = asyncio.run(verify_protocol())
            self.assertEqual("window_screenshot" in tools, sys.platform == "win32")
            self.assertEqual("list_windows" in tools, sys.platform == "win32")
            expected_keywords = {
                "file_access_scope": ("local code", "prefer over cloud workspace"),
                "project_inspect": ("read_symbols", "grep_queries"),
                "list_directory": ("local directory", "project_inspect"),
                "read_file": ("local file", "project_inspect"),
                "read_image": ("local project image", "window_screenshot"),
                "write_file": ("local file", "overwrite=true"),
                "apply_patch": ("local project file", "Diff approval"),
                "git_read": ("local repository", "status, log, diff"),
                "git_exec": ("local repository", "git_ship"),
                "git_ship": ("Stage explicit paths", "commit"),
                "run_command": ("local project directory", "local approval"),
                "run_task": ("local project task", "job_id"),
            }
            for name, phrases in expected_keywords.items():
                self.assertIn(name, tools, f"Missing tool {name}")
                desc = tools[name].description or ""
                for phrase in phrases:
                    self.assertIn(phrase, desc, f"Tool {name} missing phrase {phrase!r}")
            # Legacy read tools superseded by project_inspect are hidden from tools/list by default
            for hidden_name in ("read_lines", "read_project_files", "search_files"):
                self.assertNotIn(hidden_name, tools, f"Legacy tool {hidden_name} should be hidden by default")

    def test_legacy_read_tools_restore_when_inspect_disabled_and_remain_callable(self):
        import os
        from unittest.mock import patch
        from gemini_bridge.gembridge_ext.builtin_plugins import set_builtin_plugin_enabled
        from gemini_bridge.gembridge_ext.power_pack import project_inspect_impl
        from gemini_bridge.file_cards import FileCards
        from gemini_bridge.control_store import Store

        with tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parent,
            ignore_cleanup_errors=True,
        ) as tmp:
            root = Path(tmp).resolve()
            project = root / "project"
            project.mkdir()
            (project / "demo.py").write_text("Alpha = 1\nalpha = 2\n", encoding="utf-8")
            state = root / "state"
            state.mkdir()
            (state / "projects.json").write_text(
                json.dumps({"default": "demo", "projects": {"demo": {"root": str(project), "instructions": [], "tasks": {}}}}),
                encoding="utf-8",
            )

            created = []
            original_init = ProtectedMCP.__init__

            def spy_init(self, *args, **kwargs):
                created.append(self)
                return original_init(self, *args, **kwargs)

            ProtectedMCP.__init__ = spy_init
            try:
                build_app(state, 48766, "https://example.invalid", nonce="test-nonce")
            finally:
                ProtectedMCP.__init__ = original_init

            mcp = created[0]
            cid = "test-client-compat"
            mcp.permissions.auth.connections = lambda: {cid: "TestClient"}
            mcp.permissions.sync_links()
            with mcp.permissions.store.tx() as db:
                db.execute(
                    "INSERT OR REPLACE INTO policies(cid, project, revision, data) VALUES (?, ?, ?, ?)",
                    (cid, "demo", 1, json.dumps({"read": "allow"})),
                )

            async def check_hidden_and_compat():
                async with create_connected_server_and_client_session(mcp._mcp_server) as session:
                    await session.initialize()
                    default_tools = {t.name for t in (await session.list_tools()).tools}
                    # 1. Hidden in tools/list, yet still callable via permissions.call for backward compat
                    self.assertIn("project_inspect", default_tools)
                    self.assertNotIn("read_lines", default_tools)
                    self.assertNotIn("read_project_files", default_tools)
                    self.assertNotIn("search_files", default_tools)
                    legacy_res = await mcp.permissions.call(cid, "read_lines", {"path": "demo.py", "start_line": 1, "max_lines": 2})
                    legacy_text = legacy_res["content"] if isinstance(legacy_res, dict) else legacy_res.content[0].text
                    self.assertIn("Alpha = 1", legacy_text)

                    # 2. Env override exposes legacy read tools
                    with patch.dict(os.environ, {"GEMINI_BRIDGE_EXPOSE_LEGACY_READ_TOOLS": "1"}):
                        env_tools = {t.name for t in (await session.list_tools()).tools}
                        for legacy_name in ("read_lines", "read_project_files", "search_files"):
                            self.assertIn(legacy_name, env_tools)

                    # 3. Disabling builtin_project_inspect automatically restores legacy tools in list_tools
                    set_builtin_plugin_enabled(state, "builtin_project_inspect", False)
                    fallback_tools = {t.name for t in (await session.list_tools()).tools}
                    self.assertNotIn("project_inspect", fallback_tools)
                    for legacy_name in ("read_lines", "read_project_files", "search_files"):
                        self.assertIn(legacy_name, fallback_tools)

            asyncio.run(check_hidden_and_compat())

            # 4. project_inspect grep_case_sensitive=True + FileCards.publish("project_inspect", ...) containment
            insp = project_inspect_impl(
                project,
                grep_queries=["Alpha"],
                grep_case_sensitive=True,
                read_items=[{"path": "demo.py", "start_line": 1, "max_lines": 5}],
            )
            hits = [m for m in insp["grep"]["Alpha"] if not m.get("context")]
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["line"], 1)

            # Inject traversal, .git, and absolute paths into search_hits to verify FileCards rejects them safely
            insp["search_hits"] = ["../outside.txt", ".git/config", str(root / "outside.txt"), "demo.py"]
            store = Store(state / "control.sqlite3")
            fc = FileCards(store, "https://example.invalid")
            fc.publish("project_inspect", insp, {"path": "/app/1234567890abcdef"})
            self.assertNotIn("file_cards", insp)
            self.assertEqual(set(insp["file_card_reply"].keys()), {"block"})
            opening, version, payload, closing = insp["file_card_reply"]["block"].splitlines()
            self.assertEqual((opening, version, closing), ("```text", "GB_FILES_V1", "```"))
            entries = json.loads(payload)["files"]
            card_paths = [
                Path(fc.path_for(entry["fileRef"], "/app/1234567890abcdef")).resolve()
                for entry in entries
            ]
            self.assertEqual(card_paths, [(project / "demo.py").resolve()])

            # 5. resolve_power_pack collects all 24 unique file targets (8 read_items + 8 read_symbols + 8 outline_files)
            for idx in range(24):
                (project / f"f{idx}.py").write_text(f"x_{idx} = {idx}\n", encoding="utf-8")
            scope = mcp.permissions.resolver.resolve(cid, "project_inspect", {
                "read_items": [{"path": f"f{i}.py"} for i in range(8)],
                "read_symbols": [{"path": f"f{i}.py", "symbol": f"x_{i}"} for i in range(8, 16)],
                "outline_files": [f"f{i}.py" for i in range(16, 24)],
                "list_dirs": ["."],
            })
            self.assertEqual(len(scope.targets), 24)
            self.assertTrue(all(not Path(t).is_dir() for t in scope.targets))

    def test_windows_screenshot_instructions_are_win32_only(self):
        win_text = server_instructions("win32")
        self.assertIn("list_windows", win_text)
        self.assertIn("window_screenshot", win_text)
        self.assertIn("pass its screenshot_path directly to read_image", win_text)
        for non_win in ("linux", "darwin"):
            other_text = server_instructions(non_win)
            self.assertNotIn("list_windows", other_text)
            self.assertNotIn("window_screenshot", other_text)
            self.assertIn("file_access_scope", other_text)

    def test_skill_template_exists_and_uses_safe_phrasing(self):
        repo_root = Path(__file__).resolve().parents[2]
        skill = repo_root / "skills" / "gemini-bridge-local-code" / "SKILL.md"
        self.assertTrue(skill.is_file(), "Skill template missing")
        text = skill.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        self.assertIn("name: gemini-bridge-local-code", text)
        self.assertIn("本地代码", text)
        self.assertIn("file_access_scope", text)
        self.assertNotIn("控制我电脑", text)
        self.assertNotIn("控制电脑", text)

    def test_collab_instructions_toggle_and_compact_session_id_desc(self):
        with_collab = server_instructions("win32", include_collab=True)
        without_collab = server_instructions("win32", include_collab=False)
        self.assertIn("LocalPilot 协作约定", with_collab)
        self.assertNotIn("LocalPilot 协作约定", without_collab)
        self.assertGreater(len(with_collab), len(without_collab))

        mcp = ProtectedMCP("demo")

        @mcp.tool()
        def ping() -> dict:
            """Ping tool."""
            return {"ok": True}

        tools = asyncio.run(mcp.list_tools())
        self.assertEqual(len(tools), 1)
        sid_desc = tools[0].inputSchema["properties"]["session_id"]["description"]
        self.assertEqual(sid_desc, "有会话编号时原样传入。")

    def test_hoisted_output_schema_preserves_positive_and_negative_contracts(self):
        import jsonschema
        from pydantic import BaseModel, ConfigDict

        class StrictResult(BaseModel):
            model_config = ConfigDict(extra="forbid")
            ok: bool

        mcp = ProtectedMCP("demo")

        @mcp.tool()
        def strict_op() -> StrictResult:
            """Strict tool."""
            return StrictResult(ok=True)

        tools = asyncio.run(mcp.list_tools())
        schema = tools[0].outputSchema
        self.assertIsNotNone(schema)
        self.assertIn("_owner_messages", schema["properties"])
        # Positive cases: normal + _owner_messages, interrupted, pending receipt
        jsonschema.validate({"ok": True, "_owner_messages": [{"from": "owner", "text": "hi"}]}, schema)
        jsonschema.validate({"interrupted_by_owner": True, "_owner_messages": [{"from": "owner"}]}, schema)
        jsonschema.validate({"id": "req1", "status": "pending", "next": "check"}, schema)
        # Negative cases: bad _owner_messages type, bad from type, missing _owner_messages on interrupted, unknown extra key
        for bad in (
            {"ok": True, "_owner_messages": "not-a-list"},
            {"interrupted_by_owner": True, "_owner_messages": [{"from": 123}]},
            {"interrupted_by_owner": True},
            {"ok": True, "unexpected": 1},
        ):
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(bad, schema)

        @mcp.tool()
        def wide_op() -> dict[str, object]:
            """Wide dict tool."""
            return {"any": 1}

        wide_tool = next(t for t in asyncio.run(mcp.list_tools()) if t.name == "wide_op")
        wide_schema = wide_tool.outputSchema
        self.assertIsNotNone(wide_schema)
        self.assertNotIn("anyOf", wide_schema)
        self.assertIn("_owner_messages", wide_schema["properties"])
        jsonschema.validate({"any": 1, "_owner_messages": [{"from": "owner"}]}, wide_schema)
        jsonschema.validate({"interrupted_by_owner": True, "_owner_messages": [{"from": "owner"}]}, wide_schema)
        jsonschema.validate({"id": "req1", "status": "pending", "next": "check"}, wide_schema)
        for bad in (
            "not-an-object",
            {"any": 1, "_owner_messages": "not-a-list"},
            {"any": 1, "_owner_messages": [{"from": 123}]},
        ):
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(bad, wide_schema)

        # Disabled builtin_multi_engine omits agent_job_status preview_version guidance too
        no_collab = server_instructions("win32", include_collab=False)
        self.assertNotIn("agent_job_status", no_collab)
        self.assertNotIn("preview_version", no_collab)


if __name__ == "__main__":
    unittest.main()
