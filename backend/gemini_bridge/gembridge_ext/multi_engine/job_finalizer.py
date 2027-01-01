"""Build and persist a terminal job snapshot before the runner publishes it."""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

from ..effective_policy import resolve_effective_policy
from .common import _now_iso
from .delegate_guard import _count_unified_diff_lines, build_review_policy

logger = logging.getLogger(__name__)

_EXT_REVIEW_ENGINE_MAP = {
    "gemini_web": "gemini",
    "gemini_web_2": "gemini",
    "gemini": "gemini",
    "copilot_web": "copilot",
    "copilot": "copilot",
}


def _stamp_ext_review_if_applicable(mgr: Any, job: dict[str, Any], final_status: str) -> None:
    if final_status != "completed" or job.get("error") or not job.get("isReview"):
        return
    snap = job.get("planSnapshot")
    if not isinstance(snap, dict):
        return
    plan_id = str(snap.get("plan_id") or "").strip()
    arev = snap.get("approved_revision")
    cv = snap.get("change_version")
    if not plan_id or arev is None or cv is None:
        return
    mapped = _EXT_REVIEW_ENGINE_MAP.get(str(job.get("engine") or "").strip().lower())
    state_dir = getattr(mgr, "state", None)
    project_id = str(job.get("projectId") or "").strip()
    if not mapped or state_dir is None or not project_id:
        return
    try:
        from .. import plan_store

        plan_store.record_verification(
            state_dir,
            project_id,
            "ext_review",
            engines=[mapped],
            expected_plan_id=plan_id,
            expected_approved_revision=int(arev),
            expected_change_version=int(cv),
        )
    except Exception:
        logger.debug("External review verification stamp failed", exc_info=True)


def finalize_terminal_job(
    mgr: Any,
    job: dict[str, Any],
    *,
    final_status: str,
    final_digest: str,
    assistant_text: str,
    diff_info: dict[str, Any],
    verify_summary: str,
    active_watchdog: Any,
    engine_invoked: bool,
    save_session_fn: Callable[..., None],
    now_iso_fn: Callable[[], str],
    format_efficiency_fn: Callable[..., str],
    get_config_fn: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    badge = job["badge"]
    if not final_status or final_status == "running":
        final_status = "failed"
    try:
        if job["engine"] in ("codex", "agy") and (job.get("tokenUsage") or active_watchdog is not None):
            try:
                formatter = (
                    active_watchdog.format_efficiency_summary
                    if active_watchdog is not None else format_efficiency_fn
                )
                eff_note = formatter(
                    duration_s=max(0.0, time.time() - job["createdTs"]),
                    token_usage=job.get("tokenUsage"),
                    quota_delta_5h=None,
                )
                if eff_note:
                    job["notes"].append(eff_note)
            except Exception as exc:
                job["notes"].append(f"效率摘要失败: {exc}")

        try:
            job.pop("reviewPolicy", None)
            policy = None
            diff_lines = _count_unified_diff_lines(str(diff_info.get("diffSummary") or ""))
            if not job["readonly"]:
                live = resolve_effective_policy(mgr.state, get_config_fn=get_config_fn)
                policy = job["reviewPolicy"] = build_review_policy(
                    live.review_mode, gemini_web_enabled=live.gemini_web_enabled,
                    changed_files=job["changedFiles"], final_status=final_status,
                    diff_lines=diff_lines,
                    verify_exit_code=job.get("verifyExitCode"), job_id=job.get("jobId", ""),
                    copilot_mode=live.cw_review_mode, copilot_web_enabled=live.copilot_web_enabled,
                )
            if policy and policy["tag"]:
                rev_tag, rev_decision = policy["tag"], policy["decision"]
                cw_tag, cw_decision = policy.get("cwTag", ""), policy.get("cwDecision", "")
                if rev_decision == "needed":
                    cw_hint = f"（并发 copilot_web: cwReview={cw_tag}）" if cw_decision == "needed" else ""
                    job["notes"].append(
                        f"[闭环审查 | {rev_tag}] 调 agent_consult(engine=gemini_web,review=True) 盲审，修后同会话复审至无 P0-P2{cw_hint}（用户要求跳过除外）。"
                    )
                elif cw_decision == "needed":
                    job["notes"].append(
                        f"[闭环审查 | review={rev_tag} | cwReview={cw_tag}] 仅触发 Copilot Web 审查：调 agent_consult(engine=copilot_web,review=True)（用户要求跳过除外）。"
                    )
                elif "skip" in (rev_decision, cw_decision):
                    job["notes"].append(
                        f"[闭环审查 | {rev_tag}] 命中免审边界，跳过盲审（用户要求除外）。"
                    )
                else:
                    job["notes"].append("[闭环审查 | off] 当前策略无自动外审，显式要求除外。")
                from .delegate_guard import classify_closed_loop_review
                from .pilot_policy import build_host_self_audit_hint
                _, audit_dec = classify_closed_loop_review(
                    live.scout_audit_mode, changed_files=job["changedFiles"], diff_lines=diff_lines,
                )
                if audit_dec == "needed" or "needed" in (rev_decision, cw_decision):
                    modes = (live.scout_available, live.scout_read_mode, live.scout_audit_mode)
                    hint = build_host_self_audit_hint(mgr.state, modes=modes)
                    if hint not in job["notes"]:
                        job["notes"].append(hint)
        except Exception as exc:
            job["notes"].append(f"闭环审查分类失败: {exc}")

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
        job.pop("_liveBaselineCache", None)
        job.pop("_liveBaselines", None)
        terminal = dict(job, status=final_status, digest=final_digest,
                        finishedAt=now_iso_fn(), finishedTs=time.time())
        if final_status != "failed":
            terminal["progress"] = f"[{badge}] {final_status}"
        elif not str(job.get("progress") or "").startswith(f"[{badge}] 失败:"):
            err = str(job.get("error") or "")
            terminal["progress"] = f"[{badge}] 失败: {err[:100]}" if err else f"[{badge}] failed"
        if terminal.get("threadId") and engine_invoked:
            try:
                save_session_fn(
                    str(terminal["threadId"]),
                    digest_text=final_digest or assistant_text,
                    quota_after=terminal.get("quotaAfter"),
                    changed_files=terminal.get("changedFiles") or [],
                    last_status=final_status,
                )
            except Exception as exc:
                job["notes"].append(f"保存会话状态失败: {exc}")
        try:
            mgr._persist_usage_record(terminal, assistant_text=assistant_text)
        except Exception as exc:
            job["notes"].append(f"持久化用量记录失败: {exc}")
        _stamp_ext_review_if_applicable(mgr, terminal, final_status)
        return terminal
    except Exception as exc:
        job["notes"].append(f"终态整理异常: {exc}")
        job.pop("_liveBaselineCache", None)
        job.pop("_liveBaselines", None)
        return dict(
            job,
            status=final_status,
            error=job.get("error") or str(exc),
            errorKind=job.get("errorKind") or "finalization",
            digest=final_digest or job.get("digest") or f"[{badge}] 终态整理异常: {exc}",
            finishedAt=_now_iso(),
            finishedTs=time.time(),
            progress=f"[{badge}] {final_status}",
        )
