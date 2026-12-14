"""Conversation counters and per-turn usage for both CLI protocols."""
from __future__ import annotations

from typing import Any


def _normalize_token_usage(raw: Any) -> dict[str, Any] | None:
    """Normalize Codex (`inputTokens`, `cachedInputTokens`, ...) & AGY (`input_tokens`, `cache_read_tokens`, ...) usage."""
    if not isinstance(raw, dict):
        return None

    def _int_of(*keys: str) -> int:
        for k in keys:
            v = raw.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return max(0, int(round(float(v))))
        return 0

    inp = _int_of("inputTokens", "input_tokens", "promptTokens", "prompt_tokens")
    cached = _int_of("cachedInputTokens", "cached_input_tokens", "cache_read_tokens", "cacheReadTokens")
    out = _int_of("outputTokens", "output_tokens", "completionTokens", "completion_tokens")
    reasoning = _int_of("reasoningOutputTokens", "reasoningTokens", "reasoning_tokens", "thinking_tokens", "thinkingTokens")
    total = _int_of("totalTokens", "total_tokens")
    if total == 0 and (inp or out or reasoning):
        total = inp + out + reasoning
    if not any((inp, cached, out, reasoning, total)):
        return None
    # AGY/Anthropic reports `cache_read_tokens` disjoint from `input_tokens`; Codex includes cached inside `inputTokens`.
    disjoint_cache = ("cache_read_tokens" in raw or "cacheReadTokens" in raw) or (cached > inp)
    denom = (inp + cached) if disjoint_cache else inp
    cache_hit_pct = min(100.0, round((cached / denom) * 100.0, 1)) if denom > 0 else None
    return {
        "inputTokens": inp,
        "cachedInputTokens": cached,
        "outputTokens": out,
        "reasoningTokens": reasoning,
        "totalTokens": total,
        "cacheHitPct": cache_hit_pct,
    }


def _usage_delta(current, previous, *, disjoint_cache, is_new_thread):
    """AGY reports separate cache reads. Codex has inclusive input and a last-call fallback."""
    if not isinstance(current, dict):
        return None
    fallback = current if disjoint_cache else None
    if not isinstance(previous, dict):
        return dict(current) if is_new_thread else fallback

    def difference(key):
        return int(current.get(key) or 0) - int(previous.get(key) or 0)

    inp = difference("inputTokens")
    cached = difference("cachedInputTokens")
    output = difference("outputTokens")
    if min(inp, cached, output) < 0:
        return fallback
    total = inp + output or difference("totalTokens")
    if total <= 0 and not disjoint_cache:
        return None
    denom = inp + cached if disjoint_cache else inp
    result = {
        "inputTokens": inp, "cachedInputTokens": cached, "outputTokens": output,
        "totalTokens": max(0, total),
        "cacheHitPct": min(100.0, round(100.0 * cached / denom, 1)) if denom else 0.0,
    }
    reasoning = difference("reasoningTokens") or difference("reasoningOutputTokens")
    if reasoning > 0:
        result["reasoningTokens"] = reasoning
        if disjoint_cache:
            result["reasoningOutputTokens"] = reasoning
    return result


def _compute_agy_usage_delta(current, previous):
    return _usage_delta(current, previous, disjoint_cache=True, is_new_thread=not previous)


def _compute_codex_usage_delta(current_total, previous_total, *, is_new_thread):
    return _usage_delta(current_total, previous_total, disjoint_cache=False, is_new_thread=is_new_thread)


class TurnUsage:
    """Apply the same baseline to live and terminal samples, including legacy session entries."""

    def __init__(self, engine, session):
        self.disjoint = engine == "agy"
        self.new = not session
        session = session or {}
        self.previous = session.get("lastCumulativeUsage")
        if self.disjoint and not self.previous:
            self.previous = session.get("lastUsage")
        self.gap = session.get("usageGap", False)
        self.last = self.total = None
        self._reliable_last = None
        self.turn_usage = None

    def update(self, raw, cumulative=None):
        norm_last = _normalize_token_usage(raw)
        norm_total = _normalize_token_usage(cumulative)
        if norm_last is not None:
            self.last = norm_last
            if not self.disjoint and raw is not cumulative:
                self._reliable_last = norm_last
        if norm_total is not None:
            self.total = norm_total
        elif self.disjoint and self.last is not None:
            self.total = self.last
        usage = _usage_delta(self.total, self.previous, disjoint_cache=self.disjoint,
                             is_new_thread=self.new) or self.last
        self.turn_usage = usage
        if self.gap and usage and self.total:
            return {**usage, "includesPriorMissingTurn": True}
        return usage

    @property
    def last_call_input_tokens(self) -> int | None:
        if self.disjoint or not isinstance(self._reliable_last, dict):
            return None
        inp = int(self._reliable_last.get("inputTokens") or 0)
        return inp if inp > 0 else None

    @property
    def turn_consumed_input_tokens(self) -> int | None:
        src = self.turn_usage if isinstance(self.turn_usage, dict) else self.total
        if not isinstance(src, dict):
            return None
        inp = int(src.get("inputTokens") or 0)
        if self.disjoint:
            inp += int(src.get("cachedInputTokens") or 0)
        return inp if inp > 0 else None

    def session_fields(self):
        return {
            "lastUsage": self.last or (self.previous if self.disjoint else None),
            "lastCumulativeUsage": self.total or self.previous,
            "usageGap": self.total is None,
            "lastCallInputTokens": self.last_call_input_tokens,
            "turnConsumedInputTokens": self.turn_consumed_input_tokens,
        }
