from __future__ import annotations
from collections import OrderedDict
from concurrent.futures import Future
import hashlib
import stat
from .. import ai_reviewer
from .. import config as token_config
from ..config import is_token_saving_enabled
from ..raw_log import RawLog, current_log, read_tail
from .common import *  # noqa
from .common import (_ANSI_RE,_CFG_LOCK,_CODEX_DISABLE_NON_CODE_PLUGINS,_EFFORT_SCALE,_FINDING_LINE_RE,_POWERSHELL_SYNTAX_RE,_facade_attr,_get_write_lock,_now_iso,_utf8_env)
from .agy_runner import (
    _AGY_EFFORT_SUFFIX_RE,
    _fetch_agy_models_official,
    _is_orchestrator_model,
    run_agy_headless,
)
from .codex_rpc import CodexRpcClient
from .gemini_web_runner import (
    close_gemini_web_driver,
    get_gemini_web_status,
    run_gemini_web_consult,
)
from .runtime import _terminate_subprocess_tree
from .session_router import SessionRouteDecision, decide_session_route
from .usage import TurnUsage, _compute_codex_usage_delta

VALID_SESSION_POLICIES = {"auto", "resume", "fresh_with_handoff", "fresh_clean"}
from .config import get_multi_engine_config,save_multi_engine_config
from .delegate_guard import (
    HANDOFF_DIGEST_MAX_CHARS,
    SESSION_READ_FILES_CAP,
    evaluate_delegate_guard,
    format_pilot_guard_watermark,
    resolve_effective_files,
)
from .delegate_review import (
    _EFFORT_RANK,
    is_high_risk_task,
    review_delegate_request,
    verify_missing_paths,
)
from .progress_watchdog import (
    ProgressLeaseWatchdog,
    TripDecision,
    extract_total_input_tokens,
    format_budget_hint,
    format_efficiency_summary_line,
)
from .git_baseline import MAX_FLASH_DIFF_CHARS, capture_baselines, collect_changes
from .prompt_hygiene import (_compact_raw_log,_compute_agy_usage_delta,_distill_readonly_text,_inline_anchor_slices,_normalize_token_usage,_resolve_cli_binary,_resolve_supported_effort,build_hygiene_prefix,probe_local_env)
from .quota import _fetch_agy_quota_official, _parse_codex_quota_payload
from .digest import (
    _MAX_DIFF_DIGEST_CHARS,
    _digest_header,
    _distill_diff_with_flash,
    _log_footer,
    build_l0_digest,
    compact_digest,
    expand_digest,
    preview_delta,
)
from .hud_summarizer import (
    _GEMINI_TAKE_BLOCK,
    _HUD_TEXT_CACHE_SIZE,
    _HUD_TITLE_QUOTES,
    HudSummarizer,
    _clean_hud_text,
)
from .quota_models import _MODEL_PROBE_TIMEOUT, QuotaModelsManager
from .session_store import SessionStore
# ---------------------------------------------------------------------------
# Unified Multi-Engine Orchestrator & Job Manager
# ---------------------------------------------------------------------------


