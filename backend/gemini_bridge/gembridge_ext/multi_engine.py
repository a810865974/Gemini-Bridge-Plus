"""Built-in Multi-Engine Collaboration Module (Codex + AGY, official CLI only).

Zero third-party dependencies (Python 3.11+ stdlib only).
Provides:
- Official `codex app-server --stdio` JSON-RPC 2.0 client (persistent lazy spawn,
  `account/rateLimits/read` zero-token quota read, `thread/start`, `turn/start`,
  `turn/interrupt`).
- Official `agy -p ... --output-format stream-json` headless runner (`--model`,
  `--effort`, `--mode plan` / `--mode accept-edits`, `--conversation` reuse to
  avoid cold-cache penalty, and `agy -p /usage --output-format json` quota read).
- Local environment probe (`rg`, `git`, `pwsh`, `codex`, `agy`) to prevent wasted
  tool retries and Windows PowerShell UTF-8 mojibake.
- Zero-intrusion Git diff (`GIT_INDEX_FILE` + `git write-tree`) integrated with
  `CheckpointStore` so every file changed by Codex or AGY appears in the Sidecar
  HUD timeline with side-by-side Diff and one-click rollback.
- Per-project write mutex preventing concurrent workspace mutations.
- Bounded async job tracking with sync grace wait + L0 digest card + log spill.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any
import uuid

from ..settings import read_json, state_dir, write_json
from .checkpoints import CheckpointStore
from .compact import MAX_COMPACT_OUTPUT_CHARS, compact_command_output, spill_long_output
from .mcp_discovery import resolve_launch_argv

log = logging.getLogger("gembridge.multi_engine")

CONFIG_FILENAME = "multi_engine_config.json"
MODELS_CACHE_FILENAME = "multi_engine_models_cache.json"
SESSIONS_INDEX_FILENAME = "multi_engine_sessions.json"
COOLDOWN_FILENAME = "multi_engine_cooldown.json"
MAX_PERSISTED_SESSIONS = 40
PROMPT_WARN_CHARS = 12000
PROMPT_MAX_CHARS = 20000
INLINE_ANCHOR_MAX_LINES = 100
MODELS_CACHE_TTL_SEC = 86400.0
NEW_MODELS_SEEN_TTL_SEC = 86400.0
VALID_MODES = {"auto", "off"}
VALID_ENGINES = {"codex", "agy"}
VALID_EFFORTS = {"low", "medium", "high", "xhigh", "max", "ultra"}
VALID_EFFORT_POLICIES = {"auto", "low", "medium", "high", "xhigh", "max", "ultra"}
AGY_EFFORT_ORDER = ("low", "medium", "high", "xhigh")
_EFFORT_SCALE = ("low", "medium", "high", "xhigh", "max")
_POWERSHELL_SYNTAX_RE = re.compile(
    r"\$env:|\$LASTEXITCODE|\bGet-Content\b|\bSelect-Object\b|\bSelect-String\b|;",
    re.IGNORECASE,
)
_CODEX_DISABLE_NON_CODE_PLUGINS = (
    'plugins."browser@openai-bundled".enabled=false',
    'plugins."computer-use@openai-bundled".enabled=false',
    'plugins."unified-computer-use@openai-bundled".enabled=false',
)

DEFAULT_CONFIG: dict[str, Any] = {
    "mode": "auto",
    "codexEnabled": True,
    "codexModel": "",
    "codexEffortPolicy": "auto",
    "agyEnabled": True,
    "agyModel": "",
    "agyEffortPolicy": "auto",
    "allowAgyInAuto": True,
    "agyDailyModel": "gemini-4-neon-medium",
    "agyOrchestratorModel": "gemini-pro-orchestrator-neon",
    "agyHeavyModel": "gemini-4-carbon-high",
    "defaultTimeoutSec": 300,
    "syncGraceSec": 35,
    "quotaCacheTtlSec": 150,
}

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

MAX_JOBS = 60
MAX_L0_CHARS = 4800
MAX_READONLY_SUMMARY_CHARS = 3600
MAX_DIFF_CHARS = 1800
IDLE_REAP_SEC = 600.0
_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_FINDING_LINE_RE = re.compile(
    r"(?:^\s*#{1,4}\s|\bP[012]\b|高危|阻塞|根因|修复|结论|风险|建议|漏洞|Bug|BUG|ERROR|FAIL|\S+\.[a-zA-Z0-9]+:\d+)",
    re.IGNORECASE,
)

_CFG_LOCK = threading.RLock()
_WRITE_LOCKS_GUARD = threading.Lock()
_WRITE_LOCKS: dict[str, threading.Lock] = {}


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _utf8_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("LANG", "C.UTF-8")
    if extra:
        env.update(extra)
    return env


def _get_write_lock(project_root: Path) -> threading.Lock:
    key = str(project_root.resolve()).lower() if os.name == "nt" else str(project_root.resolve())
    with _WRITE_LOCKS_GUARD:
        lk = _WRITE_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _WRITE_LOCKS[key] = lk
        return lk


# ---------------------------------------------------------------------------
# Configuration Persistence
# ---------------------------------------------------------------------------

def _config_path(directory: Path | None) -> Path:
    base = (directory if directory is not None else state_dir()).resolve()
    return base / CONFIG_FILENAME


def _sanitize_config(raw: dict[str, Any] | None, existing: dict[str, Any] | None = None) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    prev = existing if isinstance(existing, dict) else {}

    def _pick(key: str, default: Any) -> Any:
        if key in src:
            return src[key]
        if key in prev:
            return prev[key]
        return default

    mode = str(_pick("mode", DEFAULT_CONFIG["mode"]) or "auto").strip().lower()
    if mode not in VALID_MODES:
        mode = "auto"

    codex_enabled = bool(_pick("codexEnabled", DEFAULT_CONFIG["codexEnabled"]))

    if "agyEnabled" in src:
        agy_enabled = bool(src["agyEnabled"])
    elif "allowAgyInAuto" in src:
        agy_enabled = bool(src["allowAgyInAuto"])
    elif "agyEnabled" in prev:
        agy_enabled = bool(prev["agyEnabled"])
    else:
        agy_enabled = bool(_pick("allowAgyInAuto", DEFAULT_CONFIG["agyEnabled"]))

    effort_policy = str(_pick("codexEffortPolicy", DEFAULT_CONFIG["codexEffortPolicy"]) or "auto").strip().lower()
    if effort_policy not in VALID_EFFORT_POLICIES:
        effort_policy = "auto"

    agy_effort_policy = str(_pick("agyEffortPolicy", DEFAULT_CONFIG["agyEffortPolicy"]) or "auto").strip().lower()
    if agy_effort_policy not in VALID_EFFORT_POLICIES:
        agy_effort_policy = "auto"

    def _clean_model(val: Any, fallback: str) -> str:
        s = str(val if val is not None else fallback).strip()
        return s[:120]

    try:
        timeout_sec = int(_pick("defaultTimeoutSec", DEFAULT_CONFIG["defaultTimeoutSec"]))
    except (TypeError, ValueError):
        timeout_sec = 300
    timeout_sec = max(30, min(600, timeout_sec))

    try:
        grace_sec = int(_pick("syncGraceSec", DEFAULT_CONFIG["syncGraceSec"]))
    except (TypeError, ValueError):
        grace_sec = 35
    grace_sec = max(5, min(45, grace_sec))

    try:
        quota_ttl = int(_pick("quotaCacheTtlSec", DEFAULT_CONFIG["quotaCacheTtlSec"]))
    except (TypeError, ValueError):
        quota_ttl = 150
    quota_ttl = max(30, min(900, quota_ttl))

    return {
        "mode": mode,
        "codexEnabled": codex_enabled,
        "codexModel": _clean_model(_pick("codexModel", ""), ""),
        "codexEffortPolicy": effort_policy,
        "agyEnabled": agy_enabled,
        "agyModel": _clean_model(_pick("agyModel", ""), ""),
        "agyEffortPolicy": agy_effort_policy,
        "allowAgyInAuto": agy_enabled,
        "agyDailyModel": _clean_model(_pick("agyDailyModel", DEFAULT_CONFIG["agyDailyModel"]), DEFAULT_CONFIG["agyDailyModel"]),
        "agyOrchestratorModel": _clean_model(_pick("agyOrchestratorModel", DEFAULT_CONFIG["agyOrchestratorModel"]), DEFAULT_CONFIG["agyOrchestratorModel"]),
        "agyHeavyModel": _clean_model(_pick("agyHeavyModel", DEFAULT_CONFIG["agyHeavyModel"]), DEFAULT_CONFIG["agyHeavyModel"]),
        "defaultTimeoutSec": timeout_sec,
        "syncGraceSec": grace_sec,
        "quotaCacheTtlSec": quota_ttl,
    }


def get_multi_engine_config(directory: Path | None = None) -> dict[str, Any]:
    with _CFG_LOCK:
        raw = read_json(_config_path(directory), {})
        cfg = _sanitize_config(raw)
        cfg["env"] = probe_local_env()
        return cfg


def save_multi_engine_config(directory: Path | None, patch: dict[str, Any]) -> dict[str, Any]:
    with _CFG_LOCK:
        p = _config_path(directory)
        existing = read_json(p, {})
        merged = _sanitize_config(patch, existing=existing if isinstance(existing, dict) else {})
        p.parent.mkdir(parents=True, exist_ok=True)
        write_json(p, merged)
        out = dict(merged)
        out["env"] = probe_local_env()
        return out


# ---------------------------------------------------------------------------
# Local Environment Probe & Prompt Hygiene
# ---------------------------------------------------------------------------

_ENV_CACHE: tuple[float, dict[str, Any]] | None = None


def _resolve_cli_binary(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        for ext in (".exe", ".cmd", ".bat"):
            cand = shutil.which(name + ext)
            if cand:
                return cand
        # Check common user-local Antigravity / Codex Desktop / npm global paths on Windows
        local_app = os.environ.get("LOCALAPPDATA", "")
        appdata = os.environ.get("APPDATA", "")
        home = Path.home()
        candidates: list[Path] = []
        if name == "agy":
            if local_app:
                candidates.append(Path(local_app) / "agy" / "bin" / "agy.exe")
                candidates.append(Path(local_app) / "Programs" / "antigravity" / "bin" / "agy.exe")
            candidates.append(home / ".local" / "bin" / "agy.exe")
        if name == "codex":
            if local_app:
                # Official Codex Desktop unpacked binary: %LOCALAPPDATA%\OpenAI\Codex\bin\*\codex.exe (newest by mtime)
                codex_bin_root = Path(local_app) / "OpenAI" / "Codex" / "bin"
                if codex_bin_root.is_dir():
                    found_exes = sorted(
                        (p for p in codex_bin_root.glob("*/codex.exe") if p.is_file()),
                        key=lambda p: p.stat().st_mtime,
                        reverse=True,
                    )
                    candidates.extend(found_exes)
            for ext_dir_name in (".antigravity", ".vscode"):
                ext_root = home / ext_dir_name / "extensions"
                if ext_root.is_dir():
                    found_ext = sorted(
                        (p for p in ext_root.glob("openai.chatgpt-*/bin/*/codex.exe") if p.is_file()),
                        key=lambda p: p.stat().st_mtime,
                        reverse=True,
                    )
                    candidates.extend(found_ext)
            if appdata:
                candidates.append(Path(appdata) / "npm" / "codex.cmd")
                candidates.append(Path(appdata) / "npm" / "codex.exe")
        for c in candidates:
            if c.is_file():
                return str(c)
    else:
        home = Path.home()
        for c in (home / ".local" / "bin" / name, Path("/usr/local/bin") / name):
            if c.is_file():
                return str(c)
    return None


def probe_local_env(*, force: bool = False) -> dict[str, Any]:
    global _ENV_CACHE
    now = time.monotonic()
    if not force and _ENV_CACHE is not None and (now - _ENV_CACHE[0]) < 120.0:
        return dict(_ENV_CACHE[1])

    codex_bin = _resolve_cli_binary("codex")
    agy_bin = _resolve_cli_binary("agy")
    git_bin = shutil.which("git")
    rg_bin = shutil.which("rg")
    pwsh_bin = shutil.which("pwsh")
    py_bin = shutil.which("python") or shutil.which("python3")

    missing_tools = []
    if not rg_bin:
        missing_tools.append("rg")
    if not pwsh_bin and os.name == "nt":
        missing_tools.append("pwsh")

    info = {
        "codexAvailable": bool(codex_bin),
        "codexPath": codex_bin or "",
        "agyAvailable": bool(agy_bin),
        "agyPath": agy_bin or "",
        "gitAvailable": bool(git_bin),
        "rgAvailable": bool(rg_bin),
        "pwshAvailable": bool(pwsh_bin),
        "pythonAvailable": bool(py_bin),
        "missingTools": missing_tools,
        "platform": os.name,
    }
    _ENV_CACHE = (now, info)
    return dict(info)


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


def _distill_readonly_text(text: str, max_chars: int = MAX_READONLY_SUMMARY_CHARS) -> tuple[str, bool]:
    """Zero-token structural distillation for read-only reports instead of blind prefix slicing.

    1. Strips ANSI escapes and collapses consecutive duplicate lines.
    2. If over budget, collapses long fenced code blocks (>10 lines) first.
    3. If still over budget, prioritizes headings and P0/P1/finding/file:line bullets so
       critical findings near the end of a review are preserved.
    """
    clean = _ANSI_RE.sub("", str(text or "")).replace("\r\n", "\n").strip()
    if not clean:
        return "", False

    deduped: list[str] = []
    blank_run = 0
    prev_line: str | None = None
    repeat_count = 0

    def _flush_prev() -> None:
        nonlocal prev_line, repeat_count
        if prev_line is not None:
            deduped.append(prev_line if repeat_count <= 1 else f"{prev_line} (x{repeat_count})")
            prev_line = None
            repeat_count = 0

    for ln in clean.split("\n"):
        if not ln.strip():
            _flush_prev()
            blank_run += 1
            if blank_run <= 1:
                deduped.append("")
            continue
        blank_run = 0
        if ln == prev_line:
            repeat_count += 1
        else:
            _flush_prev()
            prev_line = ln
            repeat_count = 1
    _flush_prev()

    stage1 = "\n".join(deduped).strip()
    if len(stage1) <= max_chars:
        return stage1, False

    compacted_lines: list[str] = []
    in_fence = False
    fence_buf: list[str] = []
    for ln in stage1.split("\n"):
        if ln.strip().startswith("```"):
            if not in_fence:
                in_fence = True
                fence_buf = [ln]
            else:
                fence_buf.append(ln)
                if len(fence_buf) > 12:
                    omitted = len(fence_buf) - 8
                    compacted_lines.extend(fence_buf[:5])
                    compacted_lines.append(f"... ({omitted} code lines omitted)")
                    compacted_lines.extend(fence_buf[-3:])
                else:
                    compacted_lines.extend(fence_buf)
                in_fence = False
                fence_buf = []
        elif in_fence:
            fence_buf.append(ln)
        else:
            compacted_lines.append(ln)
    if fence_buf:
        compacted_lines.extend(fence_buf[:6])

    stage2 = "\n".join(compacted_lines).strip()
    if len(stage2) <= max_chars:
        return stage2, True

    lines = stage2.split("\n")
    priority_idx: set[int] = set()
    for idx, ln in enumerate(lines):
        if _FINDING_LINE_RE.search(ln):
            priority_idx.add(idx)
            if idx + 1 < len(lines) and lines[idx + 1].strip():
                priority_idx.add(idx + 1)

    selected: list[tuple[int, str]] = []
    used = 0
    budget = max_chars - 64
    for idx in sorted(priority_idx):
        ln = lines[idx]
        add_len = len(ln) + 1
        if used + add_len > budget:
            break
        selected.append((idx, ln))
        used += add_len

    if len(selected) < 4:
        head_budget = int(budget * 0.72)
        tail_budget = budget - head_budget - 30
        distilled = stage2[:head_budget].rstrip() + "\n\n... (middle omitted) ...\n\n" + stage2[-tail_budget:].lstrip()
        return distilled.strip(), True

    out_lines: list[str] = []
    last_idx = -1
    for idx, ln in selected:
        if last_idx >= 0 and idx > last_idx + 1:
            out_lines.append(f"... ({idx - last_idx - 1} lines omitted)")
        out_lines.append(ln)
        last_idx = idx
    if last_idx < len(lines) - 1:
        out_lines.append(f"... ({len(lines) - 1 - last_idx} trailing lines omitted)")
    return "\n".join(out_lines).strip(), True


def _summarize_codex_command(cmd_str: str) -> str:
    """Extract readable action/target from verbose Windows PowerShell wrapper commands."""
    s = str(cmd_str or "").strip()
    if not s:
        return ""
    m_cmd = re.search(r"\b(?:Get-Content|gc|cat|type|Select-String)\b(.*)$", s, re.IGNORECASE)
    if m_cmd:
        tail = re.split(r"[|;\r\n]", m_cmd.group(1), maxsplit=1)[0]
        tokens = re.findall(r'"[^"]+"|\'[^\']+\'|\S+', tail)
        skip_next = False
        for tok in tokens:
            if skip_next:
                skip_next = False
                continue
            low = tok.lower()
            if low in (
                "-encoding", "-totalcount", "-first", "-tail", "-head",
                "-readcount", "-pattern", "-delimiter", "-wait", "-context",
            ):
                skip_next = True
                continue
            if low in ("-path", "-literalpath"):
                continue
            if tok.startswith("-"):
                continue
            target = tok.strip("'\"").replace("\\", "/")
            short = target.rsplit("/", 1)[-1] or target
            if short:
                return f"读取 {short}"
    m_git = re.search(r"\bgit\s+(grep|diff|status|log|show)\b([^\n|;]{0,60})", s, re.IGNORECASE)
    if m_git:
        return f"git {m_git.group(1)}{m_git.group(2)}".strip()[:80]
    return s[:100]


def _parse_anchor_range(lines_spec: str) -> tuple[int, int] | None:
    s = str(lines_spec or "").strip().lstrip("L").lstrip("l")
    if not s:
        return None
    m = re.match(r"^(\d+)(?:\s*[-–]\s*L?(\d+))?$", s, re.IGNORECASE)
    if not m:
        return None
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) else start
    if start < 1 or end < start:
        return None
    return start, end


def _inline_anchor_slices(
    prompt: str,
    anchors: list[dict[str, Any]] | None,
    cwd: Path | None,
    *,
    max_total_lines: int = INLINE_ANCHOR_MAX_LINES,
    max_chars: int = PROMPT_MAX_CHARS,
) -> str:
    """For small read-only anchors (<= 100 total lines), inline UTF-8 numbered excerpts directly into the prompt."""
    if not anchors or cwd is None:
        return prompt
    root = cwd.resolve()
    parsed: list[tuple[dict[str, Any], int, int]] = []
    total_lines = 0
    for a in anchors[:16]:
        if not isinstance(a, dict):
            continue
        ap = str(a.get("path") or "").strip()
        rng = _parse_anchor_range(str(a.get("lines") or ""))
        if not ap or rng is None:
            continue
        start, end = rng
        total_lines += (end - start + 1)
        parsed.append((a, start, end))
    if not parsed or total_lines > max_total_lines:
        return prompt

    result = prompt
    sep = "\n\nAnchored file excerpts (source text with line numbers):\n\n"
    for a, start, end in parsed:
        ap = str(a.get("path") or "").strip()
        try:
            target = (root / ap).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                continue
            raw_lines = target.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff").splitlines()
            chunk = raw_lines[start - 1 : end]
            if not chunk:
                continue
            excerpt = "\n".join([f"{ap}#L{start}-{end}"] + [f"{start + i}: {ln}" for i, ln in enumerate(chunk)])
            if len(result) + len(sep) + len(excerpt) > max_chars:
                continue
            result += sep + excerpt
            sep = "\n\n"
        except Exception:
            continue
    return result


def _compact_raw_log(raw: str) -> str:
    """Fold excessive blank lines and long monotonous command echo blocks before spilling raw logs."""
    if not raw:
        return ""
    norm = raw.replace("\r\n", "\n").replace("\r", "\n")
    norm = re.sub(r"\n{3,}", "\n\n", norm)
    lines = norm.split("\n")
    out: list[str] = []
    block: list[str] = []

    def _flush() -> None:
        if not block:
            return
        if len(block) > 200:
            omitted = len(block) - 120
            out.extend(block[:80])
            out.append(f"... ({omitted} lines folded) ...")
            out.extend(block[-40:])
        else:
            out.extend(block)
        block.clear()

    for ln in lines:
        if ln.startswith("[") and (ln.startswith("[item:") or ln.startswith("[assistant]") or ln.startswith("===")):
            _flush()
            out.append(ln)
        else:
            block.append(ln)
    _flush()
    return "\n".join(out)


def _resolve_supported_effort(requested: str, model_id: str, models: list[dict[str, Any]] | None) -> str:
    """Snap a requested Codex effort to the closest effort supported by the target model."""
    req = str(requested or "medium").strip().lower()
    if req == "ultra":
        req = "xhigh"
    if not models:
        return req if req in VALID_EFFORTS else "medium"
    target = None
    for m in models:
        if not isinstance(m, dict):
            continue
        if model_id and str(m.get("id") or "") == model_id:
            target = m
            break
        if not model_id and m.get("isDefault"):
            target = m
    if not target:
        return req if req in VALID_EFFORTS else "medium"
    supported = [str(e).strip().lower() for e in (target.get("efforts") or []) if str(e).strip()]
    if not supported or req in supported:
        return req if req in VALID_EFFORTS else "medium"
    req_idx = _EFFORT_SCALE.index(req) if req in _EFFORT_SCALE else 1
    best = supported[0]
    best_dist = 999
    for cand in supported:
        c_idx = _EFFORT_SCALE.index(cand) if cand in _EFFORT_SCALE else 1
        d = abs(c_idx - req_idx)
        if d < best_dist:
            best_dist = d
            best = cand
    return best


def _compute_agy_usage_delta(
    current: dict[str, Any] | None,
    previous: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Convert AGY's conversation-cumulative usage into single-turn delta when reusing a conversation."""
    if not isinstance(current, dict):
        return current
    if not isinstance(previous, dict):
        return current
    c_in = int(current.get("inputTokens") or 0)
    p_in = int(previous.get("inputTokens") or 0)
    c_cache = int(current.get("cachedInputTokens") or 0)
    p_cache = int(previous.get("cachedInputTokens") or 0)
    c_out = int(current.get("outputTokens") or 0)
    p_out = int(previous.get("outputTokens") or 0)
    c_reason = int(current.get("reasoningOutputTokens") or 0)
    p_reason = int(previous.get("reasoningOutputTokens") or 0)
    if c_in < p_in or c_out < p_out or c_cache < p_cache:
        return current
    d_in = max(0, c_in - p_in)
    d_cache = max(0, c_cache - p_cache)
    d_out = max(0, c_out - p_out)
    d_reason = max(0, c_reason - p_reason)
    d_total = d_in + d_out
    denom = d_in + d_cache
    pct = round((d_cache / denom) * 100.0, 1) if denom > 0 and d_cache > 0 else 0.0
    out: dict[str, Any] = {
        "inputTokens": d_in,
        "cachedInputTokens": d_cache,
        "outputTokens": d_out,
        "totalTokens": d_total,
        "cacheHitPct": pct,
    }
    if d_reason > 0:
        out["reasoningOutputTokens"] = d_reason
    return out


