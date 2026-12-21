from __future__ import annotations
from collections import OrderedDict
from concurrent.futures import Future
import hashlib  # noqa: F401
import stat  # noqa: F401
from .. import ai_reviewer  # noqa: F401
from .. import config as token_config  # noqa: F401
from ..config import is_token_saving_enabled  # noqa: F401
from ..copilot_web.driver import copilot_model_label, normalize_copilot_model
from ..raw_log import RawLog, current_log, read_tail  # noqa: F401
from .common import *  # noqa
from .common import (_get_write_lock, _now_iso, _utf8_env)  # noqa: F401
from .agy_runner import (
    _AGY_EFFORT_SUFFIX_RE,
    _fetch_agy_models_official,  # noqa: F401
    _is_orchestrator_model,
    run_agy_headless,  # noqa: F401
)
from .codex_rpc import CodexRpcClient
from .gemini_web_runner import (
    close_gemini_web_driver,
    get_gemini_web_status,  # noqa: F401
    run_gemini_web_consult,  # noqa: F401
)
from .runtime import _terminate_subprocess_tree  # noqa: F401
from .session_router import SessionRouteDecision, decide_session_route  # noqa: F401
from .usage import TurnUsage, _compute_codex_usage_delta  # noqa: F401

VALID_SESSION_POLICIES = {"auto", "resume", "fresh_with_handoff", "fresh_clean"}
from .config import get_multi_engine_config, save_multi_engine_config  # noqa: F401
from .delegate_guard import (
    HANDOFF_DIGEST_MAX_CHARS,  # noqa: F401
    SESSION_READ_FILES_CAP,  # noqa: F401
    evaluate_delegate_guard,  # noqa: F401
    format_pilot_guard_watermark,  # noqa: F401
    resolve_effective_files,  # noqa: F401
)
from .delegate_review import (
    _EFFORT_RANK,  # noqa: F401
    is_high_risk_task,  # noqa: F401
    review_delegate_request,  # noqa: F401
    verify_missing_paths,  # noqa: F401
)
from .progress_watchdog import ProgressLeaseWatchdog  # noqa: F401
from .git_baseline import capture_baselines, collect_changes  # noqa: F401
from .prompt_hygiene import (_compact_raw_log,_compute_agy_usage_delta,_distill_readonly_text,_inline_anchor_slices,_normalize_token_usage,_resolve_cli_binary,_resolve_supported_effort,build_hygiene_prefix,probe_local_env)  # noqa: F401
from .quota import _fetch_agy_quota_official, _parse_codex_quota_payload  # noqa: F401
from .digest import (
    _distill_diff_with_flash,  # noqa: F401
    build_l0_digest,
    compact_digest,  # noqa: F401
    expand_digest,  # noqa: F401
    preview_delta,  # noqa: F401
)
from .hud_summarizer import (
    HudSummarizer,
    _clean_hud_text,
)
from .quota_models import _MODEL_PROBE_TIMEOUT, QuotaModelsManager  # noqa: F401
from .session_store import SessionStore
from .job_runner import (
    _merge_replay_usage,  # noqa: F401
    run_start_job,
    run_verify_cmd,
    run_verify_cmds,
)
# ---------------------------------------------------------------------------
# Unified Multi-Engine Orchestrator & Job Manager
# ---------------------------------------------------------------------------


