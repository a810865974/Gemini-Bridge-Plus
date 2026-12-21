"""Phase 3: Telemetry-driven session routing and structured handoff rotation."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import stat
import time
from typing import Any

from .delegate_guard import HANDOFF_DIGEST_MAX_CHARS

# Conservative auto-rotation thresholds (only rotate when clearly beneficial)
AUTO_ROTATE_CONTEXT_TOKENS = 180_000
AUTO_ROTATE_IDLE_SECONDS = 3600.0
WEB_AUTO_ROTATE_IDLE_SECONDS = 1800.0
AUTO_ROTATE_STALE_FILES_ANY = 3
HANDOFF_FILES_CAP = 12
AGY_CONTROLLED_RESUME_MAX_TOKENS = 450_000
AGY_CONTROLLED_RESUME_MAX_IDLE_SECONDS = 1200.0
RESUME_CACHE_MISS_THRESHOLD_PCT = 50.0
CACHE_TOKEN_WEIGHT = 0.2
_CACHE_TOKEN_WEIGHTS = {"codex": 0.20, "agy": 0.10}
FRESH_REBUILD_TOKENS = {"codex": 40_000, "agy": 120_000}
_CACHE_HIT_PRIORS = {"codex": 0.90, "agy": 0.85}


@dataclass
class SessionRouteDecision:
    action: str  # "new" | "resume" | "fresh_with_handoff" | "fresh_clean"
    effective_conv_id: str
    rotated_from: str = ""
    handoff_block: str = ""
    reasons: list[str] = field(default_factory=list)
    note: str = ""
    stale_files: list[str] = field(default_factory=list)
    shadow_cost: dict[str, Any] | None = None


def estimate_session_cost(
    engine: str,
    prev_sess: dict[str, Any] | None,
    *,
    effort: str = "",
    readonly: bool = False,
    tracked_files: list[str] | None = None,
    idle_seconds: float = 0.0,
    stale: bool = False,
) -> dict[str, Any]:
    """Estimate break-even resume vs fresh-with-handoff token cost for shadow logging."""
    eng = str(engine or "").strip().lower()
    eff = str(effort or "").strip().lower()
    sess = prev_sess if isinstance(prev_sess, dict) else {}
    file_count = len([p for p in (tracked_files or []) if str(p or "").strip()])

    if eff in ("high", "xhigh") or file_count >= 6:
        difficulty, expected_steps = "high", 11
    elif (readonly or eff == "low") and file_count <= 2:
        difficulty, expected_steps = "low", 2
    else:
        difficulty, expected_steps = "medium", 6

    idle_sec = max(0.0, float(idle_seconds or 0.0))
    prev_cache_miss = sess.get("lastResumeCacheMiss") is True
    if stale or idle_sec >= AUTO_ROTATE_IDLE_SECONDS or prev_cache_miss:
        cache_hit_est = 0.0
    else:
        raw_hit = sess.get("firstCallCacheHitPct")
        if sess.get("firstCallUsageReliable") and isinstance(raw_hit, (int, float)) and not isinstance(raw_hit, bool):
            base_hit = max(0.0, min(1.0, float(raw_hit) / 100.0))
        else:
            base_hit = _CACHE_HIT_PRIORS.get(eng, 0.75)
        decay = 1.0 - 0.6 * min(idle_sec / 3600.0, 1.0)
        cache_hit_est = max(0.1, base_hit * decay)

    rebuild_b = float(FRESH_REBUILD_TOKENS.get(eng, FRESH_REBUILD_TOKENS["agy"]))
    ctx = _observed_context_tokens(sess, eng)
    ctx_c = float(ctx if ctx is not None else rebuild_b)
    alpha = float(_CACHE_TOKEN_WEIGHTS.get(eng, CACHE_TOKEN_WEIGHT))
    k = expected_steps

    resume_cost = round(ctx_c * ((1.0 - cache_hit_est) * (1.0 - alpha) + k * alpha))
    fresh_cost = round(rebuild_b * (1.0 + (k - 1) * alpha))
    recommended = "resume" if resume_cost < fresh_cost else "fresh_with_handoff"

    return {
        "difficulty": difficulty,
        "expectedSteps": expected_steps,
        "cacheHitEst": round(cache_hit_est, 4),
        "resumeCostEst": resume_cost,
        "freshCostEst": fresh_cost,
        "recommendedAction": recommended,
        "prevCacheMiss": prev_cache_miss,
    }


def _positive_int(val: Any) -> int | None:
    if type(val) is int and val >= 0:
        return val
    if isinstance(val, float) and val.is_integer() and val >= 0:
        return int(val)
    return None


def _observed_context_tokens(prev_sess: dict[str, Any], engine: str) -> int | None:
    if prev_sess.get("contextSource") != "observed":
        return None
    return _positive_int(prev_sess.get("lastCallInputTokens"))


def detect_stale_observed_files(
    prev_sess: dict[str, Any] | None,
    project_root: Path | None,
) -> list[str]:
    """Return repo-relative files from observedReadFiles whose mtimeNs/size changed or disappeared on disk."""
    if not isinstance(prev_sess, dict) or project_root is None:
        return []
    observed = prev_sess.get("observedReadFiles")
    if not isinstance(observed, dict) or not observed:
        return []
    try:
        root = Path(project_root).resolve()
    except OSError:
        return []
    stale: list[str] = []
    for rel, meta in observed.items():
        rel_norm = str(rel or "").replace("\\", "/").strip()
        if not rel_norm or not isinstance(meta, dict):
            continue
        saved_mtime = str(meta.get("mtimeNs") or "").strip()
        saved_size = meta.get("size")
        if not saved_mtime and not isinstance(saved_size, int):
            continue
        try:
            fp = (root / rel_norm).resolve()
            if not fp.is_relative_to(root):
                continue
            st = os.stat(fp)
            if not stat.S_ISREG(st.st_mode):
                stale.append(rel_norm)
                continue
            if saved_mtime and str(st.st_mtime_ns) != saved_mtime:
                stale.append(rel_norm)
                continue
            if isinstance(saved_size, int) and int(st.st_size) != saved_size:
                stale.append(rel_norm)
                continue
        except OSError:
            stale.append(rel_norm)
    return stale


def build_handoff_block(
    *,
    prev_sess: dict[str, Any],
    rotated_from: str,
    reasons: list[str],
    stale_files: list[str] | None = None,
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
    obs = prev_sess.get("observedReadFiles")
    for raw in [
        *(prev_sess.get("declaredFiles") or []),
        *(list(obs.keys()) if isinstance(obs, dict) else []),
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

    if stale_files:
        shown_stale = stale_files[:HANDOFF_FILES_CAP]
        lines.append(
            "- Externally modified files since prior session (re-read before assuming prior contents): "
            + ", ".join(shown_stale)
        )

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


def _format_rotation_note(action: str, reasons: list[str], stale_files: list[str], prev_sess: dict[str, Any]) -> str:
    if action == "fresh_clean":
        return "已按 session_policy=fresh_clean 轮换为全新空会话。"
    reason_parts: list[str] = []
    for r in reasons:
        if r == "policy_fresh_with_handoff":
            reason_parts.append("按 session_policy=fresh_with_handoff 要求")
        elif r == "context_high":
            toks = prev_sess.get("lastCallInputTokens")
            reason_parts.append(f"单步上下文已达 {int(toks):,} tokens" if isinstance(toks, int) else "单步上下文偏高")
        elif r == "idle_expired":
            reason_parts.append("会话空闲超过 1 小时（缓存大概率已失效）")
        elif r == "prev_failed":
            reason_parts.append("上一轮会话异常失败")
        elif r == "resume_cache_miss":
            reason_parts.append("上轮续接缓存命中率过低，自动止损轮换")
        elif r == "stale_observed_files":
            reason_parts.append(f"已读文件在外部被修改（{', '.join(stale_files[:3])}）")
    detail = "、".join(reason_parts) or "自动策略触发"
    return f"已自动轮换新会话并注入上轮交接摘要（原因：{detail}）。"


def _session_idle_seconds(prev_sess: dict[str, Any], now_ts: float | None) -> float | None:
    updated = prev_sess.get("updatedTs")
    if isinstance(updated, bool) or not isinstance(updated, (int, float)):
        return None
    elapsed = (time.time() if now_ts is None else float(now_ts)) - float(updated)
    return elapsed if math.isfinite(elapsed) and elapsed >= 0 else None


def _decide_web_auto_route(
    cid: str, prev_sess: dict[str, Any], active_task_id: str, idle_seconds: float | None,
) -> SessionRouteDecision:
    reasons = []
    previous_task = str(prev_sess.get("taskId") or "").strip()
    current_task = str(active_task_id or "").strip()
    if (previous_task or current_task) and previous_task != current_task:
        reasons.append("task_changed")
    if idle_seconds is not None and idle_seconds >= WEB_AUTO_ROTATE_IDLE_SECONDS:
        reasons.append("idle_expired")
    if str(prev_sess.get("lastStatus") or "").strip().lower() in ("failed", "error"):
        reasons.append("prev_failed")
    if not reasons:
        return SessionRouteDecision(action="resume", effective_conv_id=cid)
    return SessionRouteDecision(
        action="fresh_clean", effective_conv_id="", rotated_from=cid, reasons=reasons,
        note=f"已自动新开 Web 会话（原因：{', '.join(reasons)}）。",
    )


def decide_session_route(
    *,
    policy: str,
    engine: str,
    prev_sess: dict[str, Any] | None,
    conv_id: str,
    project_root: Path | None,
    tracked_files: list[str] | None = None,
    now_ts: float | None = None,
    context_rotate_tokens: int = AUTO_ROTATE_CONTEXT_TOKENS,
    idle_rotate_seconds: float = AUTO_ROTATE_IDLE_SECONDS,
    active_task_id: str = "",
    effort: str = "",
    readonly: bool = False,
) -> SessionRouteDecision:
    """Decide whether to resume an existing session or rotate to a fresh session (with or without handoff)."""
    cid = str(conv_id or "").strip()
    if not cid or not isinstance(prev_sess, dict):
        return SessionRouteDecision(action="new", effective_conv_id="")

    norm_policy = str(policy or "auto").strip().lower()
    eng = str(engine or "").strip().lower()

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
            note=_format_rotation_note("fresh_clean", reasons, [], prev_sess),
        )

    if norm_policy == "fresh_with_handoff":
        stale = detect_stale_observed_files(prev_sess, project_root) if eng not in ("gemini_web", "gemini_web_2", "copilot_web") else []
        reasons = ["policy_fresh_with_handoff"]
        return SessionRouteDecision(
            action="fresh_with_handoff",
            effective_conv_id="",
            rotated_from=cid,
            handoff_block=build_handoff_block(
                prev_sess=prev_sess,
                rotated_from=cid,
                reasons=reasons,
                stale_files=stale,
            ),
            reasons=reasons,
            note=_format_rotation_note("fresh_with_handoff", reasons, stale, prev_sess),
            stale_files=stale,
        )

    # policy == "auto"
    idle_seconds = _session_idle_seconds(prev_sess, now_ts)
    if eng in ("gemini_web", "gemini_web_2", "copilot_web"):
        return _decide_web_auto_route(cid, prev_sess, active_task_id, idle_seconds)

    reasons: list[str] = []
    live_ctx = _observed_context_tokens(prev_sess, eng)
    if live_ctx is not None and live_ctx >= context_rotate_tokens:
        reasons.append("context_high")

    # 2. Idle expiry past prompt-cache lifetime
    if idle_seconds is not None and idle_seconds >= idle_rotate_seconds:
        reasons.append("idle_expired")

    # 3. Previous turn ended in hard failure
    last_status = str(prev_sess.get("lastStatus") or "").strip().lower()
    if last_status in ("failed", "error"):
        reasons.append("prev_failed")

    # 4. Prior resume suffered a severe cache miss -> immediate circuit-breaker rotation
    if prev_sess.get("lastResumeCacheMiss") is True:
        reasons.append("resume_cache_miss")

    # 5. External modification of files already read into prior session context
    stale = detect_stale_observed_files(prev_sess, project_root)
    if stale:
        tracked_lower = {str(p or "").replace("\\", "/").strip().lower() for p in (tracked_files or []) if p}
        stale_hits_target = any(s.lower() in tracked_lower for s in stale) if tracked_lower else False
        if stale_hits_target or len(stale) >= AUTO_ROTATE_STALE_FILES_ANY:
            reasons.append("stale_observed_files")

    shadow_cost = estimate_session_cost(
        eng,
        prev_sess,
        effort=effort,
        readonly=readonly,
        tracked_files=tracked_files,
        idle_seconds=idle_seconds if idle_seconds is not None else AUTO_ROTATE_IDLE_SECONDS,
        stale="stale_observed_files" in reasons,
    )

    if not reasons:
        return SessionRouteDecision(action="resume", effective_conv_id=cid, shadow_cost=shadow_cost)

    if (
        eng == "agy"
        and reasons == ["context_high"]
        and live_ctx is not None
        and live_ctx < AGY_CONTROLLED_RESUME_MAX_TOKENS
        and idle_seconds is not None
        and idle_seconds < AGY_CONTROLLED_RESUME_MAX_IDLE_SECONDS
        and shadow_cost["recommendedAction"] == "resume"
    ):
        return SessionRouteDecision(
            action="resume",
            effective_conv_id=cid,
            reasons=["agy_controlled_resume_sample"],
            shadow_cost=shadow_cost,
        )

    return SessionRouteDecision(
        action="fresh_with_handoff",
        effective_conv_id="",
        rotated_from=cid,
        handoff_block=build_handoff_block(
            prev_sess=prev_sess,
            rotated_from=cid,
            reasons=reasons,
            stale_files=stale,
        ),
        reasons=reasons,
        note=_format_rotation_note("fresh_with_handoff", reasons, stale, prev_sess),
        stale_files=stale,
        shadow_cost=shadow_cost,
    )
