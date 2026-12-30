from __future__ import annotations
from .common import *  # noqa
from .common import (_CFG_LOCK)
from .prompt_hygiene import probe_local_env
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

    def _parse_bool(val: Any, default: bool) -> bool:
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)) and val in (0, 1):
            return bool(val)
        if isinstance(val, str):
            low = val.strip().lower()
            if low in {"true", "1", "on", "yes"}:
                return True
            if low in {"false", "0", "off", "no"}:
                return False
        return default

    mode = str(_pick("mode", DEFAULT_CONFIG["mode"]) or "auto").strip().lower()
    if mode not in VALID_MODES:
        mode = "auto"

    codex_enabled = _parse_bool(_pick("codexEnabled", DEFAULT_CONFIG["codexEnabled"]), bool(DEFAULT_CONFIG["codexEnabled"]))

    agy_enabled = _parse_bool(_pick("agyEnabled", DEFAULT_CONFIG["agyEnabled"]), bool(DEFAULT_CONFIG["agyEnabled"]))

    effort_policy = str(_pick("codexEffortPolicy", DEFAULT_CONFIG["codexEffortPolicy"]) or "auto").strip().lower()
    if effort_policy not in VALID_EFFORT_POLICIES:
        effort_policy = "auto"

    agy_effort_policy = str(_pick("agyEffortPolicy", DEFAULT_CONFIG["agyEffortPolicy"]) or "auto").strip().lower()
    if agy_effort_policy not in VALID_EFFORT_POLICIES:
        agy_effort_policy = "auto"

    gemini_web_enabled = _parse_bool(_pick("geminiWebEnabled", DEFAULT_CONFIG["geminiWebEnabled"]), bool(DEFAULT_CONFIG["geminiWebEnabled"]))
    web_model = _pick("geminiWebModelPolicy", DEFAULT_CONFIG["geminiWebModelPolicy"])
    web_model = web_model.strip()[:120].rstrip() if isinstance(web_model, str) else ""

    def _web_int(key: str, low: int, high: int, *, allow_zero: bool = False) -> int:
        default = DEFAULT_CONFIG[key]
        raw_value = _pick(key, default)
        if isinstance(raw_value, bool):
            return default
        try:
            value = int(raw_value)
        except (TypeError, ValueError, OverflowError):
            return default
        if allow_zero and value == 0:
            return 0
        return max(low, min(high, value))

    def _web_choice(key: str, choices: set[str]) -> str:
        value = str(_pick(key, DEFAULT_CONFIG[key])).strip().lower()
        return value if value in choices else DEFAULT_CONFIG[key]

    def _web_path(key: str) -> str:
        value = _pick(key, DEFAULT_CONFIG[key])
        return value.strip()[:400].rstrip() if isinstance(value, str) else ""

    def _clean_model(val: Any, fallback: str) -> str:
        s = str(val if val is not None else fallback).strip()
        return s[:120]

    default_retry = DEFAULT_CONFIG["maxAutoRetryRounds"]
    raw_retry_val = _pick("maxAutoRetryRounds", default_retry)
    raw_retry = str(raw_retry_val).strip().lower() if raw_retry_val is not None else default_retry
    max_auto_retry = raw_retry if raw_retry in VALID_AUTO_RETRY_ROUNDS else default_retry

    raw_sw = _pick("geminiWebSwitchThresholdPct", DEFAULT_CONFIG["geminiWebSwitchThresholdPct"])
    if isinstance(raw_sw, bool):
        switch_threshold_pct = int(DEFAULT_CONFIG["geminiWebSwitchThresholdPct"])
    else:
        try:
            sw_num = int(raw_sw)
        except (TypeError, ValueError, OverflowError):
            sw_num = int(DEFAULT_CONFIG["geminiWebSwitchThresholdPct"])
        switch_threshold_pct = sw_num if sw_num in VALID_GW_SWITCH_THRESHOLDS else int(DEFAULT_CONFIG["geminiWebSwitchThresholdPct"])

    web_port = _web_int("geminiWebPort", 1024, 65535)
    web2_port = _web_int("geminiWeb2Port", 1024, 65535)
    if web2_port == web_port:
        web2_port = web_port + 1 if web_port < 65535 else web_port - 1
    web_profile_dir = _web_path("geminiWebProfileDir")
    web2_profile_dir = _web_path("geminiWeb2ProfileDir")
    if web_profile_dir and web2_profile_dir and web_profile_dir.lower() == web2_profile_dir.lower():
        web2_profile_dir = ""

    def _bool(key: str) -> bool:
        return _parse_bool(_pick(key, DEFAULT_CONFIG[key]), bool(DEFAULT_CONFIG[key]))

    return {
        "mode": mode,
        "codexEnabled": codex_enabled,
        "codexAutoCall": _parse_bool(_pick("codexAutoCall", True), True),
        "codexModel": _clean_model(_pick("codexModel", ""), ""),
        "codexEffortPolicy": effort_policy,
        "agyEnabled": agy_enabled,
        "agyAutoCall": _parse_bool(_pick("agyAutoCall", True), True),
        "agyModel": _clean_model(_pick("agyModel", ""), ""),
        "agyEffortPolicy": agy_effort_policy,
        "geminiWebEnabled": gemini_web_enabled,
        "geminiWeb2Enabled": _bool("geminiWeb2Enabled"),
        "hostQuotaEnabled": _bool("hostQuotaEnabled"),
        "hostChatSyncEnabled": _bool("hostChatSyncEnabled"),
        "copilotWebEnabled": _bool("copilotWebEnabled"),
        "copilotWebModelPolicy": _web_choice("copilotWebModelPolicy", COPILOT_WEB_MODEL_POLICIES),
        "copilotWebClosedLoopReview": normalize_closed_loop_review_mode(
            _pick("copilotWebClosedLoopReview", DEFAULT_CONFIG["copilotWebClosedLoopReview"]),
            str(DEFAULT_CONFIG["copilotWebClosedLoopReview"]),
        ),
        "geminiWebModelPolicy": web_model or "auto",
        "geminiWebEffortPolicy": _web_choice("geminiWebEffortPolicy", GEMINI_WEB_EFFORT_POLICIES),
        "geminiWebWindowMode": _web_choice("geminiWebWindowMode", {"minimized", "foreground", "secondary_desktop"}),
        "geminiWeb2WindowMode": _web_choice("geminiWeb2WindowMode", {"minimized", "foreground", "secondary_desktop"}),
        "geminiWebIdleReloadMin": _web_int("geminiWebIdleReloadMin", 1, 10080, allow_zero=True),
        "geminiWebMaxTabs": _web_int("geminiWebMaxTabs", 1, 4),
        "geminiWebClosedLoopReview": normalize_closed_loop_review_mode(
            _pick("geminiWebClosedLoopReview", DEFAULT_CONFIG["geminiWebClosedLoopReview"]),
            str(DEFAULT_CONFIG["geminiWebClosedLoopReview"]),
        ),
        "geminiWebAutoApproveMcp": _bool("geminiWebAutoApproveMcp"),
        "geminiWebMinSendIntervalSec": _web_int("geminiWebMinSendIntervalSec", 3, 60),
        "geminiWebCooldownSec": _web_int("geminiWebCooldownSec", 30, 600),
        "geminiWebStallTimeoutSec": _web_int("geminiWebStallTimeoutSec", 30, 600, allow_zero=True),
        "geminiWebPort": web_port,
        "geminiWebProfileDir": web_profile_dir,
        "geminiWeb2Port": web2_port,
        "geminiWeb2ProfileDir": web2_profile_dir,
        "geminiWebSwitchThresholdPct": switch_threshold_pct,
        "geminiWebChromePath": _web_path("geminiWebChromePath"),
        "promptHygiene": _bool("promptHygiene"),
        "injectRepoMap": _bool("injectRepoMap"),
        "gitAutoCommit": _bool("gitAutoCommit"),
        "planMode": _web_choice("planMode", VALID_PLAN_MODES),
        "maxAutoRetryRounds": max_auto_retry,
    }


