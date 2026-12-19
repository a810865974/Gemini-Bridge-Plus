"""Background job execution pipeline for MultiEngineManager."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import re
import shutil
import stat
import sys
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
    DEFAULT_TURN_TIMEOUT_SEC,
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
    spill_long_output,
)
from .config import get_multi_engine_config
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
from .digest import _distill_diff_with_flash
from .gemini_web_runner import run_gemini_web_consult
from .git_baseline import capture_baselines, collect_changes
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
from .runtime import _terminate_subprocess_tree
from .session_router import SessionRouteDecision, decide_session_route
from .usage import TurnUsage

VALID_SESSION_POLICIES = {"auto", "resume", "fresh_with_handoff", "fresh_clean"}


def _mgr_attr(name: str, default: Any) -> Any:
    """Resolve symbol through manager module so monkeypatches on manager.* remain effective."""
    mod = sys.modules.get("gemini_bridge.gembridge_ext.multi_engine.manager")
    return getattr(mod, name, default) if mod is not None else default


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
    utf8_env_fn = _mgr_attr("_utf8_env", _utf8_env)
    ps_re = _mgr_attr("_POWERSHELL_SYNTAX_RE", _POWERSHELL_SYNTAX_RE)
    terminate_tree = _mgr_attr("_terminate_subprocess_tree", _terminate_subprocess_tree)
    kwargs: dict[str, Any] = {
        "cwd": str(cwd.resolve()),
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.STDOUT,
        "env": utf8_env_fn(),
    }
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    proc: asyncio.subprocess.Process | None = None
    try:
        if os.name == "nt" and ps_re.search(cmd):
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
            await terminate_tree(proc)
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
        await terminate_tree(proc)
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

    resolve_files_fn = _mgr_attr("resolve_effective_files", resolve_effective_files)
    route_tracked = (
        resolve_files_fn(
            prompt=str(prompt or ""),
            project_root=project_root,
            target_files=target_files,
            anchors=anchors,
        )
        if (effective_conv_id and norm_session_policy == "auto" and not is_web_engine(eng))
        else []
    )
    decide_route_fn = _mgr_attr("decide_session_route", decide_session_route)
    session_route: SessionRouteDecision = decide_route_fn(
        policy=norm_session_policy,
        engine=eng,
        prev_sess=prev_sess if effective_conv_id else None,
        conv_id=effective_conv_id,
        project_root=project_root,
        tracked_files=route_tracked,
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
    high_risk_fn = _mgr_attr("is_high_risk_task", is_high_risk_task)
    high_risk = high_risk_fn(str(prompt or ""), file_facts_for_check)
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
    reviewer_mod = _mgr_attr("ai_reviewer", ai_reviewer)
    review_fn = _mgr_attr("review_delegate_request", review_delegate_request)
    try:
        review_cfg = reviewer_mod.load_review_config(mgr.state)
        resolve_fn = getattr(reviewer_mod, "resolve_llm_timeout", ai_reviewer.resolve_llm_timeout)
        shared_timeout = resolve_fn(review_cfg)
        review_coro = asyncio.to_thread(
            review_fn,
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
        verify_missing_fn = _mgr_attr("verify_missing_paths", verify_missing_paths)
        verified_missing = verify_missing_fn(review.get("missingPaths") or [], root_path)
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
        resolve_eff_fn = _mgr_attr("_resolve_supported_effort", _resolve_supported_effort)
        eff = resolve_eff_fn(suggestion, mdl, cached_codex_models) if eng == "codex" else suggestion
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
    hygiene_fn = _mgr_attr("build_hygiene_prefix", build_hygiene_prefix)
    prefix = hygiene_fn(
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
    if auto_outline_block and not is_web_engine(eng):
        prefix = prefix.rstrip() + "\n" + auto_outline_block + "\n\n"
    if guard_enabled and not is_web_engine(eng):
        budget_fn = _mgr_attr("format_budget_hint", format_budget_hint)
        prefix = prefix.rstrip() + "\n" + budget_fn(tracked_files) + "\n\n"
    full_prompt = prefix + body
    if not is_gemini_web_engine(eng) and readonly and anchors and len(full_prompt) < prompt_max_chars:
        inline_fn = _mgr_attr("_inline_anchor_slices", _inline_anchor_slices)
        full_prompt = inline_fn(full_prompt, anchors, project_root, max_chars=prompt_max_chars)
    return full_prompt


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
            resume_idle_seconds = round(max(0.0, float(job_created_ts) - float(raw_prev_ts)), 1)

    cp_cls = _mgr_attr("CheckpointStore", CheckpointStore)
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
            if cp_cls._path_within_root(str(fp_cf), root_p_refresh):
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

    mgr._save_session_entry(tid, {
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
    if not explicit_override:
        cd_msg = mgr._check_cooldown(eng)
        if cd_msg:
            raise RuntimeError(cd_msg)

    cached_codex_models: list[dict[str, Any]] = []
    if eng == "codex":
        if mgr._models_cache is not None and isinstance(mgr._models_cache[1], dict):
            cached_codex_models = list(mgr._models_cache[1].get("codexModels") or [])
        resolve_eff_fn = _mgr_attr("_resolve_supported_effort", _resolve_supported_effort)
        eff = resolve_eff_fn(eff, mdl, cached_codex_models)

    # Bind session resumption strictly to (connection_id, project_root, engine) + model guard
    project_root_key = str(Path(project_root).resolve())
    norm_cid = str(connection_id or "").strip()
    prompt_notes: list[str] = []
    effective_conv_id, prev_sess, handoff_source_sess, session_route = _resolve_session_and_route(
        mgr,
        conversation_id=conversation_id,
        connection_id=norm_cid,
        project_root=project_root,
        project_root_key=project_root_key,
        eng=eng,
        mdl=mdl,
        norm_session_policy=norm_session_policy,
        prompt=prompt,
        target_files=target_files,
        anchors=anchors,
        prompt_notes=prompt_notes,
    )
    turn_usage_cls = _mgr_attr("TurnUsage", TurnUsage)
    usage = turn_usage_cls(eng, prev_sess if effective_conv_id else None)

    quotas_5h = mgr._get_latest_5h_quotas()
    quota_before_5h = quotas_5h.get(eng)
    quota_facts = {"codex5h": quotas_5h.get("codex"), "agy5h": quotas_5h.get("agy")}
    auto_outline_block = ""
    tracked_files: list[str] = []
    guard_enabled = bool(cfg.get("delegateGuardrails", True))
    effort_policy = str(
        cfg.get("geminiWebEffortPolicy" if is_gemini_web_engine(eng) else f"{eng}EffortPolicy") or "auto"
    ).strip().lower()
    guard_decision = None
    if not readonly and guard_enabled:
        eval_guard_fn = _mgr_attr("evaluate_delegate_guard", evaluate_delegate_guard)
        guard_decision = eval_guard_fn(
            engine=eng,
            prompt=str(prompt or ""),
            project_root=project_root,
            target_files=target_files,
            anchors=anchors,
            effort=eff,
            prev_sess=prev_sess if effective_conv_id else None,
            effective_conv_id=effective_conv_id,
        )
        eff = guard_decision.effort
        prompt_notes.extend(guard_decision.notes)
        auto_outline_block = guard_decision.auto_outline_block
        tracked_files = guard_decision.effective_files
    else:
        resolve_files_fn = _mgr_attr("resolve_effective_files", resolve_effective_files)
        tracked_files = resolve_files_fn(
            prompt=str(prompt or ""),
            project_root=project_root,
            target_files=target_files,
            anchors=anchors,
        )

    enabled_engines = {
        "codex": bool(cfg.get("codexEnabled", True)),
        "agy": bool(cfg.get("agyEnabled", True)),
        "gemini_web": bool(cfg.get("geminiWebEnabled", True) or cfg.get("geminiWeb2Enabled", False)),
        "copilot_web": bool(cfg.get("copilotWebEnabled", True)),
    }
    eff, mdl = await _run_preflight_review(
        mgr,
        eng=eng,
        mdl=mdl,
        eff=eff,
        readonly=readonly,
        guard_enabled=guard_enabled,
        explicit_override=explicit_override,
        effort_policy=effort_policy,
        prompt=prompt,
        project_root=project_root,
        conversation_id=conversation_id,
        effective_conv_id=effective_conv_id,
        prev_sess=prev_sess,
        guard_decision=guard_decision,
        tracked_files=tracked_files,
        anchors=anchors,
        quota_before_5h=quota_before_5h,
        quota_facts=quota_facts,
        cached_codex_models=cached_codex_models,
        prompt_notes=prompt_notes,
        enabled_engines=enabled_engines,
    )

    norm_verify_cmds: list[str] = [str(c).strip() for c in (verify_cmds or []) if str(c).strip()]

    default_t = cfg.get("defaultTimeoutSec", DEFAULT_TURN_TIMEOUT_SEC)
    t_sec = max(0, int(default_t if timeout_sec is None else timeout_sec))
    grace = max(5, min(40, int(wait_sec if wait_sec is not None else cfg["syncGraceSec"])))
    badge = mgr._format_badge(eng, mdl, eff)
    job_id = f"me_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
    cancel_ev = asyncio.Event()
    done_ev = asyncio.Event()

    compact_prompt = bool(cfg.get("promptHygiene", False))
    inject_repo_map = bool(cfg.get("injectRepoMap", True))
    relay_clean = str(relay_context or "").strip()
    take_clean = str(moderator_take or "").strip()
    current_turn, retry_round, discuss_round = _compute_lineage_rounds(
        cfg=cfg,
        readonly=readonly,
        effective_conv_id=effective_conv_id,
        prev_sess=prev_sess,
        handoff_source_sess=handoff_source_sess,
        relay_clean=relay_clean,
        prompt_notes=prompt_notes,
    )

    prompt_max_chars = PROMPT_MAX_CHARS if compact_prompt else 120_000
    prompt_warn_chars = PROMPT_WARN_CHARS if compact_prompt else 80_000
    visible_prompt = str(prompt or "").strip()

    full_prompt = await asyncio.to_thread(
        _build_job_prompt,
        readonly=readonly,
        norm_verify_cmds=norm_verify_cmds,
        target_files=target_files,
        anchors=anchors,
        eng=eng,
        effective_conv_id=effective_conv_id,
        project_root=project_root,
        compact_prompt=compact_prompt,
        inject_repo_map=inject_repo_map,
        project_id=project_id,
        visible_prompt=visible_prompt,
        session_route=session_route,
        relay_clean=relay_clean,
        auto_outline_block=auto_outline_block,
        guard_enabled=guard_enabled,
        tracked_files=tracked_files,
        prompt_max_chars=prompt_max_chars,
    )
    if len(full_prompt) > prompt_max_chars:
        raise ValueError(
            f"Prompt 长度（{len(full_prompt)} 字符）超过上限 {prompt_max_chars} 字符，已本地拦截；请精简描述并改传 anchors 文件行号。"
        )
    if len(full_prompt) > prompt_warn_chars:
        prompt_notes.append(f"本次 Prompt 较长（{len(full_prompt)} 字符），建议下次改传 anchors 以减少输入 Token。")

    now_iso_fn = _mgr_attr("_now_iso", _now_iso)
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
        "createdAt": now_iso_fn(),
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
    mgr._jobs[job_id] = job
    mgr._cancel_events[job_id] = cancel_ev
    mgr._done_events[job_id] = done_ev
    mgr._prune_jobs()
    mgr._start_hud_worker(mgr._summarize_hud_text(job, visible_prompt, is_prompt=True))
    if readonly and take_clean:
        mgr._start_hud_worker(mgr._summarize_hud_text(job, take_clean, is_take=True))

    active_watchdog: ProgressLeaseWatchdog | None = None
    trip_decision: TripDecision | None = None
    merge_usage_fn = _mgr_attr("_merge_replay_usage", _merge_replay_usage)
    cp_cls = _mgr_attr("CheckpointStore", CheckpointStore)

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

    def _apply_resolved_model(applied_model: Any, applied_effort: Any, *, publish_live: bool = False) -> None:
        nonlocal badge
        m_str = str(applied_model or "").strip()
        e_str = str(applied_effort or "").strip()
        if not m_str and not e_str:
            return
        changed = False
        if m_str and job.get("model") != m_str:
            job["model"] = m_str
            changed = True
        if e_str and job.get("effort") != e_str:
            job["effort"] = e_str
            changed = True
        elif m_str and str(job.get("effort") or "").strip().lower() == "auto":
            job["effort"] = ""
            changed = True
        new_badge = mgr._format_badge(eng, job["model"], job["effort"])
        if new_badge != badge or job.get("badge") != new_badge:
            badge = new_badge
            job["badge"] = new_badge
            changed = True
        if publish_live and changed and job.get("status") == "running":
            from ...permission_engine import executing_job

            call = executing_job.get()
            live_call_id = call[0] if call else ""

            async def _publish() -> None:
                try:
                    from ...control_store import Store

                    store = await asyncio.to_thread(Store, mgr.state / "control.sqlite3")
                    if job.get("status") != "running":
                        return
                    runtime_key = store.engine_live_runtime_key()
                    if not runtime_key:
                        return
                    projection = {
                        key: job.get(key)
                        for key in ("jobId", "engine", "model", "effort", "readonly", "projectId", "createdAt", "promptPreview")
                    }
                    projection.update(status="running", startedTs=job.get("createdTs") or 0.0)
                    await asyncio.to_thread(store.publish_engine_prompt_summary, projection, runtime_key, live_call_id)
                except Exception:
                    pass

            mgr._start_hud_worker(_publish())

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
        merged_usage = merge_usage_fn(replay_prior_usage, cur_usage)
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
            if not cp_cls._path_within_root(str(resolved), root_p):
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

    async def _run(session_id: str, request_prompt: str) -> dict[str, Any]:
        options = dict(
            cwd=project_root, prompt=request_prompt, readonly=readonly, model=mdl, effort=eff,
            timeout_sec=t_sec, idle_timeout_sec=DEFAULT_IDLE_TIMEOUT_SEC, cancel_event=cancel_ev,
            on_progress=_on_progress, on_token_usage=_on_token_usage, on_event=_on_event,
            on_tool_result=_on_tool_result, on_file_changed=_on_file_changed,
            on_text=_on_text, on_stderr=_on_stderr, on_cumulative_usage=_on_cumulative_usage,
        )
        if eng == "codex":
            return await mgr.codex.run_turn(thread_id=session_id, **options)
        if is_gemini_web_engine(eng):
            gw_fn = _mgr_attr("run_gemini_web_consult", run_gemini_web_consult)
            return await gw_fn(
                prompt=request_prompt,
                engine=eng,
                routing_prompt=visible_prompt,
                explicit_model=model,
                explicit_effort=effort,
                conversation_id=session_id,
                force_new_chat=(
                    norm_session_policy in ("fresh_clean", "fresh_with_handoff")
                    or (bool(str(conversation_id or "").strip()) and not session_id)
                ),
                timeout_sec=t_sec,
                config=cfg,
                cancel_event=cancel_ev,
                on_progress=_on_progress,
                on_text=_on_text,
                on_event=_on_event,
                on_model_applied=lambda m, e: _apply_resolved_model(m, e, publish_live=True),
            )
        if eng == "copilot_web":
            cw_fn = _mgr_attr("run_copilot_web_consult", run_copilot_web_consult)
            return await cw_fn(
                prompt=request_prompt,
                model=mdl,
                project_root=project_root,
                target_files=target_files,
                timeout_sec=t_sec,
                config=cfg,
                cancel_event=cancel_ev,
                on_progress=_on_progress,
                on_text=_on_text,
                on_model_applied=lambda m, e: _apply_resolved_model(m, e, publish_live=True),
            )
        agy_fn = _mgr_attr("run_agy_headless", run_agy_headless)
        return await agy_fn(conversation_id=session_id, on_file_read=_on_file_read, **options)

    def _save_session(
        tid: str,
        *,
        digest_text: str = "",
        quota_after: dict[str, Any] | None = None,
        changed_files: list[str] | None = None,
        last_status: str = "",
    ) -> None:
        _persist_session_state(
            mgr,
            tid,
            usage=usage,
            active_watchdog=active_watchdog,
            eng=eng,
            mdl=mdl,
            readonly=readonly,
            project_id=project_id,
            project_root_key=project_root_key,
            norm_cid=norm_cid,
            effective_conv_id=effective_conv_id,
            prev_sess=prev_sess,
            handoff_source_sess=handoff_source_sess,
            session_route=session_route,
            quota_before_5h=quota_before_5h,
            tracked_files=tracked_files,
            observed_read_meta=observed_read_meta,
            current_turn=current_turn,
            retry_round=retry_round,
            discuss_round=discuss_round,
            relay_clean=relay_clean,
            job_created_ts=job["createdTs"],
            digest_text=digest_text,
            quota_after=quota_after,
            changed_files=changed_files,
            last_status=last_status,
        )

    async def _worker() -> None:
        nonlocal usage, cumulative, replay_prior_usage, active_watchdog, trip_decision
        final_status = "interrupted"
        final_digest = ""
        raw_log_cls = _mgr_attr("RawLog", RawLog)
        cur_log_var = _mgr_attr("current_log", current_log)
        capture = raw_log_cls(mgr.state / "cmd_logs")
        log_token = cur_log_var.set(capture)
        get_lock_fn = _mgr_attr("_get_write_lock", _get_write_lock)
        write_lock = get_lock_fn(project_root) if not readonly else None
        acquired = False
        baselines = {}
        cp_id: str | None = None
        context = {}
        root = Path(project_root_key)
        diff_info: dict[str, Any] = {"changedFiles": [], "diffSummary": "", "diffTruncated": False}
        verify_summary = ""
        res: dict[str, Any] = {}
        turn_id = ""
        engine_invoked = False
        try:
            turn_id = await asyncio.to_thread(mgr._hud_title_turn_id)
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
                    if not cp_cls._path_within_root(str(cand), root):
                        raise PermissionError(
                            f"拒绝越界 target_files 路径 {raw_f!r}：目标文件必须位于当前项目目录内。"
                        )
                    targets.append(cand.resolve())
                capture_base_fn = _mgr_attr("capture_baselines", capture_baselines)
                baselines = await asyncio.to_thread(
                    capture_base_fn, root, targets, job["notes"], cp_store.root if cp_store else None,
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
            if guard_enabled and not is_web_engine(eng):
                watchdog_cls = _mgr_attr("ProgressLeaseWatchdog", ProgressLeaseWatchdog)
                active_watchdog = watchdog_cls(
                    declared_targets=tracked_files,
                    error_loop_limit=2 if not readonly else 3,
                    readonly=readonly,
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
                        replay_prior_usage = merge_usage_fn(replay_prior_usage, attempt_usage)
                        usage = turn_usage_cls(eng, None)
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
                    replay_prior_usage = merge_usage_fn(replay_prior_usage, attempt_usage)
                    usage = turn_usage_cls(eng, None)
                    cumulative = None
                    observed_read_meta.clear()
                    res = await _run("", full_prompt + "\n\n" + correction_prompt)

            final_tid = str(res.get("threadId") or session_id)
            job["threadId"] = final_tid
            final_status = str(res.get("status") or "completed")
            job["error"] = str(res.get("error") or "")
            job["errorKind"] = res.get("errorKind") or ""
            if isinstance(res.get("geminiWebMeta"), dict):
                gw_meta = res["geminiWebMeta"]
                job["geminiWebMeta"] = gw_meta
                job["browserState"] = {
                    k: v for k, v in (
                        ("visibility", gw_meta.get("pageVisibility")),
                        ("viewport", gw_meta.get("viewport")),
                        ("modelApplied", gw_meta.get("modelApplied")),
                        ("tabResetReason", gw_meta.get("tabResetReason")),
                        ("zeroSignalRetried", gw_meta.get("zeroSignalRetried") or None),
                    ) if v not in (None, "")
                }
                _apply_resolved_model(gw_meta.get("modelApplied"), gw_meta.get("thinkingLevelApplied"))
            if res.get("retryAfterSec") is not None:
                job["retryAfterSec"] = res["retryAfterSec"]
            if is_gemini_web_engine(eng) and (
                job["errorKind"] == "rate_limited"
                or (isinstance(res.get("retryAfterSec"), (int, float)) and float(res["retryAfterSec"]) > 0)
            ):
                cd_sec = float(res.get("retryAfterSec") or cfg.get("geminiWebCooldownSec") or 120)
                mgr._record_cooldown(eng, time.time() + max(30.0, cd_sec), "gemini_web_rate_limited")
            if trip_decision is not None:
                final_status = "interrupted"
                job["errorKind"] = "watchdog_tripped"
                job["error"] = f"Progress-Lease 熔断（{trip_decision.reason}）：{trip_decision.detail}"
            if isinstance(res.get("stderrTail"), list):
                job["stderrTail"] = res["stderrTail"][-10:]
            if final_tid and effective_conv_id and final_tid != effective_conv_id:
                usage = turn_usage_cls(eng, None)
            cur_usage = usage.update(res.get("tokenUsage"), res.get("cumulativeTokenUsage"))
            job["tokenUsage"] = merge_usage_fn(replay_prior_usage, cur_usage)
            if usage.total:
                job["cumulativeTokenUsage"] = usage.total
            if final_tid:
                _save_session(
                    final_tid,
                    digest_text=str(res.get("assistantText") or ""),
                    last_status=final_status,
                )

            # Optional local verification command(s) (sequential, short-circuit on failure)
            if norm_verify_cmds and not readonly and final_status == "completed":
                _on_progress(f"本地验证: {norm_verify_cmds[0][:60]}")
                v_rc, v_out = await mgr._run_verify_cmds(project_root, norm_verify_cmds, cancel_event=cancel_ev)
                if cancel_ev.is_set():
                    final_status = "interrupted"
                job["verifyExitCode"] = v_rc
                token_saving_fn = _mgr_attr("is_token_saving_enabled", is_token_saving_enabled)
                distill_on = token_saving_fn("engineL0Distill", mgr.state)
                spill_fn = _mgr_attr("spill_long_output", spill_long_output)
                compact_fn = _mgr_attr("compact_command_output", compact_command_output)
                verify_spill = (
                    spill_fn(v_out, "", log_dir=mgr.state / "cmd_logs", threshold=4000)
                    if v_rc != 0
                    else None
                )
                compacted = compact_fn(
                    v_out,
                    "",
                    exit_code=v_rc,
                    max_chars=1200 if distill_on else 8000,
                    state_directory=mgr.state,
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
                cur_log_var.reset(log_token)
                if not capture.closed:
                    job["fullLogPath"] = capture.finish(1) or ""
                if capture.failed:
                    job["notes"].append("Raw log capture failed")
                preimages = []
                if baselines:
                    try:
                        collect_fn = _mgr_attr("collect_changes", collect_changes)
                        diff_info, preimages = await asyncio.to_thread(
                            collect_fn, root, baselines, cp_store, job["notes"],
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
                terminal: dict[str, Any] | None = None
                assistant_text = ""
                try:
                    assistant_text = str(res.get("assistantText") or "") if isinstance(res, dict) else ""
                    if eng in ("codex", "agy") and (job.get("tokenUsage") or active_watchdog is not None):
                        duration_s = max(0.0, time.time() - float(job.get("createdTs") or time.time()))
                        if active_watchdog is not None:
                            eff_note = active_watchdog.format_efficiency_summary(
                                duration_s=duration_s,
                                token_usage=job.get("tokenUsage"),
                                quota_delta_5h=None,
                            )
                        else:
                            eff_line_fn = _mgr_attr("format_efficiency_summary_line", format_efficiency_summary_line)
                            eff_note = eff_line_fn(
                                duration_s=duration_s,
                                token_usage=job.get("tokenUsage"),
                                quota_delta_5h=None,
                            )
                        if eff_note:
                            job["notes"].append(eff_note)
                    if (
                        not readonly
                        and final_status == "completed"
                        and job.get("verifyExitCode") in (None, 0)
                        and job["changedFiles"]
                    ):
                        get_cfg_fn = _mgr_attr("get_multi_engine_config", get_multi_engine_config)
                        latest_cfg = get_cfg_fn(mgr.state, include_env=False)
                        from .delegate_guard import classify_closed_loop_review
                        diff_text = str(diff_info.get("diffSummary") or "")
                        diff_lines = sum(
                            1 for ln in diff_text.splitlines()
                            if (ln.startswith("+") and not ln.startswith("+++"))
                            or (ln.startswith("-") and not ln.startswith("---"))
                        )
                        rev_tag, rev_decision = classify_closed_loop_review(
                            latest_cfg.get("geminiWebClosedLoopReview", "smart"),
                            gemini_web_enabled=bool(
                                latest_cfg.get("geminiWebEnabled", True)
                                or latest_cfg.get("geminiWeb2Enabled", False)
                            ),
                            changed_files=job["changedFiles"],
                            diff_lines=diff_lines,
                        )
                        if rev_decision == "needed":
                            job["notes"].append(
                                f"[闭环审查 | {rev_tag}] 请用 gemini_web 盲审本次改动并在修复后同会话复审至无 P0/P1/P2（除非用户本轮显式要求跳过）。"
                            )
                        elif rev_decision == "skip":
                            job["notes"].append(
                                f"[闭环审查 | {rev_tag}] 本次改动命中免审边界，默认跳过自动盲审（除非用户本轮显式要求审查）。"
                            )
                        else:
                            job["notes"].append(
                                "[闭环审查 | off] 控制台已关闭自动闭环审查，请直接验收交付，勿自动调用 gemini_web 审查（除非用户本轮显式要求）。"
                            )
                    if not final_digest or job["changedFiles"]:
                        try:
                            final_digest = mgr._build_l0_digest(
                                job={**job, "status": final_status},
                                assistant_text=assistant_text,
                                diff_info=diff_info, verify_summary=verify_summary,
                            )
                        except Exception as exc:
                            job["notes"].append(f"构建摘要失败: {exc}")
                            final_digest = final_digest or job["error"] or str(exc)
                    terminal = dict(job, status=final_status, digest=final_digest,
                                    finishedAt=now_iso_fn(), finishedTs=time.time())
                    if final_status != "failed":
                        terminal["progress"] = f"[{badge}] {final_status}"
                    if terminal.get("threadId") and engine_invoked:
                        try:
                            _save_session(
                                str(terminal["threadId"]),
                                digest_text=final_digest or assistant_text,
                                quota_after=terminal.get("quotaAfter"),
                                changed_files=terminal.get("changedFiles") or [],
                                last_status=final_status,
                            )
                        except Exception as exc:
                            notes_copy = list(terminal.get("notes") or [])
                            notes_copy.append(f"保存会话状态失败: {exc}")
                            terminal["notes"] = notes_copy
                            job["notes"] = notes_copy
                    try:
                        mgr._persist_usage_record(terminal, assistant_text=assistant_text)
                    except Exception as exc:
                        notes_copy = list(terminal.get("notes") or [])
                        notes_copy.append(f"持久化用量记录失败: {exc}")
                        terminal["notes"] = notes_copy
                        job["notes"] = notes_copy
                except Exception as exc:
                    fallback_status = final_status if final_status != "running" else "failed"
                    job.setdefault("notes", []).append(f"终态整理异常: {exc}")
                    terminal = dict(
                        job,
                        status=fallback_status,
                        error=job.get("error") or str(exc),
                        errorKind=job.get("errorKind") or "finalization",
                        digest=final_digest or job.get("digest") or f"[{badge}] 终态整理异常: {exc}",
                        finishedAt=now_iso_fn(),
                        finishedTs=time.time(),
                    )
                    if fallback_status != "failed":
                        terminal["progress"] = f"[{badge}] {fallback_status}"
                    else:
                        terminal["progress"] = f"[{badge}] 失败: {str(exc)[:100]}"
                finally:
                    if terminal is None:
                        fallback_status = final_status if final_status != "running" else "interrupted"
                        terminal = dict(
                            job,
                            status=fallback_status,
                            digest=final_digest or job.get("digest") or "",
                            finishedAt=now_iso_fn(),
                            finishedTs=time.time(),
                        )
                        if fallback_status != "failed":
                            terminal["progress"] = f"[{badge}] {fallback_status}"
                    job.update(terminal)
                    done_ev.set()

                async def _backfill_post_run_quota() -> None:
                    try:
                        quota_after = await mgr._capture_post_run_quota(eng)
                    except (Exception, asyncio.CancelledError):
                        return
                    if not isinstance(quota_after, dict):
                        return
                    job["quotaAfter"] = quota_after
                    await asyncio.to_thread(mgr._update_usage_quota_after, job_id, quota_after)

                if engine_invoked:
                    mgr._start_hud_worker(_backfill_post_run_quota())
                if final_status in ("completed", "failed", "interrupted"):
                    mgr._start_hud_worker(mgr._summarize_hud_text(job, assistant_text))
                    mgr._start_hud_worker(mgr._generate_hud_title(
                        job, visible_prompt, assistant_text, turn_id, scope=(norm_cid, project_root_key),
                    ))

    worker = asyncio.create_task(_worker())
    mgr._workers.add(worker)
    worker.add_done_callback(mgr._workers.discard)

    watermark = mgr.get_pilot_guard_watermark(cfg)
    try:
        await asyncio.wait_for(done_ev.wait(), timeout=float(grace))
    except asyncio.TimeoutError:
        return {
            "jobId": job_id,
            "status": "running",
            "badge": job["badge"],
            "engine": eng,
            "model": job["model"],
            "effort": job["effort"],
            "progress": job["progress"],
            "message": f"[{job['badge']}] 任务仍在后台运行（已等待 {grace}s），请稍后调用 agent_job_status 查询结果或 agent_job_cancel 中止。",
            "pilotGuard": watermark,
        }

    resp: dict[str, Any] = {
        "jobId": job_id,
        "status": job["status"],
        "badge": job["badge"],
        "engine": eng,
        "model": job["model"],
        "effort": job["effort"],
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
        "pilotGuard": mgr.get_pilot_guard_watermark(cfg),
    }
    if job.get("retryAfterSec") is not None:
        resp["retryAfterSec"] = job["retryAfterSec"]
    return resp
