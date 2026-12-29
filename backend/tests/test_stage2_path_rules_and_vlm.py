"""Stage 2 unit tests: shared path_rules baseline and unified VLM HTTP client."""
from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from gemini_bridge.gembridge_ext import (
    ai_reviewer,
    flash_tool_client,
    hud_support,
    path_rules,
    project_scout_tools,
    visual_inspector,
)
from gemini_bridge.gembridge_ext.multi_engine import prompt_hygiene


class _FakeHttpResp:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self, _n: int = -1) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeHttpResp:
        return self

    def __exit__(self, *args) -> bool:
        return False


class Stage2PathRulesTests(unittest.TestCase):
    def test_ignored_dirs_and_reexports(self) -> None:
        self.assertIs(hud_support.IGNORED_DIRS, path_rules.IGNORED_DIRS)
        self.assertTrue({"node_modules", ".git", ".mypy_cache", "coverage", "eggs"}.issubset(path_rules.IGNORED_DIRS))
        self.assertTrue({"vendor", "third_party", "pods", "reference_projects"}.issubset(path_rules.REPO_MAP_EXTRA_SKIP_DIRS))
        self.assertTrue(path_rules.IGNORED_DIRS.issubset(prompt_hygiene._REPO_MAP_SKIP_DIRS))
        self.assertTrue(path_rules.REPO_MAP_EXTRA_SKIP_DIRS.issubset(prompt_hygiene._REPO_MAP_SKIP_DIRS))

    def test_sensitive_credential_name_and_ai_reviewer_regex(self) -> None:
        for name in (
            ".env",
            ".env.production",
            "credentials.json",
            "secret.yaml",
            "SECRETS.TOML",
            ".npmrc",
            ".pypirc",
            "cert.pem",
            "private.key",
            "id_rsa",
            "id_dsa.pub",
            "id_ecdsa",
            "id_ed25519",
        ):
            self.assertTrue(path_rules.is_sensitive_credential_name(name), name)

        for benign in ("app.py", "settings.yaml", "README.md", "key_helper.py"):
            self.assertFalse(path_rules.is_sensitive_credential_name(benign), benign)

        for path in (
            "certs/server.pem",
            "keys/private.key",
            "id_dsa",
            "id_ecdsa.pub",
            r"C:\Windows\System32\drivers\etc\hosts",
            "/etc/passwd",
            ".git/hooks/pre-commit",
            ".git/config",
        ):
            self.assertIsNotNone(ai_reviewer._SENSITIVE_PATH_RE.search(path), path)

    def test_project_scout_tools_blocks_credentials_and_ignored_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            state = Path(tmp) / "state"
            root.mkdir()
            state.mkdir()
            (root / "secret.yaml").write_text("token: abc\n", encoding="utf-8")
            (root / ".npmrc").write_text("//registry.npmjs.org/:_authToken=xyz\n", encoding="utf-8")
            (root / "secrets.toml").write_text("key = 'val'\n", encoding="utf-8")
            (root / "app.py").write_text("print('ok')\n", encoding="utf-8")
            ignored = root / ".mypy_cache"
            ignored.mkdir()
            (ignored / "cached.py").write_text("x = 1\n", encoding="utf-8")

            evidence: list[dict] = []
            execute = project_scout_tools.build_scout_tool_executor(root, state, "p1", evidence)

            for sensitive in ("secret.yaml", ".npmrc", "secrets.toml"):
                res = execute("read_lines", {"path": sensitive})
                self.assertEqual(res, project_scout_tools._OUTSIDE, sensitive)

            listed = execute("list_files", {"subdir": "."})
            self.assertIn("app.py", listed)
            self.assertNotIn("secret.yaml", listed)
            self.assertNotIn(".npmrc", listed)
            self.assertNotIn("cached.py", listed)