def build_hygiene_prefix(
    *,
    readonly: bool,
    has_verify_cmd: bool,
    target_files: list[str] | None = None,
    anchors: list[dict[str, Any]] | None = None,
    verify_cmds: list[str] | None = None,
    engine: str = "",
) -> str:
    env_info = probe_local_env()
    lines = ["[Bridge Execution Constraints]"]
    if env_info.get("platform") == "nt":
        lines.append(
            "- Environment: Windows. Always use UTF-8 encoding. In PowerShell, use `Get-Content -Encoding UTF8 <file> | Select-Object -Skip <N> -First <M>` for line slices, and avoid PowerShell ConstrainedLanguage .NET static calls like `[Math]::Min`."
        )
    if not env_info.get("rgAvailable"):
        lines.append("- `rg` (ripgrep) is NOT installed. Do NOT run `rg`; use `git grep`, Python, or PowerShell `Select-String` instead.")
    has_scope = bool(anchors or target_files)
    if readonly:
        lines.append(
            "- Mode: READ-ONLY analysis/review. Do NOT modify any workspace files and do NOT run disk-writing build, typecheck, or test commands (avoids EPERM). Output high-density structured findings directly: group by severity (`P0` / `P1`), format each item as `file:line — root cause — concrete fix`, omit filler intros/outros and large verbatim code dumps, and keep the final report concise (~2500-3200 chars)."
        )
        if str(engine or "").strip().lower() == "agy":
            lines.append(
                "- AGY Headless Read-Only Rule: External MCP tools and Bash/PowerShell shell commands are auto-denied in headless read-only mode. Do NOT invoke any MCP tool or shell command; use ONLY built-in `grep`, `glob`, and `read_file` (search with `grep`/`glob` first, then batch parallel targeted `read_file` line slices <= 120 lines each rather than dumping whole files)."
            )
        elif str(engine or "").strip().lower() == "codex":
            lines.append(
                "- Codex Read-Only Batching Rule: Avoid issuing dozens of tiny sequential shell calls. Start with `git diff` / `git grep` to locate symbols, then batch 2-4 targeted file slices (<= 120 lines per slice) into a single shell/Python command per turn to keep tool-call count low and cache reuse high."
            )
        if has_scope:
            lines.append(
                "- Scoped read budget: Focus directly on the provided anchors/files; read only matched slices (<= 200 lines each) and keep total read-only tool calls within 8-10."
            )
        else:
            lines.append(
                "- Full-repo hygiene: Search symbols first and read only matched slices; do NOT sequentially dump entire 1000+ line files."
            )
    else:
        lines.append("- Mode: Workspace edit. Keep changes minimal, focused, and clean.")
        if has_verify_cmd or verify_cmds:
            lines.append(
                "- Verification will be executed locally by the Bridge at zero token cost right after your turn. Do NOT run the full test/build suite yourself; only run a targeted single-file check if strictly necessary."
            )
    if target_files:
        scoped = ", ".join(str(f).strip() for f in target_files[:12] if str(f).strip())
        if scoped:
            lines.append(f"- Focus files: {scoped}")
    if anchors:
        anchor_lines: list[str] = []
        for a in anchors[:16]:
            if not isinstance(a, dict):
                continue
            ap = str(a.get("path") or "").strip()
            if not ap:
                continue
            al = str(a.get("lines") or "").strip()
            an = str(a.get("note") or "").strip()
            anchor_lines.append(f"  - {ap}{('#L' + al) if al else ''}{(': ' + an) if an else ''}")
        if anchor_lines:
            lines.append("- Target anchors (read these directly instead of rescanning):")
            lines.extend(anchor_lines)
    return "\n".join(lines) + "\n\n"


# ---------------------------------------------------------------------------
# Zero-Intrusion Git Baseline & Diff + Checkpoint Capture
# ---------------------------------------------------------------------------

def _run_git(cwd: Path, args: list[str], *, env_extra: dict[str, str] | None = None, timeout: float = 20.0) -> tuple[int, str, str]:
    git_bin = shutil.which("git")
    if not git_bin:
        return 127, "", "git not found"
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": _utf8_env(env_extra),
        "timeout": timeout,
    }
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    try:
        proc = subprocess.run([git_bin, "--no-optional-locks", *args], **kwargs)
        return (
            proc.returncode,
            proc.stdout.decode("utf-8", errors="replace"),
            proc.stderr.decode("utf-8", errors="replace"),
        )
    except Exception as exc:
        return 1, "", str(exc)


