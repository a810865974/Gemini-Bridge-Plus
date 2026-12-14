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
    gemini_web_effort_policy = str(
        _pick("geminiWebEffortPolicy", DEFAULT_CONFIG["geminiWebEffortPolicy"]) or "auto"
    ).strip().lower()
    if gemini_web_effort_policy not in VALID_EFFORT_POLICIES:
        gemini_web_effort_policy = "auto"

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
        "geminiWebEffortPolicy": gemini_web_effort_policy,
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


