"""Minimal high-SNR runtime watchdog for multi-engine delegation.

3 physical circuit breakers (+ explicit-edit A->B->A churn check):
1. error_loop: same command + same normalized error fingerprint fails 3x in a row with 0 file changes.
2. repeat_loop: identical operations or short cycles repeat with 0 file changes.
3. hard_fuse: write-only loose disaster step fuse max(40, 10 + 4 * max(1, len(declared_targets))) (non-reasoning only).
"""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
import hashlib
import re
import time
from typing import Any

_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_TIMESTAMP_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
    r"|\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b"
)
_HEX_ADDR_RE = re.compile(r"\b0x[0-9a-fA-F]{4,}\b")
_TEMP_PATH_RE = re.compile(
    r"(?:[A-Za-z]:)?(?:[/\\][^/\\\s]+)*[/\\](?:tmp|temp|appdata[/\\]local[/\\]temp)[/\\][^\s:'\"`]+",
    re.IGNORECASE,
)
_LINE_NUM_RE = re.compile(r"(?::\d+(?::\d+)?\b|\bline\s+\d+\b|\bL\d+(?:-L?\d+)?\b)", re.IGNORECASE)
_READ_OP_RE = re.compile(
    r"\b(?:read_file|read_slices|read|view|open|cat|get-content|select-string|search|batch_search|grep|rg|glob|find|list_dir|outline|quick_outline)\b"
    r"|读取|查看|检索|搜索",
    re.IGNORECASE,
)
# Parameterless webSearch progress pings carry no query/URL, so consecutive distinct searches look identical.
_OPAQUE_REPEAT_SKIP_RE = re.compile(r"^(?:codex|agy):\s*(?:web_?search|google_?search):?$", re.IGNORECASE)


def _extract_token_display_stats(token_usage: dict[str, Any] | None, *, fallback_input_tokens: int = 0) -> tuple[int, int, float | None]:
    """Return (cumulative_input_tokens, net_new_input_tokens, cache_hit_pct)."""
    if isinstance(token_usage, dict):
        def _num(key: str) -> int:
            v = token_usage.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return max(0, int(round(float(v))))
            return 0

        inp = _num("inputTokens")
        cached = _num("cachedInputTokens")
        raw_pct = token_usage.get("cacheHitPct")
        pct_val = float(raw_pct) if isinstance(raw_pct, (int, float)) and not isinstance(raw_pct, bool) else None

        disjoint = cached > inp
        if not disjoint and pct_val is not None and inp > 0 and cached > 0:
            inc_err = abs((cached / inp) * 100.0 - pct_val)
            disj_err = abs((cached / (inp + cached)) * 100.0 - pct_val)
            disjoint = disj_err + 0.2 < inc_err

        total_in = (inp + cached) if disjoint else inp
        net_in = inp if disjoint else max(0, inp - cached)
        if total_in > 0:
            cache_pct = pct_val if pct_val is not None else (
                min(100.0, round((cached / total_in) * 100.0, 1)) if cached > 0 else 0.0
            )
            return total_in, net_in, cache_pct

    fb = max(0, int(fallback_input_tokens or 0))
    return fb, fb, None


def extract_total_input_tokens(token_usage: dict[str, Any] | None) -> int:
    """Single source of truth for cumulative input tokens across inclusive (Codex) and disjoint (AGY) formats."""
    total_in, _, _ = _extract_token_display_stats(token_usage)
    return total_in


def format_efficiency_summary_line(
    *,
    duration_s: float,
    token_usage: dict[str, Any] | None,
    quota_delta_5h: int | float | None = None,
    steps: int | None = None,
    read_ops_total: int = 0,
    read_ops_unique: int = 0,
    fallback_input_tokens: int = 0,
) -> str:
    """Format a crisp 1-line execution efficiency telemetry note."""
    parts = [f"耗时 {max(0.0, float(duration_s)):.1f}s"]
    total_in, net_in, cache_pct = _extract_token_display_stats(
        token_usage,
        fallback_input_tokens=fallback_input_tokens,
    )
    if total_in > 0:
        if cache_pct is not None:
            parts.append(f"累计输入 {total_in:,}（净增 {net_in:,}，缓存 {cache_pct:.1f}%）")
        else:
            parts.append(f"累计输入 {total_in:,}")
    if steps is not None and steps > 0:
        parts.append(f"工具步数 {int(steps)}")
    if read_ops_total >= 4:
        dup_reads = max(0, int(read_ops_total) - int(read_ops_unique))
        if dup_reads > 0:
            dup_pct = round((dup_reads / int(read_ops_total)) * 100.0, 1)
            parts.append(f"重复读取率 {dup_pct:.1f}% ({dup_reads}/{int(read_ops_total)})")
    if isinstance(quota_delta_5h, (int, float)) and not isinstance(quota_delta_5h, bool):
        delta = float(quota_delta_5h)
        if delta > 0:
            parts.append(f"5h额度参考 -{delta:g}%")
        elif delta < 0:
            parts.append(f"5h额度参考 {delta:g}%")
        else:
            parts.append("5h额度参考 0%")
    return "[效率体检] " + " | ".join(parts)


