"""Tests for Phase 1-2 outbound secret redactor and exact local secret pool."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gemini_bridge.command_runtime import Job  # noqa: E402
from gemini_bridge.gembridge_ext import redactor, workspace_memory  # noqa: E402
from gemini_bridge.gembridge_ext.raw_log import RawLog  # noqa: E402


class TestRedactor(unittest.TestCase):
    def test_dynamic_local_secret_pool_longest_first_and_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            prefs = state / "desktop_prefs.json"
            prefs.write_text(
                json.dumps({
                    "tunnelToken": "superSecretTunnelValue_987654321",
                    "nested": {"apiKey": "superSecretTunnelValue"},
                }),
                encoding="utf-8",
            )
            secret_url = state / "secret_url.json"
            secret_url.write_text(json.dumps({"token": "url_secret_tok_abcdef123456"}), encoding="utf-8")

            text = (
                "leak1=superSecretTunnelValue_987654321 "
                "leak2=superSecretTunnelValue "
                "url=url_secret_tok_abcdef123456"
            )
            scrubbed = redactor.redact_text(text, state_dir=state)
            self.assertNotIn("superSecretTunnelValue", scrubbed)
            self.assertNotIn("987654321", scrubbed)
            self.assertNotIn("url_secret_tok_abcdef123456", scrubbed)
            self.assertEqual(scrubbed, "leak1=[REDACTED] leak2=[REDACTED] url=[REDACTED]")

            # Rotate token and refresh pool
            secret_url.write_text(json.dumps({"token": "rotated_tok_zyxwvu987654"}), encoding="utf-8")
            redactor.refresh_secret_pool(state)
            scrubbed2 = redactor.redact_text("new=rotated_tok_zyxwvu987654", state_dir=state)
            self.assertEqual(scrubbed2, "new=[REDACTED]")

    def test_redact_json_and_builtin_patterns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            jwt = ".".join((
                "eyJhbGciOiJIUzI1NiJ9",
                "eyJzdWIiOiIxMjM0NTY3ODkwIn0",
                "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
            ))
            aws = "ASIA" + "IOSFODNN7" + "EXAMPLE"
            payload = {
                "msg": f"jwt={jwt}",
                "nested": [f"aws={aws}", 42, True],
                "safe": "hello world",
            }
            out = redactor.redact_json(payload, state_dir=state)
            self.assertNotIn(jwt, out["msg"])
            self.assertNotIn(aws, out["nested"][0])
            self.assertEqual(out["nested"][1], 42)
            self.assertEqual(out["nested"][2], True)
            self.assertEqual(out["safe"], "hello world")
            # Original payload not mutated
            self.assertIn(jwt, payload["msg"])

    def test_raw_log_redacts_before_writing_to_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "desktop_prefs.json").write_text(
                json.dumps({"tunnelToken": "my_private_cf_tunnel_token_99999"}),
                encoding="utf-8",
            )
            log_dir = state / "cmd_logs"
            raw_log = RawLog(log_dir)
            blob = ("output line\n" * 400) + "secret=my_private_cf_tunnel_token_99999\n"
            raw_log.write(blob.encode("utf-8"))
            published = raw_log.finish(threshold=100)
            self.assertIsNotNone(published)
            disk_text = Path(published).read_text(encoding="utf-8")
            self.assertNotIn("my_private_cf_tunnel_token_99999", disk_text)
            self.assertIn("[REDACTED]", disk_text)

    def test_raw_log_redacts_cross_chunk_bearer_without_newlines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            raw_log = RawLog(state / "cmd_logs")
            # Token has >=8 chars before 65536 boundary AND tail after 65536 boundary (Gemini P1 reproducer)
            token = "abcdefgh1234567890xyzRestOfSecret"
            prefix = ("x" * (65536 - 19)) + " "
            blob = prefix + f"Bearer {token} " + ("y" * 6000)
            raw_log.write(blob.encode("utf-8"))
            published = raw_log.finish(threshold=100)
            self.assertIsNotNone(published)
            disk_text = Path(published).read_text(encoding="utf-8")
            self.assertNotIn("abcdefgh1234", disk_text)
            self.assertNotIn("567890xyzRestOfSecret", disk_text)
            self.assertIn("Bearer [REDACTED]", disk_text)

    def test_raw_log_redacts_oversized_5001_char_secret_across_chunk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            huge_key = "Q" * 5001
            (state / "config.json").write_text(json.dumps({"apiKey": huge_key}), encoding="utf-8")
            raw_log = RawLog(state / "cmd_logs")
            prefix = ("x" * (65536 - 2500)) + " "
            blob = prefix + huge_key + " " + ("y" * 6000)
            raw_log.write(blob.encode("utf-8"))
            published = raw_log.finish(threshold=100)
            self.assertIsNotNone(published)
            disk_text = Path(published).read_text(encoding="utf-8")
            self.assertNotIn(huge_key, disk_text)
            self.assertIn("[REDACTED]", disk_text)

    def test_raw_log_redacts_secrets_straddling_limit_with_spaces_or_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            spaced_secret = ("A" * 100) + " " + ("B" * 100)
            (state / "config.json").write_text(json.dumps({"apiKey": spaced_secret}), encoding="utf-8")
            # 1) Spaced secret straddling limit (65536 - 4096 = 61440)
            raw1 = RawLog(state / "cmd_logs")
            blob1 = ("x" * (61440 - 101)) + spaced_secret + ("y" * 8000)
            raw1.write(blob1.encode("utf-8"))
            p1 = raw1.finish(threshold=100)
            self.assertIsNotNone(p1)
            t1 = Path(p1).read_text(encoding="utf-8")
            self.assertNotIn("A" * 100, t1)
            self.assertNotIn("B" * 100, t1)
            self.assertIn("[REDACTED]", t1)

            # 2) Compressed JSON "api_key":"<token>" and Bearer straddling limit (61440)
            raw2 = RawLog(state / "cmd_logs")
            tok = "SecretJsonTok_9988776655"
            blob2 = ("z" * (61440 - 15)) + f'"api_key":"{tok}"' + ("w" * 8000)
            raw2.write(blob2.encode("utf-8"))
            p2 = raw2.finish(threshold=100)
            self.assertIsNotNone(p2)
            t2 = Path(p2).read_text(encoding="utf-8")
            self.assertNotIn(tok, t2)
            self.assertIn("[REDACTED]", t2)

    def test_command_job_result_redacts_stdout_and_stderr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "secret_url.json").write_text(
                json.dumps({"token": "cmd_secret_token_xyz123456"}),
                encoding="utf-8",
            )
            job = Job.__new__(Job)
            job.id = "job-1"
            job.project = "demo"
            job.cwd = state
            job.command = "echo test"
            job.proc = SimpleNamespace(returncode=0)
            job.started = 0.0
            job.finished = 0.1
            job.done = threading.Event()
            job.done.set()
            job.stop_reason = None
            job.stdout = bytearray(b"ok token=cmd_secret_token_xyz123456\n")
            job.stderr = bytearray(b"err Bearer tok_super_secret_1234567890\n")
            job.log = RawLog(state / "cmd_logs")
            res = job.result(compact=False)
            self.assertNotIn("cmd_secret_token_xyz123456", res.stdout_tail)
            self.assertNotIn("tok_super_secret_1234567890", res.stderr_tail)
            self.assertIn("[REDACTED]", res.stdout_tail)
            self.assertIn("[REDACTED]", res.stderr_tail)

    def test_workspace_memory_rejects_jwt_and_aws_secrets(self) -> None:
        jwt = ".".join((
            "eyJhbGciOiJIUzI1NiJ9",
            "eyJzdWIiOiIxMjM0NTY3ODkwIn0",
            "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
        ))
        aws = "ASIA" + "IOSFODNN7" + "EXAMPLE"
        self.assertTrue(workspace_memory._contains_secret(f"token: {jwt}"))
        self.assertTrue(workspace_memory._contains_secret(f"key={aws}"))
        self.assertFalse(workspace_memory._contains_secret("normal progress note without credentials"))
        # Placeholder / doc words must not false-positive block workspace_memory
        self.assertFalse(workspace_memory._contains_secret("tunnelToken=desktop_prefs api_key=placeholder Bearer your_token api_key=REDACTED"))

    def test_redact_json_preserves_dict_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "secret_url.json").write_text(json.dumps({"token": "secretKeyName123"}), encoding="utf-8")
            out = redactor.redact_json({"secretKeyName123": "val=secretKeyName123"}, state_dir=state)
            self.assertIn("secretKeyName123", out)
            self.assertEqual(out["secretKeyName123"], "val=[REDACTED]")


if __name__ == "__main__":
    unittest.main()
