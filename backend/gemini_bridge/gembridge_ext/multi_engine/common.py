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

import asyncio  # noqa: F401
import hashlib  # noqa: F401
import json  # noqa: F401
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile  # noqa: F401
import threading
import time
from typing import Any
import uuid  # noqa: F401

from ...settings import read_json, state_dir, write_json  # noqa: F401
from ..checkpoints import CheckpointStore  # noqa: F401
from ..compact import MAX_COMPACT_OUTPUT_CHARS, compact_command_output, spill_long_output  # noqa: F401
from ..hub_diagnostics import merged_system_path
from ..mcp_discovery import resolve_launch_argv  # noqa: F401

log = logging.getLogger("gembridge.multi_engine")

CONFIG_FILENAME = "multi_engine_config.json"
MODELS_CACHE_FILENAME = "multi_engine_models_cache.json"
QUOTA_CACHE_FILENAME = "multi_engine_quota_cache.json"
SESSIONS_INDEX_FILENAME = "multi_engine_sessions.json"
COOLDOWN_FILENAME = "multi_engine_cooldown.json"
MAX_PERSISTED_SESSIONS = 40
PROMPT_WARN_CHARS = 12000
PROMPT_MAX_CHARS = 20000
INLINE_ANCHOR_MAX_LINES = 300
MODELS_CACHE_TTL_SEC = 86400.0
NEW_MODELS_SEEN_TTL_SEC = 86400.0
VALID_MODES = {"auto", "off"}
VALID_PLAN_MODES = {"off", "major", "strict"}
GEMINI_WEB_ENGINES = ("gemini_web", "gemini_web_2")
VALID_ENGINES = {"codex", "agy", "gemini_web", "gemini_web_2", "copilot_web"}
ENGINE_LABELS: dict[str, str] = {
    "codex": "Codex",
    "agy": "AGY",
    "gemini_web": "Gemini Web",
    "gemini_web_2": "Gemini Web 2",
    "copilot_web": "Copilot Web",
}
HUD_SUMMARY_GROUPS: tuple[tuple[str, str, str], ...] = (
    ("uiSummary", "uiSummaryModel", "uiSummaryStatus"),
    ("promptUiSummary", "promptUiSummaryModel", "promptUiSummaryStatus"),
    ("takeUiSummary", "takeUiSummaryModel", "takeUiSummaryStatus"),
    ("uiTitle", "uiTitleModel", "uiTitleStatus"),
)
HUD_SUMMARY_FIELDS: tuple[str, ...] = sum(HUD_SUMMARY_GROUPS, ())


def project_hud_summary_fields(src: dict[str, Any]) -> dict[str, Any]:
    """Single source of truth for projecting HUD summary + review fields from a job/record."""
    out: dict[str, Any] = {field: src.get(field) or "" for field in HUD_SUMMARY_FIELDS}
    out["uiReview"] = src.get("uiReview")
    return out


def is_host_quota_enabled(cfg: dict[str, Any]) -> bool:
    return bool(cfg.get("geminiWeb2Enabled") and cfg.get("hostQuotaEnabled", True))


def is_gemini_web_engine(engine: str | None) -> bool:
    return str(engine or "").strip().lower() in GEMINI_WEB_ENGINES


def is_web_engine(engine: str | None) -> bool:
    key = str(engine or "").strip().lower()
    return key in GEMINI_WEB_ENGINES or key == "copilot_web"
VALID_EFFORTS = {"low", "medium", "high", "xhigh", "max", "ultra"}
VALID_EFFORT_POLICIES = {"auto", "low", "medium", "high", "xhigh", "max", "ultra"}
GEMINI_WEB_EFFORT_POLICIES = {"auto", "low", "medium", "high"}
COPILOT_WEB_MODEL_POLICIES = {"auto", "deep", "fast"}
VALID_GW_SWITCH_THRESHOLDS = (10, 15, 20)
VALID_AUTO_RETRY_ROUNDS = {"1", "2", "5", "unlimited"}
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

DEFAULT_TURN_TIMEOUT_SEC = 0
DEFAULT_SYNC_GRACE_SEC = 40
DELEGATE_GUARDRAILS = True
DEFAULT_IDLE_TIMEOUT_SEC = 0.0
LIVE_PREVIEW_CHARS = 2400
DEFAULT_GEMINI_WEB_PORT = 9222
DEFAULT_GEMINI_WEB2_PORT = 9223
DEFAULT_GEMINI_WEB2_PROFILE_DIR = ".gemini-web-profile-2"