@dataclass(frozen=True)
class TripDecision:
    tripped: bool
    reason: str = ""
    detail: str = ""


def _norm_rel(path: str) -> str:
    s = str(path or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s


def normalize_error_fingerprint(text: str) -> str:
    """Strip ANSI, line numbers, timestamps, hex addresses, and temp paths, then hash."""
    raw = str(text or "")
    if not raw.strip():
        return ""
    s = _ANSI_RE.sub("", raw)
    s = _TIMESTAMP_RE.sub("<TS>", s)
    s = _TEMP_PATH_RE.sub("<TMP>", s)
    s = _HEX_ADDR_RE.sub("<HEX>", s)
    s = _LINE_NUM_RE.sub(":<N>", s)
    s = " ".join(s.split()).strip().lower()
    return hashlib.sha256(s.encode("utf-8", errors="replace")).hexdigest()[:16] if s else ""


def format_budget_hint(declared_targets: list[str] | None = None) -> str:
    """Return a concise 1-line discipline hint for sub-agent constraints."""
    n = len([t for t in (declared_targets or ()) if str(t or "").strip()])
    scope_txt = f"the {n} declared target file(s)" if n > 0 else "declared target files"
    return (
        f"- Progress-lease discipline: Focus strictly on {scope_txt}, avoid editing unrelated files, "
        "and if the same error fails twice, stop immediately and report the exact blocker instead of looping."
    )


class ProgressLeaseWatchdog:
    """Minimal physical circuit breaker for `agent_delegate` jobs."""

    _HISTORY_LIMIT = 4096
    _HASH_LIMIT = 64

    def __init__(
        self,
        declared_targets: list[str] | None = None,
        *,
        error_loop_limit: int = 3,
        repeat_loop_limit: int = 6,
        churn_limit: int = 6,
        warn_input_tokens: int = 120_000,
        soft_trip_input_tokens: int = 200_000,
        hard_trip_input_tokens: int = 300_000,
        stall_steps_limit: int = 5,
        edit_grace_sec: float = 30.0,
        readonly: bool = False,
    ) -> None:
        norm_targets: list[str] = []
        seen: set[str] = set()
        for raw in declared_targets or ():
            rel = _norm_rel(raw)
            if rel and rel.lower() not in seen:
                seen.add(rel.lower())
                norm_targets.append(rel)
        self.declared_targets: list[str] = norm_targets
        self.error_loop_limit: int = max(2, int(error_loop_limit))
        self.repeat_loop_limit: int = max(2, int(repeat_loop_limit))
        self.churn_limit: int = max(2, int(churn_limit))
        self.warn_input_tokens: int = max(1, int(warn_input_tokens))
        self.soft_trip_input_tokens: int = max(1, int(soft_trip_input_tokens))
        self.hard_trip_input_tokens: int = max(1, int(hard_trip_input_tokens))
        self.stall_steps_limit: int = max(1, int(stall_steps_limit))
        self.edit_grace_sec: float = max(0.0, float(edit_grace_sec))
        self.readonly: bool = bool(readonly)
        # Only write tasks enforce a cumulative step hard_fuse; readonly tasks rely on loop/error detection.
        self.hard_step_fuse: int = 0 if self.readonly else max(40, 10 + 4 * max(1, len(self.declared_targets)))

        self.steps: int = 0
        self.steps_since_change: int = 0
        self.last_change_mono: float = 0.0
        self.token_warned: bool = False
        self.last_input_tokens: int = 0
        self.read_ops_total: int = 0
        self.read_ops_unique: set[str] = set()
        self.change_revision: int = 0
        self.file_edit_counts: dict[str, int] = {}
        self.file_hash_history: dict[str, list[str]] = {}
        self._last_error_key: tuple[str, int, str] | None = None
        self._seen_operations: dict[str, bool] = {}  # True until the first concrete update.
        self._opaque_commands: dict[str, str] = {}
        self._before_opaque: tuple[str, str, int, int] | None = None
        self._pending_commands: Counter[str] = Counter()
        self._last_error_rev: int = -1
        self.consecutive_same_error: int = 0
        self._recent_ops: deque[str] = deque(maxlen=32)
        self._last_op_sig: str = ""
        self._last_op_rev: int = -1
        self.consecutive_same_op: int = 0
        self.tripped_decision: TripDecision | None = None

    @property
    def tripped(self) -> bool:
        return self.tripped_decision is not None and self.tripped_decision.tripped

    def _trip(self, reason: str, detail: str) -> TripDecision:
        dec = TripDecision(tripped=True, reason=reason, detail=detail)
        self.tripped_decision = dec
        return dec

    def _check_hard_fuse(self) -> TripDecision:
        if self.readonly:
            return TripDecision(False)
        if self.steps >= self.hard_step_fuse:
            return self._trip("hard_fuse", f"非推理步数达到灾难兜底上限（{self.steps}/{self.hard_step_fuse} 步），强制熔断以防死锁。")
        return TripDecision(False)

    def _make_room(self, history: dict, key: str) -> str | None:
        if len(history) >= self._HISTORY_LIMIT and key not in history:
            oldest = next(iter(history))
            del history[oldest]
            return oldest
        return None

    def record_file_change(
        self,
        path: str,
        *,
        content_hash: str | None = None,
        now: float | None = None,
    ) -> TripDecision:
        if self.tripped_decision is not None:
            return self.tripped_decision
        rel = _norm_rel(path)
        if not rel:
            return TripDecision(False)
        self.steps += 1
        self.steps_since_change = 0
        self.last_change_mono = time.monotonic() if now is None else float(now)
        self.change_revision += 1
        self._recent_ops.clear()
        self._before_opaque = None
        self._last_error_key = None
        self.consecutive_same_error = 0
        self._last_op_sig = ""
        self.consecutive_same_op = 0

        key = rel.lower()
        evicted = self._make_room(self.file_edit_counts, key)
        if evicted is not None:
            self.file_hash_history.pop(evicted, None)
        self.file_edit_counts[key] = self.file_edit_counts.get(key, 0) + 1
        if content_hash:
            hist = self.file_hash_history.setdefault(key, [])
            if not hist or hist[-1] != content_hash:
                if len(hist) >= 2 and content_hash in hist[:-1]:
                    return self._trip("churn", f"文件 {rel} 出现内容哈希回摆（A -> B -> A 摇摆修改）。")
                hist.append(content_hash)
                del hist[:-self._HASH_LIMIT]
        if self.file_edit_counts[key] >= self.churn_limit:
            return self._trip("churn", f"文件 {rel} 在单次任务内被累计改写 {self.file_edit_counts[key]} 次（阈值 {self.churn_limit}）。")
        return self._check_hard_fuse()

    def begin_turn(self) -> None:
        """Transport IDs and outstanding starts only belong to one engine invocation."""
        self._seen_operations.clear()
        self._opaque_commands.clear()
        self._before_opaque = None
        self._pending_commands.clear()

    def consume_command_start(self, signature: str) -> bool:
        if not self._pending_commands[signature]:
            return False
        self._pending_commands[signature] -= 1
        if not self._pending_commands[signature]:
            del self._pending_commands[signature]
        return True

    def record_command_result(
        self, exit_code: int, output: str = "", *, command: str = "",
        count_step: bool = True, command_sig: str = "",
    ) -> TripDecision:
        if self.tripped_decision is not None:
            return self.tripped_decision
        if count_step:
            self.steps += 1
            self.steps_since_change += 1
        rc = int(exit_code)
        if rc == 0:
            self._last_error_key = None
            self.consecutive_same_error = 0
            return self._check_hard_fuse()
        cmd_key = command_sig or " ".join(str(command or "").split()).strip().lower()
        fp = normalize_error_fingerprint(output) or f"exit:{rc}"
        err_key = (cmd_key, rc, fp)
        if err_key == self._last_error_key and self._last_error_rev == self.change_revision:
            self.consecutive_same_error += 1
        else:
            self._last_error_key = err_key
            self._last_error_rev = self.change_revision
            self.consecutive_same_error = 1
        if self.consecutive_same_error >= self.error_loop_limit:
            return self._trip(
                "error_loop",
                f"同一命令与归一化报错指纹（{fp}）在 0 次文件修改期间连续失败 {self.consecutive_same_error} 次（阈值 {self.error_loop_limit}）。",
            )
        return self._check_hard_fuse()

    def _repeated_period(self, sig: str) -> int:
        self._recent_ops.append(sig)
        recent = list(self._recent_ops)
        for period in (2, 3):
            cycle = recent[-period:]
            if "" not in cycle and len(set(cycle)) > 1 and recent[-3 * period:] == cycle * 3:
                return period
        return 0

    def record_operation(
        self, signature: str, *, kind: str = "tool", is_read: bool | None = None,
        opaque: bool = False, display: str = "", operation_id: str = "",
    ) -> TripDecision:
        """Record a non-reasoning tool/command operation for repeat-loop & hard-fuse tracking."""
        if self.tripped_decision is not None:
            return self.tripped_decision
        if str(kind or "").strip().lower() == "reasoning":
            return TripDecision(False)
        upgrading = False
        if operation_id:
            previous = self._seen_operations.get(operation_id)
            if previous is False or (previous is True and opaque):
                return TripDecision(False)
            upgrading = previous is True
            evicted = self._make_room(self._seen_operations, operation_id)
            if evicted is not None:
                self._opaque_commands.pop(evicted, None)
            self._seen_operations[operation_id] = opaque
        if upgrading:
            old_sig = self._opaque_commands.pop(operation_id, None)
            if old_sig:
                self.consume_command_start(old_sig)
            # Replace an immediately preceding placeholder without breaking a real repeat run.
            if self._before_opaque and self._before_opaque[0] == operation_id:
                self._recent_ops.pop()  # Replace the opaque separator with its concrete update.
                _, self._last_op_sig, self._last_op_rev, self.consecutive_same_op = self._before_opaque
        else:
            self.steps += 1
            self.steps_since_change += 1
        self._before_opaque = None
        if kind == "command" and signature:
            self._make_room(self._pending_commands, signature)
            self._pending_commands[signature] += 1
            if opaque and operation_id:
                self._opaque_commands[operation_id] = signature
        sig = str(signature or "")
        if not sig.startswith("op:v1:"):
            sig = " ".join(sig.split()).lower()
        if not sig or opaque or _OPAQUE_REPEAT_SKIP_RE.fullmatch(sig):
            self._recent_ops.append("")
            if opaque and operation_id:
                self._before_opaque = (operation_id, self._last_op_sig, self._last_op_rev, self.consecutive_same_op)
            self._last_op_sig = ""
            self.consecutive_same_op = 0
            return self._check_hard_fuse()
        if sig:
            if is_read is None:
                is_read = bool(_READ_OP_RE.search(sig))
            if is_read:
                self.read_ops_total += 1
                if len(self.read_ops_unique) < self._HISTORY_LIMIT:
                    self.read_ops_unique.add(sig)
            if sig == self._last_op_sig and self._last_op_rev == self.change_revision:
                self.consecutive_same_op += 1
            else:
                self._last_op_sig = sig
                self._last_op_rev = self.change_revision
                self.consecutive_same_op = 1
            if self.consecutive_same_op >= self.repeat_loop_limit:
                label = re.sub(
                    r"(?i)\b(token|password|secret|api[_-]?key|bearer)[\s:=]+\S+",
                    r"\1 ***", display or sig,
                )
                return self._trip(
                    "repeat_loop",
                    f"完全相同的操作（{label[:80]}）在 0 次文件修改期间连续重复 {self.consecutive_same_op} 次（阈值 {self.repeat_loop_limit}）。",
                )
            period = self._repeated_period(sig)
            if period:
                return self._trip("repeat_loop", f"连续 3 轮重复相同的 {period} 步操作，期间无文件修改。")
        return self._check_hard_fuse()

    def observe_progress_message(self, msg: str) -> TripDecision:
        """Compatibility shim for TurnRuntime `on_progress` strings (no disk polling)."""
        if self.tripped_decision is not None:
            return self.tripped_decision
        text = str(msg or "").strip()
        if not text or "正在深度推理" in text or "命令已完成" in text or "工具已完成" in text or "正在编辑工作区文件" in text:
            return TripDecision(False)
        return self.record_operation(text, kind="progress")

    def record_token_usage(
        self,
        input_tokens: int,
        *,
        cached_input_tokens: int = 0,
        readonly: bool = False,
        now: float | None = None,
    ) -> tuple[TripDecision, str]:
        """Telemetry-only token usage tracker (never trips mid-task; emits one-time warning)."""
        del cached_input_tokens, readonly, now
        inp = int(input_tokens or 0)
        if inp <= 0:
            return (self.tripped_decision or TripDecision(False), "")
        self.last_input_tokens = max(self.last_input_tokens, inp)
        if self.tripped_decision is not None:
            return (self.tripped_decision, "")

        warning_note = ""
        if inp >= self.warn_input_tokens and not self.token_warned:
            self.token_warned = True
            warning_note = f"[Token 观察] 本次任务累计输入已达 {inp:,} tokens"

        return (TripDecision(False), warning_note)

    def format_efficiency_summary(
        self,
        *,
        duration_s: float,
        token_usage: dict[str, Any] | None,
        quota_delta_5h: int | float | None = None,
    ) -> str:
        """Return a 1-line execution efficiency summary including duplicate-read rate when relevant."""
        return format_efficiency_summary_line(
            duration_s=duration_s,
            token_usage=token_usage,
            quota_delta_5h=quota_delta_5h,
            steps=self.steps,
            # Suppress the ratio once unique reads can no longer be counted exactly.
            read_ops_total=self.read_ops_total if len(self.read_ops_unique) < self._HISTORY_LIMIT else 0,
            read_ops_unique=len(self.read_ops_unique),
            fallback_input_tokens=self.last_input_tokens,
        )
