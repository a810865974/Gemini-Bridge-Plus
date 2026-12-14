from __future__ import annotations
from .common import *  # noqa
from .common import (_ANSI_RE,_CFG_LOCK,_CODEX_DISABLE_NON_CODE_PLUGINS,_EFFORT_SCALE,_FINDING_LINE_RE,_POWERSHELL_SYNTAX_RE,_facade_attr,_get_write_lock,_now_iso,_utf8_env)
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

    gemini_web_enabled = bool(_pick("geminiWebEnabled", DEFAULT_CONFIG["geminiWebEnabled"]))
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

    try:
        timeout_sec = int(_pick("defaultTimeoutSec", DEFAULT_CONFIG["defaultTimeoutSec"]))
    except (TypeError, ValueError):
        timeout_sec = DEFAULT_TURN_TIMEOUT_SEC
    timeout_sec = max(0, timeout_sec)

    try:
        grace_sec = int(_pick("syncGraceSec", DEFAULT_CONFIG["syncGraceSec"]))
    except (TypeError, ValueError):
        grace_sec = DEFAULT_CONFIG["syncGraceSec"]
    grace_sec = max(5, min(40, grace_sec))

    try:
        quota_ttl = int(_pick("quotaCacheTtlSec", DEFAULT_CONFIG["quotaCacheTtlSec"]))
    except (TypeError, ValueError):
        quota_ttl = 150
    quota_ttl = max(30, min(900, quota_ttl))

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

    default_retry = DEFAULT_CONFIG["maxAutoRetryRounds"]
    raw_retry = str(_pick("maxAutoRetryRounds", default_retry) or default_retry).strip().lower()
    if raw_retry in {"0", "inf", "infinite", "unlimited"}:
        max_auto_retry = "unlimited"
    elif raw_retry in VALID_AUTO_RETRY_ROUNDS:
        max_auto_retry = raw_retry
    else:
        max_auto_retry = default_retry

    return {
        "mode": mode,
        "codexEnabled": codex_enabled,
        "codexModel": _clean_model(_pick("codexModel", ""), ""),
        "codexEffortPolicy": effort_policy,
        "agyEnabled": agy_enabled,
        "agyModel": _clean_model(_pick("agyModel", ""), ""),
        "agyEffortPolicy": agy_effort_policy,
        "geminiWebEnabled": gemini_web_enabled,
        "geminiWebModelPolicy": web_model or "auto",
        "geminiWebEffortPolicy": _web_choice("geminiWebEffortPolicy", {"auto", "low", "medium", "high"}),
        "geminiWebWindowMode": _web_choice("geminiWebWindowMode", {"minimized", "foreground"}),
        "geminiWebIdleReloadMin": _web_int("geminiWebIdleReloadMin", 1, 10080, allow_zero=True),
        "geminiWebReuseChatLimit": _web_choice("geminiWebReuseChatLimit", {"1", "5", "20", "auto"}),
        "geminiWebMaxTabs": _web_int("geminiWebMaxTabs", 1, 4),
        "geminiWebClosedLoopReview": _parse_bool(
            _pick("geminiWebClosedLoopReview", DEFAULT_CONFIG["geminiWebClosedLoopReview"]),
            bool(DEFAULT_CONFIG["geminiWebClosedLoopReview"]),
        ),
        "geminiWebMinSendIntervalSec": _web_int("geminiWebMinSendIntervalSec", 3, 60),
        "geminiWebCooldownSec": _web_int("geminiWebCooldownSec", 30, 600),
        "geminiWebTimeoutSec": _web_int("geminiWebTimeoutSec", 30, 1800, allow_zero=True),
        "geminiWebStallTimeoutSec": _web_int("geminiWebStallTimeoutSec", 30, 600),
        "geminiWebPort": _web_int("geminiWebPort", 1024, 65535),
        "geminiWebProfileDir": _web_path("geminiWebProfileDir"),
        "geminiWebChromePath": _web_path("geminiWebChromePath"),
        "allowAgyInAuto": agy_enabled,
        "agyDailyModel": _clean_model(_pick("agyDailyModel", DEFAULT_CONFIG["agyDailyModel"]), DEFAULT_CONFIG["agyDailyModel"]),
        "agyOrchestratorModel": _clean_model(_pick("agyOrchestratorModel", DEFAULT_CONFIG["agyOrchestratorModel"]), DEFAULT_CONFIG["agyOrchestratorModel"]),
        "agyHeavyModel": _clean_model(_pick("agyHeavyModel", DEFAULT_CONFIG["agyHeavyModel"]), DEFAULT_CONFIG["agyHeavyModel"]),
        "promptHygiene": bool(_pick("promptHygiene", DEFAULT_CONFIG["promptHygiene"])),
        "injectRepoMap": bool(_pick("injectRepoMap", DEFAULT_CONFIG["injectRepoMap"])),
        "delegateGuardrails": bool(_pick("delegateGuardrails", DEFAULT_CONFIG["delegateGuardrails"])),
        "maxAutoRetryRounds": max_auto_retry,
        "defaultTimeoutSec": timeout_sec,
        "syncGraceSec": grace_sec,
        "quotaCacheTtlSec": quota_ttl,
    }


def get_multi_engine_config(
    directory: Path | None = None,
    *,
    include_env: bool = True,
) -> dict[str, Any]:
    with _CFG_LOCK:
        raw = read_json(_config_path(directory), {})
        cfg = _sanitize_config(raw)
    if include_env:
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


