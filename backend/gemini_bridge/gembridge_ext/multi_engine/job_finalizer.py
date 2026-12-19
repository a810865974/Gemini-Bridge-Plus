"""Build and persist a terminal job snapshot before the runner publishes it."""
from __future__ import annotations

import time
from typing import Any, Callable

from .common import _now_iso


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
            if (
                not job["readonly"]
                and final_status == "completed"
                and job.get("verifyExitCode") in (None, 0)
                and job["changedFiles"]
            ):
                latest_cfg = get_config_fn(mgr.state, include_env=False)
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
        return terminal
    except Exception as exc:
        job["notes"].append(f"终态整理异常: {exc}")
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