class MultiEngineManager:
    """Manages Codex RPC client, AGY headless jobs, quota cache, and L0 digests."""

    def __init__(self, state: Path) -> None:
        self.state = state.resolve()
        self.codex = CodexRpcClient()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._slot_inflight: dict[str, int] = {"1": 0, "2": 0}
        self._workers: set[asyncio.Task] = set()
        self._hud = HudSummarizer(self.state, self)
        self._hud_summary_workers: set[asyncio.Task] = self._hud.workers
        self._hud_summary_keys: dict[str, set[tuple[Any, str]]] = self._hud.summary_keys
        self._hud_prompt_cache: OrderedDict[tuple[str, str], str] = self._hud.prompt_cache
        self._hud_prompt_inflight: dict[tuple[str, str], asyncio.Future[str | None]] = self._hud.prompt_inflight
        self._hud_title_cache: OrderedDict[tuple[str, str], str] = self._hud.title_cache
        self._hud_title_inflight: dict[tuple[str, str], asyncio.Future[str | None]] = self._hud.title_inflight
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._done_events: dict[str, asyncio.Event] = {}
        self._quota_cache: tuple[float, dict[str, Any]] | None = None
        self._latest_5h_quota: dict[str, int] = {}
        self._quota_file_lock = threading.Lock()
        self._models_cache: tuple[float, dict[str, Any]] | None = None
        self._models_guard = threading.Lock()
        self._models_inflight: Future | None = None
        self._quota_models = QuotaModelsManager(self)
        self._session_store = SessionStore(self.state)
        self._sessions_lock = self._session_store.lock
        self._sessions_index: dict[str, dict[str, Any]] = self._session_store.sessions_index
        self._cooldowns: dict[str, dict[str, Any]] = self._session_store.cooldowns

    def persistence_status(self) -> dict[str, Any]:
        return self._session_store.persistence_status()

    def _save_session_entry(self, conv_id: str, entry: dict[str, Any]) -> None:
        self._session_store.save_session_entry(conv_id, entry)

    def _get_session_entry(self, conv_id: str) -> dict[str, Any] | None:
        return self._session_store.get_session_entry(conv_id)

    def _apply_session_quota_delta(self, conv_id: str, delta_5h: float, turn_count: int) -> bool:
        return self._session_store.apply_session_quota_delta(conv_id, delta_5h, turn_count)

    def _record_cooldown(self, engine: str, resets_at_ts: float, reason: str) -> None:
        self._session_store.record_cooldown(engine, resets_at_ts, reason)

    def _check_cooldown(self, engine: str) -> str | None:
        return self._session_store.check_cooldown(engine)

    def _prune_jobs(self) -> None:
        if len(self._jobs) <= MAX_JOBS:
            return
        ordered = sorted(self._jobs.values(), key=lambda j: j.get("createdTs", 0.0))
        for old in ordered[:-MAX_JOBS]:
            jid = str(old.get("jobId") or "")
            if old.get("status") != "running":
                self._jobs.pop(jid, None)
                self._cancel_events.pop(jid, None)
                self._done_events.pop(jid, None)
                self._hud_summary_keys.pop(jid, None)

    def get_job_project_id(self, job_id: str) -> str | None:
        j = self._jobs.get(str(job_id or "").strip())
        if not j:
            return None
        pid = str(j.get("projectId") or "").strip()
        return pid or None

    def list_jobs(
        self, *, limit: int = 20, project_id: str | None = None, include_running: bool = False,
    ) -> list[dict[str, Any]]:
        items = sorted(self._jobs.values(), key=lambda j: j.get("createdTs", 0.0), reverse=True)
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
                "changedFiles": j.get("changedFiles") or [],
                **({"reviewPolicy": j["reviewPolicy"]} if "reviewPolicy" in j else {}),
                "checkpointId": j.get("checkpointId") or "",
                "tokenUsage": j.get("tokenUsage"),
                "quotaAfter": j.get("quotaAfter"),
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
        items = sorted(self._jobs.values(), key=lambda j: j.get("createdTs", 0.0), reverse=True)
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
        j = self._jobs.get(jid)
        if j is None:
            return None
        if project_id and str(j.get("projectId") or "") != project_id:
            return None
        w = max(0, min(40, int(wait_sec or 0)))
        ev = self._done_events.get(jid)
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
            j = self._jobs.get(jid)
            if j is None:
                continue
            if project_id and str(j.get("projectId") or "") != project_id:
                continue
            authorized_ids.append(jid)

        w = max(0, min(40, int(wait_sec or 0)))
        already_done = any(
            (ev := self._done_events.get(jid)) is None or ev.is_set()
            for jid in authorized_ids
        )
        pending_evs = [
            ev
            for jid in authorized_ids
            if (ev := self._done_events.get(jid)) is not None and not ev.is_set()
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
        j = self._jobs.get(str(job_id or "").strip())
        if not j:
            return None
        if project_id and str(j.get("projectId") or "") != project_id:
            return None
        out = dict(j)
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
        j = self._jobs.get(jid)
        if not j:
            return {"ok": False, "error": f"未找到任务: {jid}"}
        if project_id and str(j.get("projectId") or "") != project_id:
            return {"ok": False, "error": f"无权操作其他项目的任务: {jid}"}
        ev = self._cancel_events.get(jid)
        if ev is not None:
            ev.set()
        if j.get("status") == "running":
            j["progress"] = "正在中止..."
        return {"ok": True, "jobId": jid, "status": j.get("status")}

    async def _run_codex_probe(self, fn: Any) -> Any:
        return await self._quota_models.run_codex_probe(fn)

    def _quota_cache_path(self) -> Path:
        return self._quota_models.quota_cache_path()

    def _load_quota_disk_cache(self) -> dict[str, Any] | None:
        return self._quota_models.load_quota_disk_cache()

    def _save_quota_cache(self, snap: dict[str, Any]) -> None:
        self._quota_models.save_quota_cache(snap)

    def _get_latest_5h_quotas(self) -> dict[str, int | None]:
        return self._quota_models.get_latest_5h_quotas()

    def get_pilot_guard_watermark(self, cfg: dict[str, Any] | None = None) -> str:
        return self._quota_models.get_pilot_guard_watermark(cfg)

    def _merge_quota_snapshot(
        self,
        base: dict[str, Any] | None,
        *,
        cfg: dict[str, Any],
        codex_res: dict[str, Any] | None = None,
        agy_res: dict[str, Any] | None = None,
        web_res: dict[str, Any] | None = None,
        web2_res: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._quota_models.merge_quota_snapshot(
            base, cfg=cfg, codex_res=codex_res, agy_res=agy_res, web_res=web_res, web2_res=web2_res,
        )

    async def get_dual_quota(self, *, force: bool = False, engine: str | None = None) -> dict[str, Any]:
        return await self._quota_models.get_dual_quota(force=force, engine=engine)

    def sync_quota_cache_config(self, cfg: dict[str, Any]) -> bool:
        return self._quota_models.sync_quota_cache_config(cfg)

    def _models_cache_path(self) -> Path:
        return self._quota_models.models_cache_path()

    def _load_models_disk_cache(self) -> dict[str, Any] | None:
        return self._quota_models.load_models_disk_cache()

    def get_new_models_status(self) -> dict[str, Any]:
        return self._quota_models.get_new_models_status()

    def mark_new_models_seen(self) -> dict[str, Any]:
        return self._quota_models.mark_new_models_seen()

    @staticmethod
    def _model_fallback(error: str, cached: dict[str, Any]) -> dict[str, Any]:
        return QuotaModelsManager.model_fallback(error, cached)

    def start_models_refresh(self, *, force: bool = False) -> Future:
        return self._quota_models.start_models_refresh(force=force)

    def _run_models_refresh(self, result: Future, cached: dict[str, Any]) -> None:
        self._quota_models.run_models_refresh(result, cached)

    async def list_available_models(self, *, force: bool = False) -> dict[str, Any]:
        return await self._quota_models.list_available_models(force=force)

    async def _fetch_models(self, prev_disk: dict[str, Any]) -> dict[str, Any]:
        return await self._quota_models.fetch_models(prev_disk)

    async def test_engine(self, engine: str) -> dict[str, Any]:
        return await self._quota_models.test_engine(engine)

    def _format_available_engines(self, cfg: dict[str, Any], *, readonly: bool) -> str:
        quotas = self._get_latest_5h_quotas()
        parts: list[str] = []
        for eng_k in ("codex", "agy"):
            if cfg.get(f"{eng_k}Enabled", True):
                rem = quotas.get(eng_k)
                q_str = f"5h={int(rem)}%" if isinstance(rem, (int, float)) else "5h=?"
                parts.append(f"{eng_k}({q_str})")
        if readonly and cfg.get("geminiWebEnabled", True):
            parts.append("gemini_web(只读)")
        if readonly and cfg.get("geminiWeb2Enabled", False):
            parts.append("gemini_web_2(只读)")
        if readonly and cfg.get("copilotWebEnabled", True):
            parts.append("copilot_web(只读)")
        return ", ".join(parts) if parts else "无"

    def _gemini_web_slot_key(self, engine_or_slot: str) -> str | None:
        raw = str(engine_or_slot or "").strip().lower()
        if raw in ("gemini_web", "1"):
            return "1"
        if raw in ("gemini_web_2", "2"):
            return "2"
        return None

    def reserve_gemini_web_slot(self, engine_or_slot: str) -> str | None:
        slot = self._gemini_web_slot_key(engine_or_slot)
        if slot is None:
            return None
        self._slot_inflight[slot] = self._slot_inflight.get(slot, 0) + 1
        return slot

    def release_gemini_web_slot(self, engine_or_slot: str) -> None:
        slot = self._gemini_web_slot_key(engine_or_slot)
        if slot is None:
            return
        self._slot_inflight[slot] = max(0, self._slot_inflight.get(slot, 0) - 1)

    def _pick_gemini_web_slot(
        self,
        active_cfg: dict[str, Any],
        *,
        requested: str,
        readonly: bool,
        explicit_override: bool,
        conversation_id: str,
        enabled: dict[str, bool],
    ) -> tuple[str, bool, str]:
        """Select between gemini_web (Clone 1) and gemini_web_2 (Clone 2) with stickiness & failover."""
        quotas = self._get_latest_5h_quotas()
        threshold = int(active_cfg.get("geminiWebSwitchThresholdPct") or DEFAULT_CONFIG["geminiWebSwitchThresholdPct"])

        # 1. Explicit Clone 2 request always pins to Clone 2.
        if requested == "gemini_web_2":
            if not enabled["gemini_web_2"]:
                avail = self._format_available_engines(active_cfg, readonly=readonly)
                raise ValueError(
                    f"Gemini Web 2 引擎已在设置中关闭（未执行，避免静默替换造成重复派发）。"
                    f"当前可用：{avail}。如需按可用引擎自动路由请传 engine=\"auto\"。"
                )
            return "gemini_web_2", False, ""

        # 2. Explicit override on Clone 1 stays pinned to Clone 1.
        if explicit_override:
            if not enabled["gemini_web"]:
                avail = self._format_available_engines(active_cfg, readonly=readonly)
                raise ValueError(
                    f"Gemini Web 引擎已在设置中关闭（未执行，避免静默替换造成重复派发）。"
                    f"当前可用：{avail}。如需按可用引擎自动路由请传 engine=\"auto\"。"
                )
            return "gemini_web", False, ""

        # 3. Preserve existing session owner slot if enabled, not in cooldown, and 5h > 0.
        conv_key = str(conversation_id or "").strip()
        if conv_key:
            prev_sess = self._get_session_entry(conv_key)
            prev_eng = str((prev_sess or {}).get("engine") or "").strip().lower()
            if prev_eng in GEMINI_WEB_ENGINES and enabled.get(prev_eng, False):
                prev_q = quotas.get(prev_eng)
                if not self._check_cooldown(prev_eng) and (not isinstance(prev_q, (int, float)) or prev_q > 0):
                    return prev_eng, prev_eng != requested, (f"沿用原会话引擎 {prev_eng}" if prev_eng != requested else "")

        # 4. Smart failover / load-balancing between Clone 1 and Clone 2.
        w1_on, w2_on = enabled["gemini_web"], enabled["gemini_web_2"]
        if not w1_on and not w2_on:
            avail = self._format_available_engines(active_cfg, readonly=readonly)
            raise ValueError(
                f"Gemini Web 引擎已在设置中关闭（未执行，避免静默替换造成重复派发）。"
                f"当前可用：{avail}。如需按可用引擎自动路由请传 engine=\"auto\"。"
            )
        if not w1_on and w2_on:
            return "gemini_web_2", True, "Gemini Web 1 已关闭，自动切至分身 2"
        if w1_on and not w2_on:
            return "gemini_web", False, ""

        # Both clones enabled: check cooldown -> 5h threshold -> busy slot.
        cd1 = bool(self._check_cooldown("gemini_web"))
        cd2 = bool(self._check_cooldown("gemini_web_2"))
        if cd1 and not cd2:
            return "gemini_web_2", True, "Gemini Web 1 冷却中，自动切至分身 2"

        q1 = quotas.get("gemini_web")
        q2 = quotas.get("gemini_web_2")
        if isinstance(q1, (int, float)) and q1 < threshold:
            if not cd2 and (not isinstance(q2, (int, float)) or q2 > q1):
                return "gemini_web_2", True, f"Gemini Web 1 5h 额度偏低({int(q1)}% < {threshold}%)，自动切至分身 2"

        running1 = sum(
            1 for j in self._jobs.values()
            if j.get("status") == "running" and j.get("engine") == "gemini_web"
        )
        running2 = sum(
            1 for j in self._jobs.values()
            if j.get("status") == "running" and j.get("engine") == "gemini_web_2"
        )
        load1 = max(int(self._slot_inflight.get("1", 0)), running1)
        load2 = max(int(self._slot_inflight.get("2", 0)), running2)
        if load2 < load1 and not cd2 and (not isinstance(q2, (int, float)) or q2 >= threshold):
            note = (
                "Gemini Web 1 执行中，自动分流至空闲分身 2"
                if load2 == 0
                else "Gemini Web 1 负载较高，自动分流至分身 2"
            )
            return "gemini_web_2", True, note

        return "gemini_web", False, ""

    def resolve_engine_route(
        self,
        *,
        engine: str,
        readonly: bool,
        cfg: dict[str, Any] | None = None,
        explicit_override: bool = False,
        conversation_id: str = "",
    ) -> tuple[str, bool, str]:
        active_cfg = cfg if isinstance(cfg, dict) else get_multi_engine_config(self.state)
        raw_eng = str(engine or "").strip().lower()
        enabled = {
            "codex": bool(active_cfg.get("codexEnabled", True)),
            "agy": bool(active_cfg.get("agyEnabled", True)),
            "gemini_web": bool(active_cfg.get("geminiWebEnabled", True)),
            "gemini_web_2": bool(active_cfg.get("geminiWeb2Enabled", False)),
            "copilot_web": bool(active_cfg.get("copilotWebEnabled", True)),
        }
        labels = ENGINE_LABELS

        if raw_eng in VALID_ENGINES:
            if raw_eng == "copilot_web" and not readonly:
                raise ValueError(
                    "copilot_web 引擎仅用于只读咨询/圆桌（agent_consult），不支持直接改写项目文件。"
                )
            if is_gemini_web_engine(raw_eng):
                if not readonly and not explicit_override:
                    raise ValueError(
                        "gemini_web 引擎默认仅用于只读咨询/审查（agent_consult）；"
                        "如用户明确要求由网页分身写代码，请传 explicit_override=True。"
                    )
                return self._pick_gemini_web_slot(
                    active_cfg,
                    requested=raw_eng,
                    readonly=readonly,
                    explicit_override=explicit_override,
                    conversation_id=conversation_id,
                    enabled=enabled,
                )
            if not enabled[raw_eng]:
                avail = self._format_available_engines(active_cfg, readonly=readonly)
                raise ValueError(
                    f"{labels[raw_eng]} 引擎已在设置中关闭（未执行，避免静默替换造成重复派发）。"
                    f"当前可用：{avail}。如需按可用引擎自动路由请传 engine=\"auto\"。"
                )
            return raw_eng, False, ""

        # Auto route (engine is "", "auto", or unrecognized fallback).
        # If continuing an existing session and its engine is still enabled & valid, preserve it.
        conv_key = str(conversation_id or "").strip()
        if conv_key:
            prev_sess = self._get_session_entry(conv_key)
            prev_eng = str((prev_sess or {}).get("engine") or "").strip().lower()
            if prev_eng in VALID_ENGINES and enabled.get(prev_eng, False):
                if is_gemini_web_engine(prev_eng):
                    prev_q = self._get_latest_5h_quotas().get(prev_eng)
                    if readonly and not self._check_cooldown(prev_eng) and (not isinstance(prev_q, (int, float)) or prev_q > 0):
                        return prev_eng, True, f"沿用原会话引擎 {prev_eng}"
                elif prev_eng == "copilot_web":
                    if readonly:
                        return prev_eng, True, f"沿用原会话引擎 {prev_eng}"
                else:
                    return prev_eng, True, f"沿用原会话引擎 {prev_eng}"

        cli_candidates = [e for e in ("codex", "agy") if enabled[e]]
        web_any_on = enabled["gemini_web"] or enabled["gemini_web_2"]
        if not cli_candidates:
            if readonly and web_any_on:
                picked, _, note = self._pick_gemini_web_slot(
                    active_cfg,
                    requested="gemini_web",
                    readonly=readonly,
                    explicit_override=False,
                    conversation_id=conversation_id,
                    enabled=enabled,
                )
                return picked, True, note or f"CLI 引擎均已关闭，自动降级至 {picked}"
            if not readonly and web_any_on:
                raise RuntimeError(
                    "Codex 与 AGY 写引擎开关均已关闭，请在控制台启用至少一个写引擎，"
                    "或由主控直接使用本地文件工具修改（只读审阅仍可用 gemini_web）。"
                )
            raise RuntimeError(
                "所有协同引擎开关均已关闭，请在控制台启用至少一个引擎，或由主控直接处理。"
            )

        if len(cli_candidates) == 1:
            chosen = cli_candidates[0]
            return chosen, True, f"仅 {chosen} 已启用"

        # Both CLI engines are enabled: prefer non-cooldown > healthy 5h quota > default codex.
        if not explicit_override:
            non_cd = [e for e in cli_candidates if not self._check_cooldown(e)]
            if len(non_cd) == 1:
                chosen = non_cd[0]
                other = "agy" if chosen == "codex" else "codex"
                return chosen, True, f"{other} 处于冷却中，自动切换"

        quotas = self._get_latest_5h_quotas()
        c5, a5 = quotas.get("codex"), quotas.get("agy")
        if isinstance(c5, (int, float)) and c5 < 15 and (not isinstance(a5, (int, float)) or a5 >= 30):
            return "agy", True, f"Codex 5h 额度偏低({int(c5)}%)，自动切至 AGY"
        if isinstance(a5, (int, float)) and a5 < 15 and (not isinstance(c5, (int, float)) or c5 >= 30):
            return "codex", True, f"AGY 5h 额度偏低({int(a5)}%)，自动切至 Codex"
        return "codex", True, ""

    def _resolve_params(
        self,
        *,
        engine: str,
        readonly: bool,
        effort: str,
        model: str,
        explicit_override: bool,
        conversation_id: str = "",
    ) -> tuple[str, str, str, dict[str, Any]]:
        cfg = get_multi_engine_config(self.state)
        raw_eng = str(engine or "").strip().lower()
        if raw_eng in VALID_ENGINES:
            eng, _, _ = self.resolve_engine_route(
                engine=raw_eng,
                readonly=readonly,
                cfg=cfg,
                explicit_override=explicit_override,
                conversation_id=conversation_id,
            )
            if cfg["mode"] == "off" and not explicit_override:
                raise RuntimeError("多模型协作当前处于「关闭」档位。如需本次强制调用，请在调用时标明用户显式要求（explicit_override=True）或在控制台切换为「自动」。")
        else:
            if cfg["mode"] == "off" and not explicit_override:
                raise RuntimeError("多模型协作当前处于「关闭」档位。如需本次强制调用，请在调用时标明用户显式要求（explicit_override=True）或在控制台切换为「自动」。")
            eng, _, _ = self.resolve_engine_route(
                engine=raw_eng,
                readonly=readonly,
                cfg=cfg,
                explicit_override=explicit_override,
                conversation_id=conversation_id,
            )

        eff = str(effort or "").strip().lower()
        if is_gemini_web_engine(eng):
            mdl = str(model or "").strip()
            if not mdl or mdl.lower() == "auto":
                mdl = cfg["geminiWebModelPolicy"]
            if eff not in VALID_EFFORTS:
                eff = cfg["geminiWebEffortPolicy"]
            return eng, mdl, eff, cfg
        if eng == "copilot_web":
            return eng, normalize_copilot_model(str(model or "").strip() or eff or "deep"), "", cfg
        policy = str(cfg.get(f"{eng}EffortPolicy") or "auto").strip().lower()
        if policy != "auto" and not explicit_override:
            eff = policy
        elif eff not in VALID_EFFORTS:
            eff = "low" if eng == "codex" and readonly else "medium"
        mdl = str(model or cfg.get(f"{eng}Model") or "").strip()
        if eng == "agy" and mdl and not _is_orchestrator_model(mdl) and not _AGY_EFFORT_SUFFIX_RE.search(mdl):
            if eff in AGY_EFFORT_ORDER:
                mdl = f"{mdl}-{eff}"
        return eng, mdl, eff, cfg

    def _format_badge(self, engine: str, model: str, effort: str) -> str:
        if engine == "codex":
            return f"Codex · {effort}"
        if engine == "copilot_web":
            label = copilot_model_label(str(model or "").strip() or effort)
            return f"Copilot Web · {label}" if label else "Copilot Web"
        if is_gemini_web_engine(engine):
            prefix = "Gemini Web 2" if engine == "gemini_web_2" else "Gemini Web"
            parts: list[str] = []
            m_clean = str(model or "").strip()
            e_clean = str(effort or "").strip()
            if m_clean and m_clean.lower() != "auto":
                parts.append(m_clean)
            if e_clean and (e_clean.lower() != "auto" or not parts):
                parts.append(e_clean)
            return f"{prefix} · {' · '.join(parts)}" if parts else prefix
        short_model = model or "AGY"
        for prefix in ("gemini-4-", "gemini-3.8-", "gemini-3."):
            if short_model.lower().startswith(prefix):
                short_model = short_model[len(prefix):]
                break
        if _is_orchestrator_model(model):
            return f"AGY · {short_model}"
        return f"AGY · {short_model} ({effort})"

    async def start_job(
        self,
        *,
        project_id: str,
        project_root: Path,
        prompt: str,
        engine: str = "auto",
        readonly: bool = True,
        effort: str = "",
        model: str = "",
        conversation_id: str = "",
        target_files: list[str] | None = None,
        anchors: list[dict[str, Any]] | None = None,
        relay_context: str = "",
        moderator_take: str = "",
        verify_cmds: list[str] | None = None,
        timeout_sec: int | None = None,
        wait_sec: int | None = None,
        explicit_override: bool = False,
        session_policy: str = "auto",
        cp_store: CheckpointStore | None = None,
        connection_id: str = "",
        _resolved_params: tuple[str, str, str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if not str(prompt or "").strip():
            raise ValueError("prompt cannot be empty.")
        return await run_start_job(
            self,
            project_id=project_id,
            project_root=project_root,
            prompt=prompt,
            engine=engine,
            readonly=readonly,
            effort=effort,
            model=model,
            conversation_id=conversation_id,
            target_files=target_files,
            anchors=anchors,
            relay_context=relay_context,
            moderator_take=moderator_take,
            verify_cmds=verify_cmds,
            timeout_sec=timeout_sec,
            wait_sec=wait_sec,
            explicit_override=explicit_override,
            session_policy=session_policy,
            cp_store=cp_store,
            connection_id=connection_id,
            _resolved_params=_resolved_params,
        )

    async def _capture_post_run_quota(self, engine: str) -> dict[str, Any] | None:
        return await self._quota_models.capture_post_run_quota(engine)

    def _persist_usage_record(self, job: dict[str, Any], *, assistant_text: str = "") -> None:
        """Best-effort persistence of per-job token usage and remaining quota into control.sqlite3."""
        try:
            ctrl_path = self.state / "control.sqlite3"
            if not ctrl_path.parent.is_dir():
                return
            from ...control_store import get_store

            get_store(ctrl_path).record_engine_usage(
                {
                    "jobId": job.get("jobId"),
                    "startedTs": job.get("createdTs") or time.time(),
                    "finishedTs": job.get("finishedTs") or time.time(),
                    "projectId": job.get("projectId") or "",
                    "engine": job.get("engine") or "",
                    "model": job.get("model") or "",
                    "effort": job.get("effort") or "",
                    "readonly": bool(job.get("readonly", True)),
                    "status": job.get("status") or "completed",
                    "tokenUsage": job.get("tokenUsage"),
                    "quotaAfter": job.get("quotaAfter"),
                    "threadId": job.get("threadId") or "",
                    "summaryPreview": str(job.get("digest") or "")[:24000],
                    "promptPreview": str(job.get("promptPreview") or "")[:16000],
                    "fullLogPath": str(job.get("fullLogPath") or "")[:500],
                    "assistantPreview": _clean_hud_text(assistant_text),
                    "changedFiles": job.get("changedFiles") or [],
                    "promptUiSummary": job.get("promptUiSummary") or "",
                    "promptUiSummaryModel": job.get("promptUiSummaryModel") or "",
                    "promptUiSummaryStatus": job.get("promptUiSummaryStatus") or "",
                    "takeUiSummary": job.get("takeUiSummary") or "",
                    "takeUiSummaryModel": job.get("takeUiSummaryModel") or "",
                    "takeUiSummaryStatus": job.get("takeUiSummaryStatus") or "",
                }
            )
        except Exception:
            pass

    def _update_usage_quota_after(self, job_id: str, quota_after: dict[str, Any] | None) -> bool:
        """Best-effort update of only `quota_after_json` for an existing engine_usage_records row."""
        jid = str(job_id or "").strip()
        if not jid or not isinstance(quota_after, dict):
            return False
        try:
            ctrl_path = self.state / "control.sqlite3"
            if not ctrl_path.is_file():
                return False
            from ...control_store import get_store

            quota_json = json.dumps(quota_after, ensure_ascii=False)
            store = get_store(ctrl_path)
            with store.tx() as db:
                updated = db.execute(
                    "UPDATE engine_usage_records SET quota_after_json=? WHERE job_id=?",
                    (quota_json, jid),
                ).rowcount > 0
                if updated:
                    store._bump_state_meta(db)
                return updated
        except Exception:
            return False

    def _start_hud_worker(self, work) -> None:
        self._hud.start_worker(work)

    async def _summarize_hud_text(
        self, job: dict[str, Any], text: str, *, is_prompt: bool = False, is_take: bool = False,
    ) -> None:
        await self._hud.summarize_text(job, text, is_prompt=is_prompt, is_take=is_take)

    async def _get_hud_prompt_summary(self, text: str, digest: str) -> tuple[str, str]:
        return await self._hud.get_prompt_summary(text, digest)

    def _hud_title_turn_id(self) -> str:
        return self._hud.title_turn_id()

    async def _generate_hud_title(
        self, job: dict[str, Any], prompt: str, assistant_text: str, turn_id: str, *, scope: tuple[str, str],
    ) -> None:
        await self._hud.generate_title(job, prompt, assistant_text, turn_id, scope=scope)

    async def _get_cached_hud_text(
        self, text: str, digest: str, instruction: str, *, feature: str,
    ) -> tuple[str, str]:
        return await self._hud.get_cached_text(text, digest, instruction, feature=feature)

    async def _generate_hud_text(
        self, text: str, instruction: str, *, feature: str, expected_model: str | None = None,
    ) -> tuple[str, str]:
        return await self._hud.generate_text(text, instruction, feature=feature, expected_model=expected_model)

    async def _run_verify_cmd(
        self,
        cwd: Path,
        cmd: str,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> tuple[int, str]:
        return await run_verify_cmd(cwd, cmd, cancel_event=cancel_event)

    async def _run_verify_cmds(
        self,
        cwd: Path,
        cmds: list[str],
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> tuple[int, str]:
        return await run_verify_cmds(self, cwd, cmds, cancel_event=cancel_event)

    def _build_l0_digest(
        self,
        *,
        job: dict[str, Any],
        assistant_text: str,
        diff_info: dict[str, Any],
        verify_summary: str,
    ) -> str:
        return build_l0_digest(
            state_dir=self.state,
            job=job,
            assistant_text=assistant_text,
            diff_info=diff_info,
            verify_summary=verify_summary,
        )

    async def close(self) -> None:
        for ev in list(self._cancel_events.values()):
            ev.set()
        # Let both adapters finish interruption and checkpoint cleanup before closing shared RPC.
        workers = [task for task in self._workers if task.get_loop() is asyncio.get_running_loop()
                   and task is not asyncio.current_task()]
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        await self._hud.cancel_workers()
        await self.codex.close()
        try:
            await close_gemini_web_driver()
        except Exception:
            pass


_MANAGER_CACHE: dict[str, MultiEngineManager] = {}
_MANAGER_CACHE_LOCK = threading.Lock()


def get_multi_engine_manager(directory: Path | None = None) -> MultiEngineManager:
    base = (directory if directory is not None else state_dir()).resolve()
    key = str(base)
    with _MANAGER_CACHE_LOCK:
        mgr = _MANAGER_CACHE.get(key)
        if mgr is None:
            mgr = MultiEngineManager(base)
            _MANAGER_CACHE[key] = mgr
    return mgr
