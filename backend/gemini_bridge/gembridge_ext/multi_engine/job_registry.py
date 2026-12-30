"""In-memory multi-engine job registry, slot reservation, waiting, and cancellation."""
from __future__ import annotations

import asyncio
import copy
from pathlib import Path
import time
from typing import Any, Callable

from ..raw_log import read_tail
from .common import MAX_JOBS, project_hud_summary_fields


class JobRegistry:
    """Owns active/recent jobs, Gemini Web slot reservations, worker tasks, and lifecycle events."""

    def __init__(
        self,
        *,
        max_jobs: int = MAX_JOBS,
        on_prune_job: Callable[[str], None] | None = None,
    ) -> None:
        self._max_jobs = max_jobs
        self._on_prune_job = on_prune_job
        self.jobs: dict[str, dict[str, Any]] = {}
        self.slot_inflight: dict[str, int] = {"1": 0, "2": 0}
        self.workers: set[asyncio.Task[Any]] = set()
        self.cancel_events: dict[str, asyncio.Event] = {}
        self.done_events: dict[str, asyncio.Event] = {}

    def register_job(
        self,
        job_id: str,
        job: dict[str, Any],
        cancel_event: asyncio.Event,
        done_event: asyncio.Event,
    ) -> None:
        self.jobs[job_id] = job
        self.cancel_events[job_id] = cancel_event
        self.done_events[job_id] = done_event
        self.prune_jobs()

    def unregister_job(self, job_id: str) -> None:
        self.jobs.pop(job_id, None)
        self.cancel_events.pop(job_id, None)
        self.done_events.pop(job_id, None)

    def prune_jobs(self) -> None:
        if len(self.jobs) <= self._max_jobs:
            return
        ordered = sorted(self.jobs.values(), key=lambda j: j.get("createdTs", 0.0))
        for old in ordered[:-self._max_jobs]:
            jid = str(old.get("jobId") or "")
            if old.get("status") != "running":
                self.jobs.pop(jid, None)
                self.cancel_events.pop(jid, None)
                self.done_events.pop(jid, None)
                if self._on_prune_job is not None:
                    self._on_prune_job(jid)

    def get_job_project_id(self, job_id: str) -> str | None:
        j = self.jobs.get(str(job_id or "").strip())
        if not j:
            return None
        pid = str(j.get("projectId") or "").strip()
        return pid or None

    def list_jobs(
        self,
        *,
        limit: int = 20,
        project_id: str | None = None,
        include_running: bool = False,
    ) -> list[dict[str, Any]]:
        items = sorted(self.jobs.values(), key=lambda j: j.get("createdTs", 0.0), reverse=True)
        if project_id:
            items = [j for j in items if str(j.get("projectId") or "") == project_id]
        visible = items[:limit]
        if include_running:
            visible.extend(j for j in items[limit:] if j["status"] == "running")
        return [
            {
                "jobId": j["jobId"],
                "engine": j["engine"],
                "model": j.get("model") or "",
                "effort": j.get("effort") or "",
                "readonly": bool(j.get("readonly")),
                "status": j["status"],
                "badge": j.get("badge") or "",
                "progress": j.get("progress") or "",
                "projectId": j.get("projectId") or "",
                "createdAt": j.get("createdAt") or "",
                "finishedAt": j.get("finishedAt") or "",
                "createdTs": j.get("createdTs") or 0.0,
                "startedTs": j.get("createdTs") or 0.0,
                "finishedTs": j.get("finishedTs") or 0.0,
                "changedFiles": list(j.get("changedFiles") or []),
                "liveChangedFiles": copy.deepcopy(j.get("liveChangedFiles") or []),
                **({"reviewPolicy": copy.deepcopy(j["reviewPolicy"])} if "reviewPolicy" in j else {}),
                "checkpointId": j.get("checkpointId") or "",
                "tokenUsage": copy.deepcopy(j.get("tokenUsage")),
                "quotaAfter": copy.deepcopy(j.get("quotaAfter")),
                "promptPreview": str(j.get("promptPreview") or ""),
                "summaryPreview": (
                    str(j.get("digest") or "")[:24000]
                    or j.get("liveText")
                    or (j.get("progress") if j["status"] == "running" else "")
                    or ""
                ),
                "fullLogPath": str(j.get("fullLogPath") or ""),
                **project_hud_summary_fields(j),
            }
            for j in visible
        ]

    def jobs_state_signature(
        self, *, limit: int = 60, include_running: bool = True,
    ) -> tuple[tuple[str, str, str], ...]:
        items = sorted(self.jobs.values(), key=lambda j: j.get("createdTs", 0.0), reverse=True)
        visible = items[:limit]
        if include_running:
            visible.extend(j for j in items[limit:] if j["status"] == "running")
        return tuple(
            (str(j.get("jobId") or ""), str(j.get("status") or ""), str(j.get("progress") or ""))
            for j in visible
        )

    async def wait_for_job(
        self,
        job_id: str,
        *,
        wait_sec: int = 0,
        include_log_tail: bool = False,
        tail_chars: int = 4000,
        project_id: str | None = None,
    ) -> dict[str, Any] | None:
        jid = str(job_id or "").strip()
        j = self.jobs.get(jid)
        if j is None:
            return None
        if project_id and str(j.get("projectId") or "") != project_id:
            return None
        w = max(0, min(40, int(wait_sec or 0)))
        ev = self.done_events.get(jid)
        if w > 0 and ev is not None and not ev.is_set():
            try:
                await asyncio.wait_for(ev.wait(), timeout=float(w))
            except asyncio.TimeoutError:
                pass
        return self.get_job(
            jid,
            include_log_tail=include_log_tail,
            tail_chars=tail_chars,
            project_id=project_id,
        )

    async def wait_for_jobs(
        self,
        job_ids: list[str],
        *,
        wait_sec: int = 0,
        wait_mode: str = "all",
        include_log_tail: bool = False,
        tail_chars: int = 4000,
        project_id: str | None = None,
    ) -> list[dict[str, Any]]:
        unique_ids: list[str] = []
        seen: set[str] = set()
        for raw_id in (job_ids or []):
            jid = str(raw_id or "").strip()
            if not jid or jid in seen:
                continue
            seen.add(jid)
            unique_ids.append(jid)
            if len(unique_ids) >= 8:
                break
        if not unique_ids:
            return []

        mode = str(wait_mode or "all").strip().lower()
        if mode not in ("all", "any"):
            mode = "all"

        authorized_ids: list[str] = []
        for jid in unique_ids:
            j = self.jobs.get(jid)
            if j is None:
                continue
            if project_id and str(j.get("projectId") or "") != project_id:
                continue
            authorized_ids.append(jid)

        w = max(0, min(40, int(wait_sec or 0)))
        already_done = any(
            (ev := self.done_events.get(jid)) is None or ev.is_set()
            for jid in authorized_ids
        )
        pending_evs = [
            ev
            for jid in authorized_ids
            if (ev := self.done_events.get(jid)) is not None and not ev.is_set()
        ]
        if w > 0 and pending_evs and not (mode == "any" and already_done):
            deadline = time.monotonic() + float(w)
            wait_tasks = [asyncio.create_task(ev.wait()) for ev in pending_evs]
            try:
                remaining = max(0.0, deadline - time.monotonic())
                return_when = asyncio.FIRST_COMPLETED if mode == "any" else asyncio.ALL_COMPLETED
                _done, still_pending = await asyncio.wait(
                    wait_tasks,
                    timeout=remaining,
                    return_when=return_when,
                )
                for task in still_pending:
                    task.cancel()
                if still_pending:
                    await asyncio.gather(*still_pending, return_exceptions=True)
            finally:
                for task in wait_tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*wait_tasks, return_exceptions=True)

        results: list[dict[str, Any]] = []
        for jid in unique_ids:
            item = self.get_job(
                jid,
                include_log_tail=include_log_tail,
                tail_chars=tail_chars,
                project_id=project_id,
            )
            if item is None:
                results.append({
                    "jobId": jid,
                    "ok": False,
                    "error": f"未找到任务或无权访问: {jid}",
                })
            else:
                results.append(item)
        return results

    def get_job(
        self,
        job_id: str,
        *,
        include_log_tail: bool = False,
        tail_chars: int = 4000,
        project_id: str | None = None,
    ) -> dict[str, Any] | None:
        j = self.jobs.get(str(job_id or "").strip())
        if not j:
            return None
        if project_id and str(j.get("projectId") or "") != project_id:
            return None
        out = {
            k: copy.deepcopy(v) if isinstance(v, (dict, list, set)) else v
            for k, v in j.items()
        }
        out.setdefault("takeUiSummary", j.get("takeUiSummary") or "")
        out.setdefault("takeUiSummaryModel", j.get("takeUiSummaryModel") or "")
        out.setdefault("takeUiSummaryStatus", j.get("takeUiSummaryStatus") or "")
        last_ev = out.get("lastEventTs")
        if isinstance(last_ev, (int, float)) and last_ev > 0:
            out["lastEventAgeSec"] = round(max(0.0, time.time() - float(last_ev)), 1)
        if include_log_tail:
            lp = str(out.get("fullLogPath") or "").strip()
            cap = max(200, min(16000, int(tail_chars or 4000)))
            if lp and Path(lp).is_file():
                try:
                    out["logTail"], out["logTruncated"] = read_tail(lp, cap)
                except Exception as exc:
                    out["logTail"] = f"[Failed to read log: {exc}]"
            else:
                out["logTail"] = ""
        return out

    def cancel_job(self, job_id: str, *, project_id: str | None = None) -> dict[str, Any]:
        jid = str(job_id or "").strip()
        j = self.jobs.get(jid)
        if not j:
            return {"ok": False, "error": f"未找到任务: {jid}"}
        if project_id and str(j.get("projectId") or "") != project_id:
            return {"ok": False, "error": f"无权操作其他项目的任务: {jid}"}
        ev = self.cancel_events.get(jid)
        if ev is not None:
            ev.set()
        if j.get("status") == "running":
            j["progress"] = "正在中止..."
        return {"ok": True, "jobId": jid, "status": j.get("status")}

    @staticmethod
    def gemini_web_slot_key(engine_or_slot: str) -> str | None:
        raw = str(engine_or_slot or "").strip().lower()
        if raw in ("gemini_web", "1"):
            return "1"
        if raw in ("gemini_web_2", "2"):
            return "2"
        return None

    def reserve_gemini_web_slot(self, engine_or_slot: str) -> str | None:
        slot = self.gemini_web_slot_key(engine_or_slot)
        if slot is None:
            return None
        self.slot_inflight[slot] = self.slot_inflight.get(slot, 0) + 1
        return slot

    def release_gemini_web_slot(self, engine_or_slot: str) -> None:
        slot = self.gemini_web_slot_key(engine_or_slot)
        if slot is None:
            return
        self.slot_inflight[slot] = max(0, self.slot_inflight.get(slot, 0) - 1)

    def gemini_web_slot_load(self, engine_or_slot: str) -> int:
        slot = self.gemini_web_slot_key(engine_or_slot)
        if slot is None:
            return 0
        eng = "gemini_web_2" if slot == "2" else "gemini_web"
        running = sum(
            1 for j in self.jobs.values()
            if j.get("status") == "running" and j.get("engine") == eng
        )
        return max(int(self.slot_inflight.get(slot, 0)), running)

    async def cancel_and_drain_workers(self) -> None:
        for ev in list(self.cancel_events.values()):
            ev.set()
        loop = asyncio.get_running_loop()
        current = asyncio.current_task()
        workers = [
            task for task in self.workers
            if task.get_loop() is loop and task is not current
        ]
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
