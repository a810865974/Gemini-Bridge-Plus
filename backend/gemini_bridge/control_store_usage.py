"""Query and serialization helpers for engine usage records."""

import json
from typing import Any


def is_stale_gemini_web_row(row, now_ts, max_age_sec=1800.0) -> bool:
    if row["engine"] not in ("gemini_web", "gemini_web_2") or row["status"] != "running":
        return False
    finished = float(row["finished_ts"] or 0.0)
    return finished > 0.0 and now_ts - finished > max_age_sec


def fetch_rows_by_job_ids(db, select_cols, job_ids, chunk_size=500) -> list[Any]:
    ids = sorted({str(x).strip() for x in job_ids if x is not None and str(x).strip()})
    if not ids:
        return []
    rows = []
    for start in range(0, len(ids), chunk_size):
        chunk = ids[start:start + chunk_size]
        marks = ",".join("?" for _ in chunk)
        rows.extend(db.execute(
            f"SELECT {select_cols} FROM engine_usage_records WHERE job_id IN ({marks})", chunk,
        ).fetchall())
    return rows


def parse_changed_files_json(raw) -> list[str]:
    try:
        parsed = json.loads(raw or "[]")
    except (TypeError, ValueError, RecursionError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if item is not None and str(item).strip()]


def parse_sub_steps_json(raw) -> list[dict[str, Any]]:
    try:
        parsed = json.loads(raw or "[]")
    except (TypeError, ValueError, RecursionError):
        return []
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


def compact_sub_steps(
    raw, *, max_items: int = 80, max_summary_chars: int = 240, max_total_chars: int = 48000,
) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        return []
    out: list[dict[str, Any]] = []
    total_chars = 2
    for item in raw[:max_items]:
        if not isinstance(item, dict):
            continue
        paths = [
            str(p).strip()[:240]
            for p in (item.get("paths") or ())
            if p is not None and str(p).strip()
        ][:12]
        exit_code = item.get("exitCode")
        if not (isinstance(exit_code, int) and not isinstance(exit_code, bool)):
            exit_code = None
        clean: dict[str, Any] = {
            "id": str(item.get("id") or item.get("callId") or "")[:120],
            "callId": str(item.get("callId") or item.get("id") or "")[:120],
            "action": str(item.get("action") or "tool")[:64],
            "summary": str(item.get("summary") or "")[:max_summary_chars],
            "status": str(item.get("status") or "ok")[:32],
            "running": bool(item.get("running", False)),
            "createdAt": str(item.get("createdAt") or "")[:40],
            "durationMs": max(0, int(item.get("durationMs") or 0)),
            "paths": paths,
            "exitCode": exit_code,
        }
        est = len(json.dumps(clean, ensure_ascii=False, separators=(",", ":"))) + 1
        if out and total_chars + est > max_total_chars:
            break
        out.append(clean)
        total_chars += est
    return out


def compact_sub_steps_json(
    raw, *, max_items: int = 80, max_summary_chars: int = 240, max_total_chars: int = 48000,
) -> str:
    items = compact_sub_steps(
        raw, max_items=max_items, max_summary_chars=max_summary_chars, max_total_chars=max_total_chars,
    )
    return json.dumps(items, ensure_ascii=False, separators=(",", ":")) if items else ""


def usage_row_to_dict(
    row, *, row_status, include_previews, include_handoff_content, parse_review_json, stamp_fn,
) -> dict[str, Any]:
    r = row
    quota_after = None
    if r["quota_after_json"]:
        try:
            quota_after = json.loads(r["quota_after_json"])
        except Exception:
            quota_after = None
    has_tokens = any(
        int(r[k] or 0) > 0
        for k in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens", "total_tokens")
    )
    token_usage = (
        {
            "inputTokens": int(r["input_tokens"] or 0),
            "cachedInputTokens": int(r["cached_input_tokens"] or 0),
            "outputTokens": int(r["output_tokens"] or 0),
            "reasoningTokens": int(r["reasoning_tokens"] or 0),
            "totalTokens": int(r["total_tokens"] or 0),
            "cacheHitPct": r["cache_hit_pct"],
        }
        if has_tokens
        else None
    )
    return {
        "jobId": r["job_id"],
        "startedTs": float(r["started_ts"] or 0.0),
        "finishedTs": float(r["finished_ts"] or 0.0),
        "createdAt": stamp_fn(r["started_ts"]),
        "finishedAt": stamp_fn(r["finished_ts"]),
        "projectId": r["project_id"] or "",
        "engine": r["engine"] or "",
        "model": r["model"] or "",
        "effort": r["effort"] or "",
        "readonly": bool(r["readonly"]),
        "status": row_status,
        "durationMs": int(r["duration_ms"] or 0),
        "tokenUsage": token_usage,
        "quotaAfter": quota_after,
        "threadId": r["thread_id"] or "",
        "summaryPreview": (r["summary_preview"] or "") if include_previews else "",
        "changedFiles": parse_changed_files_json(r["changed_files_json"]),
        "subSteps": (
            parse_sub_steps_json(r["sub_steps_json"])
            if include_previews and "sub_steps_json" in r.keys()
            else []
        ),
        **({
            "assistantPreview": (r["assistant_preview"] or "") if include_previews else "",
        } if include_handoff_content else {}),
        "promptPreview": (r["prompt_preview"] or "") if include_previews else "",
        "fullLogPath": r["full_log_path"] or "",
        "uiSummary": r["ui_summary"] or "",
        "uiSummaryModel": r["ui_summary_model"] or "",
        "uiSummaryStatus": r["ui_summary_status"] or "",
        "uiReview": parse_review_json(r["ui_review_json"]),
        "promptUiSummary": r["prompt_ui_summary"] or "",
        "promptUiSummaryModel": r["prompt_ui_summary_model"] or "",
        "promptUiSummaryStatus": r["prompt_ui_summary_status"] or "",
        "takeUiSummary": r["take_ui_summary"] or "",
        "takeUiSummaryModel": r["take_ui_summary_model"] or "",
        "takeUiSummaryStatus": r["take_ui_summary_status"] or "",
        "uiTitle": r["ui_title"] or "",
        "uiTitleModel": r["ui_title_model"] or "",
        "uiTitleStatus": r["ui_title_status"] or "",
    }