class Stage2UnifiedVlmClientTests(unittest.TestCase):
    def test_post_llm_completion_429_retry_and_multimodal_no_base64_redaction(self) -> None:
        cfg = {
            "provider": "openai",
            "baseUrl": "https://api.example.com/v1",
            "model": "gpt-4o-mini",
            "apiKey": "sk-config-secret-1234567890abcdef",
        }
        sample_val = "sk-proj-1234567890abcdef1234567890"
        fake_b64_url = f"data:image/jpeg;base64,AAAA{sample_val}BBBB"
        seen_bodies: list[dict] = []

        def fake_urlopen(req, **_kwargs):
            body = json.loads(req.data.decode("utf-8"))
            seen_bodies.append(body)
            if len(seen_bodies) == 1:
                raise urllib.error.HTTPError(
                    req.full_url,
                    429,
                    "Too Many Requests",
                    {"Retry-After": "1"},
                    io.BytesIO(b'{"error":"rate limited"}'),
                )
            return _FakeHttpResp({
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            })

        with (
            patch("urllib.request.urlopen", side_effect=fake_urlopen),
            patch.object(flash_tool_client.time, "sleep") as sleep_mock,
        ):
            ans = flash_tool_client.post_llm_completion(
                cfg,
                "system",
                user_content=[
                    {"type": "text", "text": f"check {sample_val}"},
                    {"type": "image_url", "image_url": {"url": fake_b64_url}},
                ],
                max_tokens=128,
            )

        self.assertEqual(ans, "ok")
        self.assertEqual(len(seen_bodies), 2)
        sleep_mock.assert_called_once_with(1.0)
        user_msg = seen_bodies[0]["messages"][1]["content"]
        self.assertNotIn(sample_val, user_msg[0]["text"])
        self.assertEqual(user_msg[1]["image_url"]["url"], fake_b64_url)
        self.assertEqual(
            flash_tool_client.get_last_llm_usage(),
            {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        )

    def test_visual_inspector_http_error_redaction_and_normalized_usage(self) -> None:
        cfg = {
            "baseUrl": "https://api.example.com/v1",
            "model": "qwen-vl",
            "apiKey": "sk-test-token-1234567890abcdef",
        }
        leaked_val = "sk-live-secret9876543210abcdef1234"
        closed_flag = {"closed": False}

        class _TrackingHttpError(urllib.error.HTTPError):
            def close(self) -> None:
                closed_flag["closed"] = True
                super().close()

        def fail_urlopen(req, **_kwargs):
            raise _TrackingHttpError(
                req.full_url,
                500,
                "Internal Server Error",
                {},
                io.BytesIO(json.dumps({"error": {"message": f"upstream failed with {leaked_val}"}}).encode("utf-8")),
            )

        with patch("urllib.request.urlopen", side_effect=fail_urlopen):
            with self.assertRaises(RuntimeError) as ctx:
                visual_inspector._call_flash_vlm(cfg, jpeg_bytes=b"\xff\xd8\xff\xe0", question="read")
        self.assertIn("HTTP 500", str(ctx.exception))
        self.assertNotIn(leaked_val, str(ctx.exception))
        self.assertTrue(closed_flag["closed"])

        def ok_urlopen(_req, **_kwargs):
            return _FakeHttpResp({
                "choices": [{"message": {"content": "label: 42mm"}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 7, "bad_field": "ignored"},
            })

        with patch("urllib.request.urlopen", side_effect=ok_urlopen):
            text, usage, latency_ms = visual_inspector._call_flash_vlm(
                cfg, jpeg_bytes=b"\xff\xd8\xff\xe0", question="read", max_tokens=None
            )
        self.assertEqual(text, "label: 42mm")
        self.assertEqual(usage, {"prompt_tokens": 20, "completion_tokens": 7, "total_tokens": 27})
        self.assertGreaterEqual(latency_ms, 0)


class CloneSubstepsAndVerifyTimeoutTests(unittest.TestCase):
    def test_ops_groups_attributes_writable_clone_mutations_only(self) -> None:
        from gemini_bridge.gembridge_ext import ops_groups

        ro_rec = {"jobId": "j_ro", "engine": "gemini_web", "readonly": True, "projectId": "p1",
                  "status": "running", "startedTs": 100.0}
        rw_rec = {"jobId": "j_rw", "engine": "gemini_web", "readonly": False, "projectId": "p1",
                  "status": "running", "startedTs": 100.0}
        self.assertIsNone(ops_groups._pick_active_gw_rec([ro_rec], 105.0, "p1", require_writable=True))
        self.assertIs(ops_groups._pick_active_gw_rec([ro_rec, rw_rec], 105.0, "p1", require_writable=True), rw_rec)

    def test_run_verify_cmd_timeout_preserves_partial_output(self) -> None:
        import asyncio
        import sys
        from gemini_bridge.gembridge_ext.multi_engine import job_runner

        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "hang.py"
            script.write_text("import time\nprint('BEFORE_HANG', flush=True)\ntime.sleep(10)\n", encoding="utf-8")
            cmd = f'"{sys.executable}" -u "{script}"'
            code, out = asyncio.run(job_runner.run_verify_cmd(Path(tmp), cmd, timeout_sec=1.5))
        self.assertEqual(code, 124)
        self.assertIn("BEFORE_HANG", out)
        self.assertIn("partial output", out)


if __name__ == "__main__":
    unittest.main()