DEFAULT_CONFIG: dict[str, Any] = {
    "mode": "auto",
    "codexEnabled": True,
    "codexAutoCall": True,
    "codexModel": "",
    "codexEffortPolicy": "auto",
    "agyEnabled": True,
    "agyAutoCall": True,
    "agyModel": "",
    "agyEffortPolicy": "auto",
    "geminiWebEnabled": True,
    "geminiWebModelPolicy": "auto",
    "geminiWebEffortPolicy": "auto",
    "geminiWebWindowMode": "minimized",
    "geminiWebIdleReloadMin": 60,
    "geminiWebMaxTabs": 2,
    "geminiWebClosedLoopReview": "smart",
    "geminiWebAutoApproveMcp": True,
    "geminiWebMinSendIntervalSec": 4,
    "geminiWebCooldownSec": 120,
    "geminiWebStallTimeoutSec": 0,
    "geminiWebPort": DEFAULT_GEMINI_WEB_PORT,
    "geminiWebProfileDir": "",
    "geminiWeb2Enabled": False,
    "geminiWeb2WindowMode": "secondary_desktop",
    "hostQuotaEnabled": True,
    "hostChatSyncEnabled": False,
    "geminiWeb2Port": DEFAULT_GEMINI_WEB2_PORT,
    "geminiWeb2ProfileDir": "",
    "geminiWebSwitchThresholdPct": 15,
    "geminiWebChromePath": "",
    "copilotWebEnabled": True,
    "copilotWebModelPolicy": "auto",
    "copilotWebClosedLoopReview": "smart",
    "promptHygiene": False,
    "injectRepoMap": True,
    "gitAutoCommit": False,
    "planMode": "off",
    "maxAutoRetryRounds": "2",
}

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

MAX_JOBS = 60
MAX_L0_CHARS = 4800
MAX_READONLY_SUMMARY_CHARS = 3600
MAX_DIFF_CHARS = 1800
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


_FRESH_PATH_CACHE: tuple[float, str] | None = None
_FRESH_PATH_LOCK = threading.Lock()
_RG_REAL_DIR_CACHE: str | None = None


def _resolve_rg_real_dir(search_path: str = "") -> str:
    """Resolve the physical directory of rg.exe on Windows (avoiding WinGet reparse links in sandboxes)."""
    global _RG_REAL_DIR_CACHE
    if sys.platform != "win32":
        return ""
    if _RG_REAL_DIR_CACHE is not None:
        return _RG_REAL_DIR_CACHE
    resolved_dir = ""
    candidates: list[Path] = []
    found = shutil.which("rg", path=search_path or None)
    if found:
        candidates.append(Path(found))
    local_app = os.environ.get("LOCALAPPDATA") or ""
    if local_app:
        la = Path(local_app)
        for pattern in (
            "OpenAI/Codex/bin/*/rg.exe",
            "Microsoft/WinGet/Packages/*ripgrep*/*/rg.exe",
            "Microsoft/WinGet/Packages/*ripgrep*/rg.exe",
        ):
            try:
                candidates.extend(la.glob(pattern))
            except OSError:
                pass
    for cand in candidates:
        try:
            real = cand.resolve(strict=True)
            if real.is_file() and "winget\\links" not in str(real.parent).lower():
                resolved_dir = str(real.parent)
                break
        except OSError:
            continue
    _RG_REAL_DIR_CACHE = resolved_dir
    return resolved_dir


def _fresh_system_path(*, force: bool = False, ttl_sec: float = 30.0) -> str:
    """Return process PATH merged with fresh Windows Registry PATH and physical rg.exe dir."""
    global _FRESH_PATH_CACHE
    if sys.platform != "win32":
        return os.environ.get("PATH", "")
    now = time.monotonic()
    with _FRESH_PATH_LOCK:
        if not force and _FRESH_PATH_CACHE is not None and (now - _FRESH_PATH_CACHE[0]) < ttl_sec:
            return _FRESH_PATH_CACHE[1]
        merged = merged_system_path()
        rg_dir = _resolve_rg_real_dir(merged)
        if rg_dir:
            cur_parts = [p for p in merged.split(os.pathsep) if p]
            if not any(p.rstrip("\\/").lower() == rg_dir.rstrip("\\/").lower() for p in cur_parts):
                merged = os.pathsep.join([rg_dir, *cur_parts])
        _FRESH_PATH_CACHE = (now, merged)
        return merged


def _utf8_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    if sys.platform == "win32":
        merged_path = _fresh_system_path()
        if merged_path:
            env["PATH"] = merged_path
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




def _facade_attr(name: str, default: Any) -> Any:
    mod = sys.modules.get("gemini_bridge.gembridge_ext.multi_engine")
    return getattr(mod, name, default) if mod is not None else default
