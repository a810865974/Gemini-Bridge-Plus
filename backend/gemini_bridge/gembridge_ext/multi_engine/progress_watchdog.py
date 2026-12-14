"""Progress-Lease runtime watchdog for write-mode multi-engine delegation.

Zero external dependencies, zero LLM tokens:
- Tracks forward progress (new declared target coverage, read grace period, verification progress).
- Trips on 4 precise runaway patterns:
  1. Stall: consecutive steps without progress after read grace period.
  2. Churn / Oscillation: >= 4 edits to the same file or A -> B -> A content hash oscillation.
  3. Error Fingerprint Loop: same normalized command error failing 3 times in a row.
  4. Unplanned Scope Creep: unplanned touched files >= max(3, ceil(0.35 * len(declared_targets))).
- Dynamic disaster hard fuse: max(24, 8 + 3 * max(1, len(declared_targets))) steps.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
from pathlib import Path
import re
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
_LINE_NUM_RE = re.compile(
    r"(?::\d+(?::\d+)?\b|\bline\s+\d+\b|\bL\d+(?:-L?\d+)?\b)",
    re.IGNORECASE,
)

_IGNORED_LOCKFILES = frozenset({
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "uv.lock",
    "cargo.lock",
    "go.sum",
    "gemfile.lock",
    "composer.lock",
})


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


def _is_ignored_unplanned(rel_path: str) -> bool:
    low = _norm_rel(rel_path).lower()
    if not low:
        return True
    name = low.rsplit("/", 1)[-1]
    if name in _IGNORED_LOCKFILES:
        return True
    if name.endswith((".pyc", ".pyo", ".pyd")):
        return True
    parts = set(low.split("/"))
    if parts & {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}:
        return True
    return False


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
    if not s:
        return ""
    return hashlib.sha256(s.encode("utf-8", errors="replace")).hexdigest()[:16]


def format_budget_hint(declared_targets: list[str] | None = None) -> str:
    """Return a concise 1-line soft-landing discipline hint for sub-agent constraints."""
    n = len([t for t in (declared_targets or ()) if str(t or "").strip()])
    scope_txt = f"the {n} declared target file(s)" if n > 0 else "declared target files"
    return (
        f"- Progress-lease discipline: Focus strictly on {scope_txt}, avoid editing unrelated files, "
        "and if the same error fails twice, stop immediately and report the exact blocker instead of looping."
    )


def _hash_file(path: Path) -> str | None:
    try:
        if not path.is_file() or path.stat().st_size > 2_000_000:
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    except OSError:
        return None


class ProgressLeaseWatchdog:
    """Runtime progress-lease circuit breaker for `agent_delegate` write jobs."""

    def __init__(
        self,
        declared_targets: list[str] | None = None,
        *,
        stall_limit: int = 5,
        churn_limit: int = 4,
        error_loop_limit: int = 3,
    ) -> None:
        norm_targets: list[str] = []
        seen: set[str] = set()
        for raw in declared_targets or ():
            rel = _norm_rel(raw)
            if rel and rel.lower() not in seen:
                seen.add(rel.lower())
                norm_targets.append(rel)
        self.declared_targets: list[str] = norm_targets
        self._declared_lower: set[str] = {p.lower() for p in norm_targets}

        self.stall_limit: int = max(1, int(stall_limit))
        self.churn_limit: int = max(2, int(churn_limit))
        self.error_loop_limit: int = max(2, int(error_loop_limit))

        self.read_grace_steps: int = len(self.declared_targets) + 3
        self.hard_step_fuse: int = max(24, 8 + 3 * max(1, len(self.declared_targets)))

        self.steps: int = 0
        self.stall_steps: int = 0
        self.covered_targets: set[str] = set()
        self.touched_files: dict[str, str] = {}  # lower -> display rel
        self.file_edit_counts: dict[str, int] = {}
        self.file_hash_history: dict[str, list[str]] = {}

        self.last_cmd_failed: bool = False
        self.last_error_fp: str = ""
        self.last_exit_code: int | None = None
        self.consecutive_same_error: int = 0

        self._observed_disk_hashes: dict[str, str] = {}
        self._last_stderr_sig: str = ""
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
            return self._trip(
                "hard_fuse",
                f"任务步数达到灾难兜底上限（{self.steps}/{self.hard_step_fuse} 步），强制熔断以防死锁。",
            )
        return TripDecision(False)

    def _check_stall(self) -> TripDecision:
        if self.stall_steps >= self.stall_limit:
            return self._trip(
                "stall",
                f"读宽限期（{self.read_grace_steps} 步）结束后连续 {self.stall_steps} 步无新目标改动且无验证进展。",
            )
        return TripDecision(False)

    def seed_workspace_hashes(self, project_root: Path | None) -> None:
        """Record initial hashes for declared targets before a phase starts."""
        if project_root is None or not self.declared_targets:
            return
        try:
            root = project_root.resolve()
        except OSError:
            return
        for rel in self.declared_targets:
            h = _hash_file(root / rel)
            if h:
                self._observed_disk_hashes[rel.lower()] = h
                self.file_hash_history.setdefault(rel.lower(), [h])

    def record_file_change(self, path: str, *, content_hash: str | None = None) -> TripDecision:
        if self.tripped_decision is not None:
            return self.tripped_decision
        rel = _norm_rel(path)
        if not rel or _is_ignored_unplanned(rel):
            return TripDecision(False)

        self.steps += 1
        key = rel.lower()
        self.touched_files[key] = rel

        # 1. Unplanned Scope Creep check (when declared_targets is non-empty)
        if self._declared_lower:
            unplanned = [
                disp for k, disp in self.touched_files.items()
                if k not in self._declared_lower and not _is_ignored_unplanned(disp)
            ]
            creep_limit = max(3, math.ceil(0.35 * len(self._declared_lower)))
            if len(unplanned) >= creep_limit:
                sample = ", ".join(unplanned[:6])
                return self._trip(
                    "scope_creep",
                    f"未声明文件扩散达 {len(unplanned)} 个（阈值 {creep_limit}）：{sample}",
                )

        # 2. Target coverage progress resets stall counter
        if key in self._declared_lower and key not in self.covered_targets:
            self.covered_targets.add(key)
            self.stall_steps = 0

        # 3. Same-file churn & A -> B -> A oscillation check
        self.file_edit_counts[key] = self.file_edit_counts.get(key, 0) + 1
        if content_hash:
            hist = self.file_hash_history.setdefault(key, [])
            if not hist or hist[-1] != content_hash:
                if len(hist) >= 2 and content_hash in hist[:-1]:
                    return self._trip(
                        "churn",
                        f"文件 {rel} 出现内容哈希回摆（A -> B -> A 摇摆修改）。",
                    )
                hist.append(content_hash)

        if self.file_edit_counts[key] >= self.churn_limit:
            return self._trip(
                "churn",
                f"文件 {rel} 在单次任务内被累计改写 {self.file_edit_counts[key]} 次（阈值 {self.churn_limit}）。",
            )

        return self._check_hard_fuse()

    def record_command_result(self, exit_code: int, output: str = "") -> TripDecision:
        if self.tripped_decision is not None:
            return self.tripped_decision

        self.steps += 1
        rc = int(exit_code)
        if rc == 0:
            if self.last_cmd_failed:
                # Failed -> Succeeded: clear stall counter!
                self.stall_steps = 0
            elif self.steps > self.read_grace_steps:
                self.stall_steps += 1
            self.last_cmd_failed = False
            self.last_error_fp = ""
            self.last_exit_code = 0
            self.consecutive_same_error = 0
        else:
            fp = normalize_error_fingerprint(output) or f"exit:{rc}"
            if self.last_cmd_failed and fp == self.last_error_fp:
                self.consecutive_same_error += 1
                if self.consecutive_same_error >= self.error_loop_limit:
                    return self._trip(
                        "error_loop",
                        f"同一归一化报错指纹（{fp}）连续失败 {self.consecutive_same_error} 次（阈值 {self.error_loop_limit}）。",
                    )
                if self.steps > self.read_grace_steps:
                    self.stall_steps += 1
            else:
                if self.last_cmd_failed and (fp != self.last_error_fp or rc != self.last_exit_code):
                    # Error changed -> verification made forward progress!
                    self.stall_steps = 0
                elif self.steps > self.read_grace_steps:
                    self.stall_steps += 1
                self.last_cmd_failed = True
                self.last_error_fp = fp
                self.last_exit_code = rc
                self.consecutive_same_error = 1

        stall_dec = self._check_stall()
        if stall_dec.tripped:
            return stall_dec
        return self._check_hard_fuse()

    def record_step(self, kind: str = "read", detail: str = "") -> TripDecision:
        """Record a non-mutating reasoning/read/tool step."""
        del kind, detail
        if self.tripped_decision is not None:
            return self.tripped_decision
        self.steps += 1
        if self.steps > self.read_grace_steps:
            self.stall_steps += 1
            stall_dec = self._check_stall()
            if stall_dec.tripped:
                return stall_dec
        return self._check_hard_fuse()

    def poll_workspace_changes(self, project_root: Path | None) -> tuple[bool, TripDecision]:
        """Inspect declared target files on disk for hash changes since last observation."""
        if self.tripped_decision is not None:
            return False, self.tripped_decision
        if project_root is None or not self.declared_targets:
            return False, TripDecision(False)
        try:
            root = project_root.resolve()
        except OSError:
            return False, TripDecision(False)

        changed_any = False
        for rel in self.declared_targets:
            h = _hash_file(root / rel)
            if not h:
                continue
            key = rel.lower()
            prev = self._observed_disk_hashes.get(key)
            if prev != h:
                self._observed_disk_hashes[key] = h
                changed_any = True
                dec = self.record_file_change(rel, content_hash=h)
                if dec.tripped:
                    return True, dec
        return changed_any, TripDecision(False)

    def observe_progress_message(self, msg: str, *, project_root: Path | None = None) -> TripDecision:
        """Lightweight runtime hook for TurnRuntime `on_progress` strings."""
        if self.tripped_decision is not None:
            return self.tripped_decision
        text = str(msg or "").strip()
        if not text:
            return TripDecision(False)

        changed_any, dec = self.poll_workspace_changes(project_root)
        if dec.tripped:
            return dec

        if "正在编辑工作区文件" in text:
            # File change event; if hash already captured above, no extra stall step.
            if not changed_any:
                return self._check_hard_fuse()
            return TripDecision(False)
        if "命令已完成" in text:
            return TripDecision(False)
        if not changed_any:
            return self.record_step("progress", text)
        return TripDecision(False)

    def observe_stderr_lines(self, lines: list[str] | None) -> TripDecision:
        """Observe stderr tail lines for repeated fatal error loops."""
        if self.tripped_decision is not None or not lines:
            return self.tripped_decision or TripDecision(False)
        tail = "\n".join(str(x) for x in lines[-4:] if str(x).strip()).strip()
        if not tail or tail == self._last_stderr_sig:
            return TripDecision(False)
        self._last_stderr_sig = tail
        low = tail.lower()
        if any(k in low for k in ("error:", "traceback", "failed", "exception", "eperm", "syntaxerror")):
            return self.record_command_result(1, tail)
        return TripDecision(False)
