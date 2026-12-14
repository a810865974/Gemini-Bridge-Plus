"""Minimal high-SNR runtime watchdog for write-mode multi-engine delegation.

3 physical circuit breakers (+ explicit-edit A->B->A churn check):
1. error_loop: same command + same normalized error fingerprint fails 3x in a row with 0 file changes.
2. repeat_loop: identical non-reasoning tool/command operation repeats >= 6x in a row with 0 file changes.
3. hard_fuse: loose disaster step fuse max(40, 10 + 4 * max(1, len(declared_targets))) (non-reasoning only).
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re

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
    """Minimal physical circuit breaker for `agent_delegate` write jobs."""

    def __init__(
        self,
        declared_targets: list[str] | None = None,
        *,
        error_loop_limit: int = 3,
        repeat_loop_limit: int = 6,
        churn_limit: int = 6,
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
        self.hard_step_fuse: int = max(40, 10 + 4 * max(1, len(self.declared_targets)))

        self.steps: int = 0
        self.change_revision: int = 0
        self.file_edit_counts: dict[str, int] = {}
        self.file_hash_history: dict[str, list[str]] = {}
        self._last_error_key: tuple[str, str] | None = None
        self._last_error_rev: int = -1
        self.consecutive_same_error: int = 0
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
        if self.steps >= self.hard_step_fuse:
            return self._trip("hard_fuse", f"非推理步数达到灾难兜底上限（{self.steps}/{self.hard_step_fuse} 步），强制熔断以防死锁。")
        return TripDecision(False)

    def seed_workspace_hashes(self, project_root: Path | None) -> None:
        """No-op compatibility stub (disk hash polling removed)."""
        del project_root

    def record_file_change(self, path: str, *, content_hash: str | None = None) -> TripDecision:
        if self.tripped_decision is not None:
            return self.tripped_decision
        rel = _norm_rel(path)
        if not rel:
            return TripDecision(False)
        self.steps += 1
        self.change_revision += 1
        self._last_error_key = None
        self.consecutive_same_error = 0
        self._last_op_sig = ""
        self.consecutive_same_op = 0

        key = rel.lower()
        self.file_edit_counts[key] = self.file_edit_counts.get(key, 0) + 1
        if content_hash:
            hist = self.file_hash_history.setdefault(key, [])
            if not hist or hist[-1] != content_hash:
                if len(hist) >= 2 and content_hash in hist[:-1]:
                    return self._trip("churn", f"文件 {rel} 出现内容哈希回摆（A -> B -> A 摇摆修改）。")
                hist.append(content_hash)
        if self.file_edit_counts[key] >= self.churn_limit:
            return self._trip("churn", f"文件 {rel} 在单次任务内被累计改写 {self.file_edit_counts[key]} 次（阈值 {self.churn_limit}）。")
        return self._check_hard_fuse()

    def record_command_result(self, exit_code: int, output: str = "", *, command: str = "") -> TripDecision:
        if self.tripped_decision is not None:
            return self.tripped_decision
        self.steps += 1
        rc = int(exit_code)
        if rc == 0:
            self._last_error_key = None
            self.consecutive_same_error = 0
            return self._check_hard_fuse()
        norm_cmd = " ".join(str(command or "").split()).strip().lower()
        fp = normalize_error_fingerprint(output) or f"exit:{rc}"
        err_key = (norm_cmd, fp)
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

    def record_operation(self, signature: str, *, kind: str = "tool") -> TripDecision:
        """Record a non-reasoning tool/command operation for repeat-loop & hard-fuse tracking."""
        if self.tripped_decision is not None:
            return self.tripped_decision
        if str(kind or "").strip().lower() == "reasoning":
            return TripDecision(False)
        self.steps += 1
        sig = " ".join(str(signature or "").split()).strip().lower()
        if sig:
            if sig == self._last_op_sig and self._last_op_rev == self.change_revision:
                self.consecutive_same_op += 1
            else:
                self._last_op_sig = sig
                self._last_op_rev = self.change_revision
                self.consecutive_same_op = 1
            if self.consecutive_same_op >= self.repeat_loop_limit:
                return self._trip(
                    "repeat_loop",
                    f"完全相同的操作（{sig[:80]}）在 0 次文件修改期间连续重复 {self.consecutive_same_op} 次（阈值 {self.repeat_loop_limit}）。",
                )
        return self._check_hard_fuse()

    def observe_progress_message(self, msg: str, *, project_root: Path | None = None) -> TripDecision:
        """Compatibility shim for TurnRuntime `on_progress` strings (no disk polling)."""
        del project_root
        if self.tripped_decision is not None:
            return self.tripped_decision
        text = str(msg or "").strip()
        if not text or "正在深度推理" in text or "命令已完成" in text or "工具已完成" in text or "正在编辑工作区文件" in text:
            return TripDecision(False)
        return self.record_operation(text, kind="progress")
