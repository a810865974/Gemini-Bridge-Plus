"""Phase 3: Telemetry-driven session routing and structured handoff rotation."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import sqlite3
from typing import Any

from .common import is_gemini_web_engine
from .delegate_guard import HANDOFF_DIGEST_MAX_CHARS

HANDOFF_FILES_CAP = 12
RESUME_CACHE_MISS_THRESHOLD_PCT = 50.0
_WEB_EXHAUSTED_ROUNDS_THRESHOLD = 10
_WEB_WRITE_ZERO_CHANGE_CALLS_THRESHOLD = 8
_WEB_ROUND_GAP_SEC = 2.0
_META_TOOL_ACTIONS = frozenset({
    "agent_consult", "agent_delegate", "agent_job_status", "agent_job_cancel",
})
_WEB_QUOTA_TEXT_RE = re.compile(
    r"(?:tool\s*call\s*limit|maximum\s+number\s+of\s+tool|tool\s*round\s*limit|"
    r"工具调用上限|工具轮次上限|轮次已耗尽|配额已耗尽|配额归零)",
    re.IGNORECASE,
)
_WEB_EXHAUSTED_ERROR_KINDS = frozenset({"tool_limit", "round_limit", "quota_exhausted"})


def _count_activity_tool_rounds(
    state_dir: Path | None,
    *,
    created_ts: float,
    finished_ts: float,
    connection_id: str = "",
) -> tuple[int, int]:
    if state_dir is None or created_ts <= 0:
        return 0, 0
    db_path = Path(state_dir) / "control.sqlite3"
    if not db_path.is_file():
        return 0, 0
    hi = finished_ts + 2.0 if finished_ts >= created_ts else created_ts + 3600.0
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.0)
        try:
            params: list[Any] = [created_ts - 1.0, hi]
            sql = (
                "SELECT action, COALESCE(started, created) AS ts FROM activity "
                "WHERE created >= ? AND created <= ?"
            )
            if connection_id:
                sql += " AND cid = ?"
                params.append(connection_id)
            sql += " ORDER BY ts ASC, seq ASC"
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()
    except Exception:
        return 0, 0
    timestamps = [
        float(ts) for action, ts in rows
        if str(action or "") not in _META_TOOL_ACTIONS and isinstance(ts, (int, float))
    ]
    if not timestamps:
        return 0, 0
    rounds = 1
    prev = timestamps[0]
    for ts in timestamps[1:]:
        if ts - prev > _WEB_ROUND_GAP_SEC:
            rounds += 1
        prev = ts
    return rounds, len(timestamps)


def detect_gemini_web_tool_exhausted(
    *,
    engine: str,
    readonly: bool,
    changed_files: list[str] | None = None,
    result: dict[str, Any] | None = None,
    state_dir: Path | None = None,
    created_ts: float = 0.0,
    finished_ts: float = 0.0,
    connection_id: str = "",
) -> tuple[bool, int]:
    """Detect whether a Gemini Web turn exhausted its cloud tool-round quota."""
    if not is_gemini_web_engine(engine):
        return False, 0
    res = result if isinstance(result, dict) else {}
    meta = res.get("geminiWebMeta") if isinstance(res.get("geminiWebMeta"), dict) else {}
    raw_rounds = meta.get("toolRounds") if "toolRounds" in meta else res.get("toolRounds")
    raw_calls = meta.get("toolCalls") if "toolCalls" in meta else res.get("toolCalls")
    if isinstance(raw_rounds, int) and not isinstance(raw_rounds, bool) and raw_rounds >= 0:
        rounds = raw_rounds
        calls = raw_calls if (isinstance(raw_calls, int) and not isinstance(raw_calls, bool) and raw_calls >= 0) else rounds
    else:
        rounds, calls = _count_activity_tool_rounds(
            state_dir, created_ts=created_ts, finished_ts=finished_ts, connection_id=connection_id,
        )
    if res.get("webToolExhausted") is True or meta.get("webToolExhausted") is True:
        return True, rounds
    err_kind = str(res.get("errorKind") or "").strip().lower()
    if err_kind in _WEB_EXHAUSTED_ERROR_KINDS:
        return True, rounds
    text_probe = "\n".join(filter(None, (str(res.get("error") or ""), str(res.get("assistantText") or "")[-1200:])))
    if text_probe and _WEB_QUOTA_TEXT_RE.search(text_probe):
        return True, rounds
    if rounds >= _WEB_EXHAUSTED_ROUNDS_THRESHOLD:
        return True, rounds
    if not readonly and not (changed_files or []) and calls >= _WEB_WRITE_ZERO_CHANGE_CALLS_THRESHOLD:
        return True, rounds
    return False, rounds


@dataclass
class SessionRouteDecision:
    action: str  # "new" | "resume" | "fresh_with_handoff" | "fresh_clean"
    effective_conv_id: str
    rotated_from: str = ""
    handoff_block: str = ""
    reasons: list[str] = field(default_factory=list)
    note: str = ""


def build_handoff_block(
    *,
    prev_sess: dict[str, Any],
    rotated_from: str,
    reasons: list[str],
) -> str:
    """Build a bounded structured handoff context block for fresh_with_handoff rotation."""
    short_id = rotated_from[:16] if len(rotated_from) > 16 else rotated_from
    lineage_id = str(prev_sess.get("lineageId") or rotated_from)
    short_lineage = lineage_id[:16] if len(lineage_id) > 16 else lineage_id
    prior_turns = int(prev_sess.get("turnCount") or 0)
    retry_r = int(prev_sess.get("lineageRetryRound") or 0)
    discuss_r = int(prev_sess.get("lineageDiscussRound") or 0)
    reason_str = ", ".join(reasons) if reasons else "handoff"

    lines: list[str] = [
        f"[Session Handoff from previous session {short_id} (reason: {reason_str})]",
        f"- Lineage: {short_lineage} (prior_turns={prior_turns}, retry_round={retry_r}, discuss_round={discuss_r})",
    ]

    # Collect compact list of relevant files from prior session
    file_candidates: list[str] = []
    seen: set[str] = set()
    for raw in [
        *(prev_sess.get("declaredFiles") or []),
        *(prev_sess.get("readFiles") or []),
    ]:
        p = str(raw or "").replace("\\", "/").strip()
        if p and p.lower() not in seen:
            seen.add(p.lower())
            file_candidates.append(p)
            if len(file_candidates) >= HANDOFF_FILES_CAP:
                break
    if file_candidates:
        lines.append(f"- Relevant files from prior session: {', '.join(file_candidates)}")

    digest = str(prev_sess.get("lastDigest") or "").strip()
    if digest:
        if len(digest) > HANDOFF_DIGEST_MAX_CHARS:
            digest = digest[: HANDOFF_DIGEST_MAX_CHARS - 3].rstrip() + "..."
        lines.append("- Prior conclusion digest:")
        lines.append(digest)

    if "gemini_web_tool_exhausted" in reasons:
        lines.append(
            "- Recovery directive: Prior Gemini Web session hit the 11-round tool limit without finishing. "
            "Skip broad exploration—read only the exact target anchors below in 1 batch and apply edits immediately."
        )

    lines.append(
        "[End of Session Handoff — use as background context only and execute the current request below.]"
    )
    return "\n".join(lines)


def _format_rotation_note(action: str) -> str:
    if action == "fresh_clean":
        return "已按 session_policy=fresh_clean 轮换为全新空会话。"
    if action == "gemini_web_tool_exhausted":
        return "上轮 Gemini Web 会话已耗尽工具轮次配额，已强制新开会话并注入交接摘要（禁止续接死会话）。"
    return "已按 session_policy=fresh_with_handoff 轮换新会话并注入上轮交接摘要。"


def decide_session_route(
    *,
    policy: str,
    engine: str,
    prev_sess: dict[str, Any] | None,
    conv_id: str,
    project_root: Any = None,
    tracked_files: list[str] | None = None,
    now_ts: float | None = None,
    active_task_id: str = "",
    effort: str = "",
    readonly: bool = False,
) -> SessionRouteDecision:
    """Decide whether to resume an existing session or rotate to a fresh session (with or without handoff)."""
    del project_root, tracked_files, now_ts, active_task_id, effort, readonly
    cid = str(conv_id or "").strip()
    if not cid or not isinstance(prev_sess, dict):
        return SessionRouteDecision(action="new", effective_conv_id="")

    norm_policy = str(policy or "auto").strip().lower()

    if (
        is_gemini_web_engine(engine)
        and prev_sess.get("webToolExhausted") is True
        and norm_policy in ("auto", "resume")
    ):
        reasons = ["gemini_web_tool_exhausted"]
        return SessionRouteDecision(
            action="fresh_with_handoff",
            effective_conv_id="",
            rotated_from=cid,
            handoff_block=build_handoff_block(
                prev_sess=prev_sess,
                rotated_from=cid,
                reasons=reasons,
            ),
            reasons=reasons,
            note=_format_rotation_note("gemini_web_tool_exhausted"),
        )

    if norm_policy == "resume":
        return SessionRouteDecision(
            action="resume",
            effective_conv_id=cid,
            reasons=["policy_resume"],
        )

    if norm_policy == "fresh_clean":
        reasons = ["policy_fresh_clean"]
        return SessionRouteDecision(
            action="fresh_clean",
            effective_conv_id="",
            rotated_from=cid,
            reasons=reasons,
            note=_format_rotation_note("fresh_clean"),
        )

    if norm_policy == "fresh_with_handoff":
        reasons = ["policy_fresh_with_handoff"]
        return SessionRouteDecision(
            action="fresh_with_handoff",
            effective_conv_id="",
            rotated_from=cid,
            handoff_block=build_handoff_block(
                prev_sess=prev_sess,
                rotated_from=cid,
                reasons=reasons,
            ),
            reasons=reasons,
            note=_format_rotation_note("fresh_with_handoff"),
        )

    # policy == "auto": zero auto-rotation; always resume when conv_id + prev_sess exist.
    note = ""
    if prev_sess.get("lastResumeCacheMiss") is True:
        note = "上轮续接首步缓存命中率低于 50%，如无强关联建议下次改用新会话。"
    return SessionRouteDecision(action="resume", effective_conv_id=cid, note=note)
