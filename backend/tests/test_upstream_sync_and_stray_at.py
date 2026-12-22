"""Unit tests for upstream watermark sync checker and Gemini Web stray-'@' cleanup."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
SCRIPTS_ROOT = REPO_ROOT / "scripts"
for p in (BACKEND_ROOT, SCRIPTS_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import check_upstream_sync  # noqa: E402
from gemini_bridge.gembridge_ext.gemini_web import driver  # noqa: E402
from gemini_bridge.gembridge_ext.gemini_web.cdp_client import CdpError  # noqa: E402


class _FakeCdp:
    def __init__(self, eval_fn):
        self._eval_fn = eval_fn
        self.sent: list[tuple[str, dict]] = []

    async def eval(self, expr: str, **_kw):
        return self._eval_fn(expr)

    async def send(self, method: str, params=None, **_kw):
        self.sent.append((method, params or {}))
        return {}


class TestStrayAtCleanupAndDiagnostics(unittest.IsolatedAsyncioTestCase):
    async def test_activate_connector_strips_stray_at_after_pill(self) -> None:
        pill_states = iter([
            {"hasPill": False, "bodyText": ""},   # initial pre-check
            {"hasPill": True, "bodyText": "@"},   # right after clicking menu option
            {"hasPill": True, "bodyText": ""},    # after Backspace cleanup
        ])

        def _eval(expr: str):
            if "hasPill" in expr:
                return next(pill_states)
            if 'first(\'[role="menu"]\')' in expr:
                return False
            if "role=\"menuitem\"" in expr and "visible(e)" in expr and "map(" in expr:
                return []
            if "find_connector" in expr or "x:" in expr or "getBoundingClientRect" in expr:
                return {"x": 100.0, "y": 200.0}
            return True

        cdp = _FakeCdp(_eval)
        res = driver.GeminiWebResult(ok=False, text="")
        with (
            patch.object(driver, "_clear_editor", AsyncMock(return_value=True)),
            patch.object(driver, "_click", AsyncMock()),
            patch.object(driver, "_focus_after_pill", AsyncMock(return_value=True)) as mock_focus,
            patch.object(driver, "_press_key", AsyncMock()) as mock_press,
        ):
            await driver._activate_connector(cdp, "Gemini Bridge", res)

        self.assertTrue(res.connector_activated)
        mock_focus.assert_awaited_once()
        mock_press.assert_awaited_once()
        self.assertEqual(mock_press.await_args.args[1], "Backspace")

    async def test_strip_stray_at_aborts_if_focus_fails(self) -> None:
        cdp = _FakeCdp(lambda _expr: {"hasPill": True, "bodyText": "@"})
        with (
            patch.object(driver, "_focus_after_pill", AsyncMock(return_value=False)),
            patch.object(driver, "_press_key", AsyncMock()) as mock_press,
        ):
            mounted, residual = await driver._strip_stray_at_after_pill(cdp, "Gemini Bridge")
        self.assertFalse(mounted)
        self.assertEqual(residual, "@")
        mock_press.assert_not_awaited()

    async def test_insert_prompt_text_error_includes_diagnostics(self) -> None:
        long_prompt = "第一行测试内容\n" + ("第二行测试内容用于触发分块写入\n" * 30)

        def _eval(expr: str):
            if "hasPill" in expr:
                return {"hasPill": True, "bodyText": "@ " + long_prompt}
            return True

        cdp = _FakeCdp(_eval)
        res = driver.GeminiWebResult(ok=False, text="")
        with (
            patch.object(driver, "_focus_after_pill", AsyncMock(return_value=True)),
            patch.object(driver, "_human_sleep", AsyncMock()),
            patch.object(driver.asyncio, "sleep", AsyncMock()),
        ):
            with self.assertRaises(CdpError) as ctx:
                await driver._insert_prompt_text(cdp, long_prompt, res, connector_name="Gemini Bridge")

        msg = str(ctx.exception)
        self.assertIn("hasPill=True", msg)
        self.assertIn("actualLen=", msg)
        self.assertIn("expectedLen=", msg)
        self.assertIn("head='@ ", msg)


class TestUpstreamSyncChecker(unittest.TestCase):
    def test_manifest_file_valid_schema(self) -> None:
        data = check_upstream_sync.load_manifest(REPO_ROOT / "docs" / "upstream_manifest.json")
        self.assertEqual(data.get("schema_version"), 1)
        repos = data.get("repos") or []
        names = {r["name"] for r in repos}
        self.assertIn("Gemini-Bridge-git", names)
        self.assertIn("GemBridge-git", names)
        self.assertIn("win-mcp-guard", names)
        for r in repos:
            self.assertTrue(r.get("synced_commit"), f"Missing synced_commit for {r}")
            self.assertTrue(r.get("local_path"), f"Missing local_path for {r}")

    def test_checker_uses_synced_commit_not_local_head_and_filters_decisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote_bare = root / "remote.git"
            local_clone = root / "clone"

            def _git(cwd: Path, *args: str) -> str:
                p = subprocess.run(
                    ["git", "-C", str(cwd), *args],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                return p.stdout.strip()

            subprocess.run(["git", "init", "--bare", "-b", "main", str(remote_bare)], check=True, capture_output=True)
            subprocess.run(["git", "clone", str(remote_bare), str(local_clone)], check=True, capture_output=True)
            _git(local_clone, "config", "user.email", "test@example.com")
            _git(local_clone, "config", "user.name", "Test")

            (local_clone / "a.txt").write_text("v1\n", encoding="utf-8")
            _git(local_clone, "add", "a.txt")
            _git(local_clone, "commit", "-m", "base v1")
            base_sha = _git(local_clone, "rev-parse", "--short", "HEAD")

            (local_clone / "a.txt").write_text("v2\n", encoding="utf-8")
            _git(local_clone, "add", "a.txt")
            _git(local_clone, "commit", "-m", "adopted feature")
            adopted_sha = _git(local_clone, "rev-parse", "--short", "HEAD")

            (local_clone / "a.txt").write_text("v3\n", encoding="utf-8")
            _git(local_clone, "add", "a.txt")
            _git(local_clone, "commit", "-m", "rejected feature")
            rejected_sha = _git(local_clone, "rev-parse", "--short", "HEAD")

            (local_clone / "a.txt").write_text("v4\n", encoding="utf-8")
            _git(local_clone, "add", "a.txt")
            _git(local_clone, "commit", "-m", "unaudited feature")
            unaudited_sha = _git(local_clone, "rev-parse", "--short", "HEAD")

            # Local clone HEAD is already pushed and equal to origin/main!
            _git(local_clone, "push", "-u", "origin", "main")

            manifest = root / "manifest.json"
            manifest.write_text(
                json.dumps({
                    "schema_version": 1,
                    "repos": [{
                        "name": "demo-upstream",
                        "role": "core_upstream",
                        "local_path": str(local_clone),
                        "default_branch": "main",
                        "synced_version": "v1",
                        "synced_commit": base_sha,
                        "adopted": [{"commit": adopted_sha, "note": "done"}],
                        "rejected": [{"commit": rejected_sha, "note": "skip"}],
                    }],
                }),
                encoding="utf-8",
            )

            results = check_upstream_sync.run_check(manifest, fetch=False)
            self.assertEqual(len(results), 1)
            r = results[0]
            self.assertEqual(r["status"], "ok")
            self.assertEqual(r["total_new"], 3)
            self.assertEqual(r["known_adopted"], 1)
            self.assertEqual(r["known_rejected"], 1)
            self.assertEqual(r["unaudited_count"], 1)
            self.assertEqual(r["unaudited_commits"][0]["sha"], unaudited_sha[:7])

            # Diverged history (force-push / rebase) must be surfaced as status="diverged_history"
            _git(local_clone, "checkout", "--orphan", "rewritten")
            (local_clone / "b.txt").write_text("rebased\n", encoding="utf-8")
            _git(local_clone, "add", "b.txt")
            _git(local_clone, "commit", "-m", "orphan root")
            _git(local_clone, "push", "--force", "origin", "rewritten:main")
            _git(local_clone, "fetch", "origin", "main")
            div_res = check_upstream_sync.run_check(manifest, fetch=False)
            self.assertEqual(div_res[0]["status"], "diverged_history")
            rc = check_upstream_sync.main(["--manifest", str(manifest), "--no-fetch", "--json"])
            self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