def _capture_git_baseline(cwd: Path) -> str | None:
    """Capture current working-tree snapshot via temporary GIT_INDEX_FILE (zero intrusion)."""
    rc, top, _ = _run_git(cwd, ["rev-parse", "--show-toplevel"])
    if rc != 0 or not top.strip():
        return None
    tmp_dir = Path(tempfile.mkdtemp(prefix="gbp_idx_"))
    tmp_idx = tmp_dir / "index"
    try:
        env_extra = {"GIT_INDEX_FILE": str(tmp_idx)}
        rc_read, _, _ = _run_git(cwd, ["read-tree", "HEAD"], env_extra=env_extra)
        if rc_read != 0:
            # Repo may have no commits yet; ignore read-tree failure
            pass
        _run_git(cwd, ["add", "-A", "."], env_extra=env_extra)
        rc_wt, tree_hash, _ = _run_git(cwd, ["write-tree"], env_extra=env_extra)
        if rc_wt == 0 and tree_hash.strip():
            return tree_hash.strip()
        return None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _compute_git_diff_since_baseline(cwd: Path, baseline_tree: str | None) -> dict[str, Any]:
    """Compute changed files and bounded unified diff against baseline tree without touching user's index."""
    if not baseline_tree:
        return {"changedFiles": [], "diffSummary": "", "diffTruncated": False}
    tmp_dir = Path(tempfile.mkdtemp(prefix="gbp_idx_"))
    tmp_idx = tmp_dir / "index"
    try:
        env_extra = {"GIT_INDEX_FILE": str(tmp_idx)}
        _run_git(cwd, ["read-tree", baseline_tree], env_extra=env_extra)
        _run_git(cwd, ["add", "-A", "."], env_extra=env_extra)
        rc_wt, after_tree, _ = _run_git(cwd, ["write-tree"], env_extra=env_extra)
        if rc_wt != 0 or not after_tree.strip():
            return {"changedFiles": [], "diffSummary": "", "diffTruncated": False}
        after = after_tree.strip()
        if after == baseline_tree:
            return {"changedFiles": [], "diffSummary": "", "diffTruncated": False}

        rc_ns, ns_out, _ = _run_git(cwd, ["diff-tree", "-r", "--name-status", "--no-commit-id", baseline_tree, after])
        changed_files: list[str] = []
        if rc_ns == 0:
            for ln in ns_out.splitlines():
                parts = ln.split("\t")
                if len(parts) >= 2:
                    changed_files.append(parts[-1].strip())

        rc_df, df_out, _ = _run_git(cwd, ["diff-tree", "-p", "--no-commit-id", "-U2", baseline_tree, after])
        diff_text = df_out if rc_df == 0 else ""
        truncated = len(diff_text) > MAX_DIFF_CHARS
        if truncated:
            diff_text = diff_text[:MAX_DIFF_CHARS] + "\n... [diff truncated]"
        return {
            "changedFiles": changed_files,
            "diffSummary": diff_text,
            "diffTruncated": truncated,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Official Codex JSON-RPC 2.0 Client (`codex app-server --stdio`)
# ---------------------------------------------------------------------------

class CodexRpcClient:
    """Lazy persistent JSON-RPC 2.0 client over official `codex app-server --stdio`."""

    def __init__(self) -> None:
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._listeners: set[Any] = set()
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail: list[str] = []
        self._initialized = False
        self._last_used = 0.0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._active_threads: set[str] = set()
        self._active_turns: int = 0

    @staticmethod
    def _kill_tree(pid: int | None) -> None:
        if not pid or pid <= 0:
            return
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True,
                    timeout=5.0,
                    creationflags=CREATE_NO_WINDOW,
                )
            except Exception:
                pass
        else:
            try:
                os.killpg(os.getpgid(pid), 9)
            except Exception:
                try:
                    os.kill(pid, 9)
                except Exception:
                    pass

    def _is_alive(self) -> bool:
        try:
            cur_loop = asyncio.get_running_loop()
        except RuntimeError:
            cur_loop = None
        return (
            self._proc is not None
            and self._proc.returncode is None
            and self._initialized
            and self._loop is cur_loop
        )

    async def ensure_initialized(self) -> None:
        async with self._lock:
            if self._is_alive():
                self._last_used = time.monotonic()
                return
            await self._close_locked()
            codex_bin = _resolve_cli_binary("codex")
            if not codex_bin:
                raise RuntimeError("未找到本机 codex 命令，请先安装并登录官方 Codex CLI。")
            codex_args: list[str] = []
            for ov in _CODEX_DISABLE_NON_CODE_PLUGINS:
                codex_args.extend(["-c", ov])
            codex_args.extend(["app-server", "--stdio"])
            argv = resolve_launch_argv(codex_bin, codex_args)
            kwargs: dict[str, Any] = {
                "stdin": asyncio.subprocess.PIPE,
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
                "env": _utf8_env(),
                "limit": 8 * 1024 * 1024,
            }
            if os.name == "nt":
                kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
            self._proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
            self._stderr_tail = []
            self._reader_task = asyncio.create_task(self._read_loop(self._proc))
            self._stderr_task = asyncio.create_task(self._stderr_drain_loop(self._proc))
            try:
                await self._request(
                    "initialize",
                    {"clientInfo": {"name": "gemini-bridge-plus", "version": "1.0.0"}},
                    timeout=20.0,
                )
                await self._notify("initialized", {})
                self._initialized = True
                self._loop = asyncio.get_running_loop()
                self._last_used = time.monotonic()
            except Exception:
                await self._close_locked()
                raise

    async def _stderr_drain_loop(self, proc: asyncio.subprocess.Process) -> None:
        if proc.stderr is None:
            return
        try:
            while True:
                raw_line = await proc.stderr.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if line:
                    self._stderr_tail.append(line)
                    if len(self._stderr_tail) > 40:
                        del self._stderr_tail[:-40]
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _reply_server_request(self, req_id: Any, method: str) -> None:
        try:
            low = method.lower()
            if "elicitation" in low:
                await self._send_json({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"action": "decline", "content": None, "_meta": None},
                })
            elif "approval" in low:
                await self._send_json({"jsonrpc": "2.0", "id": req_id, "result": {"decision": "decline"}})
            else:
                await self._send_json({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unsupported client method: {method}"},
                })
        except Exception:
            pass

    async def _read_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            while True:
                raw_line = await proc.stdout.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                msg_id = msg.get("id")
                has_method = isinstance(msg.get("method"), str) and bool(msg.get("method"))
                if msg_id is not None and has_method:
                    # Server-initiated JSON-RPC request: reply immediately so peer never hangs
                    method = str(msg["method"])
                    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                    for cb in list(self._listeners):
                        try:
                            cb(method, params)
                        except Exception:
                            pass
                    asyncio.create_task(self._reply_server_request(msg_id, method))
                elif isinstance(msg_id, int) and msg_id in self._pending:
                    fut = self._pending.pop(msg_id)
                    if not fut.done():
                        if "error" in msg and msg["error"] is not None:
                            err = msg["error"]
                            err_msg = err.get("message") if isinstance(err, dict) else str(err)
                            fut.set_exception(RuntimeError(f"Codex RPC error: {err_msg}"))
                        else:
                            fut.set_result(msg.get("result"))
                elif has_method:
                    method = str(msg["method"])
                    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
                    for cb in list(self._listeners):
                        try:
                            cb(method, params)
                        except Exception:
                            pass
        finally:
            if self._proc is proc:
                self._initialized = False
                tail_hint = " | ".join(self._stderr_tail[-3:]) if self._stderr_tail else ""
                exit_err = f"Codex app-server exited unexpectedly{(': ' + tail_hint[:240]) if tail_hint else ''}"
                for fut in list(self._pending.values()):
                    if not fut.done():
                        fut.set_exception(RuntimeError(exit_err))
                self._pending.clear()
                # Immediately wake any waiting run_turn() listeners instead of hanging until timeout_sec
                for cb in list(self._listeners):
                    try:
                        cb("turn/completed", {"turn": {"status": "failed", "error": {"message": exit_err}}})
                    except Exception:
                        pass

    async def _send_json(self, payload: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("Codex app-server is not running")
        line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            self._proc.stdin.write(line)
            await self._proc.stdin.drain()

    async def _request(self, method: str, params: dict[str, Any], *, timeout: float = 30.0) -> Any:
        req_id = self._next_id
        self._next_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = fut
        try:
            await self._send_json({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            return await asyncio.wait_for(fut, timeout=timeout)
        except Exception:
            self._pending.pop(req_id, None)
            raise

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        await self._send_json({"jsonrpc": "2.0", "method": method, "params": params})

    async def read_rate_limits(self) -> dict[str, Any]:
        await self.ensure_initialized()
        res = await self._request("account/rateLimits/read", {}, timeout=15.0)
        return res if isinstance(res, dict) else {}

    async def list_models(self) -> list[dict[str, Any]]:
        await self.ensure_initialized()
        res = await self._request("model/list", {}, timeout=15.0)
        raw_items = (res or {}).get("data") if isinstance(res, dict) else []
        models: list[dict[str, Any]] = []
        if not isinstance(raw_items, list):
            return models
        for item in raw_items:
            if not isinstance(item, dict) or item.get("hidden"):
                continue
            mid = str(item.get("id") or item.get("model") or "").strip()
            if not mid:
                continue
            display = str(item.get("displayName") or mid).strip()
            efforts: list[str] = []
            for e in item.get("supportedReasoningEfforts") or []:
                if isinstance(e, dict):
                    ev = str(e.get("reasoningEffort") or "").strip().lower()
                    if ev and ev not in efforts:
                        efforts.append(ev)
                elif isinstance(e, str) and e.strip():
                    ev = e.strip().lower()
                    if ev not in efforts:
                        efforts.append(ev)
            models.append({
                "id": mid,
                "displayName": display,
                "efforts": efforts,
                "defaultEffort": str(item.get("defaultReasoningEffort") or "medium").strip().lower(),
                "isDefault": bool(item.get("isDefault")),
            })
        return models

    async def compact_thread(self, thread_id: str) -> bool:
        """Ask codex app-server to compact a long thread's context history."""
        if not self._is_alive() or not thread_id:
            return False
        try:
            await self._request("thread/compact/start", {"threadId": thread_id}, timeout=20.0)
            return True
        except Exception:
            return False

    async def interrupt_turn(self, thread_id: str, turn_id: str) -> bool:
        if not self._is_alive() or not thread_id or not turn_id:
            return False
        try:
            await self._request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout=8.0)
            return True
        except Exception:
            return False

    async def run_turn(
        self,
        *,
        cwd: Path,
        prompt: str,
        readonly: bool,
        effort: str = "medium",
        model: str = "",
        thread_id: str = "",
        timeout_sec: int = 300,
        idle_timeout_sec: float = 90.0,
        cancel_event: asyncio.Event | None = None,
        on_progress: Any = None,
        on_token_usage: Any = None,
        on_event: Any = None,
    ) -> dict[str, Any]:
        await self.ensure_initialized()
        cwd_str = str(cwd.resolve())
        sandbox = "read-only" if readonly else "workspace-write"

        async with self._lock:
            self._active_turns += 1
        try:
            tid = str(thread_id or "").strip()
            if not tid:
                start_params: dict[str, Any] = {
                    "cwd": cwd_str,
                    "approvalPolicy": "never",
                    "sandbox": sandbox,
                }
                if model:
                    start_params["model"] = model
                t_res = await self._request("thread/start", start_params, timeout=30.0)
                tid = str(((t_res or {}).get("thread") or {}).get("id") or "")
                if not tid:
                    raise RuntimeError("Codex thread/start returned empty thread id")
                self._active_threads.add(tid)
            elif tid not in self._active_threads:
                resume_params: dict[str, Any] = {
                    "threadId": tid,
                    "cwd": cwd_str,
                    "approvalPolicy": "never",
                    "sandbox": sandbox,
                }
                if model:
                    resume_params["model"] = model
                try:
                    await self._request("thread/resume", resume_params, timeout=30.0)
                    self._active_threads.add(tid)
                except Exception as exc:
                    log.warning("Codex thread/resume failed for %s: %s", tid, exc)
                    raise RuntimeError(f"Codex thread/resume failed for {tid}: {exc}") from exc
        except BaseException:
            async with self._lock:
                self._active_turns = max(0, self._active_turns - 1)
            raise

        done_event = asyncio.Event()
        now_mono = time.monotonic()
        state_box: dict[str, Any] = {
            "turn_id": "",
            "status": "completed",
            "error": "",
            "delta_text": [],
            "messages": [],
            "cmd_outputs": [],
            "raw_logs": [],
            "token_usage": None,
            "cumulative_token_usage": None,
            "last_event_ts": now_mono,
            "active_cmds": 0,
            "idle_timed_out": False,
        }

        def _touch_event() -> None:
            ts_m = time.monotonic()
            state_box["last_event_ts"] = ts_m
            if callable(on_event):
                try:
                    on_event(ts_m)
                except Exception:
                    pass

        def _listener(method: str, params: dict[str, Any]) -> None:
            p_tid = params.get("threadId")
            if p_tid is not None and p_tid != tid:
                return
            if p_tid is None and method != "turn/completed":
                return
            active_turn = state_box["turn_id"]
            if active_turn and isinstance(params.get("turnId"), str) and params["turnId"] != active_turn:
                return
            _touch_event()
            if method == "thread/tokenUsage/updated":
                tu = params.get("tokenUsage")
                if isinstance(tu, dict):
                    last_u = tu.get("last")
                    total_u = tu.get("total")
                    raw_u = last_u if _normalize_token_usage(last_u) is not None else total_u
                    state_box["token_usage"] = raw_u
                    if isinstance(total_u, dict):
                        state_box["cumulative_token_usage"] = total_u
                    if callable(on_token_usage) and raw_u is not None:
                        try:
                            on_token_usage(raw_u)
                        except Exception:
                            pass
            elif method == "item/agentMessage/delta":
                delta = params.get("delta")
                if isinstance(delta, str):
                    state_box["delta_text"].append(delta)
            elif method == "item/commandExecution/outputDelta":
                delta = params.get("delta")
                if isinstance(delta, str):
                    state_box["cmd_outputs"].append(delta)
                    state_box["raw_logs"].append(delta)
            elif method in ("item/started", "item/updated"):
                item = params.get("item")
                if isinstance(item, dict):
                    itype = str(item.get("type") or "")
                    if method == "item/started" and itype == "commandExecution":
                        state_box["active_cmds"] = int(state_box["active_cmds"]) + 1
                    if callable(on_progress):
                        if itype == "commandExecution":
                            cmd = item.get("command")
                            cmd_str = " ".join(cmd) if isinstance(cmd, list) else str(cmd or "")
                            on_progress(f"运行命令: {_summarize_codex_command(cmd_str)}")
                        elif itype == "fileChange":
                            on_progress("正在编辑工作区文件")
                        elif itype == "reasoning":
                            on_progress("正在深度推理")
            elif method == "item/completed":
                item = params.get("item")
                if isinstance(item, dict):
                    itype = str(item.get("type") or "")
                    if itype == "agentMessage" and isinstance(item.get("text"), str):
                        state_box["messages"].append(item["text"])
                        state_box["raw_logs"].append(f"[assistant] {item['text']}")
                    else:
                        state_box["raw_logs"].append(f"[item:{itype or 'unknown'}]")
                        if itype == "commandExecution":
                            state_box["active_cmds"] = max(0, int(state_box["active_cmds"]) - 1)
                            if state_box["active_cmds"] == 0 and callable(on_progress):
                                on_progress("命令已完成，等待模型响应...")
            elif method == "turn/completed":
                turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
                if active_turn and turn.get("id") and turn["id"] != active_turn:
                    return
                state_box["status"] = str(turn.get("status") or "completed")
                err = turn.get("error")
                if isinstance(err, dict) and err.get("message"):
                    state_box["error"] = str(err["message"])
                done_event.set()

        self._listeners.add(_listener)
        try:
            sandbox_policy: dict[str, Any] = (
                {"type": "readOnly", "networkAccess": False}
                if readonly
                else {
                    "type": "workspaceWrite",
                    "writableRoots": [cwd_str],
                    "networkAccess": False,
                    "excludeTmpdirEnvVar": False,
                    "excludeSlashTmp": False,
                }
            )
            eff = effort if effort in VALID_EFFORTS else "medium"
            recycle_proc = False
            try:
                try:
                    turn_res = await self._request(
                        "turn/start",
                        {
                            "threadId": tid,
                            "input": [{"type": "text", "text": prompt, "text_elements": []}],
                            "cwd": cwd_str,
                            "approvalPolicy": "never",
                            "sandboxPolicy": sandbox_policy,
                            "effort": eff,
                        },
                        timeout=30.0,
                    )
                except asyncio.TimeoutError:
                    recycle_proc = True
                    raise
                if isinstance(turn_res, dict) and isinstance(turn_res.get("turn"), dict):
                    state_box["turn_id"] = str(turn_res["turn"].get("id") or "")
                _touch_event()

                deadline = time.monotonic() + float(timeout_sec)
                idle_sec = float(idle_timeout_sec or 0.0)
                wait_tasks = [asyncio.create_task(done_event.wait())]
                if cancel_event is not None:
                    wait_tasks.append(asyncio.create_task(cancel_event.wait()))
                try:
                    while True:
                        now = time.monotonic()
                        remaining = deadline - now
                        if remaining <= 0:
                            state_box["status"] = "failed"
                            state_box["error"] = f"Codex turn timed out after {timeout_sec}s"
                            interrupted_ok = await self.interrupt_turn(tid, state_box["turn_id"])
                            if interrupted_ok and not done_event.is_set():
                                try:
                                    await asyncio.wait_for(done_event.wait(), timeout=4.0)
                                except asyncio.TimeoutError:
                                    pass
                            if not interrupted_ok or not done_event.is_set():
                                recycle_proc = True
                            break
                        step_timeout = min(5.0, remaining)
                        done_set, _ = await asyncio.wait(
                            wait_tasks,
                            timeout=step_timeout,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if done_set:
                            if cancel_event is not None and cancel_event.is_set() and not done_event.is_set():
                                idle_age = time.monotonic() - float(state_box["last_event_ts"])
                                state_box["status"] = "interrupted"
                                state_box["error"] = "Cancelled by user"
                                interrupted_ok = await self.interrupt_turn(tid, state_box["turn_id"])
                                if interrupted_ok and not done_event.is_set():
                                    try:
                                        await asyncio.wait_for(done_event.wait(), timeout=4.0)
                                    except asyncio.TimeoutError:
                                        pass
                                if not interrupted_ok or not done_event.is_set() or idle_age >= 30.0:
                                    recycle_proc = True
                            break
                        if idle_sec > 0:
                            idle_age = time.monotonic() - float(state_box["last_event_ts"])
                            effective_idle = max(idle_sec, 150.0) if int(state_box["active_cmds"]) > 0 else idle_sec
                            if idle_age >= effective_idle:
                                state_box["status"] = "failed"
                                state_box["idle_timed_out"] = True
                                state_box["error"] = (
                                    f"Codex 上游连接静默超时（{int(idle_age)}s 无事件），已回收连接"
                                )
                                await self.interrupt_turn(tid, state_box["turn_id"])
                                recycle_proc = True
                                break
                finally:
                    for t in wait_tasks:
                        if not t.done():
                            t.cancel()
            finally:
                async with self._lock:
                    self._active_turns = max(0, self._active_turns - 1)
                    # Always recycle on unconfirmed write-turn termination so write_lock is never released early;
                    # for read-only turns, recycle only when no other concurrent turn shares this process.
                    if recycle_proc and (not readonly or self._active_turns == 0):
                        await self._close_locked()
        finally:
            self._listeners.discard(_listener)
            self._last_used = time.monotonic()

        assistant_text = "\n\n".join(state_box["messages"]).strip() or "".join(state_box["delta_text"]).strip()
        return {
            "engine": "codex",
            "threadId": tid,
            "turnId": state_box["turn_id"],
            "status": state_box["status"],
            "assistantText": assistant_text,
            "error": state_box["error"],
            "rawLog": "\n".join(state_box["raw_logs"]),
            "tokenUsage": state_box["token_usage"],
            "cumulativeTokenUsage": state_box["cumulative_token_usage"],
            "idleTimedOut": bool(state_box["idle_timed_out"]),
            "stderrTail": list(self._stderr_tail[-10:]),
        }

    async def _close_locked(self) -> None:
        self._initialized = False
        self._active_threads.clear()
        if self._reader_task is not None:
            self._reader_task.cancel()
            self._reader_task = None
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            self._stderr_task = None
        proc = self._proc
        self._proc = None
        if proc is not None and proc.returncode is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:
                pass
            if os.name == "nt":
                # Kill full process tree on Windows to reap leaked child stdio MCP processes (e.g. node_repl.exe).
                self._kill_tree(proc.pid)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    pass
            else:
                try:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        self._kill_tree(proc.pid)
                        try:
                            await asyncio.wait_for(proc.wait(), timeout=2.0)
                        except Exception:
                            pass
                except Exception:
                    self._kill_tree(proc.pid)

    async def close(self) -> None:
        async with self._lock:
            await self._close_locked()


# ---------------------------------------------------------------------------
# Official AGY Headless Runner (`agy -p ... --output-format stream-json`)
# ---------------------------------------------------------------------------

def _is_orchestrator_model(model: str) -> bool:
    return "orchestrator" in str(model or "").strip().lower()


_AGY_EFFORT_SUFFIX_RE = re.compile(r"-(low|medium|high|xhigh)$", re.IGNORECASE)
_AGY_LABEL_EFFORT_RE = re.compile(r"\s*\((Low|Medium|High|XHigh)\)\s*$", re.IGNORECASE)


def _parse_agy_models_output(raw_text: str) -> list[dict[str, Any]]:
    """Group official `agy models` lines into model families + supported efforts."""
    families: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for raw_line in (raw_text or "").splitlines():
        line = raw_line.strip()
        if not line or line.lower().startswith("fetching"):
            continue
        if "\t" in line:
            mid, label = line.split("\t", 1)
        else:
            parts = line.split(None, 1)
            mid = parts[0]
            label = parts[1] if len(parts) > 1 else parts[0]
        mid = mid.strip()
        label = label.strip() or mid
        if not mid or mid.startswith("-"):
            continue

        m = _AGY_EFFORT_SUFFIX_RE.search(mid)
        if m and not _is_orchestrator_model(mid) and not _is_orchestrator_model(label):
            eff = m.group(1).lower()
            base_id = mid[: m.start()]
            base_label = _AGY_LABEL_EFFORT_RE.sub("", label).strip() or base_id
            fam = families.get(base_id)
            if fam is None:
                fam = {
                    "id": base_id,
                    "displayName": base_label,
                    "efforts": [],
                    "effortIds": {},
                    "isOrchestrator": False,
                }
                families[base_id] = fam
                order.append(base_id)
            if eff not in fam["efforts"]:
                fam["efforts"].append(eff)
            fam["effortIds"][eff] = mid
        else:
            if mid not in families:
                families[mid] = {
                    "id": mid,
                    "displayName": label,
                    "efforts": [],
                    "effortIds": {},
                    "isOrchestrator": _is_orchestrator_model(mid) or _is_orchestrator_model(label),
                }
                order.append(mid)

    out: list[dict[str, Any]] = []
    for fid in order:
        fam = families[fid]
        if fam["efforts"]:
            fam["efforts"] = sorted(
                fam["efforts"],
                key=lambda x: AGY_EFFORT_ORDER.index(x) if x in AGY_EFFORT_ORDER else 99,
            )
        out.append(fam)
    return out


async def _terminate_subprocess_tree(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None:
        return
    if proc.returncode is None:
        CodexRpcClient._kill_tree(proc.pid)
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except Exception:
            pass


async def _fetch_agy_models_official() -> dict[str, Any]:
    agy_bin = _resolve_cli_binary("agy")
    if not agy_bin:
        return {"ok": False, "models": [], "error": "agy CLI 未安装"}
    argv = resolve_launch_argv(agy_bin, ["models"])
    kwargs: dict[str, Any] = {
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": _utf8_env({"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}),
    }
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=20.0)
        out_text = stdout_b.decode("utf-8", errors="replace")
        err_text = stderr_b.decode("utf-8", errors="replace").strip()
        models = _parse_agy_models_output(out_text)
        if proc.returncode != 0 and not models:
            return {"ok": False, "models": [], "error": err_text or f"agy models exit {proc.returncode}"}
        return {"ok": True, "models": models, "error": ""}
    except asyncio.TimeoutError:
        await _terminate_subprocess_tree(proc)
        return {"ok": False, "models": [], "error": "agy models 超时"}
    except Exception as exc:
        await _terminate_subprocess_tree(proc)
        return {"ok": False, "models": [], "error": str(exc)}


async def run_agy_headless(
    *,
    cwd: Path,
    prompt: str,
    readonly: bool,
    model: str = "",
    effort: str = "",
    conversation_id: str = "",
    timeout_sec: int = 300,
    cancel_event: asyncio.Event | None = None,
    on_progress: Any = None,
) -> dict[str, Any]:
    agy_bin = _resolve_cli_binary("agy")
    if not agy_bin:
        raise RuntimeError("未找到本机 agy 命令，请先安装并登录官方 Antigravity CLI。")

    session_settings = (
        {"permissions": {"allow": []}}
        if readonly
        else {"permissions": {"allow": ["mcp(*)", "command(*)"]}}
    )
    args: list[str] = [
        "-p",
        prompt,
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
        "--print-timeout",
        f"{int(timeout_sec)}s",
        "--mode",
        "plan" if readonly else "accept-edits",
        "--settings",
        json.dumps(session_settings, separators=(",", ":")),
    ]
    if model:
        args.extend(["--model", model])
    if (
        effort
        and effort in VALID_EFFORTS
        and not _is_orchestrator_model(model)
        and not _AGY_EFFORT_SUFFIX_RE.search(model or "")
    ):
        args.extend(["--effort", effort])
    if conversation_id:
        args.extend(["--conversation", conversation_id])

    argv = resolve_launch_argv(agy_bin, args)
    kwargs: dict[str, Any] = {
        "cwd": str(cwd.resolve()),
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": _utf8_env({"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}),
        "limit": 8 * 1024 * 1024,
    }
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP

    proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
    raw_lines: list[str] = []
    text_chunks: list[str] = []
    denied_actions: list[str] = []
    tool_errors: list[str] = []
    final_result_text = ""
    detected_conv_id = conversation_id
    token_usage: Any = None
    cancelled = False
    timed_out = False

    async def _kill_proc() -> None:
        if proc.returncode is not None:
            return
        try:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                CodexRpcClient._kill_tree(proc.pid)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    pass
        except Exception:
            CodexRpcClient._kill_tree(proc.pid)

    async def _read_stdout() -> None:
        nonlocal final_result_text, detected_conv_id, token_usage
        assert proc.stdout is not None
        while True:
            line_b = await proc.stdout.readline()
            if not line_b:
                break
            line = line_b.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            raw_lines.append(line)
            if not line.startswith("{"):
                text_chunks.append(line)
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                text_chunks.append(line)
                continue
            if not isinstance(ev, dict):
                continue
            etype = str(ev.get("event") or ev.get("type") or "").lower()
            nested_res = ev.get("result") if isinstance(ev.get("result"), dict) else None
            nested_step = ev.get("step_update") if isinstance(ev.get("step_update"), dict) else None
            cid = (
                ev.get("conversation_id")
                or ev.get("conversationId")
                or ev.get("session_id")
                or (nested_res.get("conversation_id") if nested_res else None)
                or (nested_step.get("conversation_id") if nested_step else None)
            )
            if isinstance(cid, str) and cid.strip():
                detected_conv_id = cid.strip()
            for u_cand in (
                ev.get("usage"),
                nested_res.get("usage") if nested_res else None,
                nested_step.get("usage") if nested_step else None,
            ):
                if isinstance(u_cand, dict):
                    token_usage = u_cand
            if etype in ("result", "final", "turn_completed"):
                res_txt = (
                    (nested_res.get("response") or nested_res.get("text"))
                    if nested_res
                    else (ev.get("result") or ev.get("response") or ev.get("text"))
                )
                if isinstance(res_txt, str) and res_txt.strip():
                    final_result_text = res_txt.strip()
                raw_denied = (nested_res.get("denied_actions") if nested_res else None) or ev.get("denied_actions")
                if isinstance(raw_denied, list):
                    for d in raw_denied:
                        if isinstance(d, dict):
                            lbl = str(d.get("display_name") or d.get("action") or "").strip()
                            if lbl:
                                denied_actions.append(lbl)
                        elif isinstance(d, str) and d.strip():
                            denied_actions.append(d.strip())
            elif etype == "step_update" and nested_step is not None:
                st_type = str(nested_step.get("step_type") or "").lower()
                st_state = str(nested_step.get("state") or "").upper()
                delta = nested_step.get("text_delta") or nested_step.get("text")
                if st_type == "agent_response" and isinstance(delta, str) and delta:
                    text_chunks.append(delta)
                elif st_state == "ERROR":
                    tinfo = nested_step.get("tool_info") if isinstance(nested_step.get("tool_info"), dict) else {}
                    terr = tinfo.get("error") if isinstance(tinfo.get("error"), dict) else {}
                    tmsg = str(terr.get("message") or "").strip()
                    if tmsg:
                        tool_errors.append(tmsg.splitlines()[0][:180])
                elif st_type not in ("", "user_input", "system_message", "agent_response") and callable(on_progress):
                    tname = str(nested_step.get("tool_name") or nested_step.get("name") or st_type)
                    on_progress(f"AGY: {tname[:80]}")
            elif etype in ("assistant", "message", "delta", "text"):
                piece = ev.get("delta") or ev.get("text") or ev.get("content")
                if isinstance(piece, str):
                    text_chunks.append(piece)
                elif isinstance(piece, list):
                    for part in piece:
                        if isinstance(part, dict) and isinstance(part.get("text"), str):
                            text_chunks.append(part["text"])
            elif etype in ("tool_use", "tool_call", "tool") and callable(on_progress):
                tname = str(ev.get("name") or ev.get("tool") or "tool")
                on_progress(f"AGY 调用: {tname[:80]}")

    read_task = asyncio.create_task(_read_stdout())
    stderr_task = asyncio.create_task(proc.stderr.read() if proc.stderr is not None else asyncio.sleep(0, result=b""))
    wait_list: list[asyncio.Task[Any]] = [read_task]
    if cancel_event is not None:
        wait_list.append(asyncio.create_task(cancel_event.wait()))

    try:
        done_set, pending_set = await asyncio.wait(
            wait_list,
            timeout=float(timeout_sec) + 10.0,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if not done_set:
            timed_out = True
            await _kill_proc()
        elif cancel_event is not None and cancel_event.is_set() and not read_task.done():
            cancelled = True
            await _kill_proc()
        for p in pending_set:
            p.cancel()
        if not read_task.done():
            read_task.cancel()
        await proc.wait()
        stderr_bytes = await stderr_task if not stderr_task.done() else stderr_task.result()
    except Exception:
        await _kill_proc()
        raise

    stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip() if isinstance(stderr_bytes, (bytes, bytearray)) else ""
    assistant_text = final_result_text or "\n".join(text_chunks).strip()
    status = "completed"
    err_msg = ""
    if cancelled:
        status = "interrupted"
        err_msg = "Cancelled by user"
    elif timed_out:
        status = "failed"
        err_msg = f"AGY timed out after {timeout_sec}s"
    elif proc.returncode != 0:
        status = "failed"
        err_msg = stderr_text[:400] or f"agy exited with code {proc.returncode}"
    elif not assistant_text and (denied_actions or tool_errors or stderr_text):
        status = "failed"
        detail_parts: list[str] = []
        if denied_actions:
            detail_parts.append("headless permission denied: " + ", ".join(denied_actions[:5]))
        if tool_errors:
            detail_parts.append(tool_errors[-1])
        if stderr_text:
            detail_parts.append(stderr_text[:300])
        err_msg = " | ".join(detail_parts)[:500]

    return {
        "engine": "agy",
        "threadId": detected_conv_id,
        "turnId": "",
        "status": status,
        "assistantText": assistant_text,
        "error": err_msg,
        "rawLog": "\n".join(raw_lines) + (f"\n[stderr]\n{stderr_text}" if stderr_text else ""),
        "tokenUsage": token_usage,
    }


# ---------------------------------------------------------------------------
# Official Dual-Model Quota Reader (3-Ring HUD Data: AGY 5h, AGY 7d, GPT 7d)
# ---------------------------------------------------------------------------

def _parse_codex_quota_payload(payload: dict[str, Any]) -> dict[str, Any]:
    bucket = payload.get("rateLimits")
    if not isinstance(bucket, dict):
        by_id = payload.get("rateLimitsByLimitId")
        if isinstance(by_id, dict):
            bucket = by_id.get("codex")
    if not isinstance(bucket, dict):
        return {"ok": False, "error": "Missing rateLimits bucket"}

    windows: list[dict[str, Any]] = []
    for slot in ("primary", "secondary"):
        win = bucket.get(slot)
        if not isinstance(win, dict):
            continue
        used = win.get("usedPercent")
        dur = win.get("windowDurationMins")
        if not isinstance(used, (int, float)):
            continue
        rem = max(0, min(100, int(round(100 - float(used)))))
        dur_mins = int(dur) if isinstance(dur, (int, float)) else 0
        windows.append({
            "slot": slot,
            "remaining": rem,
            "used": int(round(float(used))),
            "windowMins": dur_mins,
            "resetsAt": win.get("resetsAt"),
        })

    # Prefer weekly (>= 7200m) for the 7d GPT ring; fallback to single primary window
    gpt_7d = None
    gpt_5h = None
    for w in windows:
        if w["windowMins"] >= 7200:
            gpt_7d = w
        elif 0 < w["windowMins"] <= 360:
            gpt_5h = w
    if gpt_7d is None and windows:
        gpt_7d = windows[0]

    return {
        "ok": gpt_7d is not None,
        "gpt7d": {
            "remaining": gpt_7d["remaining"],
            "resetsAt": gpt_7d.get("resetsAt"),
            "windowMins": gpt_7d.get("windowMins"),
        } if gpt_7d else None,
        "gpt5h": {
            "remaining": gpt_5h["remaining"],
            "resetsAt": gpt_5h.get("resetsAt"),
        } if gpt_5h else None,
        "planType": bucket.get("planType"),
    }


def _extract_agy_usage_buckets(data: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Extract Gemini 5h and 7d remaining percentages from official `agy -p /usage --output-format json`.

    Strictly prioritizes the `Gemini Models` group (`gemini-5h`, `gemini-weekly`) so
    third-party (`Claude and GPT models` / `3p-*`) buckets never overwrite Gemini quota.
    """
    gemini_5h: dict[str, Any] | None = None
    gemini_7d: dict[str, Any] | None = None
    fallback_5h: list[dict[str, Any]] = []
    fallback_7d: list[dict[str, Any]] = []

    def _pct_from_node(node: dict[str, Any]) -> int | None:
        if isinstance(node.get("remainingPercent"), (int, float)):
            return max(0, min(100, int(round(float(node["remainingPercent"])))))
        if isinstance(node.get("remaining_percent"), (int, float)):
            return max(0, min(100, int(round(float(node["remaining_percent"])))))
        if isinstance(node.get("remainingFraction"), (int, float)):
            f = float(node["remainingFraction"])
            return max(0, min(100, int(round(f * 100 if f <= 1.0 else f))))
        if isinstance(node.get("remaining_fraction"), (int, float)):
            f = float(node["remaining_fraction"])
            return max(0, min(100, int(round(f * 100 if f <= 1.0 else f))))
        if isinstance(node.get("usedPercent"), (int, float)):
            return max(0, min(100, int(round(100 - float(node["usedPercent"])))))
        if isinstance(node.get("used_percent"), (int, float)):
            return max(0, min(100, int(round(100 - float(node["used_percent"])))))
        return None

    # 1. Exact structured parse for `command.data.groups` (official `agy -p /usage --output-format json`)
    groups = None
    if isinstance(data, dict):
        cmd = data.get("command")
        if isinstance(cmd, dict) and isinstance(cmd.get("data"), dict):
            groups = cmd["data"].get("groups")
        elif isinstance(data.get("groups"), list):
            groups = data.get("groups")
    if isinstance(groups, list):
        for grp in groups:
            if not isinstance(grp, dict):
                continue
            gname = str(grp.get("name") or "").lower()
            is_gemini_group = "gemini" in gname and "claude" not in gname and "gpt" not in gname
            for b in grp.get("buckets") or []:
                if not isinstance(b, dict):
                    continue
                bid = str(b.get("id") or "").lower()
                bwin = str(b.get("window") or b.get("name") or "").lower()
                rem = _pct_from_node(b)
                if rem is None:
                    continue
                reset_at = b.get("reset_time") or b.get("resetsAt") or b.get("resetAt") or b.get("resets_at")
                entry = {"remaining": rem, "resetsAt": reset_at, "label": bid or bwin, "group": grp.get("name") or ""}
                is_5h = "5h" in bid or "5h" in bwin or "five" in bwin or "5-hour" in bwin
                is_7d = "week" in bid or "week" in bwin or "7d" in bid or "7d" in bwin
                if bid == "gemini-5h" or (is_gemini_group and is_5h):
                    gemini_5h = entry
                elif bid == "gemini-weekly" or (is_gemini_group and is_7d):
                    gemini_7d = entry
                elif is_5h:
                    fallback_5h.append(entry)
                elif is_7d:
                    fallback_7d.append(entry)

    if gemini_5h is not None or gemini_7d is not None:
        return gemini_5h, gemini_7d

    # 2. Fallback recursive scan for older or alternative JSON formats
    def _visit(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                _visit(item)
            return
        if not isinstance(node, dict):
            return
        bid = str(node.get("id") or "").lower()
        label = str(
            node.get("window")
            or node.get("period")
            or node.get("label")
            or node.get("name")
            or bid
            or ""
        ).lower()
        rem = _pct_from_node(node)
        reset_at = node.get("resetsAt") or node.get("resetAt") or node.get("resets_at") or node.get("reset_time")
        if rem is not None:
            entry = {"remaining": rem, "resetsAt": reset_at, "label": bid or label}
            if any(k in label for k in ("5h", "5-hour", "5 hour", "five", "300")):
                fallback_5h.append(entry)
            elif any(k in label for k in ("7d", "week", "7-day", "7 day", "10080")):
                fallback_7d.append(entry)
        for v in node.values():
            if isinstance(v, (dict, list)):
                _visit(v)

    _visit(data)

    if not fallback_5h and not fallback_7d:
        blob = json.dumps(data, ensure_ascii=False) if not isinstance(data, str) else data
        m5 = re.search(r"Gemini[^\n]{0,40}(?:5h|Five Hour)[^\n%]{0,30}(\d{1,3})\s*%", blob, re.I)
        m7 = re.search(r"Gemini[^\n]{0,40}(?:7d|Weekly)[^\n%]{0,30}(\d{1,3})\s*%", blob, re.I)
        if m5:
            fallback_5h.append({"remaining": max(0, min(100, int(m5.group(1)))), "resetsAt": None})
        if m7:
            fallback_7d.append({"remaining": max(0, min(100, int(m7.group(1)))), "resetsAt": None})

    best_5h = fallback_5h[0] if fallback_5h else None
    best_7d = fallback_7d[0] if fallback_7d else None
    return best_5h, best_7d


async def _fetch_agy_quota_official() -> dict[str, Any]:
    agy_bin = _resolve_cli_binary("agy")
    if not agy_bin:
        return {"ok": False, "error": "agy CLI 未安装"}
    argv = resolve_launch_argv(agy_bin, ["-p", "/usage", "--output-format", "json", "--print-timeout", "20s"])
    kwargs: dict[str, Any] = {
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": _utf8_env({"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}),
    }
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=24.0)
    except Exception as exc:
        await _terminate_subprocess_tree(proc)
        return {"ok": False, "error": str(exc)}
    raw = stdout_b.decode("utf-8", errors="replace").strip()
    if not raw:
        err = stderr_b.decode("utf-8", errors="replace").strip()
        return {"ok": False, "error": err[:200] or "empty /usage output"}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = raw
    b5, b7 = _extract_agy_usage_buckets(parsed)
    return {
        "ok": bool(b5 or b7),
        "agy5h": b5,
        "agy7d": b7,
        "error": "" if (b5 or b7) else "无法从 agy /usage 解析额度桶",
    }


# ---------------------------------------------------------------------------
# Unified Multi-Engine Orchestrator & Job Manager
# ---------------------------------------------------------------------------

class MultiEngineManager:
    """Manages Codex RPC client, AGY headless jobs, quota cache, and L0 digests."""

    def __init__(self, state: Path) -> None:
        self.state = state.resolve()
        self.codex = CodexRpcClient()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._done_events: dict[str, asyncio.Event] = {}
        self._quota_cache: tuple[float, dict[str, Any]] | None = None
        self._quota_lock = asyncio.Lock()
        self._models_cache: tuple[float, dict[str, Any]] | None = None
        self._models_lock = asyncio.Lock()
        self._sessions_lock = threading.Lock()
        self._sessions_index: dict[str, dict[str, Any]] = self._load_sessions_index()
        self._cooldowns: dict[str, dict[str, Any]] = self._load_cooldowns()

    def _sessions_path(self) -> Path:
        return self.state / SESSIONS_INDEX_FILENAME

    def _load_sessions_index(self) -> dict[str, dict[str, Any]]:
        raw = read_json(self._sessions_path(), {})
        if not isinstance(raw, dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for k, v in raw.items():
            if isinstance(k, str) and isinstance(v, dict):
                out[k] = v
        return out

    def _save_session_entry(self, conv_id: str, entry: dict[str, Any]) -> None:
        cid = str(conv_id or "").strip()
        if not cid:
            return
        with self._sessions_lock:
            self._sessions_index[cid] = entry
            if len(self._sessions_index) > MAX_PERSISTED_SESSIONS:
                ordered = sorted(
                    self._sessions_index.items(),
                    key=lambda kv: float(kv[1].get("updatedTs") or 0.0),
                )
                for old_k, _ in ordered[:-MAX_PERSISTED_SESSIONS]:
                    self._sessions_index.pop(old_k, None)
            try:
                write_json(self._sessions_path(), self._sessions_index)
            except Exception:
                pass

    def _get_session_entry(self, conv_id: str) -> dict[str, Any] | None:
        cid = str(conv_id or "").strip()
        if not cid:
            return None
        with self._sessions_lock:
            item = self._sessions_index.get(cid)
            return dict(item) if isinstance(item, dict) else None

    def _cooldown_path(self) -> Path:
        return self.state / COOLDOWN_FILENAME

    def _load_cooldowns(self) -> dict[str, dict[str, Any]]:
        raw = read_json(self._cooldown_path(), {})
        return raw if isinstance(raw, dict) else {}

    def _record_cooldown(self, engine: str, resets_at_ts: float, reason: str) -> None:
        if resets_at_ts <= time.time():
            return
        with self._sessions_lock:
            self._cooldowns[engine] = {"resetsAtTs": float(resets_at_ts), "reason": reason}
            try:
                write_json(self._cooldown_path(), self._cooldowns)
            except Exception:
                pass

    def _check_cooldown(self, engine: str) -> str | None:
        with self._sessions_lock:
            entry = self._cooldowns.get(engine)
            if not isinstance(entry, dict):
                return None
            until = float(entry.get("resetsAtTs") or 0.0)
            now = time.time()
            if until <= now:
                self._cooldowns.pop(engine, None)
                try:
                    write_json(self._cooldown_path(), self._cooldowns)
                except Exception:
                    pass
                return None
            rem_min = max(1, int((until - now + 59) // 60))
            reason = str(entry.get("reason") or "quota_exhausted")
            return f"{engine} 当前处于限流冷却期（{reason}），预计约 {rem_min} 分钟后重置。如需强制尝试请显式设置 explicit_override=True。"

    def _prune_jobs(self) -> None:
        if len(self._jobs) <= MAX_JOBS:
            return
        ordered = sorted(self._jobs.values(), key=lambda j: j.get("createdTs", 0.0))
        for old in ordered[:-MAX_JOBS]:
            jid = str(old.get("jobId") or "")
            if old.get("status") != "running":
                self._jobs.pop(jid, None)
                self._cancel_events.pop(jid, None)
                self._done_events.pop(jid, None)

    def get_job_project_id(self, job_id: str) -> str | None:
        j = self._jobs.get(str(job_id or "").strip())
        if not j:
            return None
        pid = str(j.get("projectId") or "").strip()
        return pid or None

    def list_jobs(self, *, limit: int = 20, project_id: str | None = None) -> list[dict[str, Any]]:
        items = sorted(self._jobs.values(), key=lambda j: j.get("createdTs", 0.0), reverse=True)
        if project_id:
            items = [j for j in items if str(j.get("projectId") or "") == project_id]
        return [
            {
                "jobId": j["jobId"],
                "engine": j["engine"],
                "model": j.get("model") or "",
                "effort": j.get("effort") or "",
                "readonly": bool(j.get("readonly")),
                "status": j["status"],
                "badge": j.get("badge") or "",
                "progress": j.get("progress") or "",
                "projectId": j.get("projectId") or "",
                "createdAt": j.get("createdAt") or "",
                "finishedAt": j.get("finishedAt") or "",
                "createdTs": j.get("createdTs") or 0.0,
                "finishedTs": j.get("finishedTs") or 0.0,
                "changedFiles": j.get("changedFiles") or [],
                "checkpointId": j.get("checkpointId") or "",
                "tokenUsage": j.get("tokenUsage"),
                "quotaAfter": j.get("quotaAfter"),
            }
            for j in items[:limit]
        ]

    async def wait_for_job(
        self,
        job_id: str,
        *,
        wait_sec: int = 0,
        include_log_tail: bool = False,
        tail_chars: int = 4000,
        project_id: str | None = None,
    ) -> dict[str, Any] | None:
        jid = str(job_id or "").strip()
        j = self._jobs.get(jid)
        if j is None:
            return None
        if project_id and str(j.get("projectId") or "") != project_id:
            return None
        w = max(0, min(120, int(wait_sec or 0)))
        ev = self._done_events.get(jid)
        if w > 0 and ev is not None and not ev.is_set():
            try:
                await asyncio.wait_for(ev.wait(), timeout=float(w))
            except asyncio.TimeoutError:
                pass
        return self.get_job(
            jid,
            include_log_tail=include_log_tail,
            tail_chars=tail_chars,
            project_id=project_id,
        )

    def get_job(
        self,
        job_id: str,
        *,
        include_log_tail: bool = False,
        tail_chars: int = 4000,
        project_id: str | None = None,
    ) -> dict[str, Any] | None:
        j = self._jobs.get(str(job_id or "").strip())
        if not j:
            return None
        if project_id and str(j.get("projectId") or "") != project_id:
            return None
        out = dict(j)
        last_ev = out.get("lastEventTs")
        if isinstance(last_ev, (int, float)) and last_ev > 0:
            out["lastEventAgeSec"] = round(max(0.0, time.time() - float(last_ev)), 1)
        if out.get("engine") == "codex" and out.get("status") == "running":
            live_stderr = list(self.codex._stderr_tail[-10:])
            if live_stderr:
                out["stderrTail"] = live_stderr
        if include_log_tail:
            lp = str(out.get("fullLogPath") or "").strip()
            cap = max(200, min(16000, int(tail_chars or 4000)))
            if lp and Path(lp).is_file():
                try:
                    raw = Path(lp).read_text(encoding="utf-8", errors="replace")
                    out["logTail"] = raw[-cap:]
                    out["logTruncated"] = len(raw) > cap
                except Exception as exc:
                    out["logTail"] = f"[Failed to read log: {exc}]"
            else:
                out["logTail"] = ""
        return out

    def cancel_job(self, job_id: str, *, project_id: str | None = None) -> dict[str, Any]:
        jid = str(job_id or "").strip()
        j = self._jobs.get(jid)
        if not j:
            return {"ok": False, "error": f"未找到任务: {jid}"}
        if project_id and str(j.get("projectId") or "") != project_id:
            return {"ok": False, "error": f"无权操作其他项目的任务: {jid}"}
        ev = self._cancel_events.get(jid)
        if ev is not None:
            ev.set()
        if j.get("status") == "running":
            j["progress"] = "正在中止..."
        return {"ok": True, "jobId": jid, "status": j.get("status")}

    async def _run_codex_probe(self, fn: Any) -> Any:
        """Run a short Codex RPC probe without touching/closing a live client owned by another event loop."""
        if self.codex._is_alive():
            return await fn(self.codex)
        probe = CodexRpcClient()
        try:
            return await fn(probe)
        finally:
            await probe.close()

    async def get_dual_quota(self, *, force: bool = False) -> dict[str, Any]:
        cfg = get_multi_engine_config(self.state)
        ttl = float(cfg.get("quotaCacheTtlSec") or 150)
        now = time.monotonic()
        if not force and self._quota_cache is not None and (now - self._quota_cache[0]) < ttl:
            return dict(self._quota_cache[1])

        async with self._quota_lock:
            now2 = time.monotonic()
            if not force and self._quota_cache is not None and (now2 - self._quota_cache[0]) < ttl:
                return dict(self._quota_cache[1])

            async def _read_codex() -> dict[str, Any]:
                try:
                    payload = await self._run_codex_probe(lambda c: c.read_rate_limits())
                    return _parse_codex_quota_payload(payload)
                except Exception as exc:
                    return {"ok": False, "error": str(exc)}

            codex_res, agy_res = await asyncio.gather(_read_codex(), _fetch_agy_quota_official())
            snap = {
                "fetchedAt": _now_iso(),
                "agy5h": agy_res.get("agy5h"),
                "agy7d": agy_res.get("agy7d"),
                "gpt7d": codex_res.get("gpt7d"),
                "gpt5h": codex_res.get("gpt5h"),
                "codexOk": bool(codex_res.get("ok")),
                "codexError": str(codex_res.get("error") or ""),
                "agyOk": bool(agy_res.get("ok")),
                "agyError": str(agy_res.get("error") or ""),
                "mode": cfg.get("mode", "auto"),
                "allowAgyInAuto": bool(cfg.get("allowAgyInAuto", True)),
            }
            self._quota_cache = (time.monotonic(), snap)
            return dict(snap)

    def _models_cache_path(self) -> Path:
        return self.state / MODELS_CACHE_FILENAME

    def _load_models_disk_cache(self) -> dict[str, Any] | None:
        raw = read_json(self._models_cache_path(), None)
        if not isinstance(raw, dict):
            return None
        # Auto-expire seen newModels 24h after first viewed
        seen_at = raw.get("newModelsSeenAt")
        if isinstance(seen_at, (int, float)) and seen_at > 0:
            if (time.time() - float(seen_at)) >= NEW_MODELS_SEEN_TTL_SEC:
                if raw.get("newModels"):
                    raw["newModels"] = []
                    raw["newModelsSeenAt"] = None
                    try:
                        write_json(self._models_cache_path(), raw)
                    except Exception:
                        pass
        return raw

    def get_new_models_status(self) -> dict[str, Any]:
        cached = self._load_models_disk_cache() or {}
        new_models = cached.get("newModels") if isinstance(cached.get("newModels"), list) else []
        seen_at = cached.get("newModelsSeenAt")
        fetched_ts = cached.get("fetchedTs")
        stale = not isinstance(fetched_ts, (int, float)) or (time.time() - float(fetched_ts)) >= MODELS_CACHE_TTL_SEC
        return {
            "newModels": new_models,
            "newModelsSeenAt": seen_at,
            "stale": stale,
        }

    def mark_new_models_seen(self) -> dict[str, Any]:
        cached = self._load_models_disk_cache()
        if not isinstance(cached, dict):
            return {"ok": True, "newModels": [], "newModelsSeenAt": None}
        new_models = cached.get("newModels") if isinstance(cached.get("newModels"), list) else []
        if new_models and not cached.get("newModelsSeenAt"):
            cached["newModelsSeenAt"] = time.time()
            try:
                self._models_cache_path().parent.mkdir(parents=True, exist_ok=True)
                write_json(self._models_cache_path(), cached)
            except Exception:
                pass
            if self._models_cache is not None:
                self._models_cache = (self._models_cache[0], dict(cached))
        return {
            "ok": True,
            "newModels": new_models,
            "newModelsSeenAt": cached.get("newModelsSeenAt"),
        }

    async def list_available_models(self, *, force: bool = False) -> dict[str, Any]:
        now_wall = time.time()
        if not force:
            disk = self._load_models_disk_cache()
            if disk and isinstance(disk.get("fetchedTs"), (int, float)):
                if (now_wall - float(disk["fetchedTs"])) < MODELS_CACHE_TTL_SEC:
                    self._models_cache = (time.monotonic(), dict(disk))
                    return dict(disk)

        async with self._models_lock:
            now_wall2 = time.time()
            prev_disk = self._load_models_disk_cache()
            if not force and prev_disk and isinstance(prev_disk.get("fetchedTs"), (int, float)):
                if (now_wall2 - float(prev_disk["fetchedTs"])) < MODELS_CACHE_TTL_SEC:
                    self._models_cache = (time.monotonic(), dict(prev_disk))
                    return dict(prev_disk)

            async def _read_codex_models() -> dict[str, Any]:
                try:
                    items = await self._run_codex_probe(lambda c: c.list_models())
                    return {"ok": True, "models": items, "error": ""}
                except Exception as exc:
                    return {"ok": False, "models": [], "error": str(exc)}

            codex_res, agy_res = await asyncio.gather(_read_codex_models(), _fetch_agy_models_official())
            codex_models = codex_res.get("models") or []
            agy_models = agy_res.get("models") or []

            # Diff against previous baseline to detect genuinely new models (skip on very first fetch)
            new_models: list[dict[str, str]] = []
            seen_at = prev_disk.get("newModelsSeenAt") if isinstance(prev_disk, dict) else None
            if isinstance(prev_disk, dict):
                prev_new = prev_disk.get("newModels") if isinstance(prev_disk.get("newModels"), list) else []
                new_models = [x for x in prev_new if isinstance(x, dict)]
                prev_c_ids = {str(m.get("id")) for m in (prev_disk.get("codexModels") or []) if isinstance(m, dict) and m.get("id")}
                prev_a_ids = {str(m.get("id")) for m in (prev_disk.get("agyModels") or []) if isinstance(m, dict) and m.get("id")}
                existing_new_keys = {(str(x.get("engine")), str(x.get("id"))) for x in new_models}
                added_any = False
                if prev_c_ids and codex_res.get("ok"):
                    for m in codex_models:
                        mid = str(m.get("id") or "")
                        if mid and mid not in prev_c_ids and ("codex", mid) not in existing_new_keys:
                            new_models.append({"engine": "Codex", "id": mid, "displayName": str(m.get("displayName") or mid)})
                            existing_new_keys.add(("codex", mid))
                            added_any = True
                if prev_a_ids and agy_res.get("ok"):
                    for m in agy_models:
                        mid = str(m.get("id") or "")
                        if mid and mid not in prev_a_ids and ("agy", mid) not in existing_new_keys:
                            new_models.append({"engine": "AGY", "id": mid, "displayName": str(m.get("displayName") or mid)})
                            existing_new_keys.add(("agy", mid))
                            added_any = True
                if added_any:
                    seen_at = None

            snap = {
                "fetchedAt": _now_iso(),
                "fetchedTs": time.time(),
                "codexOk": bool(codex_res.get("ok")),
                "codexError": str(codex_res.get("error") or ""),
                "codexModels": codex_models,
                "agyOk": bool(agy_res.get("ok")),
                "agyError": str(agy_res.get("error") or ""),
                "agyModels": agy_models,
                "newModels": new_models,
                "newModelsSeenAt": seen_at,
            }
            if snap["codexOk"] or snap["agyOk"]:
                try:
                    self._models_cache_path().parent.mkdir(parents=True, exist_ok=True)
                    write_json(self._models_cache_path(), snap)
                except Exception:
                    pass
            self._models_cache = (time.monotonic(), dict(snap))
            return dict(snap)

    async def test_engine(self, engine: str) -> dict[str, Any]:
        """Diagnostic connectivity test for Codex or AGY (works even when plugin is disabled)."""
        eng = str(engine or "").strip().lower()
        t0 = time.monotonic()
        if eng == "codex":
            bin_path = _resolve_cli_binary("codex")
            if not bin_path:
                return {
                    "ok": False,
                    "engine": "codex",
                    "binary": "",
                    "message": "未找到本机 codex CLI（请安装 Codex Desktop 或 npm i -g @openai/codex 并登录）",
                }
            try:
                payload = await self._run_codex_probe(lambda c: c.read_rate_limits())
                parsed = _parse_codex_quota_payload(payload)
                ms = int((time.monotonic() - t0) * 1000)
                if parsed.get("ok"):
                    rem = (parsed.get("gpt7d") or {}).get("remaining")
                    rem_str = f"，周额度剩余 {rem}%" if isinstance(rem, int) else ""
                    return {
                        "ok": True,
                        "engine": "codex",
                        "binary": bin_path,
                        "latencyMs": ms,
                        "message": f"Codex 连接正常（{ms}ms{rem_str}）",
                    }
                return {
                    "ok": False,
                    "engine": "codex",
                    "binary": bin_path,
                    "latencyMs": ms,
                    "message": f"Codex 已安装但读取额度失败：{parsed.get('error') or '请确认已登录 Codex 账号'}",
                }
            except Exception as exc:
                return {
                    "ok": False,
                    "engine": "codex",
                    "binary": bin_path,
                    "message": f"Codex 连接失败：{exc}",
                }

        if eng == "agy":
            bin_path = _resolve_cli_binary("agy")
            if not bin_path:
                return {
                    "ok": False,
                    "engine": "agy",
                    "binary": "",
                    "message": "未找到本机 agy CLI（请安装官方 Antigravity CLI 并在终端执行 agy 完成登录）",
                }
            res = await _fetch_agy_quota_official()
            ms = int((time.monotonic() - t0) * 1000)
            if res.get("ok"):
                r5 = (res.get("agy5h") or {}).get("remaining")
                r7 = (res.get("agy7d") or {}).get("remaining")
                parts = []
                if isinstance(r5, int):
                    parts.append(f"Gemini 5h 剩余 {r5}%")
                if isinstance(r7, int):
                    parts.append(f"7d 剩余 {r7}%")
                extra = f"，{' · '.join(parts)}" if parts else ""
                return {
                    "ok": True,
                    "engine": "agy",
                    "binary": bin_path,
                    "latencyMs": ms,
                    "message": f"AGY 连接正常（{ms}ms{extra}）",
                }
            return {
                "ok": False,
                "engine": "agy",
                "binary": bin_path,
                "latencyMs": ms,
                "message": f"AGY 已安装但连通测试失败：{res.get('error') or '请确认已在终端登录 agy 账号'}",
            }

        return {"ok": False, "engine": eng, "binary": "", "message": f"未知引擎：{eng}"}

    def _resolve_params(
        self,
        *,
        engine: str,
        readonly: bool,
        effort: str,
        model: str,
        explicit_override: bool,
    ) -> tuple[str, str, str, dict[str, Any]]:
        cfg = get_multi_engine_config(self.state)
        if cfg["mode"] == "off" and not explicit_override:
            raise RuntimeError("双引擎协同当前处于「关闭」档位。如需本次强制调用，请在调用时标明用户显式要求（explicit_override=True）或在控制台切换为「自动」。")

        codex_on = bool(cfg.get("codexEnabled", True))
        agy_on = bool(cfg.get("agyEnabled", cfg.get("allowAgyInAuto", True)))

        eng = str(engine or "codex").strip().lower()
        if eng not in VALID_ENGINES:
            eng = "codex"
        if not explicit_override:
            if not codex_on and not agy_on:
                raise RuntimeError("Codex 与 AGY 开关均已关闭，请在控制台启用至少一个引擎，或在对话中显式点名调用。")
            if eng == "agy" and not agy_on:
                eng = "codex"
            elif eng == "codex" and not codex_on:
                eng = "agy"

        eff = str(effort or "").strip().lower()
        if eng == "codex":
            pol = cfg["codexEffortPolicy"]
            if pol != "auto" and not explicit_override:
                eff = pol
            elif eff not in VALID_EFFORTS:
                eff = "low" if readonly else "medium"
            mdl = str(model or cfg["codexModel"] or "").strip()
        else:
            agy_pol = str(cfg.get("agyEffortPolicy") or "auto").strip().lower()
            if agy_pol != "auto" and not explicit_override:
                eff = agy_pol
            elif eff not in VALID_EFFORTS:
                eff = "medium"
            mdl = str(model or cfg.get("agyModel") or "").strip()
            if mdl and not _is_orchestrator_model(mdl) and not _AGY_EFFORT_SUFFIX_RE.search(mdl):
                if eff in AGY_EFFORT_ORDER:
                    mdl = f"{mdl}-{eff}"
        return eng, mdl, eff, cfg

    def _format_badge(self, engine: str, model: str, effort: str) -> str:
        if engine == "codex":
            return f"Codex · {effort}"
        short_model = model or "AGY"
        for prefix in ("gemini-4-", "gemini-3.8-", "gemini-3."):
            if short_model.lower().startswith(prefix):
                short_model = short_model[len(prefix):]
                break
        if _is_orchestrator_model(model):
            return f"AGY · {short_model}"
        return f"AGY · {short_model} ({effort})"

    async def start_job(
        self,
        *,
        project_id: str,
        project_root: Path,
        prompt: str,
        engine: str = "codex",
        readonly: bool = True,
        effort: str = "",
        model: str = "",
        conversation_id: str = "",
        target_files: list[str] | None = None,
        anchors: list[dict[str, Any]] | None = None,
        verify_cmd: str = "",
        verify_cmds: list[str] | None = None,
        timeout_sec: int | None = None,
        wait_sec: int | None = None,
        explicit_override: bool = False,
        cp_store: CheckpointStore | None = None,
        connection_id: str = "",
    ) -> dict[str, Any]:
        eng, mdl, eff, cfg = self._resolve_params(
            engine=engine,
            readonly=readonly,
            effort=effort,
            model=model,
            explicit_override=explicit_override,
        )
        if not explicit_override:
            cd_msg = self._check_cooldown(eng)
            if cd_msg:
                raise RuntimeError(cd_msg)

        if eng == "codex":
            cached_codex_models: list[dict[str, Any]] = []
            if self._models_cache is not None and isinstance(self._models_cache[1], dict):
                cached_codex_models = list(self._models_cache[1].get("codexModels") or [])
            eff = _resolve_supported_effort(eff, mdl, cached_codex_models)

        # Bind session resumption strictly to (connection_id, project_root, engine) + AGY model guard
        effective_conv_id = str(conversation_id or "").strip()
        project_root_key = str(Path(project_root).resolve())
        norm_cid = str(connection_id or "").strip()
        prev_agy_usage: dict[str, Any] | None = None
        prev_agy_usage_gap = False
        prompt_notes: list[str] = []
        if effective_conv_id:
            prev_sess = self._get_session_entry(effective_conv_id)
            if not isinstance(prev_sess, dict):
                effective_conv_id = ""
                prompt_notes.append("传入的会话 ID 无归属记录，已自动新开会话。")
            else:
                prev_eng = str(prev_sess.get("engine") or "").strip().lower()
                prev_root = str(prev_sess.get("projectRoot") or "").strip()
                prev_cid = str(prev_sess.get("connectionId") or "").strip()
                cid_mismatch = bool((norm_cid or prev_cid) and prev_cid != norm_cid)
                if prev_eng != eng or not prev_root or prev_root != project_root_key or cid_mismatch:
                    effective_conv_id = ""
                    prompt_notes.append("传入的会话 ID 与当前连接/项目/引擎归属不匹配，已自动新开会话。")
                elif eng == "agy":
                    prev_model = str(prev_sess.get("model") or "").strip()
                    if prev_model and mdl and prev_model != mdl:
                        effective_conv_id = ""
                        prompt_notes.append(f"模型已从 {prev_model} 切换为 {mdl}，已自动新开 AGY 会话以避免全量缓存失效重算。")
                    else:
                        raw_prev_u = prev_sess.get("lastUsage")
                        if isinstance(raw_prev_u, dict):
                            prev_agy_usage = raw_prev_u
                        prev_agy_usage_gap = bool(prev_sess.get("usageGap"))

        norm_verify_cmds: list[str] = []
        if verify_cmds:
            norm_verify_cmds = [str(c).strip() for c in verify_cmds if str(c).strip()]
        elif verify_cmd and str(verify_cmd).strip():
            norm_verify_cmds = [str(verify_cmd).strip()]

        t_sec = max(30, min(600, int(timeout_sec or cfg["defaultTimeoutSec"])))
        grace = max(5, min(45, int(wait_sec if wait_sec is not None else cfg["syncGraceSec"])))
        badge = self._format_badge(eng, mdl, eff)
        job_id = f"me_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        cancel_ev = asyncio.Event()
        done_ev = asyncio.Event()

        full_prompt = build_hygiene_prefix(
            readonly=readonly,
            has_verify_cmd=bool(norm_verify_cmds and not readonly),
            target_files=target_files,
            anchors=anchors,
            verify_cmds=norm_verify_cmds if not readonly else None,
            engine=eng,
        ) + str(prompt or "").strip()
        if readonly and anchors and len(full_prompt) < PROMPT_MAX_CHARS:
            full_prompt = _inline_anchor_slices(full_prompt, anchors, project_root)
        if len(full_prompt) > PROMPT_MAX_CHARS:
            raise ValueError(
                f"Prompt 长度（{len(full_prompt)} 字符）超过上限 {PROMPT_MAX_CHARS} 字符，已本地拦截；请精简描述并改传 anchors 文件行号。"
            )
        if len(full_prompt) > PROMPT_WARN_CHARS:
            prompt_notes.append(f"本次 Prompt 较长（{len(full_prompt)} 字符），建议下次改传 anchors 以减少输入 Token。")

        job: dict[str, Any] = {
            "jobId": job_id,
            "engine": eng,
            "model": mdl,
            "effort": eff,
            "readonly": readonly,
            "badge": badge,
            "projectId": project_id,
            "status": "running",
            "progress": f"[{badge}] 启动中...",
            "createdAt": _now_iso(),
            "createdTs": time.time(),
            "finishedAt": "",
            "finishedTs": 0.0,
            "threadId": effective_conv_id,
            "changedFiles": [],
            "checkpointId": "",
            "digest": "",
            "fullLogPath": "",
            "verifyExitCode": None,
            "tokenUsage": None,
            "quotaAfter": None,
            "error": "",
            "notes": prompt_notes,
            "lastEventTs": time.time(),
            "stderrTail": [],
            "idleRetried": False,
        }
        self._jobs[job_id] = job
        self._cancel_events[job_id] = cancel_ev
        self._done_events[job_id] = done_ev
        self._prune_jobs()

        def _on_progress(msg: str) -> None:
            job["progress"] = f"[{badge}] {msg}"
            job["lastEventTs"] = time.time()

        def _on_token_usage(raw_usage: Any) -> None:
            norm_u = _normalize_token_usage(raw_usage)
            if norm_u:
                job["tokenUsage"] = norm_u
            job["lastEventTs"] = time.time()

        def _on_event(_mono_ts: float) -> None:
            job["lastEventTs"] = time.time()

        async def _worker() -> None:
            write_lock = _get_write_lock(project_root) if not readonly else None
            acquired = False
            baseline_tree: str | None = None
            cp_id: str | None = None
            try:
                if write_lock is not None:
                    acquired = write_lock.acquire(blocking=False)
                    if not acquired:
                        raise RuntimeError("当前工作区已有另一个写盘引擎正在执行，已拦截并发写盘以防文件互相覆盖。请等待上一任务完成或改用只读协同。")
                    # Capture pre-edit checkpoint for focus files & baseline git tree
                    baseline_tree = await asyncio.to_thread(_capture_git_baseline, project_root)
                    if cp_store is not None and target_files:
                        proj_root_resolved = project_root.resolve()
                        resolved_targets: list[Path] = []
                        for f in target_files:
                            raw_f = str(f or "").strip()
                            if not raw_f:
                                continue
                            cand = (proj_root_resolved / raw_f).resolve()
                            if not cand.is_relative_to(proj_root_resolved):
                                raise PermissionError(
                                    f"拒绝越界 target_files 路径 {raw_f!r}：目标文件必须位于当前项目目录内。"
                                )
                            resolved_targets.append(cand)
                        if resolved_targets:
                            cp_id = cp_store.capture(
                                resolved_targets,
                                action=f"{eng}_delegate",
                                project=project_id,
                            )
                            if cp_id:
                                job["checkpointId"] = cp_id

                _on_progress("执行中...")
                if eng == "codex":
                    res = await self.codex.run_turn(
                        cwd=project_root,
                        prompt=full_prompt,
                        readonly=readonly,
                        effort=eff,
                        model=mdl,
                        thread_id=effective_conv_id,
                        timeout_sec=t_sec,
                        idle_timeout_sec=90.0,
                        cancel_event=cancel_ev,
                        on_progress=_on_progress,
                        on_token_usage=_on_token_usage,
                        on_event=_on_event,
                    )
                    if res.get("idleTimedOut") and not cancel_ev.is_set():
                        if readonly:
                            job["idleRetried"] = True
                            _on_progress("上游连接静默超时，正在重建连接自动续跑 (1/1)...")
                            stalled_tid = str(res.get("threadId") or effective_conv_id).strip()
                            resume_prompt = (
                                "The previous upstream connection stalled after tool execution. "
                                "Continue from the latest tool output and provide your concise final response."
                            )
                            try:
                                if stalled_tid:
                                    res = await self.codex.run_turn(
                                        cwd=project_root,
                                        prompt=resume_prompt,
                                        readonly=True,
                                        effort=eff,
                                        model=mdl,
                                        thread_id=stalled_tid,
                                        timeout_sec=t_sec,
                                        idle_timeout_sec=90.0,
                                        cancel_event=cancel_ev,
                                        on_progress=_on_progress,
                                        on_token_usage=_on_token_usage,
                                        on_event=_on_event,
                                    )
                                else:
                                    raise RuntimeError("no threadId to resume")
                            except Exception:
                                res = await self.codex.run_turn(
                                    cwd=project_root,
                                    prompt=full_prompt,
                                    readonly=True,
                                    effort=eff,
                                    model=mdl,
                                    thread_id="",
                                    timeout_sec=t_sec,
                                    idle_timeout_sec=90.0,
                                    cancel_event=cancel_ev,
                                    on_progress=_on_progress,
                                    on_token_usage=_on_token_usage,
                                    on_event=_on_event,
                                )
                        else:
                            res["error"] = (
                                f"{res.get('error') or 'Codex 上游连接静默超时'}；"
                                "写盘任务未自动重跑，请检查 git diff 后决定继续或回滚。"
                            )
                else:
                    res = await run_agy_headless(
                        cwd=project_root,
                        prompt=full_prompt,
                        readonly=readonly,
                        model=mdl,
                        effort=eff,
                        conversation_id=effective_conv_id,
                        timeout_sec=t_sec,
                        cancel_event=cancel_ev,
                        on_progress=_on_progress,
                    )

                final_tid = str(res.get("threadId") or effective_conv_id)
                job["threadId"] = final_tid
                job["status"] = str(res.get("status") or "completed")
                job["error"] = str(res.get("error") or "")
                if isinstance(res.get("stderrTail"), list):
                    job["stderrTail"] = res["stderrTail"][-10:]
                raw_norm_usage = _normalize_token_usage(res.get("tokenUsage")) or job.get("tokenUsage")
                cum_norm_usage = _normalize_token_usage(res.get("cumulativeTokenUsage"))
                if cum_norm_usage:
                    job["cumulativeTokenUsage"] = cum_norm_usage
                if eng == "agy" and raw_norm_usage:
                    delta_usage = _compute_agy_usage_delta(raw_norm_usage, prev_agy_usage)
                    if prev_agy_usage_gap and isinstance(delta_usage, dict):
                        delta_usage = {**delta_usage, "includesPriorMissingTurn": True}
                    job["tokenUsage"] = delta_usage
                else:
                    job["tokenUsage"] = raw_norm_usage

                if final_tid:
                    persisted_last_usage = raw_norm_usage
                    usage_gap_flag = False
                    if eng == "agy" and raw_norm_usage is None:
                        persisted_last_usage = prev_agy_usage
                        usage_gap_flag = True
                    self._save_session_entry(
                        final_tid,
                        {
                            "engine": eng,
                            "model": mdl,
                            "readonly": readonly,
                            "projectId": project_id,
                            "projectRoot": project_root_key,
                            "connectionId": norm_cid,
                            "lastUsage": persisted_last_usage,
                            "usageGap": usage_gap_flag,
                            "updatedTs": time.time(),
                        },
                    )

                diff_info = {"changedFiles": [], "diffSummary": "", "diffTruncated": False}
                if not readonly and baseline_tree:
                    diff_info = await asyncio.to_thread(_compute_git_diff_since_baseline, project_root, baseline_tree)
                    job["changedFiles"] = diff_info["changedFiles"]

                # Optional local verification command(s) (sequential, short-circuit on failure)
                verify_summary = ""
                if norm_verify_cmds and not readonly and job["status"] == "completed":
                    _on_progress(f"本地验证: {norm_verify_cmds[0][:60]}")
                    v_rc, v_out = await self._run_verify_cmds(project_root, norm_verify_cmds, cancel_event=cancel_ev)
                    if cancel_ev.is_set():
                        job["status"] = "interrupted"
                    job["verifyExitCode"] = v_rc
                    compacted = compact_command_output(v_out, "", exit_code=v_rc, max_chars=1200)
                    verify_summary = str(compacted.get("summary") or "") if isinstance(compacted, dict) else str(compacted or "")

                # Compact and spill full raw log if lengthy
                raw_log = _compact_raw_log(str(res.get("rawLog") or ""))
                if len(raw_log) > MAX_COMPACT_OUTPUT_CHARS:
                    spilled = spill_long_output(raw_log, "", log_dir=self.state / "cmd_logs")
                    if isinstance(spilled, dict) and spilled.get("log_path"):
                        job["fullLogPath"] = str(spilled["log_path"])

                # Build L0 concise digest
                job["digest"] = self._build_l0_digest(
                    job=job,
                    assistant_text=str(res.get("assistantText") or ""),
                    diff_info=diff_info,
                    verify_summary=verify_summary,
                )
                job["progress"] = f"[{badge}] {job['status']}"
                job["quotaAfter"] = await self._capture_post_run_quota(eng)
                # Invalidate quota cache after a completed run so HUD picks up fresh usage lazily
                self._quota_cache = None
            except Exception as exc:
                job["status"] = "failed"
                job["error"] = str(exc)
                job["progress"] = f"[{badge}] 失败: {str(exc)[:100]}"
                job["digest"] = f"[{badge}] 执行失败: {exc}"
            finally:
                # Decoupled from Git baseline: always record post-edit hashes after all writes (incl. verify_cmd) stop
                if not readonly and cp_store is not None and job.get("checkpointId"):
                    try:
                        cp_store.record_after_edit(job["checkpointId"])
                    except Exception as exc:
                        job.setdefault("notes", []).append(f"记录改后快照哈希失败: {exc}")
                if acquired and write_lock is not None:
                    write_lock.release()
                job["finishedAt"] = _now_iso()
                job["finishedTs"] = time.time()
                self._persist_usage_record(job)
                done_ev.set()

        asyncio.create_task(_worker())

        try:
            await asyncio.wait_for(done_ev.wait(), timeout=float(grace))
        except asyncio.TimeoutError:
            return {
                "jobId": job_id,
                "status": "running",
                "badge": badge,
                "engine": eng,
                "model": mdl,
                "effort": eff,
                "progress": job["progress"],
                "message": f"[{badge}] 任务仍在后台运行（已等待 {grace}s），请稍后调用 agent_job_status 查询结果或 agent_job_cancel 中止。",
            }

        return {
            "jobId": job_id,
            "status": job["status"],
            "badge": badge,
            "engine": eng,
            "model": mdl,
            "effort": eff,
            "threadId": job["threadId"],
            "changedFiles": job["changedFiles"],
            "checkpointId": job["checkpointId"],
            "verifyExitCode": job["verifyExitCode"],
            "fullLogPath": job["fullLogPath"],
            "tokenUsage": job["tokenUsage"],
            "quotaAfter": job["quotaAfter"],
            "error": job["error"],
            "digest": job["digest"],
        }

    async def _capture_post_run_quota(self, engine: str) -> dict[str, Any] | None:
        """Best-effort post-run remaining quota snapshot (never blocks or fails a job)."""
        out: dict[str, Any] = {}
        try:
            if engine == "codex" and self.codex._is_alive():
                payload = await asyncio.wait_for(self.codex.read_rate_limits(), timeout=6.0)
                parsed = _parse_codex_quota_payload(payload)
                if parsed.get("ok"):
                    for slot_key, out_key in (("gpt5h", "codex5h"), ("gpt7d", "codex7d")):
                        info = parsed.get(slot_key) or {}
                        rem = info.get("remaining")
                        if isinstance(rem, int):
                            out[out_key] = int(rem)
                            if rem <= 0 and isinstance(info.get("resetsAt"), (int, float)):
                                self._record_cooldown("codex", float(info["resetsAt"]), f"{slot_key}_exhausted")
            elif engine == "agy":
                parsed = await asyncio.wait_for(_fetch_agy_quota_official(), timeout=12.0)
                if parsed.get("ok"):
                    for slot_key, out_key in (("agy5h", "agy5h"), ("agy7d", "agy7d")):
                        info = parsed.get(slot_key) or {}
                        rem = info.get("remaining")
                        if isinstance(rem, int):
                            out[out_key] = int(rem)
                            if rem <= 0 and isinstance(info.get("resetsAt"), (int, float)):
                                self._record_cooldown("agy", float(info["resetsAt"]), f"{slot_key}_exhausted")
        except Exception:
            pass
        if not out and self._quota_cache is not None:
            cached = self._quota_cache[1]
            if engine == "codex":
                if isinstance((cached.get("gpt5h") or {}).get("remaining"), int):
                    out["codex5h"] = int(cached["gpt5h"]["remaining"])
                if isinstance((cached.get("gpt7d") or {}).get("remaining"), int):
                    out["codex7d"] = int(cached["gpt7d"]["remaining"])
            elif engine == "agy":
                if isinstance((cached.get("agy5h") or {}).get("remaining"), int):
                    out["agy5h"] = int(cached["agy5h"]["remaining"])
                if isinstance((cached.get("agy7d") or {}).get("remaining"), int):
                    out["agy7d"] = int(cached["agy7d"]["remaining"])
        return out or None

    def _persist_usage_record(self, job: dict[str, Any]) -> None:
        """Best-effort persistence of per-job token usage and remaining quota into control.sqlite3."""
        try:
            ctrl_path = self.state / "control.sqlite3"
            if not ctrl_path.parent.is_dir():
                return
            from ..control_store import Store

            Store(ctrl_path).record_engine_usage(
                {
                    "jobId": job.get("jobId"),
                    "startedTs": job.get("createdTs") or time.time(),
                    "finishedTs": job.get("finishedTs") or time.time(),
                    "projectId": job.get("projectId") or "",
                    "engine": job.get("engine") or "",
                    "model": job.get("model") or "",
                    "effort": job.get("effort") or "",
                    "readonly": bool(job.get("readonly", True)),
                    "status": job.get("status") or "completed",
                    "tokenUsage": job.get("tokenUsage"),
                    "quotaAfter": job.get("quotaAfter"),
                    "threadId": job.get("threadId") or "",
                    "summaryPreview": str(job.get("digest") or "")[:300],
                }
            )
        except Exception:
            pass

    async def _run_verify_cmd(
        self,
        cwd: Path,
        cmd: str,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> tuple[int, str]:
        if cancel_event is not None and cancel_event.is_set():
            return 130, "verify_cmd cancelled before start"
        kwargs: dict[str, Any] = {
            "cwd": str(cwd.resolve()),
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.STDOUT,
            "env": _utf8_env(),
        }
        if os.name == "nt":
            kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        proc: asyncio.subprocess.Process | None = None
        try:
            if os.name == "nt" and _POWERSHELL_SYNTAX_RE.search(cmd):
                ps_bin = shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"
                proc = await asyncio.create_subprocess_exec(
                    ps_bin, "-NoProfile", "-Command", cmd, **kwargs
                )
            else:
                proc = await asyncio.create_subprocess_shell(cmd, **kwargs)
            comm_task = asyncio.create_task(proc.communicate())
            wait_tasks: list[asyncio.Task[Any]] = [comm_task]
            cancel_task: asyncio.Task[Any] | None = None
            if cancel_event is not None:
                cancel_task = asyncio.create_task(cancel_event.wait())
                wait_tasks.append(cancel_task)
            try:
                done, _ = await asyncio.wait(wait_tasks, timeout=60.0, return_when=asyncio.FIRST_COMPLETED)
                if comm_task in done:
                    out_b, _ = comm_task.result()
                    return int(proc.returncode or 0), out_b.decode("utf-8", errors="replace")
                await _terminate_subprocess_tree(proc)
                if not comm_task.done():
                    comm_task.cancel()
                    try:
                        await comm_task
                    except (asyncio.CancelledError, Exception):
                        pass
                if cancel_task is not None and cancel_task in done:
                    return 130, "verify_cmd cancelled by user"
                return 124, "verify_cmd timed out after 60s"
            finally:
                if cancel_task is not None and not cancel_task.done():
                    cancel_task.cancel()
        except Exception as exc:
            await _terminate_subprocess_tree(proc)
            return 1, str(exc)

    async def _run_verify_cmds(
        self,
        cwd: Path,
        cmds: list[str],
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> tuple[int, str]:
        if len(cmds) == 1:
            return await self._run_verify_cmd(cwd, cmds[0], cancel_event=cancel_event)
        chunks: list[str] = []
        for idx, c in enumerate(cmds, 1):
            rc, out = await self._run_verify_cmd(cwd, c, cancel_event=cancel_event)
            chunks.append(f"[{idx}/{len(cmds)}] $ {c}\n{out.strip()}")
            if rc != 0:
                return rc, "\n\n".join(chunks)
        return 0, "\n\n".join(chunks)

    def _build_l0_digest(
        self,
        *,
        job: dict[str, Any],
        assistant_text: str,
        diff_info: dict[str, Any],
        verify_summary: str,
    ) -> str:
        parts: list[str] = [f"[{job['badge']}] status={job['status']}"]
        if job.get("threadId"):
            parts.append(f"session={job['threadId']}")
        if job.get("checkpointId"):
            parts.append(f"checkpoint={job['checkpointId']}")
        header = " | ".join(parts)

        sections = [header]
        if job.get("error"):
            sections.append(f"Error: {job['error']}")
        for note in (job.get("notes") or []):
            if note:
                sections.append(f"[note] {note}")
        was_distilled = False
        if assistant_text:
            if job.get("readonly"):
                distilled, was_distilled = _distill_readonly_text(assistant_text, max_chars=MAX_READONLY_SUMMARY_CHARS)
                sections.append(distilled)
            else:
                write_cap = 500 if (job.get("status") == "completed" and job.get("verifyExitCode") == 0) else 1600
                sections.append(assistant_text[:write_cap])
        changed = diff_info.get("changedFiles") or []
        if changed:
            sections.append("Changed files: " + ", ".join(changed[:20]))
        if diff_info.get("diffSummary"):
            sections.append("Diff:\n" + diff_info["diffSummary"][:900])
        if verify_summary:
            sections.append(f"Verify (exit={job.get('verifyExitCode')}):\n{verify_summary[:600]}")
        if job.get("fullLogPath"):
            if was_distilled:
                sections.append(
                    f"Full log (distilled above): {job['fullLogPath']} — call agent_job_status(job_id=\"{job['jobId']}\", include_log_tail=True) for full output."
                )
            else:
                sections.append(f"Full log: {job['fullLogPath']}")

        joined = "\n\n".join(sections)
        if len(joined) > MAX_L0_CHARS:
            joined = joined[: MAX_L0_CHARS - 24] + "\n... [L0 digest capped]"
        return joined

    async def close(self) -> None:
        for ev in list(self._cancel_events.values()):
            ev.set()
        await self.codex.close()


_MANAGER_CACHE: dict[str, MultiEngineManager] = {}


def get_multi_engine_manager(directory: Path | None = None) -> MultiEngineManager:
    base = (directory if directory is not None else state_dir()).resolve()
    key = str(base)
    mgr = _MANAGER_CACHE.get(key)
    if mgr is None:
        mgr = MultiEngineManager(base)
        _MANAGER_CACHE[key] = mgr
    return mgr
