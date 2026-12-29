"""Profile migration, verification, discovery and Scout availability."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from gemini_bridge.gembridge_ext import ai_model_profiles as profiles
from gemini_bridge.gembridge_ext import ai_reviewer as review
from gemini_bridge.gembridge_ext import builtin_plugins, project_scout
from gemini_bridge.gembridge_ext.multi_engine import pilot_policy


class TestModelProfiles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.legacy = dict(review.DEFAULT_CONFIG, apiKey="secret-key-alpha", model="alpha",
                           verifiedAt="then", verifiedLatencyMs=7)
        self.legacy["verifiedFingerprint"] = review.compute_config_fingerprint(self.legacy)
        (self.state / review.CONFIG_FILENAME).write_text(json.dumps(self.legacy), encoding="utf-8")

    def save(self, **payload):
        return review.save_review_config(self.state, payload)

    def test_migration_and_global_updates(self):
        cfg = review.load_review_config(self.state)
        self.assertEqual(cfg["activeProfileId"], "default")
        self.assertEqual(cfg["profiles"][0]["name"], "alpha")
        self.assertEqual((cfg["scoutReadMode"], cfg["scoutAuditMode"]), ("smart", "smart"))
        self.assertEqual(cfg["profiles"][0]["verifiedFingerprint"], self.legacy["verifiedFingerprint"])
        cfg["profiles"][0]["apiKey"] = "mutated"
        self.assertEqual(review.load_review_config(self.state)["profiles"][0]["apiKey"], self.legacy["apiKey"])
        for field, value in (("enabled", False), ("timeoutSeconds", 20), ("delegatePrecheck", False),
                             ("scoutReadMode", "all"), ("scoutAuditMode", "off")):
            public = self.save(**{field: value})
            self.assertEqual(public[field], value)
            self.assertTrue(public["verified"])
            self.assertNotIn(self.legacy["apiKey"], json.dumps(public))
            self.assertNotIn("verifiedFingerprint", json.dumps(public))
            self.assertTrue(public["profiles"][0]["hasApiKey"])
            self.assertTrue(public["profiles"][0]["configured"])
            self.assertEqual(public["scoutPrompts"]["read"], pilot_policy.SCOUT_READ_HINTS)
            self.assertEqual(public["scoutPrompts"]["audit"], pilot_policy.SCOUT_AUDIT_HINTS)

    def test_profile_lifecycle(self):
        self.save(profile=dict(id="b", model="beta", apiKey="beta-key"))
        self.assertFalse(self.save(activeProfileId="b")["verified"])
        self.assertTrue(self.save(activeProfileId="default")["verified"])
        with patch.object(review, "_call_llm", return_value='{"ok":true}') as call:
            result = review.test_review_connection(self.state, {"profileId": "b", "apiKey": ""})
        self.assertTrue(result["verified"])
        self.assertEqual(call.call_args.args[0]["apiKey"], "beta-key")
        cfg = review.load_review_config(self.state)
        for key in ("verifiedFingerprint", "verifiedAt", "verifiedLatencyMs"):
            self.assertEqual(cfg[key], cfg["profiles"][1][key])
        renamed = self.save(profile=dict(id="b", name="New", apiKey=""))
        self.assertTrue(renamed["profiles"][1]["verified"])
        self.assertEqual(renamed["profiles"][1]["name"], "New")
        self.assertFalse(self.save(profile=dict(id="b", clearApiKey=True))["hasApiKey"])
        restored = self.save(deleteProfileId="b")
        self.assertEqual(restored["activeProfileId"], "default")
        self.assertTrue(restored["verified"])
        self.assertEqual(len(self.save(deleteProfileId="default")["profiles"]), 1)

    @staticmethod
    def response(data):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(data).encode("utf-8")
        return response

    @patch("urllib.request.urlopen")
    def test_models(self, open_url):
        open_url.return_value = self.response({"data": [{"id": "z"}, {"id": "a"}, {"id": "a"}]})
        self.assertEqual(profiles.fetch_provider_models(self.state), dict(ok=True, models=["a", "z"], count=2))
        req = open_url.call_args.args[0]
        self.assertEqual(req.full_url, self.legacy["baseUrl"] + "/models")
        self.assertEqual(req.get_header("Authorization"), "Bearer secret-key-alpha")
        self.assertEqual(open_url.call_args.kwargs["timeout"], 15)
        self.save(profile=dict(id="g", provider="gemini", apiKey="a&b"))
        open_url.return_value = self.response({"models": [{"name": "models/test"}]})
        result = profiles.fetch_provider_models(self.state, override={"profileId": "g", "apiKey": ""})
        self.assertEqual(result["models"], ["test"])
        self.assertTrue(open_url.call_args.args[0].full_url.endswith("/models?key=a%26b"))
        self.assertEqual(review.load_review_config(self.state)["activeProfileId"], "default")

    @patch("urllib.request.urlopen")
    def test_ollama_and_errors(self, open_url):
        override = dict(provider="ollama", baseUrl="http://localhost:11434/v1", clearApiKey=True)
        open_url.side_effect = [self.response({"models": [{"name": "local"}]}), OSError(),
                                self.response({"data": [{"id": "fallback"}]}), TimeoutError("secret-key-alpha")]
        for model in ("local", "fallback"):
            self.assertEqual(profiles.fetch_provider_models(self.state, override=override)["models"], [model])
        self.assertEqual(open_url.call_args_list[0].args[0].full_url, "http://localhost:11434/api/tags")
        self.assertEqual(open_url.call_args.args[0].full_url, "http://localhost:11434/v1/models")
        error = profiles.fetch_provider_models(self.state)
        self.assertFalse(error["ok"])
        self.assertNotIn("secret-key-alpha", error["error"])
        for url in ("file:///etc", "http://", "https://example.org:bad"):
            self.assertFalse(profiles.fetch_provider_models(self.state, override={"baseUrl": url})["ok"])
        self.assertEqual(open_url.call_count, 4)

    def test_visibility_and_pending_job(self):
        def hidden():
            return "project_scout" in builtin_plugins.get_hidden_legacy_tools(
                self.state, available_tool_names={"project_scout"},
            )

        self.assertFalse(hidden())
        self.save(enabled=False)
        self.assertTrue(hidden())
        self.save(enabled=True, scoutReadMode="off")
        self.assertFalse(hidden())
        self.save(scoutAuditMode="off")
        self.assertTrue(hidden())
        result = project_scout.project_scout_impl(self.state, self.state, "p", question="q")
        self.assertEqual(result, dict(ok=False, error="project_scout_disabled"))
        job = dict(project_id="p", done=threading.Event(), result={"ok": True, "results": ["done"]})
        with patch.dict(project_scout._SCOUT_JOBS, {"abc": job}):
            result = project_scout.project_scout_impl(self.state, self.state, "p", scout_id="abc", wait_sec=0)
        self.assertEqual(result, job["result"])
        self.save(scoutReadMode="all")
        self.assertFalse(hidden())