def _merge_replay_usage(
    prior: dict[str, Any] | None,
    current: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Combine token usage across readonly fallback retries without dropping prior-attempt counts."""
    p = prior if isinstance(prior, dict) and prior else None
    c = current if isinstance(current, dict) and current else None
    if p is None and c is None:
        return None
    if p is None:
        return dict(c)  # type: ignore[arg-type]
    if c is None:
        return dict(p)

    def _n(d: dict[str, Any], key: str) -> int:
        v = d.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return max(0, int(round(float(v))))
        return 0

    inp = _n(p, "inputTokens") + _n(c, "inputTokens")
    cached = _n(p, "cachedInputTokens") + _n(c, "cachedInputTokens")
    out = _n(p, "outputTokens") + _n(c, "outputTokens")
    reasoning = (
        (_n(p, "reasoningTokens") or _n(p, "reasoningOutputTokens"))
        + (_n(c, "reasoningTokens") or _n(c, "reasoningOutputTokens"))
    )
    total = _n(p, "totalTokens") + _n(c, "totalTokens")

    def _is_disjoint(d: dict[str, Any]) -> bool:
        di = _n(d, "inputTokens")
        dc = _n(d, "cachedInputTokens")
        if dc > di:
            return True
        pct = d.get("cacheHitPct")
        if isinstance(pct, (int, float)) and not isinstance(pct, bool) and di > 0 and dc > 0:
            inc_err = abs((dc / di) * 100.0 - float(pct))
            disj_err = abs((dc / (di + dc)) * 100.0 - float(pct))
            return disj_err + 0.2 < inc_err
        return False

    disjoint = _is_disjoint(p) or _is_disjoint(c) or (cached > inp)
    if total == 0 and (inp or cached or out or reasoning):
        total = ((inp + cached) if disjoint else inp) + out + reasoning
    denom = (inp + cached) if disjoint else inp
    cache_hit_pct = min(100.0, round((cached / denom) * 100.0, 1)) if denom > 0 else None
    merged: dict[str, Any] = {
        "inputTokens": inp,
        "cachedInputTokens": cached,
        "outputTokens": out,
        "reasoningTokens": reasoning,
        "totalTokens": total,
        "cacheHitPct": cache_hit_pct,
    }
    if p.get("includesPriorMissingTurn") or c.get("includesPriorMissingTurn"):
        merged["includesPriorMissingTurn"] = True
    return merged


class MultiEngineManager:
    """Manages Codex RPC client, AGY headless jobs, quota cache, and L0 digests."""

    def __init__(self, state: Path) -> None:
        self.state = state.resolve()
        self.codex = CodexRpcClient()
        self._jobs: dict[str, dict[str, Any]] = {}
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

    def _sessions_path(self) -> Path:
        return self._session_store.sessions_path()

    def _load_sessions_index(self) -> dict[str, dict[str, Any]]:
        return self._session_store.load_sessions_index()

    def _save_session_entry(self, conv_id: str, entry: dict[str, Any]) -> None:
        self._session_store.save_session_entry(conv_id, entry)

    def _get_session_entry(self, conv_id: str) -> dict[str, Any] | None:
        return self._session_store.get_session_entry(conv_id)

    def _cooldown_path(self) -> Path:
        return self._session_store.cooldown_path()

    def _load_cooldowns(self) -> dict[str, dict[str, Any]]:
        return self._session_store.load_cooldowns()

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
                "uiSummary": j.get("uiSummary") or "",
                "uiSummaryModel": j.get("uiSummaryModel") or "",
                "uiSummaryStatus": j.get("uiSummaryStatus") or "",
                "promptUiSummary": j.get("promptUiSummary") or "",
                "promptUiSummaryModel": j.get("promptUiSummaryModel") or "",
                "promptUiSummaryStatus": j.get("promptUiSummaryStatus") or "",
                "takeUiSummary": j.get("takeUiSummary") or "",
                "takeUiSummaryModel": j.get("takeUiSummaryModel") or "",
                "takeUiSummaryStatus": j.get("takeUiSummaryStatus") or "",
                "uiTitle": j.get("uiTitle") or "",
                "uiTitleModel": j.get("uiTitleModel") or "",
                "uiTitleStatus": j.get("uiTitleStatus") or "",
            }
            for j in visible
        ]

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
    ) -> dict[str, Any]:
        return self._quota_models.merge_quota_snapshot(base, cfg=cfg, codex_res=codex_res, agy_res=agy_res)

    async def get_dual_quota(self, *, force: bool = False, engine: str | None = None) -> dict[str, Any]:
        return await self._quota_models.get_dual_quota(force=force, engine=engine)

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

    def _resolve_params(
        self,
        *,
        engine: str,
        readonly: bool,
        effort: str,
        model: str,
        explicit_override: bool,
    ) -> tuple[str, str, str, dict[str, Any]]:
        cfg = get_multi_engine_config(self.state)
        eng = str(engine or "codex").strip().lower()
        if eng == "gemini_web" and not cfg.get("geminiWebEnabled", True):
            raise ValueError("Gemini Web 引擎已在设置中关闭")
        if cfg["mode"] == "off" and not explicit_override:
            raise RuntimeError("多模型协作当前处于「关闭」档位。如需本次强制调用，请在调用时标明用户显式要求（explicit_override=True）或在控制台切换为「自动」。")

        codex_on = bool(cfg.get("codexEnabled", True))
        agy_on = bool(cfg.get("agyEnabled", True))
        if eng not in VALID_ENGINES:
            eng = "codex"
        if eng == "gemini_web" and not readonly:
            raise ValueError("gemini_web 引擎仅支持只读咨询/审查（agent_consult），不支持直接写盘（agent_delegate）。")
        if not explicit_override and eng != "gemini_web":
            if not codex_on and not agy_on:
                raise RuntimeError("Codex 与 AGY 开关均已关闭，请在控制台启用至少一个引擎，或在对话中显式点名调用。")
            if eng == "agy" and not agy_on:
                eng = "codex"
            elif eng == "codex" and not codex_on:
                eng = "agy"

        eff = str(effort or "").strip().lower()
        if eng == "gemini_web":
            mdl = str(model or "").strip()
            if not mdl or mdl.lower() == "auto":
                mdl = cfg["geminiWebModelPolicy"]
            if eff not in ("low", "medium", "high", "xhigh", "max", "ultra"):
                eff = cfg["geminiWebEffortPolicy"]
            return eng, mdl, eff, cfg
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
        if engine == "gemini_web":
            return f"Gemini Web · {effort}"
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
        engine: str = "codex",
        readonly: bool = True,
        effort: str = "",
        model: str = "",
        conversation_id: str = "",
        target_files: list[str] | None = None,
        anchors: list[dict[str, Any]] | None = None,
        relay_context: str = "",
        moderator_take: str = "",
        verify_cmd: str = "",
        verify_cmds: list[str] | None = None,
        timeout_sec: int | None = None,
        wait_sec: int | None = None,
        explicit_override: bool = False,
        session_policy: str = "auto",
        cp_store: CheckpointStore | None = None,
        connection_id: str = "",
        _resolved_params: tuple[str, str, str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        norm_session_policy = str(session_policy or "auto").strip().lower()
        if norm_session_policy not in VALID_SESSION_POLICIES:
            norm_session_policy = "auto"
        eng, mdl, eff, cfg = _resolved_params or self._resolve_params(
            engine=engine,
            readonly=readonly,
            effort=effort,
            model=model,
            explicit_override=explicit_override,
        )
        if not explicit_override:
            cd_msg = self._check_cooldown(eng)
            if cd_msg:
                raise RuntimeError(cd_msg)

        if eng == "codex":
            cached_codex_models: list[dict[str, Any]] = []
            if self._models_cache is not None and isinstance(self._models_cache[1], dict):
                cached_codex_models = list(self._models_cache[1].get("codexModels") or [])
            eff = _resolve_supported_effort(eff, mdl, cached_codex_models)

        # Bind session resumption strictly to (connection_id, project_root, engine) + model guard
        effective_conv_id = str(conversation_id or "").strip()
        project_root_key = str(Path(project_root).resolve())
        norm_cid = str(connection_id or "").strip()
        prev_sess = None
        prompt_notes: list[str] = []
        if effective_conv_id:
            prev_sess = self._get_session_entry(effective_conv_id)
            if not isinstance(prev_sess, dict):
                effective_conv_id = ""
                prompt_notes.append("传入的会话 ID 无归属记录，已自动新开会话。")
            else:
                prev_eng = str(prev_sess.get("engine") or "").strip().lower()
                prev_root = str(prev_sess.get("projectRoot") or "").strip()
                prev_cid = str(prev_sess.get("connectionId") or "").strip()
                cid_mismatch = bool((norm_cid or prev_cid) and prev_cid != norm_cid)
                if prev_eng != eng or not prev_root or prev_root != project_root_key or cid_mismatch:
                    effective_conv_id = ""
                    prompt_notes.append("传入的会话 ID 与当前连接/项目/引擎归属不匹配，已自动新开会话。")
                elif eng != "gemini_web" and mdl and prev_sess.get("model") and prev_sess["model"] != mdl:
                    effective_conv_id = ""
                    prompt_notes.append(f"模型已从 {prev_sess['model']} 切换为 {mdl}，已自动新开会话。")
        # Phase 3: telemetry-driven session routing & handoff rotation
        route_tracked = (
            resolve_effective_files(
                prompt=str(prompt or ""),
                project_root=project_root,
                target_files=target_files,
                anchors=anchors,
            )
            if (effective_conv_id and norm_session_policy == "auto" and eng != "gemini_web")
            else []
        )
        session_route: SessionRouteDecision = decide_session_route(
            policy=norm_session_policy,
            engine=eng,
            prev_sess=prev_sess if effective_conv_id else None,
            conv_id=effective_conv_id,
            project_root=project_root,
            tracked_files=route_tracked,
        )
        handoff_source_sess = prev_sess if (session_route.action == "fresh_with_handoff" and isinstance(prev_sess, dict)) else None
        effective_conv_id = session_route.effective_conv_id
        if session_route.note:
            prompt_notes.append(session_route.note)
        usage = TurnUsage(eng, prev_sess if effective_conv_id else None)

        quotas_5h = self._get_latest_5h_quotas()
        quota_before_5h = quotas_5h.get(eng)
        quota_facts = {"codex5h": quotas_5h.get("codex"), "agy5h": quotas_5h.get("agy")}
        auto_outline_block = ""
        tracked_files: list[str] = []
        guard_enabled = bool(cfg.get("delegateGuardrails", True))
        effort_policy = str(
            cfg.get("geminiWebEffortPolicy" if eng == "gemini_web" else f"{eng}EffortPolicy") or "auto"
        ).strip().lower()
        guard_decision = None
        if not readonly and guard_enabled:
            guard_decision = evaluate_delegate_guard(
                engine=eng,
                prompt=str(prompt or ""),
                project_root=project_root,
                target_files=target_files,
                anchors=anchors,
                effort=eff,
                effort_policy=effort_policy,
                prev_sess=prev_sess if effective_conv_id else None,
                effective_conv_id=effective_conv_id,
            )
            eff = guard_decision.effort
            prompt_notes.extend(guard_decision.notes)
            auto_outline_block = guard_decision.auto_outline_block
            tracked_files = guard_decision.effective_files
        else:
            tracked_files = resolve_effective_files(
                prompt=str(prompt or ""),
                project_root=project_root,
                target_files=target_files,
                anchors=anchors,
            )

        low_quota = isinstance(quota_before_5h, (int, float)) and quota_before_5h < 15
        reusing_session = bool(effective_conv_id)
        file_facts_for_check = getattr(guard_decision, "file_facts", {
            "effective_files": tracked_files, "anchor_count": len(anchors or []),
        })
        high_risk = is_high_risk_task(str(prompt or ""), file_facts_for_check)
        eff_rank_pre = _EFFORT_RANK.get(str(eff or "medium").strip().lower(), 2)
        consult_needs_precheck = bool(
            readonly
            and eng != "gemini_web"
            and guard_enabled
            and not explicit_override
            and (eff_rank_pre >= 3 or low_quota or reusing_session or (eff == "medium" and high_risk))
        )
        delegate_needs_precheck = bool(
            not readonly
            and guard_enabled
            and not explicit_override
            and guard_decision is not None
            and (
                not guard_decision.fast_path
                or eff_rank_pre >= 3
                or low_quota
                or reusing_session
                or high_risk
            )
        )
        if delegate_needs_precheck or consult_needs_precheck:
            session_facts_for_check = dict(
                getattr(guard_decision, "session_facts", None)
                or {"requested": bool(conversation_id), "reusing": reusing_session}
            )
            session_facts_for_check.setdefault("requested", bool(conversation_id))
            session_facts_for_check["reusing"] = reusing_session
            if reusing_session and isinstance(prev_sess, dict):
                if "knownFiles" not in session_facts_for_check:
                    session_facts_for_check["knownFiles"] = list(prev_sess.get("readFiles") or [])
                turns_val = prev_sess.get("turnCount")
                if isinstance(turns_val, int) and turns_val >= 0:
                    session_facts_for_check["turns"] = turns_val
                last_usage = prev_sess.get("lastUsage") if isinstance(prev_sess.get("lastUsage"), dict) else {}
                cum_usage = (
                    prev_sess.get("lastCumulativeUsage")
                    if isinstance(prev_sess.get("lastCumulativeUsage"), dict)
                    else {}
                )
                cum_total_in = extract_total_input_tokens(cum_usage) if cum_usage else 0
                total_inp = (
                    cum_total_in
                    if cum_total_in > 0
                    else prev_sess.get("turnConsumedInputTokens")
                )
                if isinstance(total_inp, int) and total_inp >= 0:
                    session_facts_for_check["totalInputTokens"] = total_inp
                cache_pct = last_usage.get("cacheHitPct")
                if not isinstance(cache_pct, (int, float)):
                    cache_pct = cum_usage.get("cacheHitPct")
                if isinstance(cache_pct, (int, float)):
                    session_facts_for_check["cacheHitPct"] = round(float(cache_pct), 1)
            root_path = Path(project_root) if project_root else None
            try:
                review_cfg = ai_reviewer.load_review_config(self.state)
                shared_timeout = float(review_cfg.get("timeoutSeconds") or 12.0)
                review = await asyncio.wait_for(
                    asyncio.to_thread(
                        review_delegate_request,
                        state_dir=self.state, engine=eng, prompt=str(prompt or ""),
                        effort=eff, effort_policy=effort_policy, explicit_override=explicit_override,
                        file_facts=file_facts_for_check,
                        session_facts=session_facts_for_check,
                        fast_path=bool(guard_decision.fast_path) if guard_decision is not None else False,
                        readonly=readonly, guard_enabled=guard_enabled,
                        quota_facts=quota_facts,
                        project_root=root_path,
                    ),
                    timeout=shared_timeout + 1.0,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                review = None
            if review and review.get("used"):
                decision = review["decision"]
                reason = review["reason"]
                rec_eng = review.get("recommendedEngine")
                should_fresh = bool(review.get("shouldFreshSession"))
                split_advice = str(review.get("splitAdvice") or "").strip()
                suggestion = review["effortSuggestion"]
                confidence = str(review.get("confidence") or "medium").strip().lower()
                risk_note = str(review.get("riskNote") or "").strip()
                rework_warn = bool(review.get("reworkUpgradeWarn"))
                elapsed_ms = int(review.get("elapsedMs") or 0)

                if decision == "block":
                    verified_missing = verify_missing_paths(review.get("missingPaths") or [], root_path)
                    if verified_missing:
                        raise ValueError(f"[Delegate Precheck] {reason or '目标文件不存在'}")
                    decision = "warn"

                eff_norm = str(eff or "medium").strip().lower()
                eff_rank = _EFFORT_RANK.get(eff_norm, 2)
                sugg_rank = _EFFORT_RANK.get(suggestion, 99) if suggestion else 99
                is_downgrade = bool(suggestion and sugg_rank < eff_rank)

                # Condition-based advisory pause (max 1 pause before launching Codex/AGY):
                # 1) Concrete high-confidence cost-saving opportunity or overwrite mismatch
                # 2) Narrow rework warning on readonly=False & effort=="low"
                # Note: should_fresh is non-blocking advisory (handled as note, not hard pause).
                should_pause = (
                    (rec_eng in ("agy", "codex") and rec_eng != eng and low_quota)
                    or (confidence == "high" and rec_eng in ("gemini_web", "gemini_direct"))
                    or (confidence == "high" and is_downgrade)
                    or (not readonly and eff_norm == "low" and rework_warn)
                    or bool(review.get("newVsExistingMismatch"))
                )
                if should_pause and not explicit_override:
                    parts = [
                        f"[Pre-flight Cost Audit | {elapsed_ms}ms] "
                        f"{reason or '检测到可省额度优化或低档返工风险，已暂缓启动子模型（未消耗额度）。'}"
                    ]
                    if rec_eng and rec_eng != eng:
                        parts.append(f"建议引擎={rec_eng}")
                    if suggestion:
                        parts.append(f"建议档位={suggestion}")
                    if should_fresh and reusing_session:
                        parts.append("建议新开会话（勿复用旧 conversation_id）")
                    if split_advice:
                        parts.append(f"拆批/写审建议={split_advice}")
                    if risk_note:
                        parts.append(f"风险提示={risk_note}")
                    parts.append(f"置信度={confidence}")
                    parts.append("如确认按原参数执行，请传 explicit_override=true 直接放行。")
                    raise ValueError(" | ".join(parts))

                if decision == "warn" and reason:
                    prompt_notes.append(f"[Delegate Precheck | {elapsed_ms}ms] {reason}")
                elif not (should_fresh and reusing_session):
                    prompt_notes.append(f"[Delegate Precheck | {elapsed_ms}ms] 审计通过")
                if should_fresh and reusing_session:
                    prompt_notes.append(f"[Delegate Precheck | {elapsed_ms}ms] 建议后续新开会话以节省额度（本次继续放行）")
                # Iron Law: strictly downward-only clamping (high confidence pauses above; medium clamps silently; low never clamps).
                if effort_policy == "auto" and not explicit_override and is_downgrade and confidence == "medium":
                    eff = (
                        _resolve_supported_effort(suggestion, mdl, cached_codex_models)
                        if eng == "codex"
                        else suggestion
                    )
                    if eng == "agy" and mdl and _AGY_EFFORT_SUFFIX_RE.search(mdl):
                        mdl = _AGY_EFFORT_SUFFIX_RE.sub(f"-{eff}", mdl)

        norm_verify_cmds: list[str] = []
        if verify_cmds:
            norm_verify_cmds = [str(c).strip() for c in verify_cmds if str(c).strip()]
        elif verify_cmd and str(verify_cmd).strip():
            norm_verify_cmds = [str(verify_cmd).strip()]

        t_sec = max(0, int(timeout_sec or DEFAULT_TURN_TIMEOUT_SEC))
        grace = max(5, min(40, int(wait_sec if wait_sec is not None else cfg["syncGraceSec"])))
        badge = self._format_badge(eng, mdl, eff)
        job_id = f"me_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        cancel_ev = asyncio.Event()
        done_ev = asyncio.Event()

        compact_prompt = bool(cfg.get("promptHygiene", False))
        inject_repo_map = bool(cfg.get("injectRepoMap", True))
        retry_limit_raw = str(cfg.get("maxAutoRetryRounds") or DEFAULT_CONFIG["maxAutoRetryRounds"]).strip().lower()
        prev_turns = int((prev_sess or {}).get("turnCount") or 0) if effective_conv_id else 0
        current_turn = prev_turns + 1
        pre_lineage_src = (
            prev_sess
            if (effective_conv_id and isinstance(prev_sess, dict))
            else handoff_source_sess
        )
        if isinstance(pre_lineage_src, dict):
            if "lineageRetryRound" in pre_lineage_src:
                prev_retry_base = int(pre_lineage_src.get("lineageRetryRound") or 0)
            elif not pre_lineage_src.get("readonly"):
                prev_retry_base = max(0, int(pre_lineage_src.get("turnCount") or 0) - 1)
            else:
                prev_retry_base = 0
            if "lineageDiscussRound" in pre_lineage_src:
                prev_discuss_base = int(pre_lineage_src.get("lineageDiscussRound") or 0)
            elif pre_lineage_src.get("readonly"):
                prev_discuss_base = int(pre_lineage_src.get("turnCount") or 0)
            else:
                prev_discuss_base = 0
        else:
            prev_retry_base = 0
            prev_discuss_base = 0
        relay_clean = str(relay_context or "").strip()
        take_clean = str(moderator_take or "").strip()
        if not readonly:
            retry_round = (prev_retry_base + 1) if isinstance(pre_lineage_src, dict) else 0
            discuss_round = prev_discuss_base
        else:
            retry_round = prev_retry_base
            if isinstance(pre_lineage_src, dict):
                discuss_round = prev_discuss_base + 1
            else:
                discuss_round = 2 if relay_clean else 1
        if not readonly and retry_round > 0:
            if retry_limit_raw == "unlimited":
                prompt_notes.append(f"自动回传修复进度：第 {retry_round} 轮（上限：无限）")
            else:
                try:
                    limit_n = max(1, int(retry_limit_raw))
                except (TypeError, ValueError):
                    limit_n = int(DEFAULT_CONFIG["maxAutoRetryRounds"])
                if retry_round >= limit_n:
                    prompt_notes.append(
                        f"自动回传修复进度：{retry_round}/{limit_n}（已达上限，如验证仍未通过请停止自动回传并向用户汇报实测）"
                    )
                else:
                    prompt_notes.append(f"自动回传修复进度：{retry_round}/{limit_n}")
        elif readonly and (effective_conv_id or handoff_source_sess is not None or relay_clean):
            if retry_limit_raw == "unlimited":
                prompt_notes.append(f"多模型讨论进度：第 {discuss_round} 轮（上限：无限）")
            else:
                try:
                    limit_n = max(1, int(retry_limit_raw))
                except (TypeError, ValueError):
                    limit_n = int(DEFAULT_CONFIG["maxAutoRetryRounds"])
                if discuss_round >= limit_n:
                    prompt_notes.append(
                        f"多模型讨论进度：{discuss_round}/{limit_n}（已达上限，请直接拍板或收敛 2 个核心方案交由用户决定）"
                    )
                else:
                    prompt_notes.append(f"多模型讨论进度：{discuss_round}/{limit_n}")
        prompt_max_chars = PROMPT_MAX_CHARS if compact_prompt else 120_000
        prompt_warn_chars = PROMPT_WARN_CHARS if compact_prompt else 80_000
        visible_prompt = str(prompt or "").strip()

        def _build_prompt() -> str:
            prefix = build_hygiene_prefix(
                readonly=readonly,
                has_verify_cmd=bool(norm_verify_cmds and not readonly),
                target_files=target_files,
                anchors=anchors,
                verify_cmds=norm_verify_cmds if not readonly else None,
                engine=eng,
                is_followup=bool(effective_conv_id),
                project_root=project_root,
                compact_prompt=compact_prompt,
                inject_repo_map=inject_repo_map,
                project_name=project_id,
            )
            body = visible_prompt
            if eng == "gemini_web" and re.match(r"^@gemini[ \t]+bridge(?=$|\s|[:：,-])", prefix, re.IGNORECASE):
                body = re.sub(
                    r"^\s*@gemini[ \t]+bridge(?=$|\s|[:：,-])(?:[ \t]*[:：,-])?[ \t]*(?:\r?\n)*",
                    "",
                    body,
                    count=1,
                    flags=re.IGNORECASE,
                )
            if session_route.handoff_block:
                body = f"{session_route.handoff_block}\n\n{body}"
            if readonly and relay_clean:
                body = (
                    f"{body}\n\n"
                    "[三方讨论互评上下文（仅供你参考并回应分歧点，回复时无需复述原文）]\n"
                    f"{relay_clean}"
                )
            if auto_outline_block and eng != "gemini_web":
                prefix = prefix.rstrip() + "\n" + auto_outline_block + "\n\n"
            if guard_enabled and eng != "gemini_web":
                prefix = prefix.rstrip() + "\n" + format_budget_hint(tracked_files) + "\n\n"
            full_prompt = prefix + body
            if eng != "gemini_web" and readonly and anchors and len(full_prompt) < prompt_max_chars:
                full_prompt = _inline_anchor_slices(full_prompt, anchors, project_root, max_chars=prompt_max_chars)
            return full_prompt

        full_prompt = await asyncio.to_thread(_build_prompt)
        if len(full_prompt) > prompt_max_chars:
            raise ValueError(
                f"Prompt 长度（{len(full_prompt)} 字符）超过上限 {prompt_max_chars} 字符，已本地拦截；请精简描述并改传 anchors 文件行号。"
            )
        if len(full_prompt) > prompt_warn_chars:
            prompt_notes.append(f"本次 Prompt 较长（{len(full_prompt)} 字符），建议下次改传 anchors 以减少输入 Token。")

        job: dict[str, Any] = {
            "jobId": job_id,
            "engine": eng,
            "model": mdl,
            "effort": eff,
            "readonly": readonly,
            "badge": badge,
            "projectId": project_id,
            "status": "running",
            "progress": f"[{badge}] 启动中...",
            "createdAt": _now_iso(),
            "createdTs": time.time(),
            "finishedAt": "",
            "finishedTs": 0.0,
            "threadId": effective_conv_id,
            "changedFiles": [],
            "checkpointId": "",
            "promptPreview": (
                f"[[GEMINI_TAKE]]\n{take_clean[:4000]}\n[[/GEMINI_TAKE]]\n{visible_prompt}"[:16000]
                if (readonly and take_clean)
                else visible_prompt[:16000]
            ),
            "digest": "",
            "fullLogPath": "",
            "verifyExitCode": None,
            "tokenUsage": None,
            "quotaAfter": None,
            "error": "",
            "notes": prompt_notes,
            "lastEventTs": time.time(),
            "stderrTail": [],
            "idleRetried": False,
            "sessionPolicy": norm_session_policy,
            "sessionRoute": {
                "action": session_route.action,
                "rotatedFrom": session_route.rotated_from,
                "reasons": list(session_route.reasons),
                "staleFiles": list(session_route.stale_files),
            },
        }
        self._jobs[job_id] = job
        self._cancel_events[job_id] = cancel_ev
        self._done_events[job_id] = done_ev
        self._prune_jobs()
        self._start_hud_worker(self._summarize_hud_text(job, visible_prompt, is_prompt=True))
        if readonly and take_clean:
            self._start_hud_worker(self._summarize_hud_text(job, take_clean, is_take=True))

        active_watchdog: ProgressLeaseWatchdog | None = None
        trip_decision: TripDecision | None = None

        def _handle_watchdog_trip(dec: TripDecision) -> None:
            nonlocal trip_decision
            if not dec.tripped or trip_decision is not None:
                return
            trip_decision = dec
            cancel_ev.set()
            job["progress"] = f"[{badge}] 熔断中止: {dec.reason}"
            job["notes"].append(
                f"[Progress-Lease 熔断:{dec.reason}] {dec.detail}（已保留现场改动与 Checkpoint，未自动回滚）"
            )

        def _on_progress(msg: str) -> None:
            job["progress"] = f"[{badge}] {msg}"
            job["lastEventTs"] = time.time()
            if active_watchdog is not None and not cancel_ev.is_set():
                dec = active_watchdog.observe_progress_message(msg, project_root=project_root)
                if dec.tripped:
                    _handle_watchdog_trip(dec)

        cumulative = None
        replay_prior_usage: dict[str, Any] | None = None

        def _on_cumulative_usage(raw):
            nonlocal cumulative
            cumulative = raw

        def _on_token_usage(raw_usage: Any) -> None:
            cur_usage = usage.update(raw_usage, cumulative)
            merged_usage = _merge_replay_usage(replay_prior_usage, cur_usage)
            job["tokenUsage"] = merged_usage
            job["lastEventTs"] = time.time()
            if active_watchdog is not None and not cancel_ev.is_set() and isinstance(merged_usage, dict):
                raw_cached = int(merged_usage.get("cachedInputTokens") or 0)
                total_in = extract_total_input_tokens(merged_usage)
                dec, warn_note = active_watchdog.record_token_usage(
                    total_in,
                    cached_input_tokens=raw_cached,
                    readonly=readonly,
                )
                if warn_note:
                    job["notes"].append(warn_note)
                if dec.tripped:
                    _handle_watchdog_trip(dec)

        def _on_stderr(lines):
            job["stderrTail"] = lines

        def _on_tool_result(evt: dict[str, Any]) -> None:
            if active_watchdog is None or cancel_ev.is_set() or evt.get("kind") != "command":
                return
            if evt.get("exitCode") is None:
                return
            dec = active_watchdog.record_command_result(
                evt["exitCode"], evt.get("output", ""), command=evt.get("command", ""),
            )
            if dec.tripped:
                _handle_watchdog_trip(dec)

        observed_read_meta: dict[str, dict[str, Any]] = {}

        def _on_file_read(evt: dict[str, Any]) -> None:
            raw_path = str((evt or {}).get("path") or "").strip()
            if not raw_path:
                return
            try:
                p = Path(raw_path)
                root_p = Path(project_root_key)
                if not p.is_absolute():
                    p = root_p / p
                resolved = p.resolve()
                if not CheckpointStore._path_within_root(str(resolved), root_p):
                    return
                rel_path = resolved.relative_to(root_p).as_posix()
                if not rel_path or rel_path == ".":
                    return
                st = os.stat(resolved)
                if not stat.S_ISREG(st.st_mode):
                    return
                observed_read_meta[rel_path] = {
                    "mtimeNs": str(st.st_mtime_ns),
                    "size": int(st.st_size),
                }
            except Exception:
                pass

        def _on_file_changed(evt: dict[str, Any]) -> None:
            if active_watchdog is None or cancel_ev.is_set():
                return
            dec = active_watchdog.record_file_change(evt["path"], content_hash=evt.get("contentHash"))
            if dec.tripped:
                _handle_watchdog_trip(dec)

        def _on_event(_mono_ts: float) -> None:
            job["lastEventTs"] = time.time()

        def _on_text(preview: str) -> None:
            job["liveText"] = preview[-LIVE_PREVIEW_CHARS:]
            job["progress"] = ""
            job["lastEventTs"] = time.time()

        async def _run(session_id, request_prompt):
            options = dict(
                cwd=project_root, prompt=request_prompt, readonly=readonly, model=mdl, effort=eff,
                timeout_sec=t_sec, idle_timeout_sec=DEFAULT_IDLE_TIMEOUT_SEC, cancel_event=cancel_ev,
                on_progress=_on_progress, on_token_usage=_on_token_usage, on_event=_on_event,
                on_tool_result=_on_tool_result, on_file_changed=_on_file_changed,
                on_text=_on_text, on_stderr=_on_stderr, on_cumulative_usage=_on_cumulative_usage,
            )
            if eng == "codex":
                return await self.codex.run_turn(thread_id=session_id, **options)
            if eng == "gemini_web":
                return await run_gemini_web_consult(
                    prompt=request_prompt,
                    routing_prompt=visible_prompt,
                    explicit_model=model,
                    explicit_effort=effort,
                    conversation_id=session_id,
                    timeout_sec=t_sec,
                    config=cfg,
                    cancel_event=cancel_ev,
                    on_progress=_on_progress,
                    on_text=_on_text,
                    on_event=_on_event,
                )
            return await run_agy_headless(conversation_id=session_id, on_file_read=_on_file_read, **options)

        def _persist_session_state(
            tid: str,
            *,
            digest_text: str = "",
            quota_after: dict[str, Any] | None = None,
            changed_files: list[str] | None = None,
            last_status: str = "",
        ) -> None:
            if not tid:
                return
            usage_fields = usage.session_fields()
            is_resumed = bool(effective_conv_id and tid == effective_conv_id and isinstance(prev_sess, dict))
            is_handoff = bool(handoff_source_sess is not None and not is_resumed)
            lineage_src = prev_sess if is_resumed else (handoff_source_sess if is_handoff else None)
            after_key = "codex5h" if eng == "codex" else "agy5h"
            after_5h = (quota_after or {}).get(after_key) if isinstance(quota_after, dict) else None
            if isinstance(quota_before_5h, (int, float)) and isinstance(after_5h, (int, float)):
                last_delta_5h = round(max(0.0, float(quota_before_5h) - float(after_5h)), 2)
            else:
                last_delta_5h = 0.0
            prev_cum = float((prev_sess or {}).get("cumDelta5h") or 0.0) if (effective_conv_id and tid == effective_conv_id) else 0.0
            cum_delta_5h = round(prev_cum + last_delta_5h, 2)

            prev_read = (
                [str(p).replace("\\", "/") for p in ((prev_sess or {}).get("readFiles") or []) if str(p).strip()]
                if (effective_conv_id and tid == effective_conv_id)
                else []
            )
            merged_files: list[str] = []
            seen_f: set[str] = set()
            for p in [*prev_read, *tracked_files, *(changed_files or [])]:
                np = str(p or "").replace("\\", "/").strip()
                if np and np.lower() not in seen_f:
                    seen_f.add(np.lower())
                    merged_files.append(np)
            merged_files = merged_files[-SESSION_READ_FILES_CAP:]

            in_lineage = isinstance(lineage_src, dict)
            lineage_id = (
                str(lineage_src.get("lineageId") or (effective_conv_id if is_resumed else session_route.rotated_from))
                if in_lineage
                else tid
            )
            if in_lineage:
                lineage_retry_round = retry_round
                lineage_discuss_round = discuss_round
            else:
                lineage_retry_round = 0
                lineage_discuss_round = (2 if relay_clean else 1) if readonly else 0
            resume_idle_seconds: float | None = None
            if is_resumed:
                raw_prev_ts = prev_sess.get("updatedTs")
                if isinstance(raw_prev_ts, (int, float)) and not isinstance(raw_prev_ts, bool):
                    resume_idle_seconds = round(max(0.0, float(job["createdTs"]) - float(raw_prev_ts)), 1)

            merged_observed: dict[str, dict[str, Any]] = {}
            if is_resumed and isinstance(prev_sess.get("observedReadFiles"), dict):
                for k, v in prev_sess["observedReadFiles"].items():
                    nk = str(k or "").replace("\\", "/").strip()
                    if nk and isinstance(v, dict):
                        merged_observed[nk] = dict(v)
            for k, v in observed_read_meta.items():
                nk = str(k or "").replace("\\", "/").strip()
                if nk and isinstance(v, dict):
                    merged_observed.pop(nk, None)
                    merged_observed[nk] = dict(v)
            # Refresh mtimeNs/size for files modified/deleted by THIS turn so self-edits don't look externally stale next turn
            root_p_refresh = Path(project_root_key)
            for cf in (changed_files or []):
                ncf = str(cf or "").replace("\\", "/").strip()
                if not ncf:
                    continue
                ncf_low = ncf.lower()
                for existing_k in [k for k in merged_observed if k.lower() == ncf_low]:
                    merged_observed.pop(existing_k, None)
                try:
                    fp_cf = (root_p_refresh / ncf).resolve()
                    if CheckpointStore._path_within_root(str(fp_cf), root_p_refresh):
                        st_cf = os.stat(fp_cf)
                        if stat.S_ISREG(st_cf.st_mode):
                            canon_cf = fp_cf.relative_to(root_p_refresh).as_posix()
                            for existing_k in [k for k in merged_observed if k.lower() == canon_cf.lower()]:
                                merged_observed.pop(existing_k, None)
                            merged_observed[canon_cf] = {
                                "mtimeNs": str(st_cf.st_mtime_ns),
                                "size": int(st_cf.st_size),
                            }
                except OSError:
                    pass
            if len(merged_observed) > SESSION_READ_FILES_CAP:
                keep_keys = list(merged_observed.keys())[-SESSION_READ_FILES_CAP:]
                merged_observed = {k: merged_observed[k] for k in keep_keys}

            self._save_session_entry(tid, {
                "engine": eng, "model": mdl, "readonly": readonly,
                "projectId": project_id, "projectRoot": project_root_key,
                "connectionId": norm_cid, "updatedTs": time.time(),
                "turnCount": current_turn,
                "lastTurnInputTokens": usage_fields["turnConsumedInputTokens"] or 0,
                "lastDelta5h": last_delta_5h,
                "cumDelta5h": cum_delta_5h,
                "lastDigest": str(digest_text or "")[:HANDOFF_DIGEST_MAX_CHARS],
                "readFiles": merged_files,
                "lineageId": lineage_id,
                "lineageRetryRound": lineage_retry_round,
                "lineageDiscussRound": lineage_discuss_round,
                "rotatedFrom": session_route.rotated_from if not is_resumed else "",
                "resumeIdleSeconds": resume_idle_seconds,
                "lastTurnSteps": active_watchdog.steps if active_watchdog is not None else None,
                "lastStatus": last_status,
                "declaredFiles": list(tracked_files),
                "observedReadFiles": merged_observed,
                **usage_fields,
            })

        async def _worker() -> None:
            nonlocal usage, cumulative, replay_prior_usage, active_watchdog, trip_decision
            final_status = "interrupted"
            final_digest = ""
            capture = RawLog(self.state / "cmd_logs")
            log_token = current_log.set(capture)
            write_lock = _get_write_lock(project_root) if not readonly else None
            acquired = False
            baselines = {}
            cp_id: str | None = None
            context = {}
            root = Path(project_root_key)
            diff_info = {"changedFiles": [], "diffSummary": "", "diffTruncated": False}
            verify_summary = ""
            res = {}
            turn_id = ""
            engine_invoked = False
            try:
                turn_id = await asyncio.to_thread(self._hud_title_turn_id)
                if write_lock is not None:
                    acquired = write_lock.acquire(blocking=False)
                    if not acquired:
                        raise RuntimeError("当前工作区已有另一个写盘引擎正在执行，已拦截并发写盘以防文件互相覆盖。请等待上一任务完成或改用只读协同。")
                    if cp_store is not None:
                        context = await asyncio.to_thread(cp_store.active_context)
                    targets = []
                    for f in target_files or tracked_files:
                        raw_f = str(f or "").strip()
                        if not raw_f:
                            continue
                        cand = root / raw_f
                        if not CheckpointStore._path_within_root(str(cand), root):
                            raise PermissionError(
                                f"拒绝越界 target_files 路径 {raw_f!r}：目标文件必须位于当前项目目录内。"
                            )
                        targets.append(cand.resolve())
                    baselines = await asyncio.to_thread(
                        capture_baselines, root, targets, job["notes"], cp_store.root if cp_store else None,
                    )
                    if cp_store is not None and targets:
                        cp_id = await asyncio.to_thread(
                            cp_store.capture, [p for p in targets if cp_store.can_snapshot(p, root)],
                            action=f"{eng}_delegate", project=project_id, **context,
                        )
                        if cp_id:
                            job["checkpointId"] = cp_id

                _on_progress("执行中...")
                session_id = effective_conv_id
                if guard_enabled:
                    active_watchdog = ProgressLeaseWatchdog(
                        declared_targets=tracked_files,
                        error_loop_limit=2 if not readonly else 3,
                    )
                engine_invoked = True
                res = await _run(session_id, full_prompt)
                if res.get("idleTimedOut") and not cancel_ev.is_set():
                    if not readonly:
                        res["error"] = (
                            f"{res.get('error') or '上游连接静默超时'}；"
                            "写盘任务未自动重跑，请检查 git diff 后决定继续或回滚。"
                        )
                    else:
                        job["idleRetried"] = True
                        _on_progress("上游连接静默超时，正在重建连接自动续跑 (1/1)...")
                        session_id = str(res.get("threadId") or session_id).strip()
                        if session_id:
                            try:
                                res = await _run(session_id, (
                                    "The previous upstream connection stalled after tool execution. "
                                    "Continue from the latest tool output and provide your concise final response."
                                ))
                            except Exception:
                                if cancel_ev.is_set():
                                    raise
                                session_id = ""
                        if not session_id:
                            attempt_usage = (
                                usage.update(res.get("tokenUsage"), res.get("cumulativeTokenUsage"))
                                or usage.turn_usage
                                or usage.last
                            )
                            replay_prior_usage = _merge_replay_usage(replay_prior_usage, attempt_usage)
                            usage = TurnUsage(eng, None)
                            cumulative = None
                            observed_read_meta.clear()
                            res = await _run("", full_prompt)
                elif (
                    readonly
                    and eng == "agy"
                    and res.get("errorKind") == "permission_denied"
                    and not cancel_ev.is_set()
                ):
                    job["permissionRetried"] = True
                    _on_progress("AGY 只读模式触发权限拒绝，正在自动纠偏续跑 (1/1)...")
                    denied_note = str(res.get("error") or "headless permission denied").splitlines()[0][:200]
                    session_id = str(res.get("threadId") or session_id).strip()
                    correction_prompt = (
                        f"Your previous tool call was denied in headless read-only mode ({denied_note}). "
                        "Do NOT call any external MCP tool, do NOT run shell/Bash/PowerShell commands, "
                        "and do NOT read any path outside the workspace root. "
                        "Use ONLY already-declared native read-only file/search tools inside the workspace "
                        "to complete the analysis and return your concise final response."
                    )
                    if session_id:
                        try:
                            res = await _run(session_id, correction_prompt)
                        except Exception:
                            if cancel_ev.is_set():
                                raise
                            session_id = ""
                    if not session_id:
                        attempt_usage = (
                            usage.update(res.get("tokenUsage"), res.get("cumulativeTokenUsage"))
                            or usage.turn_usage
                            or usage.last
                        )
                        replay_prior_usage = _merge_replay_usage(replay_prior_usage, attempt_usage)
                        usage = TurnUsage(eng, None)
                        cumulative = None
                        observed_read_meta.clear()
                        res = await _run("", full_prompt + "\n\n" + correction_prompt)

                final_tid = str(res.get("threadId") or session_id)
                job["threadId"] = final_tid
                final_status = str(res.get("status") or "completed")
                job["error"] = str(res.get("error") or "")
                job["errorKind"] = res.get("errorKind") or ""
                if isinstance(res.get("geminiWebMeta"), dict):
                    job["geminiWebMeta"] = res["geminiWebMeta"]
                if res.get("retryAfterSec") is not None:
                    job["retryAfterSec"] = res["retryAfterSec"]
                if trip_decision is not None:
                    final_status = "interrupted"
                    job["errorKind"] = "watchdog_tripped"
                    job["error"] = f"Progress-Lease 熔断（{trip_decision.reason}）：{trip_decision.detail}"
                if isinstance(res.get("stderrTail"), list):
                    job["stderrTail"] = res["stderrTail"][-10:]
                if final_tid and effective_conv_id and final_tid != effective_conv_id:
                    usage = TurnUsage(eng, None)
                cur_usage = usage.update(res.get("tokenUsage"), res.get("cumulativeTokenUsage"))
                job["tokenUsage"] = _merge_replay_usage(replay_prior_usage, cur_usage)
                if usage.total:
                    job["cumulativeTokenUsage"] = usage.total
                if final_tid:
                    _persist_session_state(
                        final_tid,
                        digest_text=str(res.get("assistantText") or ""),
                        last_status=final_status,
                    )

                # Optional local verification command(s) (sequential, short-circuit on failure)
                if norm_verify_cmds and not readonly and final_status == "completed":
                    _on_progress(f"本地验证: {norm_verify_cmds[0][:60]}")
                    v_rc, v_out = await self._run_verify_cmds(project_root, norm_verify_cmds, cancel_event=cancel_ev)
                    if cancel_ev.is_set():
                        final_status = "interrupted"
                    job["verifyExitCode"] = v_rc
                    distill_on = is_token_saving_enabled("engineL0Distill", self.state)
                    verify_spill = (
                        spill_long_output(v_out, "", log_dir=self.state / "cmd_logs", threshold=4000)
                        if v_rc != 0
                        else None
                    )
                    compacted = compact_command_output(
                        v_out,
                        "",
                        exit_code=v_rc,
                        max_chars=1200 if distill_on else 8000,
                        state_directory=self.state,
                        spill_info=verify_spill,
                    )
                    verify_summary = str(compacted.get("summary") or "") if isinstance(compacted, dict) else str(compacted or "")

                if res.get("rawLog"):
                    capture.write(res["rawLog"])
                job["fullLogPath"] = await asyncio.to_thread(capture.finish, 1) or ""

                job["progress"] = f"[{badge}] finalizing"
            except Exception as exc:
                final_status = "failed"
                job["error"] = str(exc) or type(exc).__name__
                job["errorKind"] = "timeout" if isinstance(exc, TimeoutError) else "execution"
                job["progress"] = f"[{badge}] 失败: {str(exc)[:100]}"
                final_digest = f"[{badge}] 执行失败: {job['error']}"
            finally:
                # Finalize the checkpoint after all writes, including verify commands.
                try:
                    current_log.reset(log_token)
                    if not capture.closed:
                        job["fullLogPath"] = capture.finish(1) or ""
                    if capture.failed:
                        job["notes"].append("Raw log capture failed")
                    preimages = []
                    if baselines:
                        try:
                            diff_info, preimages = await asyncio.to_thread(
                                collect_changes, root, baselines, cp_store, job["notes"],
                            )
                            job["changedFiles"] = diff_info["changedFiles"]
                        except Exception as exc:
                            job["notes"].append(f"Git 变更检测失败: {exc}")
                    if cp_store is not None and (cp_id or preimages):
                        cp_id = await asyncio.to_thread(
                            cp_store.finish_delegate, cp_id, preimages, project_root=root,
                            project=project_id, action=f"{eng}_delegate", context=context,
                            started_ts=job["createdTs"],
                        )
                        job["checkpointId"] = cp_id or ""
                except Exception as exc:
                    job.setdefault("notes", []).append(f"记录改后快照哈希失败: {exc}")
                finally:
                    if acquired and write_lock is not None:
                        write_lock.release()
                    try:
                        job["quotaAfter"] = await self._capture_post_run_quota(eng)
                    except (Exception, asyncio.CancelledError):
                        job["quotaAfter"] = None
                    if eng in ("codex", "agy") and (job.get("tokenUsage") or active_watchdog is not None):
                        duration_s = max(0.0, time.time() - float(job.get("createdTs") or time.time()))
                        after_key = "codex5h" if eng == "codex" else "agy5h"
                        after_5h = (
                            (job.get("quotaAfter") or {}).get(after_key)
                            if isinstance(job.get("quotaAfter"), dict)
                            else None
                        )
                        quota_delta_5h = (
                            round(max(0.0, float(quota_before_5h) - float(after_5h)), 2)
                            if isinstance(quota_before_5h, (int, float)) and isinstance(after_5h, (int, float))
                            else None
                        )
                        if active_watchdog is not None:
                            eff_note = active_watchdog.format_efficiency_summary(
                                duration_s=duration_s,
                                token_usage=job.get("tokenUsage"),
                                quota_delta_5h=quota_delta_5h,
                            )
                        else:
                            eff_note = format_efficiency_summary_line(
                                duration_s=duration_s,
                                token_usage=job.get("tokenUsage"),
                                quota_delta_5h=quota_delta_5h,
                            )
                        if eff_note:
                            job["notes"].append(eff_note)
                    if (
                        not readonly
                        and final_status == "completed"
                        and job.get("verifyExitCode") in (None, 0)
                        and job["changedFiles"]
                    ):
                        latest_cfg = get_multi_engine_config(self.state, include_env=False)
                        if latest_cfg.get("geminiWebEnabled", True) and latest_cfg.get("geminiWebClosedLoopReview", True):
                            job["notes"].append(
                                "[闭环审查] 已开启网页端 0 额度闭环审查：请用 gemini_web 盲审本次改动并在修复后同会话复审至无 P0/P1/P2。"
                            )
                    assistant_text = str(res.get("assistantText") or "")
                    if not final_digest or job["changedFiles"]:
                        try:
                            changed = job["changedFiles"]
                            if not readonly and (len(changed) >= 3 or len(diff_info.get("diffSummary") or "") > 2500):
                                diff_info["diffSemanticDigest"] = await asyncio.to_thread(
                                    _distill_diff_with_flash, changed, diff_info, self.state,
                                )
                            final_digest = self._build_l0_digest(
                                job={**job, "status": final_status},
                                assistant_text=assistant_text,
                                diff_info=diff_info, verify_summary=verify_summary,
                            )
                        except Exception as exc:
                            job["notes"].append(f"构建摘要失败: {exc}")
                            final_digest = final_digest or job["error"] or str(exc)
                    terminal = dict(job, status=final_status, digest=final_digest,
                                    finishedAt=_now_iso(), finishedTs=time.time())
                    if final_status != "failed":
                        terminal["progress"] = f"[{badge}] {final_status}"
                    if terminal.get("threadId") and engine_invoked:
                        _persist_session_state(
                            str(terminal["threadId"]),
                            digest_text=final_digest or assistant_text,
                            quota_after=terminal.get("quotaAfter"),
                            changed_files=terminal.get("changedFiles") or [],
                            last_status=final_status,
                        )
                    try:
                        self._persist_usage_record(terminal, assistant_text=assistant_text)
                    finally:
                        job.update(terminal)
                        done_ev.set()
                    if final_status in ("completed", "failed", "interrupted"):
                        self._start_hud_worker(self._summarize_hud_text(job, assistant_text))
                        self._start_hud_worker(self._generate_hud_title(
                            job, visible_prompt, assistant_text, turn_id, scope=(norm_cid, project_root_key),
                        ))

        worker = asyncio.create_task(_worker())
        self._workers.add(worker)
        worker.add_done_callback(self._workers.discard)

        watermark = self.get_pilot_guard_watermark(cfg)
        try:
            await asyncio.wait_for(done_ev.wait(), timeout=float(grace))
        except asyncio.TimeoutError:
            return {
                "jobId": job_id,
                "status": "running",
                "badge": badge,
                "engine": eng,
                "model": mdl,
                "effort": eff,
                "progress": job["progress"],
                "message": f"[{badge}] 任务仍在后台运行（已等待 {grace}s），请稍后调用 agent_job_status 查询结果或 agent_job_cancel 中止。",
                "pilotGuard": watermark,
            }

        resp: dict[str, Any] = {
            "jobId": job_id,
            "status": job["status"],
            "badge": badge,
            "engine": eng,
            "model": mdl,
            "effort": eff,
            "threadId": job["threadId"],
            "changedFiles": job["changedFiles"],
            "checkpointId": job["checkpointId"],
            "verifyExitCode": job["verifyExitCode"],
            "fullLogPath": job["fullLogPath"],
            "tokenUsage": job["tokenUsage"],
            "quotaAfter": job["quotaAfter"],
            "error": job["error"],
            "errorKind": job.get("errorKind", ""),
            "digest": job["digest"],
            "pilotGuard": self.get_pilot_guard_watermark(cfg),
        }
        if job.get("retryAfterSec") is not None:
            resp["retryAfterSec"] = job["retryAfterSec"]
        return resp

    async def _capture_post_run_quota(self, engine: str) -> dict[str, Any] | None:
        return await self._quota_models.capture_post_run_quota(engine)

    def _persist_usage_record(self, job: dict[str, Any], *, assistant_text: str = "") -> None:
        """Best-effort persistence of per-job token usage and remaining quota into control.sqlite3."""
        try:
            ctrl_path = self.state / "control.sqlite3"
            if not ctrl_path.parent.is_dir():
                return
            from ...control_store import Store

            Store(ctrl_path).record_engine_usage(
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
        if cancel_event is not None and cancel_event.is_set():
            return 130, "verify_cmd cancelled before start"
        kwargs: dict[str, Any] = {
            "cwd": str(cwd.resolve()),
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.STDOUT,
            "env": _utf8_env(),
        }
        if os.name == "nt":
            kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        proc: asyncio.subprocess.Process | None = None
        try:
            if os.name == "nt" and _POWERSHELL_SYNTAX_RE.search(cmd):
                ps_bin = shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"
                proc = await asyncio.create_subprocess_exec(
                    ps_bin, "-NoProfile", "-Command", cmd, **kwargs
                )
            else:
                proc = await asyncio.create_subprocess_shell(cmd, **kwargs)
            comm_task = asyncio.create_task(proc.communicate())
            wait_tasks: list[asyncio.Task[Any]] = [comm_task]
            cancel_task: asyncio.Task[Any] | None = None
            if cancel_event is not None:
                cancel_task = asyncio.create_task(cancel_event.wait())
                wait_tasks.append(cancel_task)
            try:
                done, _ = await asyncio.wait(wait_tasks, timeout=60.0, return_when=asyncio.FIRST_COMPLETED)
                if comm_task in done:
                    out_b, _ = comm_task.result()
                    return int(proc.returncode or 0), out_b.decode("utf-8", errors="replace")
                await _terminate_subprocess_tree(proc)
                if not comm_task.done():
                    comm_task.cancel()
                    try:
                        await comm_task
                    except (asyncio.CancelledError, Exception):
                        pass
                if cancel_task is not None and cancel_task in done:
                    return 130, "verify_cmd cancelled by user"
                return 124, "verify_cmd timed out after 60s"
            finally:
                if cancel_task is not None and not cancel_task.done():
                    cancel_task.cancel()
        except Exception as exc:
            await _terminate_subprocess_tree(proc)
            return 1, str(exc)

    async def _run_verify_cmds(
        self,
        cwd: Path,
        cmds: list[str],
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> tuple[int, str]:
        if len(cmds) == 1:
            return await self._run_verify_cmd(cwd, cmds[0], cancel_event=cancel_event)
        chunks: list[str] = []
        for idx, c in enumerate(cmds, 1):
            rc, out = await self._run_verify_cmd(cwd, c, cancel_event=cancel_event)
            chunks.append(f"[{idx}/{len(cmds)}] $ {c}\n{out.strip()}")
            if rc != 0:
                return rc, "\n\n".join(chunks)
        return 0, "\n\n".join(chunks)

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
