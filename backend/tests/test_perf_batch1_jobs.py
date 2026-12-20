from __future__ import annotations

import asyncio
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gemini_bridge.control_store import Store  # noqa: E402
from gemini_bridge.gembridge_ext import hub_bridge  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine import job_runner, manager as manager_mod  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine.config import save_multi_engine_config  # noqa: E402
from gemini_bridge.gembridge_ext.multi_engine.manager import MultiEngineManager  # noqa: E402


def _make_fake_job(
    job_id: str,
    *,
    project_id: str = "proj_a",
    status: str = "running",
    digest: str = "",
    live_text: str = "",
) -> dict:
    return {
        "jobId": job_id,
        "engine": "codex",
        "model": "gpt-5.4",
        "effort": "medium",
        "readonly": True,
        "projectId": project_id,
        "status": status,
        "badge": "Codex · medium",
        "threadId": f"thr_{job_id}",
        "progress": f"[Codex] {status}",
        "liveText": live_text,
        "promptPreview": "P" * 200,
        "createdAt": "2026-01-01T00:00:00Z",
        "createdTs": time.time(),
        "finishedAt": "" if status == "running" else "2026-01-01T00:00:01Z",
        "finishedTs": 0.0 if status == "running" else time.time(),
        "changedFiles": [],
        "checkpointId": "",
        "verifyExitCode": None,
        "fullLogPath": "",
        "tokenUsage": None,
        "quotaAfter": None,
        "error": "",
        "errorKind": "",
        "digest": digest,
        "notes": [],
    }