def normalize_closed_loop_review_mode(value: Any, default: str = "smart") -> str:
    raw = str(value if value is not None else "").strip().lower()
    if raw in ("off", "smart", "all"):
        return raw
    return default if default in ("off", "smart", "all") else "smart"


_CFG_CACHE: dict[str, tuple[tuple[int, int] | None, dict[str, Any]]] = {}


def _read_config(path: Path) -> dict[str, Any]:
    raw = read_json(path, {})
    return raw if isinstance(raw, dict) else {}


def get_multi_engine_config(
    directory: Path | None = None,
    *,
    include_env: bool = True,
) -> dict[str, Any]:
    with _CFG_LOCK:
        p = _config_path(directory)
        key = str(p.resolve())
        sig_ok = True
        try:
            st = p.stat()
            sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            sig = None
        except OSError:
            sig = None
            sig_ok = False
        cached = _CFG_CACHE.get(key) if sig_ok else None
        if cached is not None and cached[0] == sig:
            cfg = dict(cached[1])
        else:
            parse_ok = True
            if sig is None and sig_ok:
                raw: dict[str, Any] = {}
            else:
                try:
                    loaded = json.loads(p.read_text(encoding="utf-8"))
                    raw = loaded if isinstance(loaded, dict) else {}
                except (OSError, ValueError):
                    raw = {}
                    parse_ok = False
            sanitized = _sanitize_config(raw)
            if sig_ok and parse_ok:
                _CFG_CACHE[key] = (sig, sanitized)
            cfg = dict(sanitized)
    if include_env:
        cfg["env"] = probe_local_env()
    return cfg


def save_multi_engine_config(directory: Path | None, patch: dict[str, Any]) -> dict[str, Any]:
    with _CFG_LOCK:
        p = _config_path(directory)
        existing = _read_config(p)
        merged = _sanitize_config(patch, existing=existing)
        p.parent.mkdir(parents=True, exist_ok=True)
        write_json(p, merged)
        key = str(p.resolve())
        try:
            st = p.stat()
            _CFG_CACHE[key] = ((st.st_mtime_ns, st.st_size), merged)
        except OSError:
            _CFG_CACHE.pop(key, None)
        out = dict(merged)
    out["env"] = probe_local_env()
    return out


