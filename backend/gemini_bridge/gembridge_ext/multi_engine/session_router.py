"""Phase 3: Telemetry-driven session routing and structured handoff rotation."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .delegate_guard import HANDOFF_DIGEST_MAX_CHARS

HANDOFF_FILES_CAP = 12
RESUME_CACHE_MISS_THRESHOLD_PCT = 50.0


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

    lines.append(
        "[End of Session Handoff — use as background context only and execute the current request below.]"
    )
    return "\n".join(lines)


def _format_rotation_note(action: str, reasons: list[str], prev_sess: dict[str, Any]) -> str:
    del reasons, prev_sess
    if action == "fresh_clean":
        return "已按 session_policy=fresh_clean 轮换为全新空会话。"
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
    del engine, project_root, tracked_files, now_ts, active_task_id, effort, readonly
    cid = str(conv_id or "").strip()
    if not cid or not isinstance(prev_sess, dict):
        return SessionRouteDecision(action="new", effective_conv_id="")

    norm_policy = str(policy or "auto").strip().lower()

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
            note=_format_rotation_note("fresh_clean", reasons, prev_sess),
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
            note=_format_rotation_note("fresh_with_handoff", reasons, prev_sess),
        )

    # policy == "auto": zero auto-rotation; always resume when conv_id + prev_sess exist.
    note = ""
    if prev_sess.get("lastResumeCacheMiss") is True:
        note = "上轮续接首步缓存命中率低于 50%，如无强关联建议下次改用新会话。"
    return SessionRouteDecision(action="resume", effective_conv_id=cid, note=note)