class TestPerfBatch1Jobs(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.state.mkdir(parents=True, exist_ok=True)
        self.repo = self.root / "repo"
        self.repo.mkdir(parents=True, exist_ok=True)
        save_multi_engine_config(
            self.state,
            {"mode": "auto", "codexEnabled": True, "agyEnabled": True, "geminiWebEnabled": True},
        )
        self.mgr = MultiEngineManager(self.state)

    def tearDown(self) -> None:
        hub_bridge._HUB_CACHE.pop(str(self.state.resolve()), None)
        manager_mod._MANAGER_CACHE.pop(str(self.state.resolve()), None)
        self._tmp.cleanup()

    def test_slow_post_run_quota_does_not_block_done_ev_and_backfills_async(self) -> None:
        async def fake_agy(**_kwargs):
            return {
                "status": "completed",
                "threadId": "agy_thr_async_quota",
                "assistantText": "All checks passed cleanly.",
                "tokenUsage": {"input_tokens": 1200, "output_tokens": 200},
            }

        async def slow_quota(_eng: str):
            await asyncio.sleep(0.5)
            return {"agy5h": 84, "agy7d": 92}

        async def _scenario():
            with (
                patch.object(job_runner, "run_agy_headless", side_effect=fake_agy),
                patch.object(self.mgr, "_capture_post_run_quota", side_effect=slow_quota),
            ):
                t0 = time.monotonic()
                res = await self.mgr.start_job(
                    project_id="demo",
                    project_root=self.repo,
                    prompt="quick check",
                    engine="agy",
                    readonly=True,
                    effort="low",
                    explicit_override=True,
                    wait_sec=5,
                )
                elapsed = time.monotonic() - t0
                job_id = res["jobId"]
                self.assertEqual(res["status"], "completed")
                self.assertLess(elapsed, 0.25, f"done_ev blocked by slow quota: {elapsed:.3f}s")
                self.assertTrue(self.mgr._done_events[job_id].is_set())
                self.assertIsNone(self.mgr._jobs[job_id]["quotaAfter"])

                # Simulate a newer turn updating the same conversation_id before quota backfill finishes
                self.mgr._save_session_entry("agy_thr_async_quota", {
                    "engine": "agy",
                    "turnCount": 99,
                    "lastDigest": "newer_turn_state",
                })

                # Wait for async backfill worker to finish
                if self.mgr._hud_summary_workers:
                    await asyncio.gather(*list(self.mgr._hud_summary_workers), return_exceptions=True)

                self.assertEqual(self.mgr._jobs[job_id]["quotaAfter"], {"agy5h": 84, "agy7d": 92})
                # Session state from newer turn must NOT be overwritten
                sess = self.mgr._get_session_entry("agy_thr_async_quota")
                self.assertEqual(sess["turnCount"], 99)
                self.assertEqual(sess["lastDigest"], "newer_turn_state")

                # control_store usage record must have quotaAfter updated without double-counting tokens
                rows = Store(self.state / "control.sqlite3").list_engine_usage(job_ids={job_id})
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["quotaAfter"], {"agy5h": 84, "agy7d": 92})
                self.assertEqual(rows[0]["tokenUsage"]["inputTokens"], 1200)
                self.assertEqual(rows[0]["tokenUsage"]["outputTokens"], 200)

        asyncio.run(_scenario())

    def test_save_session_exception_still_sets_done_ev_and_terminal_status(self) -> None:
        async def fake_agy(**_kwargs):
            return {
                "status": "completed",
                "threadId": "agy_thr_err",
                "assistantText": "Done work.",
            }

        async def fast_quota(_eng: str):
            return None

        async def _scenario():
            with (
                patch.object(job_runner, "run_agy_headless", side_effect=fake_agy),
                patch.object(self.mgr, "_save_session_entry", side_effect=RuntimeError("disk full")),
                patch.object(self.mgr, "_capture_post_run_quota", side_effect=fast_quota),
            ):
                res = await self.mgr.start_job(
                    project_id="demo",
                    project_root=self.repo,
                    prompt="trigger save error",
                    engine="agy",
                    readonly=True,
                    effort="low",
                    explicit_override=True,
                    wait_sec=5,
                )
                job_id = res["jobId"]
                self.assertTrue(self.mgr._done_events[job_id].is_set())
                self.assertNotEqual(res["status"], "running")
                self.assertNotEqual(self.mgr._jobs[job_id]["status"], "running")
                await self.mgr.close()

        asyncio.run(_scenario())

    def test_wait_for_jobs_all_any_shared_deadline_dedup_and_project_isolation(self) -> None:
        async def _scenario():
            # 1. Shared deadline: 2 running jobs with wait_sec=1 must finish in <1.5s total (not 2s)
            for jid in ("j_slow1", "j_slow2"):
                self.mgr._jobs[jid] = _make_fake_job(jid, project_id="proj_a", status="running")
                self.mgr._done_events[jid] = asyncio.Event()

            t0 = time.monotonic()
            res_timeout = await self.mgr.wait_for_jobs(
                ["j_slow1", "j_slow2"], wait_sec=1, wait_mode="all", project_id="proj_a",
            )
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.5, f"shared deadline exceeded: {elapsed:.3f}s")
            self.assertEqual([r["jobId"] for r in res_timeout], ["j_slow1", "j_slow2"])
            self.assertTrue(all(r["status"] == "running" for r in res_timeout))

            # 2. wait_mode="any": returns immediately when first pending job completes
            self.mgr._jobs["j_fast"] = _make_fake_job("j_fast", project_id="proj_a", status="running")
            ev_fast = asyncio.Event()
            self.mgr._done_events["j_fast"] = ev_fast

            async def finish_fast():
                await asyncio.sleep(0.08)
                self.mgr._jobs["j_fast"]["status"] = "completed"
                self.mgr._jobs["j_fast"]["digest"] = "FULL_DIGEST_FAST"
                ev_fast.set()

            finisher = asyncio.create_task(finish_fast())
            t1 = time.monotonic()
            res_any = await self.mgr.wait_for_jobs(
                ["j_slow1", "j_fast"], wait_sec=5, wait_mode="any", project_id="proj_a",
            )
            elapsed_any = time.monotonic() - t1
            await finisher
            self.assertLess(elapsed_any, 0.8)
            self.assertEqual([r["jobId"] for r in res_any], ["j_slow1", "j_fast"])
            self.assertEqual(res_any[0]["status"], "running")
            self.assertEqual(res_any[1]["status"], "completed")
            self.assertEqual(res_any[1]["digest"], "FULL_DIGEST_FAST")

            # 3. wait_mode="all": waits until all pending jobs complete
            self.mgr._jobs["j_a1"] = _make_fake_job("j_a1", project_id="proj_a", status="running")
            self.mgr._jobs["j_a2"] = _make_fake_job("j_a2", project_id="proj_a", status="running")
            ev_a1, ev_a2 = asyncio.Event(), asyncio.Event()
            self.mgr._done_events["j_a1"] = ev_a1
            self.mgr._done_events["j_a2"] = ev_a2

            async def finish_both():
                await asyncio.sleep(0.05)
                self.mgr._jobs["j_a1"]["status"] = "completed"
                ev_a1.set()
                await asyncio.sleep(0.08)
                self.mgr._jobs["j_a2"]["status"] = "completed"
                ev_a2.set()

            finisher_all = asyncio.create_task(finish_both())
            res_all = await self.mgr.wait_for_jobs(
                ["j_a2", "j_a1", "j_a2", "  j_a1  "], wait_sec=5, wait_mode="all", project_id="proj_a",
            )
            await finisher_all
            # Deduplicated and order preserved
            self.assertEqual([r["jobId"] for r in res_all], ["j_a2", "j_a1"])
            self.assertTrue(all(r["status"] == "completed" for r in res_all))

            # 4. Cap at 8 unique job_ids + cross-project isolation
            self.mgr._jobs["j_other"] = _make_fake_job("j_other", project_id="proj_b", status="completed", digest="SECRET_B")
            self.mgr._done_events["j_other"] = asyncio.Event()
            self.mgr._done_events["j_other"].set()

            extra_ids = [f"j_cap_{i}" for i in range(10)]
            for jid in extra_ids:
                self.mgr._jobs[jid] = _make_fake_job(jid, project_id="proj_a", status="completed")
                ev = asyncio.Event()
                ev.set()
                self.mgr._done_events[jid] = ev

            res_cap = await self.mgr.wait_for_jobs(extra_ids, wait_sec=0, project_id="proj_a")
            self.assertEqual(len(res_cap), 8)
            self.assertEqual([r["jobId"] for r in res_cap], extra_ids[:8])

            res_iso = await self.mgr.wait_for_jobs(
                ["j_a1", "j_other", "j_missing"], wait_sec=0, project_id="proj_a",
            )
            self.assertEqual(res_iso[0]["status"], "completed")
            self.assertEqual(res_iso[1], {"jobId": "j_other", "ok": False, "error": "未找到任务或无权访问: j_other"})
            self.assertEqual(res_iso[2], {"jobId": "j_missing", "ok": False, "error": "未找到任务或无权访问: j_missing"})

        asyncio.run(_scenario())

    def test_hub_mcp_tools_job_ids_scope_and_status(self) -> None:
        proj_a = self.root / "proj_a"
        proj_b = self.root / "proj_b"
        proj_a.mkdir(exist_ok=True)
        proj_b.mkdir(exist_ok=True)

        projects_cfg = {
            "projects": {
                "proj_a": {"root": str(proj_a)},
                "proj_b": {"root": str(proj_b)},
            }
        }

        class _FakeProjects:
            config = projects_cfg

            def select(self, project, _default):
                pid = project or "proj_a"
                root = Path(projects_cfg["projects"][pid]["root"])
                return pid, projects_cfg["projects"][pid], root

        tools: dict = {}
        resolvers: dict = {}

        class _FakeMcp:
            def tool(self, **_kwargs):
                def _dec(fn):
                    tools[fn.__name__] = fn
                    return fn
                return _dec

        ctx = types.SimpleNamespace(
            mcp=_FakeMcp(),
            projects=_FakeProjects(),
            metadata=[],
            capabilities={},
            shutdown=[],
            register_tools=lambda actions, fn: [resolvers.__setitem__(a, fn) for a in actions],
        )
        hub_bridge.register_extensions(ctx, self.state)
        me_mgr = hub_bridge.get_multi_engine_manager(self.state)

        me_mgr._jobs["ja1"] = _make_fake_job(
            "ja1", project_id="proj_a", status="completed", digest="FULL_UNCOMPRESSED_DIGEST_A1",
        )
        ev_ja1 = asyncio.Event()
        ev_ja1.set()
        me_mgr._done_events["ja1"] = ev_ja1

        me_mgr._jobs["ja2"] = _make_fake_job(
            "ja2", project_id="proj_a", status="running", live_text="L" * 120,
        )
        me_mgr._done_events["ja2"] = asyncio.Event()

        me_mgr._jobs["jb1"] = _make_fake_job(
            "jb1", project_id="proj_b", status="completed", digest="SECRET_B1",
        )
        ev_jb1 = asyncio.Event()
        ev_jb1.set()
        me_mgr._done_events["jb1"] = ev_jb1

        resolve_fn = resolvers["agent_job_status"]
        fake_resolver = types.SimpleNamespace(projects=_FakeProjects())

        # Same-project job_ids resolve to that project
        scope_same = resolve_fn(fake_resolver, "c1", "agent_job_status", {"job_ids": ["ja1", "ja2"]})
        self.assertEqual(scope_same.project, "proj_a")
        self.assertEqual(scope_same.permissions, ("read",))
        self.assertIn("ja1", scope_same.summary())

        # Cross-project job_ids must be rejected
        with self.assertRaises(PermissionError):
            resolve_fn(fake_resolver, "c1", "agent_job_status", {"job_ids": ["ja1", "jb1"]})

        # Project mismatch with explicit project argument must be rejected
        with self.assertRaises(PermissionError):
            resolve_fn(fake_resolver, "c1", "agent_job_status", {"project": "proj_a", "job_ids": ["jb1"]})

        # agent_job_status with job_ids returns allDone, full digest for terminal, and preview_delta for running
        first = asyncio.run(tools["agent_job_status"](job_ids=["ja1", "ja2"], preview_versions={"ja2": ""}))
        self.assertTrue(first["ok"])
        self.assertFalse(first["allDone"])
        self.assertIn("pilotGuard", first)
        self.assertEqual(first["jobs"][0]["digest"], "FULL_UNCOMPRESSED_DIGEST_A1")
        self.assertNotIn("promptPreview", first["jobs"][0])
        pv_ja2 = first["jobs"][1]["preview_version"]
        self.assertEqual(first["jobs"][1]["liveText"], "L" * 120)

        second = asyncio.run(tools["agent_job_status"](job_ids=["ja1", "ja2"], preview_versions={"ja2": pv_ja2}))
        self.assertNotIn("liveText", second["jobs"][1])
        self.assertEqual(second["jobs"][1]["unchanged"], ["liveText"])
        self.assertEqual(second["jobs"][0]["digest"], "FULL_UNCOMPRESSED_DIGEST_A1")

        # Direct call mixing projects does NOT leak jb1
        mixed = asyncio.run(tools["agent_job_status"](job_ids=["ja1", "jb1"], project="proj_a"))
        self.assertTrue(mixed["ok"])
        self.assertTrue(mixed["allDone"])
        self.assertEqual(mixed["jobs"][0]["jobId"], "ja1")
        self.assertEqual(mixed["jobs"][1], {"jobId": "jb1", "ok": False, "error": "未找到任务或无权访问: jb1"})

        # Single job_id backward compatibility remains intact
        single = asyncio.run(tools["agent_job_status"](job_id="ja1"))
        self.assertTrue(single["ok"])
        self.assertEqual(single["job"]["digest"], "FULL_UNCOMPRESSED_DIGEST_A1")

    def test_jobs_state_signature_matches_list_jobs_and_hud_fallback(self) -> None:
        from gemini_bridge.gembridge_ext import hub_hud_ops

        base_ts = time.time() - 100.0
        specs = [
            ("j_old_run", "running", base_ts + 1.0, "still working"),
            ("j_mid_done", "completed", base_ts + 2.0, "done mid"),
            ("j_new_done", "completed", base_ts + 3.0, "done new"),
            ("j_newest_run", "running", base_ts + 4.0, "running newest"),
        ]
        for jid, status, ts, progress in specs:
            job = _make_fake_job(jid, project_id="proj_a", status=status)
            job["createdTs"] = ts
            job["progress"] = progress
            self.mgr._jobs[jid] = job

        expected = tuple(
            (j["jobId"], j["status"], j["progress"])
            for j in self.mgr.list_jobs(limit=2, include_running=True)
        )
        actual = self.mgr.jobs_state_signature(limit=2, include_running=True)
        self.assertEqual(actual, expected)
        self.assertEqual([item[0] for item in actual], ["j_newest_run", "j_new_done", "j_old_run"])

        # hub_hud_ops prefers jobs_state_signature when available
        sig_calls: list[tuple[int, bool]] = []

        class _SigMgr:
            def jobs_state_signature(self, *, limit: int = 60, include_running: bool = True):
                sig_calls.append((limit, include_running))
                return (("j1", "running", "p1"),)

            def list_jobs(self, **_kwargs):
                raise AssertionError("list_jobs should not be called when jobs_state_signature exists")

        self.assertEqual(
            hub_hud_ops._live_jobs_state_sig(self.state, lambda _d: _SigMgr()),
            (("j1", "running", "p1"),),
        )
        self.assertEqual(sig_calls, [(60, True)])

        # Fallback to list_jobs for test stubs without jobs_state_signature
        class _StubMgr:
            def list_jobs(self, *, limit: int = 60, include_running: bool = True):
                return [{"jobId": "j2", "status": "completed", "progress": "ok"}]

        self.assertEqual(
            hub_hud_ops._live_jobs_state_sig(self.state, lambda _d: _StubMgr()),
            (("j2", "completed", "ok"),),
        )

    def test_prompt_hygiene_uses_shared_workspace_index_cache(self) -> None:
        from gemini_bridge.gembridge_ext.multi_engine import prompt_hygiene
        from gemini_bridge.gembridge_ext.workspace_index import get_shared_workspace_index

        sample = self.repo / "alpha.py"
        sample.write_text("class AlphaWorker:\n    pass\n\ndef run_alpha():\n    return 1\n", encoding="utf-8")

        idx = get_shared_workspace_index()
        idx.clear()
        hits_before = idx.hits

        anchors = [{"path": "alpha.py", "lines": "1-4"}]
        out1 = prompt_hygiene._inline_anchor_slices("Task", anchors, self.repo)
        out2 = prompt_hygiene._inline_anchor_slices("Task", anchors, self.repo)
        self.assertEqual(out1, out2)
        self.assertIn("alpha.py#L1-4", out1)
        self.assertIn("1: class AlphaWorker:", out1)
        self.assertGreater(idx.hits, hits_before)

        hits_mid = idx.hits
        repo_map1 = prompt_hygiene._build_repo_symbol_map(self.repo, focus_files=["alpha.py"])
        repo_map2 = prompt_hygiene._build_repo_symbol_map(self.repo, focus_files=["alpha.py"])
        self.assertEqual(repo_map1, repo_map2)
        self.assertIn("class AlphaWorker:L1", repo_map1)
        self.assertIn("def run_alpha:L4", repo_map1)
        self.assertGreater(idx.hits, hits_mid)

    def test_op_hud_handoff_filters_project_and_includes_recent_ui_summaries(self) -> None:
        import json
        from gemini_bridge.gembridge_ext import hub_native_ops

        proj_a = self.root / "proj_a"
        proj_a.mkdir(exist_ok=True)
        (self.state / "projects.json").write_text(
            json.dumps({"default": "proj_a", "projects": {"proj_a": {"root": str(proj_a)}}}),
            encoding="utf-8",
        )

        store = Store(self.state / "control.sqlite3")
        store.record_engine_usage({
            "jobId": "u_a1",
            "projectId": "proj_a",
            "engine": "codex",
            "status": "completed",
            "startedTs": 100.0,
            "finishedTs": 110.0,
        })
        store.update_engine_usage_summary("u_a1", "Completed proj_a cache refactor.", "flash", "ready")
        store.record_engine_usage({
            "jobId": "u_b1",
            "projectId": "proj_b",
            "engine": "codex",
            "status": "completed",
            "startedTs": 120.0,
            "finishedTs": 130.0,
        })
        store.update_engine_usage_summary("u_b1", "Secret proj_b summary.", "flash", "ready")

        seen_projects: list[str | None] = []

        class _FakeCpStore:
            def __init__(self, _root):
                pass

            def list_checkpoints(self, *, limit: int = 30, project: str | None = None, **_kwargs):
                seen_projects.append(project)
                if project == "proj_a":
                    return [{"files": [{"path": "proj_a/app.py"}]}]
                return [{"files": [{"path": "proj_b/other.py"}]}]

        with patch.object(hub_native_ops, "CheckpointStore", _FakeCpStore):
            res = hub_native_ops._op_hud_handoff({"projectId": "proj_a"}, self.state)

        self.assertTrue(res["ok"])
        self.assertEqual(seen_projects, ["proj_a"])
        self.assertIn("## 最近进展摘要", res["markdown"])
        self.assertIn("Completed proj_a cache refactor.", res["markdown"])
        self.assertNotIn("Secret proj_b summary.", res["markdown"])
        self.assertIn("proj_a/app.py", res["markdown"])
        self.assertNotIn("proj_b/other.py", res["markdown"])


if __name__ == "__main__":
    unittest.main()
