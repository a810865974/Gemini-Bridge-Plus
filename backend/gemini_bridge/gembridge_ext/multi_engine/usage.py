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
    cached = _int_of(
        "cachedInputTokens", "cached_input_tokens",
        "cache_read_tokens", "cacheReadTokens",
        "cachedReadTokens", "cached_read_tokens",
    )
    out = _int_of("outputTokens", "output_tokens", "completionTokens", "completion_tokens")
    reasoning = _int_of(
        "reasoningOutputTokens", "reasoningTokens", "reasoning_tokens",
        "thinking_tokens", "thinkingTokens", "thoughtTokens", "thought_tokens",
    )
    total = _int_of("totalTokens", "total_tokens")
    if total == 0 and (inp or out or reasoning):
        total = inp + out + reasoning
    if not any((inp, cached, out, reasoning, total)):
        return None
    # AGY/Anthropic reports `cache_read_tokens`/`cachedReadTokens` disjoint from `input_tokens`; Codex includes cached inside `inputTokens`.
    disjoint_cache = any(
        k in raw for k in ("cache_read_tokens", "cacheReadTokens", "cachedReadTokens", "cached_read_tokens")
    ) or (cached > inp)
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
    """Apply the same cumulative baseline to live and terminal usage samples."""

    def __init__(self, engine, session):
        self.disjoint = engine == "agy"
        self.new = not session
        session = session or {}
        self.previous = session.get("lastCumulativeUsage")
        self.gap = session.get("usageGap", False)
        self.last = self.total = None
        self._reliable_last = None
        self._first_call_usage: dict[str, Any] | None = None
        self._first_call_reliable: bool = False
        self._live_steps: dict[str, dict[str, Any]] = {}
        self._live_step_seq: int = 0
        self.turn_usage = None

    def _accumulate_live_steps(self) -> dict[str, Any] | None:
        if not self._live_steps:
            return None
        inp = sum(int(s.get("inputTokens") or 0) for s in self._live_steps.values())
        cached = sum(int(s.get("cachedInputTokens") or 0) for s in self._live_steps.values())
        out = sum(int(s.get("outputTokens") or 0) for s in self._live_steps.values())
        reasoning = sum(int(s.get("reasoningTokens") or 0) for s in self._live_steps.values())
        total = sum(int(s.get("totalTokens") or 0) for s in self._live_steps.values())
        denom = (inp + cached) if self.disjoint else inp
        hit_pct = min(100.0, round((cached / denom) * 100.0, 1)) if denom > 0 else None
        return {
            "inputTokens": inp,
            "cachedInputTokens": cached,
            "outputTokens": out,
            "reasoningTokens": reasoning,
            "totalTokens": total,
            "cacheHitPct": hit_pct,
        }

    def update(self, raw, cumulative=None):
        norm_last = _normalize_token_usage(raw)
        norm_total = _normalize_token_usage(cumulative)
        if norm_last is not None:
            if raw is not cumulative:
                self.last = norm_last
                self._reliable_last = norm_last
                if self.disjoint:
                    raw_key = raw.get("_stepKey") if isinstance(raw, dict) else None
                    if raw_key is not None and str(raw_key).strip():
                        skey = f"step:{str(raw_key).strip()}"
                    elif "step:acp_turn" in self._live_steps:
                        # Terminal settlement re-passes turn.usage without _stepKey after ACP already streamed step:acp_turn.
                        skey = "step:acp_turn"
                    else:
                        self._live_step_seq += 1
                        skey = f"anon:{self._live_step_seq}"
                    self._live_steps[skey] = norm_last
                if not self.new and self._first_call_usage is None:
                    self._first_call_usage = dict(norm_last)
                    self._first_call_reliable = True
            elif self._reliable_last is None:
                self.last = norm_last
        if norm_total is not None:
            self.total = norm_total
        usage = (
            _usage_delta(self.total, self.previous, disjoint_cache=self.disjoint, is_new_thread=self.new)
            or (self._accumulate_live_steps() if self.disjoint else None)
            or self.last
        )
        self.turn_usage = usage
        if self.gap and usage and self.total:
            return {**usage, "includesPriorMissingTurn": True}
        return usage

    @property
    def last_call_input_tokens(self) -> int | None:
        if not isinstance(self._reliable_last, dict):
            return None
        inp = int(self._reliable_last.get("inputTokens") or 0)
        if self.disjoint:
            inp += int(self._reliable_last.get("cachedInputTokens") or 0)
        return inp if inp > 0 else None

    @property
    def context_source(self) -> str:
        return "observed" if self.last_call_input_tokens is not None else "unknown"

    @property
    def context_confidence(self) -> str:
        return "high" if self.last_call_input_tokens is not None else "low"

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
        first_input: int | None = None
        first_cached: int | None = None
        first_hit_pct: float | None = None
        if self._first_call_reliable and isinstance(self._first_call_usage, dict):
            fi = int(self._first_call_usage.get("inputTokens") or 0)
            fc = int(self._first_call_usage.get("cachedInputTokens") or 0)
            if self.disjoint:
                fi += fc
            first_input = fi if fi > 0 else None
            first_cached = fc
            raw_pct = self._first_call_usage.get("cacheHitPct")
            first_hit_pct = float(raw_pct) if isinstance(raw_pct, (int, float)) else None
        return {
            "lastUsage": self.last or (self.previous if self.disjoint else None),
            "lastCumulativeUsage": self.total or self.previous,
            "usageGap": self.total is None,
            "lastCallInputTokens": self.last_call_input_tokens,
            "turnConsumedInputTokens": self.turn_consumed_input_tokens,
            "contextSource": self.context_source,
            "contextConfidence": self.context_confidence,
            "firstCallInputTokens": first_input,
            "firstCallCachedInputTokens": first_cached,
            "firstCallCacheHitPct": first_hit_pct,
            "firstCallUsageReliable": self._first_call_reliable,
        }
