"""Background job execution pipeline for MultiEngineManager."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import re
import shutil
import stat
import time
from typing import Any
import uuid

from .. import ai_reviewer
from ..config import is_token_saving_enabled
from ..raw_log import RawLog, current_log
from .agy_runner import _AGY_EFFORT_SUFFIX_RE, run_agy_headless
from .common import (
    CREATE_NEW_PROCESS_GROUP,
    CREATE_NO_WINDOW,
    DEFAULT_CONFIG,
    DEFAULT_IDLE_TIMEOUT_SEC,
    DEFAULT_SYNC_GRACE_SEC,
    DEFAULT_TURN_TIMEOUT_SEC,
    DELEGATE_GUARDRAILS,
    LIVE_PREVIEW_CHARS,
    PROMPT_MAX_CHARS,
    PROMPT_WARN_CHARS,
    CheckpointStore,
    _POWERSHELL_SYNTAX_RE,
    _get_write_lock,
    _now_iso,
    _utf8_env,
    compact_command_output,
    is_gemini_web_engine,
    is_web_engine,
    read_json,
    spill_long_output,
)
from .config import get_multi_engine_config
from .project_instructions import load_project_instructions
from .delegate_guard import (
    HANDOFF_DIGEST_MAX_CHARS,
    SESSION_READ_FILES_CAP,
    evaluate_delegate_guard,
    resolve_effective_files,
)
from .delegate_review import (
    _EFFORT_RANK,
    is_high_risk_task,
    review_delegate_request,
    verify_missing_paths,
)
from .copilot_web_runner import run_copilot_web_consult
from .gemini_web_runner import run_gemini_web_consult
from .git_baseline import capture_baselines, collect_changes
from .job_finalizer import finalize_terminal_job
from .progress_watchdog import (
    ProgressLeaseWatchdog,
    TripDecision,
    extract_total_input_tokens,
    format_budget_hint,
    format_efficiency_summary_line,
)
from .prompt_hygiene import (
    _inline_anchor_slices,
    _resolve_supported_effort,
    build_hygiene_prefix,
)
from .runtime import ProgressMessage, _terminate_subprocess_tree, build_operation_signature
from .session_router import (
    RESUME_CACHE_MISS_THRESHOLD_PCT,
    SessionRouteDecision,
    decide_session_route,
)
from .usage import TurnUsage

VALID_SESSION_POLICIES = {"auto", "resume", "fresh_with_handoff", "fresh_clean"}


def _record_progress(watchdog: ProgressLeaseWatchdog, msg: str) -> TripDecision:
    if not isinstance(msg, ProgressMessage):
        return watchdog.observe_progress_message(msg)
    if msg.kind not in ("command", "tool"):
        return TripDecision(False)
    return watchdog.record_operation(
        msg.signature, kind=msg.kind, is_read=msg.is_read, opaque=msg.opaque,
        display=str(msg), operation_id=msg.operation_id,
    )


def _record_command_result(watchdog: ProgressLeaseWatchdog, evt: dict[str, Any]) -> TripDecision:
    command = evt.get("command", "")
    sig = evt.get("commandSig") or build_operation_signature("command", command=command)[0]
    started = watchdog.consume_command_start(sig)
    if evt.get("exitCode") is None:
        return TripDecision(False)
    return watchdog.record_command_result(
        evt["exitCode"], evt.get("output", ""), command=command,
        count_step=not started, command_sig=sig,
    )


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


async def run_verify_cmd(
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


async def run_verify_cmds(
    mgr: Any,
    cwd: Path,
    cmds: list[str],
    *,
    cancel_event: asyncio.Event | None = None,
) -> tuple[int, str]:
    if len(cmds) == 1:
        return await mgr._run_verify_cmd(cwd, cmds[0], cancel_event=cancel_event)
    chunks: list[str] = []
    for idx, c in enumerate(cmds, 1):
        rc, out = await mgr._run_verify_cmd(cwd, c, cancel_event=cancel_event)
        chunks.append(f"[{idx}/{len(cmds)}] $ {c}\n{out.strip()}")
        if rc != 0:
            return rc, "\n\n".join(chunks)
    return 0, "\n\n".join(chunks)


def _read_cached_codex_models(mgr: Any) -> list[dict[str, Any]]:
    """Read cached Codex models via mgr.get_cached_codex_models / _quota_models, tolerating Mock mgr."""
    getter = getattr(mgr, "get_cached_codex_models", None)
    if callable(getter):
        res = getter()
        if isinstance(res, list):
            return list(res)
    qm = getattr(mgr, "_quota_models", None)
    if qm is not None:
        qm_getter = getattr(qm, "get_cached_codex_models", None)
        if callable(qm_getter):
            res = qm_getter()
            if isinstance(res, list):
                return list(res)
        qm_cache = getattr(qm, "_models_cache", None)
        if isinstance(qm_cache, tuple) and len(qm_cache) >= 2 and isinstance(qm_cache[1], dict):
            return list(qm_cache[1].get("codexModels") or [])
    raw_cache = getattr(mgr, "_models_cache", None)
    if isinstance(raw_cache, tuple) and len(raw_cache) >= 2 and isinstance(raw_cache[1], dict):
        return list(raw_cache[1].get("codexModels") or [])
    return []


def _read_active_task_id(state_dir: Path) -> str:
    try:
        data = read_json(Path(state_dir) / "task_progress.json", {})
        task_id = data.get("activeTaskId") if isinstance(data, dict) else None
        return task_id.strip() if isinstance(task_id, str) else ""
    except Exception:
        return ""


def _resolve_session_and_route(
    mgr: Any,
    *,
    conversation_id: str,
    connection_id: str,
    project_root: Path,
    project_root_key: str,
    eng: str,
    mdl: str,
    norm_session_policy: str,
    prompt: str,
    target_files: list[str] | None,
    anchors: list[dict[str, Any]] | None,
    prompt_notes: list[str],
    active_task_id: str = "",
    effort: str = "",
    readonly: bool = False,
) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None, SessionRouteDecision]:
    effective_conv_id = str(conversation_id or "").strip()
    norm_cid = str(connection_id or "").strip()
    prev_sess = None
    if effective_conv_id:
        prev_sess = mgr._get_session_entry(effective_conv_id)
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
            elif not is_web_engine(eng) and mdl and prev_sess.get("model") and prev_sess["model"] != mdl:
                effective_conv_id = ""
                prompt_notes.append(f"模型已从 {prev_sess['model']} 切换为 {mdl}，已自动新开会话。")

    route_tracked = (
        resolve_effective_files(
            prompt=str(prompt or ""),
            project_root=project_root,
            target_files=target_files,
            anchors=anchors,
        )
        if (effective_conv_id and norm_session_policy == "auto" and not is_web_engine(eng))
        else []
    )
    session_route: SessionRouteDecision = decide_session_route(
        policy=norm_session_policy,
        engine=eng,
        prev_sess=prev_sess if effective_conv_id else None,
        conv_id=effective_conv_id,
        project_root=project_root,
        tracked_files=route_tracked,
        active_task_id=active_task_id,
        effort=effort,
        readonly=readonly,
    )
    handoff_source_sess = (
        prev_sess
        if (session_route.action == "fresh_with_handoff" and isinstance(prev_sess, dict))
        else None
    )
    effective_conv_id = session_route.effective_conv_id
    if session_route.note:
        prompt_notes.append(session_route.note)
    return effective_conv_id, prev_sess, handoff_source_sess, session_route


async def _run_preflight_review(
    mgr: Any,
    *,
    eng: str,
    mdl: str,
    eff: str,
    readonly: bool,
    guard_enabled: bool,
    explicit_override: bool,
    effort_policy: str,
    prompt: str,
    project_root: Path,
    conversation_id: str,
    effective_conv_id: str,
    prev_sess: dict[str, Any] | None,
    guard_decision: Any,
    tracked_files: list[str],
    anchors: list[dict[str, Any]] | None,
    quota_before_5h: int | None,
    quota_facts: dict[str, int | None],
    cached_codex_models: list[dict[str, Any]],
    prompt_notes: list[str],
    enabled_engines: dict[str, bool] | None = None,
) -> tuple[str, str]:
    low_quota = isinstance(quota_before_5h, (int, float)) and quota_before_5h < 15
    reusing_session = bool(effective_conv_id)
    file_facts_for_check = getattr(guard_decision, "file_facts", {
        "effective_files": tracked_files, "anchor_count": len(anchors or []),
    })
    high_risk = is_high_risk_task(str(prompt or ""), file_facts_for_check)
    eff_rank_pre = _EFFORT_RANK.get(str(eff or "medium").strip().lower(), 2)
    consult_needs_precheck = bool(
        readonly
        and not is_web_engine(eng)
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
    if not (delegate_needs_precheck or consult_needs_precheck):
        return eff, mdl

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
        review_cfg = ai_reviewer.load_review_config(mgr.state)
        shared_timeout = ai_reviewer.resolve_llm_timeout(review_cfg)
        review_coro = asyncio.to_thread(
            review_delegate_request,
            state_dir=mgr.state, engine=eng, prompt=str(prompt or ""),
            effort=eff, effort_policy=effort_policy, explicit_override=explicit_override,
            file_facts=file_facts_for_check,
            session_facts=session_facts_for_check,
            fast_path=bool(guard_decision.fast_path) if guard_decision is not None else False,
            readonly=readonly, guard_enabled=guard_enabled,
            quota_facts=quota_facts,
            project_root=root_path,
            enabled_engines=enabled_engines,
        )
        review = (
            await review_coro
            if shared_timeout is None
            else await asyncio.wait_for(review_coro, timeout=shared_timeout + 1.0)
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        review = None

    if not (review and review.get("used")):
        return eff, mdl

    decision = review["decision"]
    reason = review["reason"]
    rec_eng = review.get("recommendedEngine")
    if isinstance(enabled_engines, dict) and rec_eng in ("codex", "agy", "gemini_web"):
        if not bool(enabled_engines.get(rec_eng, True)):
            rec_eng = None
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
        eff = _resolve_supported_effort(suggestion, mdl, cached_codex_models) if eng == "codex" else suggestion
        if eng == "agy" and mdl and _AGY_EFFORT_SUFFIX_RE.search(mdl):
            mdl = _AGY_EFFORT_SUFFIX_RE.sub(f"-{eff}", mdl)
    return eff, mdl


def _compute_lineage_rounds(
    *,
    cfg: dict[str, Any],
    readonly: bool,
    effective_conv_id: str,
    prev_sess: dict[str, Any] | None,
    handoff_source_sess: dict[str, Any] | None,
    relay_clean: str,
    prompt_notes: list[str],
) -> tuple[int, int, int]:
    retry_limit_raw = str(cfg.get("maxAutoRetryRounds") or DEFAULT_CONFIG["maxAutoRetryRounds"]).strip().lower()
    prev_turns = int((prev_sess or {}).get("turnCount") or 0) if effective_conv_id else 0
    current_turn = prev_turns + 1
    pre_lineage_src = (
        prev_sess
        if (effective_conv_id and isinstance(prev_sess, dict))
        else handoff_source_sess
    )
    if isinstance(pre_lineage_src, dict):
        prev_retry_base = int(pre_lineage_src.get("lineageRetryRound") or 0)
        prev_discuss_base = int(pre_lineage_src.get("lineageDiscussRound") or 0)
    else:
        prev_retry_base = 0
        prev_discuss_base = 0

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
            if relay_clean:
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
    return current_turn, retry_round, discuss_round


def _build_job_prompt(
    *,
    readonly: bool,
    norm_verify_cmds: list[str],
    target_files: list[str] | None,
    anchors: list[dict[str, Any]] | None,
    eng: str,
    effective_conv_id: str,
    project_root: Path,
    compact_prompt: bool,
    inject_repo_map: bool,
    project_id: str,
    visible_prompt: str,
    session_route: SessionRouteDecision,
    relay_clean: str,
    auto_outline_block: str,
    guard_enabled: bool,
    tracked_files: list[str],
    prompt_max_chars: int,
) -> str:
    prefix = build_hygiene_prefix(
        readonly=readonly,
        target_files=target_files,
        anchors=anchors,
        verify_cmds=norm_verify_cmds if not readonly else None,
        engine=eng,
        is_followup=bool(effective_conv_id),
        project_root=project_root,
        compact_prompt=compact_prompt,
        inject_repo_map=inject_repo_map,
        project_name=project_id,
        query_text=visible_prompt,
    )
    body = visible_prompt
    if is_gemini_web_engine(eng) and re.match(r"^@gemini[ \t]+bridge(?=$|\s|[:：,-])", prefix, re.IGNORECASE):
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
    if auto_outline_block and (readonly or not is_web_engine(eng)):
        prefix = prefix.rstrip() + "\n" + auto_outline_block + "\n\n"
    if guard_enabled and not is_web_engine(eng):
        prefix = prefix.rstrip() + "\n" + format_budget_hint(tracked_files) + "\n\n"
    instructions = "" if effective_conv_id else load_project_instructions(project_root, engine=eng, readonly=readonly)
    full_prompt = prefix + instructions + body
    if not is_gemini_web_engine(eng) and readonly and anchors and len(full_prompt) < prompt_max_chars:
        full_prompt = _inline_anchor_slices(full_prompt, anchors, project_root, max_chars=prompt_max_chars)
    return full_prompt


def _safe_resume_idle_seconds(raw_prev_ts: Any, job_created_ts: float) -> float | None:
    if not isinstance(raw_prev_ts, (int, float)) or isinstance(raw_prev_ts, bool):
        return None
    try:
        prev_ts_f = float(raw_prev_ts)
        now_ts_f = float(job_created_ts)
    except (OverflowError, ValueError, TypeError):
        return None
    if math.isfinite(prev_ts_f) and math.isfinite(now_ts_f) and now_ts_f >= prev_ts_f:
        return round(now_ts_f - prev_ts_f, 1)
    return None


def _persist_session_state(
    mgr: Any,
    tid: str,
    *,
    usage: TurnUsage,
    active_watchdog: ProgressLeaseWatchdog | None,
    eng: str,
    mdl: str,
    readonly: bool,
    project_id: str,
    project_root_key: str,
    norm_cid: str,
    effective_conv_id: str,
    prev_sess: dict[str, Any] | None,
    handoff_source_sess: dict[str, Any] | None,
    session_route: SessionRouteDecision,
    quota_before_5h: int | None,
    tracked_files: list[str],
    observed_read_meta: dict[str, dict[str, Any]],
    current_turn: int,
    retry_round: int,
    discuss_round: int,
    relay_clean: str,
    job_created_ts: float,
    digest_text: str = "",
    quota_after: dict[str, Any] | None = None,
    changed_files: list[str] | None = None,
    last_status: str = "",
    chat_url: str = "",
    active_task_id: str = "",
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
    resume_idle_seconds = _safe_resume_idle_seconds(prev_sess.get("updatedTs"), job_created_ts) if is_resumed else None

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

    if is_resumed:
        if usage_fields.get("firstCallUsageReliable") and usage_fields.get("firstCallCacheHitPct") is not None:
            last_resume_cache_miss = float(usage_fields["firstCallCacheHitPct"]) < RESUME_CACHE_MISS_THRESHOLD_PCT
        else:
            last_resume_cache_miss = prev_sess.get("lastResumeCacheMiss") is True
    else:
        last_resume_cache_miss = False

    mgr._save_session_entry(tid, {
        "engine": eng, "model": mdl, "readonly": readonly,
        "projectId": project_id, "projectRoot": project_root_key,
        "taskId": active_task_id,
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
        "lastResumeCacheMiss": last_resume_cache_miss,
        "chatUrl": (
            str(chat_url or "").strip() if last_status not in ("failed", "error", "interrupted") else ""
        ) or (str(prev_sess.get("chatUrl") or "").strip() if is_resumed else ""),
        **usage_fields,
    })


@dataclass(eq=False)
class _JobRunState:
    """Own the reservation, callbacks and worker state for one job."""

    mgr: Any
    project_id: str
    project_root: Path
    readonly: bool
    model: str
    effort: str
    conversation_id: str
    target_files: list[str] | None
    cp_store: CheckpointStore | None
    norm_session_policy: str
    eng: str
    mdl: str
    eff: str
    cfg: dict[str, Any]

    # Populated during preparation, before the worker is scheduled.
    project_root_key: str = field(init=False)
    norm_cid: str = field(init=False)
    active_task_id: str = field(init=False, default="")
    effective_conv_id: str = field(init=False)
    prev_sess: dict[str, Any] | None = field(init=False)
    handoff_source_sess: dict[str, Any] | None = field(init=False)
    session_route: SessionRouteDecision = field(init=False)
    usage: TurnUsage = field(init=False)
    quota_before_5h: int | None = field(init=False)
    tracked_files: list[str] = field(init=False)
    guard_enabled: bool = field(init=False)
    norm_verify_cmds: list[str] = field(init=False)
    timeout_sec: int = field(init=False)
    grace: int = field(init=False)
    badge: str = field(init=False)
    job_id: str = field(init=False)
    cancel_ev: asyncio.Event = field(init=False)
    done_ev: asyncio.Event = field(init=False)
    relay_clean: str = field(init=False)
    current_turn: int = field(init=False)
    retry_round: int = field(init=False)
    discuss_round: int = field(init=False)
    visible_prompt: str = field(init=False)
    full_prompt: str = field(init=False)
    job: dict[str, Any] = field(init=False)

    slot_reserved: bool = False
    registered_job_id: str | None = None
    active_watchdog: ProgressLeaseWatchdog | None = None
    trip_decision: TripDecision | None = None
    cumulative: Any = None
    replay_prior_usage: dict[str, Any] | None = None
    observed_read_meta: dict[str, dict[str, Any]] = field(default_factory=dict)

    baselines: dict[Path, tuple[str, set[Path] | None]] = field(default_factory=dict)
    cp_id: str | None = None
    checkpoint_context: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    engine_invoked: bool = False
    final_status: str = "interrupted"
    final_digest: str = ""
    verify_summary: str = ""
    diff_info: dict[str, Any] = field(default_factory=lambda: {
        "changedFiles": [], "diffSummary": "", "diffTruncated": False,
    })

    def _reserve_slot(self) -> None:
        if is_gemini_web_engine(self.eng):
            res_fn = getattr(self.mgr, "reserve_gemini_web_slot", None)
            if callable(res_fn):
                res_fn(self.eng)
                self.slot_reserved = True

    def _release_reserved_slot(self) -> None:
        if not self.slot_reserved:
            return
        self.slot_reserved = False
        rel_fn = getattr(self.mgr, "release_gemini_web_slot", None)
        if callable(rel_fn):
            try:
                rel_fn(self.eng)
            except Exception:
                pass

    def _rollback_unstarted_job(self) -> None:
        if self.registered_job_id:
            reg = getattr(self.mgr, "_job_registry", None)
            if reg is not None and callable(getattr(reg, "unregister_job", None)):
                reg.unregister_job(self.registered_job_id)
            else:
                self.mgr._jobs.pop(self.registered_job_id, None)
                self.mgr._cancel_events.pop(self.registered_job_id, None)
                self.mgr._done_events.pop(self.registered_job_id, None)
        self._release_reserved_slot()

    async def _prepare(
        self, *, prompt: str, anchors: list[dict[str, Any]] | None,
        relay_context: str, moderator_take: str, verify_cmds: list[str] | None,
        timeout_sec: int | None, wait_sec: int | None, explicit_override: bool,
        connection_id: str,
    ) -> None:
        if not explicit_override:
            cd_msg = self.mgr._check_cooldown(self.eng)
            if cd_msg:
                raise RuntimeError(cd_msg)

        cached_codex_models: list[dict[str, Any]] = []
        if self.eng == "codex":
            cached_codex_models = _read_cached_codex_models(self.mgr)
            self.eff = _resolve_supported_effort(self.eff, self.mdl, cached_codex_models)

        # Bind session resumption strictly to (connection_id, project_root, engine) + model guard
        self.project_root_key = str(Path(self.project_root).resolve())
        self.norm_cid = str(connection_id or "").strip()
        self.active_task_id = _read_active_task_id(self.mgr.state)
        prompt_notes: list[str] = []
        self.effective_conv_id, self.prev_sess, self.handoff_source_sess, self.session_route = _resolve_session_and_route(
            self.mgr,
            conversation_id=self.conversation_id,
            connection_id=self.norm_cid,
            active_task_id=self.active_task_id,
            project_root=self.project_root,
            project_root_key=self.project_root_key,
            eng=self.eng,
            mdl=self.mdl,
            norm_session_policy=self.norm_session_policy,
            prompt=prompt,
            target_files=self.target_files,
            anchors=anchors,
            prompt_notes=prompt_notes,
            effort=self.eff,
            readonly=self.readonly,
        )
        self.usage = TurnUsage(self.eng, self.prev_sess if self.effective_conv_id else None)

        quotas_5h = self.mgr._get_latest_5h_quotas()
        self.quota_before_5h = quotas_5h.get(self.eng)
        quota_facts = {"codex5h": quotas_5h.get("codex"), "agy5h": quotas_5h.get("agy")}
        auto_outline_block = ""
        self.tracked_files = []
        self.guard_enabled = DELEGATE_GUARDRAILS
        effort_policy = str(
            self.cfg.get("geminiWebEffortPolicy" if is_gemini_web_engine(self.eng) else f"{self.eng}EffortPolicy") or "auto"
        ).strip().lower()
        guard_decision = None
        if self.guard_enabled:
            guard_decision = evaluate_delegate_guard(
                readonly=self.readonly,
                engine=self.eng,
                prompt=str(prompt or ""),
                project_root=self.project_root,
                target_files=self.target_files,
                anchors=anchors,
                effort=self.eff,
                prev_sess=self.prev_sess if self.effective_conv_id else None,
                effective_conv_id=self.effective_conv_id,
            )
            if not self.readonly:
                self.eff = guard_decision.effort
            prompt_notes.extend(guard_decision.notes)
            auto_outline_block = guard_decision.auto_outline_block
            self.tracked_files = guard_decision.effective_files
        else:
            self.tracked_files = resolve_effective_files(
                prompt=str(prompt or ""),
                project_root=self.project_root,
                target_files=self.target_files,
                anchors=anchors,
            )

        enabled_engines = {
            "codex": bool(self.cfg.get("codexEnabled", True)),
            "agy": bool(self.cfg.get("agyEnabled", True)),
            "gemini_web": bool(self.cfg.get("geminiWebEnabled", True) or self.cfg.get("geminiWeb2Enabled", False)),
            "copilot_web": bool(self.cfg.get("copilotWebEnabled", True)),
        }
        self.eff, self.mdl = await _run_preflight_review(
            self.mgr,
            eng=self.eng,
            mdl=self.mdl,
            eff=self.eff,
            readonly=self.readonly,
            guard_enabled=self.guard_enabled,
            explicit_override=explicit_override,
            effort_policy=effort_policy,
            prompt=prompt,
            project_root=self.project_root,
            conversation_id=self.conversation_id,
            effective_conv_id=self.effective_conv_id,
            prev_sess=self.prev_sess,
            guard_decision=guard_decision,
            tracked_files=self.tracked_files,
            anchors=anchors,
            quota_before_5h=self.quota_before_5h,
            quota_facts=quota_facts,
            cached_codex_models=cached_codex_models,
            prompt_notes=prompt_notes,
            enabled_engines=enabled_engines,
        )

        self.norm_verify_cmds = [str(c).strip() for c in (verify_cmds or []) if str(c).strip()]

        self.timeout_sec = max(0, int(DEFAULT_TURN_TIMEOUT_SEC if timeout_sec is None else timeout_sec))
        self.grace = DEFAULT_SYNC_GRACE_SEC
        if wait_sec is not None:
            wait = int(wait_sec)
            self.grace = 0 if wait <= 0 else max(5, min(DEFAULT_SYNC_GRACE_SEC, wait))
        self.badge = self.mgr._format_badge(self.eng, self.mdl, self.eff)
        self.job_id = f"me_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        self.cancel_ev = asyncio.Event()
        self.done_ev = asyncio.Event()

        await self._prepare_prompt(prompt, anchors, relay_context, prompt_notes, auto_outline_block)
        self._register_job(prompt_notes, str(moderator_take or "").strip())

    async def _prepare_prompt(
        self, prompt: str, anchors: list[dict[str, Any]] | None, relay_context: str,
        prompt_notes: list[str], auto_outline_block: str,
    ) -> None:
        compact_prompt = bool(self.cfg.get("promptHygiene", False))
        inject_repo_map = bool(self.cfg.get("injectRepoMap", True))
        self.relay_clean = str(relay_context or "").strip()
        self.current_turn, self.retry_round, self.discuss_round = _compute_lineage_rounds(
            cfg=self.cfg,
            readonly=self.readonly,
            effective_conv_id=self.effective_conv_id,
            prev_sess=self.prev_sess,
            handoff_source_sess=self.handoff_source_sess,
            relay_clean=self.relay_clean,
            prompt_notes=prompt_notes,
        )

        prompt_max_chars = PROMPT_MAX_CHARS if compact_prompt else 120_000
        prompt_warn_chars = PROMPT_WARN_CHARS if compact_prompt else 80_000
        self.visible_prompt = str(prompt or "").strip()

        self.full_prompt = await asyncio.to_thread(
            _build_job_prompt,
            readonly=self.readonly,
            norm_verify_cmds=self.norm_verify_cmds,
            target_files=self.target_files,
            anchors=anchors,
            eng=self.eng,
            effective_conv_id=self.effective_conv_id,
            project_root=self.project_root,
            compact_prompt=compact_prompt,
            inject_repo_map=inject_repo_map,
            project_id=self.project_id,
            visible_prompt=self.visible_prompt,
            session_route=self.session_route,
            relay_clean=self.relay_clean,
            auto_outline_block=auto_outline_block,
            guard_enabled=self.guard_enabled,
            tracked_files=self.tracked_files,
            prompt_max_chars=prompt_max_chars,
        )
        if len(self.full_prompt) > prompt_max_chars:
            raise ValueError(
                f"Prompt 长度（{len(self.full_prompt)} 字符）超过上限 {prompt_max_chars} 字符，已本地拦截；请精简描述并改传 anchors 文件行号。"
            )
        if len(self.full_prompt) > prompt_warn_chars:
            prompt_notes.append(f"本次 Prompt 较长（{len(self.full_prompt)} 字符），建议下次改传 anchors 以减少输入 Token。")

    def _register_job(self, prompt_notes: list[str], take_clean: str) -> None:
        self.job = {
            "jobId": self.job_id,
            "engine": self.eng,
            "model": self.mdl,
            "effort": self.eff,
            "readonly": self.readonly,
            "badge": self.badge,
            "projectId": self.project_id,
            "status": "running",
            "progress": f"[{self.badge}] 启动中...",
            "createdAt": _now_iso(),
            "createdTs": time.time(),
            "finishedAt": "",
            "finishedTs": 0.0,
            "threadId": self.effective_conv_id,
            "changedFiles": [],
            "checkpointId": "",
            "promptPreview": (
                f"[[GEMINI_TAKE]]\n{take_clean[:4000]}\n[[/GEMINI_TAKE]]\n{self.visible_prompt}"[:16000]
                if (self.readonly and take_clean)
                else self.visible_prompt[:16000]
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
            "sessionPolicy": self.norm_session_policy,
            "sessionRoute": {
                "action": self.session_route.action,
                "rotatedFrom": self.session_route.rotated_from,
                "reasons": list(self.session_route.reasons),
                "staleFiles": list(self.session_route.stale_files),
                **(
                    {"shadowCost": self.session_route.shadow_cost}
                    if self.session_route.shadow_cost is not None
                    else {}
                ),
            },
        }
        self.mgr._jobs[self.job_id] = self.job
        self.mgr._cancel_events[self.job_id] = self.cancel_ev
        self.mgr._done_events[self.job_id] = self.done_ev
        self.registered_job_id = self.job_id
        self.mgr._prune_jobs()
        self.mgr._start_hud_worker(self.mgr._summarize_hud_text(self.job, self.visible_prompt, is_prompt=True))
        if self.readonly and take_clean:
            self.mgr._start_hud_worker(self.mgr._summarize_hud_text(self.job, take_clean, is_take=True))

    def _handle_watchdog_trip(self, dec: TripDecision) -> None:
        if not dec.tripped or self.trip_decision is not None:
            return
        self.trip_decision = dec
        self.cancel_ev.set()
        self.job["progress"] = f"[{self.badge}] 熔断中止: {dec.reason}"
        self.job["notes"].append(
            f"[Progress-Lease 熔断:{dec.reason}] {dec.detail}（已保留现场改动与 Checkpoint，未自动回滚）"
        )

    def _apply_resolved_model(self, applied_model: Any, applied_effort: Any, *, publish_live: bool = False) -> None:
        m_str = str(applied_model or "").strip()
        e_str = str(applied_effort or "").strip()
        if not m_str and not e_str:
            return
        changed = False
        if m_str and self.job.get("model") != m_str:
            self.job["model"] = m_str
            changed = True
        if e_str and self.job.get("effort") != e_str:
            self.job["effort"] = e_str
            changed = True
        elif m_str and str(self.job.get("effort") or "").strip().lower() == "auto":
            self.job["effort"] = ""
            changed = True
        new_badge = self.mgr._format_badge(self.eng, self.job["model"], self.job["effort"])
        if new_badge != self.badge or self.job.get("badge") != new_badge:
            self.badge = new_badge
            self.job["badge"] = new_badge
            changed = True
        if publish_live and changed and self.job.get("status") == "running":
            from ...permission_engine import executing_job

            call = executing_job.get()
            live_call_id = call[0] if call else ""

            self.mgr._start_hud_worker(self._publish_live_model(live_call_id))

    async def _publish_live_model(self, live_call_id: str) -> None:
        try:
            from ...control_store import get_store

            store = await asyncio.to_thread(get_store, self.mgr.state / "control.sqlite3")
            if self.job.get("status") != "running":
                return
            runtime_key = store.engine_live_runtime_key()
            if not runtime_key:
                return
            projection = {
                key: self.job.get(key)
                for key in ("jobId", "engine", "model", "effort", "readonly", "projectId", "createdAt", "promptPreview")
            }
            projection.update(status="running", startedTs=self.job.get("createdTs") or 0.0)
            await asyncio.to_thread(store.publish_engine_prompt_summary, projection, runtime_key, live_call_id)
        except Exception:
            pass

    def _set_hud_progress(self, msg: str) -> None:
        self.job["progress"] = f"[{self.badge}] {msg}"
        self.job["lastEventTs"] = time.time()

    def _on_progress(self, msg: str) -> None:
        self._set_hud_progress(msg)
        if self.active_watchdog is not None and not self.cancel_ev.is_set():
            dec = _record_progress(self.active_watchdog, msg)
            if dec.tripped:
                self._handle_watchdog_trip(dec)

    def _on_cumulative_usage(self, raw):
        self.cumulative = raw

    def _on_token_usage(self, raw_usage: Any) -> None:
        cur_usage = self.usage.update(raw_usage, self.cumulative)
        merged_usage = _merge_replay_usage(self.replay_prior_usage, cur_usage)
        self.job["tokenUsage"] = merged_usage
        self.job["lastEventTs"] = time.time()
        if self.active_watchdog is not None and not self.cancel_ev.is_set() and isinstance(merged_usage, dict):
            raw_cached = int(merged_usage.get("cachedInputTokens") or 0)
            total_in = extract_total_input_tokens(merged_usage)
            dec, warn_note = self.active_watchdog.record_token_usage(
                total_in,
                cached_input_tokens=raw_cached,
                readonly=self.readonly,
            )
            if warn_note:
                self.job["notes"].append(warn_note)
            if dec.tripped:
                self._handle_watchdog_trip(dec)

    def _on_stderr(self, lines):
        self.job["stderrTail"] = lines

    def _on_tool_result(self, evt: dict[str, Any]) -> None:
        if self.active_watchdog is None or self.cancel_ev.is_set() or evt.get("kind") != "command":
            return
        dec = _record_command_result(self.active_watchdog, evt)
        if dec.tripped:
            self._handle_watchdog_trip(dec)

    def _on_file_read(self, evt: dict[str, Any]) -> None:
        raw_path = str((evt or {}).get("path") or "").strip()
        if not raw_path:
            return
        try:
            p = Path(raw_path)
            root_p = Path(self.project_root_key)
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
            self.observed_read_meta[rel_path] = {
                "mtimeNs": str(st.st_mtime_ns),
                "size": int(st.st_size),
            }
        except Exception:
            pass

    def _on_file_changed(self, evt: dict[str, Any]) -> None:
        if self.active_watchdog is None or self.cancel_ev.is_set():
            return
        dec = self.active_watchdog.record_file_change(evt["path"], content_hash=evt.get("contentHash"))
        if dec.tripped:
            self._handle_watchdog_trip(dec)

    def _on_event(self, _mono_ts: float) -> None:
        self.job["lastEventTs"] = time.time()

    def _on_text(self, preview: str) -> None:
        self.job["liveText"] = preview[-LIVE_PREVIEW_CHARS:]
        self.job["progress"] = ""
        self.job["lastEventTs"] = time.time()

    async def _run(self, session_id: str, request_prompt: str) -> dict[str, Any]:
        if self.active_watchdog is not None:
            self.active_watchdog.begin_turn()
        options = dict(
            cwd=self.project_root, prompt=request_prompt, readonly=self.readonly, model=self.mdl, effort=self.eff,
            timeout_sec=self.timeout_sec, idle_timeout_sec=DEFAULT_IDLE_TIMEOUT_SEC, cancel_event=self.cancel_ev,
            on_progress=self._on_progress, on_token_usage=self._on_token_usage, on_event=self._on_event,
            on_tool_result=self._on_tool_result, on_file_changed=self._on_file_changed,
            on_text=self._on_text, on_stderr=self._on_stderr, on_cumulative_usage=self._on_cumulative_usage,
        )
        if self.eng == "codex":
            return await self.mgr.codex.run_turn(thread_id=session_id, **options)
        if is_web_engine(self.eng):
            web_session = dict(
                conversation_id=session_id,
                target_url=(
                    str(self.prev_sess.get("chatUrl") or "").strip()
                    if (session_id and isinstance(self.prev_sess, dict))
                    else ""
                ),
                force_new_chat=(
                    self.norm_session_policy in ("fresh_clean", "fresh_with_handoff")
                    or (bool(str(self.conversation_id or "").strip()) and not session_id)
                ),
            )
        if is_gemini_web_engine(self.eng):
            return await run_gemini_web_consult(
                prompt=request_prompt,
                engine=self.eng,
                routing_prompt=self.visible_prompt,
                explicit_model=self.model,
                explicit_effort=self.effort,
                **web_session,
                timeout_sec=self.timeout_sec,
                config=self.cfg,
                cancel_event=self.cancel_ev,
                on_progress=self._on_progress,
                on_text=self._on_text,
                on_event=self._on_event,
                on_model_applied=lambda m, e: self._apply_resolved_model(m, e, publish_live=True),
            )
        if self.eng == "copilot_web":
            return await run_copilot_web_consult(
                prompt=request_prompt,
                **web_session,
                model=self.mdl,
                project_root=self.project_root,
                target_files=self.target_files,
                timeout_sec=self.timeout_sec,
                config=self.cfg,
                cancel_event=self.cancel_ev,
                on_progress=self._on_progress,
                on_text=self._on_text,
                on_model_applied=lambda m, e: self._apply_resolved_model(m, e, publish_live=True),
            )
        return await run_agy_headless(conversation_id=session_id, on_file_read=self._on_file_read, **options)

    def _save_session(
        self,
        tid: str,
        *,
        digest_text: str = "",
        quota_after: dict[str, Any] | None = None,
        changed_files: list[str] | None = None,
        last_status: str = "",
    ) -> None:
        _persist_session_state(
            self.mgr,
            tid,
            active_task_id=self.active_task_id,
            usage=self.usage,
            active_watchdog=self.active_watchdog,
            eng=self.eng,
            mdl=self.mdl,
            readonly=self.readonly,
            project_id=self.project_id,
            project_root_key=self.project_root_key,
            norm_cid=self.norm_cid,
            effective_conv_id=self.effective_conv_id,
            prev_sess=self.prev_sess,
            handoff_source_sess=self.handoff_source_sess,
            session_route=self.session_route,
            quota_before_5h=self.quota_before_5h,
            tracked_files=self.tracked_files,
            observed_read_meta=self.observed_read_meta,
            current_turn=self.current_turn,
            retry_round=self.retry_round,
            discuss_round=self.discuss_round,
            relay_clean=self.relay_clean,
            job_created_ts=self.job["createdTs"],
            digest_text=digest_text,
            quota_after=quota_after,
            changed_files=changed_files,
            last_status=last_status,
            chat_url=str((self.result or {}).get("chatUrl") or "") if isinstance(self.result, dict) else "",
        )

    async def _retry_readonly_turn(
        self,
        previous: dict[str, Any], session_id: str, resume_prompt: str, replay_prompt: str,
    ) -> tuple[dict[str, Any], str]:
        resume_id = str(previous.get("threadId") or session_id).strip()
        if resume_id:
            try:
                return await self._run(resume_id, resume_prompt), resume_id
            except Exception:
                if self.cancel_ev.is_set():
                    raise
        attempt_usage = (
            self.usage.update(previous.get("tokenUsage"), previous.get("cumulativeTokenUsage"))
            or self.usage.turn_usage
            or self.usage.last
        )
        self.replay_prior_usage = _merge_replay_usage(self.replay_prior_usage, attempt_usage)
        self.usage = TurnUsage(self.eng, None)
        self.cumulative = None
        self.effective_conv_id = ""
        self.observed_read_meta.clear()
        return await self._run("", replay_prompt), ""

    async def _prepare_writes(self, root: Path) -> None:
        if self.cp_store is not None:
            self.checkpoint_context = await asyncio.to_thread(self.cp_store.active_context)
        targets = []
        for f in self.target_files or self.tracked_files:
            raw_f = str(f or "").strip()
            if not raw_f:
                continue
            cand = root / raw_f
            if not CheckpointStore._path_within_root(str(cand), root):
                raise PermissionError(
                    f"拒绝越界 target_files 路径 {raw_f!r}：目标文件必须位于当前项目目录内。"
                )
            targets.append(cand.resolve())
        self.baselines = await asyncio.to_thread(
            capture_baselines, root, targets, self.job["notes"], self.cp_store.root if self.cp_store else None,
        )
        if self.cp_store is not None and targets:
            self.cp_id = await asyncio.to_thread(
                self.cp_store.capture, [p for p in targets if self.cp_store.can_snapshot(p, root)],
                action=f"{self.eng}_delegate", project=self.project_id, **self.checkpoint_context,
            )
            if self.cp_id:
                self.job["checkpointId"] = self.cp_id

    async def _execute_engine(self) -> None:
        self._set_hud_progress("执行中...")
        session_id = self.effective_conv_id
        if self.guard_enabled and not is_web_engine(self.eng):
            self.active_watchdog = ProgressLeaseWatchdog(
                declared_targets=self.tracked_files,
                error_loop_limit=2 if not self.readonly else 3,
                readonly=self.readonly,
            )
        self.engine_invoked = True
        self.result = await self._run(session_id, self.full_prompt)
        if self.result.get("idleTimedOut") and not self.cancel_ev.is_set():
            if not self.readonly:
                self.result["error"] = (
                    f"{self.result.get('error') or '上游连接静默超时'}；"
                    "写盘任务未自动重跑，请检查 git diff 后决定继续或回滚。"
                )
            else:
                self.job["idleRetried"] = True
                self._set_hud_progress("上游连接静默超时，正在重建连接自动续跑 (1/1)...")
                self.result, session_id = await self._retry_readonly_turn(
                    self.result, session_id,
                    "The previous upstream connection stalled after tool execution. "
                    "Continue from the latest tool output and provide your concise final response.",
                    self.full_prompt,
                )
        elif (
            self.readonly
            and self.eng == "agy"
            and self.result.get("errorKind") == "permission_denied"
            and not self.cancel_ev.is_set()
        ):
            self.job["permissionRetried"] = True
            self._set_hud_progress("AGY 只读模式触发权限拒绝，正在自动纠偏续跑 (1/1)...")
            denied_note = str(self.result.get("error") or "headless permission denied").splitlines()[0][:200]
            correction_prompt = (
                f"Your previous tool call was denied in headless read-only mode ({denied_note}). "
                "Do NOT call any external MCP tool, do NOT run shell/Bash/PowerShell commands, "
                "and do NOT read any path outside the workspace root. "
                "Use ONLY already-declared native read-only file/search tools inside the workspace "
                "to complete the analysis and return your concise final response."
            )
            self.result, session_id = await self._retry_readonly_turn(
                self.result, session_id, correction_prompt, self.full_prompt + "\n\n" + correction_prompt,
            )
        self._apply_result(session_id)

    def _apply_result(self, session_id: str) -> None:
        final_tid = str(self.result.get("threadId") or session_id)
        self.job["threadId"] = final_tid
        self.final_status = str(self.result.get("status") or "completed")
        self.job["error"] = str(self.result.get("error") or "")
        self.job["errorKind"] = self.result.get("errorKind") or ""
        if isinstance(self.result.get("geminiWebMeta"), dict):
            gw_meta = self.result["geminiWebMeta"]
            self.job["geminiWebMeta"] = gw_meta
            self.job["browserState"] = {
                k: v for k, v in (
                    ("visibility", gw_meta.get("pageVisibility")),
                    ("viewport", gw_meta.get("viewport")),
                    ("modelApplied", gw_meta.get("modelApplied")),
                    ("tabResetReason", gw_meta.get("tabResetReason")),
                    ("zeroSignalRetried", gw_meta.get("zeroSignalRetried") or None),
                ) if v not in (None, "")
            }
            self._apply_resolved_model(gw_meta.get("modelApplied"), gw_meta.get("thinkingLevelApplied"))
        if self.result.get("retryAfterSec") is not None:
            self.job["retryAfterSec"] = self.result["retryAfterSec"]
        if is_gemini_web_engine(self.eng) and (
            self.job["errorKind"] == "rate_limited"
            or (isinstance(self.result.get("retryAfterSec"), (int, float)) and float(self.result["retryAfterSec"]) > 0)
        ):
            cd_sec = float(self.result.get("retryAfterSec") or self.cfg.get("geminiWebCooldownSec") or 120)
            self.mgr._record_cooldown(self.eng, time.time() + max(30.0, cd_sec), "gemini_web_rate_limited")
        if self.trip_decision is not None:
            self.final_status = "interrupted"
            self.job["errorKind"] = "watchdog_tripped"
            self.job["error"] = f"Progress-Lease 熔断（{self.trip_decision.reason}）：{self.trip_decision.detail}"
        elif self.cancel_ev.is_set() and self.final_status == "completed":
            self.final_status = "interrupted"
        if isinstance(self.result.get("stderrTail"), list):
            self.job["stderrTail"] = self.result["stderrTail"][-10:]
        if final_tid and self.effective_conv_id and final_tid != self.effective_conv_id:
            self.usage = TurnUsage(self.eng, None)
        cur_usage = self.usage.update(self.result.get("tokenUsage"), self.result.get("cumulativeTokenUsage"))
        self.job["tokenUsage"] = _merge_replay_usage(self.replay_prior_usage, cur_usage)
        if self.usage.total:
            self.job["cumulativeTokenUsage"] = self.usage.total

    async def _verify(self) -> None:
        # Optional local verification command(s) (sequential, short-circuit on failure)
        if self.norm_verify_cmds and not self.readonly and self.final_status == "completed":
            self._set_hud_progress(f"本地验证: {self.norm_verify_cmds[0][:60]}")
            v_rc, v_out = await self.mgr._run_verify_cmds(self.project_root, self.norm_verify_cmds, cancel_event=self.cancel_ev)
            if self.cancel_ev.is_set():
                self.final_status = "interrupted"
            self.job["verifyExitCode"] = v_rc
            distill_on = is_token_saving_enabled("engineL0Distill", self.mgr.state)
            verify_spill = (
                spill_long_output(v_out, "", log_dir=self.mgr.state / "cmd_logs", threshold=4000)
                if v_rc != 0
                else None
            )
            compacted = compact_command_output(
                v_out,
                "",
                exit_code=v_rc,
                max_chars=1200 if distill_on else 8000,
                state_directory=self.mgr.state,
                spill_info=verify_spill,
            )
            self.verify_summary = str(compacted.get("summary") or "") if isinstance(compacted, dict) else str(compacted or "")

    async def _worker(self) -> None:
        capture = None
        log_token = None
        write_lock = None
        acquired = False
        root = Path(self.project_root_key)
        turn_id = ""
        try:
            capture = RawLog(self.mgr.state / "cmd_logs")
            log_token = current_log.set(capture)
            write_lock = _get_write_lock(self.project_root) if not self.readonly else None
            turn_id = await asyncio.to_thread(self.mgr._hud_title_turn_id)
            if write_lock is not None:
                acquired = write_lock.acquire(blocking=False)
                if not acquired:
                    raise RuntimeError("当前工作区已有另一个写盘引擎正在执行，已拦截并发写盘以防文件互相覆盖。请等待上一任务完成或改用只读协同。")
                await self._prepare_writes(root)

            await self._execute_engine()
            await self._verify()
            if self.result.get("rawLog"):
                capture.write(self.result["rawLog"])

            self.job["progress"] = f"[{self.badge}] finalizing"
        except Exception as exc:
            self.final_status = "failed"
            self.job["error"] = str(exc) or type(exc).__name__
            self.job["errorKind"] = "timeout" if isinstance(exc, TimeoutError) else "execution"
            self.job["progress"] = f"[{self.badge}] 失败: {str(exc)[:100]}"
            self.final_digest = f"[{self.badge}] 执行失败: {self.job['error']}"
        finally:
            try:
                await self._close_log(log_token, capture)
                # Include verification writes and finish the checkpoint while locked.
                await self._collect_changes(root)
            finally:
                self._publish_terminal(turn_id, write_lock if acquired else None)

    async def _close_log(self, log_token: Any, capture: RawLog | None) -> None:
        if log_token is not None:
            try:
                current_log.reset(log_token)
            except Exception as exc:
                self.job["notes"].append(f"重置日志上下文失败: {exc}")
        if capture is not None:
            try:
                if not capture.closed:
                    self.job["fullLogPath"] = await asyncio.to_thread(capture.finish, 1) or ""
                if capture.failed:
                    self.job["notes"].append("Raw log capture failed")
            except Exception as exc:
                self.job["notes"].append(f"关闭原始日志失败: {exc}")

    async def _collect_changes(self, root: Path) -> None:
        preimages = []
        if self.baselines:
            try:
                self.diff_info, preimages = await asyncio.to_thread(
                    collect_changes, root, self.baselines, self.cp_store, self.job["notes"],
                )
                self.job["changedFiles"] = self.diff_info["changedFiles"]
            except Exception as exc:
                self.job["notes"].append(f"Git 变更检测失败: {exc}")
        if self.cp_store is not None and (self.cp_id or preimages):
            try:
                self.cp_id = await asyncio.to_thread(
                    self.cp_store.finish_delegate, self.cp_id, preimages, project_root=root,
                    project=self.project_id, action=f"{self.eng}_delegate", context=self.checkpoint_context,
                    started_ts=self.job["createdTs"],
                )
                self.job["checkpointId"] = self.cp_id or ""
            except Exception as exc:
                self.job["notes"].append(f"记录改后快照哈希失败: {exc}")

    def _publish_terminal(self, turn_id: str, write_lock: Any) -> None:
        terminal: dict[str, Any] = {"status": "failed", "digest": self.final_digest}
        try:
            if write_lock is not None:
                try:
                    write_lock.release()
                except Exception as exc:
                    self.job["notes"].append(f"释放写锁失败: {exc}")
            assistant_text = str(self.result.get("assistantText") or "") if isinstance(self.result, dict) else ""
            terminal = finalize_terminal_job(
                self.mgr, self.job,
                final_status=self.final_status,
                final_digest=self.final_digest,
                assistant_text=assistant_text,
                diff_info=self.diff_info,
                verify_summary=self.verify_summary,
                active_watchdog=self.active_watchdog,
                engine_invoked=self.engine_invoked,
                save_session_fn=self._save_session,
                now_iso_fn=_now_iso,
                format_efficiency_fn=format_efficiency_summary_line,
                get_config_fn=get_multi_engine_config,
            )
        finally:
            if "finishedAt" not in terminal:
                try:
                    terminal.setdefault("finishedAt", _now_iso())
                except (Exception, asyncio.CancelledError):
                    terminal.setdefault("finishedAt", _now_iso())
            if "finishedTs" not in terminal:
                terminal.setdefault("finishedTs", time.time())
            terminal.setdefault("progress", f"[{self.badge}] {terminal['status']}")
            self.job.update(terminal)
            self._release_reserved_slot()
            self.done_ev.set()

        if self.engine_invoked:
            self.mgr._start_hud_worker(self._backfill_post_run_quota())
        if terminal["status"] in ("completed", "failed", "interrupted"):
            self.mgr._start_hud_worker(self.mgr._summarize_hud_text(self.job, assistant_text))
            self.mgr._start_hud_worker(self.mgr._generate_hud_title(
                self.job, self.visible_prompt, assistant_text, turn_id, scope=(self.norm_cid, self.project_root_key),
            ))

    async def _backfill_post_run_quota(self) -> None:
        try:
            quota_after = await self.mgr._capture_post_run_quota(self.eng)
        except (Exception, asyncio.CancelledError):
            return
        if not isinstance(quota_after, dict):
            return
        self.job["quotaAfter"] = quota_after
        await asyncio.to_thread(self.mgr._update_usage_quota_after, self.job_id, quota_after)
        tid = str(self.job.get("threadId") or "").strip()
        after_key = "codex5h" if self.eng == "codex" else ("agy5h" if self.eng == "agy" else "")
        after_5h = quota_after.get(after_key) if after_key else None
        if not (
            tid
            and isinstance(self.quota_before_5h, (int, float))
            and not isinstance(self.quota_before_5h, bool)
            and isinstance(after_5h, (int, float))
            and not isinstance(after_5h, bool)
            and math.isfinite(float(self.quota_before_5h))
            and math.isfinite(float(after_5h))
        ):
            return
        delta_5h = round(max(0.0, float(self.quota_before_5h) - float(after_5h)), 2)
        if delta_5h <= 0.0:
            return
        try:
            await asyncio.to_thread(self.mgr._apply_session_quota_delta, tid, delta_5h, self.current_turn)
        except Exception:
            pass

    def _on_worker_done(self, task: asyncio.Task[Any]) -> None:
        self.mgr._workers.discard(task)
        self._release_reserved_slot()
        if not self.done_ev.is_set():
            if not self.job.get("finishedAt"):
                try:
                    self.job["finishedAt"] = _now_iso()
                except Exception:
                    self.job["finishedAt"] = _now_iso()
            self.job["status"] = "interrupted"
            self.job["finishedTs"] = time.time()
            self.job["progress"] = f"[{self.badge}] interrupted"
            self.done_ev.set()

    async def _wait_for_result(self) -> dict[str, Any]:
        if self.grace > 0:
            try:
                await asyncio.wait_for(self.done_ev.wait(), timeout=float(self.grace))
            except asyncio.TimeoutError:
                pass
        if not self.done_ev.is_set():
            return {
                "jobId": self.job_id,
                "status": "running",
                "badge": self.job["badge"],
                "engine": self.eng,
                "model": self.job["model"],
                "effort": self.job["effort"],
                "progress": self.job["progress"],
                "message": f"[{self.job['badge']}] 任务仍在后台运行（已等待 {self.grace}s），请稍后调用 agent_job_status 查询结果或 agent_job_cancel 中止。",
                "pilotGuard": self.mgr.get_pilot_guard_watermark(self.cfg),
            }

        resp: dict[str, Any] = {
            "jobId": self.job_id,
            "status": self.job["status"],
            "badge": self.job["badge"],
            "engine": self.eng,
            "model": self.job["model"],
            "effort": self.job["effort"],
            "threadId": self.job["threadId"],
            "changedFiles": self.job["changedFiles"],
            "checkpointId": self.job["checkpointId"],
            "verifyExitCode": self.job["verifyExitCode"],
            "fullLogPath": self.job["fullLogPath"],
            "tokenUsage": self.job["tokenUsage"],
            "quotaAfter": self.job["quotaAfter"],
            "error": self.job["error"],
            "errorKind": self.job.get("errorKind", ""),
            "digest": self.job["digest"],
            "pilotGuard": self.mgr.get_pilot_guard_watermark(),
        }
        if "reviewPolicy" in self.job:
            resp["reviewPolicy"] = self.job["reviewPolicy"]
        if self.job.get("retryAfterSec") is not None:
            resp["retryAfterSec"] = self.job["retryAfterSec"]
        return resp


async def run_start_job(
    mgr: Any,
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
    norm_session_policy = str(session_policy or "auto").strip().lower()
    if norm_session_policy not in VALID_SESSION_POLICIES:
        norm_session_policy = "auto"
    eng, mdl, eff, cfg = _resolved_params or mgr._resolve_params(
        engine=engine,
        readonly=readonly,
        effort=effort,
        model=model,
        explicit_override=explicit_override,
        conversation_id=conversation_id,
    )
    state = _JobRunState(
        mgr=mgr,
        project_id=project_id,
        project_root=project_root,
        readonly=readonly,
        model=model,
        effort=effort,
        conversation_id=conversation_id,
        target_files=target_files,
        cp_store=cp_store,
        norm_session_policy=norm_session_policy,
        eng=eng,
        mdl=mdl,
        eff=eff,
        cfg=cfg,
    )
    state._reserve_slot()
    try:
        await state._prepare(
            prompt=prompt, anchors=anchors, relay_context=relay_context,
            moderator_take=moderator_take, verify_cmds=verify_cmds,
            timeout_sec=timeout_sec, wait_sec=wait_sec,
            explicit_override=explicit_override, connection_id=connection_id,
        )
        worker = asyncio.create_task(state._worker())
    except BaseException:
        state._rollback_unstarted_job()
        raise
    mgr._workers.add(worker)
    worker.add_done_callback(state._on_worker_done)
    return await state._wait_for_result()
